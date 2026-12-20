"""音色库扫描与产物索引内部模块。

由 :mod:`app.usecase.library` 组合调用，负责：

- :class:`LibraryError` 用例层错误定义；
- 后台扫描任务 :class:`_ScanJob` 与后置钩子执行；
- 引擎保存目录产物索引 :class:`_GeneratedAudio` 及并发单飞缓存 :class:`GeneratedIndexCache`；
- 本地根目录增量扫描、sidecar 合并、时长三层读取与生成样例挂载。
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from app.domain.models import GENDERS, SOURCE_LOCAL, Sample, Voice, voice_id_for
from app.domain.scanner import emotion_of, main_sample_of, relative_category
from app.engines.base import KIND_LABELS
from app.engines.registry import list_engines
from app.infra import archive, sidecar
from app.infra.audioprobe import probe_duration_cached
from app.infra.config import load_config
from app.infra.db import HubDB, path_key
from app.infra.duration_cache import DurationCache
from app.infra.loghub import CHANNEL
from app.infra.sidecar import (
    Sidecar,
    read_sidecar,
    sample_bytes,
    sample_duration,
    sample_params,
    write_sidecar,
)
from app.infra.walker import (
    COVER_NAMES,
    FileFacts,
    FoundVoice,
    dir_stamp,
    list_dir,
    read_list_file,
    sample_text,
    walk_root,
)
from app.usecase.engines import EngineConfigError, require_engine

#: 归档分组最多套几层（见 :mod:`app.domain.placement`）。平台分类一层、平台名一层，
#: 再多就不是"归档分组"而是别的东西了；给个上限，免得目录里套了个无底洞。
_MAX_GROUP_DEPTH = 3

#: 产物索引的最长存活时间（秒）。根目录 mtime 变了会立刻重建；往**已有**目录里
#: 添文件不动根目录，只能靠它兜底。写完产物本进程会主动失效，正常用不到。
_GENERATED_TTL = 10.0

_DirStamp = tuple[int, tuple[tuple[str, int], ...]]


class LibraryError(Exception):
    """用例层错误——``code`` 与 ``status`` 随异常一起给出，HTTP 层不再按文案判定。

    :param message: 中文说明（严格、简洁、专业）。
    :param code: 错误码（见 ``app.api.errors.CODES``）。
    :param status: 对应的 HTTP 状态码；缺省 400（请求语义有问题）。
    """

    def __init__(self, message: str, *, code: str = "invalid_value", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _dir_stamp(root: Path) -> _DirStamp:
    """目录指纹：根目录 mtime + 一级子目录（归档分组）的 mtime。

    音色目录套在分组下面（``<引擎目录>/<分类>/<音色>/``），新建音色改的是分组目录的
    mtime、根目录不动——只看根目录的话缓存不会失效，刚写完的样例在下一次索引里查不到。
    """
    groups = tuple(
        sorted((path.name, path.stat().st_mtime_ns) for path in root.iterdir() if path.is_dir())
    )
    return root.stat().st_mtime_ns, groups


def _audio_files(folder: Path) -> list[Path]:
    """一个音色文件夹里的音频，新的在前（文件名是 ``时间戳-序号``）。读不动当空。"""
    try:
        return sorted(
            (
                path
                for path in folder.iterdir()
                if path.is_file() and path.suffix.lower() in archive.AUDIO_SUFFIXES
            ),
            key=lambda path: path.name,
            reverse=True,
        )
    except OSError:
        return []


def _voice_folders(root: Path) -> list[Path]:
    """引擎保存目录下**可能装着音频**的音色文件夹：平铺的老布局与套着分组的都算。

    只往下走到 :data:`_MAX_GROUP_DEPTH` 层；分组目录自己不含音频，天然被排除。
    """
    found: list[Path] = []
    level: list[tuple[Path, int]] = [(root, 0)]
    while level:
        current, depth = level.pop()
        try:
            children = [path for path in current.iterdir() if path.is_dir()]
        except OSError:
            continue
        for child in children:
            found.append(child)
            if depth + 1 < _MAX_GROUP_DEPTH:
                level.append((child, depth + 1))
    return found


@dataclass(frozen=True, slots=True)
class _GeneratedAudio:
    """一台引擎保存目录里的产物索引：按归属 id 认（正本），文件夹名只给老数据兜底。

    ``sides`` 顺手存着每个文件夹的 sidecar：挂样例时要读文字 / 情绪 / 参数，
    索引阶段已经读过一遍，再读一次就是白跑一趟磁盘。
    """

    by_id: dict[str, list[Path]]
    by_name: dict[str, list[Path]]
    sides: dict[Path, Sidecar]

    def for_voice(self, voice_id: str, *names: str) -> list[Path]:
        # 去重的是文件夹不是文件：一个文件夹里可能有多段生成结果。
        folders: dict[Path, Path] = {path.parent: path for path in self.by_id.get(voice_id) or []}
        for name in names:
            for path in self.by_name.get(archive.safe_segment(name)) or []:
                folders.setdefault(path.parent, path)
        files = [path for folder in folders for path in _audio_files(folder)]
        # 新的在前（文件名带时间戳）：主样例取第一条 = 最近生成的。
        return sorted(files, key=lambda path: path.name, reverse=True)


def _empty_generated() -> _GeneratedAudio:
    """没有产物：空索引。每次给新对象，别让调用方共享同一份可变 dict。"""
    return _GeneratedAudio({}, {}, {})


def _merge_generated(indexes: Iterable[_GeneratedAudio]) -> _GeneratedAudio:
    """几台引擎的产物索引并成一份——本地音色的生成样例可能落进任意一台。"""
    by_id: dict[str, list[Path]] = {}
    by_name: dict[str, list[Path]] = {}
    sides: dict[Path, Sidecar] = {}
    for index in indexes:
        for owner, paths in index.by_id.items():
            by_id.setdefault(owner, []).extend(paths)
        for name, paths in index.by_name.items():
            by_name.setdefault(name, []).extend(paths)
        sides.update(index.sides)
    return _GeneratedAudio(by_id, by_name, sides)


def scan_generated(root: Path) -> _GeneratedAudio:
    """真的走一遍磁盘：文件夹里有音频才算产物，sidecar 一起带出来。

    音色目录可能套着归档分组（``<平台分类>/<音色>`` 或 ``设计音色/<音色>``，见
    :mod:`app.domain.placement`），所以往下走几层找**直接装着音频**的那一层；
    分组目录自己不含音频，不会被误当成一条音色。
    """
    by_id: dict[str, list[Path]] = {}
    by_name: dict[str, list[Path]] = {}
    sides: dict[Path, Sidecar] = {}
    for folder in _voice_folders(root):
        files = _audio_files(folder)
        if not files:
            continue
        by_name[folder.name] = files
        side = read_sidecar(folder)
        sides[folder] = side
        owner = side.origin.get("voice_id", "")
        if owner:
            by_id.setdefault(owner, []).extend(files)
    return _GeneratedAudio(by_id, by_name, sides)


class GeneratedIndexCache:
    """引擎产物索引缓存（单飞扫描 + 单调代数防过期回写）。

    ``lock`` 护缓存表、单调代数与按引擎的扫描互斥锁，防止并发击穿与
    过期扫描回写覆盖 ``invalidate()``。
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.scan_locks: dict[str, threading.Lock] = {}
        self.gen = 0
        self.cache: dict[str, tuple[_DirStamp, int, float, _GeneratedAudio]] = {}

    def cached_locked(
        self, engine_key: str, mtime: _DirStamp, rev: int
    ) -> _GeneratedAudio | None:
        cached = self.cache.get(engine_key)
        if cached is None:
            return None
        stamp, rev_seen, built_at, index = cached
        if (
            stamp == mtime
            and rev_seen == rev
            and time.monotonic() - built_at < _GENERATED_TTL
        ):
            return index
        return None

    def get(
        self,
        engine_key: str,
        *,
        root_of: Callable[[str], Path | None],
        scan_fn: Callable[[Path], _GeneratedAudio] = scan_generated,
    ) -> _GeneratedAudio:
        """取这台引擎保存目录里的产物索引（带缓存与按引擎单飞）。

        缓存认三个信号：目录指纹（根目录 + 一级分组目录 mtime）、sidecar 写入次数
        （:func:`app.infra.sidecar.revision`）与存活时间 :data:`_GENERATED_TTL`。
        """
        root = root_of(engine_key)
        if root is None:
            return _empty_generated()
        try:
            mtime = _dir_stamp(root)
        except OSError:
            return _empty_generated()
        rev = sidecar.revision()
        with self.lock:
            hit = self.cached_locked(engine_key, mtime, rev)
            if hit is not None:
                return hit
            scan_lock = self.scan_locks.setdefault(engine_key, threading.Lock())
        with scan_lock:
            root = root_of(engine_key)
            if root is None:
                return _empty_generated()
            try:
                mtime = _dir_stamp(root)
            except OSError:
                return _empty_generated()
            rev = sidecar.revision()
            with self.lock:
                hit = self.cached_locked(engine_key, mtime, rev)
                if hit is not None:
                    return hit
                gen = self.gen
            index = scan_fn(root)
            with self.lock:
                if self.gen == gen and sidecar.revision() == rev:
                    self.cache[engine_key] = (mtime, rev, time.monotonic(), index)
            return index

    def invalidate(self, engine_key: str = "") -> None:
        """丢掉产物索引缓存（写完音频立刻调；不传 key 清全部）。"""
        with self.lock:
            self.gen += 1
            if engine_key:
                self.cache.pop(engine_key, None)
            else:
                self.cache.clear()


@dataclass(slots=True)
class _ScanJob:
    """一次扫描的进度（**内存对象**，进程重启即丢）。

    扫描是秒级操作，进度是"给人看着别慌"的临时状态，没有留存价值——不进 SQLite。
    字段名与生产方任务（``producers/.../store.jobs``）对齐：``state`` / ``total`` /
    ``done`` / ``message``，界面可以用同一套渲染。
    """

    id: str
    state: str = "running"  # running | done | failed
    phase: str = "准备"
    total: int = 0
    done: int = 0
    voices: int = 0
    samples: int = 0
    message: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def progress(
        self,
        *,
        phase: str = "",
        total: int | None = None,
        done: int | None = None,
        voices: int | None = None,
        samples: int | None = None,
    ) -> None:
        """改几个计数（扫描线程写、请求线程读；单字段赋值，不需要锁）。"""
        if phase:
            self.phase = phase
        if total is not None:
            self.total = total
        if done is not None:
            self.done = done
        if voices is not None:
            self.voices = voices
        if samples is not None:
            self.samples = samples

    def snapshot(self) -> dict[str, Any]:
        end = self.finished_at or time.time()
        payload: dict[str, Any] = {
            "id": self.id,
            "kind": "scan",
            "state": self.state,
            "phase": self.phase,
            "total": self.total,
            "done": self.done,
            "voices": self.voices,
            "samples": self.samples,
            "elapsed": round(max(0.0, end - self.started_at), 3),
        }
        if self.message:
            payload["message"] = self.message
        if self.result:
            payload["result"] = self.result
        if self.error:
            payload["error"] = self.error
        return payload


def idle_scan_status() -> dict[str, Any]:
    """从未扫过时的默认扫描状态快照。"""
    return {
        "id": "",
        "kind": "scan",
        "state": "idle",
        "phase": "",
        "total": 0,
        "done": 0,
        "voices": 0,
        "samples": 0,
        "elapsed": 0.0,
    }


def run_scan_job(job: _ScanJob, scan_fn: Callable[..., dict[str, Any]]) -> None:
    """后台线程的主体：扫描的成败都落在这个任务上，不往外抛。"""
    try:
        result = scan_fn(progress=job.progress)
    except LibraryError as exc:
        job.state = "failed"
        job.phase = "失败"
        job.error = str(exc)
        CHANNEL.warning(f"扫描失败：{exc}", source="library", code=exc.code)
    except Exception as exc:  # noqa: BLE001 - 后台线程：异常只能记在任务上
        job.state = "failed"
        job.phase = "失败"
        job.error = str(exc) or exc.__class__.__name__
        CHANNEL.error(f"扫描失败：{job.error}", source="library")
    else:
        job.result = result
        job.state = "done"
        # 阶段停在"写索引"会让人以为还在写：收尾就换个说法。
        job.phase = "完成"
        job.voices = result["voices"]
        job.samples = result["samples"]
    finally:
        job.finished_at = time.time()


def run_scan_hooks(hooks: Iterable[Any]) -> None:
    """跑登记过的扫描后置任务：一条失败只记日志，不让整次扫描失败。"""
    for hook in hooks:
        try:
            hook()
        except Exception as exc:  # noqa: BLE001 - 维护任务是增强，不是扫描本身
            CHANNEL.warning(f"扫描后置任务失败：{exc}", source="library")


def engine_roots() -> list[tuple[str, str, str, Path]]:
    """(引擎 key, label, 形态说法, 音色保存目录)，装了的引擎各一条；目录不存在也给。"""
    configured = archive.configured_dirs()
    default = archive.default_root()
    out: list[tuple[str, str, str, Path]] = []
    for key, engine in list_engines().items():
        custom = configured.get(key, "")
        path = Path(custom) if custom else default / archive.safe_segment(engine.label)
        out.append(
            (
                key,
                engine.label,
                KIND_LABELS.get(engine.capabilities().kind, ("", ""))[0],
                path,
            )
        )
    return out


def generated_roots(
    roots: Iterable[tuple[str, str, str, Path]] | None = None,
) -> list[Path]:
    """装了的引擎各自的音色保存目录（仅保留存在的目录）。"""
    items = engine_roots() if roots is None else roots
    return [path for _key, _label, _kind, path in items if path.is_dir()]


def engine_root_of(engine_key: str) -> Path | None:
    """这台引擎的音色保存目录；没装 / 目录不在 = ``None``。"""
    try:
        engine = require_engine(engine_key)
    except EngineConfigError:
        return None
    root = archive.engine_root(engine_key, engine.label, create=False)
    return root if root.is_dir() else None


def is_in_roots(folder: str, roots: list[Path]) -> bool:
    """判断 ``folder`` 是否落在 ``roots`` 中任意目录下（含自身），按 :func:`path_key` 折形。"""
    if not roots or not folder:
        return False
    norm = path_key(folder)
    for root in roots:
        prefix = path_key(str(root)).rstrip("\\")
        if norm == prefix or norm.startswith(prefix + "\\"):
            return True
    return False


def _linked_origin(side: Sidecar, identity: str) -> str:
    """sidecar 里记的归属 id；指着自己的一律当没有（本地音色不是谁的样例目录）。"""
    origin_id = (side.origin.get("voice_id") or "").strip()
    return "" if origin_id == voice_id_for(identity) else origin_id


def _combined_folder_stamp(folder_facts: list[tuple[Path, FileFacts]]) -> str:
    """一个或多个音色目录的联合指纹：单目录直接复用 ``walker.dir_stamp``。"""
    if not folder_facts:
        return ""
    if len(folder_facts) == 1:
        return dir_stamp(folder_facts[0][1])
    digest = hashlib.sha1()
    for folder, facts in sorted(folder_facts, key=lambda pair: path_key(str(pair[0]))):
        digest.update(
            f"{path_key(str(folder))}\x00{dir_stamp(facts)}\n".encode("utf-8", "surrogateescape")
        )
    return digest.hexdigest()


def _write_sidecar_durations(
    folder: Path, side: Sidecar, measured: Mapping[str, tuple[float, int]]
) -> None:
    """把刚用 ffprobe 量出的 ``(duration, bytes)`` 回写进目录的 ``voice.json``。"""
    if not measured:
        return
    entries = {key: dict(value) for key, value in side.samples.items()}
    changed = False
    for name, (seconds, size) in measured.items():
        if seconds <= 0 or size <= 0:
            continue
        rounded = round(float(seconds), 3)
        entry = dict(entries.get(name) or {})
        if sample_duration(entry) == rounded and sample_bytes(entry) == size:
            continue
        entry["duration"] = rounded
        entry["bytes"] = int(size)
        entries[name] = entry
        changed = True
    if not changed:
        return
    write_sidecar(
        folder,
        Sidecar(
            gender=side.gender,
            age=side.age,
            language=side.language,
            tags=side.tags,
            description=side.description,
            display=side.display,
            main_sample=side.main_sample,
            favorite=side.favorite,
            hidden=side.hidden,
            samples=entries,
            origin=side.origin,
        ),
    )


def sample_seconds(
    db: HubDB,
    path: Path,
    entry: dict[str, Any],
    *,
    ffprobe: str,
    probe: bool,
    cache: DurationCache | None = None,
    size: int = 0,
    mtime: float = 0.0,
) -> tuple[float, bool]:
    """一条样例的秒数与"是否刚经 ffprobe 实测"：严格按 ``hub.db → voice.json → ffprobe``。

    1. ``hub.db`` 的 ``probe_cache``（大小 + mtime 指纹匹配）；
    2. ``voice.json`` 的时长备份（要求文件字节数与磁盘一致），命中时同步回填 ``probe_cache``；
    3. ``ffprobe`` 实测（最后手段），测出后写入 ``probe_cache`` 并返回 ``measured=True``，
       由调用方双写回 ``voice.json`` 与 ``hub.db``。
    """
    if size <= 0:
        try:
            stat = path.stat()
            size, mtime = stat.st_size, stat.st_mtime
        except OSError:
            return 0.0, False
    if cache is not None:
        known = cache.lookup_known(path, size, mtime)
        if known is not None and known > 0:
            return known, False
    else:
        known = db.duration_of(path)
        if known > 0:
            return known, False
    recorded = sample_duration(entry)
    if recorded > 0 and sample_bytes(entry) == size:
        if cache is not None:
            cache.remember(path, recorded)
        else:
            db.remember_durations([(path_key(str(path)), size, mtime, recorded)])
        return recorded, False
    if not probe:
        return 0.0, False
    seconds = probe_duration_cached(path, ffprobe_path=ffprobe)
    if seconds > 0:
        if cache is not None:
            cache.remember(path, seconds)
        else:
            db.remember_durations([(path_key(str(path)), size, mtime, seconds)])
        return seconds, True
    return 0.0, False


def attach_generated_samples(
    db: HubDB,
    voice: Voice,
    files: list[Path],
    *,
    ffprobe: str,
    merge: bool = False,
    sides: dict[Path, Sidecar] | None = None,
    main_hint: str = "",
    probe: bool = True,
) -> Voice:
    """把这几段生成音频挂到这条音色上（当前主要用于本地音色合并跨引擎生成的样例）。"""
    sides = sides or {}
    folder = files[0].parent
    loaded: dict[Path, Sidecar] = {}
    generated: list[Sample] = []
    measured_by_folder: dict[Path, dict[str, tuple[float, int]]] = {}
    for path in files:
        side = sides.get(path.parent) or loaded.get(path.parent)
        if side is None:
            side = loaded[path.parent] = read_sidecar(path.parent)
        entry = side.samples.get(path.name, {})
        try:
            stat = path.stat()
            size, mtime = stat.st_size, stat.st_mtime
        except OSError:
            size, mtime = 0, 0.0
        seconds, measured = sample_seconds(
            db, path, entry, ffprobe=ffprobe, probe=probe, size=size, mtime=mtime
        )
        if measured and seconds > 0 and size > 0:
            measured_by_folder.setdefault(path.parent, {})[path.name] = (seconds, size)
        generated.append(
            Sample(
                file=path.name,
                text=entry.get("text", ""),
                emotion=entry.get("emotion", ""),
                duration=seconds,
                tags=tuple(entry.get("tags") or ()),
                params=sample_params(entry),
            )
        )
    for target_folder, updates in measured_by_folder.items():
        side = sides.get(target_folder) or loaded.get(target_folder) or read_sidecar(target_folder)
        _write_sidecar_durations(target_folder, side, updates)
    samples = tuple(generated)
    if merge:
        existing = {sample.file for sample in voice.samples}
        merged = voice.samples + tuple(
            sample for sample in samples if sample.file not in existing
        )
        return replace(voice, samples=merged, sample_count=len(merged))
    names = {path.name for path in files}
    main = voice.main_sample
    if main not in names:
        main = main_hint if main_hint in names else files[0].name
    return replace(
        voice,
        folder=str(folder),
        samples=samples,
        sample_count=len(samples),
        main_sample=main,
    )


def merge_sidecar(found: FoundVoice) -> Voice:
    """扫描结果 + sidecar → 一条 Voice（**sidecar 覆盖推导值**）。

    用的就是 :attr:`FoundVoice.sidecar`——遍历那一层时读的那一份，不在这里再读一遍；
    收藏/隐藏两栏由扫描主流程从同一份里取。
    """
    side = found.sidecar
    identity = os.path.join(found.folder, found.name) if found.flat else found.folder
    files = [s["file"] for s in found.samples]
    # sidecar 里指向已删文件的样例键，写库时清掉（不带到下一次）。
    kept = {k: v for k, v in side.samples.items() if k in files}
    samples = tuple(
        Sample(
            file=s["file"],
            text=kept.get(s["file"], {}).get("text", "") or s["text"],
            emotion=kept.get(s["file"], {}).get("emotion", "") or s["emotion"],
            # 时长以实测为准（音频换了它就变，备份没有校验手段）；只有量不出来
            # （没 ffprobe / 编码不认识）时才退回 sidecar 里那份备份。
            duration=s["duration"] or sample_duration(kept.get(s["file"])),
            # 样例自己的标签扫描推不出来，只能手填，sidecar 里没有就是没有。
            tags=tuple(kept.get(s["file"], {}).get("tags") or ()),
            # 生成出来的样例才有 params（见 infra/archive.record_sample）。
            params=sample_params(kept.get(s["file"])),
        )
        for s in found.samples
    )
    return Voice(
        id=voice_id_for(identity),
        source=SOURCE_LOCAL,
        name=found.name,
        display=side.display,
        category=found.category,
        gender=side.gender if side.gender in GENDERS else "",
        language=side.language,
        # 年龄感不套词表：词表外的值原样收下、原样显示（见 domain/models.AGE_CHOICES）。
        age=side.age,
        tags=tuple(side.tags),
        description=side.description,
        folder=found.folder,
        cover=found.cover,
        main_sample=main_sample_of(files, side.main_sample),
        samples=samples,
        # 平台归属：这个文件夹是某条平台音色的样例目录（生成时就写在 sidecar 里）。
        # 有值时它不单独列，按那条平台音色出现。
        # 指着自己不算归属：本地音色的目录就是它自己的家，写坏的历史数据在这里洗净。
        origin_id=_linked_origin(side, identity),
    )


def scan_local_roots(
    db: HubDB,
    *,
    progress: Any = None,
    generated_roots_fn: Callable[[], list[Path]],
    merge_sidecar_fn: Callable[[FoundVoice], Voice] = merge_sidecar,
    sync_platform_fn: Callable[..., None],
    run_hooks_fn: Callable[[], None],
) -> dict[str, Any]:
    """重扫全部根目录：walker 走目录 → 合并 sidecar → 增量重写本地索引。

    **扫描根只有用户配的那几个**。引擎的音色保存目录不是扫描根：里面生成的音频
    按 sidecar 的 ``origin`` 挂回它自己的音色（平台或本地），不再靠"扫成第二条"来让人看见。
    """
    config = load_config()
    cache = DurationCache.loaded(db.duration_cache())
    generated = generated_roots_fn()
    # 上次扫描留下的行与指纹：同一次连接里各取一份，逐条比对。
    known = db.local_voices()
    stamps = db.local_stamps()
    voices: list[Voice] = []
    unchanged: set[str] = set()
    fresh: dict[str, str] = {}
    # 这次从 sidecar 读到"设过的"收藏/隐藏（id → (hidden, favorite)），写库后回填。
    prefs: dict[str, tuple[bool | None, bool | None]] = {}
    missing: list[str] = []
    total_roots = len(config.folders)
    if progress is not None:
        progress(total=total_roots, phase="扫描根目录")
    for index, root in enumerate(config.folders, start=1):
        if progress is not None:
            progress(phase=f"扫描 {index}/{total_roots}：{root}", done=index - 1)
        found = walk_root(
            root,
            ffprobe_path=config.ffprobe_path,
            cache=cache,
            # 单个根里有几千个音色时，光"每根报一次"等于没进度。
            on_voice=(
                (lambda count: progress(voices=len(voices) + count))
                if progress is not None
                else None
            ),
        )
        # 引擎保存目录里的东西是**某条音色的样例**，不是本地音色：它可能被放在
        # 扫描根里面（用户把「生成结果目录」指进音色库时就是这样），再扫一遍会
        # 让同一条音色多出一个"本地"副本。
        found = [item for item in found if not is_in_roots(item.folder, generated)]
        if not found and not Path(root).is_dir():
            missing.append(root)
        for item in found:
            identity = os.path.join(item.folder, item.name) if item.flat else item.folder
            voice_id = voice_id_for(identity)
            fresh[voice_id] = item.stamp
            previous = known.get(voice_id)
            if (
                previous is not None
                and stamps.get(voice_id) == item.stamp
                # 分类是**相对扫描根**推出来的派生值：根改了（收窄到子目录、换盘）
                # 目录本身却一个字节没变，指纹照样命中。不比对它，旧分类就会一直
                # 留在库里，把上一个根的那几层目录带进左栏的树。
                and previous.category == item.category
                # 上次没量出时长的（ffprobe 没装 / 文件被占用）不进复用：
                # 那条路要留出"下次再试一次"的机会。
                and all(sample.duration > 0 for sample in previous.samples)
            ):
                voices.append(previous)
                unchanged.add(voice_id)
                continue
            voices.append(merge_sidecar_fn(item))
            # 收藏/隐藏的正本在音色目录的 sidecar 里（跟着文件夹走）：只有它在
            # sidecar 里明确设过才回填数据库——没设过的那些仍以库里现有值为准。
            side = item.sidecar
            if side.favorite is not None or side.hidden is not None:
                prefs[voice_id] = (side.hidden, side.favorite)
        if progress is not None:
            progress(done=index, voices=len(voices))
    if progress is not None:
        progress(phase="写索引", done=total_roots)
    # 缓存先写：它是"文件的事实"，与本地行增量重写互不相干。
    db.remember_durations(cache.entries())
    db.sync_local(voices, unchanged=unchanged, stamps=fresh)
    for voice_id, (hidden, favorite) in prefs.items():
        db.set_prefs(voice_id, hidden=hidden, favorite=favorite)
    # 同步引擎保存目录与绑定扫描根目录的样例进对应平台音色的 hub.db 行（增量、不生重复 local 行）。
    scan_roots = [Path(str(item).strip()) for item in config.folders if str(item).strip()]
    sync_platform_fn(cache=cache, ffprobe=config.ffprobe_path, scan_roots=scan_roots)
    run_hooks_fn()
    result = {
        "roots": len(config.folders),
        "voices": len(voices),
        "samples": sum(len(v.samples) for v in voices),
        "missing_roots": missing,
        # 没动过的音色数：界面/日志据此说清"这次真的做了什么"。
        "unchanged": len(unchanged),
    }
    # 汇总一条：扫描结论只活在这一条日志里；配错的根目录单列 warning。
    CHANNEL.info(
        f"已重扫：{result['roots']} 个目录、{result['voices']} 条音色、"
        f"{result['samples']} 个样例。",
        source="library",
        **result,
    )
    for root in missing:
        CHANNEL.warning(f"扫描根不存在或读不到：{root}", source="library", root=root)
    return result


def category_of(folder: Path, roots: list[Path]) -> str:
    """目录相对哪个扫描根的分类（不在任何根下 = 空串）。"""
    for root in roots:
        if root.is_dir() and folder != root and root in folder.parents:
            return relative_category(folder, root)
    return ""


def sync_local_folder(
    db: HubDB,
    folder: Path,
    *,
    sample_seconds_fn: Callable[..., tuple[float, bool]] | None = None,
) -> Voice | None:
    """把一个本地音色目录的磁盘现状（文件 + sidecar）即时写进索引，返回该行。

    入库这类"本进程刚写完磁盘"的写动作走它：写完立刻可见，不依赖下一次扫描。
    元数据与样例口径与 :func:`merge_sidecar` 一致（sidecar 为源）；封面沿用
    库里已有的（新目录还没有封面文件，扫描以后再认）。目录是某个扫描根本身
    （平铺布局，每个文件一条音色）时返回 ``None``——那里的新文件是新的独立
    音色，交给扫描去认。
    """
    folder = Path(folder)
    if not folder.is_dir():
        return None
    config = load_config()
    roots = [Path(str(item).strip()) for item in config.folders if str(item).strip()]
    if any(folder == root for root in roots):
        return None
    facts, _ = list_dir(folder)
    side = read_sidecar(folder)
    listed = read_list_file(folder, facts)
    names = sorted(
        name for name in facts if Path(name).suffix.lower() in archive.AUDIO_SUFFIXES
    )
    kept = {key: value for key, value in side.samples.items() if key in names}
    ffprobe = config.ffprobe_path
    voice_id = voice_id_for(str(folder))
    previous = db.get_voice(voice_id)
    # sidecar 里通常没有整份逐字稿与情绪（它们由扫描从 .txt / 文件名推导）。
    # 这里是"刚写完一份文件"的增量同步：sidecar 没写的字段沿用库里已有的，
    # 不能拿空串盖掉同一目录里其它样例的转录。
    earlier = {sample.file: sample for sample in previous.samples} if previous else {}
    measured_updates: dict[str, tuple[float, int]] = {}
    samples_list: list[Sample] = []
    for name in names:
        size, mtime, _ = facts[name]
        entry = kept.get(name, {})
        if sample_seconds_fn is not None:
            seconds, measured = sample_seconds_fn(
                folder / name, entry, ffprobe=ffprobe, probe=True, size=size, mtime=mtime
            )
        else:
            seconds, measured = sample_seconds(
                db, folder / name, entry, ffprobe=ffprobe, probe=True, size=size, mtime=mtime
            )
        if measured and seconds > 0 and size > 0:
            measured_updates[name] = (seconds, size)
        samples_list.append(
            Sample(
                file=name,
                text=str(
                    entry.get("text")
                    or sample_text(folder, name, listed, facts)
                    or (earlier[name].text if name in earlier else "")
                ),
                emotion=str(
                    entry.get("emotion")
                    or emotion_of(name, voice_name=folder.name)
                    or (earlier[name].emotion if name in earlier else "")
                ),
                duration=seconds,
                tags=tuple(
                    entry.get("tags") or (earlier[name].tags if name in earlier else ())
                ),
                params=sample_params(entry)
                or (earlier[name].params if name in earlier else ()),
            )
        )
    if measured_updates:
        _write_sidecar_durations(folder, side, measured_updates)
        facts, _ = list_dir(folder)
    samples = tuple(samples_list)
    cover = next((name for name in COVER_NAMES if name in facts), "") or (
        previous.cover if previous is not None else ""
    )
    category = previous.category if previous is not None else category_of(folder, roots)
    voice = Voice(
        id=voice_id,
        source=SOURCE_LOCAL,
        name=folder.name,
        display=side.display,
        category=category,
        gender=side.gender if side.gender in GENDERS else "",
        language=side.language,
        age=side.age,
        tags=tuple(side.tags),
        description=side.description,
        folder=str(folder),
        cover=cover,
        main_sample=main_sample_of(names, side.main_sample),
        samples=samples,
        origin_id=_linked_origin(side, str(folder)),
        hidden=previous.hidden if previous is not None else False,
        favorite=previous.favorite if previous is not None else False,
    )
    db.upsert_voice(voice, stamp=dir_stamp(facts))
    return voice
