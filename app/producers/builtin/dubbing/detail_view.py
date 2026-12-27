"""配音项目详情视图、段落统计、分轨状态与贴齐指纹计算。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.producers.builtin.dubbing.helpers import (
    _MIX_INTERMEDIATE,
    _SUBTITLE_SUFFIXES,
    STEP_LABELS,
    STEP_NOTES,
    _file_time,
    _file_version,
    _newest_first,
    _stamp,
    cuts_of,
    is_dubbed,
    role_of,
)
from app.usecase import asr as asr_uc

if TYPE_CHECKING:
    from app.producers.builtin.dubbing.service import DubbingService

__all__ = [
    "assemble_key",
    "cues_out",
    "detail",
    "stats",
    "stem_meta",
    "stem_paths",
    "stem_state",
]


def stem_meta(project: dict[str, Any]) -> dict[str, Any]:
    meta = (project.get("options") or {}).get("stems")
    return meta if isinstance(meta, dict) else {}


def stem_paths(service: DubbingService, project: dict[str, Any]) -> tuple[Path, Path] | None:
    """当前可用的分轨文件 ``(人声, 伴奏)``。

    源音轨换过（重新抽取 / 重新指定）后旧分轨不再代表这一版声音：
    键对不上就当作没有，混音退回整条原声，详情提示重跑。
    """
    meta = stem_meta(project)
    if not meta:
        return None
    original = service.original(project)
    if not original.is_file() or str(meta.get("key") or "") != _stamp(original):
        return None
    folder = service.folder(project["id"]) / "audio"
    vocals = folder / "vocals.wav"
    accompaniment = folder / "accompaniment.wav"
    if not vocals.is_file() or not accompaniment.is_file():
        return None
    return vocals, accompaniment


def stem_state(service: DubbingService, project: dict[str, Any]) -> dict[str, Any]:
    """分轨在界面上的三档：没有、有但过期、当前可用。"""
    meta = stem_meta(project)
    folder = service.folder(project["id"]) / "audio"
    files = (folder / "vocals.wav").is_file() and (
        folder / "accompaniment.wav"
    ).is_file()
    current = service._stem_paths(project) is not None
    return {
        "files": files,
        "ready": current,
        "stale": bool(files and not current),
        "model": str(meta.get("model") or ""),
        "label": str(meta.get("label") or ""),
    }


def assemble_key(service: DubbingService, project: dict[str, Any]) -> str:
    """贴齐实际使用的设置指纹：影响混音或随贴齐写出的字幕，全部进键。

    并发数不进：它只决定请求怎么排队，不改变成片。时间戳与文件 mtime
    回答"段落有没有改"，这里回答"设置有没有改"，两者缺一不可。
    """
    settings = service.settings
    options = project["options"]
    stems = service._stem_paths(project)
    payload = {
        "fit": bool(settings.fit),
        "max_speed": round(float(settings.max_speed), 3),
        "loudness": str(settings.loudness),
        "original_gain": round(float(options.get("original_gain", 0.0)), 2),
        "dub_gain": round(float(options.get("dub_gain", 0.0)), 2),
        "accompaniment_gain": round(
            float(options.get("accompaniment_gain", 0.0)), 2
        ),
        # 分轨换了一版或干脆没有，混音结果就是另一条：让旧混音失效。
        "stems": str(stem_meta(project).get("key") or "") if stems else "",
        "subtitle_formats": [
            item.strip().lower()
            for item in settings.subtitle_formats.split(",")
            if item.strip()
        ],
        "subtitle_max_chars": int(settings.subtitle_max_chars),
        "subtitle_encoding": str(settings.subtitle_encoding),
    }
    # 仅在存在裁剪区间时写入键，保持旧项目无裁剪时的既有指纹兼容。
    cuts = cuts_of(project)
    if cuts:
        payload["cuts"] = cuts
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def cues_out(
    service: DubbingService,
    project_id: str,
    roles: Sequence[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """段落 + ``dub``：这一段是重新配音还是保留原声。界面按它决定行上的说法。

    ``audio_version`` 是产物的版本号（mtime_ns + 字节数）：重配会覆盖同名文件，
    播放地址不带版本时浏览器会拿缓存里的旧音——表现就是"改了字、重配了，
    听着还是上一版"。
    """
    owned = roles if roles is not None else service.store.roles(project_id)
    folder = service.folder(project_id)
    # 同一台引擎的身份只取一次：详情每几秒拉一遍，不能逐段枚举插件。
    identities: dict[str, str] = {}
    # 变声产物还依赖源音频的版本：整项目只算一次，别逐段去 stat 大文件。
    source_stamp = (
        service._source_stamp(project_id)
        if any(str(role.get("mode") or "") == "rvc" for role in owned)
        else ""
    )
    out: list[dict[str, Any]] = []
    for cue in service.store.cues(project_id):
        role = role_of(cue, owned)
        item = {**cue, "dub": is_dubbed(cue, owned)}
        path = folder / cue["audio"] if cue["audio"] else None
        item["audio_version"] = _file_version(path) if path is not None else ""
        # 库里有路径不等于文件还在：清理、手动删目录都会让它变成一条
        # "显示已配音、点了却读不出来"的行。界面据此把播放键灰掉。
        item["audio_ok"] = bool(path is not None and path.is_file())
        # 引擎升级、换模型或读音表变了：旧产物不再是当前参数的产物。
        # 有键才判；早期手工写入、没有键的样例保持原状态。
        if (
            cue["audio_key"]
            and item["audio_ok"]
            and item["dub"]
            and cue["state"] in {"ready", "stale"}
            and role is not None
        ):
            engine_key = str(role.get("engine") or "")
            if engine_key not in identities:
                identities[engine_key] = service._identity_for(engine_key)
            item["state"] = (
                "ready"
                if service._key_matches(
                    cue, role, identity=identities[engine_key], source_stamp=source_stamp
                )
                else "stale"
            )
        out.append(item)
    return out


def stats(
    cues: Sequence[dict[str, Any]], roles: Sequence[dict[str, Any]]
) -> dict[str, int]:
    """段落统计。``total`` 是全部段落，配音进度只看 ``dubbed`` 那部分：
    保留原声的段永远不会有产物，算进分母会让进度条永远差一截。

    ``voiced`` 是"成片里真的换成了配音"的段数——改过文本但还没重合成的段
    也算，它放的是旧产物，原声照样被它顶掉。``unvoiced`` 是角色还没选音色的
    配音段：该配、配不了，界面要能说清卡在哪。
    """
    dubbed = [cue for cue in cues if cue["dub"] and str(cue["text"] or "").strip()]

    def has_voice(cue: dict[str, Any]) -> bool:
        role = role_of(cue, roles)
        return bool(role and role["engine"] and role["voice_id"])

    # 路径在库里不等于文件还在：audio_ok 是详情接口已经算好的答案。
    def usable(cue: dict[str, Any]) -> bool:
        return bool(cue["audio"]) and bool(cue.get("audio_ok", True))

    voiced = [cue for cue in dubbed if usable(cue)]
    ready = [
        cue for cue in dubbed if usable(cue) and cue["state"] == "ready"
    ]
    # 失败是独立一档：没有音频的失败段不再重复算进 pending，否则导出提示
    # 会把同一段写成"失败 + 未配音"两条。
    failed = [cue for cue in dubbed if cue["state"] == "failed"]
    stale = [
        cue for cue in dubbed if usable(cue) and cue["state"] == "stale"
    ]
    pending = [
        cue
        for cue in dubbed
        if not usable(cue) and cue["state"] != "failed"
    ]
    return {
        "total": len(cues),
        "dubbed": len(dubbed),
        "keep": len(cues) - len(dubbed),
        "voiced": len(voiced),
        "ready": len(ready),
        "stale": len(stale),
        "failed": len(failed),
        "pending": len(pending),
        "unvoiced": sum(1 for cue in dubbed if not has_voice(cue)),
    }


def detail(service: DubbingService, project_id: str) -> dict[str, Any]:
    project = service._project(project_id)
    roles = service.store.roles(project_id)
    cues = service._cues_out(project_id, roles)
    cue_stats = stats(cues, roles)
    job = service.store.latest_job(project_id)
    out = service._out(project_id)
    duration = project["duration_ms"] / 1000.0
    has_audio = service.original(project).is_file()
    source_present = service.source_ok(project)
    vocal = out / "vocal.wav"
    mix = out / "mix.wav"
    # 成品只认"导出那一步写出来的文件"：vocal / mix / bed 与字幕是中间产物，
    # 把它们算进来会让「导出」在没导出时也显示完成。
    skip = _MIX_INTERMEDIATE
    subtitle_suffixes = _SUBTITLE_SUFFIXES
    files = [item for item in out.iterdir() if item.is_file()] if out.is_dir() else []
    reason = asr_uc.unavailable_reason()
    # 该配却配不了（角色没选音色）时在配音那一步说清，不然按钮点了只会报错。
    unvoiced_note = f" · {cue_stats['unvoiced']} 段缺音色" if cue_stats["unvoiced"] else ""
    current_stem_state = stem_state(service, project)
    stem_rows = [
        {"id": row["id"], "label": row["label"], "family": row["family"], "note": row["note"]}
        for row in service._running_stem_models()
    ]
    stem_note = (
        "没有正在运行的分离模型：到 audio.cpp 页加载一个分轨模型后再回来。"
        if not stem_rows
        else ""
    )
    export_files = sorted(
        (
            item
            for item in files
            if item.name not in skip and item.suffix.lower() not in subtitle_suffixes
        ),
        key=_newest_first,
        reverse=True,
    )
    export_meta = [
        {"name": item.name, "size": item.stat().st_size, "at": _file_time(item)}
        for item in export_files
    ]
    exports = [item["name"] for item in export_meta]
    subtitles = sorted(
        (item.name for item in files if item.suffix.lower() in subtitle_suffixes),
        key=str.lower,
    )
    newest_cue = max(
        [str(cue["updated_at"] or "") for cue in cues]
        + [str(project.get("content_at") or "")]
    )
    mix_time = _file_time(mix, precise=True)
    export_time = (
        _file_time(out / export_meta[0]["name"], precise=True) if export_meta else ""
    )
    # 混音/成片是否还代表当前段落与当前设置：文本改了要重写字幕，
    # 响度/贴齐/字幕设置改了也要重跑一遍。段落时间戳带微秒，同一秒里的
    # 改动也分得清；旧项目还没有设置指纹时先按段落判，贴齐一次后补上。
    stored_assemble = str(project.get("assemble_key") or "")
    assemble_ok = not stored_assemble or stored_assemble == service._assemble_key(project)
    mix_current = (
        bool(mix_time)
        and assemble_ok
        and (not newest_cue or mix_time >= newest_cue)
    )
    # 成片晚于混音还不够：混音本身可能早于最后一次改段。只有混音是当前的、
    # 成片又不早于它，才代表这份成片装的是现在的段落。
    export_current = bool(export_time) and mix_current and export_time >= mix_time
    blockers = {
        "stale": cue_stats["stale"],
        "failed": cue_stats["failed"],
        "unvoiced": cue_stats["unvoiced"],
        "pending": cue_stats["pending"],
    }
    # 只有“该配却没声音”的段会让成片与字幕错位；已经有旧音频的 stale/failed
    # 段是另一档风险，导出时单独提示。
    block_count = cue_stats["stale"] + cue_stats["failed"] + cue_stats["pending"]
    undo_entries = service.store.undo_entries(project_id)

    # 角色不单列一步：分配角色在角色条完成，配音这一步直接带上它的统计。
    steps = [
        {
            "key": "extract",
            "label": STEP_LABELS["extract"],
            "note": STEP_NOTES["extract"],
            "state": "done" if has_audio else "wait",
            "summary": (
                "源文件不在了，先重新指定路径"
                if not source_present
                else (
                    f"{project['kind'] == 'video' and '视频' or '音频'} · "
                    f"{duration:.1f}s · 第 {int(project['stream_index']) + 1} 条音轨"
                    f"{' · 引用' if project.get('source_linked') else ''}"
                    if has_audio
                    else "等待 ffmpeg"
                )
            ),
        },
        {
            "key": "separate",
            "label": STEP_LABELS["separate"],
            "note": STEP_NOTES["separate"],
            "state": (
                "run"
                if job and job["kind"] == "separate" and job["state"] == "running"
                else ("done" if current_stem_state["ready"] else "off")
            ),
            "summary": (
                f"人声 + 伴奏 · {current_stem_state['label'] or '已分轨'}"
                if current_stem_state["ready"]
                else (
                    "分轨早于当前音轨，需重跑"
                    if current_stem_state["stale"]
                    else stem_note or "未分轨（可选）"
                )
            ),
        },
        {
            "key": "transcribe",
            "label": STEP_LABELS["transcribe"],
            "note": STEP_NOTES["transcribe"],
            "state": (
                "run" if job and job["kind"] == "transcribe" and job["state"] == "running"
                else ("done" if cue_stats["total"] else "wait")
            ),
            "summary": (
                f"{cue_stats['total']} 段" if cue_stats["total"] else (reason or "未开始")
            ),
        },
        {
            "key": "synth",
            "label": STEP_LABELS["synth"],
            "note": STEP_NOTES["synth"],
            "state": (
                "run" if job and job["kind"] == "synth" and job["state"] == "running"
                else (
                    "done"
                    if cue_stats["total"]
                    and (not cue_stats["dubbed"] or cue_stats["ready"] == cue_stats["dubbed"])
                    else "wait"
                )
            ),
            "summary": (
                f"{cue_stats['ready']} / {cue_stats['dubbed']} 段已配音 · "
                f"{cue_stats['keep']} 段原声{unvoiced_note}"
                if cue_stats["dubbed"]
                else ("没有需要配音的段落 · 全部保留原声" if cue_stats["total"] else "未开始")
            ),
        },
        {
            "key": "align",
            "label": STEP_LABELS["align"],
            "note": STEP_NOTES["align"],
            "state": "done" if mix.is_file() and mix_current else "wait",
            "summary": (
                f"替换 {cue_stats['voiced']} 段 · 保留 {cue_stats['total'] - cue_stats['voiced']} 段"
                if mix_current
                else (
                    "有改动，需重新贴齐与混音"
                    if mix.is_file()
                    else "还没贴齐"
                )
            ),
        },
        {
            "key": "export",
            "label": STEP_LABELS["export"],
            "note": STEP_NOTES["export"],
            "state": "done" if export_current else "wait",
            "summary": (
                f"{exports[0]}（最新）"
                if export_current
                else ("成品早于当前混音，重新导出" if exports else "未导出")
            ),
        },
    ]
    return {
        "object": "dubbing_project",
        "project": project,
        "roles": roles,
        "cues": cues,
        "stats": cue_stats,
        "job": job,
        "steps": steps,
        # 引用导入的源文件在项目外：详情要说清它现在还在不在。
        "source_ok": source_present,
        "source_linked": bool(project.get("source_linked")),
        "paths": {
            "source": project["source_path"],
            "original": project["audio_path"],
            "vocal": "out/vocal.wav" if vocal.is_file() else "",
            "mix": "out/mix.wav" if mix.is_file() else "",
            # 整片试听要带版本：贴齐会覆盖同名 mix.wav，不带版本会播缓存里的旧混音。
            "mix_version": _file_version(mix) if mix.is_file() else "",
            "mix_current": mix_current,
            "export_current": export_current,
            "exports": exports,
            "export_meta": export_meta,
            "subtitles": subtitles,
            # 列成品时显示体积：几 MB 与几百 KB 一眼分得清导出的是哪一版。
            "sizes": {item.name: item.stat().st_size for item in files},
        },
        "separation": {
            "ready": current_stem_state["ready"],
            "stale": current_stem_state["stale"],
            "files": current_stem_state["files"],
            "model": current_stem_state["model"],
            "label": current_stem_state["label"],
            "models": stem_rows,
            "note": stem_note,
        },
        "export": {
            "ready": block_count == 0 and bool(cue_stats["voiced"]),
            "blockers": block_count,
            "stats": blockers,
        },
        "asr": {"ready": not reason, "note": reason},
        "settings": service.settings.model_dump(),
        # 撤销只覆盖删除段落与改裁剪区间；这里只说"有没有、下一步撤的是哪一步"。
        "undo": {
            "count": len(undo_entries),
            "label": service._undo_label(undo_entries[-1] if undo_entries else None),
        },
    }
