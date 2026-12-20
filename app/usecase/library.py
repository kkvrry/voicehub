"""音色库用例：扫描编排、元数据编辑、平台音色登记。

一致性规则（docs/design.md §3.4）：

- **读**：扫描结果 + sidecar 覆盖值合并进 SQLite 索引；
- **写**：编辑本地音色 → 先写 sidecar（原子），再更新索引——写失败整个接口
  报错，不出现"界面改了库里没改"；
- sidecar 的 samples 按键增量合并：文件删了的键在保存时清掉。
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.domain.models import (
    GENDER_CHOICES,
    GENDERS,
    Sample,
    Voice,
)
from app.domain.scanner import main_sample_of
from app.engines.base import VoiceMeta
from app.engines.registry import list_engines
from app.infra.audioprobe import probe_duration_cached
from app.infra.config import load_config, update_config
from app.infra.db import HubDB, path_key
from app.infra.duration_cache import DurationCache
from app.infra.sidecar import Sidecar, read_sidecar, sample_params, write_sidecar
from app.infra.trash import TrashError, move_to_trash
from app.infra.walker import FoundVoice, dir_stamp, list_dir
from app.usecase.library_platform import (
    _LANGUAGE_TAG_PREFIX,  # noqa: F401 - 兼容半私有导出
    _design_prompt_sync,  # noqa: F401 - 兼容半私有导出
    _merge_audio_folder,  # noqa: F401 - 兼容半私有导出
    _merge_tags,  # noqa: F401 - 兼容半私有导出
    _platform_main_sample,
    _unique_target,  # noqa: F401 - 兼容半私有导出
    add_platform_voice,
    build_platform_voice,
    canonical_platform_folder,
    clear_source_voices,
    consolidate_platform_folders,
    delete_platform_voice,
    find_platform_folders,
    heal_platform_voice,
    import_platform_voices,
    relocate_samples,
    sync_platform_samples,
    sync_voice_samples,
    update_platform_voice,
)
from app.usecase.library_query import (
    _category_nodes,  # noqa: F401 - 兼容半私有导出
    _engine_label,  # noqa: F401 - 兼容半私有导出
    build_tree,
    engine_voice_names,
    linked_voice_id,
    resolve_voice_origins,
)
from app.usecase.library_scan import (
    _GENERATED_TTL,  # noqa: F401 - 兼容半私有导出
    _MAX_GROUP_DEPTH,  # noqa: F401 - 兼容半私有导出
    GeneratedIndexCache,
    LibraryError,
    _audio_files,  # noqa: F401 - 兼容半私有导出
    _combined_folder_stamp,  # noqa: F401 - 兼容半私有导出
    _dir_stamp,  # noqa: F401 - 兼容半私有导出
    _DirStamp,
    _empty_generated,  # noqa: F401 - 兼容半私有导出
    _GeneratedAudio,
    _linked_origin,  # noqa: F401 - 兼容半私有导出
    _merge_generated,
    _ScanJob,
    _voice_folders,  # noqa: F401 - 兼容半私有导出
    _write_sidecar_durations,  # noqa: F401 - 兼容半私有导出
    attach_generated_samples,
    category_of,
    engine_root_of,
    engine_roots,
    generated_roots,
    idle_scan_status,
    is_in_roots,
    merge_sidecar,
    run_scan_hooks,
    run_scan_job,
    sample_seconds,
    scan_generated,
    scan_local_roots,
    sync_local_folder,
)

__all__ = [
    "LibraryError",
    "LibraryService",
]


def _sidecar_with_sample(
    side: Sidecar,
    entries: dict[str, dict[str, Any]],
    file: str,
    entry: dict[str, Any],
) -> Sidecar:
    """在一份 sidecar 里改写一条样例，其余字段原样保留。

    替换与入库都走这一个装配点：以后加 sidecar 字段只改这里。
    """
    return Sidecar(
        gender=side.gender,
        age=side.age,
        language=side.language,
        tags=side.tags,
        description=side.description,
        display=side.display,
        main_sample=side.main_sample,
        favorite=side.favorite,
        hidden=side.hidden,
        samples={**entries, file: entry},
        origin=side.origin,
    )


class LibraryService:
    """音色库的全部用例。**一个服务实例 = 一个数据目录**（测试各起各的）。"""

    def __init__(self, db: HubDB) -> None:
        self._db = db
        #: 扫描互斥：两次并行会把"对方刚写进去的行"当成"已经不存在的"删掉。
        self._scan_lock = threading.Lock()
        #: 最近一次（或正在跑的）后台扫描。``_job_lock`` 只护这一个指针与它的建立。
        self._job_lock = threading.Lock()
        self._job: _ScanJob | None = None
        #: 引擎产物索引缓存（单飞扫描 + 单调代数，详见 :class:`GeneratedIndexCache`）。
        self._generated = GeneratedIndexCache()
        self._generated_lock = self._generated.lock
        self._generated_scan_locks = self._generated.scan_locks
        self._generated_cache = self._generated.cache
        #: 扫描成功后的维护任务（插件自愈等）；异常只记日志，不影响扫描结果。
        self._scan_hooks: list[Any] = []

    @property
    def _generated_gen(self) -> int:
        return self._generated.gen

    @_generated_gen.setter
    def _generated_gen(self, value: int) -> None:
        self._generated.gen = value

    # 幂等键：HTTP 层不直接持有 HubDB（分层纪律），因此由服务转发两个动作。
    # 语义与有效期在 HTTP 层决定，这里只做存取。

    def idempotent_begin(
        self, key: str, fingerprint: str, *, ttl: float
    ) -> tuple[str, dict[str, Any] | None]:
        """抢占幂等键，返回 ``("new" | "replay" | "pending", 已存结果)``。

        键存在但指纹不同 → 抛 409 语义的错误，由调用方翻译。
        """
        state, response = self._db.idempotent_begin(key, fingerprint, ttl=ttl)
        if state == "conflict":
            raise LibraryError(
                "同一个幂等键提交了不同的请求内容。",
                code="idempotency_key_conflict",
                status=409,
            ) from None
        return state, response

    def idempotent_abandon(self, key: str, fingerprint: str) -> None:
        """失败 / 取消时释放占位，别把键锁到过期。"""
        self._db.idempotent_abandon(key, fingerprint)

    def idempotent_store(
        self, key: str, fingerprint: str, response: dict[str, Any], *, ttl: float
    ) -> None:
        self._db.idempotent_put(key, fingerprint, response, ttl=ttl)

    # ------------------------------------------------------------------ #
    # 扫描与后台任务（实现委托 library_scan）
    # ------------------------------------------------------------------ #

    def scan(self, *, progress: Any = None) -> dict[str, Any]:
        """重扫全部根目录（同一时刻只允许一次，并发触发直接 409）。"""
        if not self._scan_lock.acquire(blocking=False):
            raise LibraryError(
                "扫描已在进行中，请等这次结束。", code="scan_in_progress", status=409
            )
        try:
            return self._scan(progress=progress)
        finally:
            self._scan_lock.release()

    def start_scan(self) -> dict[str, Any]:
        """起一次后台扫描，立刻返回进度快照。

        已经在扫就把**那一次**返回；同时有同步扫描在跑则直接 409。
        """
        with self._job_lock:
            current = self._job
            if current is not None and current.state == "running":
                return current.snapshot()
            if self._scan_lock.locked():
                raise LibraryError(
                    "扫描已在进行中，请等这次结束。", code="scan_in_progress", status=409
                )
            job = _ScanJob(id=uuid.uuid4().hex[:12], started_at=time.time())
            self._job = job
        threading.Thread(
            target=self._run_job, args=(job,), name="voicehub-scan", daemon=True
        ).start()
        return job.snapshot()

    def add_scan_hook(self, hook: Any) -> None:
        """登记一条扫描成功后的维护任务（插件按需重绑自己的音色引用）。"""
        self._scan_hooks.append(hook)

    def scan_status(self) -> dict[str, Any]:
        """最近一次后台扫描的进度；从没扫过 → ``state: idle``。"""
        with self._job_lock:
            job = self._job
        return idle_scan_status() if job is None else job.snapshot()

    def _run_job(self, job: _ScanJob) -> None:
        run_scan_job(job, self.scan)

    def _run_scan_hooks(self) -> None:
        run_scan_hooks(self._scan_hooks)

    def _scan(self, *, progress: Any = None) -> dict[str, Any]:
        return scan_local_roots(
            self._db,
            progress=progress,
            generated_roots_fn=self._generated_roots,
            merge_sidecar_fn=self._merge_sidecar,
            sync_platform_fn=self._sync_platform_samples,
            run_hooks_fn=self._run_scan_hooks,
        )

    def engine_roots(self) -> list[tuple[str, str, str, Path]]:
        """(引擎 key, label, 形态说法, 音色保存目录)，装了的引擎各一条；目录不存在也给。"""
        return engine_roots()

    def _generated_roots(self) -> list[Path]:
        return generated_roots(self.engine_roots())

    @staticmethod
    def _is_generated(folder: str, roots: list[Path]) -> bool:
        return is_in_roots(folder, roots)

    def _merge_sidecar(self, found: FoundVoice) -> Voice:
        return merge_sidecar(found)

    # ------------------------------------------------------------------ #
    # 查询（目录树与归属委托 library_query）
    # ------------------------------------------------------------------ #

    def tree(
        self,
        *,
        gender: str = "",
        age: str = "",
        language: str = "",
        tag: str = "",
        q: str = "",
        include_hidden: bool = True,
    ) -> dict[str, Any]:
        """左栏数据：用户配的扫描根与各引擎分类树。"""
        return build_tree(
            self._db,
            gender=gender,
            age=age,
            language=language,
            tag=tag,
            q=q,
            include_hidden=include_hidden,
        )

    def voice_origins(self, voices: list[Voice]) -> dict[str, dict[str, Any]]:
        """``{音色 id: 引擎信息}``——只给落在某台引擎保存目录里的本地音色。"""
        return resolve_voice_origins(
            self._db,
            voices,
            engine_roots_fn=self.engine_roots,
            generated_index_fn=self._generated_index,
            engine_voice_names_fn=self._engine_voice_names,
            linked_voice_id_fn=self._linked_voice_id,
        )

    def _engine_voice_names(self, engine_key: str) -> dict[str, str]:
        return engine_voice_names(self._db, engine_key)

    def _linked_voice_id(
        self,
        engine_key: str,
        voice: Voice,
        table: dict[str, str],
        *,
        known: set[str],
        side: Sidecar,
    ) -> str:
        return linked_voice_id(engine_key, voice, table, known=known, side=side)

    def duration_of(self, path: Path) -> float:
        """这一个文件在 ``hub.db`` ``probe_cache`` 中缓存的时长；没记录 / 指纹对不上 = ``0.0``。

        供 ``usecase/audio.py`` 等跨模块调用，避免直接耦合 :class:`HubDB`。
        """
        return self._db.duration_of(Path(path))

    def durations_of(self, paths: Iterable[Path]) -> dict[str, tuple[int, float, float]]:
        """批量查一批文件的 ``probe_cache``（单条连接），供历史页避免 N+1 开连接。"""
        return self._db.durations_for_paths(paths)

    def remember_durations(self, entries: Iterable[tuple[str, int, float, float]]) -> None:
        """把历史页新测出的时长回写进 ``hub.db`` ``probe_cache``，避免重启后重测。"""
        self._db.remember_durations(entries)

    def voice_display_names(self) -> dict[str, str]:
        """库内全部 ``voice_id → 显示名`` 映射，供历史页将目录 id 还原为音色名。"""
        return self._db.voice_display_names()

    def list_voices(self, *, limit: int = 0, offset: int = 0, **filters: Any) -> list[Voice]:
        """纯查 ``hub.db``（零磁盘遍历、零逐条 ``read_sidecar``、零 ``ffprobe``、零循环 ``load_config``）。

        本地与平台音色的 ``folder`` / ``main_sample`` / ``cover`` / ``sample_count`` 均已
        在扫描与写入时统一落入 ``hub.db``；列表响应不带 ``samples``，详情由 :meth:`get_voice` 给出。
        """
        return self._db.list_voices(
            **{k: v for k, v in filters.items() if v}, limit=limit, offset=offset
        )

    # ------------------------------------------------------------------ #
    # 生成样例目录发现与缓存（实现委托 library_scan）
    # ------------------------------------------------------------------ #

    def sample_folder(self, voice: Voice) -> Path | None:
        """这条音色的样例该写进哪个文件夹（``None`` = 走引擎保存目录那条老路）。"""
        if voice.is_local or not voice.folder:
            return None
        folder = Path(voice.folder)
        return folder if folder.is_dir() else None

    def missing_transcripts(self, limit: int = 0) -> list[tuple[str, str]]:
        """还没有逐字稿、而且文件确实还在的样例（``(voice_id, file)``）。"""
        out: list[tuple[str, str]] = []
        for voice_id, file, folder in self._db.samples_without_text(limit):
            if (Path(folder) / file).is_file():
                out.append((voice_id, file))
        return out

    def generated_sample_path(self, voice_id: str, file: str) -> Path | None:
        """生成样例的绝对路径：按 sidecar 归属去引擎保存目录里找。"""
        for key in list_engines():
            for path in self._generated_index(key).by_id.get(voice_id, []):
                if path.name == file:
                    return path
        return None

    def _cached_generated_locked(
        self, engine_key: str, mtime: _DirStamp, rev: int
    ) -> _GeneratedAudio | None:
        return self._generated.cached_locked(engine_key, mtime, rev)

    def _generated_index(self, engine_key: str) -> _GeneratedAudio:
        """这台引擎保存目录里的产物索引（带缓存与单飞扫描）。"""
        return self._generated.get(
            engine_key, root_of=self._engine_root_of, scan_fn=self._scan_generated
        )

    def invalidate_generated(self, engine_key: str = "") -> None:
        """丢掉产物索引缓存（写完音频立刻调；不传 key 清全部）。"""
        self._generated.invalidate(engine_key)

    def sample_files_of(self, engine_key: str, voice_id: str) -> tuple[Path, ...]:
        """这条音色在磁盘上**已经有哪些样例**（先查 ``hub.db``，未入库时再按引擎目录兜底）。"""
        stored = self._db.get_voice(voice_id, with_samples=True)
        if stored is not None and stored.folder and stored.samples:
            folder = Path(stored.folder)
            paths = tuple(
                folder / s.file for s in stored.samples if (folder / s.file).is_file()
            )
            if paths:
                return paths
        index = self._generated_index(engine_key)
        return tuple(index.for_voice(voice_id))

    @staticmethod
    def _engine_root_of(engine_key: str) -> Path | None:
        return engine_root_of(engine_key)

    @staticmethod
    def _scan_generated(root: Path) -> _GeneratedAudio:
        return scan_generated(root)

    def _sample_seconds(
        self,
        path: Path,
        entry: dict[str, Any],
        *,
        ffprobe: str,
        probe: bool,
        cache: DurationCache | None = None,
        size: int = 0,
        mtime: float = 0.0,
    ) -> tuple[float, bool]:
        return sample_seconds(
            self._db,
            path,
            entry,
            ffprobe=ffprobe,
            probe=probe,
            cache=cache,
            size=size,
            mtime=mtime,
        )

    def _attach(
        self,
        voice: Voice,
        files: list[Path],
        *,
        ffprobe: str,
        merge: bool = False,
        sides: dict[Path, Sidecar] | None = None,
        main_hint: str = "",
        probe: bool = True,
    ) -> Voice:
        return attach_generated_samples(
            self._db,
            voice,
            files,
            ffprobe=ffprobe,
            merge=merge,
            sides=sides,
            main_hint=main_hint,
            probe=probe,
        )

    # ------------------------------------------------------------------ #
    # 平台样例目录合并与同步（实现委托 library_platform）
    # ------------------------------------------------------------------ #

    def _find_platform_folders(
        self,
        voice: Voice,
        *,
        linked: Mapping[str, Voice] | None = None,
        index: _GeneratedAudio | None = None,
    ) -> list[Path]:
        return find_platform_folders(
            self._db,
            voice,
            generated_index_fn=self._generated_index,
            linked=linked,
            index=index,
        )

    @staticmethod
    def _is_in_roots(folder: str, roots: list[Path]) -> bool:
        return is_in_roots(folder, roots)

    def _canonical_platform_folder(self, voice: Voice) -> Path | None:
        return canonical_platform_folder(voice)

    def _consolidate_platform_folders(
        self,
        voice: Voice,
        folders: list[Path],
        *,
        scan_roots: list[Path],
    ) -> tuple[list[Path], set[Path]]:
        return consolidate_platform_folders(
            voice,
            folders,
            scan_roots=scan_roots,
            invalidate_fn=self.invalidate_generated,
        )

    def _sync_platform_samples(
        self,
        *,
        cache: DurationCache,
        ffprobe: str,
        scan_roots: list[Path],
    ) -> None:
        sync_platform_samples(
            self._db,
            cache=cache,
            ffprobe=ffprobe,
            scan_roots=scan_roots,
            engine_root_of_fn=self._engine_root_of,
            scan_generated_fn=self._scan_generated,
            generated_index_fn=self._generated_index,
            consolidate_fn=self._consolidate_platform_folders,
            invalidate_fn=self.invalidate_generated,
        )

    def sync_voice_samples(self, voice_id: str, folder: Path | None = None) -> Voice | None:
        """将任意本地或平台音色的本地样本目录同步进 ``hub.db``（含 ``probe_cache`` 与 ``voice.json`` 双写）。"""
        return sync_voice_samples(
            self._db,
            voice_id,
            folder,
            sync_local_folder_fn=self.sync_local_folder,
            find_platform_folders_fn=self._find_platform_folders,
            consolidate_fn=self._consolidate_platform_folders,
            invalidate_fn=self.invalidate_generated,
        )

    def tag_cloud(self, **filters: Any) -> list[tuple[str, int]]:
        """当前筛选下各标签还剩几条（**``tag`` 自己不参与**——理由在 infra/db）。"""
        return self._db.tag_cloud(**{k: v for k, v in filters.items() if v})

    def get_voice(self, voice_id: str) -> Voice:
        """取单条音色详情（以 ``hub.db`` 为先，必要时对单条做轻量自愈同步）。"""
        voice = self._db.get_voice(voice_id, with_samples=True)
        if voice is None:
            raise LibraryError(
                f"音色 {voice_id} 不存在，可能在重新扫描后路径已变化。",
                code="voice_not_found",
                status=404,
            )
        if voice.is_local:
            # 本地音色若在引擎保存目录里有跨引擎生成的样例，按 origin.voice_id 合并展示。
            merged = _merge_generated(self._generated_index(key) for key in list_engines())
            files = merged.by_id.get(voice.id, [])
            if not files:
                return voice
            return self._attach(
                voice,
                files,
                ffprobe=load_config().ffprobe_path,
                merge=True,
                sides=merged.sides,
                probe=True,
            )
        return heal_platform_voice(
            self._db,
            voice,
            find_platform_folders_fn=self._find_platform_folders,
            sync_voice_samples_fn=self.sync_voice_samples,
        )

    # ------------------------------------------------------------------ #
    # 编辑（本地音色 → sidecar + 索引）
    # ------------------------------------------------------------------ #

    def sync_local_folder(self, folder: Path) -> Voice | None:
        """把一个本地音色目录的磁盘现状（文件 + sidecar）即时写进索引，返回该行。"""
        return sync_local_folder(self._db, folder, sample_seconds_fn=self._sample_seconds)

    @staticmethod
    def _category_of(folder: Path, roots: list[Path]) -> str:
        """目录相对哪个扫描根的分类（不在任何根下 = 空串）。"""
        return category_of(folder, roots)

    def update_voice(self, voice_id: str, patch: dict[str, Any]) -> Voice:
        """改音色元数据。**先写 sidecar、再更新索引**——sidecar 是源。"""
        voice = self.get_voice(voice_id)
        if not voice.is_local:
            return self._update_platform_voice(voice, patch)

        allowed = ("display", "gender", "age", "language", "tags", "description", "main_sample")
        clean = {k: v for k, v in patch.items() if k in allowed}
        if "gender" in clean and clean["gender"] not in (*GENDERS, ""):
            raise LibraryError(
                f"性别取值不合法：「{clean['gender']}」。"
                f"允许值：{'、'.join(label for _, label in GENDER_CHOICES)}。"
            )
        if clean.get("main_sample"):
            files = {s.file for s in voice.samples}
            if clean["main_sample"] not in files:
                raise LibraryError(f"「{clean['main_sample']}」不在该音色的目录中。")

        side = read_sidecar(Path(voice.folder))
        kept = {k: v for k, v in side.samples.items() if k in {s.file for s in voice.samples}}
        write_sidecar(
            Path(voice.folder),
            Sidecar(
                gender=str(clean.get("gender", side.gender) or "").strip(),
                age=str(clean.get("age", side.age) or "").strip(),
                language=str(clean.get("language", side.language) or "").strip(),
                tags=[str(t).strip() for t in clean.get("tags", side.tags) if str(t).strip()],
                description=str(clean.get("description", side.description) or "").strip(),
                display=str(clean.get("display", side.display) or "").strip(),
                main_sample=str(clean.get("main_sample", side.main_sample) or "").strip(),
                # 偏好两栏原样带着走：这里改的是元信息，不该动收藏/隐藏。
                favorite=side.favorite,
                hidden=side.hidden,
                samples=kept,
                # 归属原样带着走：这里是"改音色的元信息"，不是"改谁家的音频"。
                origin=side.origin,
            ),
        )
        updated = replace(
            voice,
            display=clean.get("display", voice.display),
            gender=clean.get("gender", voice.gender),
            age=clean.get("age", voice.age),
            language=clean.get("language", voice.language),
            tags=tuple(clean.get("tags", voice.tags)),
            description=clean.get("description", voice.description),
            main_sample=main_sample_of(
                [s.file for s in voice.samples],
                str(clean.get("main_sample", side.main_sample) or ""),
            ),
        )
        self._db.upsert_voice(updated)
        self._db.touch_recent(voice_id)
        return updated

    def update_sample(self, voice_id: str, file: str, patch: dict[str, Any]) -> Voice:
        """改一条样例的 text/emotion/tags：有本地目录的本地与平台音色一致，双写 ``voice.json`` 与 ``hub.db``。"""
        voice = self.get_voice(voice_id)
        target = next((s for s in voice.samples if s.file == file), None)
        if target is None:
            raise LibraryError(
                f"音色中不存在样例「{file}」。", code="sample_not_found", status=404
            )
        if not voice.folder:
            raise LibraryError(
                "该音色没有本地样例目录。", code="invalid_operation", status=400
            )
        # 没提到的字段保持原样（前端一次只改一格）。
        text = str(patch.get("text", target.text) or "").strip()
        emotion = str(patch.get("emotion", target.emotion) or "").strip()
        tags = tuple(str(t).strip() for t in patch.get("tags", target.tags) if str(t).strip())

        folder = Path(voice.folder)
        side = read_sidecar(folder)
        entries = {k: v for k, v in side.samples.items() if k in {s.file for s in voice.samples}}
        previous_entry = dict(entries.get(file) or {})
        # 这一格的字节数重新读一次：它是时长的校验值，跟着这条记录一起写。
        try:
            size = (folder / file).stat().st_size
        except OSError:
            size = 0
        entry: dict[str, Any] = {
            "text": text,
            "emotion": emotion,
            # 时长备份跟着走：这一格是从"念的是什么"重建的，键不带过来就丢了备份。
            "duration": target.duration,
            "bytes": size,
            # params 来路跟着走：这里改的是"念的是什么"，不能抹掉生成记录。
            "params": dict(target.params),
        }
        if tags:
            entry["tags"] = list(tags)
        if previous_entry.get("absorbed"):
            entry["absorbed"] = list(previous_entry["absorbed"])
        entries[file] = entry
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
                # 改样例文字不该抹掉归属。
                origin=side.origin,
            ),
        )
        samples = tuple(
            replace(s, text=text, emotion=emotion, tags=tags) if s.file == file else s
            for s in voice.samples
        )
        updated = replace(voice, samples=samples, sample_count=len(samples))
        stamp = dir_stamp(list_dir(folder)[0])
        if voice.is_local:
            self._db.upsert_voice(updated, stamp=stamp)
        else:
            self._db.update_voice_samples(
                voice.id,
                folder=voice.folder,
                cover=voice.cover,
                main_sample=voice.main_sample,
                samples=samples,
                stamp=stamp,
            )
            self.invalidate_generated(voice.source)
        return updated

    def replace_sample_audio(
        self,
        voice_id: str,
        file: str,
        source: Path,
        *,
        params: dict[str, Any] | None = None,
        seconds: float = 0.0,
    ) -> Voice:
        """用处理过的音频替换一条样例：原件进回收站，记录与文件名保留。"""
        voice = self.get_voice(voice_id)
        target_sample = next((s for s in voice.samples if s.file == file), None)
        if target_sample is None:
            raise LibraryError(
                f"音色中不存在样例「{file}」。", code="sample_not_found", status=404
            )
        if not voice.folder:
            raise LibraryError(
                "平台音色没有可替换的本地文件。", code="invalid_operation", status=400
            )
        folder = Path(voice.folder)
        target = folder / file
        if not source.is_file():
            raise LibraryError(
                f"处理结果不存在（{source}）。", code="invalid_value", status=400
            )

        # 临时名不带音频后缀：扫描器只认音频扩展名，半份文件不会被认成一条样例。
        staged = folder / f".{file}.{uuid.uuid4().hex[:8]}.incoming"
        try:
            shutil.copyfile(source, staged)
        except OSError as exc:
            staged.unlink(missing_ok=True)
            raise LibraryError(
                f"写入处理结果失败：{exc}。", code="invalid_operation", status=500
            ) from exc
        try:
            if target.is_file():
                move_to_trash(target)
        except TrashError as exc:
            staged.unlink(missing_ok=True)
            # 有的环境文件已进回收站却回错误码：只在原件确实还在时才算失败。
            if target.exists():
                raise LibraryError(str(exc), code="invalid_operation") from exc
        try:
            os.replace(staged, target)
        except OSError as exc:
            staged.unlink(missing_ok=True)
            raise LibraryError(
                f"替换音频失败：{exc}。", code="invalid_operation", status=500
            ) from exc

        measured = (
            round(float(seconds), 3)
            if seconds > 0
            else probe_duration_cached(target, ffprobe_path=load_config().ffprobe_path)
        )
        stat = target.stat()
        size = stat.st_size
        if measured > 0:
            self._db.remember_durations([(path_key(str(target)), size, stat.st_mtime, measured)])
        side = read_sidecar(folder)
        names = {s.file for s in voice.samples}
        entries = {key: value for key, value in side.samples.items() if key in names}
        entry = dict(entries.get(file) or {})
        entry["bytes"] = size
        entry["duration"] = measured
        merged: dict[str, str] = dict(sample_params(entry))
        if params:
            merged.update({str(key): str(value) for key, value in params.items() if str(value)})
            entry["params"] = merged
        write_sidecar(folder, _sidecar_with_sample(side, entries, file, entry))
        samples = tuple(
            replace(
                sample,
                duration=measured,
                params=tuple(merged.items()) if params else sample.params,
            )
            if sample.file == file
            else sample
            for sample in voice.samples
        )
        updated = replace(voice, samples=samples, sample_count=len(samples))
        stamp = dir_stamp(list_dir(folder)[0])
        if voice.is_local:
            self._db.upsert_voice(updated, stamp=stamp)
        else:
            self._db.update_voice_samples(
                voice.id,
                folder=voice.folder,
                cover=voice.cover,
                main_sample=voice.main_sample,
                samples=samples,
                stamp=stamp,
            )
            self.invalidate_generated(voice.source)
        return updated

    def add_sample(
        self,
        voice_id: str,
        source: Path,
        *,
        name: str = "",
        params: dict[str, Any] | None = None,
        seconds: float = 0.0,
    ) -> Sample:
        """把一段音频作为**新**样例加进这条音色，原样例不动。"""
        voice = self.get_voice(voice_id)
        if not voice.folder:
            raise LibraryError(
                "该音色没有本地样例目录，处理结果不能入库为它的样例。",
                code="invalid_operation",
                status=400,
            )
        folder = Path(voice.folder)
        if not folder.is_dir():
            raise LibraryError(
                "音色本地目录不存在，处理结果不能入库为它的样例。",
                code="invalid_operation",
                status=400,
            )
        if not source.is_file():
            raise LibraryError(
                f"处理结果不存在（{source}）。", code="invalid_value", status=400
            )
        config = load_config()
        roots = [Path(str(item).strip()) for item in config.folders if str(item).strip()]
        if folder in roots:
            raise LibraryError(
                "这个音色目录本身就是扫描根：那里的每个文件都是一条独立音色，"
                "处理结果不能入库为它的样例。",
                code="invalid_operation",
                status=400,
            )
        source_name = Path(Path(name).name) if name else None
        stem = source_name.stem.strip() if source_name is not None else ""
        base = f"{stem or '音频'}（处理）"
        target = folder / f"{base}.wav"
        serial = 2
        while target.exists():
            target = folder / f"{base}-{serial}.wav"
            serial += 1
        # 临时名不带音频后缀：扫描器只认音频扩展名，半份文件不会被认成一条样例。
        staged = folder / f".{target.name}.{uuid.uuid4().hex[:8]}.incoming"
        try:
            shutil.copyfile(source, staged)
        except OSError as exc:
            staged.unlink(missing_ok=True)
            raise LibraryError(
                f"写入处理结果失败：{exc}。", code="invalid_operation", status=500
            ) from exc
        try:
            os.replace(staged, target)
        except OSError as exc:
            staged.unlink(missing_ok=True)
            raise LibraryError(
                f"入库失败：{exc}。", code="invalid_operation", status=500
            ) from exc

        measured = (
            round(float(seconds), 3)
            if seconds > 0
            else probe_duration_cached(target, ffprobe_path=config.ffprobe_path)
        )
        side = read_sidecar(folder)
        entries = dict(side.samples)
        entry = dict(entries.get(source_name.name if source_name else "") or {})
        # 逐字稿与情绪可能来自源样例旁边的 .txt / 文件名，不都在 sidecar 里；
        # 新样例句子里处理的是同一句话，缺的字段从库里那条记录补上。
        source_sample = (
            next((row for row in voice.samples if row.file == source_name.name), None)
            if source_name is not None
            else None
        )
        if source_sample is not None:
            if not entry.get("text") and source_sample.text:
                entry["text"] = source_sample.text
            if not entry.get("emotion") and source_sample.emotion:
                entry["emotion"] = source_sample.emotion
            if not entry.get("tags") and source_sample.tags:
                entry["tags"] = list(source_sample.tags)
        stat = target.stat()
        entry["bytes"] = stat.st_size
        entry["duration"] = measured
        if measured > 0:
            self._db.remember_durations(
                [(path_key(str(target)), stat.st_size, stat.st_mtime, measured)]
            )
        merged: dict[str, str] = dict(sample_params(entry))
        if params:
            merged.update({str(key): str(value) for key, value in params.items() if str(value)})
            entry["params"] = merged
        write_sidecar(folder, _sidecar_with_sample(side, entries, target.name, entry))
        updated = self.sync_voice_samples(voice.id, folder)
        saved = (
            next((row for row in updated.samples if row.file == target.name), None)
            if updated is not None
            else None
        )
        if saved is None:
            raise LibraryError(
                "入库完成但读不回这条样例，重新扫描后再看。",
                code="invalid_operation",
                status=500,
            )
        return saved

    def set_main_sample(self, voice_id: str, file: str) -> Voice:
        """设主样例（空串 = 取消，回到"默认标记 → 升序第一条"）。"""
        return self.update_voice(voice_id, {"main_sample": file})

    def delete_sample(self, voice_id: str, file: str) -> Voice:
        """移除一条样例：文件进回收站（可还原），sidecar 与库里的记录同时摘掉。"""
        voice = self.get_voice(voice_id)
        target = next((s for s in voice.samples if s.file == file), None)
        if target is None:
            raise LibraryError(
                f"音色中不存在样例「{file}」。", code="sample_not_found", status=404
            )
        path = Path(voice.folder) / file if voice.folder else None
        if path is None or not path.is_file():
            path = self.generated_sample_path(voice_id, file)
        if path is not None and path.is_file():
            try:
                move_to_trash(path)
            except TrashError as exc:
                # 有的环境（含部分沙箱/外壳扩展）**文件已经进了回收站却回一个错误码**。
                # 只要文件确实不在了就当它成功——否则会留下"库里有、磁盘上没有"的残样。
                if path.exists():
                    raise LibraryError(str(exc), code="invalid_operation") from exc

        remaining = tuple(s for s in voice.samples if s.file != file)
        main = (
            main_sample_of([s.file for s in remaining], voice.main_sample)
            if voice.is_local
            else _platform_main_sample(
                [s.file for s in remaining],
                stored_main=voice.main_sample if voice.main_sample != file else "",
            )
        )
        folder = Path(voice.folder) if voice.folder else None
        if folder is not None and folder.is_dir():
            side = read_sidecar(folder)
            entries = {
                key: value
                for key, value in side.samples.items()
                if key in {s.file for s in remaining}
            }
            # 归属必须跟着走：删一段音频不该让这条音色跟它剩下的生成物失联。
            write_sidecar(
                folder,
                Sidecar(
                    gender=side.gender,
                    age=side.age,
                    language=side.language,
                    tags=side.tags,
                    description=side.description,
                    display=side.display,
                    main_sample=main,
                    favorite=side.favorite,
                    hidden=side.hidden,
                    samples=entries,
                    origin=side.origin,
                ),
            )
        stamp = dir_stamp(list_dir(folder)[0]) if folder is not None and folder.is_dir() else ""
        if voice.is_local:
            updated = replace(
                voice, samples=remaining, main_sample=main, sample_count=len(remaining)
            )
            self._db.upsert_voice(updated, stamp=stamp)
            return updated
        next_folder = voice.folder if remaining else ""
        next_cover = voice.cover if remaining else ""
        next_stamp = stamp if remaining else ""
        updated = replace(
            voice,
            folder=next_folder,
            cover=next_cover,
            samples=remaining,
            main_sample=main,
            sample_count=len(remaining),
        )
        self._db.update_voice_samples(
            voice.id,
            folder=next_folder,
            cover=next_cover,
            main_sample=main,
            samples=remaining,
            stamp=next_stamp,
        )
        self.invalidate_generated(voice.source)
        return updated

    def set_prefs(
        self, voice_id: str, *, hidden: bool | None = None, favorite: bool | None = None
    ) -> Voice:
        """收藏/隐藏：写数据库，**同时写进音色目录的 sidecar**。"""
        voice = self.get_voice(voice_id)
        self._db.set_prefs(voice_id, hidden=hidden, favorite=favorite)
        if voice.is_local and voice.folder:
            folder = Path(voice.folder)
            if folder.is_dir():
                side = read_sidecar(folder)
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
                        favorite=side.favorite if favorite is None else favorite,
                        hidden=side.hidden if hidden is None else hidden,
                        samples=side.samples,
                        origin=side.origin,
                    ),
                )
        return self.get_voice(voice_id)

    # ------------------------------------------------------------------ #
    # 平台音色（实现委托 library_platform）与移除
    # ------------------------------------------------------------------ #

    def add_platform_voice(
        self,
        platform: str,
        meta: VoiceMeta,
        *,
        previous: Voice | None = None,
        payload: dict | None = None,
    ) -> Voice:
        """写入/更新一条平台音色（保留已有本地样例目录、封面、主样例与 samples）。"""
        return add_platform_voice(
            self._db,
            platform,
            meta,
            previous=previous,
            payload=payload,
            build_fn=self._platform_voice,
        )

    def _platform_voice(
        self,
        platform: str,
        meta: VoiceMeta,
        *,
        previous: Voice | None = None,
        payload: dict | None = None,
    ) -> Voice:
        return build_platform_voice(
            platform,
            meta,
            previous=previous,
            payload=payload,
            relocate_fn=self._relocate_samples,
        )

    def _relocate_samples(
        self, platform: str, folder: str, old: tuple[str, ...], new: tuple[str, ...]
    ) -> Path | None:
        return relocate_samples(
            platform, folder, old, new, invalidate_fn=self.invalidate_generated
        )

    def import_platform_voices(
        self, platform: str, items: tuple[VoiceMeta, ...]
    ) -> tuple[int, int]:
        """把拉到的平台音色清单写进库，返回 ``(新增, 更新)``。"""
        return import_platform_voices(
            self._db, platform, items, build_fn=self._platform_voice
        )

    def _update_platform_voice(self, voice: Voice, patch: dict[str, Any]) -> Voice:
        return update_platform_voice(self._db, voice, patch, get_voice_fn=self.get_voice)

    def delete_voice(self, voice_id: str) -> dict[str, Any]:
        """移除一条音色。本地音色连磁盘一起处理（只删库行的话重扫又回来）。

        文件进回收站（可还原），不是真删。

        :returns: ``{"removed": 名字, "trashed": [进了回收站的路径]}``。
        """
        voice = self.get_voice(voice_id)
        if not voice.is_local:
            self._db.delete_voice(voice_id)
            return {"removed": voice.shown_name, "trashed": []}
        targets = self._removal_targets(voice)
        trashed: list[str] = []
        try:
            for target in targets:
                move_to_trash(target)
                trashed.append(str(target))
        except TrashError as exc:
            # 动了几个就报几个：已进回收站的清单要说出来，不能一句"失败"。
            raise LibraryError(
                f"{exc}（已移入回收站：{'、'.join(trashed) or '无'}）",
                code="invalid_operation",
            ) from exc
        self._db.delete_voice(voice_id)
        return {"removed": voice.shown_name, "trashed": trashed}

    def _removal_targets(self, voice: Voice) -> list[Path]:
        """这条音色在磁盘上占着哪些东西。

        平铺布局（扫描根层直接放音频）中多个音色共用 folder，此时只删它那几个
        音频文件——判据是 folder 是否为某个扫描根目录本身（与 walker 一致）。
        """
        folder = Path(voice.folder)
        if not folder.is_dir():
            # 文件夹已不在（移动盘没挂载等），只清库里那条。
            return []
        if folder.parent == folder:
            raise LibraryError(
                f"{folder} 是磁盘根目录，已拒绝操作。请手工处理。", code="unsafe_path"
            )
        roots = {str(Path(root)) for root in load_config().folders}
        if str(folder) in roots:
            return [folder / s.file for s in voice.samples]
        return [folder]

    def delete_platform_voice(self, voice_id: str) -> None:
        delete_platform_voice(self._db, voice_id, get_voice_fn=self.get_voice)

    def clear_source_voices(self, source: str) -> int:
        """清除某个平台来源在库里的全部条目，返回条数。"""
        return clear_source_voices(self._db, source)

    # ------------------------------------------------------------------ #
    # 扫描根目录
    # ------------------------------------------------------------------ #

    def folders(self) -> list[str]:
        return load_config().folders

    def save_folders(self, folders: list[str]) -> dict[str, Any]:
        """改扫描根目录并**立刻重扫**——界面不需要一颗单独的「保存后记得扫描」按钮。"""
        cleaned = [str(f).strip() for f in folders if str(f).strip()]
        update_config(lambda cfg: setattr(cfg, "folders", cleaned))
        return self.scan()

    # ------------------------------------------------------------------ #
    # 对接口（给 audiobook）
    # ------------------------------------------------------------------ #

    def reference_of(self, voice_id: str) -> dict[str, Any]:
        """主样例路径 + 说话内容 + 情绪——合成参考，一个请求拿全。"""
        voice = self.get_voice(voice_id)
        self._db.touch_recent(voice_id)
        main = next((s for s in voice.samples if s.file == voice.main_sample), None)
        return {
            "voice": voice.shown_name,
            "platform": "" if voice.is_local else voice.source,
            "sample_path": str(Path(voice.folder) / main.file) if main and voice.folder else "",
            "text": main.text if main else "",
            "emotion": main.emotion if main else "",
            "note": "" if main else "该音色尚无可用样例。",
        }
