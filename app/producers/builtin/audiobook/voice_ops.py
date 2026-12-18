"""音色分配服务层：单角色、批量角色与按章音色的复核与应用。

从 ``api.py`` 下沉为纯服务逻辑，HTTP 路由与一键执行编排器共用同一条复核链
（音色仍在库里、确实能落到这台引擎、`design_revision` 同步入库），不写第二份判定。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from app.domain.models import platform_voice_id
from app.engines.base import CloneRequest
from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.audiobook.assist import voice_assign as voice_assign_task
from app.producers.builtin.audiobook.rules import NARRATOR
from app.usecase import assist as assist_uc
from app.usecase import engines as engines_uc
from app.usecase.library import LibraryError

if TYPE_CHECKING:
    from app.producers.builtin.audiobook.pipeline import AudiobookService

__all__ = ["apply_chapter_voices", "apply_voices", "set_voice"]


def _resolve_library(service: AudiobookService, library: Any) -> Any:
    return library if library is not None else service.library


def _edit_design_voice(
    lib: Any,
    current_voice_id: str,
    engine: str,
    design_prompt: str,
    info: dict[str, Any],
) -> Any:
    """当前音色本来就是设计音色、且能落到目标引擎时，就地改描述（只写库）。

    设计音色的描述不属于「重新设计一次」的引擎调用：它是库里这条音色的一个字段。
    只在没有可复用的现有音色（原本不是设计音色、换了台用不了的引擎）时才新建。
    """
    if not current_voice_id or lib is None:
        return None
    try:
        voice = lib.get_voice(current_voice_id)
    except LibraryError:
        return None
    payload = getattr(voice, "payload", None) or {}
    old_prompt = str(payload.get("design_prompt") or "").strip()
    if not old_prompt:
        return None
    if engine not in voice_assign_task.allowed_engines(voice, info):
        return None
    if old_prompt == design_prompt:
        return voice
    return lib.update_voice(voice.id, {"description": design_prompt})


def _unapplied_error(skipped: list[dict[str, str]], fallback: str) -> str:
    """一条都没应用时把逐项跳过原因带出来，不只报一句笼统的可能原因。"""
    details: list[str] = []
    for item in skipped:
        who = str(item.get("speaker") or item.get("chapter_id") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not reason:
            continue
        line = f"「{who}」{reason}" if who else reason
        if line not in details:
            details.append(line)
    if not details:
        return fallback
    more = f"（另 {len(details) - 5} 项）" if len(details) > 5 else ""
    return "没有可应用的分配：" + "；".join(details[:5]) + more


def set_voice(
    service: AudiobookService,
    project_id: str,
    body: Mapping[str, Any],
    *,
    library: Any = None,
    allow_auto: bool = False,
    verify: bool = False,
) -> dict[str, Any]:
    """指定单个角色音色；写后作废该角色旧音频并返回项目详情。"""
    if not allow_auto:
        service._ensure_no_auto(project_id)
    if service.running_job(project_id):
        raise ProducerError("任务运行中，等它结束或取消后再换音色。")
    speaker = str(body.get("speaker") or "").strip()
    if not speaker:
        raise ProducerError("缺少角色名。")
    mode = str(body.get("sample_mode") or "emotion")
    if mode not in {"emotion", "fixed"}:
        raise ProducerError("样例策略只能是「按情绪匹配」或「固定样例」。")
    sample_file = str(body.get("sample_file") or "").strip()
    if mode == "fixed" and not sample_file:
        raise ProducerError("固定样例模式下要指定一条样例。")
    engine = str(body.get("engine") or "").strip()
    voice_id = str(body.get("voice_id") or "").strip()
    voice_name = str(body.get("voice_name") or "").strip()
    lib = _resolve_library(service, library)
    if verify and voice_id:
        if not engine:
            raise ProducerError("缺少目标引擎。")
        try:
            voice = voice_assign_task.resolve_voice(lib, voice_id, engine)
        except (LibraryError, assist_uc.AssistError) as exc:
            raise ProducerError(str(exc)) from None
        voice_id = voice.id
        voice_name = voice.shown_name
    design_rev = voice_assign_task.design_revision(lib, voice_id) if lib is not None else ""
    service.store.set_voice(
        project_id,
        speaker,
        engine,
        voice_id,
        voice_name,
        sample_mode=mode,
        sample_file=sample_file if mode == "fixed" else "",
        design_rev=design_rev,
    )
    service.store.invalidate_speaker(project_id, speaker)
    return service.detail(project_id)


async def apply_voices(
    service: AudiobookService,
    project_id: str,
    body: Mapping[str, Any],
    *,
    library: Any = None,
    allow_auto: bool = False,
    include_detail: bool = True,
) -> dict[str, Any]:
    """批量分配角色（含旁白）音色：复核角色、引擎与音色后写入，只作废变化项。"""
    if not allow_auto:
        service._ensure_no_auto(project_id)
    if service.running_job(project_id):
        raise ProducerError("任务运行中，等它结束或取消后再换音色。")
    items = body.get("assignments")
    if not isinstance(items, list) or not items:
        raise ProducerError("没有要应用的角色。")
    if len(items) > 200:
        raise ProducerError("一次最多应用 200 个角色。")
    overwrite = bool(body.get("overwrite"))
    lib = _resolve_library(service, library)
    speakers = service.store.speakers(project_id)
    voice_map = service.store.voice_map(project_id)
    known = {str(item["speaker"]) for item in speakers}
    unassigned = {
        str(item["speaker"])
        for item in speakers
        if not str(item.get("voice_id") or "").strip()
    }
    # 旁白不在 ``speakers`` 里（它没有名字，是 narration 行），但合成时按
    # ``row["speaker"] or 旁白`` 取音色，所以它同样是一条可指定的映射。
    if service.store.narration_rows(project_id) or not speakers:
        known.add(NARRATOR)
        narrator = voice_map.get(NARRATOR) or {}
        if not str(narrator.get("voice_id") or "").strip():
            unassigned.add(NARRATOR)
    info = voice_assign_task.engine_caps()
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            skipped.append({"speaker": "", "reason": "格式不对。"})
            continue
        speaker = str(item.get("speaker") or "").strip()
        engine = str(item.get("engine") or "").strip()
        voice_id = str(item.get("voice_id") or "").strip()
        mode = str(item.get("mode") or "").strip()
        design_prompt = str(item.get("design_prompt") or "").strip()
        sample_mode = str(item.get("sample_mode") or "emotion").strip()
        sample_file = str(item.get("sample_file") or "").strip()
        if sample_mode not in {"emotion", "fixed"}:
            skipped.append({"speaker": speaker, "reason": "样例策略不合法。"})
            continue
        if sample_mode == "fixed" and not sample_file:
            skipped.append({"speaker": speaker, "reason": "固定样例缺少文件。"})
            continue
        if not speaker or not engine:
            skipped.append({"speaker": speaker, "reason": "缺少角色或引擎。"})
            continue
        if speaker not in known:
            skipped.append({"speaker": speaker, "reason": "角色不在这本书里。"})
            continue
        if speaker not in unassigned and not overwrite:
            skipped.append({"speaker": speaker, "reason": "角色已被指定，未覆盖。"})
            continue
        if mode == "design":
            if not design_prompt:
                skipped.append({"speaker": speaker, "reason": "音色设计缺少描述。"})
                continue
            current_id = str((voice_map.get(speaker) or {}).get("voice_id") or "").strip()
            try:
                existing = _edit_design_voice(
                    lib, current_id, engine, design_prompt, info
                )
            except LibraryError as exc:
                skipped.append({"speaker": speaker, "reason": f"音色描述修改失败：{exc}"})
                continue
            if existing is not None:
                voice_id = existing.id
            else:
                try:
                    meta = await engines_uc.clone_voice(
                        lib,
                        engine,
                        CloneRequest(name=f"{speaker} 设计", design_prompt=design_prompt),
                    )
                except Exception as exc:  # noqa: BLE001 - 单个角色失败不拖垮整批
                    skipped.append({"speaker": speaker, "reason": f"音色设计失败：{exc}"})
                    continue
                voice_id = platform_voice_id(engine, meta.id)
        elif not voice_id:
            skipped.append({"speaker": speaker, "reason": "缺少音色。"})
            continue
        try:
            voice = voice_assign_task.resolve_voice(lib, voice_id, engine, info=info)
        except (LibraryError, assist_uc.AssistError) as exc:
            skipped.append({"speaker": speaker, "reason": str(exc)})
            continue
        pinned = mode != "design" and sample_mode == "fixed"
        rows.append(
            {
                "speaker": speaker,
                "engine": engine,
                "voice_id": voice.id,
                "voice_name": voice.shown_name,
                "sample_mode": "fixed" if pinned else "emotion",
                "sample_file": sample_file if pinned else "",
                "design_rev": voice_assign_task.design_revision(lib, voice.id),
                "reason": str(item.get("reason") or "").strip()[:300],
            }
        )
    if not rows:
        raise ProducerError(
            _unapplied_error(
                skipped, "没有可应用的分配：角色可能已被指定，或音色已不在库中。"
            )
        )
    changed = service.store.set_voices(project_id, rows)
    service.store.invalidate_speakers(project_id, changed)
    CHANNEL.info(
        f"音色分配已应用：{len(rows)} 个角色，{len(changed)} 个变化",
        source="audiobook",
        project=project_id,
    )
    payload: dict[str, Any] = {
        "object": "voice_assign",
        "applied": len(rows),
        "changed": len(changed),
        "skipped": skipped,
        "rows": rows,
    }
    if include_detail:
        payload["detail"] = service.detail(project_id)
    return payload


async def apply_chapter_voices(
    service: AudiobookService,
    project_id: str,
    body: Mapping[str, Any],
    *,
    library: Any = None,
    allow_auto: bool = False,
    include_detail: bool = True,
) -> dict[str, Any]:
    """按章分配音色（仅全书无对白时生效）：复核章节、引擎与音色后写入。"""
    if not allow_auto:
        service._ensure_no_auto(project_id)
    if service.running_job(project_id):
        raise ProducerError("任务运行中，等它结束或取消后再换音色。")
    if service.store.has_dialogue(project_id):
        raise ProducerError("这本书有对白，按角色分配音色。")
    items = body.get("assignments")
    if not isinstance(items, list) or not items:
        raise ProducerError("没有要应用的章节。")
    if len(items) > 500:
        raise ProducerError("一次最多应用 500 章。")
    lib = _resolve_library(service, library)
    chapters = {str(item["id"]): item for item in service.store.chapters(project_id)}
    chapter_voice_map = service.store.chapter_voice_map(project_id)
    info = voice_assign_task.engine_caps()
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            skipped.append({"chapter_id": "", "reason": "格式不对。"})
            continue
        chapter_id = str(item.get("chapter_id") or "").strip()
        engine = str(item.get("engine") or "").strip()
        voice_id = str(item.get("voice_id") or "").strip()
        mode = str(item.get("mode") or "").strip()
        design_prompt = str(item.get("design_prompt") or "").strip()
        sample_mode = str(item.get("sample_mode") or "emotion").strip()
        sample_file = str(item.get("sample_file") or "").strip()
        chapter = chapters.get(chapter_id)
        if chapter is None:
            skipped.append({"chapter_id": chapter_id, "reason": "章节不在这本书里。"})
            continue
        if not engine:
            skipped.append({"chapter_id": chapter_id, "reason": "缺少引擎。"})
            continue
        if sample_mode not in {"emotion", "fixed"}:
            skipped.append({"chapter_id": chapter_id, "reason": "样例策略不合法。"})
            continue
        if sample_mode == "fixed" and not sample_file:
            skipped.append({"chapter_id": chapter_id, "reason": "固定样例缺少文件。"})
            continue
        if mode == "design":
            if not design_prompt:
                skipped.append({"chapter_id": chapter_id, "reason": "音色设计缺少描述。"})
                continue
            current_id = str(
                (chapter_voice_map.get(chapter_id) or {}).get("voice_id") or ""
            ).strip()
            try:
                existing = _edit_design_voice(
                    lib, current_id, engine, design_prompt, info
                )
            except LibraryError as exc:
                skipped.append(
                    {"chapter_id": chapter_id, "reason": f"音色描述修改失败：{exc}"}
                )
                continue
            if existing is not None:
                voice_id = existing.id
            else:
                try:
                    meta = await engines_uc.clone_voice(
                        lib,
                        engine,
                        CloneRequest(
                            name=f"{chapter['title']} 设计", design_prompt=design_prompt
                        ),
                    )
                except Exception as exc:  # noqa: BLE001 - 单章失败不拖垮整批
                    skipped.append(
                        {"chapter_id": chapter_id, "reason": f"音色设计失败：{exc}"}
                    )
                    continue
                voice_id = platform_voice_id(engine, meta.id)
        elif not voice_id:
            skipped.append({"chapter_id": chapter_id, "reason": "缺少音色。"})
            continue
        try:
            voice = voice_assign_task.resolve_voice(lib, voice_id, engine, info=info)
        except (LibraryError, assist_uc.AssistError) as exc:
            skipped.append({"chapter_id": chapter_id, "reason": str(exc)})
            continue
        pinned = mode != "design" and sample_mode == "fixed"
        rows.append(
            {
                "chapter_id": chapter_id,
                "engine": engine,
                "voice_id": voice.id,
                "voice_name": voice.shown_name,
                "sample_mode": "fixed" if pinned else "emotion",
                "sample_file": sample_file if pinned else "",
                "design_rev": voice_assign_task.design_revision(lib, voice.id),
            }
        )
    if not rows:
        raise ProducerError(
            _unapplied_error(
                skipped, "没有可应用的分配：章节可能已不存在，或音色已不在库中。"
            )
        )
    changed = service.store.set_chapter_voices(project_id, rows)
    service.store.invalidate_chapters(project_id, changed)
    CHANNEL.info(
        f"按章音色已应用：{len(rows)} 章，{len(changed)} 章变化",
        source="audiobook",
        project=project_id,
    )
    payload: dict[str, Any] = {
        "object": "chapter_voice_assign",
        "applied": len(rows),
        "changed": len(changed),
        "skipped": skipped,
        "rows": rows,
    }
    if include_detail:
        payload["detail"] = service.detail(project_id)
    return payload
