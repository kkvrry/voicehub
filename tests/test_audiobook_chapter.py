"""有声书按章执行：单章分析、单章合成、本章一键流水线与断点续跑。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.models import Voice
from app.engines.base import Capabilities, SynthesisResult
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.api import build_router
from app.producers.builtin.audiobook.pipeline import AudiobookService
from app.producers.builtin.audiobook.settings import AudiobookSettings
from app.usecase import engines as engines_uc
from app.usecase import gateway

BOOK_TEXT = (
    "第一章 甲\n他推门。\n“你来了。”\n“坐吧。”老人说道。\n\n"
    "第二章 乙\n她抬头。\n“好久不见。”\n"
)


class _FakeLibrary:
    def __init__(self, voices: list[Voice]) -> None:
        self._by_id = {v.id: v for v in voices}

    def list_voices(self) -> list[Voice]:
        return list(self._by_id.values())

    def list(self) -> list[Voice]:
        return self.list_voices()

    def get_voice(self, voice_id: str) -> Voice:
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


def _patch_fake_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_text: str = "",
) -> tuple[_FakeLibrary, dict[str, Any]]:
    engine = _FakeEngine()
    voice = _make_voice()
    library = _FakeLibrary([voice])
    stats: dict[str, Any] = {"synth": 0, "llm": 0, "fail_text": fail_text}

    monkeypatch.setattr(engines_uc, "active_engines", lambda: {engine.key: engine})
    monkeypatch.setattr(engines_uc, "detect_engine", lambda k: engine if k == engine.key else None)
    monkeypatch.setattr(engines_uc, "settings_for", lambda e: None)
    monkeypatch.setattr(engines_uc, "channel_of", lambda e: None)

    from app.domain.channel import CHANNEL_OWN, VoiceChannel

    monkeypatch.setattr(engines_uc, "channel_of", lambda e: VoiceChannel(mode=CHANNEL_OWN))

    wav = _wav_bytes()

    async def fake_synthesize(*args: Any, **kwargs: Any) -> SynthesisResult:
        text = str(kwargs.get("text") or "")
        if stats["fail_text"] and stats["fail_text"] in text:
            raise RuntimeError(f"模拟合成失败：{stats['fail_text']}")
        stats["synth"] += 1
        return SynthesisResult(audio=wav, format="wav", engine=engine.key)

    monkeypatch.setattr(gateway, "synthesize", fake_synthesize)

    async def fake_chat(body: dict[str, Any]) -> dict[str, Any]:
        stats["llm"] += 1
        content = body["messages"][1]["content"]
        payload = json.loads(content.rsplit("对白行：", 1)[1])
        return {
            "text": json.dumps(
                {
                    "rows": [
                        {"i": item["i"], "speaker": "林舟", "emotion": "平静"}
                        for item in payload
                    ]
                },
                ensure_ascii=False,
            )
        }

    monkeypatch.setattr("app.usecase.llm.chat", fake_chat)
    return library, stats


def _patch_fake_merge(svc: AudiobookService, calls: list[str]) -> None:
    def fake_merge_one(
        project_id: str,
        chapter_id: str,
        control: Any,
        *,
        force: bool = False,
        batch: Any = None,
    ) -> dict[str, Any]:
        control.check()
        chapter = svc.store.chapter(project_id, chapter_id) or {}
        if chapter.get("stage") == "merged" and chapter.get("audio") and not force:
            return {"skipped": True}
        calls.append(chapter_id)
        out = svc.project_folder(project_id) / "merged" / f"{chapter_id}.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_wav_bytes())
        svc.store.set_chapter_stage(chapter_id, "merged", f"merged/{chapter_id}.wav")
        control.check()
        return {"skipped": False}

    svc.output._merge = fake_merge_one  # type: ignore[method-assign]


def _make_service(tmp_path: Path) -> AudiobookService:
    svc = AudiobookService(
        tmp_path / "producer", lambda: AudiobookSettings(qc_enabled=False)
    )
    return svc


def _two_chapters(svc: AudiobookService) -> tuple[str, str, str]:
    project_id = svc.create("按章样书", BOOK_TEXT)["id"]
    svc.split_project(project_id, "general")
    svc.split_sentences(project_id)
    chapters = svc.store.chapters(project_id)
    assert len(chapters) == 2
    return project_id, str(chapters[0]["id"]), str(chapters[1]["id"])


def _dialogue_speakers(svc: AudiobookService, chapter_id: str) -> list[str]:
    return [
        str(row["speaker"] or "")
        for row in svc.store.rows(chapter_id)
        if row["speaker"] not in ("", "旁白")
    ]


async def _wait_job(svc: AudiobookService, job_id: str, timeout: float = 8.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = svc.store.job(job_id) or {}
        if job.get("state") not in ("running", "cancelling"):
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"job {job_id} 超时未结束")


def test_chapter_analysis_only_touches_target_chapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library, stats = _patch_fake_env(monkeypatch)
    svc = _make_service(tmp_path)
    svc.attach_library(library)
    pid, c1, c2 = _two_chapters(svc)

    with pytest.raises(ProducerError, match="章节不存在"):
        svc.start_analysis(pid, chapter_id="missing-chapter", pending_only=True)

    async def scenario() -> None:
        job = svc.start_analysis(pid, chapter_id=c1, pending_only=True)
        ended = await _wait_job(svc, job["id"])
        assert ended["state"] == "done", ended.get("message")

    asyncio.run(scenario())
    assert _dialogue_speakers(svc, c1) == ["林舟", "林舟"]
    assert _dialogue_speakers(svc, c2) == ["对话"]
    assert stats["llm"] == 1

    # 本章再点一次：没有待标注行时直接说明，不发 LLM 请求。
    with pytest.raises(ProducerError, match="没有待标注"):
        svc.start_analysis(pid, chapter_id=c1, pending_only=True)
    assert stats["llm"] == 1


def test_chapter_audio_blocks_unassigned_and_synthesizes_only_target_chapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library, stats = _patch_fake_env(monkeypatch)
    svc = _make_service(tmp_path)
    svc.attach_library(library)
    pid, c1, c2 = _two_chapters(svc)

    svc.store.set_voice(pid, "旁白", "fake_tts", "fake_tts:v1", "旁白一号")
    for row in svc.store.rows(c1):
        if row["speaker"] == "对话":
            svc.store.set_row_annotation(row["id"], "林舟", "平静")

    async def scenario() -> None:
        with pytest.raises(ProducerError, match="没有分配音色"):
            await svc.chapter.start_audio(pid, c1, library)

        svc.store.set_voice(pid, "林舟", "fake_tts", "fake_tts:v1", "旁白一号")
        job = await svc.chapter.start_audio(pid, c1, library)
        ended = await _wait_job(svc, job["id"])
        assert ended["state"] == "done", ended.get("message")

        # 已全部是最新时再点：不重新合成，返回一条说明跳过的完成记录。
        synth_after = stats["synth"]
        again = await svc.chapter.start_audio(pid, c1, library)
        assert again["state"] == "done"
        assert stats["synth"] == synth_after

    asyncio.run(scenario())
    assert _dialogue_speakers(svc, c1) == ["林舟", "林舟"]
    c1_rows = svc.store.rows(c1)
    assert all(row["audio"] and row["status"] == "audio" for row in c1_rows)
    assert all(not row["audio"] for row in svc.store.rows(c2))


def test_chapter_auto_stops_on_unassigned_voice_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library, stats = _patch_fake_env(monkeypatch)
    svc = _make_service(tmp_path)
    svc.attach_library(library)
    merge_calls: list[str] = []
    _patch_fake_merge(svc, merge_calls)
    pid, c1, c2 = _two_chapters(svc)
    svc.store.set_voice(pid, "旁白", "fake_tts", "fake_tts:v1", "旁白一号")

    async def scenario() -> None:
        job = svc.chapter.start_auto(pid, c1, library)
        ended = await _wait_job(svc, job["id"])
        # 停在音色关：报错说清缺谁，且没有发出任何 TTS 调用。
        assert ended["state"] == "failed"
        assert "林舟" in ended["message"] and "没有分配音色" in ended["message"]
        assert stats["synth"] == 0
        assert merge_calls == []
        assert _dialogue_speakers(svc, c1) == ["林舟", "林舟"]
        llm_after = stats["llm"]

        # 手动分配音色后再次点一键：分析跳过已标注行，接着合成并合并。
        svc.store.set_voice(pid, "林舟", "fake_tts", "fake_tts:v1", "旁白一号")
        again = svc.chapter.start_auto(pid, c1, library)
        done = await _wait_job(svc, again["id"])
        assert done["state"] == "done", done.get("message")
        assert stats["llm"] == llm_after
        assert stats["synth"] > 0
        assert merge_calls == [c1]
        c1_info = svc.store.chapter(pid, c1) or {}
        assert c1_info["stage"] == "merged"
        assert _dialogue_speakers(svc, c2) == ["对话"]
        assert all(not row["audio"] for row in svc.store.rows(c2))

        # 成品已最新：第三次只走一遍轻量核对，不重做 LLM、TTS 或 ffmpeg。
        synth_count, llm_count = stats["synth"], stats["llm"]
        third = svc.chapter.start_auto(pid, c1, library)
        third_done = await _wait_job(svc, third["id"])
        assert third_done["state"] == "done"
        assert "已是最新" in third_done["message"]
        assert (stats["synth"], stats["llm"]) == (synth_count, llm_count)
        assert merge_calls == [c1]

    asyncio.run(scenario())


def test_chapter_auto_stops_before_merge_when_row_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library, stats = _patch_fake_env(monkeypatch, fail_text="你来了")
    svc = _make_service(tmp_path)
    svc.attach_library(library)
    merge_calls: list[str] = []
    _patch_fake_merge(svc, merge_calls)
    pid, c1, _c2 = _two_chapters(svc)
    svc.store.set_voice(pid, "旁白", "fake_tts", "fake_tts:v1", "旁白一号")
    svc.store.set_voice(pid, "林舟", "fake_tts", "fake_tts:v1", "旁白一号")

    async def scenario() -> None:
        job = svc.chapter.start_auto(pid, c1, library)
        ended = await _wait_job(svc, job["id"])
        assert ended["state"] == "failed"
        assert "未进入合并" in ended["message"]
        assert merge_calls == []
        failed = [row for row in svc.store.rows(c1) if row["status"] == "failed"]
        assert len(failed) == 1

        # 修好引擎后重试：只补失败行并合并成品。
        stats["fail_text"] = ""
        retry = svc.chapter.start_auto(pid, c1, library)
        done = await _wait_job(svc, retry["id"])
        assert done["state"] == "done", done.get("message")
        assert merge_calls == [c1]

    asyncio.run(scenario())


def test_chapter_http_endpoints_accept_scope_and_body_less_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library, _stats = _patch_fake_env(monkeypatch)
    svc = _make_service(tmp_path)
    svc.attach_library(library)
    merge_calls: list[str] = []
    _patch_fake_merge(svc, merge_calls)
    pid, c1, _c2 = _two_chapters(svc)
    svc.store.set_voice(pid, "旁白", "fake_tts", "fake_tts:v1", "旁白一号")
    svc.store.set_voice(pid, "林舟", "fake_tts", "fake_tts:v1", "旁白一号")

    app = FastAPI()
    app.state.library = library
    app.include_router(build_router(svc), prefix="/api/v1/producers/audiobook")

    with TestClient(app) as client:
        base = f"/api/v1/producers/audiobook/projects/{pid}"
        # 本章分析：202 并带任务结构
        resp = client.post(f"{base}/steps/analysis", json={"chapter_id": c1})
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["id"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            job = client.get(f"/api/v1/producers/audiobook/jobs/{job_id}").json()
            if job["state"] not in ("running", "cancelling"):
                break
            time.sleep(0.05)
        assert job["state"] == "done"

        # 本章一键：202 起父任务，detail.job 在父任务期间指向父任务本身
        resp = client.post(f"{base}/chapters/{c1}/auto")
        assert resp.status_code == 202, resp.text
        parent_id = resp.json()["id"]
        detail = client.get(base).json()
        saw_parent = detail.get("job", {}).get("id") == parent_id
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = client.get(
                f"/api/v1/producers/audiobook/jobs/{parent_id}"
            ).json()
            if job["state"] not in ("running", "cancelling"):
                break
            time.sleep(0.1)
        assert job["state"] == "done", job.get("message")
        assert saw_parent
        assert merge_calls == [c1]

        # 无 body 调用全书 /steps/audio：body 可选不报错（缺对白音色时跳过并在 message 说明）
        resp = client.post(f"{base}/steps/audio")
        assert resp.status_code == 202, resp.text
