"""历史用例：录音、内录、生成物三类音频的索引，以及「入库 / 删除」两个写动作。

**索引只读盘，不建第二份状态。** 三类音频各自有家：

- 生成物：``<引擎保存目录>/<音色>/<文件>`` 与 ``<缓存根>/<引擎>/<音色>/<文件>``；
- 录音与内录：``<数据目录>/recordings/<文件>``，按文件名前缀区分两类。

条目的 id 就是定位串（``gen/<引擎 key>/<音色目录>/<文件>``、``rec/<文件>``），
入库与删除都按它反查路径。尺寸、时长、文本、情绪都在各自目录的 sidecar 里，
与音色库看到的是同一份东西。

**入库 = 复制一份进音色目录**，源文件不动。样例必须落在音色目录里才活得过缓存清理，
所以这里不做「引用缓存」那种省磁盘的做法。目标音色的样例只写核心字段（文字、情绪、
生成参数、时长）；源目录的 sidecar 记一笔 ``absorbed``（这条音频进了哪几条音色）。
归属（``origin``）只写给平台音色——本地音色的目录就是它自己的家；写完盘当场把索引
跟上（:meth:`LibraryService.sync_local_folder`），不依赖下一次扫描。
"""

from __future__ import annotations

import os
import re
import shutil
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.domain import placement
from app.domain.models import voice_id_for
from app.engines.registry import list_engines
from app.infra import archive, recordings, sidecar
from app.infra.audioprobe import probe_duration_cached, probe_many
from app.infra.config import load_config
from app.infra.db import path_key
from app.infra.loghub import CHANNEL
from app.infra.sidecar import Sidecar, read_sidecar, write_sidecar
from app.infra.trash import move_to_trash
from app.usecase.library import LibraryError

__all__ = ["AudioError", "absorb", "discard", "index"]

#: 文件名开头的时间戳（``20261111-144814-01.wav``）。取不到就用 mtime。
_STAMP = re.compile(r"^(\d{8})-(\d{6})")

#: 索引缓存。读盘成本随产物增长，合成 / 录音 / 入库 / 删除都会主动 :func:`forget`，
#: 同时比对 sidecar 写入版本与录音目录 mtime，缓存窗口可以放宽到 30 秒。
_TTL = 30.0
_CACHE: dict[str, Any] = {
    "at": 0.0,
    "revision": -1,
    "rec_mtime": -1,
    "lookup": None,
    "service": None,
    "items": [],
}


class AudioError(RuntimeError):
    """历史的业务错误；``code`` 进错误码表，``message`` 可直接展示。"""

    def __init__(self, message: str, *, code: str = "audio_failed", status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def forget() -> None:
    """丢掉索引缓存：写动作之后调一次，下一读立刻看到结果。"""
    _CACHE["at"] = 0.0
    _CACHE["revision"] = -1
    _CACHE["rec_mtime"] = -1
    _CACHE["lookup"] = None
    _CACHE["service"] = None


# -- 索引 --------------------------------------------------------------- #


def _created(path: Path, mtime: float | None = None) -> int:
    match = _STAMP.match(path.name)
    if match:
        try:
            return int(datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").timestamp())
        except ValueError:
            pass
    if mtime is not None:
        return int(mtime)
    try:
        return int(path.stat().st_mtime)
    except OSError:
        return 0


def _files_with_stats(folder: Path) -> list[tuple[Path, int, float]]:
    """一个目录里的音频及其 ``(size, mtime)``，新的在前（单次 scandir）。读不动当空。"""
    found: list[tuple[Path, int, float]] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if not entry.is_file():
                        continue
                    if not entry.name.lower().endswith(archive.AUDIO_SUFFIXES):
                        continue
                    stat = entry.stat()
                    found.append((Path(entry.path), stat.st_size, stat.st_mtime))
                except OSError:
                    continue
    except OSError:
        return []
    found.sort(key=lambda item: item[0].name, reverse=True)
    return found


def _voice_name(
    folder: Path,
    side: Sidecar,
    *,
    engine_key: str = "",
    voice_id: str = "",
    voice_names: Mapping[str, str] | None = None,
) -> str:
    """优先使用库内人类可读显示名（把平台目录 id 还原成人名），再退回 sidecar 与目录名。"""
    if voice_names:
        if voice_id and voice_names.get(voice_id):
            return voice_names[voice_id]
        if engine_key:
            by_folder = voice_names.get(f"{engine_key}:{folder.name}")
            if by_folder:
                return by_folder
    return str(side.display or "").strip() or folder.name


def _audio_folders(root: Path) -> list[tuple[Path, list[tuple[Path, int, float]]]]:
    """递归遍历 ``root`` 下直接含音频的目录，跳过纯分组父目录。

    全程使用 ``os.scandir`` 一次拿齐文件与 ``(size, mtime)``，仅在遇到符号链接时
    做 ``resolve`` 环防护，避免在千级目录上逐个触发 Windows ``Path.resolve()``。
    """
    found: list[tuple[Path, list[tuple[Path, int, float]]]] = []
    seen_symlinks: set[Path] = set()
    top: list[Path] = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        top.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        return []
    top.sort(key=lambda p: p.name)
    stack: list[Path] = list(reversed(top))
    while stack:
        current = stack.pop()
        files: list[tuple[Path, int, float]] = []
        subdirs: list[Path] = []
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir():
                            if entry.is_symlink():
                                resolved = Path(entry.path).resolve()
                                if resolved in seen_symlinks:
                                    continue
                                seen_symlinks.add(resolved)
                            subdirs.append(Path(entry.path))
                        elif entry.is_file() and entry.name.lower().endswith(archive.AUDIO_SUFFIXES):
                            stat = entry.stat()
                            files.append((Path(entry.path), stat.st_size, stat.st_mtime))
                    except OSError:
                        continue
        except OSError:
            continue
        if files:
            files.sort(key=lambda item: item[0].name, reverse=True)
            found.append((current, files))
        if subdirs:
            subdirs.sort(key=lambda p: p.name)
            stack.extend(reversed(subdirs))
    return found


def _rel_prefix(root: Path, canon_root: Path) -> str | None:
    """``root`` 相对规范根 ``canon_root`` 的一次计算前缀，免去循环内每文件 ``resolve``。"""
    try:
        rel = root.resolve().relative_to(canon_root.resolve()).as_posix()
    except (OSError, ValueError):
        return None
    return "" if rel == "." else rel


def _fill_durations(
    records: list[tuple[dict[str, Any], Path, int, float, dict[str, Any]]],
    *,
    ffprobe: str,
    duration_lookup: Callable[[Path], float] | None = None,
    service: Any = None,
) -> None:
    """按库缓存（批量单连接）→ sidecar 备份（字节数校验）→ 并行 ffprobe 补齐时长，并回写库缓存。"""
    if not records:
        return
    cached_map: dict[str, tuple[int, float, float]] = {}
    if duration_lookup is None and service is not None:
        batch_fn = getattr(service, "durations_of", None)
        if callable(batch_fn):
            try:
                cached_map = batch_fn([path for _, path, _, _, _ in records]) or {}
            except Exception:  # noqa: BLE001 - 查库异常不阻断列表扫描
                cached_map = {}

    pending: list[tuple[dict[str, Any], Path, int, float]] = []
    to_remember: list[tuple[str, int, float, float]] = []

    for item, path, size, mtime, sample in records:
        if duration_lookup is not None:
            try:
                known = float(duration_lookup(path) or 0.0)
            except Exception:  # noqa: BLE001 - 外部查库异常不阻断列表扫描
                known = 0.0
            if known > 0:
                item["duration"] = known
                continue
        elif cached_map:
            hit = cached_map.get(path_key(str(path)))
            if hit is not None and hit[0] == size and hit[1] == mtime and hit[2] > 0:
                item["duration"] = float(hit[2])
                continue

        recorded = sidecar.sample_duration(sample)
        if recorded > 0:
            expected_bytes = sidecar.sample_bytes(sample)
            if expected_bytes > 0 and size == expected_bytes:
                item["duration"] = recorded
                if size > 0:
                    to_remember.append((path_key(str(path)), size, mtime, recorded))
                continue

        pending.append((item, path, size, mtime))

    if pending:
        # 多条缺失时长走并行 probe_many；单条走带进程备忘的 probe_duration_cached。
        if len(pending) == 1:
            item, path, size, mtime = pending[0]
            dur = probe_duration_cached(path, ffprobe_path=ffprobe)
            item["duration"] = dur
            if dur > 0 and size > 0:
                to_remember.append((path_key(str(path)), size, mtime, dur))
        else:
            durations = probe_many([path for _, path, _, _ in pending], ffprobe_path=ffprobe)
            for (item, path, size, mtime), dur in zip(pending, durations):
                item["duration"] = dur
                if dur > 0 and size > 0:
                    to_remember.append((path_key(str(path)), size, mtime, dur))

    if to_remember and service is not None:
        remember_fn = getattr(service, "remember_durations", None)
        if callable(remember_fn):
            try:
                remember_fn(to_remember)
            except Exception as exc:  # noqa: BLE001 - 写回缓存失败不影响展示
                CHANNEL.debug(f"历史页回写时长缓存失败：{exc}", source="audio")


#: 这两项描述的是"生成这段音频时用了什么参考"，不是这条音频自己的属性：
#: 列在行里是一条指向别处的长路径，写进目标音色更是两行无意义的参数。
_REFERENCE_KEYS = ("reference_audio", "reference_text")


def _params(raw: Any) -> list[str]:
    if not isinstance(raw, dict):
        return []
    # 长值是引导指令一类的东西（一句话几十个字），列在行里只会把文本挤没；
    # 参数摘要只回答"这段用了什么"，不铺开原文。
    return [
        f"{key} {value}".strip()
        for key, value in raw.items()
        if str(value).strip() and key not in _REFERENCE_KEYS and len(str(value)) <= 24
    ]


def _sample_params(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in (row.get("params_map") or {}).items()
        if key not in _REFERENCE_KEYS
    }


def _engine_rows() -> list[tuple[str, str, str, Path]]:
    """(kind, key, label, root)：每台引擎的样例目录与缓存目录各一条。"""
    rows: list[tuple[str, str, str, Path]] = []
    for key, engine in list_engines().items():
        label = engine.label
        rows.append(("gen", key, label, archive.engine_root(key, label, create=False)))
        rows.append(("cache", key, label, archive.cache_root(key, label, create=False)))
    return rows


def _generated_items(
    *,
    records: list[tuple[dict[str, Any], Path, int, float, dict[str, Any]]],
    voice_names: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for kind, key, label, root in _engine_rows():
        if not root.is_dir():
            continue
        as_sample = kind == "gen"
        canon_root = archive.canonical_root(key, label, as_sample=as_sample)
        prefix = _rel_prefix(root, canon_root)
        for folder, files in _audio_folders(root):
            side = read_sidecar(folder)
            voice_id = str(side.origin.get("voice_id") or "")
            voice_name = _voice_name(
                folder, side, engine_key=key, voice_id=voice_id, voice_names=voice_names
            )
            folder_rel = folder.relative_to(root).as_posix()
            for path, size, mtime in files:
                sample = side.samples.get(path.name) or {}
                rel_from_root = f"{folder_rel}/{path.name}" if folder_rel != "." else path.name
                if prefix is not None:
                    rel_for_url = f"{prefix}/{rel_from_root}" if prefix else rel_from_root
                else:
                    rel_for_url = archive.rel_for_path(
                        path, key, label, as_sample=as_sample, base_root=canon_root
                    )
                item = {
                    "id": f"{kind}/{key}/{rel_from_root}",
                    "source": "engine",
                    "file": path.name,
                    "path": str(path),
                    "folder": str(folder),
                    "url": archive.generated_url(rel_for_url, key),
                    "engine": label,
                    "engine_key": key,
                    "voice_name": voice_name,
                    "voice_id": voice_id,
                    "text": str(sample.get("text") or ""),
                    "emotion": str(sample.get("emotion") or ""),
                    "params": _params(sample.get("params")),
                    "params_map": dict(sample.get("params") or {}),
                    "duration": 0.0,
                    "created": _created(path, mtime=mtime),
                    "absorbed": list(sample.get("absorbed") or []),
                }
                items.append(item)
                records.append((item, path, size, mtime, sample))
    return items


def _recording_items(
    *,
    records: list[tuple[dict[str, Any], Path, int, float, dict[str, Any]]],
) -> list[dict[str, Any]]:
    root = recordings.root(create=False)
    if not root.is_dir():
        return []
    side = read_sidecar(root)
    items: list[dict[str, Any]] = []
    for path, size, mtime in _files_with_stats(root):
        sample = side.samples.get(path.name) or {}
        # 内录的文件名由 loopback 决定（`内录-…`）；其余都是麦克风录音。
        source = "loopback" if path.name.startswith("内录") else "record"
        item = {
            "id": f"rec/{path.name}",
            "source": source,
            "file": path.name,
            "path": str(path),
            "folder": str(root),
            "url": f"/api/v1/recordings/{quote(path.name)}",
            "engine": "",
            "engine_key": "",
            "voice_name": "",
            "voice_id": "",
            "text": str(sample.get("text") or ""),
            "emotion": str(sample.get("emotion") or ""),
            "params": [],
            "params_map": {},
            "duration": 0.0,
            "created": _created(path, mtime=mtime),
            "absorbed": list(sample.get("absorbed") or []),
        }
        items.append(item)
        records.append((item, path, size, mtime, sample))
    return items


def _recordings_mtime() -> int:
    root = recordings.root(create=False)
    try:
        return root.stat().st_mtime_ns
    except OSError:
        return 0


def _voice_names_of(service: Any) -> dict[str, str]:
    if service is None:
        return {}
    getter = getattr(service, "voice_display_names", None)
    if not callable(getter):
        return {}
    try:
        return dict(getter() or {})
    except Exception:  # noqa: BLE001 - 查名失败退回目录名
        return {}


def _scan(
    *,
    duration_lookup: Callable[[Path], float] | None = None,
    service: Any = None,
) -> list[dict[str, Any]]:
    ffprobe = load_config().ffprobe_path
    voice_names = _voice_names_of(service)
    records: list[tuple[dict[str, Any], Path, int, float, dict[str, Any]]] = []
    items = [
        *_generated_items(records=records, voice_names=voice_names),
        *_recording_items(records=records),
    ]
    _fill_durations(records, ffprobe=ffprobe, duration_lookup=duration_lookup, service=service)
    items.sort(key=lambda item: item["created"], reverse=True)
    return items


def scan(
    *,
    duration_lookup: Callable[[Path], float] | None = None,
    service: Any = None,
) -> list[dict[str, Any]]:
    """全量条目（带缓存）。写动作之后调 :func:`forget`。"""
    now = time.time()
    rec_mtime = _recordings_mtime()
    if (
        now - _CACHE["at"] < _TTL
        and _CACHE["revision"] == sidecar.revision()
        and _CACHE.get("rec_mtime") == rec_mtime
        and _CACHE.get("lookup") == duration_lookup
        and _CACHE.get("service") is service
    ):
        return _CACHE["items"]
    items = _scan(duration_lookup=duration_lookup, service=service)
    _CACHE.update(
        {
            "at": now,
            "revision": sidecar.revision(),
            "rec_mtime": rec_mtime,
            "lookup": duration_lookup,
            "service": service,
            "items": items,
        }
    )
    return items


def _since(span: str) -> int:
    """时间范围的起点（本地零点）：今天 / 近 7 天 / 近 30 天。"""
    days = {"today": 0, "7d": 6, "30d": 29}.get(span)
    if days is None:
        return 0
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp()) - days * 86400


def index(
    *,
    source: str = "",
    engine: str = "",
    q: str = "",
    status: str = "",
    span: str = "",
    limit: int = 200,
    duration_lookup: Callable[[Path], float] | None = None,
    service: Any = None,
) -> dict[str, Any]:
    """按来源 / 引擎 / 入库状态 / 关键词筛出列表，连同左栏的计数一起给。"""
    items = scan(duration_lookup=duration_lookup, service=service)
    # 音色显示名可随时在音色库修改（平台音色改名不改 sidecar 版本），每次轻查同步一次最新名。
    voice_names = _voice_names_of(service)
    if voice_names:
        for item in items:
            if item["source"] != "engine":
                continue
            resolved = voice_names.get(item["voice_id"]) or (
                voice_names.get(f"{item['engine_key']}:{Path(item['folder']).name}")
                if item["engine_key"]
                else ""
            )
            if resolved:
                item["voice_name"] = resolved
    counts = {"all": len(items), "record": 0, "loopback": 0, "engine": 0}
    engines: dict[str, int] = {}
    for item in items:
        counts[item["source"]] = counts.get(item["source"], 0) + 1
        if item["source"] == "engine" and item["engine"]:
            engines[item["engine"]] = engines.get(item["engine"], 0) + 1

    rows = items
    since = _since(span)
    if since:
        rows = [item for item in rows if item["created"] >= since]
    if source:
        rows = [item for item in rows if item["source"] == source]
    if engine:
        rows = [item for item in rows if item["engine"] == engine]
    if status == "yes":
        rows = [item for item in rows if item["absorbed"]]
    elif status == "no":
        rows = [item for item in rows if not item["absorbed"]]
    query = q.strip().lower()
    if query:
        rows = [
            item
            for item in rows
            if query
            in f"{item['text']} {item['file']} {item['voice_name']} {item['engine']}".lower()
        ]

    return {
        "object": "list",
        "data": rows[: max(1, limit)],
        "has_more": len(rows) > max(1, limit),
        "total": len(rows),
        "unabsorbed": sum(1 for item in rows if not item["absorbed"]),
        "counts": counts,
        "engines": [{"label": label, "count": count} for label, count in engines.items()],
    }


# -- 入库 --------------------------------------------------------------- #


def _voice_folder(service: Any, voice: Any) -> Path:
    """一条音色的样例该落在哪个目录：它自己的家；平台音色没有家时退回引擎保存目录。"""
    folder = str(getattr(voice, "folder", "") or "").strip()
    if folder:
        return Path(folder)
    engine = list_engines().get(str(voice.source or ""))
    label = engine.label if engine else str(voice.source or "未命名")
    return archive.voice_dir(
        str(voice.source or ""),
        label,
        voice.name or voice.id,
        create=False,
        groups=placement.groups_of(getattr(voice, "payload", None)),
    )


def _check_folder(folder: Path) -> Path:
    """新建音色的目标目录：必须在用户配的扫描根之内，否则它会「建了但看不见」。"""
    roots = [Path(item) for item in load_config().folders if str(item).strip()]
    target = folder.resolve()
    for root in roots:
        try:
            if target == root.resolve() or target.is_relative_to(root.resolve()):
                return target
        except OSError:
            continue
    raise AudioError(
        "归属文件夹不在音色库的扫描目录内，入库后不会出现在音色库里。",
        code="folder_outside_scan",
    )


def _create_voice(target: dict[str, Any]) -> tuple[Path, str]:
    """新建一条本地音色：建目录 + 写 sidecar。返回 (目录, 名称)。"""
    name = archive.safe_segment(str(target.get("name") or "").strip(), fallback="")
    if not name:
        raise AudioError("新建音色需要名称。", code="name_required")
    base = str(target.get("folder") or "").strip()
    if not base:
        folders = [str(item) for item in load_config().folders if str(item).strip()]
        if not folders:
            raise AudioError("音色库还没有扫描目录，先到设置里加一个。", code="no_scan_root")
        base = folders[0]
    folder = _check_folder(Path(base) / name)
    if folder.exists():
        raise AudioError(f"「{name}」已存在。", code="voice_exists", status=409)
    folder.mkdir(parents=True)
    write_sidecar(
        folder,
        Sidecar(
            display=name,
            gender=str(target.get("gender") or ""),
            language=str(target.get("language") or ""),
        ),
    )
    return folder, name


def _voice_target(service: Any, target: dict[str, Any], row: dict[str, Any]) -> tuple[Path, Any]:
    """解析这一条的落点：(目录, 目标音色)。"""
    kind = str(target.get("kind") or "")
    if kind == "origin":
        voice_id = str(row.get("voice_id") or "")
        if not voice_id:
            raise AudioError("这条音频不属于任何音色，需要指定目标。", code="target_required")
        voice = service.get_voice(voice_id)
        return _voice_folder(service, voice), voice
    if kind == "voice":
        voice_id = str(target.get("voice_id") or "")
        if not voice_id:
            raise AudioError("没有选择目标音色。", code="target_required")
        voice = service.get_voice(voice_id)
        return _voice_folder(service, voice), voice
    raise AudioError("入库目标不明确。", code="target_required")


def _copy_into(folder: Path, source: Path) -> Path:
    """把音频复制进音色目录，返回落点。

    同名同大小 = 已经入过这一条，直接复用（幂等）；同名不同大小 = 另一段音频撞了名字，
    加序号而不是覆盖。
    """
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    try:
        if target.exists() and target.stat().st_size == source.stat().st_size:
            return target
    except OSError:
        pass
    if target.exists():
        for n in range(2, 100):
            candidate = folder / f"{source.stem}-{n}{source.suffix}"
            if not candidate.exists():
                target = candidate
                break
    shutil.copy2(source, target)
    return target


def _set_main(folder: Path, name: str) -> None:
    side = read_sidecar(folder)
    if side.main_sample == name:
        return
    side.main_sample = name
    write_sidecar(folder, side)


def absorb(service: Any, ids: list[str], target: dict[str, Any]) -> list[dict[str, Any]]:
    """把这几条音频登记为某条音色的样例。返回每条的去处。"""
    items = {item["id"]: item for item in scan()}
    rows = [items[item_id] for item_id in ids if item_id in items]
    if not rows:
        raise AudioError("音频不存在，可能已被清理。", code="audio_not_found", status=404)

    emotion = str(target.get("emotion") or "")
    main = bool(target.get("main_sample"))
    folder: Path | None = None
    voice_id = ""
    voice_name = ""

    if str(target.get("kind") or "") == "new":
        folder, voice_name = _create_voice(target)
        voice_id = voice_id_for(str(folder))
    elif str(target.get("kind") or "") == "origin":
        # 回原音色只在这一批同源时成立；前端也是按这个条件给默认项的。
        same = {str(item.get("voice_id") or "") for item in rows}
        if len(same) != 1 or "" in same:
            raise AudioError("这批音频不属于同一条音色，需要指定目标。", code="target_required")

    done: list[dict[str, Any]] = []
    local_folders: list[Path] = []
    platform_targets: dict[str, Path] = {}
    for row in rows:
        if folder is not None:
            target_folder, voice_obj = folder, None
            target_voice, name = voice_id, voice_name
        else:
            target_folder, voice_obj = _voice_target(service, target, row)
            target_voice, name = voice_obj.id, voice_obj.shown_name
        # 归属只写给平台音色：本地音色的样例目录就是它自己的家，把自己的 id 写进
        # origin 会让扫描把它当成"某条平台音色的样例目录"而整条隐藏。
        origin = (
            {"voice_id": target_voice, "engine": row["engine_key"] or voice_obj.source}
            if voice_obj is not None and not voice_obj.is_local
            else None
        )
        if voice_obj is not None and not voice_obj.is_local:
            platform_targets[target_voice] = target_folder
        elif target_folder not in local_folders:
            local_folders.append(target_folder)
        source = Path(row["path"])
        dest = _copy_into(target_folder, source)
        archive.record_sample(
            target_folder,
            dest.name,
            text=row["text"],
            emotion=emotion or row["emotion"],
            params=_sample_params(row),
            origin=origin,
        )
        archive.note_absorbed(
            Path(row["folder"]), row["file"], voice_id=target_voice, name=name
        )
        if main and dest.name != "":
            _set_main(target_folder, dest.name)
        done.append({"voice_id": target_voice, "name": name, "file": dest.name})

    forget()
    service.invalidate_generated()
    sync_samples = getattr(service, "sync_voice_samples", None)
    if callable(sync_samples):
        for target_voice, target_folder in platform_targets.items():
            sync_samples(target_voice, target_folder)
    for target_folder in local_folders:
        # 文件与 sidecar 都已落盘，索引当场跟上：入库完立刻可见，不需要再扫描。
        # 平铺根目录（每个文件一条音色）不归这条路管，交还后台扫描收尾。
        if service.sync_local_folder(target_folder) is None:
            try:
                service.start_scan()
            except LibraryError as exc:
                # 同步扫描已在跑：稍后它自己会把这个目录扫进去，这里不必再做什么。
                CHANNEL.warning(f"入库后的收尾扫描未启动：{exc}", source="library")
    return done


# -- 删除 --------------------------------------------------------------- #


def _resolve(item_id: str) -> Path:
    """定位串 → 绝对路径。越界、不存在一律报错（不返回"路径不合法"，那会泄露目录）。"""
    kind, _, rest = item_id.partition("/")
    if kind == "rec":
        root = recordings.root(create=False)
        target = archive.resolve_within(root, rest)
    elif kind in {"gen", "cache"}:
        key, _, tail = rest.partition("/")
        engine = list_engines().get(key)
        if engine is None:
            target = None
        else:
            root = (
                archive.engine_root(key, engine.label, create=False)
                if kind == "gen"
                else archive.cache_root(key, engine.label, create=False)
            )
            target = archive.resolve_within(root, tail)
    else:
        target = None
    if target is None or not target.is_file():
        raise AudioError("音频不存在，可能已被清理。", code="audio_not_found", status=404)
    return target


def discard(ids: list[str], *, service: Any = None) -> int:
    """把这几条音频移进回收站。生成物连 sidecar 记录一起摘；录音只有文件。"""
    removed = 0
    affected: dict[str, Path] = {}
    try:
        for item_id in ids:
            target = _resolve(item_id)
            if item_id.startswith("rec/"):
                move_to_trash(target)
            else:
                if item_id.startswith("gen/"):
                    origin_id = str(read_sidecar(target.parent).origin.get("voice_id") or "").strip()
                    if origin_id:
                        affected[origin_id] = target.parent
                archive.discard_audio(target)
            removed += 1
    finally:
        if removed:
            forget()
            if service is not None:
                invalidate = getattr(service, "invalidate_generated", None)
                if callable(invalidate):
                    invalidate()
                sync_samples = getattr(service, "sync_voice_samples", None)
                if callable(sync_samples):
                    for voice_id, folder in affected.items():
                        try:
                            voice = service.get_voice(voice_id)
                        except LibraryError:
                            voice = None
                        if voice is not None and not voice.is_local:
                            sync_samples(voice_id, folder)
                        elif voice is not None:
                            sync_samples(voice_id)
    return removed
