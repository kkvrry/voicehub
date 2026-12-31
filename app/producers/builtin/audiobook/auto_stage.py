"""有声书一键执行阶段：方针、只读预检、父任务编排与幂等入口。

整条多步编排全部在服务进程内直接调用既有服务层与阶段方法完成；
步骤真值仍由 :func:`steps.project_steps` 生成，不另造第二套判据。
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.assist import voice_assign as voice_assign_task
from app.producers.builtin.audiobook.patterns import count_chars
from app.producers.builtin.audiobook.policy import (
    effective_policy,
    parse_policy,
    policy_fingerprint,
    serialize_policy,
    validate_policy,
)
from app.producers.builtin.audiobook.rules import NARRATOR
from app.producers.builtin.audiobook.steps import merge_state_of, project_steps
from app.usecase import asr as asr_uc
from app.usecase import assist as assist_uc
from app.usecase import engines as engines_uc

if TYPE_CHECKING:
    from app.producers.builtin.audiobook.pipeline import AudiobookService

__all__ = ["AutoStage", "auto_context", "in_auto_context"]

_POLL_INTERVAL_S = 0.2
#: 标识当前协程/工作线程正由某个项目的一键执行编排器推进，避免自拦写闸门。
_AUTO_CONTEXT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "audiobook_auto_project", default=""
)


def in_auto_context(project_id: str) -> bool:
    return _AUTO_CONTEXT.get() == project_id


@contextmanager
def auto_context(project_id: str) -> Iterator[None]:
    """编排器推进项目时的上下文：让内部调用穿过 ``_ensure_no_auto`` 自拦闸门。"""
    token = _AUTO_CONTEXT.set(project_id)
    try:
        yield
    finally:
        _AUTO_CONTEXT.reset(token)


class _AutoHalt(RuntimeError):
    """编排器遇到卡点或单步失败：已将原因写进 ``plan``，由 ``_start_job`` 落终态。"""

    def __init__(self, status: str, message: str, blocked: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.blocked = blocked


def _decode_plan(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _job_view(job: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    out = dict(job)
    out["plan"] = _decode_plan(job.get("plan"))
    return out


class AutoStage:
    def __init__(self, service: AudiobookService) -> None:
        self.svc = service

    @property
    def store(self) -> Any:
        return self.svc.store

    @property
    def settings(self) -> Any:
        return self.svc.settings

    # ---- 方针读写 ---------------------------------------------------------

    def _load_policy_state(
        self, project_id: str, conn: sqlite3.Connection | None = None
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any], bool]:
        project = self.store.project(project_id, conn)
        if not project:
            raise ProducerError("项目不存在。")
        chapters = self.store.chapters(project_id, conn)
        has_dialogue = any(int(item.get("dialogue") or 0) for item in chapters)
        stored = parse_policy(str(project.get("policy") or ""))
        kind = str(project.get("kind") or "book")
        confirmed = (
            stored is not None
            if kind == "subtitle"
            else (stored is not None and isinstance(stored.get("dialogue"), bool))
        )
        policy = effective_policy(
            stored,
            project=project,
            settings=self.settings,
            has_dialogue=has_dialogue,
        )
        return project, stored, policy, confirmed

    def get_policy(self, project_id: str) -> dict[str, Any]:
        with self.store.session() as conn:
            _, stored, policy, confirmed = self._load_policy_state(project_id, conn)
        return {
            "object": "audiobook_policy",
            "project_id": project_id,
            "confirmed": confirmed,
            "stored": stored,
            "policy": policy,
        }

    def save_policy(self, project_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        self.svc._ensure_no_auto(project_id)
        if not self.store.project_meta(project_id):
            raise ProducerError("项目不存在。")
        cleaned = validate_policy(body)
        self.store.set_project_policy(project_id, serialize_policy(cleaned))
        return self.get_policy(project_id)

    def sync_policy_split(self, project_id: str, *, dialogue: bool) -> None:
        """用户手动修改拆句选项后，已有方针同步跟随新的对白判定与拆句设置。"""
        if in_auto_context(project_id):
            return
        meta = self.store.project_meta(project_id)
        if not meta:
            return
        stored = parse_policy(str(meta.get("policy") or ""))
        if stored is None:
            return
        updated = dict(stored)
        updated["dialogue"] = bool(dialogue)
        updated.pop("split", None)
        if updated != stored:
            self.store.set_project_policy(project_id, serialize_policy(updated))

    def sync_policy_chapters(self, project_id: str) -> None:
        """用户手动重新分章后，清掉方针里旧的 chapters.pattern_key 覆盖以跟随最新分章。"""
        if in_auto_context(project_id):
            return
        meta = self.store.project_meta(project_id)
        if not meta:
            return
        stored = parse_policy(str(meta.get("policy") or ""))
        if stored is None or "chapters" not in stored:
            return
        updated = dict(stored)
        updated.pop("chapters", None)
        self.store.set_project_policy(project_id, serialize_policy(updated))

    # ---- 只读预检 ---------------------------------------------------------

    def _snapshot(self, project_id: str) -> dict[str, Any]:
        """只读读取项目状态并复用 ``project_steps`` 计算步骤与环境，不写库。"""
        with self.store.session() as conn:
            project = self.store.project(project_id, conn)
            if not project:
                raise ProducerError("项目不存在。")
            chapters = self.store.chapters(project_id, conn)
            speakers = self.store.speakers(project_id, conn)
            voices = self.store.voice_map(project_id, conn)
            chapter_voices_raw = self.store.chapter_voice_map(project_id, conn)
            job = self.store.latest_job(project_id, conn)
            auto_job = self.store.latest_auto_job(project_id, conn)
            signature_rows = self.store.signature_rows(project_id, conn)

        has_dialogue = any(int(item.get("dialogue") or 0) for item in chapters)
        chapter_voices = {} if has_dialogue else chapter_voices_raw
        kind = str(project.get("kind") or "book")
        settings = self.settings
        folder_str = str(project.get("folder") or "").strip()
        plan_rows: dict[str, Any] = {}
        if settings.row_balance_enabled and folder_str:
            from pathlib import Path

            plan_rows = self.svc.loudness.plan(Path(folder_str)).get("rows", {})

        by_chapter: dict[str, list[dict[str, Any]]] = {}
        for row in signature_rows:
            by_chapter.setdefault(str(row["chapter_id"]), []).append(row)
        for chapter in chapters:
            chapter["merge_state"] = merge_state_of(
                chapter,
                by_chapter.get(str(chapter["id"]), []),
                settings=settings,
                kind=kind,
                plan_rows=plan_rows,
            )

        running_kind = ""
        if (
            job
            and job["state"] in ("running", "cancelling")
            and job["kind"] not in ("auto", "chapter_auto")
        ):
            running_kind = str(job["kind"] or "")
        source_chars = count_chars(str(project.get("source") or ""))
        analysis_status = assist_uc.status(settings)
        active_engines = engines_uc.active_engines()
        asr_reason = asr_uc.unavailable_reason()

        steps_payload = project_steps(
            kind=kind,
            source_chars=source_chars,
            chapters=chapters,
            rows=signature_rows,
            settings=settings,
            voices=voices,
            chapter_voices=chapter_voices,
            running=running_kind,
            merge_running=self.svc.output.in_progress(project_id),
            analysis_ready=bool(analysis_status.get("ready")),
            analysis_note=str(analysis_status.get("note") or ""),
            asr_reason=asr_reason,
            engines_ready=bool(active_engines),
        )
        return {
            "project": project,
            "kind": kind,
            "source_chars": source_chars,
            "chapters": chapters,
            "has_dialogue": has_dialogue,
            "speakers": speakers,
            "voices": voices,
            "chapter_voices": chapter_voices,
            "signature_rows": signature_rows,
            "steps_payload": steps_payload,
            "steps_by_key": {str(s["key"]): s for s in steps_payload["steps"]},
            "analysis_status": analysis_status,
            "active_engines": sorted(active_engines),
            "asr_reason": asr_reason,
            "auto_job": auto_job,
        }

    def _narrator_covered(
        self,
        *,
        want_dialogue: bool,
        chapters: list[dict[str, Any]],
        voices: dict[str, dict[str, str]],
        chapter_voices: dict[str, dict[str, str]],
    ) -> bool:
        narrator = voices.get(NARRATOR) or {}
        if str(narrator.get("voice_id") or "").strip():
            return True
        if not want_dialogue and chapters:
            return all(
                str((chapter_voices.get(str(ch["id"])) or {}).get("voice_id") or "").strip()
                for ch in chapters
            )
        return False

    def _narrator_will_overwrite(
        self,
        policy: Mapping[str, Any],
        voices: Mapping[str, Mapping[str, str]],
    ) -> bool:
        narrator = policy["narrator"]
        existing = voices.get(NARRATOR) or {}
        if not str(existing.get("voice_id") or "").strip():
            return False
        if not narrator.get("overwrite"):
            return False
        strategy = narrator.get("strategy")
        if strategy == "voice":
            target_vid = str(narrator.get("voice_id") or "").strip()
            target_eng = str(narrator.get("engine") or "").strip()
            if not target_vid:
                return False
            return (
                target_vid != str(existing.get("voice_id") or "")
                or (bool(target_eng) and target_eng != str(existing.get("engine") or ""))
            )
        return strategy == "random"

    def _split_differs(
        self,
        project: Mapping[str, Any],
        policy: Mapping[str, Any],
        *,
        want_dialogue: bool,
    ) -> bool:
        split = policy["split"]
        proj_mode = str(project.get("split_mode") or "rule")
        proj_dialogue = bool(project.get("split_dialogue", 1)) and proj_mode != "none"
        return (
            proj_dialogue != want_dialogue
            or proj_mode != str(split["mode"])
            or str(project.get("split_quote") or "cn_double") != str(split["quote"])
            or int(project.get("split_max_chars") or 200) != int(split["max_chars"])
        )

    def plan(
        self,
        project_id: str,
        *,
        include_internal: bool = False,
        draft_policy: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """只读预检：回答按当前方针（或传入的草稿方针）执行会发生什么、还差什么。"""
        snap = self._snapshot(project_id)
        project = snap["project"]
        kind = snap["kind"]
        chapters = snap["chapters"]
        speakers = snap["speakers"]
        voices = snap["voices"]
        chapter_voices = snap["chapter_voices"]
        steps_payload = snap["steps_payload"]
        steps_by_key = snap["steps_by_key"]
        settings = self.settings

        stored = (
            validate_policy(draft_policy)
            if draft_policy is not None
            else parse_policy(str(project.get("policy") or ""))
        )
        policy_confirmed = (
            stored is not None
            if kind == "subtitle"
            else (stored is not None and isinstance(stored.get("dialogue"), bool))
        )
        policy = effective_policy(
            stored,
            project=project,
            settings=settings,
            has_dialogue=snap["has_dialogue"],
        )
        proj_mode = str(project.get("split_mode") or "rule")
        proj_split_dialogue = bool(project.get("split_dialogue", 1)) and proj_mode != "none"
        want_dialogue = (
            bool(policy["dialogue"])
            if policy["dialogue"] is not None
            else (snap["has_dialogue"] or proj_split_dialogue)
        )

        rows_total = sum(int(ch.get("rows") or 0) for ch in chapters)
        done_rows = sum(int(ch.get("done") or 0) for ch in chapters)
        unlabeled = sum(int(ch.get("unlabeled") or 0) for ch in chapters)
        narration_count = sum(
            1
            for row in snap["signature_rows"]
            if str(row.get("speaker") or "") in ("", NARRATOR)
        )
        need_narrator = (not want_dialogue) or (rows_total == 0) or (narration_count > 0)
        narrator_covered = self._narrator_covered(
            want_dialogue=want_dialogue,
            chapters=chapters,
            voices=voices,
            chapter_voices=chapter_voices,
        )

        voices_missing: list[dict[str, str]] = []
        if need_narrator and not narrator_covered:
            voices_missing.append({"kind": "narrator", "key": NARRATOR, "label": NARRATOR})
        if want_dialogue:
            for item in speakers:
                if not str(item.get("voice_id") or "").strip():
                    name = str(item["speaker"])
                    voices_missing.append({"kind": "speaker", "key": name, "label": name})
            voices_required = (1 if need_narrator else 0) + len(speakers)
        else:
            voices_required = 1

        roles_pending = bool(
            want_dialogue
            and (
                (kind == "book" and (not chapters or rows_total == 0))
                or unlabeled > 0
            )
        )

        # ---- 破坏性动作清单 ----
        destructive: list[dict[str, Any]] = []
        if kind == "book":
            target_pattern = str(policy["chapters"].get("pattern_key") or "").strip()
            current_pattern = str(project.get("pattern_key") or "").strip()
            if chapters and target_pattern and target_pattern != current_pattern:
                destructive.append(
                    {
                        "step": "chapters",
                        "action": "resplit_chapters",
                        "reason": f"分章模式从「{current_pattern or '默认'}」改为「{target_pattern}」将重建全部章节与行。",
                        "impact": {"chapters": len(chapters), "rows": rows_total},
                    }
                )
            if rows_total > 0 and self._split_differs(
                project, policy, want_dialogue=want_dialogue
            ):
                destructive.append(
                    {
                        "step": "sentences",
                        "action": "resplit_sentences",
                        "reason": "拆句选项与当前项目不一致，重拆会重建变更行的音频与标注。",
                        "impact": {"chapters": len(chapters), "rows": rows_total},
                    }
                )
        if self._narrator_will_overwrite(policy, voices):
            destructive.append(
                {
                    "step": "voices",
                    "action": "overwrite_narrator",
                    "reason": "方针要求覆盖已有旁白音色，旁白行旧音频将作废。",
                    "impact": {"speaker": NARRATOR},
                }
            )
        assigned_roles = [
            str(item["speaker"])
            for item in speakers
            if str(item.get("voice_id") or "").strip()
        ]
        if (
            want_dialogue
            and policy["roles"]["overwrite"]
            and policy["roles"]["strategy"] in ("random", "ai")
            and assigned_roles
        ):
            destructive.append(
                {
                    "step": "voices",
                    "action": "overwrite_roles",
                    "reason": f"方针要求覆盖已有 {len(assigned_roles)} 个角色的音色，其旧音频将作废。",
                    "impact": {"speakers": len(assigned_roles)},
                }
            )

        # ---- 环境与估量 ----
        use_acoustic = bool(getattr(settings, "qc_acoustic", True))
        use_asr = bool(getattr(settings, "qc_asr", True))
        qc_block_merge = bool(getattr(settings, "qc_block_merge", False))
        environment = {
            "engines_ready": bool(snap["active_engines"]),
            "active_engines": snap["active_engines"],
            "analysis_ready": bool(snap["analysis_status"].get("ready")),
            "analysis_note": str(snap["analysis_status"].get("note") or ""),
            "asr_ready": not bool(snap["asr_reason"]),
            "asr_reason": snap["asr_reason"],
            "qc_acoustic": use_acoustic,
            "qc_asr": use_asr,
            "qc_block_merge": qc_block_merge,
        }
        estimate = {
            "rows_pending": max(0, rows_total - done_rows),
            "chapters_pending_merge": sum(
                1 for ch in chapters if ch.get("merge_state") != "done"
            ),
        }

        # ---- ready 与原因判定 ----
        reasons: list[str] = []
        block_code = ""

        def add_reason(message: str, code: str = "auto_blocked") -> None:
            nonlocal block_code
            reasons.append(message)
            if not block_code:
                block_code = code

        if not policy_confirmed:
            add_reason("方针未确认：请先确定这本书是否需要区分对白。", "auto_policy_incomplete")

        if kind == "book" and snap["source_chars"] <= 0 and not chapters:
            add_reason("原文为空：先导入书稿。")

        if destructive and not policy["allow_destructive"]:
            add_reason(
                "存在会重建产物的动作：" + "；".join(item["reason"] for item in destructive),
                "auto_destructive",
            )

        needs_audio = (rows_total == 0) or (done_rows < rows_total) or bool(destructive)
        if needs_audio and not environment["engines_ready"]:
            add_reason("没有已启用的合成引擎：先到「引擎」页启用。")

        will_need_analysis = want_dialogue and (
            (kind == "book" and (not chapters or rows_total == 0))
            or unlabeled > 0
            or any(d["step"] in ("chapters", "sentences") for d in destructive)
        )
        if will_need_analysis and not environment["analysis_ready"]:
            add_reason(environment["analysis_note"] or "分析通道未就绪。")

        # 旁白策略检查
        narrator_cfg = policy["narrator"]
        if need_narrator and (not narrator_covered or narrator_cfg["overwrite"]):
            strat = narrator_cfg["strategy"]
            if strat in ("keep", "manual") and not narrator_covered:
                add_reason("缺少旁白音色：请指定一颗旁白音色或选择随机分配。")
            elif strat == "voice":
                has_single = bool(narrator_cfg["voice_id"] and narrator_cfg["engine"])
                has_chapters = (not want_dialogue) and bool(narrator_cfg["chapters"])
                if not has_single and not has_chapters:
                    add_reason("旁白策略为指定音色，但未填写引擎与音色。")
            elif strat == "random" and not environment["engines_ready"]:
                add_reason("旁白随机分配需要至少一台已启用引擎。")

        # 角色策略检查
        if want_dialogue:
            roles_cfg = policy["roles"]
            missing_role_count = sum(1 for item in voices_missing if item["kind"] == "speaker")
            if roles_cfg["strategy"] in ("keep", "manual") and missing_role_count > 0:
                add_reason(
                    f"有 {missing_role_count} 个角色未分配音色：请先指定，或切换为随机 / AI 分配。"
                )
            elif (
                roles_cfg["strategy"] == "ai"
                and (missing_role_count > 0 or roles_pending or roles_cfg["overwrite"])
                and not environment["analysis_ready"]
            ):
                add_reason(environment["analysis_note"] or "AI 分配音色需要就绪的对话模型通道。")

        # 预检与合并底线检查
        qc_strategy = policy["qc"]["strategy"]
        if qc_strategy in ("on", "block"):
            if not use_acoustic and not use_asr:
                add_reason("预检策略已启用，但未开启声学检查或 ASR 回读。")
            elif use_asr and not use_acoustic and not environment["asr_ready"]:
                add_reason(environment["asr_reason"] or "识别引擎未就绪，无法执行预检。")

        merge_step = steps_by_key.get("merge") or {}
        if (
            qc_block_merge
            and not needs_audio
            and merge_step.get("state") != "done"
            and not merge_step.get("runnable")
            and "预检疑似" in str(merge_step.get("reason") or "")
        ):
            add_reason(str(merge_step.get("reason") or "存在预检疑似行，全局设置已阻断合并。"))

        result: dict[str, Any] = {
            "object": "audiobook_auto_plan",
            "project_id": project_id,
            "policy": policy,
            "policy_confirmed": policy_confirmed,
            "needs": {
                "dialogue": want_dialogue,
                "voices_required": voices_required,
                "voices_missing": voices_missing,
                "roles_pending": roles_pending,
            },
            "steps": steps_payload["steps"],
            "next": steps_payload["auto"]["next"],
            "remaining": steps_payload["auto"]["remaining"],
            "blocked": steps_payload["auto"]["blocked"],
            "actions": steps_payload["auto"]["actions"],
            "destructive": destructive,
            "environment": environment,
            "estimate": estimate,
            "ready": len(reasons) == 0,
            "reasons": reasons,
        }
        if include_internal:
            result["_block_code"] = block_code
        return result

    # ---- 查询最近 / 在跑父任务 -------------------------------------------

    def latest(self, project_id: str) -> dict[str, Any]:
        if not self.store.project_meta(project_id):
            raise ProducerError("项目不存在。")
        self.store.reclaim_jobs()
        job = self.store.latest_auto_job(project_id)
        return {
            "object": "audiobook_auto",
            "project_id": project_id,
            "job": _job_view(job),
        }

    # ---- 启动入口（预检 + 幂等 + 父任务）---------------------------------

    def start(
        self,
        project_id: str,
        *,
        library: Any = None,
        idempotency_key: str = "",
        body: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.store.project_meta(project_id):
            raise ProducerError("项目不存在。")
        self.store.reclaim_jobs()
        key = str(idempotency_key or "").strip()

        # 先读一份方针用于算幂等指纹（只读）。
        with self.store.session() as conn:
            _, _, eff_policy, _ = self._load_policy_state(project_id, conn)
        fingerprint = policy_fingerprint(project_id, eff_policy, body)

        claimed_key = False
        if key:
            state, existing_job_id = self.store.auto_idempotent_begin(
                key, project_id, fingerprint
            )
            if state == "conflict":
                raise ProducerError(
                    "同一个 Idempotency-Key 与既有请求内容不一致。",
                    code="idempotency_key_conflict",
                    status=409,
                    error_type="invalid_request_error",
                )
            if state == "pending":
                raise ProducerError(
                    "同一幂等键的一键执行请求正在处理中。",
                    code="auto_in_progress",
                    status=409,
                    error_type="invalid_request_error",
                )
            if state == "replay":
                found = self.store.job(existing_job_id) if existing_job_id else None
                if found:
                    return _job_view(found) or {}
                # 极端情况：原记录指向的任务已不存在，走新建。
            else:
                claimed_key = True

        try:
            if self.svc.active_auto_job(project_id) or self.svc.chapter.active_job(project_id):
                raise ProducerError(
                    "该项目已有一键执行在运行中。",
                    code="auto_in_progress",
                    status=409,
                    error_type="invalid_request_error",
                )
            if self.svc.running_job(project_id) or self.svc.output.in_progress(project_id):
                raise ProducerError(
                    "该项目已有任务或合并正在运行，等其结束或取消后再试。",
                    code="auto_in_progress",
                    status=409,
                    error_type="invalid_request_error",
                )

            plan_view = self.plan(project_id, include_internal=True)
            if not plan_view["ready"]:
                code = str(plan_view.get("_block_code") or "auto_blocked")
                status = 409 if code == "auto_destructive" else 400
                message = "；".join(plan_view["reasons"]) or "当前条件不满足一键执行。"
                raise ProducerError(
                    message,
                    code=code,
                    status=status,
                    error_type="invalid_request_error",
                )

            policy = plan_view["policy"]
            planned_steps = self._planned_step_keys(project_id, policy, plan_view)
            initial_snapshot = {
                "status": "running",
                "policy": policy,
                "steps": [],
                "blocked": None,
                "voice_assignments": {},
            }
            lib = library if library is not None else self.svc.library
            try:
                job = self.svc._start_job(
                    project_id,
                    "auto",
                    len(planned_steps),
                    lambda job_id: self._run(project_id, job_id, policy, lib),
                    exclusive=False,
                    plan=json.dumps(initial_snapshot, ensure_ascii=False),
                )
            except sqlite3.IntegrityError:
                raise ProducerError(
                    "该项目已有一键执行在运行中。",
                    code="auto_in_progress",
                    status=409,
                    error_type="invalid_request_error",
                ) from None

            if claimed_key:
                self.store.auto_idempotent_finish(key, job["id"])
            return _job_view(job) or {}
        except BaseException:
            if claimed_key:
                self.store.auto_idempotent_abandon(key)
            raise

    def _planned_step_keys(
        self, project_id: str, policy: Mapping[str, Any], plan_view: Mapping[str, Any]
    ) -> list[str]:
        meta = self.store.project_meta(project_id) or {}
        kind = str(meta.get("kind") or "book")
        keys = ["chapters", "sentences"] if kind == "book" else []
        if policy.get("dialogue"):
            keys.append("analysis")
        keys.extend(["voices", "audio"])
        if policy["qc"]["strategy"] != "off":
            keys.append("qc")
        keys.append("merge")
        return keys

    # ---- 编排执行器 -------------------------------------------------------

    def _save_snapshot(
        self,
        job_id: str,
        snapshot: dict[str, Any],
        *,
        done: int | None = None,
        total: int | None = None,
        message: str | None = None,
    ) -> None:
        self.store.update_job(
            job_id,
            done=done,
            total=total,
            message=message,
            plan=json.dumps(snapshot, ensure_ascii=False),
        )

    def _check_cancelled(self, job_id: str, snapshot: dict[str, Any]) -> None:
        if self.store.job_cancelled(job_id):
            snapshot["status"] = "cancelled"
            self._save_snapshot(job_id, snapshot, message="一键执行已取消。")
            raise asyncio.CancelledError

    async def _wait_child(self, parent_job_id: str, child_job_id: str) -> dict[str, Any]:
        """等子任务结束：优先直接 await asyncio.Task，拿不到时轮询库。"""
        task = self.svc._tasks.get(child_job_id)
        if task is not None:
            while not task.done():
                if self.store.job_cancelled(parent_job_id):
                    self.svc.cancel_job(child_job_id)
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=_POLL_INTERVAL_S)
                except TimeoutError:
                    continue
                except asyncio.CancelledError:
                    if self.store.job_cancelled(parent_job_id):
                        raise
                    break
                except Exception:  # noqa: BLE001 - 子任务失败态已写入库
                    break
        while True:
            job = self.store.job(child_job_id) or {}
            if job.get("state") not in ("running", "cancelling"):
                return job
            if self.store.job_cancelled(parent_job_id):
                self.svc.cancel_job(child_job_id)
            await asyncio.sleep(_POLL_INTERVAL_S)

    def _halt(
        self,
        job_id: str,
        snapshot: dict[str, Any],
        *,
        status: str,
        step: str,
        reason: str,
        code: str = "auto_blocked",
        next_hint: str = "",
    ) -> None:
        blocked = {
            "step": step,
            "code": code,
            "reason": reason,
            "next": next_hint,
        }
        snapshot["status"] = status
        snapshot["blocked"] = blocked
        snapshot["steps"].append({"key": step, "status": status, "message": reason})
        self._save_snapshot(job_id, snapshot, message=reason)
        raise _AutoHalt(status, reason, blocked)

    async def _apply_policy_voices(
        self,
        project_id: str,
        policy: Mapping[str, Any],
        library: Any,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """按方针补齐（或经放行后覆盖）旁白与角色音色，复用服务层同一复核链。"""
        want_dialogue = bool(policy["dialogue"])
        allow_destructive = bool(policy["allow_destructive"])
        chapters = self.store.chapters(project_id)
        voices = self.store.voice_map(project_id)
        chapter_voices = self.svc.chapter_voice_rows(project_id)
        narration_count = self.store.narration_rows(project_id)
        speakers = self.store.speakers(project_id)

        applied_total = 0
        skipped_all: list[dict[str, str]] = []
        proposals_log: list[dict[str, Any]] = []

        # 1. 旁白音色
        narrator_cfg = policy["narrator"]
        need_narrator = (not want_dialogue) or (narration_count > 0)
        narrator_covered = self._narrator_covered(
            want_dialogue=want_dialogue,
            chapters=chapters,
            voices=voices,
            chapter_voices=chapter_voices,
        )
        narrator_overwrite = bool(narrator_cfg.get("overwrite")) and allow_destructive
        if need_narrator and (not narrator_covered or narrator_overwrite):
            strat = narrator_cfg["strategy"]
            if strat == "voice":
                if (not want_dialogue) and narrator_cfg.get("chapters"):
                    res = await self.svc.apply_chapter_voices(
                        project_id,
                        {"assignments": narrator_cfg["chapters"]},
                        library=library,
                        allow_auto=True,
                        include_detail=False,
                    )
                    applied_total += int(res["applied"])
                    skipped_all.extend(res["skipped"])
                elif narrator_cfg.get("voice_id") and narrator_cfg.get("engine"):
                    res = await self.svc.apply_voices(
                        project_id,
                        {
                            "overwrite": narrator_overwrite,
                            "assignments": [
                                {
                                    "speaker": NARRATOR,
                                    "engine": narrator_cfg["engine"],
                                    "voice_id": narrator_cfg["voice_id"],
                                    "voice_name": narrator_cfg.get("voice_name") or "",
                                    "sample_mode": narrator_cfg.get("sample_mode") or "emotion",
                                    "sample_file": narrator_cfg.get("sample_file") or "",
                                }
                            ],
                        },
                        library=library,
                        allow_auto=True,
                        include_detail=False,
                    )
                    applied_total += int(res["applied"])
                    skipped_all.extend(res["skipped"])
            elif strat == "random":
                if (not want_dialogue) and narrator_cfg.get("chapters"):
                    chapter_ids = [item["chapter_id"] for item in narrator_cfg["chapters"]]
                    picked = voice_assign_task.random_assignment(
                        self.svc,
                        library,
                        project_id,
                        {"chapters": chapter_ids, "scope": narrator_cfg["scope"]},
                    )
                    assigns = picked["preview"]["assignments"]
                    res = await self.svc.apply_chapter_voices(
                        project_id,
                        {"assignments": assigns},
                        library=library,
                        allow_auto=True,
                        include_detail=False,
                    )
                    applied_total += int(res["applied"])
                    skipped_all.extend(res["skipped"])
                else:
                    picked = voice_assign_task.random_narrator(
                        self.svc,
                        library,
                        project_id,
                        {"scope": narrator_cfg["scope"]},
                    )
                    assign = picked["assignment"]
                    res = await self.svc.apply_voices(
                        project_id,
                        {"overwrite": narrator_overwrite, "assignments": [assign]},
                        library=library,
                        allow_auto=True,
                        include_detail=False,
                    )
                    applied_total += int(res["applied"])
                    skipped_all.extend(res["skipped"])

        # 2. 角色音色（有对白时）
        if want_dialogue and speakers:
            roles_cfg = policy["roles"]
            roles_overwrite = bool(roles_cfg.get("overwrite")) and allow_destructive
            target_speakers = [
                str(item["speaker"])
                for item in speakers
                if roles_overwrite or not str(item.get("voice_id") or "").strip()
            ]
            if target_speakers and roles_cfg["strategy"] in ("random", "ai"):
                req_body: dict[str, Any] = {
                    "scope": roles_cfg["scope"],
                    "choices": roles_cfg["choices"],
                }
                if roles_overwrite:
                    req_body["speakers"] = target_speakers
                if roles_cfg["strategy"] == "random":
                    picked = voice_assign_task.random_assignment(
                        self.svc, library, project_id, req_body
                    )
                    assigns = list((picked.get("preview") or {}).get("assignments") or [])
                else:
                    ctx = assist_uc.AssistContext(
                        service=self.svc,
                        library=library,
                        settings=self.settings,
                        project_id=project_id,
                        body=req_body,
                    )
                    result = await assist_uc.run_task(voice_assign_task.VoiceAssignTask(), ctx)
                    assigns = list((result.get("preview") or {}).get("assignments") or [])
                    proposals_log = [
                        {
                            "speaker": str(item.get("speaker") or ""),
                            "engine": str(item.get("engine") or ""),
                            "voice_id": str(item.get("voice_id") or ""),
                            "voice_name": str(item.get("voice_name") or ""),
                            "mode": str(item.get("mode") or ""),
                            "reason": str(item.get("reason") or ""),
                        }
                        for item in assigns
                    ]
                if assigns:
                    res = await self.svc.apply_voices(
                        project_id,
                        {"overwrite": roles_overwrite, "assignments": assigns},
                        library=library,
                        allow_auto=True,
                        include_detail=False,
                    )
                    applied_total += int(res["applied"])
                    skipped_all.extend(res["skipped"])

        summary = {
            "applied": applied_total,
            "skipped": skipped_all,
            "proposals": proposals_log,
        }
        snapshot["voice_assignments"] = summary
        return summary

    async def _run(
        self,
        project_id: str,
        parent_job_id: str,
        policy: dict[str, Any],
        library: Any,
    ) -> None:
        with auto_context(project_id):
            await self._run_body(project_id, parent_job_id, policy, library)

    async def _run_body(
        self,
        project_id: str,
        parent_job_id: str,
        policy: dict[str, Any],
        library: Any,
    ) -> None:
        meta = self.store.project_meta(project_id) or {}
        kind = str(meta.get("kind") or "book")
        want_dialogue = bool(policy["dialogue"])
        allow_destructive = bool(policy["allow_destructive"])
        planned = self._planned_step_keys(project_id, policy, {})
        snapshot: dict[str, Any] = {
            "status": "running",
            "policy": policy,
            "steps": [],
            "blocked": None,
            "voice_assignments": {},
        }
        done_steps = 0

        def mark_step(key: str, status: str, message: str, **extra: Any) -> None:
            nonlocal done_steps
            done_steps += 1
            snapshot["steps"].append({"key": key, "status": status, "message": message, **extra})
            self._save_snapshot(
                parent_job_id,
                snapshot,
                done=done_steps,
                total=len(planned),
                message=message,
            )

        # ---- 1. 分章（仅书稿） ----
        if kind == "book":
            self._check_cancelled(parent_job_id, snapshot)
            snap = self._snapshot(project_id)
            chapters = snap["chapters"]
            target_pattern = str(policy["chapters"].get("pattern_key") or "").strip()
            current_pattern = str(snap["project"].get("pattern_key") or "").strip()
            if not chapters:
                self._save_snapshot(parent_job_id, snapshot, message="正在分章…")
                try:
                    await asyncio.to_thread(
                        self.svc.split_project, project_id, target_pattern
                    )
                except Exception as exc:  # noqa: BLE001
                    self._halt(
                        parent_job_id, snapshot, status="failed", step="chapters", reason=str(exc)
                    )
                mark_step("chapters", "done", "分章完成")
            elif target_pattern and target_pattern != current_pattern:
                if not allow_destructive:
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="blocked",
                        step="chapters",
                        code="auto_destructive",
                        reason="分章模式与当前项目不一致，重分章需要放行 allow_destructive。",
                        next_hint="开启 allow_destructive 后再次调用。",
                    )
                self._save_snapshot(parent_job_id, snapshot, message="正在重新分章…")
                try:
                    await asyncio.to_thread(
                        self.svc.split_project, project_id, target_pattern
                    )
                except Exception as exc:  # noqa: BLE001
                    self._halt(
                        parent_job_id, snapshot, status="failed", step="chapters", reason=str(exc)
                    )
                mark_step("chapters", "done", "重新分章完成")
            else:
                mark_step("chapters", "skipped", f"已有 {len(chapters)} 章，跳过分章")

        # ---- 2. 拆句（仅书稿） ----
        if kind == "book":
            self._check_cancelled(parent_job_id, snapshot)
            snap = self._snapshot(project_id)
            project = snap["project"]
            rows_total = sum(int(ch.get("rows") or 0) for ch in snap["chapters"])
            sent_card = snap["steps_by_key"]["sentences"]
            differs = self._split_differs(project, policy, want_dialogue=want_dialogue)
            if differs and rows_total > 0 and not allow_destructive:
                self._halt(
                    parent_job_id,
                    snapshot,
                    status="blocked",
                    step="sentences",
                    code="auto_destructive",
                    reason="拆句选项与当前项目不一致，重拆需要放行 allow_destructive。",
                    next_hint="开启 allow_destructive 后再次调用。",
                )
            need_split = differs or sent_card["state"] != "done"
            if need_split:
                self._save_snapshot(parent_job_id, snapshot, message="正在拆句…")
                try:
                    if differs or rows_total == 0:
                        await asyncio.to_thread(
                            self.svc.save_split_options,
                            project_id,
                            {
                                "mode": policy["split"]["mode"],
                                "dialogue": want_dialogue,
                                "quote": policy["split"]["quote"],
                                "max_chars": policy["split"]["max_chars"],
                            },
                        )
                    scope = "all" if (differs and rows_total > 0) else "pending"
                    await asyncio.to_thread(self.svc.split_sentences, project_id, scope)
                except Exception as exc:  # noqa: BLE001
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="failed",
                        step="sentences",
                        reason=str(exc),
                    )
                mark_step("sentences", "done", "拆句完成")
            else:
                mark_step("sentences", "skipped", f"已有 {rows_total} 行，跳过拆句")

        # ---- 3. 分析（仅需要对话时） ----
        if want_dialogue:
            self._check_cancelled(parent_job_id, snapshot)
            snap = self._snapshot(project_id)
            analysis_card = snap["steps_by_key"]["analysis"]
            if analysis_card["state"] in ("done", "na"):
                mark_step("analysis", "skipped", analysis_card["detail"] or "无需分析")
            else:
                if not analysis_card["runnable"]:
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="blocked",
                        step="analysis",
                        reason=str(analysis_card.get("reason") or "分析步骤不可运行。"),
                    )
                self._save_snapshot(parent_job_id, snapshot, message="正在分析对白说话人与情绪…")
                try:
                    child = self.svc.start_analysis(project_id, parent_id=parent_job_id)
                except Exception as exc:  # noqa: BLE001
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="failed",
                        step="analysis",
                        reason=str(exc),
                    )
                ended = await self._wait_child(parent_job_id, child["id"])
                self._check_cancelled(parent_job_id, snapshot)
                if ended.get("state") == "cancelled":
                    snapshot["status"] = "cancelled"
                    self._save_snapshot(parent_job_id, snapshot, message="一键执行已取消。")
                    raise asyncio.CancelledError
                if ended.get("state") != "done":
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="failed",
                        step="analysis",
                        reason=str(ended.get("message") or "对白分析失败。"),
                    )
                after_snap = self._snapshot(project_id)
                after_card = after_snap["steps_by_key"]["analysis"]
                if after_card["state"] not in ("done", "na"):
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="blocked",
                        step="analysis",
                        reason=f"分析完成后仍有未标注对白：{after_card['detail']}。",
                        next_hint="人工核对或再次执行分析补齐剩余对白行。",
                    )
                mark_step("analysis", "done", after_card["detail"] or "对白分析完成")

        # ---- 4. 音色分配 ----
        self._check_cancelled(parent_job_id, snapshot)
        self._save_snapshot(parent_job_id, snapshot, message="正在核对并补齐音色…")
        try:
            voice_res = await self._apply_policy_voices(project_id, policy, library, snapshot)
        except Exception as exc:  # noqa: BLE001
            self._halt(
                parent_job_id,
                snapshot,
                status="blocked",
                step="voices",
                reason=f"音色分配失败：{exc}",
                next_hint="检查音色范围、引擎就绪状态或切换分配策略后重试。",
            )
        # 复核是否还缺音色（与 steps.py 同一口径）
        after_voices = self._snapshot(project_id)
        audio_card_check = after_voices["steps_by_key"]["audio"]
        if not audio_card_check["runnable"] and "没有分配音色" in str(
            audio_card_check.get("reason") or ""
        ):
            self._halt(
                parent_job_id,
                snapshot,
                status="blocked",
                step="voices",
                reason=str(audio_card_check["reason"]),
                next_hint="补齐缺失的角色或旁白音色后再次一键继续。",
            )
        if voice_res["applied"]:
            mark_step(
                "voices",
                "done",
                f"已应用 {voice_res['applied']} 项音色分配",
                applied=voice_res["applied"],
                skipped=voice_res["skipped"],
            )
        else:
            mark_step("voices", "skipped", "音色已齐全，无需补齐", applied=0, skipped=[])

        # ---- 5. 逐行音频合成 ----
        self._check_cancelled(parent_job_id, snapshot)
        await asyncio.to_thread(self.svc._refresh_design_revisions, project_id)
        await asyncio.to_thread(self.svc._settle_stale, project_id)
        snap = self._snapshot(project_id)
        audio_card = snap["steps_by_key"]["audio"]
        if audio_card["state"] == "done":
            mark_step("audio", "skipped", audio_card["detail"] or "逐行音频已齐全")
        else:
            if not audio_card["runnable"]:
                self._halt(
                    parent_job_id,
                    snapshot,
                    status="blocked",
                    step="audio",
                    reason=str(audio_card.get("reason") or "音频生成步骤不可运行。"),
                )
            self._save_snapshot(parent_job_id, snapshot, message="正在准备并生成逐行音频…")
            try:
                audio_plan = await asyncio.to_thread(self.svc.prepare_audio, project_id)
                child = self.svc.start_audio_planned(
                    project_id, library, audio_plan, parent_id=parent_job_id
                )
            except Exception as exc:  # noqa: BLE001
                self._halt(
                    parent_job_id, snapshot, status="failed", step="audio", reason=str(exc)
                )
            ended = await self._wait_child(parent_job_id, child["id"])
            self._check_cancelled(parent_job_id, snapshot)
            if ended.get("state") == "cancelled":
                snapshot["status"] = "cancelled"
                self._save_snapshot(parent_job_id, snapshot, message="一键执行已取消。")
                raise asyncio.CancelledError
            if ended.get("state") != "done":
                self._halt(
                    parent_job_id,
                    snapshot,
                    status="failed",
                    step="audio",
                    reason=str(ended.get("message") or "逐行音频生成失败。"),
                )
            # 关键：引擎停机 / 单行失败 / 停用引擎跳过时子任务仍落 done，须重算步骤状态判定！
            after_audio = self._snapshot(project_id)
            after_audio_card = after_audio["steps_by_key"]["audio"]
            if after_audio_card["state"] != "done":
                detail_msg = str(ended.get("message") or "").strip()
                reason = detail_msg or f"音频生成未全部完成：{after_audio_card['detail']}。"
                self._halt(
                    parent_job_id,
                    snapshot,
                    status="blocked",
                    step="audio",
                    reason=reason,
                    next_hint="恢复引擎或处理失败行后再次一键继续。",
                )
            mark_step("audio", "done", after_audio_card["detail"] or "逐行音频生成完成")

        # ---- 6. 预检（按 qc.strategy） ----
        qc_strategy = policy["qc"]["strategy"]
        if qc_strategy != "off":
            self._check_cancelled(parent_job_id, snapshot)
            snap = self._snapshot(project_id)
            qc_card = snap["steps_by_key"]["qc"]
            if qc_card["counts"].get("pending", 0) > 0:
                if not qc_card["runnable"]:
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="blocked",
                        step="qc",
                        reason=str(qc_card.get("reason") or "预检步骤不可运行。"),
                    )
                self._save_snapshot(parent_job_id, snapshot, message="正在执行音频预检…")
                try:
                    child = self.svc.qc.start(project_id, parent_id=parent_job_id)
                except Exception as exc:  # noqa: BLE001
                    self._halt(
                        parent_job_id, snapshot, status="failed", step="qc", reason=str(exc)
                    )
                ended = await self._wait_child(parent_job_id, child["id"])
                self._check_cancelled(parent_job_id, snapshot)
                if ended.get("state") == "cancelled":
                    snapshot["status"] = "cancelled"
                    self._save_snapshot(parent_job_id, snapshot, message="一键执行已取消。")
                    raise asyncio.CancelledError
                if ended.get("state") != "done":
                    self._halt(
                        parent_job_id,
                        snapshot,
                        status="failed",
                        step="qc",
                        reason=str(ended.get("message") or "预检任务失败。"),
                    )
            after_qc = self._snapshot(project_id)
            after_qc_card = after_qc["steps_by_key"]["qc"]
            suspect = int(after_qc_card["counts"].get("suspect") or 0)
            if qc_strategy == "block" and suspect > 0:
                self._halt(
                    parent_job_id,
                    snapshot,
                    status="blocked",
                    step="qc",
                    reason=f"预检发现 {suspect} 行疑似问题，已按方针阻断合并。",
                    next_hint="核对疑似行或调整预检策略后再次一键继续。",
                )
            mark_step("qc", "done", after_qc_card["detail"] or "预检完成")

        # ---- 7. 合并 ----
        self._check_cancelled(parent_job_id, snapshot)
        snap = self._snapshot(project_id)
        merge_card = snap["steps_by_key"]["merge"]
        force_merge = bool(policy["merge"]["force"])
        if merge_card["state"] == "done" and not force_merge:
            mark_step("merge", "skipped", merge_card["detail"] or "章节成品已是最新")
        else:
            if not merge_card["runnable"]:
                self._halt(
                    parent_job_id,
                    snapshot,
                    status="blocked",
                    step="merge",
                    reason=str(merge_card.get("reason") or "合并步骤不可运行。"),
                )
            self._save_snapshot(parent_job_id, snapshot, message="正在合并章节成品…")
            try:
                merge_res = await asyncio.to_thread(
                    self.svc.merge_all, project_id, force_merge
                )
            except Exception as exc:  # noqa: BLE001
                if self.store.job_cancelled(parent_job_id):
                    snapshot["status"] = "cancelled"
                    self._save_snapshot(parent_job_id, snapshot, message="一键执行已取消。")
                    raise asyncio.CancelledError from None
                self._halt(
                    parent_job_id, snapshot, status="failed", step="merge", reason=str(exc)
                )
            self._check_cancelled(parent_job_id, snapshot)
            mark_step(
                "merge",
                "done",
                f"合并完成：{merge_res.get('done', 0)}/{merge_res.get('total', 0)} 章",
            )

        snapshot["status"] = "done"
        self._save_snapshot(
            parent_job_id,
            snapshot,
            done=len(planned),
            total=len(planned),
            message="整本一键执行已完成。",
        )
        CHANNEL.info(
            "有声书一键执行完成",
            source="audiobook",
            project=project_id,
        )
