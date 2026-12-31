"""按章执行：本章合成预检与「一键生成本章成品」父任务编排。

只串三个既有环节：补未标注对白（``analysis``，``pending_only=True``）→ 本章待生成语音
（``audio``，按指纹跳过最新行）→ 合并本章成品（``merge``，按签名跳过一致成品）。
步骤真值仍在行状态、音频指纹与合并签名里：中途因缺音色、失败行或人工取消停下后，
用户处理完再点一次，会自动跳过已完成的部分从断点继续。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from typing import TYPE_CHECKING, Any

from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.analyze_stage import AnalyzeStage
from app.producers.builtin.audiobook.audio_stage import AudioPlan
from app.producers.builtin.audiobook.auto_stage import auto_context
from app.producers.builtin.audiobook.rules import DIALOGUE

if TYPE_CHECKING:
    from app.producers.builtin.audiobook.pipeline import AudiobookService

__all__ = ["CHAPTER_JOB_KIND", "ChapterStage"]

#: 章节一键流水线父任务的 job.kind；非 ``auto``，不占用书级方针、幂等与 auto_job 通道。
CHAPTER_JOB_KIND = "chapter_auto"

#: 父任务总步数（分析 → 合成 → 合并）。
_TOTAL_STEPS = 3


def _voice_gate_reason(plan: AudioPlan) -> str:
    """本章计划里挡住合成的问题（缺音色 / 引擎停用）：有才合成，没才放行。"""
    parts: list[str] = []
    if plan.unassigned:
        names = "、".join(list(plan.unassigned)[:3]) + (" 等" if len(plan.unassigned) > 3 else "")
        parts.append(f"{sum(plan.unassigned.values())} 行没有分配音色（{names}），请先分配音色")
    if plan.disabled:
        names = "、".join(list(plan.disabled)[:3]) + (" 等" if len(plan.disabled) > 3 else "")
        parts.append(
            f"{sum(plan.disabled.values())} 行所属引擎已停用（{names}），请在「引擎」页启用后再合成"
        )
    return "；".join(parts)


class ChapterStage:
    """按章动作与单章流水线；门面（``AudiobookService``）持有实例并做少量闸门挂钩。"""

    def __init__(self, service: AudiobookService) -> None:
        self.svc = service

    @property
    def store(self) -> Any:
        return self.svc.store

    def active_job(
        self, project_id: str, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        rows = self.store._query(
            "SELECT * FROM jobs WHERE project_id = ? AND kind = ?"
            " AND state IN ('running', 'cancelling') ORDER BY rowid DESC LIMIT 1",
            (project_id, CHAPTER_JOB_KIND),
            conn,
        )
        return dict(rows[0]) if rows else None

    # ---- 单步动作 -----------------------------------------------------------

    async def start_audio(
        self, project_id: str, chapter_id: str, library: Any
    ) -> dict[str, Any]:
        """本章合成（补未完成行）：缺音色或引擎停用时直接报错拦下，不悄悄漏行。"""
        chapter = self.store.chapter(project_id, chapter_id)
        if not chapter:
            raise ProducerError("章节不存在。")
        plan = await asyncio.to_thread(self.svc.prepare_audio, project_id, chapter_id)
        reason = _voice_gate_reason(plan)
        if reason:
            raise ProducerError(f"本章暂时不能合成：{reason}。")
        return self.svc.start_audio_planned(project_id, library, plan)

    # ---- 一键流水线入口 -----------------------------------------------------

    def start_auto(self, project_id: str, chapter_id: str, library: Any) -> dict[str, Any]:
        """启动单章「分析未标注 → 补全语音 → 合并成品」父任务（异步后台推进）。

        音色检查放在分析之后：新认出来的角色若没分配音色，停在合成前并把名字报给用户。
        """
        if not self.store.project_meta(project_id):
            raise ProducerError("项目不存在。")
        chapter = self.store.chapter(project_id, chapter_id)
        if not chapter:
            raise ProducerError("章节不存在。")
        self.svc._ensure_idle(project_id)
        if self.svc.output.in_progress(project_id):
            raise ProducerError("这个项目正在合并，等当前合并结束再试。")
        if not self.store.rows(chapter_id):
            raise ProducerError("本章还没有行：先拆句。")

        snapshot: dict[str, Any] = {
            "status": "running",
            "chapter_id": chapter_id,
            "chapter_title": str(chapter.get("title") or ""),
            "steps": [],
            "blocked": None,
        }
        job = self.svc._start_job(
            project_id,
            CHAPTER_JOB_KIND,
            _TOTAL_STEPS,
            lambda job_id: self._run(project_id, job_id, chapter_id, library),
            exclusive=False,
            plan=json.dumps(snapshot, ensure_ascii=False),
        )
        return self._job_view(job)

    @staticmethod
    def _job_view(job: dict[str, Any]) -> dict[str, Any]:
        out = dict(job)
        raw = out.get("plan")
        if isinstance(raw, str) and raw.strip():
            try:
                out["plan"] = json.loads(raw)
            except ValueError:
                pass
        return out

    # ---- 编排执行器 -----------------------------------------------------------

    def _save(
        self,
        job_id: str,
        snapshot: dict[str, Any],
        *,
        done: int | None = None,
        message: str | None = None,
    ) -> None:
        self.store.update_job(
            job_id,
            done=done,
            message=message,
            plan=json.dumps(snapshot, ensure_ascii=False),
        )

    def _check_cancelled(
        self, job_id: str, snapshot: dict[str, Any], done: int
    ) -> None:
        if self.store.job_cancelled(job_id):
            snapshot["status"] = "cancelled"
            message = "已停止：已完成的步骤和行会保留，处理后再次点击即可继续。"
            self._save(job_id, snapshot, done=done, message=message)
            raise asyncio.CancelledError

    def _halt(
        self,
        job_id: str,
        snapshot: dict[str, Any],
        *,
        done: int,
        step: str,
        reason: str,
    ) -> None:
        snapshot["status"] = "blocked"
        snapshot["blocked"] = {"step": step, "reason": reason}
        snapshot["steps"].append({"key": step, "status": "blocked", "message": reason})
        self._save(job_id, snapshot, done=done, message=reason)
        raise ProducerError(reason)

    def _mark_step(
        self,
        job_id: str,
        snapshot: dict[str, Any],
        *,
        done: int,
        key: str,
        status: str,
        message: str,
        next_message: str,
    ) -> None:
        snapshot["steps"].append({"key": key, "status": status, "message": message})
        self._save(job_id, snapshot, done=done, message=next_message)

    def _ensure_child_ok(
        self,
        parent_job_id: str,
        ended: dict[str, Any],
        *,
        snapshot: dict[str, Any],
        done: int,
        step: str,
        label: str,
    ) -> None:
        if ended.get("state") == "cancelled":
            self._check_cancelled(parent_job_id, snapshot, done)
            snapshot["status"] = "cancelled"
            self._save(parent_job_id, snapshot, done=done, message=f"{label}已停止，进度保留。")
            raise asyncio.CancelledError
        if ended.get("state") != "done":
            reason = str(ended.get("message") or f"{label}失败。")
            self._halt(
                parent_job_id, snapshot, done=done, step=step, reason=f"{label}失败：{reason}"
            )

    async def _run(
        self, project_id: str, parent_job_id: str, chapter_id: str, library: Any
    ) -> None:
        with auto_context(project_id):
            await self._run_body(project_id, parent_job_id, chapter_id, library)

    async def _run_body(
        self, project_id: str, parent_job_id: str, chapter_id: str, library: Any
    ) -> None:
        chapter = self.store.chapter(project_id, chapter_id) or {}
        title = str(chapter.get("title") or "本章")
        snapshot: dict[str, Any] = {
            "status": "running",
            "chapter_id": chapter_id,
            "chapter_title": title,
            "steps": [],
            "blocked": None,
        }
        done = 0

        # ---- 1. 只补本章未标注对白 ----
        self._check_cancelled(parent_job_id, snapshot, done)
        pending = [
            row
            for row in self.store.rows(chapter_id)
            if AnalyzeStage.needs_analysis(row) and AnalyzeStage.is_pending(row)
        ]
        if pending:
            self._save(parent_job_id, snapshot, done=done, message="正在分析本章未标注对白…")
            try:
                child = self.svc.start_analysis(
                    project_id,
                    chapter_id=chapter_id,
                    pending_only=True,
                    parent_id=parent_job_id,
                )
            except Exception as exc:  # noqa: BLE001
                self._halt(
                    parent_job_id,
                    snapshot,
                    done=done,
                    step="analysis",
                    reason=f"本章对白分析启动失败：{exc}",
                )
            ended = await self.svc.auto._wait_child(parent_job_id, child["id"])
            self._ensure_child_ok(
                parent_job_id,
                ended,
                snapshot=snapshot,
                done=done,
                step="analysis",
                label="本章对白分析",
            )
            unlabeled = [
                row
                for row in self.store.rows(chapter_id)
                if str(row["speaker"] or "").strip() == DIALOGUE
            ]
            if unlabeled:
                self._halt(
                    parent_job_id,
                    snapshot,
                    done=done,
                    step="analysis",
                    reason=(
                        f"本章还有 {len(unlabeled)} 行对白未确认说话人，已停止在合成前。"
                        "请手动指定这几行的角色后再次点击「一键生成本章成品」。"
                    ),
                )
            done += 1
            self._mark_step(
                parent_job_id,
                snapshot,
                done=done,
                key="analysis",
                status="done",
                message="本章对白已补标",
                next_message="正在准备本章合成…",
            )
        else:
            done += 1
            self._mark_step(
                parent_job_id,
                snapshot,
                done=done,
                key="analysis",
                status="skipped",
                message="无待标注对白，跳过分析",
                next_message="正在准备本章合成…",
            )

        # ---- 2. 本章语音合成（合成前卡音色 / 引擎，合成后卡完整性）----
        self._check_cancelled(parent_job_id, snapshot, done)
        try:
            plan = await asyncio.to_thread(self.svc.prepare_audio, project_id, chapter_id)
        except Exception as exc:  # noqa: BLE001
            if self.store.job_cancelled(parent_job_id):
                self._check_cancelled(parent_job_id, snapshot, done)
            self._halt(
                parent_job_id,
                snapshot,
                done=done,
                step="audio",
                reason=f"本章合成计划准备失败：{exc}",
            )
        gate_reason = _voice_gate_reason(plan)
        if gate_reason:
            self._halt(
                parent_job_id,
                snapshot,
                done=done,
                step="audio",
                reason=(
                    f"{gate_reason}。处理后再次点击「一键生成本章成品」即可继续，"
                    "已生成的行不会重做。"
                ),
            )

        if plan.tasks:
            self._save(
                parent_job_id,
                snapshot,
                done=done,
                message=f"正在合成本章语音（0/{len(plan.tasks)}）…",
            )
            try:
                child = self.svc.start_audio_planned(
                    project_id, library, plan, parent_id=parent_job_id
                )
            except Exception as exc:  # noqa: BLE001
                self._halt(
                    parent_job_id,
                    snapshot,
                    done=done,
                    step="audio",
                    reason=f"本章语音合成启动失败：{exc}",
                )
            ended = await self.svc.auto._wait_child(parent_job_id, child["id"])
            self._ensure_child_ok(
                parent_job_id,
                ended,
                snapshot=snapshot,
                done=done,
                step="audio",
                label="本章语音合成",
            )

        missing = [
            row
            for row in self.store.rows(chapter_id)
            if not row["audio"] or row["status"] in ("failed", "stale")
        ]
        if missing:
            self._halt(
                parent_job_id,
                snapshot,
                done=done,
                step="audio",
                reason=(
                    f"本章还有 {len(missing)} 行没有可用音频（合成失败或未完成），未进入合并。"
                    "处理失败行后再次点击「一键生成本章成品」即可只补剩余行。"
                ),
            )
        done += 1
        self._mark_step(
            parent_job_id,
            snapshot,
            done=done,
            key="audio",
            status="done",
            message="本章语音已齐全",
            next_message="正在合并本章成品…",
        )

        # ---- 3. 合并本章成品（签名命中自动跳过）----
        self._check_cancelled(parent_job_id, snapshot, done)
        self._save(parent_job_id, snapshot, done=done, message="正在合并本章成品…")
        try:
            merged = await asyncio.to_thread(self.svc.merge, project_id, chapter_id, False)
        except Exception as exc:  # noqa: BLE001
            if self.store.job_cancelled(parent_job_id):
                self._check_cancelled(parent_job_id, snapshot, done)
            self._halt(
                parent_job_id,
                snapshot,
                done=done,
                step="merge",
                reason=f"本章合并失败：{exc}",
            )
        self._check_cancelled(parent_job_id, snapshot, done)
        done += 1
        final_message = (
            f"「{title}」成品已是最新，无需重复合并。"
            if merged.get("skipped")
            else f"「{title}」成品已生成并合并完成。"
        )
        self._mark_step(
            parent_job_id,
            snapshot,
            done=done,
            key="merge",
            status="done",
            message=final_message,
            next_message=final_message,
        )
        snapshot["status"] = "done"
        self._save(parent_job_id, snapshot, done=done, message=final_message)
        CHANNEL.info(
            f"本章一键完成：{title}",
            source="audiobook",
            project=project_id,
        )
