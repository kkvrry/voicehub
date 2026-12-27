"""引擎设置、音色通道、保存目录与识别引擎配置内部模块。

由 :mod:`app.usecase.engines` 组合调用，负责：

- 引擎配置/设置校验异常与容错读取（:func:`_tolerant`、:func:`_invalid_settings_message`）；
- 密钥解密/掩码与保存（DPAPI 加密写入、空串不改、``_clear``、``_reset``）；
- 音色通道与页面分区表（:func:`channel_of`、:func:`channel_payload`、:func:`page_sections`、:func:`save_channel_for`）；
- 引擎保存目录与迁移预览（:func:`output_info`、:func:`save_output_dir_for`、:func:`preview_output_dir_for`）；
- 识别引擎配置读写与界面载荷（:func:`require_asr_engine`、:func:`asr_settings_for`、:func:`save_asr_settings`、:func:`save_asr_settings_for`、:func:`asr_payload`）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.domain.channel import (
    VoiceChannel,
    allowed_modes,
    as_payload,
    default_channel,
    resolve_channel,
)
from app.engines.asr_base import AsrEngine
from app.engines.base import SECTION_LABELS, EnginePlugin
from app.engines.registry import detect_asr_engine, list_asr_engines
from app.infra import archive
from app.infra import migrate as migrate_mod
from app.infra import secrets as secret_store
from app.infra.config import load_config, update_config

__all__ = [
    "AsrConfigError",
    "EngineConfigError",
    "EngineSettingsError",
    "asr_payload",
    "asr_settings_for",
    "build_settings_payload",
    "channel_of",
    "channel_payload",
    "engine_identity",
    "output_info",
    "page_sections",
    "preview_output_dir_for",
    "require_asr_engine",
    "save_asr_settings",
    "save_asr_settings_for",
    "save_channel_for",
    "save_output_dir_for",
    "save_settings_for",
    "settings_for",
]


class EngineConfigError(Exception):
    """引擎配置/调用相关的用例错误——api 层翻成 400/404，``str(exc)`` 是可读说明。"""


class AsrConfigError(EngineConfigError):
    """识别引擎的配置错误。与合成引擎同一个口径（同一张错误表）。"""


class EngineSettingsError(Exception):
    """设置值不合法：保存时直接拒绝，不静默回落到默认值。

    刻意**不**继承 :class:`EngineConfigError`：后者在 api 层是 404
    ``engine_not_found``，在用例层还有 ``except`` 把它当成「这台引擎没装」。
    值不合法是另一回事，混进去会被当成「引擎不存在」吞掉。
    """


# --------------------------------------------------------------------------- #
# 配置校验、密钥解密与掩码
# --------------------------------------------------------------------------- #


def _tolerant(schema: type[BaseModel], stored: dict[str, Any]) -> BaseModel:
    """把存下的字典读成模型：坏字段丢掉、其余保留，不让整台引擎读不出配置。"""
    known = {k: v for k, v in (stored or {}).items() if k in schema.model_fields}
    try:
        return schema(**known)
    except ValidationError:
        good: dict[str, Any] = {}
        for name, value in known.items():
            try:
                schema.model_validate({name: value})
            except ValidationError:
                continue
            good[name] = value
        return schema(**good)


def _invalid_settings_message(schema: type[BaseModel], exc: ValidationError) -> str:
    """把第一条校验失败翻成一句中文，别把 pydantic 的英文原话丢给界面。"""
    errors = exc.errors()
    if not errors:
        return "设置未保存：值不合法。"
    first = errors[0]
    loc = first.get("loc") or ()
    name = str(loc[-1]) if loc else ""
    field = schema.model_fields.get(name)
    hints = (field.json_schema_extra or {}) if field else {}
    label = str(hints.get("label") or name or "设置")
    ctx = first.get("ctx") or {}
    kind = str(first.get("type") or "")
    if kind == "greater_than":
        rule = f"须大于 {ctx.get('gt')}"
    elif kind == "greater_than_equal":
        rule = f"不能小于 {ctx.get('ge')}"
    elif kind == "less_than_equal":
        rule = f"不能大于 {ctx.get('le')}"
    elif kind in ("float_type", "int_type", "float_parsing", "int_parsing"):
        rule = "须填数字"
    else:
        rule = "值不合法"
    return f"设置未保存：「{label}」{rule}。"


def _stored(engine: EnginePlugin | AsrEngine) -> dict[str, Any]:
    """配置段 → 可交给插件的字典：机密字段先解密，旧明文原样通过。"""
    raw = load_config().engines.get(engine.key) or {}
    return secret_store.reveal_fields(raw, engine.secret_fields())


def settings_for(engine: EnginePlugin) -> BaseModel:
    """这台插件实例的当前配置。认实例不认 key：便于测试注入自定义引擎。"""
    return _tolerant(engine.settings_schema(), _stored(engine))


def engine_identity(engine: EnginePlugin | None) -> str:
    """引擎侧"换了这个就该重做"的身份：插件版本 + 模型 / 后端（有就带上）。

    并发、超时、目录这些设置**不进**身份：它们不改变声音，进去只会让整本书
    白白重做。字段名是跨引擎的常识名（各家设置模型里叫 model / backend 的那个），
    拿不到就只按插件版本算。合成缓存键共用这一处，生产方不再各写一份。
    """
    if engine is None:
        return ""
    try:
        cfg = settings_for(engine)
    except Exception:  # noqa: BLE001 - 读不出配置不该挡住生成计划
        cfg = None
    model = ""
    for name in ("model", "model_id", "model_name", "backend"):
        value = getattr(cfg, name, "") if cfg is not None else ""
        if isinstance(value, str) and value.strip():
            model = value.strip()
            break
    version = str(getattr(engine, "version", "") or "")
    return f"{version}|{model}" if model else version


def _mask(engine: EnginePlugin | AsrEngine, model: BaseModel) -> dict[str, Any]:
    secrets = engine.secret_fields()
    data = model.model_dump()
    for name in secrets:
        if name in data:
            data[name] = ""
    return data


def _needs_key(engine: EnginePlugin | AsrEngine, cfg: BaseModel) -> bool:
    """这条「未就绪」是不是只差密钥？

    界面据此不再重复一句"还没填 API Key"——头上的「未就绪」徽标已经说了；
    而缺模型、缺依赖这类原因仍然要摆出来（那不是一眼能看出来的）。
    """
    secrets = engine.secret_fields()
    return bool(secrets) and not any(
        str(getattr(cfg, name, "") or "").strip() for name in secrets
    )


# --------------------------------------------------------------------------- #
# 音色通道与页面分区
# --------------------------------------------------------------------------- #


def channel_of(engine: EnginePlugin) -> VoiceChannel:
    """这台引擎生效中的音色通道：默认值由能力推导，再被 ``channels[key]`` 覆盖。"""
    caps = engine.capabilities()
    default = default_channel(
        voice_listing=caps.voice_listing, reference_audio=caps.reference_audio
    )
    allowed = allowed_modes(
        voice_listing=caps.voice_listing, reference_audio=caps.reference_audio
    )
    stored = load_config().channels.get(engine.key) or {}
    return resolve_channel(default, allowed, stored)


def channel_payload(engine: EnginePlugin) -> dict[str, Any]:
    """通道 → 下发给界面的那一包（标签、说明、默认值、可选项齐全）。"""
    caps = engine.capabilities()
    default = default_channel(
        voice_listing=caps.voice_listing, reference_audio=caps.reference_audio
    )
    allowed = allowed_modes(
        voice_listing=caps.voice_listing, reference_audio=caps.reference_audio
    )
    stored = load_config().channels.get(engine.key) or {}
    return as_payload(resolve_channel(default, allowed, stored), default=default, allowed=allowed)


def page_sections(engine: EnginePlugin) -> list[dict[str, Any]]:
    """引擎页面的分区表——页签由它出，前端不认识任何引擎与能力键。

    两处补充/过滤：「音色」块的说明由生效通道填；插件声明的分区键必须在
    :data:`~app.engines.base.SECTION_LABELS` 里，画不出的键丢掉。
    ``meta`` 原样下发（克隆/设计各用哪个模型之类，由插件声明）。
    """
    channel = channel_payload(engine)
    out: list[dict[str, Any]] = []
    for section in engine.ui_sections():
        if section.key not in SECTION_LABELS:
            continue
        note = channel["mode_note"] if section.key == "voices" else section.note
        out.append(
            {
                "key": section.key,
                "label": section.label,
                "note": note,
                "meta": dict(section.meta or {}),
            }
        )
    return out


def save_channel_for(engine: EnginePlugin, patch: dict[str, Any]) -> dict[str, Any]:
    """改这台引擎的音色通道。空串 / 缺 ``mode`` = 回到默认（删掉该段配置）。

    越界的模式丢回默认而非报错：能力是上限，回落是唯一安全结果。
    """
    key = engine.key
    caps = engine.capabilities()
    allowed = allowed_modes(
        voice_listing=caps.voice_listing, reference_audio=caps.reference_audio
    )
    default = default_channel(
        voice_listing=caps.voice_listing, reference_audio=caps.reference_audio
    )
    channel = resolve_channel(default, allowed, patch or {})

    def _apply_channel(cfg: Any) -> None:
        channels = dict(cfg.channels)
        if channel == default:
            # 写回默认 = 不留这一段：留着"与默认一样"的段，改默认值时会成为看不见的钉子。
            channels.pop(key, None)
        else:
            channels[key] = {
                "mode": channel.mode,
                "scope": channel.scope,
            }
        cfg.channels = channels

    update_config(_apply_channel)
    return channel_payload(engine)


# --------------------------------------------------------------------------- #
# 引擎保存目录与迁移预览
# --------------------------------------------------------------------------- #


def output_info(key: str, label: str) -> dict[str, Any]:
    """这台引擎的音色保存目录。``custom=False`` 时回默认位置，``default`` 供"恢复默认"显示。"""
    return {
        "dir": str(archive.engine_root(key, label, create=False)),
        "custom": bool(archive.configured_dirs().get(key)),
        "default": str(archive.default_root() / archive.safe_segment(label)),
    }


def save_output_dir_for(
    engine: EnginePlugin, directory: str, *, migrate: bool = False
) -> dict[str, Any]:
    """改这台引擎的保存目录。空串 = 回到默认（全局根下的引擎子目录）。

    不校验目录存在（可能在未挂载的移动盘上），与扫描根同口径。

    :param migrate: 把旧目录内容搬到新目录；默认不搬（改配置不该挪用户文件），
        界面保存前用 :func:`preview_output_dir_for` 询问。搬完不删旧目录本身。
    """
    key = engine.key
    cleaned = (directory or "").strip()
    previous = output_info(key, engine.label)["dir"]  # 改之前那个"生效值"

    def _apply_output(cfg: Any) -> None:
        outputs = dict(cfg.engine_outputs)
        if cleaned:
            outputs[key] = cleaned
        else:
            outputs.pop(key, None)
        cfg.engine_outputs = outputs

    update_config(_apply_output)
    info = output_info(key, engine.label)

    moved: dict[str, Any] | None = None
    if migrate and previous and previous != info["dir"]:
        plan = migrate_mod.plan_move(Path(previous), Path(info["dir"]))
        if plan.entries:
            moved = asdict(migrate_mod.apply_move(plan))
    info = output_info(key, engine.label)
    info["moved"] = moved
    # 旧目录还在时一并给出：用户须知道旧文件去哪了、还留没留。
    info["previous_dir"] = previous if previous and previous != info["dir"] else ""
    return info


def preview_output_dir_for(engine: EnginePlugin, directory: str) -> dict[str, Any]:
    """保存前预览：这次改动要不要搬东西（不碰文件）。没有可搬的则静默保存。"""
    key = engine.key
    previous = output_info(key, engine.label)["dir"]
    cleaned = (directory or "").strip()
    target = cleaned or str(archive.default_root() / archive.safe_segment(engine.label))
    if not previous or previous == target:
        return {"needed": False, "reason": ""}
    plan = migrate_mod.plan_move(Path(previous), Path(target))
    return {
        "needed": not plan.empty,
        "reason": plan.note,
        "source": plan.source,
        "target": plan.target,
        "entries": plan.entries,
        "audio": plan.audio,
        "bytes": plan.bytes,
    }


# --------------------------------------------------------------------------- #
# 配置落盘（合成与识别共用）
# --------------------------------------------------------------------------- #


def save_settings_for(
    plugin: EnginePlugin | AsrEngine,
    patch: dict[str, Any],
    *,
    after_apply: Callable[[Any], None] | None = None,
) -> BaseModel:
    """合成与识别共用的那份保存逻辑：**规则只写一遍**（掩码、清空、恢复默认）。"""
    schema = plugin.settings_schema()
    secrets = plugin.secret_fields()

    body = dict(patch or {})
    reset = bool(body.pop("_reset", False))
    cleared = {name for name in (body.pop("_clear", None) or []) if name in secrets}

    stored = _stored(plugin)
    if reset:
        # 只留机密：其余字段从字典里消失 → pydantic 用插件声明的默认值补齐。
        stored = {name: value for name, value in stored.items() if name in secrets}
    clean: dict[str, Any] = {}
    for name, value in body.items():
        if name not in schema.model_fields:
            continue  # 不认识的键直接丢
        if name in secrets and name not in cleared and isinstance(value, str) and not value.strip():
            continue
        clean[name] = value
    for name in sorted(cleared):
        clean[name] = ""

    # 插件可以在合并之前把某些字段带过去：换了模型版本，采样参数该按那一版的
    # 推荐值走（见 GptSovitsEngine.reconcile_settings）。识别引擎没有这个钩子。
    reconcile = getattr(plugin, "reconcile_settings", None)
    if callable(reconcile):
        clean = dict(reconcile(clean, stored))

    # 读可以回落（历史脏配置不该让整台引擎读不出来），写不能回落：
    # 存进去的值必须过校验，否则界面提示「已保存」却悄悄用了默认值。
    #
    # 但严格只对**这次提交的字段**：旧版本按旧约束写下的值（比如 timeout 还没有
    # gt 约束时存的 0）不该让人改别的设置也寸步难行，还报一个他没碰过的字段。
    merged = {**stored, **clean}
    try:
        model = schema.model_validate(merged)
    except ValidationError as exc:
        broken = {str(error["loc"][-1]) for error in exc.errors() if error.get("loc")}
        if broken & set(clean):
            raise EngineSettingsError(_invalid_settings_message(schema, exc)) from exc
        model = _tolerant(schema, merged)
    sealed = secret_store.seal_fields(model.model_dump(), secrets)

    def _apply_settings(cfg: Any) -> None:
        cfg.engines[plugin.key] = sealed
        if after_apply is not None:
            after_apply(cfg)

    update_config(_apply_settings)
    return model


def build_settings_payload(
    engine: EnginePlugin,
    cfg: BaseModel,
    *,
    key: str,
    note: str,
    enabled: bool,
    running: bool,
    available: bool,
    common: set[str],
    pull: dict[str, Any],
) -> dict[str, Any]:
    """把引擎描述、掩码值、通道、分区、拉取与保存目录拼成界面整包。"""
    data = engine.describe(cfg)
    # 通用的排在前（稳定排序，各组内部仍按 MARKS 次序）。
    data["marks"] = sorted(
        ({**row, "common": row["name"] in common} for row in data.get("marks") or ()),
        key=lambda row: not row["common"],
    )
    return {
        **data,
        "values": _mask(engine, cfg),
        # 是否已启用：界面的开关照它画，不自己比对清单。
        "enabled": enabled,
        "secrets_set": [name for name in sorted(engine.secret_fields()) if getattr(cfg, name, "")],
        "ready": not note,
        # 此刻有没有对应模型在跑；云引擎与自建服务不经过 audio.cpp，仍按 ready 判断。
        "running": running,
        # 单一可用性判据：云端看就绪，本地还要实例在跑。
        "available": available,
        "note": note,
        # 只差密钥：界面不再复述一句提示（徽标已经说了）。
        "needs_key": _needs_key(engine, cfg),
        # 音色通道（音色从哪来、怎么供），随这一包下发。
        "channel": channel_payload(engine),
        # 页面分区表，页签由它出。
        "page": {"sections": page_sections(engine)},
        # 拉取清单那一屏：哪些字段属于「拉取」（画在音色页、不进设置页）+ 进度。
        "pull": pull,
        # 音色保存目录：框架给的，不属于插件的 settings_schema，装了即有。
        "output": output_info(key, engine.label),
    }


# --------------------------------------------------------------------------- #
# 识别引擎（音频 → 文字）：发现、配置、状态
#
# 与合成引擎**共享的只有这三件事**：发现（同一批目录）、配置（同一份
# ``config.engines``，同一套掩码/恢复默认规则）、界面自描述的形状。
# 能力与调用入口各走各的：识别没有音色、没有参数映射表。
# --------------------------------------------------------------------------- #


def require_asr_engine(key: str) -> AsrEngine:
    engine = detect_asr_engine(key)
    if engine is None:
        raise AsrConfigError(
            f"识别引擎 {key} 不存在。可用引擎："
            f"{'、'.join(sorted(list_asr_engines())) or '（无）'}。"
        )
    return engine


def asr_settings_for(engine: AsrEngine) -> BaseModel:
    """这台识别引擎的当前配置（认实例不认 key，便于测试注入）。"""
    return _tolerant(engine.settings_schema(), _stored(engine))


def save_asr_settings(key: str, patch: dict[str, Any]) -> BaseModel:
    """保存识别引擎配置；语义与 :func:`app.usecase.engines.save_engine_settings` 完全一致。"""
    return save_settings_for(require_asr_engine(key), patch)


def save_asr_settings_for(engine: AsrEngine, patch: dict[str, Any]) -> BaseModel:
    """按**实例**保存（与 :func:`asr_settings_for` 对称）：调用方已经拿到那台了。"""
    return save_settings_for(engine, patch)


def asr_payload(engine: AsrEngine) -> dict[str, Any]:
    """给界面的一条识别引擎：描述 + 掩码后的当前值 + 就绪说明。"""
    cfg = asr_settings_for(engine)
    note = engine.readiness(cfg)
    return {
        **engine.describe(),
        "values": _mask(engine, cfg),
        "secrets_set": [
            name for name in sorted(engine.secret_fields()) if getattr(cfg, name, "")
        ],
        "ready": not note,
        "note": note,
        "needs_key": _needs_key(engine, cfg),
    }
