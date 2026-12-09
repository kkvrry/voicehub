"""合并成品的发布：多文件替换要么全换、要么全不换，失败不许留「已合并」。

签名判定也在这份文件里钉：设置 / 行音频 / 标签三维各自命中或失配时的动作。
"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import pytest

from app.infra.ffmpeg import find_ffmpeg
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.audio_stage import row_key
from app.producers.builtin.audiobook.merge_stage import _publish_files
from app.producers.builtin.audiobook.pipeline import AudiobookService
from app.producers.builtin.audiobook.rows import emotion_words
from app.producers.builtin.audiobook.settings import AudiobookSettings

pytestmark = pytest.mark.skipif(not find_ffmpeg(), reason="FFmpeg unavailable")


def tone(path: Path, seconds: float = 0.6, freq: float = 440.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 24000
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b"".join(
            struct.pack("<h", round(32767 * 0.08 * math.sin(2 * math.pi * freq * i / rate)))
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
        # 输入没变，普通合并会走跳过分支；这一条测的是发布失败，强制重做。
        svc.merge(project_id, chapter["id"], force=True)

    assert svc.store.chapter(project_id, chapter["id"])["stage"] == "audio"


def test_export_refuses_when_a_chapter_file_is_gone(tmp_path: Path) -> None:
    svc, project_id = project(tmp_path, AudiobookSettings(merge_format="wav"))
    for chapter in svc.store.chapters(project_id):
        svc.store.set_chapter_stage(chapter["id"], "merged", f"merged/{chapter['id']}.wav")

    with pytest.raises(ProducerError) as error:
        svc.output.export_chapters(project_id)

    assert "成品文件不存在" in str(error.value)
    assert "章节一" in str(error.value)


# --------------------------------------------------------------------------- #
# 合并签名：设置 / 行音频 / 标签三维
# --------------------------------------------------------------------------- #


def _duration(path: Path) -> float:
    from app.infra.audioprobe import find_ffprobe, probe_duration

    probe = find_ffprobe()
    if not probe:
        pytest.skip("ffprobe unavailable")
    return probe_duration(path, ffprobe_path=probe)


def _merge(svc: AudiobookService, project_id: str, chapter_id: str, **kwargs):
    return svc.merge(project_id, chapter_id, **kwargs)


def test_unchanged_inputs_skip_the_second_merge(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]

    first = _merge(svc, project_id, chapter["id"])
    output = Path(first["audio"])
    stamp = output.stat().st_mtime_ns

    second = _merge(svc, project_id, chapter["id"])

    assert second["skipped"] is True
    assert second["audio"] == first["audio"]
    assert output.stat().st_mtime_ns == stamp


def test_changing_the_format_redoes_and_drops_the_old_suffix(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    first = Path(_merge(svc, project_id, chapter["id"])["audio"])

    settings.merge_format = "mp3"
    second = _merge(svc, project_id, chapter["id"])

    assert not second.get("skipped")
    assert Path(second["audio"]).suffix == ".mp3"
    assert Path(second["audio"]).is_file()
    assert not first.with_suffix(".wav").exists()


def test_changing_the_row_gap_redoes(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    _merge(svc, project_id, chapter["id"])

    settings.row_gap_ms = 300
    result = _merge(svc, project_id, chapter["id"])

    assert not result.get("skipped")


def test_bgm_settings_redo_but_an_unchanged_rerun_keeps_the_mix(tmp_path: Path) -> None:
    bgm = tmp_path / "bgm"
    bgm.mkdir()
    tone(bgm / "theme.wav", 0.5)
    settings = AudiobookSettings(
        merge_format="wav",
        chapter_lead_ms=0,
        chapter_tail_ms=0,
        bgm_enabled=True,
        bgm_folder=str(bgm),
    )
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    first = _merge(svc, project_id, chapter["id"])
    mixed = Path(first["bgm"])
    assert mixed.is_file()
    stamp = mixed.stat().st_mtime_ns

    unchanged = _merge(svc, project_id, chapter["id"])
    assert unchanged["skipped"] is True
    assert mixed.stat().st_mtime_ns == stamp

    settings.bgm_gain_db = -12.0
    louder = _merge(svc, project_id, chapter["id"])
    assert not louder.get("skipped")


def test_renaming_the_book_only_rewrites_tags(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    first = _merge(svc, project_id, chapter["id"])
    output = Path(first["audio"])
    before = _duration(output)

    svc.store.update_project_profile(project_id, name="新书名")
    result = _merge(svc, project_id, chapter["id"])

    assert result["skipped"] is True
    assert result["retagged"] is True
    assert _duration(output) == pytest.approx(before, abs=0.05)


def test_overwriting_a_row_file_redoes_even_with_the_same_key(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    first = _merge(svc, project_id, chapter["id"])
    output = Path(first["audio"])
    stamp = output.stat().st_mtime_ns

    row = svc.store.rows(chapter["id"])[0]
    root = svc.project_folder(project_id)
    tone(root / row["audio"], 0.4, 220.0)
    result = _merge(svc, project_id, chapter["id"])

    assert not result.get("skipped")
    assert output.stat().st_mtime_ns != stamp


def test_param_round_trip_revives_the_audio_and_then_skips(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    row = svc.store.rows(chapter["id"])[0]
    svc.store.set_voice(project_id, "甲", "fake-engine", "voice-1", "测试音色")
    mapping = {"engine": "fake-engine", "voice_id": "voice-1", "sample_mode": "emotion"}
    key = row_key(
        row, mapping, words=set(emotion_words()), identity="", version=2
    )
    root = svc.project_folder(project_id)
    path = root / row["audio"]
    svc.store.set_row_audio(
        row["id"], row["audio"], key, 2, sig=f"{path.stat().st_size}:{path.stat().st_mtime_ns}"
    )
    svc.store.set_chapter_stage(chapter["id"], "audio")
    _merge(svc, project_id, chapter["id"])
    stamp = path.stat().st_mtime_ns

    svc.store.set_row_params(row["id"], {"speed": 1.08})
    svc.store.set_row_params(row["id"], {})
    # 阶段被参数改动退回；这一次按新阶段重做，文件仍然是同一份。
    _merge(svc, project_id, chapter["id"])
    result = _merge(svc, project_id, chapter["id"])

    assert result["skipped"] is True
    assert path.stat().st_mtime_ns == stamp


def test_force_redoes_even_when_everything_matches(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    first = _merge(svc, project_id, chapter["id"])
    output = Path(first["audio"])
    stamp = output.stat().st_mtime_ns

    result = _merge(svc, project_id, chapter["id"], force=True)

    assert not result.get("skipped")
    assert output.stat().st_mtime_ns != stamp


def test_deleting_the_product_redoes(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapter = svc.store.chapters(project_id)[0]
    first = _merge(svc, project_id, chapter["id"])
    Path(first["audio"]).unlink()

    result = _merge(svc, project_id, chapter["id"])

    assert not result.get("skipped")
    assert Path(result["audio"]).is_file()


def test_merge_all_skips_hits_and_then_fills_only_the_rest(tmp_path: Path, monkeypatch) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapters = svc.store.chapters(project_id)
    from app.producers.builtin.audiobook import merge_stage

    real = merge_stage._publish_files
    calls = {"count": 0}

    def flaky(plan, work):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("磁盘写满")
        return real(plan, work)

    monkeypatch.setattr(merge_stage, "_publish_files", flaky)
    with pytest.raises(OSError):
        svc.merge_all(project_id)

    assert svc.store.chapter(project_id, chapters[0]["id"])["stage"] == "merged"
    assert svc.store.chapter(project_id, chapters[1]["id"])["stage"] != "merged"
    progress = svc.output.progress(project_id)
    assert progress["stage"] == "failed"
    assert progress["done"] == 1

    monkeypatch.setattr(merge_stage, "_publish_files", real)
    result = svc.merge_all(project_id)

    assert result["total"] == 2
    assert result["merged"] == 1
    assert result["skipped"] == 1
    assert svc.store.chapter(project_id, chapters[1]["id"])["stage"] == "merged"


def test_merge_all_without_audio_keeps_the_reason_readable(tmp_path: Path) -> None:
    """前置校验失败时不给消息套章节前缀：书名与「已完成 0/0 章」都不提供信息。"""
    settings = AudiobookSettings(merge_format="wav")
    svc = AudiobookService(tmp_path, lambda: settings)
    project_id = svc.create("空项目", "正文")["id"]
    svc.store.replace_chapters(project_id, [("章节一", "正文")])

    with pytest.raises(ProducerError) as caught:
        svc.merge_all(project_id)

    assert str(caught.value) == "没有可合并的章节：先把各章音频生成完整。"


def test_merge_refuses_a_chapter_with_missing_rows(tmp_path: Path) -> None:
    """整章没生成完就合并，成品会缺文本：入口直接拒绝，不拿有音频的几行凑。"""
    settings = AudiobookSettings(merge_format="wav")
    svc = AudiobookService(tmp_path, lambda: settings)
    project_id = svc.create("半章", "正文")["id"]
    svc.store.replace_chapters(project_id, [("章节一", "正文")])
    chapter = svc.store.chapters(project_id)[0]
    svc.store.replace_rows(chapter["id"], [{"speaker": "甲", "text": f"第{i}句。"} for i in range(3)])
    root = svc.project_folder(project_id)
    for row in svc.store.rows(chapter["id"])[:1]:
        path = root / "audio" / f"{row['id']}.wav"
        tone(path)
        svc.store.set_row_audio(row["id"], path.relative_to(root).as_posix())

    with pytest.raises(ProducerError) as caught:
        svc.merge(project_id, chapter["id"])

    assert "2 行没有可用音频" in str(caught.value)


def test_merge_all_skips_chapters_that_are_not_complete(tmp_path: Path) -> None:
    settings = AudiobookSettings(merge_format="wav", chapter_lead_ms=0, chapter_tail_ms=0)
    svc, project_id = project(tmp_path, settings)
    chapters = svc.store.chapters(project_id)
    # 第二章退成只生成一行：它不该进整本合并的目标。
    second = chapters[1]
    svc.store.replace_rows(second["id"], [{"speaker": "甲", "text": "正文。"}])
    svc.store.set_chapter_stage(second["id"], "analysis")

    result = svc.merge_all(project_id)

    assert result["total"] == 1
    assert svc.store.chapter(project_id, chapters[0]["id"])["stage"] == "merged"
    assert svc.store.chapter(project_id, second["id"])["stage"] != "merged"


def test_a_half_generated_merged_chapter_is_labelled_for_redo(tmp_path: Path) -> None:
    """只生成一部分行就合过的章：目录标「需重做」，合并步不再把它算作可合并。"""
    settings = AudiobookSettings(merge_format="wav")
    svc = AudiobookService(tmp_path, lambda: settings)
    project_id = svc.create("半章", "正文")["id"]
    svc.store.replace_chapters(project_id, [("章节一", "正文")])
    chapter = svc.store.chapters(project_id)[0]
    svc.store.replace_rows(
        chapter["id"], [{"speaker": "甲", "text": f"第{i}句。"} for i in range(3)]
    )
    root = svc.project_folder(project_id)
    path = root / "audio" / "row.wav"
    tone(path)
    svc.store.set_row_audio(svc.store.rows(chapter["id"])[0]["id"], path.relative_to(root).as_posix())
    svc.store.set_chapter_stage(chapter["id"], "merged", "merged/001-x.wav")

    detail = svc.detail(project_id)

    assert detail["chapters"][0]["merge_state"] == "outdated"
    assert detail["chapters"][0]["stage_label"] == "需重做"
    merge = next(step for step in detail["steps"] if step["key"] == "merge")
    assert merge["state"] == "blocked"
    assert merge["counts"] == {"total": 0, "done": 0, "pending": 0, "outdated": 0, "incomplete": 1}
