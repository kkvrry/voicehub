"""受管子进程执行器 ``run_managed`` 与收口调用点的定向单测。"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.infra import process as process_mod
from app.infra import releases, sapi_bridge, shell
from app.infra.process import (
    CREATE_NO_WINDOW,
    ManagedResult,
    ProcessCancelledError,
    ProcessExecutionError,
    ProcessTimeoutError,
    run_managed,
)
from app.producers.base import ProducerError
from app.producers.builtin.audiobook import loudness
from app.producers.builtin.audiobook.loudness_stage import LoudnessStage
from app.producers.builtin.audiocpp import processes as audiocpp_processes
from app.producers.builtin.audiocpp import runtimes as audiocpp_runtimes
from app.usecase import assembly


def test_run_managed_success_captures_utf8_and_guards_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {"guarded": 0, "creationflags": None}
    real_popen = process_mod.subprocess.Popen
    real_guard = process_mod.guard_child

    def spy_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
        seen["creationflags"] = kwargs.get("creationflags")
        return real_popen(*args, **kwargs)

    def spy_guard(proc: subprocess.Popen[Any]) -> bool:
        seen["guarded"] += 1
        return real_guard(proc)

    monkeypatch.setattr(process_mod.subprocess, "Popen", spy_popen)
    monkeypatch.setattr(process_mod, "guard_child", spy_guard)

    code = (
        "import sys; "
        "sys.stdout.buffer.write('你好\\n'.encode('utf-8')); "
        "sys.stderr.buffer.write(b'warn:\\xff\\n')"
    )
    result = run_managed([sys.executable, "-c", code], timeout=10.0)

    assert isinstance(result, ManagedResult)
    assert result.returncode == 0
    assert result.stdout.strip() == "你好"
    assert "warn:" in result.stderr
    assert "\ufffd" in result.stderr
    assert seen["guarded"] == 1
    assert seen["creationflags"] == CREATE_NO_WINDOW


def test_run_managed_check_and_missing_binary(tmp_path: Path) -> None:
    with pytest.raises(ProcessExecutionError) as exc_info:
        run_managed([sys.executable, "-c", "import sys; sys.exit(7)"], timeout=10.0, check=True)
    assert exc_info.value.returncode == 7

    with pytest.raises(ProcessExecutionError) as missing_info:
        run_managed([str(tmp_path / "no-such-binary-xyz.exe")], timeout=5.0)
    assert isinstance(missing_info.value.__cause__, OSError)


def test_run_managed_timeout_stops_process_without_cancel_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped: list[int] = []
    real_stop = process_mod.stop

    def spy_stop(proc: subprocess.Popen[Any], *, grace: float = process_mod.DEFAULT_GRACE) -> None:
        stopped.append(proc.pid)
        real_stop(proc, grace=grace)

    monkeypatch.setattr(process_mod, "stop", spy_stop)

    with pytest.raises(ProcessTimeoutError) as exc_info:
        run_managed([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.25)

    assert exc_info.value.timeout == pytest.approx(0.25)
    assert len(stopped) == 1
    assert not process_mod.alive(stopped[0])


def test_run_managed_timeout_enforced_with_cancel_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可取消轮询循环同样严格执行总超时 deadline 并调用 stop。"""
    stopped: list[int] = []
    real_stop = process_mod.stop

    def spy_stop(proc: subprocess.Popen[Any], *, grace: float = process_mod.DEFAULT_GRACE) -> None:
        stopped.append(proc.pid)
        real_stop(proc, grace=grace)

    monkeypatch.setattr(process_mod, "stop", spy_stop)

    started = time.monotonic()
    with pytest.raises(ProcessTimeoutError):
        run_managed(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=0.35,
            cancel_check=lambda: False,
            poll_interval=0.05,
        )
    elapsed = time.monotonic() - started

    assert elapsed < 4.0
    assert len(stopped) == 1
    assert not process_mod.alive(stopped[0])


def test_run_managed_cancel_triggers_stop_and_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped: list[int] = []
    events: list[str] = []
    real_stop = process_mod.stop

    def spy_stop(proc: subprocess.Popen[Any], *, grace: float = process_mod.DEFAULT_GRACE) -> None:
        stopped.append(proc.pid)
        real_stop(proc, grace=grace)

    monkeypatch.setattr(process_mod, "stop", spy_stop)

    flag = threading.Event()
    timer = threading.Timer(0.15, flag.set)
    timer.start()
    try:
        with pytest.raises(ProcessCancelledError):
            run_managed(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                timeout=10.0,
                cancel_check=flag.is_set,
                poll_interval=0.03,
                on_start=lambda p: events.append(f"start:{p.pid}"),
                on_exit=lambda p: events.append(f"exit:{p.pid}"),
            )
    finally:
        timer.cancel()

    assert len(stopped) == 1
    assert not process_mod.alive(stopped[0])
    assert events == [f"start:{stopped[0]}", f"exit:{stopped[0]}"]


def test_run_managed_precancelled_skips_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("预取消不应拉起子进程")

    monkeypatch.setattr(process_mod.subprocess, "Popen", boom)
    with pytest.raises(ProcessCancelledError):
        run_managed([sys.executable, "-c", "pass"], timeout=5.0, cancel_check=lambda: True)


def test_run_managed_propagates_custom_cancel_exception_and_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CustomCancel(RuntimeError):
        pass

    stopped: list[int] = []
    real_stop = process_mod.stop

    def spy_stop(proc: subprocess.Popen[Any], *, grace: float = process_mod.DEFAULT_GRACE) -> None:
        stopped.append(proc.pid)
        real_stop(proc, grace=grace)

    monkeypatch.setattr(process_mod, "stop", spy_stop)

    calls = 0

    def check() -> None:
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise CustomCancel("user stopped")

    with pytest.raises(CustomCancel, match="user stopped"):
        run_managed(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=10.0,
            cancel_check=check,
            poll_interval=0.03,
        )

    assert len(stopped) == 1
    assert not process_mod.alive(stopped[0])


def test_assembly_silence_and_speed_failure_leave_no_partial_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ffmpeg 中途写半截文件后失败，不应留下目标缓存 WAV 或残余 .part 文件。"""
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    source = tmp_path / "src.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 100)
    opts = assembly.AssemblyOptions()
    slot = assembly.Slot(key="cue-1", ordinal=1, start_ms=0, end_ms=1000, audio=source)

    def failing_run(cmd: list[str], **kwargs: Any) -> ManagedResult:
        out_path = Path(cmd[-1])
        assert out_path.name.endswith(".part")
        assert "-f" in cmd and "wav" in cmd
        out_path.write_bytes(b"RIFF-partial-truncated-wav" * 4)
        return ManagedResult(returncode=1, stdout="", stderr="simulated encode crash")

    monkeypatch.setattr(assembly, "run_managed", failing_run)

    with pytest.raises(assembly.AssemblyError, match="生成静音段失败"):
        assembly._silence_file("ffmpeg", work_dir, 500, opts)
    assert list(work_dir.iterdir()) == []

    with pytest.raises(assembly.AssemblyError, match="第 1 段变速失败"):
        assembly._speed_file("ffmpeg", work_dir, slot, source, 1.2, opts)
    assert list(work_dir.iterdir()) == []

    target_concat = tmp_path / "concat.wav"
    with pytest.raises(assembly.AssemblyError, match="拼接音频失败"):
        assembly.concat_audio([source], target_concat, work_dir=work_dir, ffmpeg="ffmpeg")
    assert not target_concat.exists()
    assert list(work_dir.iterdir()) == []

    target_mix = tmp_path / "mix.wav"
    with pytest.raises(assembly.AssemblyError, match="混音失败"):
        assembly.mix_tracks([(source, 0.0)], target_mix, ffmpeg="ffmpeg")
    assert not target_mix.exists()
    assert list(tmp_path.glob("mix.wav.*.part")) == []


def test_assembly_atomic_publish_succeeds_without_leftover_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    opts = assembly.AssemblyOptions()

    def succeeding_run(cmd: list[str], **kwargs: Any) -> ManagedResult:
        out_path = Path(cmd[-1])
        assert out_path.name.endswith(".part")
        out_path.write_bytes(b"RIFF" + b"\x00" * 64)
        return ManagedResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(assembly, "run_managed", succeeding_run)

    result = assembly._silence_file("ffmpeg", work_dir, 300, opts)
    assert result is not None and result.is_file()
    assert result.stat().st_size == 68
    assert list(work_dir.glob("*.part")) == []


def test_loudness_stage_render_batch_cleans_unique_parts_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.producers.builtin.audiobook import loudness_stage

    source = tmp_path / "in.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 64)
    target = tmp_path / "out.wav"

    def failing_run(cmd: list[str], **kwargs: Any) -> ManagedResult:
        out_path = Path(cmd[-1])
        assert out_path.name.startswith("out.wav.") and out_path.name.endswith(".part")
        out_path.write_bytes(b"partial")
        return ManagedResult(returncode=1, stdout="", stderr="boom")

    monkeypatch.setattr(loudness_stage, "run_managed", failing_run)

    with pytest.raises(ProducerError, match="行级增益处理失败"):
        LoudnessStage._render_batch("ffmpeg", [(source, target, 1.5)])

    assert not target.exists()
    assert list(tmp_path.glob("*.part")) == []


def test_loudness_cancel_and_timeout_raise_producer_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ProducerError, match="音频处理已停止"):
        loudness._run([sys.executable, "-c", "pass"], cancelled=lambda: True)

    def timed_out(cmd: list[str], **kwargs: Any) -> ManagedResult:
        raise ProcessTimeoutError("timeout", timeout=1.0, cmd=cmd)

    monkeypatch.setattr(loudness, "run_managed", timed_out)
    with pytest.raises(ProducerError, match="FFmpeg 音频处理失败"):
        loudness._run(["ffmpeg"], cancelled=lambda: False)


def test_sapi_bridge_and_releases_handle_process_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raise_timeout(cmd: list[str], **kwargs: Any) -> ManagedResult:
        raise ProcessTimeoutError("timeout", timeout=180.0, cmd=cmd)

    monkeypatch.setattr(sapi_bridge, "run_managed", raise_timeout)
    with pytest.raises(RuntimeError, match="超时"):
        sapi_bridge._run_ps(["powershell.exe", "-Command", "Start-Sleep 5"], timeout=1)

    def raise_exec(cmd: list[str], **kwargs: Any) -> ManagedResult:
        raise ProcessExecutionError("missing", cmd=cmd)

    monkeypatch.setattr(sapi_bridge, "run_managed", raise_exec)
    with pytest.raises(RuntimeError, match="无法执行 PowerShell"):
        sapi_bridge._run_ps(["missing.exe"])

    monkeypatch.setattr(releases, "run_managed", raise_timeout)
    assert releases._git("rev-parse", "HEAD") == ""


def test_ensure_web_runs_without_shell_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = Path(__file__).resolve().parent.parent / "scripts" / "ensure_web.py"
    spec = importlib.util.spec_from_file_location("ensure_web_noshell_test", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    module.WEB = tmp_path / "web"
    module.DIST = module.WEB / "dist"
    module.INDEX = module.DIST / "index.html"
    module.DIST.mkdir(parents=True)

    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((cmd, kwargs))
        if cmd[1:] == ["run", "build"]:
            module.INDEX.write_text("<html></html>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(
        module.shutil,
        "which",
        lambda name: "C:/nodejs/npm.cmd" if name == "npm.cmd" else None,
    )
    monkeypatch.setattr(module.subprocess, "run", fake_run)

    assert module.install() == 0
    assert module.build() == 0
    assert len(calls) == 2
    for cmd, kwargs in calls:
        assert cmd[0] == "C:/nodejs/npm.cmd"
        assert kwargs.get("shell", False) is False


def test_no_duplicate_create_no_window_definitions() -> None:
    for mod in (shell, audiocpp_processes, audiocpp_runtimes):
        assert not hasattr(mod, "_CREATE_NO_WINDOW")
        assert mod.CREATE_NO_WINDOW == CREATE_NO_WINDOW
