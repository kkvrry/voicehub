"""合并成品的发布：多文件替换要么全换、要么全不换，失败不许留「已合并」。"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import pytest

from app.infra.ffmpeg import find_ffmpeg
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.merge_stage import _publish_files
from app.producers.builtin.audiobook.pipeline import AudiobookService
from app.producers.builtin.audiobook.settings import AudiobookSettings

pytestmark = pytest.mark.skipif(not find_ffmpeg(), reason="FFmpeg unavailable")


def tone(path: Path, seconds: float = 0.6) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 24000
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b"".join(
            struct.pack("<h", round(32767 * 0.08 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(round(rate * seconds))
        ))


def project(tmp_path: Path, settings: AudiobookSettings):
    """两章、每章一行、行音频已就位：够合并，不必真跑合成。"""
    svc = AudiobookService(tmp_path, lambda: settings)
    project_id = svc.create("发布验证", "第一章 测试\n正文。")["id"]
    svc.store.replace_chapters(project_id, [("章节一", "正文"), ("章节二", "正文")])
    for chapter in svc.store.chapters(project_id):
        svc.store.replace_rows(chapter["id"], [{"speaker": "甲", "text": "正文。"}])
        row = svc.store.rows(chapter["id"])[0]
        path = svc.project_folder(project_id) / "audio" / f"{row['id']}.wav"
        tone(path)
        svc.store.set_row_audio(
            row["id"], path.relative_to(svc.project_folder(project_id)).as_posix()
        )
        svc.store.set_chapter_stage(chapter["id"], "audio")
    return svc, project_id


def test_publish_replaces_files_and_drops_the_stale_bgm(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    folder = tmp_path / "merged"
    folder.mkdir()
    voice = folder / "001-chapter.wav"
    voice.write_bytes(b"old-voice")
    bgm = folder / "001-chapter-bgm.wav"
    bgm.write_bytes(b"old-bgm")
    staged = work / "voice.wav"
    staged.write_bytes(b"new-voice")

    _publish_files([(staged, voice), (None, bgm)], work)

    assert voice.read_bytes() == b"new-voice"
    assert not bgm.exists()


def test_publish_restores_every_file_when_a_later_one_fails(tmp_path: Path) -> None:
    """第二份发布失败时，第一份已经换上去的也得搬回旧内容。"""
    work = tmp_path / "work"
    work.mkdir()
    folder = tmp_path / "merged"
    folder.mkdir()
    voice = folder / "001-chapter.wav"
    voice.write_bytes(b"old-voice")
    subtitle = folder / "001-chapter.srt"
    subtitle.write_bytes(b"old-srt")
    staged_voice = work / "voice.wav"
    staged_voice.write_bytes(b"new-voice")
    missing_subtitle = work / "gone.srt"

    with pytest.raises(FileNotFoundError):
        _publish_files([(staged_voice, voice), (missing_subtitle, subtitle)], work)

    assert voice.read_bytes() == b"old-voice"
    assert subtitle.read_bytes() == b"old-srt"


def test_failed_republish_leaves_the_chapter_unmerged(tmp_path: Path, monkeypatch) -> None:
    """上一轮已合并，这一轮发布失败：章阶段必须退回未合并，导出才不会打半套成品。"""
    svc, project_id = project(
        tmp_path, AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    )
    chapter = svc.store.chapters(project_id)[0]
    svc.merge(project_id, chapter["id"])
    assert svc.store.chapter(project_id, chapter["id"])["stage"] == "merged"

    def boom(plan, work):
        raise OSError("磁盘写满")

    monkeypatch.setattr("app.producers.builtin.audiobook.merge_stage._publish_files", boom)
    with pytest.raises(OSError):
        svc.merge(project_id, chapter["id"])

    assert svc.store.chapter(project_id, chapter["id"])["stage"] == "audio"


def test_export_refuses_when_a_chapter_file_is_gone(tmp_path: Path) -> None:
    svc, project_id = project(tmp_path, AudiobookSettings(merge_format="wav"))
    for chapter in svc.store.chapters(project_id):
        svc.store.set_chapter_stage(chapter["id"], "merged", f"merged/{chapter['id']}.wav")

    with pytest.raises(ProducerError) as error:
        svc.output.export_chapters(project_id)

    assert "成品文件不存在" in str(error.value)
    assert "章节一" in str(error.value)
