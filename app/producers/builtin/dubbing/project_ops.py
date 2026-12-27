"""配音项目生命周期、源媒体接入、混音选项与字幕产物同步。"""

from __future__ import annotations

import math
import shutil
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.infra import ffmpeg as ffmpeg_tools
from app.infra.archive import safe_segment
from app.infra.audioprobe import probe_duration, probe_media
from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.dubbing.helpers import (
    _MIX_INTERMEDIATE,
    _RELINK_TOLERANCE_S,
    _SOURCE_SUFFIXES,
    _SUBTITLE_SUFFIXES,
    _newest_first,
    _now_ms,
    _publish_media,
    cuts_of,
    normalize_cuts,
    remap_subtitles,
)
from app.usecase import asr as asr_uc
from app.usecase import subtitles as subtitle_uc
from app.usecase.subtitles import normalize_encoding

if TYPE_CHECKING:
    from app.producers.builtin.dubbing.service import DubbingService

__all__ = [
    "backfill_subtitles",
    "create",
    "create_linked",
    "delete",
    "ensure_audio",
    "export_stems",
    "linked_source",
    "media_path",
    "normalize_subtitle_names",
    "overview",
    "relink",
    "rename",
    "subtitle_formats",
    "subtitle_stem",
    "sync_subtitles",
    "update_options",
    "write_subtitles_for",
]


# ---- 字幕成品同步 ---------------------------------------------------------


def backfill_subtitles(service: DubbingService) -> None:
    """旧项目升级：转录过但还没有字幕成品的，补一份。

    已经被贴齐写过的字幕不覆盖：那是按成片时间轴对齐过的，拿源时间码
    重写会让下载的字幕与成片错位。
    """
    try:
        projects = service.store.list_projects()
    except Exception:  # noqa: BLE001 - 启动补写失败不该拖死插件
        return
    for project in projects:
        project_id = str(project["id"])
        try:
            if not service.store.cues(project_id):
                continue
            # 已有生成的字幕只改名，不重写：可能已经按成片时间轴对齐过。
            if not service._normalize_subtitle_names(project_id):
                service.sync_subtitles(project_id)
        except Exception as exc:  # noqa: BLE001 - 单个项目失败不影响其他项目
            CHANNEL.warning(
                f"旧项目补写字幕失败：{exc}",
                source="dubbing",
                project=project_id,
            )


def subtitle_formats(service: DubbingService) -> list[str]:
    raw = str(service.settings.subtitle_formats or "")
    return [part.strip().lower() for part in raw.split(",") if part.strip()] or ["srt"]


def export_stems(out: Path) -> set[str]:
    """out 里历次成片的基础名；字幕跟随它们，清理时也只认这些。"""
    return {
        path.stem
        for path in out.iterdir()
        if path.is_file()
        and path.name not in _MIX_INTERMEDIATE
        and path.suffix.lower() not in _SUBTITLE_SUFFIXES
    }


def subtitle_stem(service: DubbingService, project_id: str) -> str:
    """字幕基础名跟当前成片走：有成品用成片名，没有就用项目名。

    播放器把 ``xxx.mp4`` 与 ``xxx.srt`` 当作一套；固定叫 ``subtitles``
    下载回去还得手动改名，字幕就不会自动挂到画面上。
    """
    out = service._out(project_id)
    exports = [
        path
        for path in out.iterdir()
        if path.is_file()
        and path.name not in _MIX_INTERMEDIATE
        and path.suffix.lower() not in _SUBTITLE_SUFFIXES
    ]
    if exports:
        latest = max(exports, key=_newest_first)
        return latest.stem
    project = service._project(project_id)
    return safe_segment(project["name"], "字幕")


def write_subtitles_for(
    service: DubbingService,
    project_id: str,
    entries: Sequence[tuple[float, float, str]],
    *,
    stem: str | None = None,
) -> dict[str, Path]:
    """把字幕写进 ``out/``，文件名与成片一致；旧的字幕文件一并清掉。

    字幕是用户能单独下载的成品，不在贴齐时才生成：转录或导入一完成就要
    出现在成品区。贴齐后会以同一组文件名重写，覆盖成对齐后的时间码。
    """
    out = service._out(project_id)
    settings = service.settings
    base = stem or subtitle_stem(service, project_id)
    written = subtitle_uc.write_subtitles(
        entries,
        out,
        base,
        formats=subtitle_formats(service),
        encoding=normalize_encoding(settings.subtitle_encoding),
        max_chars=int(settings.subtitle_max_chars),
    )
    keep = {path.name for path in written.values()}
    if keep or not entries:
        # 没有段落时也清掉：删光段落之后，成品区不该还挂着一份旧字幕。
        # 只清应用自己生成的字幕（固定名、项目名、当前名、历次成片名），
        # 不碰 out 里用户自己放的 `.txt` 一类文件。项目名那一份是还没导出
        # 时的字幕名，导出后要让位给与成片同名的这一份。
        project_stem = safe_segment(service._project(project_id)["name"], "字幕")
        known = export_stems(out) | {"subtitles", base, project_stem}
        for path in out.iterdir():
            if (
                path.is_file()
                and path.suffix.lower() in _SUBTITLE_SUFFIXES
                and path.stem in known
                and path.name not in keep
            ):
                path.unlink(missing_ok=True)
    return written


def normalize_subtitle_names(service: DubbingService, project_id: str) -> bool:
    """旧项目里固定叫 ``subtitles.*`` 的字幕改到当前成片名下。

    只改文件名，不重写内容：已经贴齐过的字幕是对齐过的，拿源时间码重写
    会让下载的字幕与成片错位。返回是否找到了应用生成的字幕。
    """
    out = service._out(project_id)
    stem = subtitle_stem(service, project_id)
    project_stem = safe_segment(service._project(project_id)["name"], "字幕")
    known = export_stems(out) | {"subtitles", stem, project_stem}
    subs = [
        path
        for path in out.iterdir()
        if path.is_file()
        and path.suffix.lower() in _SUBTITLE_SUFFIXES
        and path.stem in known
    ]
    if not subs:
        return False
    newest: dict[str, Path] = {}
    for path in sorted(subs, key=lambda item: item.stat().st_mtime):
        newest[path.suffix.lower()] = path
    keep_names: set[str] = set()
    for suffix, source in newest.items():
        target = out / f"{stem}{suffix}"
        keep_names.add(target.name)
        if source != target:
            target.unlink(missing_ok=True)
            source.rename(target)
    for path in subs:
        if path.name not in keep_names and path.exists():
            path.unlink(missing_ok=True)
    return True


def sync_subtitles(
    service: DubbingService, project_id: str, *, announce: bool = False
) -> dict[str, Path]:
    """按当前段落重写字幕成品；写失败只记 warning，不连累段落与音频落库。"""
    project = service._project(project_id)
    cues = service.store.cues(project_id)
    entries = [
        (
            max(0, int(cue["start_ms"])) / 1000.0,
            max(0, int(cue["end_ms"])) / 1000.0,
            " ".join(str(cue["text"] or "").split()),
        )
        for cue in cues
        if str(cue["text"] or "").strip()
        and int(cue["end_ms"]) > int(cue["start_ms"])
    ]
    cuts = cuts_of(project)
    if cuts:
        entries = remap_subtitles(entries, cuts, int(project.get("duration_ms") or 0))
    try:
        written = service._write_subtitles_for(project_id, entries)
    except Exception as exc:  # noqa: BLE001 - 字幕写不出去，主操作仍然有效
        CHANNEL.warning(
            f"字幕成品没写出来：{exc}",
            source="dubbing",
            project=project_id,
        )
        return {}
    if announce and written:
        CHANNEL.info(
            f"字幕已写出：{'、'.join(path.name for path in written.values())}",
            source="dubbing",
            project=project_id,
            cues=len(entries),
            formats=sorted(written),
        )
    return written


# ---- 项目管理与媒体 -------------------------------------------------------


def overview(service: DubbingService) -> dict[str, Any]:
    reason = asr_uc.unavailable_reason()
    return {
        "storage": str(service.projects_root),
        "projects": service.store.list_projects(),
        "asr": {"ready": not reason, "note": reason},
    }


def create(
    service: DubbingService,
    *,
    name: str,
    upload: Path,
    suffix: str,
    stream: int = 0,
    source_name: str = "",
) -> dict[str, Any]:
    """从一份上传建立项目：先探时长，探不出就拒收。

    时长不可知就没有时间轴，项目建出来也只能停在第一步——不如当场说清楚。
    """
    info = probe_media(upload)
    if info.duration <= 0:
        raise ProducerError(
            "读不出这个文件的时长：它可能不是音视频，或者 ffprobe 没装好。"
            "时长未知时无法生成时间轴，已取消导入。"
        )
    if not info.audio:
        raise ProducerError("这个文件里没有音轨：视频至少要有声音才能转写。")
    chosen = next((item for item in info.audio if item.index == stream), None)
    if chosen is None:
        chosen = info.default_audio
    assert chosen is not None

    title = (name or Path(upload).stem or "未命名项目").strip()
    project = service.store.create_project(
        name=title,
        # 原始文件名来自上传那一层：`upload` 是临时文件，名字是一串随机码。
        source_name=source_name or Path(upload).name,
        source_path="",
        kind="video" if info.has_video else "audio",
        duration_ms=_now_ms(info.duration),
        stream_index=chosen.index,
        audio_path="",
        # 原声默认满电平：没被配音覆盖的段落就是原样的原声，
        # 这一项只用来压低它，不是"要不要保留"的开关。
        options={
            "original_gain": 0.0,
            "dub_gain": 0.0,
            "accompaniment_gain": 0.0,
            "cuts": [],
        },
    )
    folder = service.folder(project["id"])
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / f"source{suffix or Path(upload).suffix or '.bin'}"
    # 上传文件在临时目录：同一分区时 rename 即可，跨分区会退化成复制。
    shutil.move(str(upload), str(source))
    try:
        rel = source.relative_to(folder).as_posix()
    except ValueError:  # pragma: no cover - 同目录必然成立
        rel = source.name
    service.store.update_project(
        project["id"], source_path=rel, status="ready", stream_index=chosen.index
    )
    # 旁白先建出来：不属于任何角色的段落都归它，界面左列不会从空表开始。
    service.store.add_role(project["id"], name="旁白")
    try:
        service.ensure_audio(project["id"])
    except ProducerError as exc:
        # 抽不出来不该把项目变成"不存在"：段落、源文件都还在，
        # 界面在第一步显示原因，修好 ffmpeg 后点重试即可。
        CHANNEL.warning(f"抽音轨未完成：{exc}", source="dubbing")
    CHANNEL.info(
        f"导入项目：{title} · {'视频' if project['kind'] == 'video' else '音频'}"
        f" · {info.duration:.1f}s · {chosen.codec or '未知编码'}"
        f" · 第 {chosen.index} 条音轨",
        source="dubbing",
        project=project["id"],
        file=source_name,
        duration=round(info.duration, 1),
        kind=project["kind"],
        stream=chosen.index,
        codec=chosen.codec,
        channels=chosen.channels,
        size=source.stat().st_size if source.is_file() else 0,
    )
    return service.detail(project["id"])


def create_linked(
    service: DubbingService,
    *,
    name: str,
    path: str | Path,
    stream: int = 0,
) -> dict[str, Any]:
    """引用本机文件建项目：源文件留在原处，项目只存转出的音轨与产物。

    与上传导入的区别只有一处——不复制源文件。预览、抽音轨、导出仍读原路径；
    原片被移动或删除时，项目会明确说"源文件不在了"，并允许重新指定。
    """
    source = linked_source(path)
    info = probe_media(source)
    if info.duration <= 0:
        raise ProducerError(
            "读不出这个文件的时长：它可能不是音视频，或者 ffprobe 没装好。"
            "时长未知时无法生成时间轴，已取消导入。"
        )
    if not info.audio:
        raise ProducerError("这个文件里没有音轨：视频至少要有声音才能转写。")
    chosen = next((item for item in info.audio if item.index == stream), None)
    if chosen is None:
        chosen = info.default_audio
    assert chosen is not None

    title = (name or source.stem or "未命名项目").strip()
    project = service.store.create_project(
        name=title,
        source_name=source.name,
        source_path=str(source),
        source_linked=True,
        kind="video" if info.has_video else "audio",
        duration_ms=_now_ms(info.duration),
        stream_index=chosen.index,
        audio_path="",
        options={
            "original_gain": 0.0,
            "dub_gain": 0.0,
            "accompaniment_gain": 0.0,
            "cuts": [],
        },
    )
    service.folder(project["id"]).mkdir(parents=True, exist_ok=True)
    service.store.add_role(project["id"], name="旁白")
    try:
        service.ensure_audio(project["id"])
    except ProducerError as exc:
        CHANNEL.warning(f"抽音轨未完成：{exc}", source="dubbing")
    CHANNEL.info(
        f"引用项目：{title} · {'视频' if project['kind'] == 'video' else '音频'}"
        f" · {info.duration:.1f}s · {chosen.codec or '未知编码'}"
        f" · 第 {chosen.index} 条音轨 · 源文件留在原处",
        source="dubbing",
        project=project["id"],
        file=source.name,
        path=str(source),
        duration=round(info.duration, 1),
        kind=project["kind"],
        stream=chosen.index,
        codec=chosen.codec,
        channels=chosen.channels,
    )
    return service.detail(project["id"])


def relink(service: DubbingService, project_id: str, *, path: str | Path) -> dict[str, Any]:
    """重新指定引用的源文件：文件被移动、改名后用它恢复项目。

    只接受时长与项目时间轴一致的文件——段落时间码按原片排，换一条片子
    会让整条字幕错位。音轨重新抽一份，旧的混音随之标成待重贴齐。
    """
    project = service._project(project_id)
    service._ensure_idle(project_id)
    if not project.get("source_linked"):
        raise ProducerError("这个项目是上传导入的，源文件已经在项目目录里。")
    source = linked_source(path)
    info = probe_media(source)
    if info.duration <= 0:
        raise ProducerError("读不出这个文件的时长，无法确认它和当前项目对得上。")
    if not info.audio:
        raise ProducerError("这个文件里没有音轨。")
    stream = int(project.get("stream_index") or 0)
    chosen = next((item for item in info.audio if item.index == stream), None)
    if chosen is None:
        raise ProducerError(
            f"这个文件没有第 {stream + 1} 条音轨；项目时间轴用的是那一条，"
            "换成另一条会错位。"
        )
    expected = int(project["duration_ms"]) / 1000.0
    if abs(info.duration - expected) > _RELINK_TOLERANCE_S:
        raise ProducerError(
            f"这个文件的时长是 {info.duration:.2f}s，项目时间轴是 {expected:.2f}s："
            "不是同一条片子，不能用来恢复这个项目。"
        )

    folder = service.folder(project_id)
    target = folder / "audio" / "original.wav"
    scratch = folder / "audio" / f"original.relink-{uuid.uuid4().hex[:8]}.wav"
    scratch.parent.mkdir(parents=True, exist_ok=True)
    try:
        ffmpeg_tools.extract_audio(source, scratch, stream=stream)
    except ffmpeg_tools.FfmpegError as exc:
        scratch.unlink(missing_ok=True)
        raise ProducerError(str(exc)) from exc
    try:
        _publish_media(scratch, target)
    except OSError as exc:
        scratch.unlink(missing_ok=True)
        raise ProducerError(
            "新的音轨写不进去：可能有播放器正占用它，先停止试听再试。"
        ) from exc
    service.store.update_project(
        project_id,
        source_name=source.name,
        source_path=str(source),
        kind="video" if info.has_video else "audio",
        audio_path="audio/original.wav",
    )
    # 换了一份文件（哪怕时长相同）就不能继续拿旧混音当当前版本。
    service.store.touch(project_id)
    CHANNEL.info(
        f"重新指定源文件：{project['name']} → {source.name}",
        source="dubbing",
        project=project_id,
        path=str(source),
        duration=round(info.duration, 1),
    )
    return service.detail(project_id)


def linked_source(path: str | Path) -> Path:
    """本机引用路径：必须是绝对路径、真实文件、认识的容器。"""
    raw = str(path or "").strip()
    if not raw:
        raise ProducerError("没有给出要引用的文件路径。")
    source = Path(raw).expanduser()
    if not source.is_absolute():
        raise ProducerError("引用导入需要绝对路径。")
    try:
        source = source.resolve(strict=True)
    except OSError:
        raise ProducerError(f"找不到这个文件：{source}") from None
    if not source.is_file():
        raise ProducerError(f"这个路径不是文件：{source}")
    if source.suffix.lower() not in _SOURCE_SUFFIXES:
        raise ProducerError(
            f"不支持 .{source.suffix.lstrip('.') or '无后缀'}："
            "可选 mp4 / mov / mkv / webm / avi / wav / mp3 / m4a / aac / flac / ogg / opus。"
        )
    return source


def delete(service: DubbingService, project_id: str) -> None:
    project = service._project(project_id)
    lock = service._spawn_lock(project_id)
    with lock:
        service._ensure_idle(project_id)
        service.store.delete_project(project_id)
        service._jobs.drop_project_locks(project_id, lock)
    folder = service.folder(project_id)
    if folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)
    CHANNEL.info(
        f"删除项目：{project['name']}",
        source="dubbing",
        project=project_id,
    )


def ensure_audio(service: DubbingService, project_id: str) -> Path:
    """确保有一条统一格式的原音轨；已有就复用（文件名固定，不带指纹）。"""
    project = service._project(project_id)
    service._ensure_idle(project_id)
    target = service.folder(project_id) / "audio" / "original.wav"
    if target.is_file() and target.stat().st_size > 44:
        if project["audio_path"] != "audio/original.wav":
            service.store.update_project(project_id, audio_path="audio/original.wav")
        return target
    source = service.source_file(project)
    if not source.is_file():
        if project.get("source_linked"):
            raise ProducerError(
                f"引用的源文件不在了：{source}。在项目页重新指定路径后再抽音轨。"
            )
        raise ProducerError("源文件不在了：项目目录被移动或删除过。")
    stream = int(project.get("stream_index") or 0)
    try:
        ffmpeg_tools.extract_audio(source, target, stream=stream)
    except ffmpeg_tools.FfmpegError as exc:
        raise ProducerError(str(exc)) from exc
    service.store.update_project(project_id, audio_path="audio/original.wav")
    service.store.touch(project_id)
    CHANNEL.info(
        f"抽音轨完成：{source.name}（第 {stream} 条）"
        f"{' · 引用' if project.get('source_linked') else ''}"
        f" · {probe_duration(target):.1f}s",
        source="dubbing",
        project=project_id,
        stream=stream,
        size=target.stat().st_size if target.is_file() else 0,
    )
    return target


def rename(service: DubbingService, project_id: str, name: str) -> dict[str, Any]:
    project = service._project(project_id)
    value = str(name or "").strip()
    if not value:
        raise ProducerError("项目名不能为空。")
    if value == project["name"]:
        return service.detail(project_id)
    service.store.update_project(project_id, name=value[:120])
    CHANNEL.info(
        f"项目改名：{project['name']} → {value[:120]}",
        source="dubbing",
        project=project_id,
    )
    return service.detail(project_id)


def update_options(
    service: DubbingService, project_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """更新混音电平与非破坏性裁剪区间 ``cuts``，刷新 ``content_at``。"""
    project = service._project(project_id)
    options = dict(project["options"])
    # 三条轨各自一个电平；−60 dB 当静音，界面上就是滑块最左端。
    for key in ("original_gain", "dub_gain", "accompaniment_gain"):
        if key in payload:
            try:
                gain = float(payload[key])
            except (TypeError, ValueError) as exc:
                raise ProducerError(f"{key} 必须是数字。") from exc
            if not math.isfinite(gain):
                raise ProducerError(f"{key} 不是有效数字。")
            options[key] = max(-60.0, min(12.0, gain))
    cuts_changed = False
    if "cuts" in payload:
        service._ensure_idle(project_id)
        normalized = normalize_cuts(
            payload["cuts"], int(project.get("duration_ms") or 0)
        )
        previous = cuts_of(project)
        cuts_changed = normalized != previous
        options["cuts"] = normalized
        if cuts_changed:
            # 记前像：撤销就是把这组区间原样放回去。
            service._record_undo(project_id, "cuts", {"cuts": previous})
    service.store.update_project(project_id, options=options)
    service.store.touch(project_id)
    if cuts_changed:
        CHANNEL.info(
            f"更新裁剪区间：{len(options['cuts'])} 段"
            if options["cuts"]
            else "清空裁剪区间",
            source="dubbing",
            project=project_id,
            cuts=len(options["cuts"]),
        )
        if service.store.cues(project_id):
            service.sync_subtitles(project_id)
    return service.detail(project_id)


def media_path(
    service: DubbingService, project_id: str, kind: str, name: str = ""
) -> Path:
    """取一个可下载/可播放的产物路径；越界与不存在都在这里挡掉。"""
    project = service._project(project_id)
    folder = service.folder(project_id).resolve()
    if kind == "source":
        path = service.source_file(project)
        # 引用导入的源文件在项目外：只放行这一个已知路径，不放开整个目录。
        if project.get("source_linked"):
            resolved = path.resolve()
            if not resolved.is_file():
                raise ProducerError(
                    "引用的源文件不在了：在项目页重新指定路径后再播放或导出。"
                )
            return resolved
    elif kind == "original":
        path = service.original(project)
    elif kind == "vocal":
        path = folder / "out" / "vocal.wav"
    elif kind == "mix":
        path = folder / "out" / "mix.wav"
    elif kind == "subtitle":
        path = folder / "out" / (name or "subtitles.srt")
    elif kind == "export":
        path = folder / "out" / name
    elif kind == "cue":
        cue = service.store.cue(name)
        if cue is None or cue["project_id"] != project_id or not cue["audio"]:
            raise ProducerError("这一段还没有音频。")
        path = folder / cue["audio"]
    else:
        raise ProducerError(f"不认识这种产物：{kind}。")
    resolved = path.resolve()
    if not resolved.is_relative_to(folder) or not resolved.is_file():
        raise ProducerError("产物不存在或已被清理。")
    return resolved
