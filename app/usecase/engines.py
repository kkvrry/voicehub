"""引擎用例门面：启停管理、音色路由、状态汇总，并组合配置与平台清单内部模块。

内部拆分（单向 DAG，无循环依赖）：
- :mod:`app.usecase.engines_settings`：设置容错校验、DPAPI 密钥加解密与掩码、音色通道、
  页面分区表、保存目录与迁移预览、识别引擎配置；
- :mod:`app.usecase.engines_catalog`：平台音色清单查询与刷新、试听分批并发落盘、
  分页拉取进度持久化、音色清除与克隆/设计入库。

密钥口径：存 = Windows DPAPI（当前用户）加密后写入本机 config.json，拷走文件也解不开；
读 = 先解密再校验，``GET`` 掩码为空串并另给 ``secrets_set``；
写 = 掩码字段提交空串表示不改。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.domain.credential import DESIGN, PLATFORM, REFERENCE, credential_of
from app.domain.marks import mark_groups
from app.domain.request_spec import ENGINE_AUTO
from app.engines.asr_base import AsrEngine
from app.engines.base import (
    KIND_CLOUD,
    KIND_LABELS,
    ORPHAN_LABEL,
    CloneRequest,
    EnginePlugin,
    VoiceMeta,
)
from app.engines.registry import (
    detect_asr_engine,  # noqa: F401 - 兼容导出
    detect_engine,
    list_asr_engines,  # noqa: F401 - 兼容导出
    list_engines,
)
from app.infra.config import load_config, update_config
from app.infra.loghub import CHANNEL
from app.usecase.engines_catalog import (
    _MAX_SAMPLE_BYTES,  # noqa: F401 - 兼容半私有导出
    _PREVIEW_BATCH,  # noqa: F401 - 兼容半私有导出
    _local_voice_items,  # noqa: F401 - 兼容半私有导出
    _pending_previews,  # noqa: F401 - 兼容半私有导出
    _pull_payload,
    _pull_progress,  # noqa: F401 - 兼容半私有导出
    _remember_pull,  # noqa: F401 - 兼容半私有导出
    _save_previews,  # noqa: F401 - 兼容半私有导出
    clear_engine_voices_for,
    clone_voice_for,
    count_voices_for,
    engine_voices_for,
    refresh_voices_for,
)
from app.usecase.engines_settings import (
    AsrConfigError,
    EngineConfigError,
    EngineSettingsError,
    _invalid_settings_message,  # noqa: F401 - 兼容半私有导出
    _mask,  # noqa: F401 - 兼容半私有导出
    _needs_key,
    _stored,
    _tolerant,
    asr_payload,
    asr_settings_for,
    build_settings_payload,
    channel_of,
    channel_payload,
    engine_identity,
    output_info,
    page_sections,
    preview_output_dir_for,
    require_asr_engine,
    save_asr_settings,
    save_asr_settings_for,
    save_channel_for,
    save_output_dir_for,
    save_settings_for,
    settings_for,
)
from app.usecase.live_models import live_engine_keys

__all__ = [
    "ENGINE_AUTO",
    "AsrConfigError",
    "EngineConfigError",
    "EngineSettingsError",
    "active_engines",
    "asr_payload",
    "asr_settings_for",
    "auto_engine_keys",
    "catalog_payload",
    "channel_of",
    "clear_engine_voices",
    "clone_voice",
    "count_voices",
    "enabled_keys",
    "engine_entries",
    "engine_identity",
    "engine_settings",
    "engine_voices",
    "is_auto_engine",
    "is_enabled",
    "marks_payload",
    "output_info",
    "page_sections",
    "preview_engine_output_dir",
    "refresh_voices",
    "require_active_engine",
    "require_asr_engine",
    "save_asr_settings",
    "save_asr_settings_for",
    "save_engine_channel",
    "save_engine_output_dir",
    "save_engine_settings",
    "set_engine_enabled",
    "settings_payload",
]


# --------------------------------------------------------------------------- #
# 发现、启用与停用
#
# 发现到一台插件不等于它要出现在界面上：左栏、生成页、生产方的候选都只认"已启用"。
# 未启用的仍留在适配清单里（``/engines/catalog``），可以随时添加。
# --------------------------------------------------------------------------- #


def require_engine(key: str) -> EnginePlugin:
    """按 key 取插件，**不看启停**：适配清单、图标、启停本身都要够得到停用的那台。"""
    engine = detect_engine(key)
    if engine is None:
        usable = "、".join(sorted(enabled_keys() & set(list_engines()))) or "（无）"
        raise EngineConfigError(f"引擎 {key} 不存在。已启用引擎：{usable}。")
    return engine


def enabled_keys() -> set[str]:
    """已启用的引擎 key。**唯一一处**回答"这台现在算不算在用"。

    配置里没有这个字段（升级前写的 config.json）时按"用过的"推导：有配置段、
    有通道、有保存目录、是当前识别引擎，都算用过。推导结果不写盘——读配置不该改配置；
    用户第一次启停时才会落下明确的清单。
    """
    config = load_config()
    available = set(list_engines())
    stored = config.engines_enabled
    if stored is not None:
        # ``[]`` 是"真的都停用了"，与"没写过这个字段"必须分开（见 Config.engines_enabled）。
        return {key for key in stored if key in available}
    used = set(config.engines) | set(config.channels) | set(config.engine_outputs)
    if config.asr_engine:
        used.add(config.asr_engine)
    return used & available


def is_enabled(key: str) -> bool:
    return (key or "").strip() in enabled_keys()


def active_engines() -> dict[str, EnginePlugin]:
    """已启用的合成引擎（``key`` → 实例），按 key 排序。

    **界面与调用的唯一入口**：凡是要"这台能不能用"的地方都走它，而不是 ``list_engines``。
    """
    engines = list_engines()
    enabled = enabled_keys()
    return {key: engine for key, engine in engines.items() if key in enabled}


def require_active_engine(key: str) -> EnginePlugin:
    """按 key 取一台**已启用**的引擎；不存在与未启用分开说。"""
    engine = require_engine(key)
    if not is_enabled(engine.key):
        raise EngineConfigError(
            f"引擎 {engine.label} 未启用。在「引擎」页把它打开后再用。"
        )
    return engine


def set_engine_enabled(key: str, enabled: bool) -> dict[str, Any]:
    """启用 / 停用一台引擎。配置与库内音色都不动——停用只是不再出现。"""
    engine = require_engine(key)

    def _apply(cfg: Any) -> None:
        keys = enabled_keys()
        if enabled:
            keys.add(engine.key)
        else:
            keys.discard(engine.key)
        cfg.engines_enabled = sorted(keys)

    updated = update_config(_apply)
    keys = set(updated.engines_enabled or [])
    CHANNEL.info(
        f"{'已启用' if enabled else '已停用'}引擎：{engine.label}",
        source="engines",
        engine=engine.key,
    )
    return {"key": engine.key, "label": engine.label, "enabled": engine.key in keys}


def _facts(engine: EnginePlugin) -> tuple[BaseModel, Any, str]:
    """一台引擎的"当前状态"三件套：配置、能力、未就绪原因。

    清单、左栏、选项表要的都是这三样，形状不同但取法一字不差；写三遍就是三处
    会各自漂移的地方（改一处忘两处，界面就会互相矛盾）。
    """
    cfg = _tolerant(engine.settings_schema(), _stored(engine))
    return cfg, engine.capabilities(), engine.readiness(cfg)


def _available(kind: str, ready: bool, running: bool) -> bool:
    """此刻能不能合成：云端填了 Key（就绪）即可，本地还得 audio.cpp 上有实例在跑。

    ``ready`` 与 ``running`` 各说各的，谁都不改；这里只把它们按部署形态合起来，
    给界面一个"此刻可用"的单一判据。云引擎没有常驻实例、``running`` 恒假，
    所以只认 ``ready``；本地引擎光填了地址还不够，实例没起就是不能用。
    """
    return ready and (kind == KIND_CLOUD or running)


def engine_settings(key: str) -> tuple[EnginePlugin, BaseModel]:
    """``key`` → （插件，它的配置模型）。**读不出来也返回默认值**，不抛。"""
    engine = require_engine(key)
    return engine, settings_for(engine)


# --------------------------------------------------------------------------- #
# 音色路由与自动选引擎
# --------------------------------------------------------------------------- #


def _engines_for(engines: dict[str, EnginePlugin], voice: Any) -> list[str]:
    """一条音色能落到 ``engines`` 里的哪几台（按 key 顺序）。**唯一一处**这个循环。"""
    source = str(voice.source or "")
    out: list[str] = []
    for key, engine in engines.items():
        caps = engine.capabilities()
        cred = credential_of(voice, engine_key=key)
        if cred == REFERENCE:
            usable = bool(caps.reference_audio)
        elif cred == DESIGN:
            usable = bool(caps.voice_design)
        elif cred == PLATFORM:
            usable = key == source  # 预置音色只回自己的平台：那个 id 只有它认
        else:
            usable = False
        if usable:
            out.append(key)
    return out


def engines_for_voice(voice: Any) -> list[str]:
    """这条音色能被哪些引擎用。

    判据来自 :func:`app.domain.credential.credential_of`：一种凭据对应一项能力，
    凭据为空（:data:`~app.domain.credential.NONE`）就不出现在这里。不看就绪状态：
    "能不能用"是路由问题，"配没配好"是界面该灰掉的另一件事。
    """
    return _engines_for(active_engines(), voice)


def engines_for_voices(voices: list[Any]) -> list[list[str]]:
    """一批音色各自能落到哪几台引擎（与 :func:`engines_for_voice` 同一判据）。

    列表接口一页几千行，逐行问等于逐行 ``load_config`` + ``capabilities()`` +
    ``N × M`` 次凭据判定。这里把已启用引擎与能力集合一次算好；对每条音色按
    :func:`credential_of` 最多判两次（归属引擎 + 跨平台哨兵），与逐台调用严格等价。
    """
    engines = active_engines()
    if not engines:
        return [[] for _ in voices]
    order = tuple(engines)
    ref_set = frozenset(
        key for key, engine in engines.items() if engine.capabilities().reference_audio
    )
    design_set = frozenset(
        key for key, engine in engines.items() if engine.capabilities().voice_design
    )
    ref_list = [key for key in order if key in ref_set]
    design_list = [key for key in order if key in design_set]
    # 任意音色对全部非归属引擎（engine_key != source）的 credential_of 返回值相同。
    other_sentinel = "\x00"
    out: list[list[str]] = []
    for voice in voices:
        source = str(voice.source or "")
        other_cred = credential_of(voice, engine_key=other_sentinel)
        if source not in engines or (own_cred := credential_of(voice, engine_key=source)) == other_cred:
            if other_cred == REFERENCE:
                out.append(list(ref_list))
            elif other_cred == DESIGN:
                out.append(list(design_list))
            else:
                out.append([])
            continue
        row: list[str] = []
        for key in order:
            cred = own_cred if key == source else other_cred
            if cred == REFERENCE:
                if key in ref_set:
                    row.append(key)
            elif cred == DESIGN:
                if key in design_set:
                    row.append(key)
            elif cred == PLATFORM and key == source:
                row.append(key)
        out.append(row)
    return out


def is_auto_engine(key: str) -> bool:
    """这个引擎键是不是「自动」。"""
    return (key or "").strip() == ENGINE_AUTO


def auto_engine_keys(
    voice: Any | None = None, engines: dict[str, EnginePlugin] | None = None
) -> list[str]:
    """「自动」此刻能选的引擎，按优先级（引擎 key 顺序）排好。

    判据与实时对话的自动档一致，只是从服务端算：

    - 只在**已启用**的引擎里挑；
    - 只挑**此刻可用**的：本地引擎要有实例在跑（与界面绿点同一个 ``available``），
      云端按量计费，不参与自动——不能替用户悄悄花钱；
    - 给了音色就只在这条音色能落的引擎里挑（:func:`engines_for_voice`），
      否则平台音色会被派给一台不认识它的引擎。

    :param engines: 候选集合；不传 = 当前已启用的引擎（测试注入时用）。
    """
    pool = engines if engines is not None else active_engines()
    keys = _engines_for(pool, voice) if voice is not None else list(pool)
    if not keys:
        return []
    live = live_engine_keys(keys)
    out: list[str] = []
    for key in keys:
        engine = pool.get(key)
        if engine is None:
            continue
        _cfg, caps, note = _facts(engine)
        if caps.kind == KIND_CLOUD:
            continue
        if _available(caps.kind, not note, key in live):
            out.append(key)
    return out


# --------------------------------------------------------------------------- #
# 语气词标签分组
# --------------------------------------------------------------------------- #


def _mark_sources() -> list[dict[str, Any]]:
    """每台**已启用**引擎声明的标签表（静态事实，与配没配好无关）。

    停用的引擎不参与：「通用」是所有支持语气词的引擎之间的交集，把一台停用的算进去，
    已启用那几台共同的标签会被它挤掉——界面上就会少掉几个其实人人认的标签。

    ``mark_any`` = 这家认任意标签（见 ``EnginePlugin.mark_passthrough``）：通用运算里
    它的支持面按全集算，界面上另给一格自定义输入。
    """
    return [
        {
            "key": key,
            "label": engine.label,
            "mark_map": engine.mark_map(),
            "mark_any": bool(engine.mark_passthrough()),
        }
        for key, engine in active_engines().items()
    ]


def marks_payload() -> dict[str, Any]:
    """语气词标签的跨引擎分组（``GET /api/v1/marks``）。

    单开端点：「通用」是引擎之间的交集，任何一台自己算不出来，且与勾选无关。
    """
    return mark_groups(_mark_sources())


# --------------------------------------------------------------------------- #
# 界面清单、状态包与下拉选项
# --------------------------------------------------------------------------- #


def _status_fields(
    key: str, engine: EnginePlugin, caps: Any, note: str, live: Any
) -> dict[str, Any]:
    """适配清单、左栏与下拉选项共用的引擎状态核心字段。"""
    return {
        "key": key,
        "label": engine.label,
        "kind": caps.kind,
        "kind_label": KIND_LABELS.get(caps.kind, ("", ""))[0],
        "ready": not note,
        # 与 ready 不同维：此刻 audio.cpp 上有没有这台的模型在跑。
        "running": key in live,
        # 单一可用性判据：云端看就绪，本地还要实例在跑。
        "available": _available(caps.kind, not note, key in live),
        "note": note,
        "can_list": caps.voice_listing,
        "can_vc": caps.voice_conversion,
    }


def catalog_payload() -> list[dict[str, Any]]:
    """适配清单：发现到的每一台，带"是否已启用"。供「引擎清单」用。"""
    enabled = enabled_keys()
    live = live_engine_keys()
    out: list[dict[str, Any]] = []
    for key, engine in list_engines().items():
        cfg, caps, note = _facts(engine)
        out.append(
            {
                **_status_fields(key, engine, caps, note, live),
                "kind_note": KIND_LABELS.get(caps.kind, ("", ""))[1],
                # 清单按形态分栏后，每行要回答的是"这一台跟旁边那台差在哪"。
                "intro": engine.intro,
                "promo": engine.promo,
                "icon_url": f"/api/v1/engines/{key}/icon",
                "enabled": key in enabled,
                "needs_key": _needs_key(engine, cfg),
                # 添加前给人看的两条事实：它有没有音色清单、能不能克隆。
                "can_clone": caps.voice_cloning or caps.sample_cloning,
            }
        )
    return out


def settings_payload(key: str, *, common: set[str] | None = None) -> dict[str, Any]:
    """给界面的整包：掩码后的当前值 + 渲染表单要的一切。

    :param common: 哪几条标签是「通用」的（跨引擎交集）。一次要出好几台时由调用方
        算一遍传进来——``/engines`` 一次要出九台，每台都重算就是把同一份交集算九遍，
        而它每次都要读全部引擎的配置。
    """
    engine, cfg = engine_settings(key)
    note = engine.readiness(cfg)
    if common is None:
        common = {row["name"] for row in mark_groups(_mark_sources())["common"]}
    live = live_engine_keys()
    running = key in live
    return build_settings_payload(
        engine,
        cfg,
        key=key,
        note=note,
        enabled=is_enabled(key),
        running=running,
        available=_available(engine.capabilities().kind, not note, running),
        common=common,
        pull=_pull_payload(engine, cfg),
    )


_INACTIVE_ENTRY_FLAGS: dict[str, Any] = {
    "enabled": False,
    "ready": True,
    "running": False,
    "available": False,
    "note": "",
    "can_list": False,
    "can_clone": False,
}


def engine_entries(counts: dict[str, int]) -> list[dict[str, Any]]:
    """左栏「引擎」段：以**已启用**的插件为准（启用了就有一条，0 条也显示），挂上库内计数。

    每行都带 ``enabled``——与适配清单、引擎自描述同一个字段、同一个极性（``True`` 表示
    在用）。另外两种行：``enabled=False`` 且 ``orphan=False``（用户停用了，但库里还有
    它的音色——不出现的话那些音色会凭空消失）与 ``orphan=True``（插件本身已卸载）。
    """
    engines = list_engines()
    enabled = enabled_keys()
    live = live_engine_keys()
    out: list[dict[str, Any]] = []
    for key, engine in engines.items():
        cfg, caps, note = _facts(engine)
        if key not in enabled:
            # 未启用且有遗留音色：只留一行"停用的引擎"，点一下只看它的音色。
            if not counts.get(key):
                continue
            out.append(
                {
                    **_INACTIVE_ENTRY_FLAGS,
                    "source": key,
                    "key": key,
                    "label": engine.label,
                    "orphan": False,
                    "kind": caps.kind,
                    "kind_label": KIND_LABELS.get(caps.kind, ("", ""))[0],
                    "kind_note": "已停用：不参与生成，也不在音色来源里出现。",
                    "icon_url": f"/api/v1/engines/{key}/icon",
                    "total": int(counts[key]),
                    "needs_key": False,
                    "can_vc": caps.voice_conversion,
                    "uses_reference_audio": caps.reference_audio,
                }
            )
            continue
        out.append(
            {
                **_status_fields(key, engine, caps, note, live),
                "source": key,
                "kind_note": KIND_LABELS.get(caps.kind, ("", ""))[1],
                "icon_url": f"/api/v1/engines/{key}/icon",
                "total": int(counts.get(key, 0)),
                # 只差密钥：左栏与面板都不再复述提示。
                "needs_key": _needs_key(engine, cfg),
                # 这台引擎还在（与下面的 orphan 条目相对），界面据此分支显示。
                "orphan": False,
                "enabled": True,
                "can_clone": caps.voice_cloning or caps.sample_cloning,
                # 音色通道（音色从哪来、怎么供），界面照它说话，不自行解释能力布尔。
                "channel": channel_payload(engine),
                # 是否需要参考音频而非音色 id；界面据此决定 0 条音色时的提示。
                "uses_reference_audio": caps.reference_audio,
                # 音色保存目录（框架给的）；其下生成物是普通本地音色，路径供悬停说明。
                "output": output_info(key, engine.label),
            }
        )
    # 库里存在、但没有对应插件的 source（引擎卸载后留下的行）——照样显示，否则那些
    # 音色会凭空消失。``orphan`` 明说，唯一有意义的动作是"看它留下的音色"。
    for name, total in sorted(counts.items()):
        if name in engines:
            continue
        out.append(
            {
                **_INACTIVE_ENTRY_FLAGS,
                "source": name,
                "key": "",
                "label": name,
                "orphan": True,
                "kind": "",
                "kind_label": ORPHAN_LABEL[0],
                "kind_note": ORPHAN_LABEL[1],
                "icon_url": "",
                "total": int(total),
                "can_vc": False,
            }
        )
    return out


def engine_choices() -> tuple[dict[str, Any], ...]:
    """现在**已启用**哪几台引擎，够上游画下拉用。刻意只给键 / 名字 / 形态 / 可用性，
    不搬完整的 ``describe()``（那是本站界面的内部结构）。"""
    out: list[dict[str, Any]] = []
    live = live_engine_keys()
    for key, engine in active_engines().items():
        _cfg, caps, note = _facts(engine)
        out.append(
            {
                **_status_fields(key, engine, caps, note, live),
                "uses_reference_audio": caps.reference_audio,
            }
        )
    return tuple(out)


# --------------------------------------------------------------------------- #
# 门面转发（解析引擎 key + 自动启用，再委派给内部模块）
# --------------------------------------------------------------------------- #


def save_engine_channel(key: str, patch: dict[str, Any]) -> dict[str, Any]:
    """改这台引擎的音色通道。空串 / 缺 ``mode`` = 回到默认（删掉该段配置）。"""
    return save_channel_for(require_engine(key), patch)


def save_engine_output_dir(key: str, directory: str, *, migrate: bool = False) -> dict[str, Any]:
    """改这台引擎的保存目录。空串 = 回到默认（全局根下的引擎子目录）。"""
    return save_output_dir_for(require_engine(key), directory, migrate=migrate)


def preview_engine_output_dir(key: str, directory: str) -> dict[str, Any]:
    """保存前预览：这次改动要不要搬东西（不碰文件）。没有可搬的则静默保存。"""
    return preview_output_dir_for(require_engine(key), directory)


def _save_settings(plugin: EnginePlugin | AsrEngine, patch: dict[str, Any]) -> BaseModel:
    """合成与识别共用的保存入口：保存合成引擎设置时顺手启用。"""

    def _auto_enable(cfg: Any) -> None:
        # 填了配置就等于在用：保存设置顺手把它添加进来，省一次「先添加、再配置」的往返。
        # 识别引擎不走这套——识别的"当前那台"由 ``config.asr_engine`` 单独回答。
        if isinstance(plugin, EnginePlugin) and not is_enabled(plugin.key):
            cfg.engines_enabled = sorted(enabled_keys() | {plugin.key})

    return save_settings_for(plugin, patch, after_apply=_auto_enable)


def save_engine_settings(key: str, patch: dict[str, Any]) -> BaseModel:
    """保存配置。掩码字段提交空串 = 不改（见模块顶部）。

    框架级指令：``"_clear": ["api_key"]`` 显式清空机密项（空串已被解释为"不改"，
    没有这个口子密钥就删不掉）；``"_reset": true`` 恢复默认（非机密回落插件默认值，
    机密保留——删密钥是 ``_clear`` 的活）。
    """
    return _save_settings(require_engine(key), patch)


async def engine_voices(key: str, service: Any = None) -> dict[str, Any]:
    """这台引擎现在有哪些音色——只读，不入库（与 ``/refresh`` 分工）。"""
    engine = require_active_engine(key)
    return await engine_voices_for(engine, settings_for(engine), service)


async def count_voices(
    key: str, *, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """按当前筛选条件轻量查询平台总音色数（不落盘、不入库）。"""
    engine = require_active_engine(key)
    return await count_voices_for(engine, settings_for(engine), overrides=overrides)


async def refresh_voices(service: Any, key: str, *, restart: bool = False) -> dict[str, Any]:
    """拉这台引擎的音色清单并入库。拉不到不算失败——把理由带回去。"""
    engine = require_active_engine(key)
    return await refresh_voices_for(engine, settings_for(engine), service, restart=restart)


def clear_engine_voices(service: Any, key: str) -> dict[str, Any]:
    """清除这台引擎在库里的全部音色条目，返回 ``{key, label, removed}``。"""
    return clear_engine_voices_for(service, key, engines=list_engines())


async def clone_voice(service: Any, key: str, req: CloneRequest) -> VoiceMeta:
    """克隆一个音色，成功即入库（它已是可用的平台音色）。"""
    engine = require_active_engine(key)
    return await clone_voice_for(engine, settings_for(engine), service, req)
