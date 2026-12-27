"""配音服务：抽音轨 → 转录 → 逐段合成 → 贴齐 → 混音 → 导出。

每一步只做"读输入、写输出"，宿主负责切段、重采样、缓存与串行；
识别与合成走宿主已有的用例（``usecase.asr`` / ``usecase.gateway``），
本插件不认识任何一家模型。

时间轴只有一条规则：**段落的时间码来自源音频的实测边界**，不是按字数估的。
估出来的时间轴一定与口型错位，而错位无法在后期修正。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.producers.base import ProducerError
from app.producers.builtin.audiocpp import separation as stem_models
from app.producers.builtin.dubbing import (
    cue_ops,
    detail_view,
    project_ops,
    role_ops,
)
from app.producers.builtin.dubbing.helpers import (
    _ROLE_MODES,  # noqa: F401
    _STEM_MODELS_TTL,
    _UNDO_KEEP,  # noqa: F401
    STEP_LABELS,  # noqa: F401
    STEP_MANIFEST,
    STEP_NOTES,  # noqa: F401
    _speech_segments,  # noqa: F401
    is_dubbed,
    role_of,
)
from app.producers.builtin.dubbing.jobs import DubbingJobRunner
from app.producers.builtin.dubbing.mix_stage import MixStage
from app.producers.builtin.dubbing.settings import DubbingSettings
from app.producers.builtin.dubbing.store import DubbingStore
from app.producers.builtin.dubbing.synth_stage import SynthStage
from app.producers.builtin.dubbing.transcribe_stage import TranscribeStage
from app.usecase.engines import auto_engine_keys

if TYPE_CHECKING:
    from app.usecase.library import LibraryService

__all__ = ["STEP_MANIFEST", "DubbingService", "is_dubbed", "role_of"]

#: 一条命令行装得下的静音区间数。Windows 的命令行上限是 32767 字符，
#: 每个区间在滤镜表达式里占约 30 字符，留一倍余量后按 300 个一段分窗。
_MASK_RANGES_PER_CALL = 300


class DubbingService:
    """配音工作区门面：组合存储、后台任务与各流水线阶段，自身不持有跨层实现细节。"""

    def __init__(
        self,
        root: Path,
        settings: Callable[[], DubbingSettings] | DubbingSettings | None = None,
    ) -> None:
        self.root = root
        self.store = DubbingStore(root)
        #: 插件传 getter（设置页改完立即生效），测试可以直接传一份模型。
        self._settings = settings or DubbingSettings
        #: 后台任务执行器与按项目锁：门面不直接维护线程与锁字典。
        self._jobs = DubbingJobRunner(self.store)
        #: 运行中的分离模型：详情每几秒拉一遍，按短 TTL 缓存。
        self._stem_models: tuple[float, list[dict[str, Any]]] | None = None
        self._stem_models_guard = threading.Lock()
        #: 各阶段的实现：门面做组合与转发，阶段之间不互相持有。
        self.transcribe = TranscribeStage(self)
        self.synth = SynthStage(self)
        self.mix = MixStage(self)
        self._backfill_subtitles()

    # ---- 任务锁与状态只读视图（供停机与并发测试核验） ---------------------

    @property
    def _project_locks(self) -> dict[str, threading.RLock]:
        return self._jobs.project_locks

    @property
    def _spawn_locks(self) -> dict[str, threading.Lock]:
        return self._jobs.spawn_locks

    @property
    def _active_jobs(self) -> dict[str, threading.Thread]:
        return self._jobs.active_jobs

    @property
    def _closed(self) -> threading.Event:
        return self._jobs.closed

    @property
    def settings(self) -> DubbingSettings:
        value = self._settings
        return value() if callable(value) else value

    # ---- 路径与项目基础定位 -----------------------------------------------

    @property
    def projects_root(self) -> Path:
        folder = self.settings.project_dir.strip()
        root = Path(folder).expanduser() if folder else self.root / "projects"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def folder(self, project_id: str) -> Path:
        return self.projects_root / project_id

    def _work(self, project_id: str, name: str) -> Path:
        path = self.folder(project_id) / "work" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _out(self, project_id: str) -> Path:
        path = self.folder(project_id) / "out"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _project(self, project_id: str) -> dict[str, Any]:
        project = self.store.project(project_id)
        if project is None:
            raise ProducerError("找不到这个配音项目：它可能已被删除。")
        return project

    def _abs(self, project: dict[str, Any], rel: str) -> Path:
        return self.folder(project["id"]) / rel

    def source_file(self, project: dict[str, Any]) -> Path:
        """源文件路径：引用导入是项目外的绝对路径，上传导入在项目目录里。"""
        if project.get("source_linked"):
            return Path(str(project["source_path"] or ""))
        return self._abs(project, project["source_path"])

    def source_ok(self, project: dict[str, Any]) -> bool:
        try:
            return self.source_file(project).is_file()
        except OSError:
            return False

    def original(self, project: dict[str, Any]) -> Path:
        """抽出来的那条完整音轨（44.1k 立体声 PCM）；不存在时返回约定路径。"""
        return self._abs(project, project["audio_path"] or "audio/original.wav")

    # ---- 分轨状态与模型探测缓存 -------------------------------------------

    def _stem_meta(self, project: dict[str, Any]) -> dict[str, Any]:
        return detail_view.stem_meta(project)

    def _stem_paths(self, project: dict[str, Any]) -> tuple[Path, Path] | None:
        return detail_view.stem_paths(self, project)

    def _stem_state(self, project: dict[str, Any]) -> dict[str, Any]:
        return detail_view.stem_state(self, project)

    def _running_stem_models(self, *, fresh: bool = False) -> list[dict[str, Any]]:
        """运行中的分轨模型：读现成的 audio.cpp 服务，不为读状态去拉起进程。"""
        now = time.monotonic()
        if not fresh:
            with self._stem_models_guard:
                cached = self._stem_models
                if cached is not None and now - cached[0] < _STEM_MODELS_TTL:
                    return [dict(row) for row in cached[1]]
        rows: list[dict[str, Any]] = []
        try:
            from app.usecase.producers import started_service

            service = started_service("audiocpp")
            if service is not None:
                rows = stem_models.options(list(service.running_models()))
        except Exception:  # noqa: BLE001 - 读不到运行时就是没有可选模型
            rows = []
        with self._stem_models_guard:
            self._stem_models = (now, rows)
        return [dict(row) for row in rows]

    def _clear_stem_models_cache(self) -> None:
        with self._stem_models_guard:
            self._stem_models = None

    def _assemble_key(self, project: dict[str, Any]) -> str:
        return detail_view.assemble_key(self, project)

    @staticmethod
    def _mask_ranges_per_call() -> int:
        return _MASK_RANGES_PER_CALL

    # ---- 字幕产物同步 -----------------------------------------------------

    def _backfill_subtitles(self) -> None:
        project_ops.backfill_subtitles(self)

    def _subtitle_formats(self) -> list[str]:
        return project_ops.subtitle_formats(self)

    @staticmethod
    def _export_stems(out: Path) -> set[str]:
        return project_ops.export_stems(out)

    def _subtitle_stem(self, project_id: str) -> str:
        return project_ops.subtitle_stem(self, project_id)

    def _write_subtitles_for(
        self,
        project_id: str,
        entries: Sequence[tuple[float, float, str]],
        *,
        stem: str | None = None,
    ) -> dict[str, Path]:
        return project_ops.write_subtitles_for(self, project_id, entries, stem=stem)

    def _normalize_subtitle_names(self, project_id: str) -> bool:
        return project_ops.normalize_subtitle_names(self, project_id)

    def sync_subtitles(self, project_id: str, *, announce: bool = False) -> dict[str, Path]:
        return project_ops.sync_subtitles(self, project_id, announce=announce)

    # ---- 项目管理与详情视图 -----------------------------------------------

    def overview(self) -> dict[str, Any]:
        return project_ops.overview(self)

    def create(
        self,
        *,
        name: str,
        upload: Path,
        suffix: str,
        stream: int = 0,
        source_name: str = "",
    ) -> dict[str, Any]:
        return project_ops.create(
            self,
            name=name,
            upload=upload,
            suffix=suffix,
            stream=stream,
            source_name=source_name,
        )

    def create_linked(
        self,
        *,
        name: str,
        path: str | Path,
        stream: int = 0,
    ) -> dict[str, Any]:
        return project_ops.create_linked(self, name=name, path=path, stream=stream)

    def relink(self, project_id: str, *, path: str | Path) -> dict[str, Any]:
        return project_ops.relink(self, project_id, path=path)

    @staticmethod
    def _linked_source(path: str | Path) -> Path:
        return project_ops.linked_source(path)

    def delete(self, project_id: str) -> None:
        project_ops.delete(self, project_id)

    def ensure_audio(self, project_id: str) -> Path:
        return project_ops.ensure_audio(self, project_id)

    def rename(self, project_id: str, name: str) -> dict[str, Any]:
        return project_ops.rename(self, project_id, name)

    def update_options(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return project_ops.update_options(self, project_id, payload)

    def media_path(self, project_id: str, kind: str, name: str = "") -> Path:
        return project_ops.media_path(self, project_id, kind, name)

    def detail(self, project_id: str) -> dict[str, Any]:
        return detail_view.detail(self, project_id)

    def _cues_out(
        self, project_id: str, roles: Sequence[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        return detail_view.cues_out(self, project_id, roles)

    @staticmethod
    def _stats(
        cues: Sequence[dict[str, Any]], roles: Sequence[dict[str, Any]]
    ) -> dict[str, int]:
        return detail_view.stats(cues, roles)

    # ---- 段落编辑、字幕导入与撤销栈 ---------------------------------------

    def _remove_cue_audio(self, project_id: str, cue: dict[str, Any]) -> None:
        cue_ops.remove_cue_audio(self, project_id, cue)

    def _stash_cue_audio(self, project_id: str, cue: dict[str, Any], token: str) -> str:
        return cue_ops.stash_cue_audio(self, project_id, cue, token)

    def _restore_cue_audio(self, project_id: str, stash: str, rel: str) -> bool:
        return cue_ops.restore_cue_audio(self, project_id, stash, rel)

    def _undo_dir(self, project_id: str) -> Path:
        return cue_ops.undo_dir(self, project_id)

    def _purge_undo_token(self, project_id: str, token: str) -> None:
        cue_ops.purge_undo_token(self, project_id, token)

    def _clear_undo(self, project_id: str) -> None:
        cue_ops.clear_undo(self, project_id)

    def _record_undo(self, project_id: str, kind: str, payload: dict[str, Any]) -> None:
        cue_ops.record_undo(self, project_id, kind, payload)

    def undo(self, project_id: str) -> dict[str, Any]:
        return cue_ops.undo(self, project_id)

    @staticmethod
    def _undo_label(entry: dict[str, Any] | None) -> str:
        return cue_ops.undo_label(entry)

    def batch_cues(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return cue_ops.batch_cues(self, project_id, payload)

    def import_subtitles(
        self, project_id: str, data: bytes, filename: str = ""
    ) -> dict[str, Any]:
        return cue_ops.import_subtitles(self, project_id, data, filename)

    def update_cue(
        self, project_id: str, cue_id: str, patch: dict[str, Any]
    ) -> dict[str, Any]:
        return cue_ops.update_cue(self, project_id, cue_id, patch)

    def split_cue(self, project_id: str, cue_id: str, at_ms: int) -> list[dict[str, Any]]:
        return cue_ops.split_cue(self, project_id, cue_id, at_ms)

    def merge_cues(self, project_id: str, cue_id: str) -> list[dict[str, Any]]:
        return cue_ops.merge_cues(self, project_id, cue_id)

    def delete_cue(self, project_id: str, cue_id: str) -> list[dict[str, Any]]:
        return cue_ops.delete_cue(self, project_id, cue_id)

    # ---- 角色表与引擎解析 -------------------------------------------------

    @staticmethod
    def _auto_engine_for(
        voice_id: str, library: LibraryService | None, preferred: str = ""
    ) -> str:
        return role_ops.auto_engine_for(
            voice_id, library, preferred=preferred, engine_keys_fn=auto_engine_keys
        )

    def _vc_engine_key(self) -> str:
        return role_ops.vc_engine_key()

    def _is_vc_engine(self, key: str) -> bool:
        return role_ops.is_vc_engine(key)

    def _engine_uses_reference(self, key: str) -> bool:
        return role_ops.engine_uses_reference(key)

    def _refresh_auto_roles(
        self, project_id: str, library: LibraryService | None
    ) -> None:
        role_ops.refresh_auto_roles(self, project_id, library)

    def add_role(
        self,
        project_id: str,
        payload: dict[str, Any],
        library: LibraryService | None = None,
    ) -> dict[str, Any]:
        return role_ops.add_role(self, project_id, payload, library=library)

    def update_role(
        self,
        project_id: str,
        role_id: str,
        payload: dict[str, Any],
        library: LibraryService | None = None,
    ) -> dict[str, Any]:
        return role_ops.update_role(self, project_id, role_id, payload, library=library)

    def delete_role(self, project_id: str, role_id: str) -> None:
        role_ops.delete_role(self, project_id, role_id)

    # ---- 后台任务与锁 -----------------------------------------------------

    def _cancelled(self, job_id: str) -> bool:
        return self._jobs.cancelled(job_id)

    def _cancel_check(self, job_id: str) -> Callable[[], None]:
        return self._jobs.cancel_check(job_id)

    def _stage(self, job_id: str, done: int, message: str) -> None:
        self._jobs.stage(job_id, done, message)

    def _project_lock(self, project_id: str) -> threading.RLock:
        return self._jobs.project_lock(project_id)

    def _spawn_lock(self, project_id: str) -> threading.Lock:
        return self._jobs.spawn_lock(project_id)

    def _discard_spawn_lock(self, project_id: str, lock: threading.Lock) -> None:
        self._jobs.discard_spawn_lock(project_id, lock)

    def _lock_project(self, project_id: str) -> threading.RLock:
        return self._jobs.lock_project(project_id)

    def _ensure_idle(self, project_id: str, *, allow_job_id: str = "") -> None:
        self._jobs.ensure_idle(project_id, allow_job_id=allow_job_id)

    def _spawn(
        self, project_id: str, kind: str, total: int, work: Callable[[str], str]
    ) -> dict[str, Any]:
        return self._jobs.spawn(project_id, kind, total, work)

    def shutdown(self, *, timeout: float = 3.0) -> None:
        self._jobs.shutdown(timeout=timeout, on_clear=self._clear_stem_models_cache)

    def wait_job(self, job_id: str, timeout: float = 30.0) -> dict[str, Any]:
        return self._jobs.wait_job(job_id, timeout=timeout)

    # ---- 分轨与转录阶段 ---------------------------------------------------

    def start_separate(self, project_id: str, model_id: str = "") -> dict[str, Any]:
        return self.transcribe.start_separate(project_id, model_id)

    def remove_stems(self, project_id: str) -> dict[str, Any]:
        return self.transcribe.remove_stems(project_id)

    def start_transcribe(self, project_id: str) -> dict[str, Any]:
        return self.transcribe.start_transcribe(project_id)

    @staticmethod
    def _nearest_role(old: list[dict[str, Any]], start: float, end: float) -> str:
        return TranscribeStage.nearest_role(old, start, end)

    # ---- 逐段合成阶段 -----------------------------------------------------

    def start_synth(
        self,
        project_id: str,
        library: LibraryService,
        cue_ids: Sequence[str] | None = None,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        return self.synth.start_synth(project_id, library, cue_ids, force=force)

    def _synth_targets(
        self, project_id: str, cue_ids: Sequence[str] | None
    ) -> list[dict[str, Any]]:
        return self.synth.synth_targets(project_id, cue_ids)

    def _source_for(self, project_id: str) -> Path:
        return self.synth.source_for(project_id)

    def _source_stamp(
        self, project_id: str, project: dict[str, Any] | None = None
    ) -> str:
        return self.synth.source_stamp(project_id, project)

    def _identity_for(self, engine_key: str) -> str:
        return self.synth.identity_for(engine_key)

    def _audio_key(
        self,
        cue: dict[str, Any],
        role: dict[str, Any],
        *,
        identity: str = "",
        with_sample: bool = True,
        source_stamp: str | None = None,
    ) -> str:
        return self.synth.audio_key(
            cue,
            role,
            identity=identity,
            with_sample=with_sample,
            source_stamp=source_stamp,
        )

    def _legacy_audio_key(
        self, cue: dict[str, Any], role: dict[str, Any], *, with_sample: bool = True
    ) -> str:
        return self.synth.legacy_audio_key(cue, role, with_sample=with_sample)

    def _key_matches(
        self,
        cue: dict[str, Any],
        role: dict[str, Any],
        *,
        identity: str | None = None,
        source_stamp: str | None = None,
    ) -> bool:
        return self.synth.key_matches(
            cue, role, identity=identity, source_stamp=source_stamp
        )

    # ---- 贴齐、混音与导出阶段 ---------------------------------------------

    def _to_middle(self, raw: Path, cue_id: str) -> Path:
        return self.mix.to_middle(raw, cue_id)

    def _silenced_original(
        self,
        source: Path,
        spans: Sequence[tuple[float, float]],
        work: Path,
        target: Path,
        *,
        check: Callable[[], None] | None = None,
    ) -> Path:
        return self.mix.silenced_original(source, spans, work, target, check=check)

    def assemble(self, project_id: str, *, subtitle_stem: str = "") -> dict[str, Any]:
        return self.mix.assemble(project_id, subtitle_stem=subtitle_stem)

    def start_assemble(self, project_id: str) -> dict[str, Any]:
        return self.mix.start_assemble(project_id)

    def export(
        self, project_id: str, *, allow_incomplete: bool = False
    ) -> dict[str, Any]:
        return self.mix.export(project_id, allow_incomplete=allow_incomplete)

    def start_export(
        self, project_id: str, *, allow_incomplete: bool = False
    ) -> dict[str, Any]:
        return self.mix.start_export(project_id, allow_incomplete=allow_incomplete)
