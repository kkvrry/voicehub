"""配音角色表管理、自动引擎选择与变声引擎能力解析。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.dubbing.helpers import (
    _ROLE_MODES,
    _engine_name,
    _role_text,
    _sample_text,
    role_of,
)
from app.usecase.engines import ENGINE_AUTO, auto_engine_keys
from app.usecase.library import LibraryError

if TYPE_CHECKING:
    from app.producers.builtin.dubbing.service import DubbingService
    from app.usecase.library import LibraryService

__all__ = [
    "add_role",
    "auto_engine_for",
    "delete_role",
    "engine_uses_reference",
    "is_vc_engine",
    "refresh_auto_roles",
    "update_role",
    "vc_engine_key",
]


def auto_engine_for(
    voice_id: str,
    library: LibraryService | None,
    preferred: str = "",
    *,
    engine_keys_fn: Callable[[Any], list[str]] = auto_engine_keys,
) -> str:
    """「自动」此刻落到哪台；没有可用返回空串。

    给了音色库就按这条音色能落的引擎筛（平台音色不能被派给不认它的引擎）；
    库不可用（测试、后台任务）时只看当前在跑的本地引擎，由合成时再校正。
    ``preferred`` 是上一次那台：它还有实例在跑就继续用——一本书不该因为
    后来多起了一台引擎就整轨换嗓；它不在了才换。
    """
    voice = None
    if library is not None and voice_id:
        try:
            voice = library.get_voice(voice_id)
        except LibraryError:
            voice = None
    keys = engine_keys_fn(voice)
    if preferred and preferred in keys:
        return preferred
    return keys[0] if keys else ""


def vc_engine_key() -> str:
    """变声用的引擎：优先从已启用引擎里挑声明了 ``voice_conversion`` 的。

    变声不是 TTS，不能随手挑一台念文本的引擎——它拿到的是音频，不是文字。
    已启用引擎里没有变声引擎时，再回落到已发现插件里声明了该能力的引擎
    （优先专用变声引擎，不硬编码具体引擎名）。
    """
    try:
        from app.engines.registry import list_engines
        from app.usecase.engines import active_engines, live_engine_keys

        active = active_engines()
        all_engines = list_engines()
        live = live_engine_keys()
    except Exception:  # noqa: BLE001 - 插件坏了不该让保存角色也失败
        return ""

    def pick(pool: dict[str, Any]) -> str:
        candidates = [
            (key, engine)
            for key, engine in sorted(pool.items())
            if engine.capabilities().voice_conversion
        ]
        if not candidates:
            return ""
        # 优先正在运行的，再优先专用变声引擎（无需参考音频），其余按 key 稳定排序。
        candidates.sort(
            key=lambda item: (
                0 if item[0] in live else 1,
                0 if not item[1].capabilities().reference_audio else 1,
                item[0],
            )
        )
        return candidates[0][0]

    return pick(active) or pick(all_engines)


def is_vc_engine(key: str) -> bool:
    """这台引擎是不是变声引擎（插件卸载后返回 False）。"""
    if not key:
        return False
    try:
        from app.engines.registry import list_engines

        engine = list_engines().get(key)
    except Exception:  # noqa: BLE001
        return False
    return bool(engine is not None and engine.capabilities().voice_conversion)


def engine_uses_reference(key: str) -> bool:
    """这台引擎是否以参考音频（音色库本地样例）代表音色。"""
    if not key:
        return False
    try:
        from app.engines.registry import list_engines

        engine = list_engines().get(key)
    except Exception:  # noqa: BLE001
        return False
    return bool(engine is not None and engine.capabilities().reference_audio)


def refresh_auto_roles(
    service: DubbingService, project_id: str, library: LibraryService | None
) -> None:
    """开始合成前重新选一次「自动」角色的引擎。

    角色上存的是上一次选中的实际引擎：实例换了、插件升级了，只要再开始
    一次合成就会跟着换，调用方不必改配置。选不到时保留上一次那台——它可能
    只是暂时没起，合成会在那一台上给出「不可用」的明确说法。
    """
    for role in service.store.roles(project_id):
        if not role.get("engine_auto") or role.get("mode") == "rvc":
            continue
        previous = str(role.get("engine") or "")
        key = service._auto_engine_for(
            str(role.get("voice_id") or ""), library, preferred=previous
        )
        if not key or key == previous:
            continue
        service.store.update_role(role["id"], engine=key, engine_auto=True)
        CHANNEL.info(
            f"自动引擎：{role['name']} 改用 {_engine_name(key)}"
            + (f"（原 {_engine_name(previous)}）" if previous else ""),
            source="dubbing",
            project=project_id,
            role=role["id"],
            engine=key,
            previous=previous,
        )


def add_role(
    service: DubbingService,
    project_id: str,
    payload: dict[str, Any],
    library: LibraryService | None = None,
) -> dict[str, Any]:
    service._project(project_id)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ProducerError("角色要有名字。")
    raw_engine = str(payload.get("engine") or "").strip()
    mode = str(payload.get("mode") or "tts")
    if mode not in _ROLE_MODES:
        raise ProducerError("处理方式只能是配音、变声或原声。")
    engine_auto = raw_engine == ENGINE_AUTO
    engine = (
        service._auto_engine_for(str(payload.get("voice_id") or ""), library)
        if engine_auto
        else raw_engine
    )
    if mode == "rvc":
        # 变声不念文本，也不挑朗读引擎：引擎不是变声那台就换过去。
        engine_auto = False
        engine = engine if service._is_vc_engine(engine) else service._vc_engine_key()
    vc_listing_only = mode == "rvc" and not service._engine_uses_reference(engine)
    role = service.store.add_role(
        project_id,
        name=name,
        mode=mode,
        engine=engine,
        engine_auto=engine_auto,
        voice_id=str(payload.get("voice_id") or ""),
        voice_name=str(payload.get("voice_name") or ""),
        sample_mode="" if vc_listing_only else str(payload.get("sample_mode") or ""),
        sample_file="" if vc_listing_only else str(payload.get("sample_file") or ""),
        params=payload.get("params") or {},
    )
    if engine_auto and not engine:
        CHANNEL.warning(
            f"自动引擎暂无可用：{role['name']} 只有云端或没有实例在跑的引擎，"
            "开始合成时会再选一次。",
            source="dubbing",
            project=project_id,
            role=role["id"],
        )
    CHANNEL.info(
        f"新建角色：{role['name']}",
        source="dubbing",
        project=project_id,
        role=role["id"],
        engine=role["engine"],
        auto=engine_auto,
        voice=role["voice_id"],
    )
    return role


def update_role(
    service: DubbingService,
    project_id: str,
    role_id: str,
    payload: dict[str, Any],
    library: LibraryService | None = None,
) -> dict[str, Any]:
    service._project(project_id)
    role = service.store.role(role_id)
    if role is None or role["project_id"] != project_id:
        raise ProducerError("找不到这个角色。")
    fields = {
        key: payload[key]
        for key in (
            "name",
            "mode",
            "engine",
            "voice_id",
            "voice_name",
            "sample_mode",
            "sample_file",
            "params",
        )
        if key in payload
    }
    if "mode" in fields:
        mode = str(fields["mode"] or "")
        if mode not in _ROLE_MODES:
            raise ProducerError("处理方式只能是配音、变声或原声。")
        fields["mode"] = mode
    if "engine" in fields:
        raw_engine = str(fields["engine"] or "").strip()
        if raw_engine == ENGINE_AUTO:
            fields["engine_auto"] = True
            fields["engine"] = service._auto_engine_for(
                str(fields.get("voice_id", role.get("voice_id")) or ""),
                library,
                preferred=str(role.get("engine") or ""),
            )
        else:
            fields["engine_auto"] = False
            fields["engine"] = raw_engine
    elif role.get("engine_auto") and "voice_id" in fields:
        # 自动角色换了音色：候选引擎跟着音色变，当场再选一次（原来那台还在就继续用）。
        fields["engine"] = service._auto_engine_for(
            str(fields["voice_id"] or ""),
            library,
            preferred=str(role.get("engine") or ""),
        )
    prev_mode = str(role.get("mode") or "")
    next_role_mode = str(fields.get("mode", prev_mode) or "")
    prev_engine = str(role.get("engine") or "")
    candidate_engine = str(fields.get("engine", prev_engine) or "")
    if prev_mode != next_role_mode and (
        prev_mode == "rvc" or next_role_mode == "rvc"
    ):
        # 同一台既做配音又做零样本变声的引擎（如 CosyVoice3）切模式时，
        # 绑定的本地音色样例仍然有效，不必清空；不同体系才清空旧音色与引擎。
        same_ref_engine = (
            candidate_engine == prev_engine
            and service._is_vc_engine(prev_engine)
            and service._engine_uses_reference(prev_engine)
        )
        if not same_ref_engine:
            if "voice_id" not in fields:
                fields["voice_id"] = ""
            if "voice_name" not in fields:
                fields["voice_name"] = ""
            if (
                prev_mode == "rvc"
                and next_role_mode != "rvc"
                and "engine" not in fields
                and service._is_vc_engine(prev_engine)
            ):
                fields["engine"] = ""
                fields["engine_auto"] = False
    if next_role_mode == "rvc":
        # 变声角色：引擎必须是变声引擎；在「引擎清单式变声（RVC）」与「参考音频式
        # 零样本变声（CosyVoice3）」之间切换引擎时，旧音色属于另一套体系，一并清空。
        target_engine = str(fields.get("engine", prev_engine) or "")
        if not service._is_vc_engine(target_engine):
            target_engine = service._vc_engine_key()
            fields["engine"] = target_engine
            fields["engine_auto"] = False
        if (
            prev_mode == "rvc"
            and prev_engine
            and target_engine != prev_engine
            and service._engine_uses_reference(prev_engine)
            != service._engine_uses_reference(target_engine)
        ):
            if "voice_id" not in fields:
                fields["voice_id"] = ""
            if "voice_name" not in fields:
                fields["voice_name"] = ""
        if not service._engine_uses_reference(target_engine):
            fields["sample_mode"] = ""
            fields["sample_file"] = ""
    if "sample_mode" in fields:
        mode = str(fields["sample_mode"] or "")
        if mode not in {"", "emotion", "fixed"}:
            raise ProducerError("样例策略只能是按情绪匹配或固定样例。")
        fields["sample_mode"] = mode
    next_mode = str(fields.get("sample_mode", role.get("sample_mode")) or "")
    if "sample_file" in fields:
        fields["sample_file"] = str(fields["sample_file"] or "")
    if next_mode != "fixed":
        # 不用固定样例时留着旧文件名只会让下一次换成固定样例时误用它。
        fields["sample_file"] = ""
    elif "sample_file" in fields and not fields["sample_file"]:
        raise ProducerError("选择固定样例时，要指定用哪一条样例。")
    service.store.update_role(role_id, **fields)
    updated = service.store.role(role_id)
    assert updated is not None
    if {"mode", "engine", "voice_id", "params", "sample_mode", "sample_file"} & set(
        fields
    ):
        # 处理方式从配音改回原声（或反过来）也会改变成片，但不需要逐段改状态；
        # 用一个项目级时间把混音与成片标成过期。
        service.store.touch(project_id)
    if {"engine", "voice_id", "params", "sample_mode", "sample_file"} & set(fields):
        # 换了音色或样例：这个角色名下的段落都要重配。但**换回来**时旧产物仍然
        # 算数——合成键逐段对，且文件还在，才算「已配音」，与创作页同一条判据。
        roles = service.store.roles(project_id)
        folder = service.folder(project_id)
        identity = service._identity_for(str(updated.get("engine") or ""))
        source_stamp = (
            service._source_stamp(project_id) if updated["mode"] == "rvc" else ""
        )
        restored = 0
        for cue in service.store.cues(project_id):
            if not cue["audio"]:
                continue
            owner = role_of(cue, roles)
            if owner is None or owner["id"] != role_id:
                continue
            same = (
                service._key_matches(
                    cue, updated, identity=identity, source_stamp=source_stamp
                )
                and (folder / cue["audio"]).is_file()
            )
            service.store.update_cue(cue["id"], state="ready" if same else "stale")
            restored += 1 if same else 0
        if restored:
            CHANNEL.info(
                f"恢复旧配音：{_role_text(updated)} 的 {restored} 段与新音色重新对上，"
                "不需要重配。",
                source="dubbing",
                project=project_id,
                role=role_id,
            )
    CHANNEL.info(
        f"更新角色：{updated['name']} · {updated['mode']}"
        + (f" · {_role_text(updated)}" if updated["voice_id"] else "")
        + (
            f" · 样例 {_sample_text(updated)}"
            if updated["voice_id"] and updated.get("sample_mode")
            else ""
        ),
        source="dubbing",
        project=project_id,
        role=role_id,
        mode=updated["mode"],
        engine=updated["engine"],
        voice=updated["voice_id"],
        sample_mode=updated.get("sample_mode", ""),
        sample_file=updated.get("sample_file", ""),
        fields=sorted(fields),
    )
    return updated


def delete_role(service: DubbingService, project_id: str, role_id: str) -> None:
    service._project(project_id)
    role = service.store.role(role_id)
    if role is None or role["project_id"] != project_id:
        raise ProducerError("找不到这个角色。")
    affected = service.store.delete_role(role_id)
    roles = service.store.roles(project_id)
    folder = service.folder(project_id)
    identities: dict[str, str] = {}
    restored = 0
    for cue_id in affected:
        cue = service.store.cue(cue_id)
        if cue is None or not cue["audio"]:
            continue
        owner = role_of(cue, roles)
        engine_key = str((owner or {}).get("engine") or "")
        if engine_key not in identities:
            identities[engine_key] = service._identity_for(engine_key)
        same = bool(
            owner
            and service._key_matches(cue, owner, identity=identities[engine_key])
            and (folder / cue["audio"]).is_file()
        )
        service.store.update_cue(cue["id"], state="ready" if same else "stale")
        restored += 1 if same else 0
    CHANNEL.info(
        f"删除角色：{role['name']} · {len(affected)} 段退回旁白"
        + (f" · {restored} 段沿用旧配音" if restored else ""),
        source="dubbing",
        project=project_id,
        role=role_id,
        cues=len(affected),
        restored=restored,
    )
