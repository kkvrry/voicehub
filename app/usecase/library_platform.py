"""平台音色与样例目录同步内部模块。

由 :mod:`app.usecase.library` 组合调用，负责：

- 平台样例多目录合并搬迁（:func:`_merge_audio_folder` / :func:`consolidate_platform_folders`）；
- 平台音色样例增量同步（:func:`sync_platform_samples` / :func:`sync_voice_samples`）；
- 平台音色登记、归档目录迁移、批量导入、元数据编辑、删除与来源清空。
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.domain import placement
from app.domain.models import (
    SOURCE_LOCAL,
    Sample,
    Voice,
    platform_voice_id,
    voice_id_for,
)
from app.domain.scanner import DEFAULT_MARKS, emotion_of, main_sample_of
from app.engines.base import VoiceMeta
from app.infra import archive, sidecar
from app.infra.audioprobe import probe_many
from app.infra.config import load_config
from app.infra.db import HubDB, path_key
from app.infra.duration_cache import DurationCache
from app.infra.loghub import CHANNEL
from app.infra.sidecar import Sidecar, read_sidecar, sample_params, write_sidecar
from app.infra.walker import (
    COVER_NAMES,
    FileFacts,
    dir_stamp,
    list_dir,
    read_list_file,
    sample_text,
)
from app.usecase.engines import EngineConfigError, require_engine
from app.usecase.library_scan import (
    LibraryError,
    _audio_files,
    _combined_folder_stamp,
    _empty_generated,
    _GeneratedAudio,
    _write_sidecar_durations,
    engine_root_of,
    is_in_roots,
    sample_seconds,
    scan_generated,
)

#: 语言标记的标签前缀（见 :func:`_merge_tags`）：旧的那条跟着平台的当前值换。
_LANGUAGE_TAG_PREFIX = "语言 "


def _merge_tags(previous: Iterable[str], incoming: Iterable[str]) -> tuple[str, ...]:
    """平台音色的标签：用户写过的留着，插件猜的只在空着时补，**语言标记跟着新的换**。

    整份沿用旧标签会让平台改了语言也看不见（"这句是泰卢固语"永远补不上）；
    整份换成插件猜的又会盖掉用户手打的字（见 tests/test_api 里那条用例）。
    所以正文标签按"旧的优先"，只有语言标记始终按这一次的算——它说的是事实，
    不是口味（旧的那条 `语言 xx` 也随之作废）。
    """
    kept = [tag for tag in previous if tag and not tag.startswith(_LANGUAGE_TAG_PREFIX)]
    fresh = [tag for tag in incoming if tag and not tag.startswith(_LANGUAGE_TAG_PREFIX)]
    out = list(kept or fresh)
    for tag in incoming:
        if tag.startswith(_LANGUAGE_TAG_PREFIX) and tag not in out:
            out.append(tag)
    return tuple(out)


def _design_prompt_sync(voice: Voice, description: Any) -> dict[str, Any]:
    """设计音色的「描述」就是它的设计描述：改这一格等于改每次发出去的描述。

    凭据只在 ``payload["design_prompt"]`` 一处（``domain/credential.py`` 照它判定），
    所以这里必须一起写；只改显示用的 ``description`` 会让界面说着 A、实际发着 B。
    不是设计音色（payload 里没有这一项）就原样返回。
    """
    payload = dict(voice.payload or {})
    if description is None or "design_prompt" not in payload:
        return payload
    text = str(description or "").strip()
    if text != str(payload.get("design_prompt") or "").strip():
        payload["design_prompt"] = text
    return payload


def _platform_main_sample(
    audio_names: list[str], *, side_main: str = "", stored_main: str = ""
) -> str:
    """平台音色主样例判定：sidecar 指定 → 库内已有 → 默认标记 → 最新生成的（时间戳最大）。"""
    if not audio_names:
        return ""
    if side_main and side_main in audio_names:
        return side_main
    if stored_main and stored_main in audio_names:
        return stored_main
    for mark in DEFAULT_MARKS:
        for name in audio_names:
            stem = name.lower().rsplit(".", 1)[0]
            if stem == mark or stem.startswith((mark + "_", mark + "-")):
                return name
    return audio_names[-1]


def _unique_target(folder: Path, filename: str) -> Path:
    """目标目录里找一个不重名的路径：没冲突用原名，冲突则顺延 ``<stem>-2<ext>``、``-3``…"""
    candidate = folder / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    serial = 2
    while True:
        candidate = folder / f"{stem}-{serial}{suffix}"
        if not candidate.exists():
            return candidate
        serial += 1


def _merge_audio_folder(
    src: Path,
    dst: Path,
    *,
    default_origin: Mapping[str, str] | None = None,
) -> bool:
    """把 ``src`` 的音频与 ``voice.json`` 合并搬迁进 ``dst``，同名自动顺延改名、绝不丢文件。

    :returns: ``src`` 中的音频是否已全部迁出（部分失败时保留原目录与未迁出记录）。
    """
    if not src.is_dir():
        return True
    try:
        if dst.exists() and src.resolve() == dst.resolve():
            return True
    except OSError:
        return False
    dst.mkdir(parents=True, exist_ok=True)
    src_side = read_sidecar(src)
    dst_side = read_sidecar(dst)
    dst_samples: dict[str, dict[str, Any]] = {
        key: dict(value) for key, value in dst_side.samples.items()
    }
    src_samples: dict[str, dict[str, Any]] = {
        key: dict(value) for key, value in src_side.samples.items()
    }
    renamed: dict[str, str] = {}
    moved_any = False
    all_audio_moved = True

    try:
        entries = sorted(src.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        CHANNEL.warning(f"读取待合并目录失败：{src}（{exc}）", source="library")
        return False

    for path in entries:
        if path.name == sidecar.SIDECAR_NAME:
            continue
        if path.is_file() and path.suffix.lower() in archive.AUDIO_SUFFIXES:
            target = _unique_target(dst, path.name)
            try:
                shutil.move(str(path), str(target))
            except OSError as exc:
                CHANNEL.warning(f"合并样例文件失败：{path} → {target}（{exc}）", source="library")
                all_audio_moved = False
                continue
            moved_any = True
            renamed[path.name] = target.name
            if path.name in src_samples:
                dst_samples[target.name] = src_samples.pop(path.name)
            txt_src = src / f"{path.stem}.txt"
            if txt_src.is_file():
                txt_dst = dst / f"{target.stem}.txt"
                if not txt_dst.exists():
                    try:
                        shutil.move(str(txt_src), str(txt_dst))
                    except OSError:
                        pass

    # 其余非 sidecar、非音频文件（如封面、剩余 .txt）不覆盖已有同名文件
    for path in entries:
        if path.name == sidecar.SIDECAR_NAME or not path.exists():
            continue
        if path.is_file() and path.suffix.lower() in archive.AUDIO_SUFFIXES:
            continue
        target = dst / path.name
        if not target.exists():
            try:
                shutil.move(str(path), str(target))
            except OSError:
                pass

    if moved_any or (src_side.origin and not dst_side.origin):
        merged_main = dst_side.main_sample
        if not merged_main and src_side.main_sample:
            mapped_main = renamed.get(src_side.main_sample, src_side.main_sample)
            if (dst / mapped_main).is_file():
                merged_main = mapped_main
        merged_origin = (
            dict(dst_side.origin)
            or dict(src_side.origin)
            or {str(k): str(v) for k, v in (default_origin or {}).items() if str(v).strip()}
        )
        write_sidecar(
            dst,
            Sidecar(
                gender=dst_side.gender or src_side.gender,
                age=dst_side.age or src_side.age,
                language=dst_side.language or src_side.language,
                tags=dst_side.tags or src_side.tags,
                description=dst_side.description or src_side.description,
                display=dst_side.display or src_side.display,
                main_sample=merged_main,
                favorite=dst_side.favorite if dst_side.favorite is not None else src_side.favorite,
                hidden=dst_side.hidden if dst_side.hidden is not None else src_side.hidden,
                samples=dst_samples,
                origin=merged_origin,
            ),
        )

    if all_audio_moved:
        (src / sidecar.SIDECAR_NAME).unlink(missing_ok=True)
        try:
            if not any(src.iterdir()):
                src.rmdir()
        except OSError:
            pass
    elif moved_any:
        write_sidecar(
            src,
            Sidecar(
                gender=src_side.gender,
                age=src_side.age,
                language=src_side.language,
                tags=src_side.tags,
                description=src_side.description,
                display=src_side.display,
                main_sample=src_side.main_sample
                if src_side.main_sample in src_samples
                else "",
                favorite=src_side.favorite,
                hidden=src_side.hidden,
                samples=src_samples,
                origin=src_side.origin,
            ),
        )
    return all_audio_moved


def find_platform_folders(
    db: HubDB,
    voice: Voice,
    *,
    generated_index_fn: Callable[[str], _GeneratedAudio],
    linked: Mapping[str, Voice] | None = None,
    index: _GeneratedAudio | None = None,
) -> list[Path]:
    """为一条平台音色查找其本地样例目录（优先扫描根绑定目录，其次引擎保存目录）。"""
    linked_map = linked if linked is not None else db.linked_locals()
    owner = linked_map.get(voice.id)
    if owner is not None and owner.folder:
        owner_dir = Path(owner.folder)
        if owner_dir.is_dir() and _audio_files(owner_dir):
            return [owner_dir]
    if not voice.source:
        return []
    idx = index if index is not None else generated_index_fn(voice.source)
    files = idx.for_voice(voice.id, voice.shown_name, voice.name)
    if not files:
        return []
    seen: dict[Path, None] = {}
    for path in files:
        seen.setdefault(path.parent, None)
    return list(seen)


def canonical_platform_folder(voice: Voice) -> Path | None:
    """平台音色在引擎保存目录下的规范目录（按稳定 ``voice.name`` + ``archive_path``）。"""
    if not voice.source or not voice.name:
        return None
    try:
        engine = require_engine(voice.source)
    except EngineConfigError:
        return None
    return archive.voice_dir(
        voice.source,
        engine.label,
        voice.name,
        create=False,
        groups=placement.groups_of(voice.payload),
    )


def consolidate_platform_folders(
    voice: Voice,
    folders: list[Path],
    *,
    scan_roots: list[Path],
    invalidate_fn: Callable[[str], None],
) -> tuple[list[Path], set[Path]]:
    """把同一平台音色散落在多个引擎保存目录的音频合并回单一主目录。

    - 严禁挪动 ``scan_roots`` 下的用户本地目录；
    - 主目录优先选规范目录（``voice.name``）、其次库内已有 ``voice.folder``、否则首目录；
    - 次要引擎目录内同名音频自动顺延改名（``<stem>-2<ext>``）并合并 ``voice.json``，
      迁空后删除旧目录；若因权限/占用合并失败，保留原目录走多目录兜底不丢文件。
    """
    deduped: list[Path] = []
    seen_keys: set[str] = set()
    for fld in folders:
        key = path_key(str(fld))
        if key not in seen_keys and fld.is_dir():
            seen_keys.add(key)
            deduped.append(fld)
    if len(deduped) <= 1:
        return deduped, set()

    in_root = {fld: is_in_roots(str(fld), scan_roots) for fld in deduped}
    movable = [fld for fld in deduped if not in_root[fld]]
    if not movable:
        return deduped, set()

    # 若同时存在扫描根绑定目录与引擎目录，扫描根目录保持只读不动；引擎目录之间合并到主目录。
    scan_bound = [fld for fld in deduped if in_root[fld]]
    canonical = canonical_platform_folder(voice)
    canonical_key = path_key(str(canonical)) if canonical is not None else ""
    stored_key = path_key(voice.folder) if voice.folder else ""

    if scan_bound:
        primary = scan_bound[0]
    else:
        primary = (
            next(
                (fld for fld in movable if canonical_key and path_key(str(fld)) == canonical_key),
                None,
            )
            or next(
                (fld for fld in movable if stored_key and path_key(str(fld)) == stored_key),
                None,
            )
            or movable[0]
        )

    origin = {"voice_id": voice.id, "engine": voice.source} if voice.source else None
    kept: list[Path] = [primary]
    kept.extend(fld for fld in scan_bound if fld != primary)
    merged_targets: set[Path] = set()
    for sec in movable:
        if path_key(str(sec)) == path_key(str(primary)):
            continue
        if _merge_audio_folder(sec, primary, default_origin=origin):
            merged_targets.add(primary)
        else:
            kept.append(sec)
    if merged_targets:
        invalidate_fn(voice.source)
    return kept, merged_targets


def sync_platform_samples(
    db: HubDB,
    *,
    cache: DurationCache,
    ffprobe: str,
    scan_roots: list[Path],
    engine_root_of_fn: Callable[[str], Path | None] = engine_root_of,
    scan_generated_fn: Callable[[Path], _GeneratedAudio] = scan_generated,
    generated_index_fn: Callable[[str], _GeneratedAudio],
    consolidate_fn: Callable[..., tuple[list[Path], set[Path]]],
    invalidate_fn: Callable[..., None],
) -> None:
    """扫描收尾：增量同步引擎保存目录与扫描根绑定目录的样例进对应平台音色的 ``hub.db`` 行。

    - 不生成第二条 ``local`` 音色；
    - 目录指纹未变且所有样例时长均已量出时整条跳过；
    - 未命中缓存的时长通过 :func:`probe_many` 批量并行实测后回填 ``hub.db``
      （引擎目录内同时回写 ``voice.json``）。
    """
    platforms = db.platform_voices()
    if not platforms:
        return
    stamps = db.platform_stamps()
    linked = db.linked_locals()
    by_source: dict[str, list[Voice]] = {}
    for voice in platforms.values():
        by_source.setdefault(voice.source, []).append(voice)

    # 待提交的库更新（无待量时长可直接落库；有待量时长的等 probe_many 回填后再组装）。
    db_updates: list[tuple[str, str, str, str, tuple[Sample, ...], str]] = []
    pending_voices: list[dict[str, Any]] = []
    pending_probes: list[tuple[dict[str, Any], Path, Path, int, bool]] = []
    sides_by_folder: dict[Path, Sidecar] = {}

    for source, voice_list in by_source.items():
        root = engine_root_of_fn(source)
        index = scan_generated_fn(root) if root is not None else _empty_generated()
        sides_by_folder.update(index.sides)
        for voice in voice_list:
            folders = find_platform_folders(
                db, voice, generated_index_fn=generated_index_fn, linked=linked, index=index
            )
            if not folders and voice.folder:
                existing_dir = Path(voice.folder)
                if existing_dir.is_dir() and _audio_files(existing_dir):
                    folders = [existing_dir]
            if not folders:
                if voice.folder or voice.samples or voice.main_sample or voice.cover:
                    db_updates.append((voice.id, "", "", "", (), ""))
                continue

            if len(folders) > 1:
                folders, merged_targets = consolidate_fn(voice, folders, scan_roots=scan_roots)
                for target_fld in merged_targets:
                    sides_by_folder.pop(target_fld, None)

            folder_facts: list[tuple[Path, FileFacts]] = []
            newest_name = ""
            primary_folder = folders[0]
            for fld in folders:
                facts, _subdirs = list_dir(fld)
                audios = sorted(
                    name for name in facts if Path(name).suffix.lower() in archive.AUDIO_SUFFIXES
                )
                if not audios:
                    continue
                folder_facts.append((fld, facts))
                if audios[-1] > newest_name:
                    newest_name = audios[-1]
                    primary_folder = fld
            if not folder_facts:
                if voice.folder or voice.samples or voice.main_sample or voice.cover:
                    db_updates.append((voice.id, "", "", "", (), ""))
                continue

            stamp = _combined_folder_stamp(folder_facts)
            if (
                voice.folder == str(primary_folder)
                and stamps.get(voice.id) == stamp
                and voice.samples
                and all(sample.duration > 0 for sample in voice.samples)
            ):
                continue

            earlier = {sample.file: sample for sample in voice.samples}
            drafts: dict[str, dict[str, Any]] = {}
            primary_side: Sidecar | None = None
            primary_facts: FileFacts = {}
            for fld, facts in folder_facts:
                side = sides_by_folder.get(fld)
                if side is None:
                    side = sides_by_folder[fld] = read_sidecar(fld)
                if fld == primary_folder:
                    primary_side = side
                    primary_facts = facts
                listed = read_list_file(fld, facts)
                in_scan_root = is_in_roots(str(fld), scan_roots)
                audios = sorted(
                    name for name in facts if Path(name).suffix.lower() in archive.AUDIO_SUFFIXES
                )
                for name in audios:
                    if name in drafts:
                        continue
                    size, mtime, _mtime_ns = facts[name]
                    entry = side.samples.get(name, {})
                    prev = earlier.get(name)
                    path = fld / name
                    seconds, _measured = sample_seconds(
                        db,
                        path,
                        entry,
                        ffprobe=ffprobe,
                        probe=False,
                        cache=cache,
                        size=size,
                        mtime=mtime,
                    )
                    draft: dict[str, Any] = {
                        "file": name,
                        "text": str(
                            entry.get("text")
                            or sample_text(fld, name, listed, facts)
                            or (prev.text if prev is not None else "")
                        ),
                        "emotion": str(
                            entry.get("emotion")
                            or emotion_of(name, voice_name=fld.name)
                            or (prev.emotion if prev is not None else "")
                        ),
                        "tags": tuple(
                            entry.get("tags") or (prev.tags if prev is not None else ())
                        ),
                        "params": sample_params(entry)
                        or (prev.params if prev is not None else ()),
                        "duration": seconds,
                    }
                    if seconds <= 0:
                        pending_probes.append((draft, path, fld, size, not in_scan_root))
                    drafts[name] = draft

            cover = next((name for name in COVER_NAMES if name in primary_facts), "")
            pending_voices.append(
                {
                    "voice": voice,
                    "primary_folder": primary_folder,
                    "folders": [fld for fld, _ in folder_facts],
                    "cover": cover,
                    "side_main": primary_side.main_sample if primary_side is not None else "",
                    "drafts": drafts,
                    "stamp": stamp,
                }
            )

    touched_folders: set[Path] = set()
    if pending_probes:
        durations = probe_many([path for _, path, _, _, _ in pending_probes], ffprobe_path=ffprobe)
        measured_by_folder: dict[Path, dict[str, tuple[float, int]]] = {}
        for (draft, path, fld, size, writable), duration in zip(pending_probes, durations):
            draft["duration"] = duration
            if duration > 0:
                cache.remember(path, duration)
                if writable and size > 0:
                    measured_by_folder.setdefault(fld, {})[path.name] = (duration, size)
        for fld, updates in measured_by_folder.items():
            side = sides_by_folder.get(fld) or read_sidecar(fld)
            _write_sidecar_durations(fld, side, updates)
            touched_folders.add(fld)

    for item in pending_voices:
        voice = item["voice"]
        drafts = item["drafts"]
        audio_names = sorted(drafts)
        samples = tuple(
            Sample(
                file=drafts[name]["file"],
                text=drafts[name]["text"],
                emotion=drafts[name]["emotion"],
                duration=drafts[name]["duration"],
                tags=drafts[name]["tags"],
                params=drafts[name]["params"],
            )
            for name in audio_names
        )
        main = _platform_main_sample(
            audio_names, side_main=item["side_main"], stored_main=voice.main_sample
        )
        stamp = item["stamp"]
        if any(fld in touched_folders for fld in item["folders"]):
            refreshed = [(fld, list_dir(fld)[0]) for fld in item["folders"]]
            stamp = _combined_folder_stamp(refreshed)
        db_updates.append(
            (voice.id, str(item["primary_folder"]), item["cover"], main, samples, stamp)
        )

    db.remember_durations(cache.entries())
    db.update_voices_samples(db_updates)
    if db_updates:
        invalidate_fn()


def sync_voice_samples(
    db: HubDB,
    voice_id: str,
    folder: Path | None = None,
    *,
    sync_local_folder_fn: Callable[[Path], Voice | None],
    find_platform_folders_fn: Callable[[Voice], list[Path]],
    consolidate_fn: Callable[..., tuple[list[Path], set[Path]]],
    invalidate_fn: Callable[[str], None],
) -> Voice | None:
    """将任意本地或平台音色的本地样本目录同步进 ``hub.db``（含 ``probe_cache`` 与 ``voice.json`` 双写）。

    - 本地音色：委托 ``sync_local_folder_fn``（平铺根下仅更新自身样例）；
    - 平台音色：更新 ``voices.folder`` / ``cover`` / ``main_sample`` / ``samples`` / ``scan_stamp``，
      绝不复制为第二条 ``local`` 音色；
    - 时长严格按 ``hub.db → voice.json（字节数校验）→ ffprobe`` 读取，测出新时长时双写
      ``voice.json`` 与 ``hub.db``。
    """
    stored = db.get_voice(voice_id, with_samples=True)
    if stored is None:
        if folder is not None:
            candidate = Path(folder)
            if candidate.is_dir() and voice_id == voice_id_for(str(candidate)):
                return sync_local_folder_fn(candidate)
        return None

    if stored.is_local:
        target = (
            Path(folder)
            if folder is not None
            else (Path(stored.folder) if stored.folder else None)
        )
        if target is None or not target.is_dir():
            return None
        synced = sync_local_folder_fn(target)
        if synced is not None:
            return synced
        # 平铺布局（folder 本身是扫描根）：只同步该音色自己的样例文件。
        ffprobe = load_config().ffprobe_path
        side = read_sidecar(target)
        facts, _ = list_dir(target)
        listed = read_list_file(target, facts)
        measured_updates: dict[str, tuple[float, int]] = {}
        samples_list: list[Sample] = []
        for sample in stored.samples:
            if sample.file not in facts:
                continue
            size, mtime, _ = facts[sample.file]
            entry = side.samples.get(sample.file, {})
            seconds, measured = sample_seconds(
                db,
                target / sample.file,
                entry,
                ffprobe=ffprobe,
                probe=True,
                size=size,
                mtime=mtime,
            )
            if measured and seconds > 0 and size > 0:
                measured_updates[sample.file] = (seconds, size)
            samples_list.append(
                Sample(
                    file=sample.file,
                    text=str(
                        entry.get("text")
                        or sample_text(target, sample.file, listed, facts)
                        or sample.text
                    ),
                    emotion=str(entry.get("emotion") or sample.emotion),
                    duration=seconds,
                    tags=tuple(entry.get("tags") or sample.tags),
                    params=sample_params(entry) or sample.params,
                )
            )
        if measured_updates:
            _write_sidecar_durations(target, side, measured_updates)
        samples = tuple(samples_list)
        main = main_sample_of([s.file for s in samples], side.main_sample)
        db.update_voice_samples(
            stored.id,
            folder=str(target),
            cover=stored.cover,
            main_sample=main,
            samples=samples,
            stamp="",
        )
        return replace(stored, main_sample=main, samples=samples, sample_count=len(samples))

    # 平台音色：确定本地目录（显式传入 → 自动发现绑定目录/引擎目录 + 库内已有目录）
    config = load_config()
    scan_roots = [Path(str(item).strip()) for item in config.folders if str(item).strip()]
    folders: list[Path]
    if folder is not None:
        candidate = Path(folder)
        folders = [candidate] if candidate.is_dir() else []
    else:
        folders = find_platform_folders_fn(stored)
        if stored.folder:
            existing_dir = Path(stored.folder)
            if existing_dir.is_dir() and path_key(str(existing_dir)) not in {
                path_key(str(item)) for item in folders
            }:
                folders.insert(0, existing_dir)
    if len(folders) > 1:
        folders, _merged = consolidate_fn(stored, folders, scan_roots=scan_roots)

    folder_facts: list[tuple[Path, FileFacts]] = []
    newest_name = ""
    primary_folder: Path | None = None
    for fld in folders:
        facts, _ = list_dir(fld)
        audios = sorted(
            name for name in facts if Path(name).suffix.lower() in archive.AUDIO_SUFFIXES
        )
        if not audios:
            continue
        folder_facts.append((fld, facts))
        if primary_folder is None or audios[-1] > newest_name:
            newest_name = audios[-1]
            primary_folder = fld

    if primary_folder is None:
        if stored.folder or stored.samples or stored.main_sample or stored.cover:
            db.update_voice_samples(
                stored.id, folder="", cover="", main_sample="", samples=(), stamp=""
            )
            invalidate_fn(stored.source)
        return replace(stored, folder="", cover="", main_sample="", samples=(), sample_count=0)

    ffprobe = config.ffprobe_path
    earlier = {sample.file: sample for sample in stored.samples}
    collected: dict[str, Sample] = {}
    primary_side = Sidecar()
    primary_facts: FileFacts = {}
    touched = False

    for fld, facts in folder_facts:
        side = read_sidecar(fld)
        if fld == primary_folder:
            primary_side = side
            primary_facts = facts
        listed = read_list_file(fld, facts)
        measured_updates = {}
        audios = sorted(
            name for name in facts if Path(name).suffix.lower() in archive.AUDIO_SUFFIXES
        )
        for name in audios:
            if name in collected:
                continue
            size, mtime, _ = facts[name]
            entry = side.samples.get(name, {})
            prev = earlier.get(name)
            seconds, measured = sample_seconds(
                db, fld / name, entry, ffprobe=ffprobe, probe=True, size=size, mtime=mtime
            )
            if measured and seconds > 0 and size > 0:
                measured_updates[name] = (seconds, size)
            collected[name] = Sample(
                file=name,
                text=str(
                    entry.get("text")
                    or sample_text(fld, name, listed, facts)
                    or (prev.text if prev is not None else "")
                ),
                emotion=str(
                    entry.get("emotion")
                    or emotion_of(name, voice_name=fld.name)
                    or (prev.emotion if prev is not None else "")
                ),
                duration=seconds,
                tags=tuple(entry.get("tags") or (prev.tags if prev is not None else ())),
                params=sample_params(entry) or (prev.params if prev is not None else ()),
            )
        if measured_updates:
            _write_sidecar_durations(fld, side, measured_updates)
            touched = True

    audio_names = sorted(collected)
    samples = tuple(collected[name] for name in audio_names)
    cover = next((name for name in COVER_NAMES if name in primary_facts), "")
    main = _platform_main_sample(
        audio_names, side_main=primary_side.main_sample, stored_main=stored.main_sample
    )
    if touched:
        folder_facts = [(fld, list_dir(fld)[0]) for fld, _ in folder_facts]
    stamp = _combined_folder_stamp(folder_facts)
    db.update_voice_samples(
        stored.id,
        folder=str(primary_folder),
        cover=cover,
        main_sample=main,
        samples=samples,
        stamp=stamp,
    )
    invalidate_fn(stored.source)
    return replace(
        stored,
        folder=str(primary_folder),
        cover=cover,
        main_sample=main,
        samples=samples,
        sample_count=len(samples),
    )


def heal_platform_voice(
    db: HubDB,
    voice: Voice,
    *,
    find_platform_folders_fn: Callable[[Voice], list[Path]],
    sync_voice_samples_fn: Callable[[str, Path | None], Voice | None],
) -> Voice:
    """平台音色读详情时的轻量自愈同步。

    优先直接读 ``hub.db``；老库尚未同步、目录已迁移或目录内容刚变动时，
    仅对这一条音色自愈同步一次进 ``hub.db``。
    """
    if not voice.folder and not voice.samples:
        if find_platform_folders_fn(voice):
            synced = sync_voice_samples_fn(voice.id, None)
            if synced is not None:
                return synced
        return voice
    if voice.folder:
        folder = Path(voice.folder)
        if not folder.is_dir():
            synced = sync_voice_samples_fn(voice.id, None)
            return synced if synced is not None else voice
        facts, _ = list_dir(folder)
        current_stamp = dir_stamp(facts)
        stored_stamp = db.get_voice_stamp(voice.id)
        if current_stamp != stored_stamp:
            # 所有样例均在主目录：直接单目录同步；
            # 否则处于多目录未合并兜底态，先算联合指纹与库内 scan_stamp 比对，一致则直接返回。
            if all(s.file in facts for s in voice.samples):
                synced = sync_voice_samples_fn(voice.id, folder)
                if synced is not None:
                    return synced
            else:
                folders = find_platform_folders_fn(voice)
                if path_key(str(folder)) not in {path_key(str(item)) for item in folders}:
                    folders.insert(0, folder)
                multi_facts = [
                    (fld, fld_facts)
                    for fld in folders
                    for fld_facts in (list_dir(fld)[0],)
                    if any(
                        Path(name).suffix.lower() in archive.AUDIO_SUFFIXES
                        for name in fld_facts
                    )
                ]
                if _combined_folder_stamp(multi_facts) == stored_stamp:
                    return voice
                synced = sync_voice_samples_fn(voice.id, None)
                if synced is not None:
                    return synced
    return voice


def relocate_samples(
    platform: str,
    folder: str,
    old: tuple[str, ...],
    new: tuple[str, ...],
    *,
    invalidate_fn: Callable[[str], None],
) -> Path | None:
    """把一条平台音色的样例目录从旧分组搬到新分组（同盘 rename，不复制音频）。

    搬迁成功返回新目录路径，未搬迁返回 ``None``。
    """
    if old == new or not folder.strip():
        return None
    try:
        engine = require_engine(platform)
    except EngineConfigError:
        return None
    src = archive.voice_dir(platform, engine.label, folder, create=False, groups=old)
    dst = archive.voice_dir(platform, engine.label, folder, create=False, groups=new)
    if not src.is_dir() or src.resolve() == dst.resolve():
        return None
    try:
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        else:
            _merge_audio_folder(src, dst)
    except OSError as exc:  # 搬不动就留着——样例还在，只是位置旧
        CHANNEL.warning(
            f"样例目录没能跟着归档搬动：{src} → {dst}（{exc}）",
            source="library",
            engine=platform,
        )
        return None
    invalidate_fn(platform)
    return dst


def build_platform_voice(
    platform: str,
    meta: VoiceMeta,
    *,
    previous: Voice | None = None,
    payload: dict | None = None,
    relocate_fn: Callable[[str, str, tuple[str, ...], tuple[str, ...]], Path | None],
) -> Voice:
    """由清单条目拼出要写的那一行（不写库）。

    刷新平台元数据时保留已有 ``folder`` / ``cover`` / ``main_sample`` / ``samples``；
    若归档分组发生变化导致目录搬迁，同步更新 ``folder`` 到新路径。
    """
    platform = platform.strip()
    if not platform:
        raise LibraryError("平台名不能为空。")
    if not meta.id.strip():
        raise LibraryError("平台音色 id 不能为空。")
    stored = dict(payload) if payload else (dict(previous.payload) if previous else {})
    if meta.archive_path:
        stored = placement.with_groups(stored, meta.archive_path)
    relocated: Path | None = None
    if previous is not None:
        # 平台改了分类 → 这条音色的样例目录跟着搬（不重下，见 usecase.engines 的
        # "只补缺、按音色认"）。不搬的话同一条音色会在两处各留一份。
        relocated = relocate_fn(
            platform,
            previous.name or meta.id.strip(),
            placement.groups_of(previous.payload),
            placement.groups_of(stored),
        )
    folder = str(relocated) if relocated is not None else (previous.folder if previous else "")
    return Voice(
        id=platform_voice_id(platform, meta.id),
        source=platform,
        name=meta.id.strip(),
        display=meta.name.strip(),
        category=meta.category.strip(),
        description=meta.description.strip(),
        tags=_merge_tags(previous.tags if previous else (), meta.tags),
        gender=previous.gender if previous and previous.gender else meta.gender,
        age=previous.age if previous and previous.age else meta.age,
        language=previous.language if previous and previous.language else meta.language,
        folder=folder,
        cover=previous.cover if previous else "",
        main_sample=previous.main_sample if previous else "",
        samples=previous.samples if previous else (),
        sample_count=previous.sample_count if previous else 0,
        hidden=previous.hidden if previous else False,
        favorite=previous.favorite if previous else False,
        payload=stored,
    )


def add_platform_voice(
    db: HubDB,
    platform: str,
    meta: VoiceMeta,
    *,
    previous: Voice | None = None,
    payload: dict | None = None,
    build_fn: Callable[..., Voice],
) -> Voice:
    """写入/更新一条平台音色（保留已有本地样例目录、封面、主样例与 samples）。"""
    if previous is None and platform.strip() and meta.id.strip():
        previous = db.get_voice(
            platform_voice_id(platform.strip(), meta.id.strip()), with_samples=False
        )
    voice = build_fn(platform, meta, previous=previous, payload=payload)
    db.upsert_voice(voice, with_samples=False)
    return voice


def import_platform_voices(
    db: HubDB,
    platform: str,
    items: tuple[VoiceMeta, ...],
    *,
    build_fn: Callable[..., Voice],
) -> tuple[int, int]:
    """把拉到的平台音色清单写进库，返回 ``(新增, 更新)``。

    只增改、不删；刷新元数据传 ``with_samples=False``，绝不清空已有
    ``folder`` / ``cover`` / ``main_sample`` 与 ``samples`` 表。
    """
    existing = {v.id: v for v in db.list_voices(source=platform)}
    voices: list[Voice] = []
    added = updated = 0
    for meta in items:
        voice_id = platform_voice_id(platform, meta.id)
        previous = existing.get(voice_id)
        if previous is not None:
            updated += 1
        else:
            added += 1
        voices.append(build_fn(platform, meta, previous=previous))
    db.upsert_voices(voices, with_samples=False)
    return added, updated


def update_platform_voice(
    db: HubDB,
    voice: Voice,
    patch: dict[str, Any],
    *,
    get_voice_fn: Callable[[str], Voice],
) -> Voice:
    """平台音色的元数据（显示名、标签、描述、主样例……）。

    改 ``main_sample`` 且存在本地目录时双写 ``voice.json`` 与 ``hub.db``；
    写库传 ``with_samples=False``，绝不破坏已入库的 ``samples``。
    """
    stored = db.get_voice(voice.id, with_samples=True) or voice
    allowed = (
        "display",
        "gender",
        "age",
        "language",
        "tags",
        "description",
        "category",
        "main_sample",
    )
    clean = {k: v for k, v in patch.items() if k in allowed}
    next_main = stored.main_sample
    if "main_sample" in clean:
        requested = str(clean["main_sample"] or "").strip()
        sample_files = [s.file for s in voice.samples]
        if requested:
            if requested not in set(sample_files):
                raise LibraryError(f"「{requested}」不在该音色的样例中。")
            next_main = requested
        else:
            next_main = _platform_main_sample(sample_files)
        if stored.folder and Path(stored.folder).is_dir():
            folder = Path(stored.folder)
            side = read_sidecar(folder)
            write_sidecar(folder, replace(side, main_sample=requested))
            db.set_voice_stamp(voice.id, dir_stamp(list_dir(folder)[0]))
    updated = replace(
        stored,
        display=str(clean.get("display", stored.display) or "").strip(),
        gender=str(clean.get("gender", stored.gender) or "").strip(),
        age=str(clean.get("age", stored.age) or "").strip(),
        language=str(clean.get("language", stored.language) or "").strip(),
        tags=tuple(str(t).strip() for t in clean.get("tags", stored.tags) if str(t).strip()),
        description=str(clean.get("description", stored.description) or "").strip(),
        category=str(clean.get("category", stored.category) or "").strip(),
        main_sample=next_main,
        payload=_design_prompt_sync(stored, clean.get("description")),
    )
    db.upsert_voice(updated, with_samples=False)
    return get_voice_fn(voice.id)


def delete_platform_voice(
    db: HubDB, voice_id: str, *, get_voice_fn: Callable[[str], Voice]
) -> None:
    voice = get_voice_fn(voice_id)
    if voice.is_local:
        raise LibraryError(
            "本地音色的文件位于磁盘上，请使用移除操作（文件将移入回收站）。",
            code="invalid_operation",
        )
    db.delete_voice(voice_id)


def clear_source_voices(db: HubDB, source: str) -> int:
    """清除某个平台来源在库里的全部条目，返回条数。

    只删库：平台音色的条目本身就是音色 id 与元数据；已生成的样例躺在引擎
    保存目录里，仍留在磁盘上。本地音色不属于任何一个平台来源，不接受此操作。
    """
    source = (source or "").strip()
    if not source or source == SOURCE_LOCAL:
        raise LibraryError("只能清除平台来源的音色条目。", code="invalid_operation")
    return db.delete_voices_by_source(source)
