"""后端插件启停回滚、应用停机链路、5 个生产方 shutdown() 与 dubbing 并发互斥定向测试。"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.infra import process as process_infra
from app.infra.config import load_config, update_config
from app.producers.base import ProducerError, ProducerPlugin
from app.producers.builtin.audiobook.pipeline import AudiobookService
from app.producers.builtin.audiocpp import runtime as audiocpp_runtime
from app.producers.builtin.audiocpp.runtime import RuntimeService
from app.producers.builtin.dubbing.service import DubbingService
from app.producers.builtin.realtime_chat.service import RealtimeChatService
from app.producers.builtin.voiceclean.service import VoiceCleanService, _Item, _Job
from app.producers.builtin.voiceclean.settings import VoiceCleanSettings
from app.producers.registry import discover
from app.usecase import producers as producers_uc


class _FailingPlugin(ProducerPlugin):
    key = "test_failing_producer"
    label = "测试失败插件"
    description = "构造服务时必然抛错，用于验证启用回滚。"

    def service(self, root: Path) -> Any:
        raise RuntimeError("boom during service init")

    def router(self, service: Any) -> Any:
        raise NotImplementedError


def test_set_enabled_rolls_back_to_disabled_on_init_failure(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """启用失败时应把 key 加回 producers_disabled，不能留下已启用但无服务的假象。"""
    plugin = _FailingPlugin()
    producers_uc.reset_runtimes()
    monkeypatch.setattr(producers_uc, "find", lambda key: plugin)
    update_config(lambda cfg: setattr(cfg, "producers_disabled", [plugin.key]))
    assert not producers_uc.is_enabled(plugin.key)

    with pytest.raises(RuntimeError, match="boom during service init"):
        producers_uc.set_enabled(plugin.key, True)

    disabled = load_config().producers_disabled
    assert plugin.key in disabled
    assert disabled.count(plugin.key) == 1
    assert not producers_uc.is_enabled(plugin.key)
    assert not producers_uc.runtime_for(plugin).started


def test_lifespan_calls_reset_runtimes_and_clears_recordings_once(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app 不重复清录音；_lifespan 启动清一次、退出时调用 reset_runtimes()。"""
    from app import main as app_main

    clear_calls = 0
    orig_clear = app_main.recordings.clear

    def spy_clear() -> int:
        nonlocal clear_calls
        clear_calls += 1
        return orig_clear()

    reset_calls = 0
    orig_reset = producers_uc.reset_runtimes

    def spy_reset() -> None:
        nonlocal reset_calls
        reset_calls += 1
        orig_reset()

    monkeypatch.setattr(app_main.recordings, "clear", spy_clear)
    monkeypatch.setattr(producers_uc, "reset_runtimes", spy_reset)

    app = app_main.create_app()
    assert clear_calls == 0
    create_resets = reset_calls
    assert create_resets == 1

    with TestClient(app):
        assert clear_calls == 1
        assert reset_calls == create_resets

    assert clear_calls == 1
    assert reset_calls == create_resets + 1


def test_producer_runtime_shutdown_dispatches_to_all_five_builtin_producers(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ProducerRuntime.shutdown() 与 reset_runtimes() 能调到全部 5 个内置生产方的 shutdown()。"""
    producers_uc.reset_runtimes()
    plugins = {plugin.key: plugin for plugin in discover()}
    expected = {"audiobook", "audiocpp", "dubbing", "realtime_chat", "voiceclean"}
    assert expected <= set(plugins)

    called: list[str] = []
    for key in sorted(expected):
        runtime = producers_uc.runtime_for(plugins[key])
        service = runtime.get()
        assert callable(getattr(service, "shutdown", None)), f"{key} 缺少 shutdown()"
        assert not callable(getattr(service, "stop_all", None)), f"{key} 不应被 stop_all 遮蔽"

        orig_shutdown = service.shutdown

        def wrapped(k: str = key, fn: Any = orig_shutdown) -> None:
            called.append(k)
            fn()

        monkeypatch.setattr(service, "shutdown", wrapped)

    producers_uc.reset_runtimes()
    assert set(called) == expected


def test_reset_runtimes_continues_when_one_shutdown_fails(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单个生产方 shutdown() 抛异常时，其余生产方仍须完成停机。"""
    producers_uc.reset_runtimes()
    plugins = {plugin.key: plugin for plugin in discover()}
    rt_chat = producers_uc.runtime_for(plugins["realtime_chat"])
    rt_vc = producers_uc.runtime_for(plugins["voiceclean"])

    svc_chat = rt_chat.get()
    svc_vc = rt_vc.get()
    vc_called = False

    def bad_shutdown() -> None:
        raise RuntimeError("simulated shutdown error")

    def ok_shutdown() -> None:
        nonlocal vc_called
        vc_called = True

    monkeypatch.setattr(svc_chat, "shutdown", bad_shutdown)
    monkeypatch.setattr(svc_vc, "shutdown", ok_shutdown)

    producers_uc.reset_runtimes()
    assert vc_called is True


def test_audiocpp_runtime_shutdown_and_create_no_window_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """audiocpp 复用 process.CREATE_NO_WINDOW；shutdown() 停掉托管实例与模型下载子进程。"""
    assert not hasattr(audiocpp_runtime, "_CREATE_NO_WINDOW")
    assert audiocpp_runtime.CREATE_NO_WINDOW == process_infra.CREATE_NO_WINDOW

    service = RuntimeService(tmp_path / "audiocpp", autostart=False)
    pool_stopped = False
    stopped_procs: list[Any] = []

    class _FakeProc:
        def __init__(self, name: str) -> None:
            self.name = name

        def poll(self) -> None:
            return None

    fake_proc = _FakeProc("pkg-1")
    service._model_procs["pkg-1"] = fake_proc  # type: ignore[assignment]
    service._model_jobs["pkg-1"] = {"state": "running", "message": "正在下载"}

    def fake_stop_all() -> None:
        nonlocal pool_stopped
        pool_stopped = True

    def fake_stop_process(proc: Any, *, grace: float = 3.0) -> None:
        stopped_procs.append((proc, grace))

    monkeypatch.setattr(service.pool, "stop_all", fake_stop_all)
    monkeypatch.setattr(audiocpp_runtime, "stop_process", fake_stop_process)

    service.shutdown()

    assert pool_stopped is True
    assert len(stopped_procs) == 1
    assert stopped_procs[0][0] is fake_proc
    assert service._model_procs == {}
    assert service._model_jobs["pkg-1"]["state"] == "cancelling"
    assert service._model_cancel_path("pkg-1").is_file()
    assert service._closed.is_set()


def test_audiobook_shutdown_cancels_tasks_beats_and_merges(tmp_path: Path) -> None:
    """AudiobookService.shutdown() 取消活跃 _tasks / _beats，并触发进行中合并的停止。"""

    async def run() -> None:
        service = AudiobookService(tmp_path / "audiobook")
        project = service.create("测试书", "第一章 起\n你好世界。\n")
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def runner(_job_id: str) -> None:
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        job = service._start_job(project["id"], "audio", 1, runner)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert job["id"] in service._tasks
        assert job["id"] in service._beats

        merge_stopped = threading.Event()

        class _FakeControl:
            def stop(self) -> None:
                merge_stopped.set()

        with service.output._controls_guard:
            service.output._controls[project["id"]] = _FakeControl()  # type: ignore[assignment]

        task = service._tasks[job["id"]]
        beat = service._beats[job["id"]]

        service.shutdown()
        assert service._tasks == {}
        assert service._beats == {}
        assert merge_stopped.is_set()

        await asyncio.wait_for(cancelled.wait(), timeout=2.0)
        await asyncio.gather(task, beat, return_exceptions=True)
        assert task.cancelled()
        assert beat.cancelled()
        stored = service.store.job(job["id"])
        assert stored is not None and stored["state"] == "cancelled"

    asyncio.run(run())


def test_audiobook_shutdown_from_worker_thread_cancels_loop_tasks(tmp_path: Path) -> None:
    """从非事件循环线程调用 AudiobookService.shutdown() 也能安全取消任务。"""

    async def run() -> None:
        service = AudiobookService(tmp_path / "audiobook-thread")
        project = service.create("测试书", "第一章 起\n你好世界。\n")
        started = asyncio.Event()

        async def runner(_job_id: str) -> None:
            started.set()
            await asyncio.sleep(60)

        job = service._start_job(project["id"], "analysis", 1, runner)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        task = service._tasks[job["id"]]
        beat = service._beats[job["id"]]

        await asyncio.to_thread(service.shutdown)
        await asyncio.gather(task, beat, return_exceptions=True)
        assert task.cancelled()
        assert beat.cancelled()

    asyncio.run(run())


def _seed_dubbing_project(service: DubbingService, name: str = "测试配音") -> dict[str, Any]:
    project = service.store.create_project(
        name=name,
        source_name="demo.wav",
        source_path="source.wav",
        kind="audio",
        duration_ms=2000,
    )
    service.folder(project["id"]).mkdir(parents=True, exist_ok=True)
    return project


def test_dubbing_concurrent_spawn_is_mutually_exclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一项目并发调用 _spawn() 严格互斥：仅 1 个成功，其余报 ProducerError。"""
    service = DubbingService(tmp_path / "dubbing")
    project = _seed_dubbing_project(service)
    project_id = project["id"]

    # 刻意放大 latest_job → start_job 之间的窗口，验证按项目互斥锁封住 TOCTOU 竞态。
    orig_start_job = service.store.start_job

    def slow_start_job(pid: str, kind: str, total: int = 0) -> dict[str, Any]:
        time.sleep(0.03)
        return orig_start_job(pid, kind, total)

    monkeypatch.setattr(service.store, "start_job", slow_start_job)

    release = threading.Event()
    workers = 8
    barrier = threading.Barrier(workers)
    started_jobs: list[dict[str, Any]] = []
    errors: list[ProducerError] = []
    guard = threading.Lock()

    def work(_job_id: str) -> str:
        release.wait(timeout=5.0)
        return "ok"

    def attempt() -> None:
        barrier.wait()
        try:
            job = service._spawn(project_id, "synth", 1, work)
            with guard:
                started_jobs.append(job)
        except ProducerError as exc:
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    try:
        assert len(started_jobs) == 1
        assert len(errors) == workers - 1
    finally:
        release.set()
        service.shutdown(timeout=3.0)


def test_dubbing_delete_cleans_up_project_locks(tmp_path: Path) -> None:
    """删除配音项目后，必须从 _project_locks 与 _spawn_locks 中移除该项目锁，防止泄漏。"""
    service = DubbingService(tmp_path / "dubbing-delete")
    project = _seed_dubbing_project(service)
    project_id = project["id"]

    lock = service._project_lock(project_id)
    assert project_id in service._project_locks
    assert lock is service._project_locks[project_id]

    job = service._spawn(project_id, "synth", 1, lambda _jid: "done")
    service.wait_job(job["id"], timeout=3.0)
    assert project_id in service._spawn_locks

    service.delete(project_id)
    assert project_id not in service._project_locks
    assert project_id not in service._spawn_locks


def test_dubbing_shutdown_cancels_active_jobs_and_blocks_new_spawns(tmp_path: Path) -> None:
    """DubbingService.shutdown() 请求取消活跃任务、等待线程退出，并拒绝新任务。"""
    service = DubbingService(tmp_path / "dubbing-shutdown")
    project = _seed_dubbing_project(service)
    entered = threading.Event()

    def work(job_id: str) -> str:
        entered.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if service._cancelled(job_id):
                return "stopped"
            time.sleep(0.01)
        return "timeout"

    job = service._spawn(project["id"], "transcribe", 1, work)
    assert entered.wait(timeout=2.0)

    service.shutdown(timeout=3.0)

    stored = service.store.job(job["id"])
    assert stored is not None and stored["state"] == "cancelled"
    assert service._active_jobs == {}
    with pytest.raises(ProducerError, match="正在关闭"):
        service._spawn(project["id"], "transcribe", 1, lambda _jid: "nope")


def test_voiceclean_shutdown_cancels_running_job_and_cleans_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VoiceCleanService.shutdown() 请求取消当前任务、等待线程结束并清理缓存。"""
    service = VoiceCleanService(tmp_path / "voiceclean", lambda: VoiceCleanSettings())
    item1_entered = threading.Event()
    allow_item1_finish = threading.Event()

    def fake_process(job: _Job, item: _Item) -> None:
        if item.index == 0:
            item1_entered.set()
            allow_item1_finish.wait(timeout=2.0)
            item.state = "done"
        else:
            item.state = "done"

    monkeypatch.setattr(service, "_process", fake_process)

    job_folder = tmp_path / "voiceclean" / "jobs" / "j1"
    job_folder.mkdir(parents=True, exist_ok=True)
    job = _Job(
        id="j1",
        folder=job_folder,
        scope={"kind": "file"},
        steps=[],
        items=[
            _Item(index=0, voice_id="v", voice="v", file="a.wav", source="a.wav"),
            _Item(index=1, voice_id="v", voice="v", file="b.wav", source="b.wav"),
        ],
    )
    thread = threading.Thread(target=service._work, args=(job,), daemon=True)
    with service._lock:
        service._job = job
        service._thread = thread
        service._models_cache = [{"id": "m1"}]
        service._package_done_at["pkg:1"] = time.monotonic()
    thread.start()
    assert item1_entered.wait(timeout=2.0)

    # 放行第一条，确保 shutdown 在条与条之间生效并把整批收成 cancelled。
    threading.Timer(0.03, allow_item1_finish.set).start()
    service.shutdown(timeout=3.0)

    assert job.cancel.is_set()
    assert not thread.is_alive()
    assert job.state == "cancelled"
    assert service._thread is None
    assert service._models_cache is None
    assert service._library_cache is None
    assert service._package_done_at == {}


def test_realtime_chat_shutdown_releases_cached_state(tmp_path: Path) -> None:
    """RealtimeChatService.shutdown() 释放内存缓存会话，同时保留磁盘状态文件。"""
    service = RealtimeChatService(tmp_path / "realtime_chat")
    state = service.state()
    state["llm_model"] = "test-model"
    service.save(state)
    assert service._state is not None

    service.shutdown()
    assert service._state is None
    assert service.state_path.is_file()
    # 停机后再新建/重载仍能从磁盘读出已保存状态
    assert service.state()["llm_model"] == "test-model"


def test_dubbing_spawn_rolls_back_job_if_shutdown_races_after_start_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shutdown() 落在 start_job() 与登记 _active_jobs 之间时，不启线程且把任务标为 cancelled。"""
    service = DubbingService(tmp_path / "dubbing-shutdown-race")
    project = _seed_dubbing_project(service)
    created_ids: list[str] = []
    work_called = False
    orig_start_job = service.store.start_job

    def racing_start_job(pid: str, kind: str, total: int = 0) -> dict[str, Any]:
        job = orig_start_job(pid, kind, total)
        created_ids.append(job["id"])
        # 模拟停机正好在写库之后、进入 _jobs_guard 之前触发。
        service.shutdown(timeout=1.0)
        return job

    def work(_job_id: str) -> str:
        nonlocal work_called
        work_called = True
        return "should not run"

    monkeypatch.setattr(service.store, "start_job", racing_start_job)

    with pytest.raises(ProducerError, match="正在关闭"):
        service._spawn(project["id"], "synth", 1, work)

    assert not work_called
    assert service._active_jobs == {}
    assert len(created_ids) == 1
    stored = service.store.job(created_ids[0])
    assert stored is not None
    assert stored["state"] == "cancelled"
    assert stored["message"] == "服务关闭"


def test_dubbing_spawn_rejects_deleted_project_and_cleans_spawn_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """delete() 与 _spawn() 并发以及删后再 _spawn()，均不产生孤儿任务且不泄漏锁。"""
    service = DubbingService(tmp_path / "dubbing-delete-race")
    project = _seed_dubbing_project(service)
    project_id = project["id"]
    deleting = threading.Event()
    proceed_delete = threading.Event()
    orig_delete_project = service.store.delete_project

    def slow_delete_project(pid: str) -> None:
        deleting.set()
        proceed_delete.wait(timeout=3.0)
        orig_delete_project(pid)

    monkeypatch.setattr(service.store, "delete_project", slow_delete_project)

    spawn_error: list[BaseException] = []
    work_ran = False

    def work(_jid: str) -> str:
        nonlocal work_ran
        work_ran = True
        return "orphan"

    delete_thread = threading.Thread(target=service.delete, args=(project_id,))
    delete_thread.start()
    assert deleting.wait(timeout=2.0)

    def try_spawn() -> None:
        try:
            service._spawn(project_id, "synth", 1, work)
        except BaseException as exc:  # noqa: BLE001
            spawn_error.append(exc)

    spawn_thread = threading.Thread(target=try_spawn)
    spawn_thread.start()
    time.sleep(0.03)
    proceed_delete.set()

    delete_thread.join(timeout=3.0)
    spawn_thread.join(timeout=3.0)

    assert len(spawn_error) == 1
    assert isinstance(spawn_error[0], ProducerError)
    assert not work_ran
    assert service.store.latest_job(project_id) is None
    assert project_id not in service._spawn_locks
    assert project_id not in service._project_locks

    # 删除之后再次调用 _spawn() 也不得留下锁字典残留
    with pytest.raises(ProducerError, match="已被删除"):
        service._spawn(project_id, "synth", 1, work)
    assert project_id not in service._spawn_locks


def test_audiocpp_modelscope_install_stops_process_if_shutdown_races_during_popen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_install_from_modelscope() 挂 guard_child；Popen 期间遇 shutdown 则立刻收掉子进程。"""
    service = RuntimeService(tmp_path / "audiocpp-ms-race", autostart=False)
    fake_manager = tmp_path / "bin" / "tools" / "model_manager_v2.py"
    fake_manager.parent.mkdir(parents=True, exist_ok=True)
    fake_manager.write_text("# stub\n", encoding="utf-8")

    guarded: list[Any] = []
    stopped: list[Any] = []
    stdout_closed = False

    class _FakeStdout:
        def close(self) -> None:
            nonlocal stdout_closed
            stdout_closed = True

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = _FakeStdout()

        def poll(self) -> None:
            return None

    fake_proc = _FakeProc()

    def racing_popen(*_args: Any, **_kwargs: Any) -> Any:
        # 模拟停机正好在第一次解锁后、Popen 返回前发生
        service.shutdown()
        return fake_proc

    monkeypatch.setattr(service, "_model_manager", lambda: fake_manager)
    monkeypatch.setattr(service, "_manager_args", lambda cmd, pkg: ["python", cmd, pkg])
    monkeypatch.setattr(audiocpp_runtime.subprocess, "Popen", racing_popen)
    monkeypatch.setattr(audiocpp_runtime, "guard_child", lambda proc: guarded.append(proc) or True)
    monkeypatch.setattr(
        audiocpp_runtime, "stop_process", lambda proc, *, grace=3.0: stopped.append((proc, grace))
    )

    with pytest.raises(ProducerError, match="正在关闭"):
        service._install_from_modelscope("pkg-race")

    assert guarded == [fake_proc]
    assert len(stopped) == 1 and stopped[0][0] is fake_proc
    assert stdout_closed is True
    assert service._model_procs == {}
    assert service._model_jobs["pkg-race"]["state"] == "cancelled"

    # 停机后再次发起应在前置锁内直接拒绝，不再调用 Popen
    popen_again = False

    def fail_popen(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal popen_again
        popen_again = True
        return fake_proc

    monkeypatch.setattr(audiocpp_runtime.subprocess, "Popen", fail_popen)
    with pytest.raises(ProducerError, match="正在关闭"):
        service._install_from_modelscope("pkg-after")
    assert not popen_again


def test_audiocpp_start_stops_instance_if_shutdown_races_during_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """start() 在 pool.spawn() 期间遇 shutdown() 应立刻 stop 该端口并抛错，不泄漏托管实例。"""
    from app.producers.builtin.audiocpp.processes import Instance

    service = RuntimeService(tmp_path / "audiocpp-start-race", autostart=False)
    fake_exe = tmp_path / "audiocpp_server.exe"
    fake_exe.write_bytes(b"stub")
    target = Instance(port=18123, model="demo", label="Demo", family="demo")

    stopped_ports: list[int] = []
    handle_closed = False
    wait_called = False

    class _FakeHandle:
        def close(self) -> None:
            nonlocal handle_closed
            handle_closed = True

    def racing_spawn(_exe: Path, _cfg: Path, _env: dict[str, str]) -> tuple[Any, Any]:
        service.shutdown()
        return object(), _FakeHandle()

    monkeypatch.setattr(service, "exe", lambda: (fake_exe, "builtin"))
    monkeypatch.setattr(service, "instances", lambda: (target,))
    monkeypatch.setattr(service.pool, "probe", lambda _port: (False, 0))
    monkeypatch.setattr(service.pool, "port_open", lambda _port: False)
    monkeypatch.setattr(service, "_config_for", lambda _item, _inst: tmp_path / "cfg.json")
    monkeypatch.setattr(service.pool, "spawn", racing_spawn)
    monkeypatch.setattr(service.pool, "stop", lambda port: stopped_ports.append(port))

    def fake_wait_ready(_port: int, timeout: float = 10.0) -> bool:
        nonlocal wait_called
        wait_called = True
        return True

    monkeypatch.setattr(service.pool, "wait_ready", fake_wait_ready)

    with pytest.raises(ProducerError, match="正在关闭"):
        service.start(target.port)

    assert stopped_ports == [target.port]
    assert handle_closed is True
    assert not wait_called

    # 停机后再调 start() 直接在入口拒绝
    with pytest.raises(ProducerError, match="正在关闭"):
        service.start(target.port)


def test_voiceclean_run_rejects_on_shutdown_and_cleans_job_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VoiceCleanService.run() 遇并发 shutdown() 拒单时须清理已建任务目录且不启线程。"""
    service = VoiceCleanService(tmp_path / "voiceclean-race", lambda: VoiceCleanSettings())
    monkeypatch.setattr(service, "_running_models", lambda *, fresh=False: [])
    monkeypatch.setattr(service, "_runtime", lambda: None)

    def racing_resolve(_scope: dict[str, Any]) -> tuple[list[_Item], dict[str, Any]]:
        # 模拟停机发生在耗时解析期间（首次校验通过之后、二次锁校验之前）
        service.shutdown()
        return (
            [_Item(index=0, voice_id="file:x", voice="a.wav", file="a.wav", source="a.wav", trimmed=True)],
            {"kind": "file", "file": "a.wav"},
        )

    monkeypatch.setattr(service, "_resolve", racing_resolve)

    with pytest.raises(ProducerError, match="正在关闭"):
        service.run({"kind": "file"}, [{"key": "normalize", "enabled": True}])

    assert service._job is None
    assert service._thread is None
    jobs_dir = tmp_path / "voiceclean-race" / "jobs"
    assert not jobs_dir.exists() or list(jobs_dir.iterdir()) == []

    # 已关闭状态下入口直接拒绝
    with pytest.raises(ProducerError, match="正在关闭"):
        service.run({"kind": "file"}, [{"key": "normalize", "enabled": True}])

