"""配音段落编辑、批量操作、外部字幕导入与撤销栈。"""

from __future__ import annotations

import math
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.dubbing.helpers import (
    _UNDO_KEEP,
    _file_version,
    _join_text,
    is_dubbed,
    normalize_cuts,
    role_of,
)
from app.usecase.subtitles import parse_subtitles

if TYPE_CHECKING:
    from app.producers.builtin.dubbing.service import DubbingService

__all__ = [
    "batch_cues",
    "clear_undo",
    "delete_cue",
    "import_subtitles",
    "merge_cues",
    "purge_undo_token",
    "record_undo",
    "remove_cue_audio",
    "restore_cue_audio",
    "split_cue",
    "stash_cue_audio",
    "undo",
    "undo_dir",
    "undo_label",
    "update_cue",
]


# ---- 段落音频清理与撤销暂存 -----------------------------------------------


def remove_cue_audio(service: DubbingService, project_id: str, cue: dict[str, Any]) -> None:
    """删段/重转录时顺带清掉它自己的产物：文件按 cue id 命名，没有别处再用。"""
    rel = str(cue.get("audio") or "")
    if not rel:
        return
    folder = service.folder(project_id).resolve()
    try:
        path = (folder / rel).resolve()
    except OSError:
        return
    if not path.is_relative_to(folder):
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def undo_dir(service: DubbingService, project_id: str) -> Path:
    return service.folder(project_id) / ".undo"


def stash_cue_audio(
    service: DubbingService, project_id: str, cue: dict[str, Any], token: str
) -> str:
    """把被删段落的产物挪进撤销暂存区，返回暂存后的相对路径。

    删段不再直接删文件：撤销要能把配音原样放回去，放回去之前它得先留着。
    文件挪不动（被播放器占用等）就返回空串——段落照删，只是撤销后要重配。
    """
    rel = str(cue.get("audio") or "")
    if not rel or not token:
        return ""
    folder = service.folder(project_id).resolve()
    try:
        path = (folder / rel).resolve()
    except OSError:
        return ""
    if not path.is_relative_to(folder) or not path.is_file():
        return ""
    target_dir = undo_dir(service, project_id) / token
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / path.name
        path.replace(target)
    except OSError:
        return ""
    return target.relative_to(folder).as_posix()


def restore_cue_audio(
    service: DubbingService, project_id: str, stash: str, rel: str
) -> bool:
    """把暂存的产物放回它原来的位置；放不回去返回 False。"""
    if not stash or not rel:
        return False
    folder = service.folder(project_id).resolve()
    try:
        source = (folder / stash).resolve()
        target = (folder / rel).resolve()
    except OSError:
        return False
    if (
        not source.is_relative_to(folder)
        or not target.is_relative_to(folder)
        or not source.is_file()
    ):
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        source.replace(target)
    except OSError:
        return False
    return True


def purge_undo_token(service: DubbingService, project_id: str, token: str) -> None:
    if not token:
        return
    shutil.rmtree(undo_dir(service, project_id) / token, ignore_errors=True)


def clear_undo(service: DubbingService, project_id: str) -> None:
    """段落被整批换掉（重转录 / 导入字幕）后：旧的前像撤不回去，一并清掉。"""
    service.store.clear_undo(project_id)
    shutil.rmtree(undo_dir(service, project_id), ignore_errors=True)


def record_undo(
    service: DubbingService, project_id: str, kind: str, payload: dict[str, Any]
) -> None:
    """记一条可撤销的操作；超出上限的旧记录连同暂存音频一起清掉。"""
    service.store.push_undo(project_id, kind, payload)
    entries = service.store.undo_entries(project_id)
    for stale in entries[: max(0, len(entries) - _UNDO_KEEP)]:
        purge_undo_token(
            service, project_id, str((stale.get("payload") or {}).get("token") or "")
        )
        service.store.drop_undo(project_id, int(stale["id"]))


def undo_label(entry: dict[str, Any] | None) -> str:
    if not entry:
        return ""
    kind = str(entry.get("kind") or "")
    payload = entry.get("payload") or {}
    if kind == "cue_delete":
        return f"删除 {len(payload.get('cues') or [])} 段"
    if kind == "cuts":
        return "裁剪区间"
    if kind == "cue_split":
        return "分割段落"
    if kind == "cue_merge":
        return "合并段落"
    if kind == "cue_trim":
        return "调整起止时间"
    return ""


def undo(service: DubbingService, project_id: str) -> dict[str, Any]:
    """撤销最近一次「删除段落」或「改裁剪区间」；没有可撤销的记录时报错。"""
    project = service._project(project_id)
    service._ensure_idle(project_id)
    entries = service.store.undo_entries(project_id)
    if not entries:
        raise ProducerError("没有可撤销的操作。")
    entry = entries[-1]
    entry_id = int(entry["id"])
    kind = str(entry.get("kind") or "")
    payload = entry.get("payload") or {}
    token = str(payload.get("token") or "")
    if kind == "cue_delete":
        restored = 0
        for row in payload.get("cues") or []:
            if not service.store.restore_cue(row):
                continue
            restored += 1
            restore_cue_audio(
                service, project_id, str(row.get("_stash") or ""), str(row.get("audio") or "")
            )
        if not restored:
            service.store.drop_undo(project_id, entry_id)
            purge_undo_token(service, project_id, token)
            raise ProducerError("这一步已经撤不回去了：段落已被重新转录或导入的字幕替换。")
        service.store.renumber(project_id)
        service.store.touch(project_id)
        service.sync_subtitles(project_id)
        label = f"恢复删除的 {restored} 段"
    elif kind == "cuts":
        options = dict(project["options"])
        options["cuts"] = normalize_cuts(
            payload.get("cuts") or [], int(project.get("duration_ms") or 0)
        )
        service.store.update_project(project_id, options=options)
        service.store.touch(project_id)
        if service.store.cues(project_id):
            service.sync_subtitles(project_id)
        label = "恢复上一组裁剪区间"
    elif kind == "cue_split":
        before = payload.get("before") or {}
        orig_id = str(before.get("id") or "")
        added_id = str(payload.get("added_id") or "")
        current_orig = service.store.cue(orig_id) if orig_id else None
        if current_orig is None:
            service.store.drop_undo(project_id, entry_id)
            raise ProducerError("这一步已经撤不回去了：原段落已被删除或替换。")
        if added_id:
            added = service.store.cue(added_id)
            if added is not None and added["project_id"] == project_id:
                remove_cue_audio(service, project_id, added)
                service.store.delete_cue(added_id)
        service.store.update_cue(
            orig_id,
            start_ms=int(before.get("start_ms") or 0),
            end_ms=int(before.get("end_ms") or 0),
            text=str(before.get("text") or ""),
            role_id=str(before.get("role_id") or ""),
            state=str(before.get("state") or "empty"),
            error=str(before.get("error") or ""),
        )
        service.store.renumber(project_id)
        service.store.touch(project_id)
        service.sync_subtitles(project_id)
        label = "恢复分割前的段落"
    elif kind == "cue_merge":
        first = payload.get("first") or {}
        second = payload.get("second") or {}
        first_id = str(first.get("id") or "")
        current_first = service.store.cue(first_id) if first_id else None
        if current_first is None:
            service.store.drop_undo(project_id, entry_id)
            purge_undo_token(service, project_id, token)
            raise ProducerError("这一步已经撤不回去了：合并后的段落已不存在。")
        service.store.update_cue(
            first_id,
            start_ms=int(first.get("start_ms") or 0),
            end_ms=int(first.get("end_ms") or 0),
            text=str(first.get("text") or ""),
            role_id=str(first.get("role_id") or ""),
            state=str(first.get("state") or "empty"),
            error=str(first.get("error") or ""),
        )
        if service.store.restore_cue(second):
            restore_cue_audio(
                service,
                project_id,
                str(second.get("_stash") or ""),
                str(second.get("audio") or ""),
            )
        service.store.renumber(project_id)
        service.store.touch(project_id)
        service.sync_subtitles(project_id)
        label = "恢复合并前的两段"
    elif kind == "cue_trim":
        cue_id = str(payload.get("cue_id") or "")
        current_cue = service.store.cue(cue_id) if cue_id else None
        if current_cue is None or current_cue["project_id"] != project_id:
            service.store.drop_undo(project_id, entry_id)
            raise ProducerError("这一步已经撤不回去了：该段落已不存在。")
        next_fields: dict[str, Any] = {
            "start_ms": int(payload.get("start_ms") or 0),
            "end_ms": int(payload.get("end_ms") or 0),
        }
        if current_cue["audio"]:
            roles = service.store.roles(project_id)
            probe = {**current_cue, **next_fields}
            role = role_of(probe, roles)
            if role is not None:
                stamp = service._source_stamp(project_id) if role.get("mode") == "rvc" else ""
                same = (
                    service._key_matches(probe, role, source_stamp=stamp)
                    and (service.folder(project_id) / current_cue["audio"]).is_file()
                )
                next_fields["state"] = "ready" if same else "stale"
        service.store.update_cue(cue_id, **next_fields)
        service.store.touch(project_id)
        service.sync_subtitles(project_id)
        label = "恢复段落起止时间"
    else:
        service.store.drop_undo(project_id, entry_id)
        raise ProducerError("这条记录已经无法撤销。")
    service.store.drop_undo(project_id, entry_id)
    purge_undo_token(service, project_id, token)
    CHANNEL.info(
        f"撤销：{label}",
        source="dubbing",
        project=project_id,
        kind=kind,
    )
    return service.detail(project_id)


# ---- 段落编辑、批量操作与导入字幕 -----------------------------------------


def batch_cues(
    service: DubbingService, project_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """成批改角色或删除：字幕多选后的唯一写入口。"""
    service._project(project_id)
    action = str(payload.get("action") or "").strip()
    wanted = [str(item) for item in (payload.get("cue_ids") or []) if str(item)]
    if not wanted:
        raise ProducerError("没有选中段落。")
    roles = service.store.roles(project_id)
    if action == "role":
        role_id = str(payload.get("role_id") or "")
        if role_id and not any(role["id"] == role_id for role in roles):
            raise ProducerError("找不到这个角色。")
        target = next((role for role in roles if role["id"] == role_id), roles[0] if roles else None)
        identity = service._identity_for(str((target or {}).get("engine") or ""))
        touched = 0
        for cue_id in dict.fromkeys(wanted):
            cue = service.store.cue(cue_id)
            if cue is None or cue["project_id"] != project_id:
                continue
            fields: dict[str, Any] = {"role_id": role_id}
            if cue["audio"]:
                owner = role_of({**cue, **fields}, roles)
                same = bool(
                    owner
                    and cue["audio_key"]
                    and service._key_matches(
                        {**cue, **fields}, owner, identity=identity
                    )
                    and (service.folder(project_id) / cue["audio"]).is_file()
                )
                fields["state"] = "ready" if same else "stale"
            service.store.update_cue(cue_id, **fields)
            touched += 1
    elif action == "delete":
        service._ensure_idle(project_id)
        touched = 0
        token = uuid.uuid4().hex[:10]
        removed: list[dict[str, Any]] = []
        for cue_id in dict.fromkeys(wanted):
            cue = service.store.cue(cue_id)
            if cue is None or cue["project_id"] != project_id:
                continue
            # 产物挪进暂存区而不是删掉：撤销时整段连配音一起放回去。
            removed.append({**cue, "_stash": stash_cue_audio(service, project_id, cue, token)})
            service.store.delete_cue(cue_id)
            touched += 1
        if removed:
            record_undo(service, project_id, "cue_delete", {"token": token, "cues": removed})
        service.store.renumber(project_id)
        service.store.touch(project_id)
        service.sync_subtitles(project_id)
    else:
        raise ProducerError("不认识的批量操作。")
    cues = service._cues_out(project_id, roles)
    CHANNEL.info(
        f"批量修改段落：{action} · {touched} / {len(wanted)} 段",
        source="dubbing",
        project=project_id,
        action=action,
    )
    return {
        "object": "dubbing_cues",
        "data": cues,
        "stats": service._stats(cues, roles),
    }


def import_subtitles(
    service: DubbingService, project_id: str, data: bytes, filename: str = ""
) -> dict[str, Any]:
    """导入 SRT / VTT 当作段落表：源片已有字幕时不必再识别一遍。

    只取时间码与文本；角色按旧段落的重叠关系继承，初次导入一律归旁白。
    """
    project = service._project(project_id)
    service._ensure_idle(project_id)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ProducerError("字幕文件不是 UTF-8 或 GB18030 编码。") from exc
    items = parse_subtitles(text)
    if not items:
        raise ProducerError("没有读到字幕：只支持带时间码的 SRT / VTT。")
    duration = int(project["duration_ms"])
    old = service.store.cues(project_id)
    narrator = next((role["id"] for role in service.store.roles(project_id)), "")
    rows: list[dict[str, Any]] = []
    for start, end, content in items:
        start_ms = max(0, round(start * 1000))
        end_ms = max(start_ms + 1, round(end * 1000))
        if duration:
            start_ms = min(duration, start_ms)
            end_ms = min(duration, end_ms)
        if end_ms <= start_ms:
            continue
        rows.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": " ".join(content.split()),
                "role_id": service._nearest_role(old, start_ms / 1000, end_ms / 1000)
                or narrator,
            }
        )
    rows.sort(key=lambda item: item["start_ms"])
    # 重叠的字幕（滚动字幕常见）不能把后一条压成起止倒挂：起点推到前一条
    # 结束处，终点至少留 1 ms；推到时长之外的那条直接丢弃。
    clean: list[dict[str, Any]] = []
    for row in rows:
        if clean:
            row["start_ms"] = max(row["start_ms"], clean[-1]["end_ms"])
        if duration and row["start_ms"] >= duration:
            continue
        row["end_ms"] = max(row["end_ms"], row["start_ms"] + 1)
        if duration:
            row["end_ms"] = min(duration, row["end_ms"])
        if row["end_ms"] <= row["start_ms"]:
            continue
        clean.append(row)
    if not clean:
        raise ProducerError("字幕的时间码都落在源文件时长之外。")
    rows = clean
    for cue in old:
        remove_cue_audio(service, project_id, cue)
    clear_undo(service, project_id)
    service.store.replace_cues(project_id, rows)
    service.store.update_project(project_id, status="transcribed")
    service.sync_subtitles(project_id, announce=True)
    CHANNEL.info(
        f"导入字幕：{filename or '字幕文件'} · {len(rows)} 段",
        source="dubbing",
        project=project_id,
        cue_count=len(rows),
    )
    return service.detail(project_id)


def update_cue(
    service: DubbingService, project_id: str, cue_id: str, patch: dict[str, Any]
) -> dict[str, Any]:
    """改一段：文本、角色或变声区间变了，这一段及其产物即失效（只影响这一段）。"""
    project = service._project(project_id)
    cue = service.store.cue(cue_id)
    if cue is None or cue["project_id"] != project_id:
        raise ProducerError("找不到这一段。")
    fields: dict[str, Any] = {}
    for key in ("start_ms", "end_ms"):
        if key in patch:
            raw_val = patch[key]
            if isinstance(raw_val, bool):
                raise ProducerError(f"{key} 必须是毫秒数字。")
            try:
                parsed = float(raw_val)
            except (TypeError, ValueError) as exc:
                raise ProducerError(f"{key} 必须是毫秒数字。") from exc
            if not math.isfinite(parsed):
                raise ProducerError(f"{key} 不是有效数字。")
            num = round(parsed)
            if num < 0:
                raise ProducerError("时间码不能小于 0。")
            fields[key] = num
    next_start = fields.get("start_ms", int(cue["start_ms"]))
    next_end = fields.get("end_ms", int(cue["end_ms"]))
    if "start_ms" in fields or "end_ms" in fields:
        if next_start >= next_end:
            raise ProducerError("段落起点必须早于终点。")
        duration_ms = int(project.get("duration_ms") or 0)
        if duration_ms > 0 and next_end > duration_ms:
            raise ProducerError("段落终点超出源文件时长。")
    if "text" in patch:
        fields["text"] = str(patch["text"] or "").strip()
    if "role_id" in patch:
        fields["role_id"] = str(patch["role_id"] or "")
    time_changed = (
        ("start_ms" in fields and fields["start_ms"] != int(cue["start_ms"]))
        or ("end_ms" in fields and fields["end_ms"] != int(cue["end_ms"]))
    )
    if time_changed:
        service._ensure_idle(project_id)
    roles = service.store.roles(project_id)
    updated_probe = {**cue, **fields}
    role = role_of(updated_probe, roles)
    audio_changed = "text" in fields or "role_id" in fields or (
        time_changed and role is not None and str(role.get("mode") or "") == "rvc"
    )
    if audio_changed and cue["audio"]:
        # 文本、角色或变声源区间变了，旧音频不再对应当前参数：标成过期而不是删掉，
        # 改回原值时键值对得上仍算已配音——一次误改不该让人白等一轮合成。
        source_stamp = (
            service._source_stamp(project_id)
            if role is not None and str(role.get("mode") or "") == "rvc"
            else ""
        )
        same = bool(
            role
            and service._key_matches(updated_probe, role, source_stamp=source_stamp)
            and (service.folder(project_id) / cue["audio"]).is_file()
        )
        fields["state"] = "ready" if same else "stale"
    if time_changed:
        record_undo(
            service,
            project_id,
            "cue_trim",
            {
                "cue_id": cue_id,
                "start_ms": int(cue["start_ms"]),
                "end_ms": int(cue["end_ms"]),
                "state": str(cue["state"]),
            },
        )
    if fields:
        service.store.update_cue(cue_id, **fields)
    if time_changed:
        service.store.touch(project_id)
    # 改字或改时间码会让下载的字幕对不上画面；角色变化不影响字幕文本。
    if any(key in fields for key in ("text", "start_ms", "end_ms")):
        service.sync_subtitles(project_id)
    updated = service.store.cue(cue_id)
    assert updated is not None
    folder = service.folder(project_id)
    path = folder / updated["audio"] if updated["audio"] else None
    return {
        **updated,
        "dub": is_dubbed(updated, roles),
        "audio_version": _file_version(path) if path is not None else "",
        "audio_ok": bool(path is not None and path.is_file()),
    }


def split_cue(
    service: DubbingService, project_id: str, cue_id: str, at_ms: int
) -> list[dict[str, Any]]:
    """按时间点拆分一段；文本按字数比例分（没有词级时间戳时的唯一依据）。"""
    service._project(project_id)
    service._ensure_idle(project_id)
    cue = service.store.cue(cue_id)
    if cue is None or cue["project_id"] != project_id:
        raise ProducerError("找不到这一段。")
    start, end = int(cue["start_ms"]), int(cue["end_ms"])
    if not start < at_ms < end:
        raise ProducerError("拆分点要落在这一段的起止之间。")
    text = str(cue["text"] or "")
    ratio = (at_ms - start) / max(1, end - start)
    head_len = max(1, round(len(text) * ratio))
    head, tail = text[:head_len].strip(), text[head_len:].strip()
    service.store.update_cue(
        cue_id, end_ms=at_ms, text=head, state="stale" if cue["audio"] else "empty"
    )
    created = service.store.insert_cue(
        project_id,
        after_ordinal=int(cue["ordinal"]),
        start_ms=at_ms,
        end_ms=end,
        text=tail,
        role_id=str(cue["role_id"] or ""),
    )
    record_undo(
        service,
        project_id,
        "cue_split",
        {"before": dict(cue), "added_id": created["id"]},
    )
    service.sync_subtitles(project_id)
    return service._cues_out(project_id)


def merge_cues(
    service: DubbingService, project_id: str, cue_id: str
) -> list[dict[str, Any]]:
    """与下一段合并：时间码取两段的并集，文本用空格连起来。"""
    service._project(project_id)
    service._ensure_idle(project_id)
    cues = service.store.cues(project_id)
    index = next((i for i, item in enumerate(cues) if item["id"] == cue_id), -1)
    if index < 0:
        raise ProducerError("找不到这一段。")
    if index + 1 >= len(cues):
        raise ProducerError("这是最后一段，后面没有可合并的内容。")
    this, nxt = cues[index], cues[index + 1]
    text = _join_text(this["text"], nxt["text"])
    token = uuid.uuid4().hex[:10]
    stash = stash_cue_audio(service, project_id, nxt, token)
    record_undo(
        service,
        project_id,
        "cue_merge",
        {"token": token, "first": dict(this), "second": {**nxt, "_stash": stash}},
    )
    service.store.update_cue(
        cue_id,
        end_ms=int(nxt["end_ms"]),
        text=text,
        state="stale" if this["audio"] else "empty",
    )
    service.store.delete_cue(nxt["id"])
    # 删除后序号会出现空洞：重排一次，让「第 N 段」与界面上的序号一致。
    service.store.renumber(project_id)
    service.store.touch(project_id)
    service.sync_subtitles(project_id)
    return service._cues_out(project_id)


def delete_cue(
    service: DubbingService, project_id: str, cue_id: str
) -> list[dict[str, Any]]:
    service._project(project_id)
    service._ensure_idle(project_id)
    cue = service.store.cue(cue_id)
    if cue is not None and cue["project_id"] == project_id:
        token = uuid.uuid4().hex[:10]
        stash = stash_cue_audio(service, project_id, cue, token)
        record_undo(
            service,
            project_id,
            "cue_delete",
            {"token": token, "cues": [{**cue, "_stash": stash}]},
        )
    service.store.delete_cue(cue_id)
    service.store.renumber(project_id)
    service.store.touch(project_id)
    service.sync_subtitles(project_id)
    return service._cues_out(project_id)
