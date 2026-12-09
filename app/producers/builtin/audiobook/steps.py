"""步骤契约：静态描述（插件下发一次）与动态状态（项目详情逐次下发）。

三层分工：

- **静态**（:func:`static_steps`）：这一步是什么、依赖谁、能不能自动跑、动哪个入口；
- **动态**（:func:`project_steps`）：现在什么状况、能不能点、为什么不能点；
- **编排**（同一个返回里的 ``auto``）：下一个该做什么、卡在哪——为「一键继续」预留。

状态词表与判据只在这里生成。前端只渲染，不写条件；界面上的步骤名与图标仍由
前端 ``STEP_META`` 提供（那是界面资源，不是契约）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.producers.builtin.audiobook.rules import NARRATOR
from app.producers.builtin.audiobook.signature import (
    audio_digest,
    audio_item,
    merge_parts,
    merge_settings,
)

__all__ = [
    "STAGE_LABELS",
    "merge_state_of",
    "project_steps",
    "static_steps",
]

#: 状态词表（后端唯一来源）。``na`` = 这一步对当前内容不适用，不算未完成。
STATE_TEXTS: dict[str, str] = {
    "todo": "未开始",
    "partial": "部分完成",
    "done": "已完成",
    "outdated": "可重新生成",
    "blocked": "不可用",
    "na": "无需",
}

#: 合并步的过期说法与其它步不同：它重做的是成品，不是"生成"。
MERGE_OUTDATED_TEXT = "可重新合并"

#: 章阶段 → 显示名。详情直接下发 ``stage_label``，前端不再维护一份。
STAGE_LABELS: dict[str, str] = {
    "chapters": "分章",
    "sentences": "拆句",
    "analysis": "分析",
    "audio": "生成",
    "merged": "已合并",
}

#: 静态契约：依赖、可否自动执行、是否破坏性、动作入口与作用单位。
_STEP_SPECS: dict[str, dict[str, Any]] = {
    "chapters": {
        "unit": "project",
        "depends_on": [],
        "auto": False,
        "destructive": True,
        "run": {
            "method": "POST",
            "path": "/projects/{project_id}/split",
            "kind": "sync",
            "exclusive": False,
        },
    },
    "sentences": {
        "unit": "chapter",
        "depends_on": ["chapters"],
        "auto": False,
        "destructive": True,
        "run": {
            "method": "POST",
            "path": "/projects/{project_id}/steps/sentences",
            "kind": "sync",
            "exclusive": False,
        },
    },
    "analysis": {
        "unit": "row",
        "depends_on": ["sentences"],
        "auto": True,
        "destructive": False,
        "run": {
            "method": "POST",
            "path": "/projects/{project_id}/steps/analysis",
            "kind": "job",
            "exclusive": True,
        },
    },
    "audio": {
        "unit": "row",
        "depends_on": ["analysis"],
        "auto": True,
        "destructive": False,
        "run": {
            "method": "POST",
            "path": "/projects/{project_id}/steps/audio",
            "kind": "job",
            "exclusive": True,
        },
    },
    "qc": {
        "unit": "row",
        "depends_on": ["audio"],
        "auto": True,
        "destructive": False,
        "run": {
            "method": "POST",
            "path": "/projects/{project_id}/steps/qc",
            "kind": "job",
            "exclusive": False,
        },
    },
    "merge": {
        "unit": "chapter",
        "depends_on": ["audio"],
        "auto": True,
        "destructive": False,
        "run": {
            "method": "POST",
            "path": "/projects/{project_id}/steps/merge",
            "kind": "sync",
            "exclusive": True,
        },
    },
}


def static_steps(steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """给插件声明的步骤补上静态契约字段（不改宿主 ``ProducerStep``）。"""
    result: list[dict[str, Any]] = []
    for step in steps:
        item = dict(step)
        item.update(_STEP_SPECS.get(str(item.get("key")), {}))
        item.setdefault("unit", "project")
        item.setdefault("depends_on", [])
        item.setdefault("auto", False)
        item.setdefault("destructive", False)
        item.setdefault("run", {})
        item.setdefault("hidden", False)
        result.append(item)
    return result


def merge_state_of(
    chapter: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    settings: Any,
    kind: str,
    plan_rows: Mapping[str, Any] | None = None,
) -> str:
    """一章的合并状态：``none`` / ``todo`` / ``done`` / ``outdated``。

    零磁盘 IO：用入库的 ``rows.audio_sig`` 代替实测 stat。

    两条前置判据先于签名：
    - 章里还有没生成的行 → 成品即使存在也只含一部分文本，按需重做（``outdated``）；
    - 没有签名（本功能上线前合的）→ 无法证明过期，按 ``done`` 看待。不能反过来
      用"没有签名"推断"要重做"，否则老项目一升级就整本标红。
    """
    rows_total = int(chapter.get("rows") or 0)
    done = int(chapter.get("done") or 0)
    if done <= 0:
        return "none"
    merged_now = str(chapter.get("stage") or "") == "merged" and bool(
        str(chapter.get("audio") or "")
    )
    if done < rows_total:
        return "outdated" if merged_now else "todo"
    if not merged_now:
        return "todo"
    stored = merge_parts(str(chapter.get("merge_sig") or ""))
    if not stored:
        return "done"
    subtitle = kind == "subtitle"
    items = []
    for row in rows:
        if not row.get("audio") or str(row.get("status") or "") == "failed":
            continue
        entry = (plan_rows or {}).get(str(row["id"])) or {}
        items.append(
            audio_item(
                row,
                str(row.get("audio_sig") or ""),
                gain_db=entry.get("gain_db", 0.0),
                file=str(entry.get("file") or ""),
                subtitle=subtitle,
            )
        )
    snapshot = merge_settings(settings, kind=kind, ordinal=int(chapter.get("ordinal") or 0))
    if stored.get("settings") != snapshot or stored.get("audio") != audio_digest(items):
        return "outdated"
    return "done"


def _missing_voices(
    rows: Sequence[Mapping[str, Any]],
    voices: Mapping[str, Any],
    chapter_voices: Mapping[str, Any],
) -> int:
    """没有音色的行数：与 ``AudiobookService.mapping_for`` 同一条取法。"""
    missing = 0
    for row in rows:
        chapter_voice = chapter_voices.get(str(row.get("chapter_id") or ""))
        if chapter_voice and chapter_voice.get("voice_id"):
            continue
        mapping = voices.get(str(row.get("speaker") or NARRATOR))
        if not mapping or not mapping.get("voice_id"):
            missing += 1
    return missing


def project_steps(
    *,
    kind: str,
    source_chars: int,
    chapters: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    settings: Any,
    voices: Mapping[str, Any],
    chapter_voices: Mapping[str, Any],
    running: str = "",
    merge_running: bool = False,
    analysis_ready: bool = True,
    analysis_note: str = "",
    asr_reason: str = "",
    engines_ready: bool = True,
) -> dict[str, Any]:
    """一次算齐 ``steps`` / ``issues`` / ``auto``；判据只在这一处。

    ``running`` 是当前独占任务的 ``kind``（analysis / audio / qc）；合并是同步
    请求，由 ``merge_running`` 单独给。
    """
    total_chapters = len(chapters)
    rows_total = sum(int(item.get("rows") or 0) for item in chapters)
    done = sum(int(item.get("done") or 0) for item in chapters)
    analyzed = sum(int(item.get("analyzed") or 0) for item in chapters)
    dialogue = sum(int(item.get("dialogue") or 0) for item in chapters)
    unlabeled = sum(int(item.get("unlabeled") or 0) for item in chapters)
    failed = sum(int(item.get("failed") or 0) for item in chapters)
    pending = sum(int(item.get("pending") or 0) for item in chapters)
    stale = sum(int(item.get("stale") or 0) for item in chapters)
    suspect = sum(int(item.get("suspect") or 0) for item in chapters)
    broken = sum(int(item.get("broken") or 0) for item in chapters)
    checked = sum(int(item.get("checked") or 0) for item in chapters)
    chapters_with_rows = sum(1 for item in chapters if int(item.get("rows") or 0) > 0)
    missing_voices = _missing_voices(rows, voices, chapter_voices)
    # 可合并的章 = 行都生成齐的章。只生了几行的章并进来，成品会缺整段文本，
    # 所以「有音频」不等于「可合并」。
    ready = [
        item
        for item in chapters
        if int(item.get("rows") or 0) > 0
        and int(item.get("done") or 0) >= int(item.get("rows") or 0)
    ]
    mergeable = len(ready)
    incomplete = sum(
        1
        for item in chapters
        if int(item.get("rows") or 0) > 0
        and int(item.get("done") or 0) < int(item.get("rows") or 0)
    )
    merged_done = sum(1 for item in ready if item.get("merge_state") == "done")
    outdated = sum(1 for item in ready if item.get("merge_state") == "outdated")
    ready_suspect = sum(int(item.get("suspect") or 0) for item in ready)
    use_acoustic = bool(getattr(settings, "qc_acoustic", True))
    use_asr = bool(getattr(settings, "qc_asr", True))
    block_merge = bool(getattr(settings, "qc_block_merge", False))

    def card(
        key: str,
        state: str,
        detail: str,
        counts: dict[str, Any],
        *,
        runnable: bool,
        reason: str = "",
        running_now: bool = False,
    ) -> dict[str, Any]:
        text = STATE_TEXTS[state]
        if key == "merge" and state == "outdated":
            text = MERGE_OUTDATED_TEXT
        elif key == "analysis" and state == "na":
            text = "无需分析"
        spec = _STEP_SPECS.get(key, {})
        return {
            "key": key,
            "state": state,
            "text": text,
            "detail": detail,
            "counts": counts,
            "running": running_now,
            "runnable": runnable,
            "reason": "" if runnable else reason,
            "auto": bool(spec.get("auto", False)),
            "hidden": kind == "subtitle" and key in ("chapters", "sentences"),
        }

    # ---- 分章 ----
    if source_chars <= 0:
        chapters_state, chapters_detail = "blocked", "没有原文"
    elif total_chapters <= 0:
        chapters_state, chapters_detail = "todo", f"原文 {source_chars} 字，还没分章"
    else:
        chapters_state, chapters_detail = "done", f"{total_chapters} 章"
    chapter_card = card(
        "chapters",
        chapters_state,
        chapters_detail,
        {"total": 1, "done": 1 if total_chapters else 0},
        runnable=source_chars > 0,
        reason="原文为空：先导入书稿。",
    )

    # ---- 拆句 ----
    if total_chapters <= 0:
        sentences_state, sentences_detail = "blocked", "还没有章节"
    elif rows_total <= 0:
        sentences_state, sentences_detail = "todo", "还没有拆句"
    elif chapters_with_rows >= total_chapters:
        sentences_state = "done"
        sentences_detail = f"{total_chapters} 章 · {rows_total} 行"
    else:
        sentences_state = "partial"
        sentences_detail = f"{chapters_with_rows}/{total_chapters} 章 · {rows_total} 行"
    sentences_card = card(
        "sentences",
        sentences_state,
        sentences_detail,
        {"total": total_chapters, "done": chapters_with_rows, "rows": rows_total},
        runnable=total_chapters > 0,
        reason="还没有章节：先分章。",
    )

    # ---- 分析 ----
    if rows_total <= 0:
        analysis_state, analysis_detail = "blocked", "还没有行"
    elif dialogue <= 0:
        # 全书没有对白行：这一步没有对象，不是「缺前置」。状态词已说明「无需分析」。
        analysis_state, analysis_detail = "na", "没有对白行"
    elif unlabeled <= 0:
        analysis_state, analysis_detail = "done", f"对白 {dialogue} 行 · 已全部标注"
    else:
        # 一行都没认出来是「未开始」，不是「部分完成」。
        analysis_state = "partial" if unlabeled < dialogue else "todo"
        analysis_detail = f"对白 {dialogue} 行 · 待认人 {unlabeled} 行"
    if rows_total <= 0:
        analysis_runnable, analysis_reason = False, "还没有行：先拆句。"
    elif dialogue <= 0:
        analysis_runnable, analysis_reason = False, "没有对白行：无需分析。"
    elif not analysis_ready:
        analysis_runnable, analysis_reason = False, analysis_note or "分析通道未就绪。"
    else:
        analysis_runnable, analysis_reason = True, ""
    analysis_card = card(
        "analysis",
        analysis_state,
        analysis_detail,
        {
            "total": dialogue,
            "done": max(0, dialogue - unlabeled),
            "pending": unlabeled,
            "analyzed": analyzed,
        },
        runnable=analysis_runnable,
        reason=analysis_reason,
        running_now=running == "analysis",
    )

    # ---- 生成 ----
    if rows_total <= 0:
        audio_state, audio_detail = "blocked", "还没有行"
    elif done >= rows_total:
        audio_state, audio_detail = "done", f"{done}/{rows_total} 行已生成"
    elif done <= 0 and not failed:
        audio_state, audio_detail = "todo", f"0/{rows_total} 行已生成"
    else:
        audio_state = "partial"
        audio_detail = f"{done}/{rows_total} 行已生成"
        if failed:
            audio_detail += f" · {failed} 行失败"
    if rows_total <= 0:
        audio_runnable, audio_reason = False, "还没有行：先拆句。"
    elif missing_voices:
        audio_runnable = False
        audio_reason = f"{missing_voices} 行没有分配音色：先在「音色管理」里指定。"
    elif not engines_ready:
        audio_runnable, audio_reason = False, "没有已启用的合成引擎：先到「引擎」页启用。"
    else:
        audio_runnable, audio_reason = True, ""
    audio_card = card(
        "audio",
        audio_state,
        audio_detail,
        {
            "total": rows_total,
            "done": done,
            "pending": pending,
            "failed": failed,
            "stale": stale,
        },
        runnable=audio_runnable,
        reason=audio_reason,
        running_now=running == "audio",
    )

    # ---- 预检 ----
    if done <= 0:
        qc_state, qc_detail = "blocked", "还没有逐行音频"
    elif checked <= 0:
        qc_state, qc_detail = "todo", f"待检 {done} 行"
    elif checked < done:
        qc_state = "partial"
        qc_detail = f"已检 {checked}/{done} 行"
    elif suspect:
        qc_state = "partial"
        qc_detail = f"已检 {checked}/{done} 行 · 疑似 {suspect} 行"
    else:
        qc_state, qc_detail = "done", f"已检 {checked}/{done} 行 · 无异常"
    if done <= 0:
        qc_runnable, qc_reason = False, "还没有逐行音频：先生成音频。"
    elif not use_acoustic and not use_asr:
        qc_runnable, qc_reason = False, "未启用任何检查步骤：在预检设置里勾选一项。"
    elif use_asr and not use_acoustic and asr_reason:
        qc_runnable, qc_reason = False, asr_reason
    else:
        qc_runnable, qc_reason = True, ""
    qc_card = card(
        "qc",
        qc_state,
        qc_detail,
        {
            "total": done,
            "done": checked,
            "pending": max(0, done - checked),
            "suspect": suspect,
        },
        runnable=qc_runnable,
        reason=qc_reason,
        running_now=running == "qc",
    )

    # ---- 合并 ----
    if rows_total <= 0:
        merge_state, merge_detail = "blocked", "还没有行"
    elif mergeable <= 0:
        merge_state = "blocked"
        merge_detail = f"{incomplete} 章待补全"
        if stale:
            merge_detail += f" · {stale} 行过期"
    elif merged_done <= 0 and not outdated:
        merge_state, merge_detail = "todo", f"{mergeable} 章待合并"
    elif outdated:
        merge_state = "outdated"
        merge_detail = f"已合并 {merged_done}/{mergeable} 章 · {outdated} 章需重做"
    elif merged_done < mergeable:
        merge_state = "partial"
        merge_detail = f"已合并 {merged_done}/{mergeable} 章"
    else:
        merge_state, merge_detail = "done", f"{mergeable} 章已合并"
    # 还没补全的章不在可合并集合里：单独说一句，免得"已完成"让人以为整本都好了。
    if incomplete and merge_state != "blocked":
        merge_detail += f" · {incomplete} 章待补全"
    if rows_total <= 0:
        merge_runnable, merge_reason = False, "还没有行：先拆句。"
    elif mergeable <= 0:
        merge_runnable = False
        merge_reason = (
            f"还没有生成完整的章节：{incomplete} 章待补全"
            + (f"，其中 {stale} 行音频过期" if stale else "")
            + "。只合并部分行会让成品缺文本。"
        )
    elif block_merge and ready_suspect:
        merge_runnable = False
        merge_reason = (
            f"{ready_suspect} 行预检疑似：先处理，或在预检设置里关闭「疑似行阻断合并」。"
        )
    else:
        merge_runnable, merge_reason = True, ""
    merge_card = card(
        "merge",
        merge_state,
        merge_detail,
        {
            "total": mergeable,
            "done": merged_done,
            "pending": max(0, mergeable - merged_done),
            "outdated": outdated,
            "incomplete": incomplete,
        },
        runnable=merge_runnable,
        reason=merge_reason,
        running_now=merge_running,
    )

    steps = [
        chapter_card,
        sentences_card,
        analysis_card,
        audio_card,
        qc_card,
        merge_card,
    ]
    issues = [
        {"key": "failed", "label": "失败", "count": failed},
        {"key": "broken", "label": "需校对", "count": broken},
        {"key": "suspect", "label": "疑似", "count": suspect},
    ]
    return {
        "steps": steps,
        "issues": issues,
        "auto": _auto_plan(steps),
    }


def _auto_plan(steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """编排契约：下一步、剩余步骤、卡点与每步的预计动作。

    只描述，不执行。后续加「一键继续」时按这份描述串行调用各步的 ``run``，
    不再让前端猜顺序。
    """
    visible = [step for step in steps if not step.get("hidden")]
    keys = [str(step["key"]) for step in visible]
    # ``na`` 与 ``done`` 一样不代表欠账：没有对白行的书不该卡在分析这一步。
    open_steps = [step for step in visible if step["state"] not in ("done", "na")]
    next_key = str(open_steps[0]["key"]) if open_steps else ""
    remaining = keys[keys.index(next_key) :] if next_key else []
    blocked: dict[str, str] | None = None
    for step in open_steps:
        if step["runnable"]:
            continue
        blocked = {"step": str(step["key"]), "reason": str(step.get("reason") or "")}
        break
    if blocked is None:
        for step in open_steps:
            if step.get("auto") or step["state"] not in ("partial", "outdated"):
                continue
            blocked = {
                "step": str(step["key"]),
                "reason": f"{step['text']}：这一步会重建产物，需要人工确认后再执行。",
            }
            break
    actions = [
        {"key": str(step["key"]), "text": _action_text(step)}
        for step in open_steps
    ]
    return {
        "next": next_key,
        "remaining": remaining,
        "blocked": blocked,
        "actions": actions,
    }


def _action_text(step: Mapping[str, Any]) -> str:
    """每步预计动作的一句话：按计数生成，界面直接展示。"""
    counts = step.get("counts") or {}
    key = str(step["key"])
    if key == "chapters":
        return "分章"
    if key == "sentences":
        return f"拆句 {max(0, int(counts.get('total') or 0) - int(counts.get('done') or 0))} 章"
    if key == "analysis":
        return f"分析 {int(counts.get('pending') or 0)} 行对白"
    if key == "audio":
        return (
            f"生成 {max(0, int(counts.get('total') or 0) - int(counts.get('done') or 0))} 行音频"
        )
    if key == "qc":
        return f"预检 {int(counts.get('pending') or 0)} 行"
    if key == "merge":
        if not int(counts.get("total") or 0):
            return "生成完整章节后再合并"
        return f"合并 {int(counts.get('pending') or 0)} 章"
    return str(step.get("label") or key)

