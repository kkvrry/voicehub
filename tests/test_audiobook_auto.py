"""有声书一键执行编排器与边界测试。

覆盖核心场景：
- 无对白书只确认一颗旁白即可端到端跑通至合并完成，且再次调用幂等跳过；
- 无对白书使用旁白随机策略自动挑音色跑通；
- 有对白书缺角色音色时停在 ``blocked``；
- 字幕项目跳过分章与拆句、保留原字幕时间码；
- 破坏性动作未放行被 409 拦下，放行后可执行；
- 逐行音频遇到引擎停机或单行失败（子任务自身落 ``done``）时停手不进合并；
- 合并进行中取消父任务及时打断同步合并线程；
- ``interrupted`` 之后续跑只补剩余环节，不重做已完成行；
- 同一 ``Idempotency-Key`` 重放返回同一父任务，内容变化返回 409 冲突；
- 老库结构升级迁移兼容。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.domain.models import Voice
from app.engines.base import Capabilities, EngineError, SynthesisResult
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.pipeline import AudiobookService
from app.producers.builtin.audiobook.settings import AudiobookSettings
from app.usecase import engines as engines_uc
from app.usecase import gateway


class _FakeLibrary:
    def __init__(self, voices: list[Voice]) -> None:
        self._by_id = {v.id: v for v in voices}

    def list_voices(self) -> list[Voice]:
        return list(self._by_id.values())

    def list(self) -> list[Voice]:
        return self.list_voices()

    def get_voice(self, voice_id: str) -> Voice:
        if voice_id not in self._by_id:
            from app.usecase.library import LibraryError

            raise LibraryError("音色不存在。", code="voice_not_found", status=404)
        return self._by_id[voice_id]

    def get(self, voice_id: str) -> Voice:
        return self.get_voice(voice_id)

    def sample_path(self, voice_id: str, file: str) -> Path:
        return Path(file)


class _FakeEngine:
    key = "fake_tts"
    label = "Fake TTS"

    def capabilities(self) -> Capabilities:
        return Capabilities(kind="local", voice_listing=True, reference_audio=True)

    def readiness(self, cfg: Any) -> str:
        return ""

    def identity(self) -> str:
        return "fake-v1"

    def mark_map(self) -> dict[str, str]:
        return {}

    def configured_concurrency(self, cfg: Any) -> int:
        return 2


def _wav_bytes() -> bytes:
    """最小合法 WAV 头 + 静音 PCM（避免写盘为空文件）。"""
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    return buf.getvalue()


def _make_voice(vid: str = "fake_tts:v1", name: str = "旁白一号") -> Voice:
    return Voice(
        id=vid,
        source="fake_tts",
        name=name,
        display=name,
        payload={"voice_id": "v1"},
    )


def _patch_fake_env(monkeypatch: pytest.MonkeyPatch, *, synth_hook: Any = None) -> tuple[_FakeEngine, _FakeLibrary]:
    engine = _FakeEngine()
    voice = _make_voice()
    library = _FakeLibrary([voice])

    monkeypatch.setattr(engines_uc, "active_engines", lambda: {engine.key: engine})
    monkeypatch.setattr(engines_uc, "detect_engine", lambda k: engine if k == engine.key else None)
    monkeypatch.setattr(engines_uc, "settings_for", lambda e: None)
    monkeypatch.setattr(
        engines_uc,
        "engine_choices",
        lambda: [{"key": engine.key, "label": engine.label, "available": True}],
    )
    from app.domain.channel import CHANNEL_OWN, VoiceChannel

    monkeypatch.setattr(engines_uc, "channel_of", lambda e: VoiceChannel(mode=CHANNEL_OWN))

    wav = _wav_bytes()

    async def fake_synthesize(*args: Any, **kwargs: Any) -> SynthesisResult:
        if synth_hook is not None:
            return await synth_hook(*args, **kwargs)
        return SynthesisResult(audio=wav, format="wav", engine=engine.key)

    monkeypatch.setattr(gateway, "synthesize", fake_synthesize)
    return engine, library


def _patch_fake_merge(
    svc: AudiobookService,
    *,
    calls: list[str] | None = None,
    block_event: threading.Event | None = None,
    started_event: threading.Event | None = None,
) -> None:
    """用轻量假合并替掉 ffmpeg，同时复用 MergeStage 锁、取消与签名写回。"""

    def fake_merge_one(
        project_id: str,
        chapter_id: str,
        control: Any,
        *,
        force: bool = False,
        batch: Any = None,
    ) -> dict[str, Any]:
        if started_event is not None:
            started_event.set()
        if block_event is not None:
            deadline = time.monotonic() + 5.0
            while not block_event.is_set() and time.monotonic() < deadline:
                control.check()
                time.sleep(0.02)
        control.check()
        if calls is not None:
            calls.append(chapter_id)
        chapter = svc.store.chapter(project_id, chapter_id) or {}
        if chapter.get("stage") == "merged" and chapter.get("audio") and not force:
            return {"skipped": True}
        out = svc.project_folder(project_id) / "merged" / f"{chapter_id}.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_wav_bytes())
        svc.store.set_chapter_stage(chapter_id, "merged", f"merged/{chapter_id}.wav")
        svc.store.set_chapter_merge_sig(chapter_id, "")
        control.check()
        return {"skipped": False}

    svc.output._merge = fake_merge_one  # type: ignore[method-assign]


async def _wait_auto_done(svc: AudiobookService, job_id: str, timeout: float = 8.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = svc.store.job(job_id) or {}
        if job.get("state") not in ("running", "cancelling"):
            job["plan"] = json.loads(job.get("plan") or "{}")
            return job
        await asyncio.sleep(0.03)
    raise AssertionError(f"auto job {job_id} did not finish within {timeout}s")


def test_no_dialogue_book_runs_end_to_end_and_replays_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无对白书只确认一颗旁白即一键跑通到合并完成；同键重放与二次续跑不重做。"""
    _, library = _patch_fake_env(monkeypatch)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)
    merge_calls: list[str] = []
    _patch_fake_merge(svc, calls=merge_calls)

    project_id = svc.create("无对白样书", "第一章 序幕\n今天天气不错。风很轻。")["id"]
    svc.save_policy(
        project_id,
        {
            "version": 1,
            "dialogue": False,
            "narrator": {
                "strategy": "voice",
                "engine": "fake_tts",
                "voice_id": "fake_tts:v1",
                "voice_name": "旁白一号",
            },
            "qc": {"strategy": "off"},
        },
    )

    plan = svc.auto_plan(project_id)
    assert plan["ready"] is True
    assert plan["needs"]["dialogue"] is False
    assert plan["needs"]["voices_required"] == 1

    async def scenario() -> None:
        job = svc.start_auto(project_id, library=library, idempotency_key="idem-book-1")
        # 同一幂等键重放返回同一父任务，不重起
        replayed = svc.start_auto(project_id, library=library, idempotency_key="idem-book-1")
        assert replayed["id"] == job["id"]

        # 同一键不同请求体 → 409 idempotency_key_conflict
        with pytest.raises(ProducerError) as conflict_exc:
            svc.start_auto(
                project_id,
                library=library,
                idempotency_key="idem-book-1",
                body={"extra": 1},
            )
        assert conflict_exc.value.code == "idempotency_key_conflict"
        assert conflict_exc.value.status == 409

        ended = await _wait_auto_done(svc, job["id"])
        assert ended["state"] == "done", f"{ended.get('message')} | {ended.get('plan')}"
        assert ended["plan"]["status"] == "done"
        assert len(merge_calls) == 1

        detail = svc.detail(project_id)
        steps = {s["key"]: s for s in detail["steps"]}
        assert steps["analysis"]["state"] == "na"
        assert steps["audio"]["state"] == "done"
        assert steps["merge"]["state"] == "done"
        assert detail["auto_job"]["id"] == job["id"]
        assert detail["auto_job"]["status"] == "done"

        # 再次一键执行（新幂等键）：所有步全部跳过，不再触发合并
        job2 = svc.start_auto(project_id, library=library, idempotency_key="idem-book-2")
        ended2 = await _wait_auto_done(svc, job2["id"])
        assert ended2["state"] == "done"
        assert len(merge_calls) == 1

    asyncio.run(scenario())


def test_no_dialogue_book_with_random_narrator_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旁白策略选 random 时自动从音色池挑一颗并跑通。"""
    _, library = _patch_fake_env(monkeypatch)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)
    _patch_fake_merge(svc)

    project_id = svc.create("随机旁白", "第一章 开篇\n雨下了一夜。")["id"]
    svc.save_policy(
        project_id,
        {
            "version": 1,
            "dialogue": False,
            "narrator": {"strategy": "random", "scope": ["all"]},
            "qc": {"strategy": "off"},
        },
    )

    async def scenario() -> None:
        job = svc.start_auto(project_id, library=library)
        ended = await _wait_auto_done(svc, job["id"])
        assert ended["state"] == "done", f"{ended.get('message')} | {ended.get('plan')}"
        assert svc.store.voice_map(project_id)["旁白"]["voice_id"] == "fake_tts:v1"

    asyncio.run(scenario())


def test_dialogue_book_missing_role_voice_stops_at_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有对白书且角色策略为 manual 时，缺少角色音色直接预检拦截或在音色步停在 blocked。"""
    _, library = _patch_fake_env(monkeypatch)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)

    project_id = svc.create("有对白书", "第一章\n“你好。”")["id"]
    svc.store.replace_chapters(project_id, [("第一章", "“你好。”")])
    cid = svc.store.chapters(project_id)[0]["id"]
    svc.store.replace_rows(
        cid,
        [
            {"text": "旁白句。", "kind": "narration", "speaker": "旁白"},
            {"text": "“你好。”", "kind": "dialogue", "speaker": "张三", "status": "analyzed"},
        ],
    )
    svc.store.set_voice(project_id, "旁白", "fake_tts", "fake_tts:v1", "旁白一号")

    svc.save_policy(
        project_id,
        {
            "version": 1,
            "dialogue": True,
            "narrator": {"strategy": "keep"},
            "roles": {"strategy": "manual"},
            "qc": {"strategy": "off"},
        },
    )
    plan = svc.auto_plan(project_id)
    assert plan["ready"] is False
    assert any(item["key"] == "张三" for item in plan["needs"]["voices_missing"])

    with pytest.raises(ProducerError) as exc:
        svc.start_auto(project_id, library=library)
    assert exc.value.code == "auto_blocked"


def test_subtitle_project_skips_chapters_and_sentences_preserving_timestamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """字幕项目永不触发分章或重拆句，原字幕 start_ms / end_ms 完整保留。"""
    _, library = _patch_fake_env(monkeypatch)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)
    _patch_fake_merge(svc)

    project_id = svc.store.create_project("测试字幕", "", [("字幕", "")], kind="subtitle")
    cid = svc.store.chapters(project_id)[0]["id"]
    svc.store.replace_rows(
        cid,
        [
            {
                "text": "第一句字幕。",
                "kind": "narration",
                "speaker": "旁白",
                "start_ms": 1000,
                "end_ms": 2500,
            }
        ],
    )
    svc.save_policy(
        project_id,
        {
            "version": 1,
            "narrator": {
                "strategy": "voice",
                "engine": "fake_tts",
                "voice_id": "fake_tts:v1",
                "voice_name": "旁白一号",
            },
            "qc": {"strategy": "off"},
        },
    )

    async def scenario() -> None:
        job = svc.start_auto(project_id, library=library)
        ended = await _wait_auto_done(svc, job["id"])
        assert ended["state"] == "done", f"{ended.get('message')} | {ended.get('plan')}"
        step_keys = [s["key"] for s in ended["plan"]["steps"]]
        assert "chapters" not in step_keys
        assert "sentences" not in step_keys
        rows = svc.store.rows(cid)
        assert len(rows) == 1
        assert rows[0]["start_ms"] == 1000
        assert rows[0]["end_ms"] == 2500

    asyncio.run(scenario())


def test_audio_engine_halt_stops_before_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """引擎停机时 audio 子任务仍落 done，但编排器重算步骤发现未齐必须停在 blocked、不合并。"""

    async def failing_synth(*args: Any, **kwargs: Any) -> SynthesisResult:
        raise EngineError("引擎离线", code="engine_unreachable")

    _, library = _patch_fake_env(monkeypatch, synth_hook=failing_synth)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)
    merge_calls: list[str] = []
    _patch_fake_merge(svc, calls=merge_calls)

    project_id = svc.create("引擎停机测试", "第一章\n一段话。")["id"]
    svc.save_policy(
        project_id,
        {
            "version": 1,
            "dialogue": False,
            "narrator": {
                "strategy": "voice",
                "engine": "fake_tts",
                "voice_id": "fake_tts:v1",
                "voice_name": "旁白一号",
            },
            "qc": {"strategy": "off"},
        },
    )

    async def scenario() -> None:
        job = svc.start_auto(project_id, library=library)
        ended = await _wait_auto_done(svc, job["id"])
        assert ended["state"] == "failed"
        assert ended["plan"]["status"] == "blocked"
        assert ended["plan"]["blocked"]["step"] == "audio"
        assert merge_calls == []

    asyncio.run(scenario())


def test_cancel_during_merge_interrupts_merge_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """合并进行中取消父任务，应立即联带触发 output.cancel 并进入 cancelled。"""
    _, library = _patch_fake_env(monkeypatch)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)
    started = threading.Event()
    release = threading.Event()
    _patch_fake_merge(svc, block_event=release, started_event=started)

    project_id = svc.create("取消合并测试", "第一章\n一句正文。")["id"]
    svc.save_policy(
        project_id,
        {
            "version": 1,
            "dialogue": False,
            "narrator": {
                "strategy": "voice",
                "engine": "fake_tts",
                "voice_id": "fake_tts:v1",
                "voice_name": "旁白一号",
            },
            "qc": {"strategy": "off"},
        },
    )

    async def scenario() -> None:
        job = svc.start_auto(project_id, library=library)
        # 等进入同步合并线程
        deadline = time.monotonic() + 5.0
        while not started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert started.is_set()
        svc.cancel_job(job["id"])
        ended = await _wait_auto_done(svc, job["id"])
        assert ended["state"] == "cancelled"
        assert ended["plan"]["status"] == "cancelled"

    asyncio.run(scenario())


def test_interrupted_auto_resumes_only_remaining_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """父任务中断后再次一键继续，已完成行命中指纹跳过，仅补剩余行并完成合并。"""
    synth_texts: list[str] = []
    wav = _wav_bytes()

    async def counting_synth(*args: Any, **kwargs: Any) -> SynthesisResult:
        req = kwargs.get("request") or (args[2] if len(args) > 2 else None)
        text = kwargs.get("text") or getattr(req, "text", "")
        synth_texts.append(str(text))
        return SynthesisResult(audio=wav, format="wav", engine="fake_tts")

    _, library = _patch_fake_env(monkeypatch, synth_hook=counting_synth)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)
    _patch_fake_merge(svc)

    project_id = svc.create("断点续跑", "第一章\n第一句。\n第二句。")["id"]
    svc.store.replace_chapters(project_id, [("第一章", "第一句。\n第二句。")])
    cid = svc.store.chapters(project_id)[0]["id"]
    svc.store.replace_rows(
        cid,
        [
            {"text": "第一句。", "kind": "narration", "speaker": "旁白"},
            {"text": "第二句。", "kind": "narration", "speaker": "旁白"},
        ],
    )
    svc.store.set_split_options(project_id, mode="rule", dialogue=False, quote="cn_double", max_chars=200)
    svc.store.set_voice(project_id, "旁白", "fake_tts", "fake_tts:v1", "旁白一号")
    svc.save_policy(
        project_id,
        {
            "version": 1,
            "dialogue": False,
            "narrator": {"strategy": "keep"},
            "qc": {"strategy": "off"},
        },
    )

    # 先手工生成第一行，模拟崩溃前已跑完一半，并留一条 interrupted 父任务
    rows = svc.store.rows(cid)

    async def scenario() -> None:
        await svc.retry_row(project_id, rows[0]["id"], library)
        assert synth_texts == ["第一句。"]
        old = svc.store.create_job(project_id, "auto", 4, exclusive=False)
        svc.store.update_job(old["id"], state="interrupted", message="进程退出")

        job = svc.start_auto(project_id, library=library)
        ended = await _wait_auto_done(svc, job["id"])
        assert ended["state"] == "done", f"{ended.get('message')} | {ended.get('plan')}"
        # 第一句跳过，只合成第二句
        assert synth_texts == ["第一句。", "第二句。"]

    asyncio.run(scenario())


def test_legacy_database_migrates_policy_parent_id_plan_and_auto_requests(tmp_path: Path) -> None:
    """老库缺少 policy / parent_id / plan / auto_requests 时初始化自动迁移。"""
    root = tmp_path / "legacy"
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "projects.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE chapters (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                title TEXT NOT NULL, text TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'chapters',
                audio TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
            );
            CREATE TABLE rows (
                id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                kind TEXT NOT NULL DEFAULT 'narration', speaker TEXT NOT NULL DEFAULT '',
                text TEXT NOT NULL, emotion TEXT NOT NULL DEFAULT '',
                audio TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'text'
            );
            CREATE TABLE voices (
                project_id TEXT NOT NULL, speaker TEXT NOT NULL,
                engine TEXT NOT NULL DEFAULT '', voice_id TEXT NOT NULL DEFAULT '',
                voice_name TEXT NOT NULL DEFAULT '', PRIMARY KEY (project_id, speaker)
            );
            CREATE TABLE chapter_voices (
                project_id TEXT NOT NULL, chapter_id TEXT NOT NULL,
                engine TEXT NOT NULL DEFAULT '', voice_id TEXT NOT NULL DEFAULT '',
                voice_name TEXT NOT NULL DEFAULT '', PRIMARY KEY (project_id, chapter_id)
            );
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'running', total INTEGER NOT NULL DEFAULT 0,
                done INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '', cancel_requested INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    svc = AudiobookService(root, lambda: AudiobookSettings())
    with svc.store.session() as check:
        pcols = {r["name"] for r in check.execute("PRAGMA table_info(projects)")}
        jcols = {r["name"] for r in check.execute("PRAGMA table_info(jobs)")}
        tables = {
            r["name"]
            for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "policy" in pcols
    assert {"parent_id", "plan"}.issubset(jcols)
    assert "auto_requests" in tables


def test_policy_defaults_follow_prior_split_options_and_preview_does_not_persist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """前序未按对话符拆句或改回无对白时，预检默认跟随前序选项且草稿预览不落库。"""
    _, library = _patch_fake_env(monkeypatch)
    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False))
    svc.attach_library(library)

    project_id = svc.create("前序跟随样书", "第一章\n他说：“你好。”\n天色渐暗。")["id"]
    svc.split_project(project_id, "")
    svc.save_split_options(
        project_id,
        {"mode": "rule", "dialogue": False, "quote": "cn_double", "max_chars": 200},
    )
    svc.split_sentences(project_id, "all")

    # 尚未确认方针：needs.dialogue 跟随前序 split_dialogue=False
    plan = svc.auto_plan(project_id)
    assert plan["policy_confirmed"] is False
    assert plan["policy"]["dialogue"] is None
    assert plan["needs"]["dialogue"] is False
    assert plan["destructive"] == []

    # 草稿只读预检不污染 projects.policy
    draft = svc.auto_plan(
        project_id,
        draft_policy={"version": 1, "dialogue": False, "narrator": {"strategy": "random"}},
    )
    assert draft["policy_confirmed"] is True
    assert draft["needs"]["dialogue"] is False
    assert draft["ready"] is True
    assert svc.get_policy(project_id)["confirmed"] is False

    # 已保存有对白方针后，若用户手动回到拆句步骤关闭对白识别，方针同步跟随
    svc.save_policy(project_id, {"version": 1, "dialogue": True, "narrator": {"strategy": "keep"}})
    assert svc.get_policy(project_id)["policy"]["dialogue"] is True

    svc.save_split_options(
        project_id,
        {"mode": "none", "dialogue": True, "quote": "cn_double", "max_chars": 200},
    )
    synced = svc.get_policy(project_id)
    assert synced["policy"]["dialogue"] is False
    assert svc.auto_plan(project_id)["needs"]["dialogue"] is False
    assert svc.auto_plan(project_id)["destructive"] == []
