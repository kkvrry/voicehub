"""平台音色清单拉取、试听并发下载、分页进度与克隆/设计内部模块。

由 :mod:`app.usecase.engines` 组合调用，负责：

- 音色清单只读查询与本地参考音频回落（:func:`engine_voices_for`）；
- 清单拉取入库与试听分批并发落盘（:func:`refresh_voices_for`、:func:`_save_previews`、:func:`_pending_previews`）；
- 分页拉取游标与进度持久化（:func:`_pull_payload`、:func:`_pull_progress`、:func:`_remember_pull`）；
- 平台音色清除与克隆/设计入库（:func:`clear_engine_voices_for`、:func:`clone_voice_for`）。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.domain import placement
from app.domain.models import platform_voice_id
from app.engines import ratelimit
from app.engines.base import CloneRequest, EngineError, EnginePlugin, VoiceMeta
from app.engines.registry import list_engines
from app.infra import archive
from app.infra.config import load_config, update_config
from app.infra.ffmpeg import container_of_bytes
from app.infra.loghub import CHANNEL

__all__ = [
    "clear_engine_voices_for",
    "clone_voice_for",
    "count_voices_for",
    "engine_voices_for",
    "refresh_voices_for",
]

#: 复刻样本要整份读入内存再写归档，给一个明确的量级上限。
_MAX_SAMPLE_BYTES = 20 * 1024 * 1024

#: 试听下载的并发撮大小：一份音频几百 KB，四份同时在手，内存与落盘节奏都可控。
_PREVIEW_BATCH = 4


# --------------------------------------------------------------------------- #
# 拉取进度
# --------------------------------------------------------------------------- #


def _pull_progress(key: str, pull_key: str) -> dict[str, Any]:
    """这台引擎、这一组筛选条件下的拉取进度（没拉过 = 空字典）。"""
    stored = load_config().voice_pulls.get(key) or {}
    row = stored.get(pull_key) if isinstance(stored, dict) else None
    return dict(row) if isinstance(row, dict) else {}


def _pull_payload(engine: EnginePlugin, cfg: BaseModel) -> dict[str, Any]:
    """拉取清单那一屏要的东西：字段名、这一组筛选条件的进度条目名、当前进度。"""
    fields = tuple(engine.voice_pull_fields())
    paging = engine.capabilities().voice_paging
    pull_key = engine.voice_pull_key(cfg) if paging else ""
    return {
        "fields": list(fields),
        "paging": paging,
        "key": pull_key,
        "progress": _pull_progress(engine.key, pull_key) if paging else {},
    }


def _remember_pull(key: str, pull_key: str, result: Any, *, restart: bool) -> dict[str, Any]:
    """把这一批的进度写回配置，返回写下去的那一条。

    进度存在 ``Config.voice_pulls``（与 ``engines`` 段分开：保存引擎设置会整段重写
    ``engines[key]``，放一起会被抹掉）。同一条进度里记着游标、累计拉到的条数、平台
    总数与是否拉完——界面据此显示"还剩多少"，用户不用自己记页码。
    """
    before = {} if restart else _pull_progress(key, pull_key)
    total = int(getattr(result, "total", 0) or before.get("total") or 0)
    fetched = int(before.get("fetched") or 0) + len(getattr(result, "items", ()) or ())
    if total:
        fetched = min(fetched, total)
    row = {
        "token": str(getattr(result, "next_token", "") or ""),
        "fetched": fetched,
        "total": total,
        "done": not bool(getattr(result, "next_token", "")),
        "updated_at": time.time(),
    }

    def _apply(cfg: Any) -> None:
        pulls = dict(cfg.voice_pulls)
        rows = dict(pulls.get(key) or {})
        rows[pull_key] = row
        pulls[key] = rows
        cfg.voice_pulls = pulls

    update_config(_apply)
    return row


# --------------------------------------------------------------------------- #
# 平台清单查询与刷新入库
# --------------------------------------------------------------------------- #


def _local_voice_items(service: Any) -> list[dict[str, Any]]:
    """库里的本地音色 → ``/engines/{key}/voices`` 条目形状。``id`` 是库内 id
    （扫描时定），上游须原样传回，网关才找得到；``name`` 才是显示名。"""
    if service is None:
        return []
    try:
        voices = service.list_voices()
    except Exception:  # noqa: BLE001 - 清单是锦上添花，坏了不连累设置页
        return []
    return [
        {
            "id": v.id,
            "name": v.shown_name,
            "description": v.description,
            "category": v.category,
            "tags": list(v.tags),
        }
        for v in voices
        if v.is_local
    ]


async def engine_voices_for(
    engine: EnginePlugin, cfg: BaseModel, service: Any = None
) -> dict[str, Any]:
    """这台引擎现在有哪些音色——只读，不入库（与 ``/refresh`` 分工）。

    拉不到返回 200 + ``ok:false`` + 理由（"没拉到"是业务结果，不是协议错误）。
    参考音频类引擎（无清单端点）回落到库里的本地音色，上游选中后把库内 id
    原样传回，合成时由网关翻译成参考音频。
    """
    key = engine.key
    caps = engine.capabilities()
    if not caps.voice_listing:
        # 判据是能力，不是通道：有清单的引擎不因通道改变就不显示清单。
        local = _local_voice_items(service) if caps.reference_audio and service is not None else []
        if local:
            return {
                "ok": True,
                "key": key,
                "label": engine.label,
                "items": local,
                "reason": "",
                "cost_note": "",
                "value_choices": {k: list(v) for k, v in engine.value_choices().items()},
            }
        return {
            "ok": False,
            "key": key,
            "label": engine.label,
            "items": [],
            "reason": f"{engine.label} 不提供音色清单（{engine.describe()['kind_label']}引擎）。",
        }
    # 拉清单也是一次平台请求：与合成共用同一份额度，别在限流窗口里再打一下。
    async with ratelimit.permit(key, cfg, concurrency=ratelimit.limit_for(engine, cfg)):
        result = await engine.list_voices(cfg)
    items = [
        {
            "id": meta.id,
            "name": meta.name,
            "description": meta.description,
            "category": meta.category,
            "tags": list(meta.tags),
        }
        for meta in result.items
    ]
    return {
        "ok": bool(items),
        "key": key,
        "label": engine.label,
        "items": items,
        "reason": "" if items else (result.why or "本次未获取到音色清单。"),
        "cost_note": result.cost_note,
        # 这台引擎认的中文情绪词，供上游逐行打标（不认的当场标无效）。
        "value_choices": {k: list(v) for k, v in engine.value_choices().items()},
    }


def _merge_pull_overrides(
    engine: EnginePlugin, cfg: BaseModel, overrides: dict[str, Any] | None
) -> BaseModel:
    """把界面上尚未保存的拉取筛选字段临时叠到配置模型上（只读，不落盘）。"""
    if not overrides:
        return cfg
    allowed = set(engine.voice_pull_fields())
    if not allowed:
        return cfg
    patch = {k: v for k, v in overrides.items() if k in allowed}
    if not patch:
        return cfg
    data = cfg.model_dump()
    data.update(patch)
    try:
        return engine.settings_schema().model_validate(data)
    except Exception:  # noqa: BLE001 - 非法临时值直接忽略，不让计数接口 500
        return cfg


async def count_voices_for(
    engine: EnginePlugin,
    cfg: BaseModel,
    *,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按当前（含未保存筛选覆盖值）查询平台总音色数与对应筛选组合的已拉进度。"""
    key = engine.key
    caps = engine.capabilities()
    merged = _merge_pull_overrides(engine, cfg, overrides)
    paging = caps.voice_paging
    pull_key = engine.voice_pull_key(merged) if paging else ""
    progress = _pull_progress(key, pull_key) if paging else {}
    if not caps.voice_listing:
        return {
            "ok": False,
            "total": None,
            "note": f"{engine.label} 不提供音色清单。",
            "pull_key": pull_key,
            "progress": progress,
        }
    readiness = engine.readiness(merged)
    if readiness:
        return {
            "ok": False,
            "total": None,
            "note": readiness,
            "pull_key": pull_key,
            "progress": progress,
        }
    async with ratelimit.permit(key, merged, concurrency=ratelimit.limit_for(engine, merged)):
        total, note = await engine.count_voices(merged)
    return {
        "ok": True,
        "total": total,
        "note": note,
        "pull_key": pull_key,
        "progress": progress,
    }


async def refresh_voices_for(
    engine: EnginePlugin,
    cfg: BaseModel,
    service: Any,
    *,
    restart: bool = False,
) -> dict[str, Any]:
    """拉这台引擎的音色清单并入库。拉不到不算失败——把理由带回去。三种结果各记一级日志。

    :param restart: 丢掉记住的游标，从头拉这一组筛选条件（进度归零重算）。

    分页的引擎（``voice_paging``）按**筛选组合**记进度：游标、累计条数、平台总数与
    是否拉完（见 :func:`_remember_pull`）。点一次拉一批，再点一次自动接着拉——用户
    不需要记页码，也不需要知道平台一共多少页。
    """
    key = engine.key
    caps = engine.capabilities()
    if not caps.voice_listing:
        # 能不能拉清单是能力，与通道无关。
        reason = f"{engine.label} 不提供音色清单（形态：{engine.describe()['kind_label']}）。"
        # debug：插件声明过的特性，不是故障；记 warning 会让每次误点都加黄点。
        CHANNEL.debug(reason, source="engines", engine=key)
        return {
            "ok": False,
            "reason": reason,
            "added": 0,
            "updated": 0,
            "total": 0,
            "progress": {},
        }

    pull_key = engine.voice_pull_key(cfg) if caps.voice_paging else ""
    token = "" if restart else str(_pull_progress(key, pull_key).get("token") or "")
    async with ratelimit.permit(key, cfg, concurrency=ratelimit.limit_for(engine, cfg)):
        result = await engine.list_voices(cfg, token=token)
    if not result.items:
        reason = result.why or "本次未获取到音色清单。"
        # warning：这次真没拿到（超时、密钥过期等），但库中条目未动，重试可能就好。
        CHANNEL.warning(reason, source="engines", engine=key)
        return {
            "ok": False,
            "reason": reason,
            "added": 0,
            "updated": 0,
            "total": 0,
            # 拉不到时进度原样带回去：界面照旧显示"上次拉到哪"，不让它看起来像归零。
            "progress": _pull_progress(key, pull_key) if caps.voice_paging else {},
        }
    # 入库与样例核对都是同步 I/O（SQLite、目录遍历）：留在事件循环里，整页请求会挡住
    # 其它所有请求——界面上的轮询、列表、音频流一起停手，看起来就是"卡住不动"。
    added, updated = await asyncio.to_thread(service.import_platform_voices, key, result.items)

    saved = 0
    if caps.preview_sample and bool(getattr(cfg, "download_preview", False)):
        saved = await _save_previews(engine, key, cfg, result.items, service)
    progress = (
        _remember_pull(key, pull_key, result, restart=restart) if caps.voice_paging else {}
    )

    CHANNEL.info(
        f"{engine.label} 清单已更新：新增 {added}、更新 {updated}、共 {len(result.items)} 条。",
        source="engines",
        engine=key,
        added=added,
        updated=updated,
        total=len(result.items),
    )
    return {
        "ok": True,
        "reason": "",
        "added": added,
        "updated": updated,
        "total": len(result.items),
        "cost_note": result.cost_note,
        "previews": saved,
        "progress": progress,
    }


async def _save_previews(
    engine: Any, key: str, cfg: Any, items: tuple[Any, ...], service: Any = None
) -> int:
    """把清单里的试听音频落成样例，返回存了几条。

    下载失败只记 warning（试听是附加值）：平台 CDN 偶发 403/超时不该让整次刷新失败。

    按 :data:`_PREVIEW_BATCH` 一小撮一小撮地取：并发取全量会把几百份音频同时留在
    内存里，而且要等全部下载完才开始落盘。分撮之后内存有上限，落盘与下载交替进行。
    """
    pending: list[Any] = await asyncio.to_thread(_pending_previews, key, engine, items, service)
    if not pending:
        return 0

    saved = 0
    for start in range(0, len(pending), _PREVIEW_BATCH):
        chunk = pending[start : start + _PREVIEW_BATCH]
        fetched = await asyncio.gather(
            *(engine.download_sample(cfg, meta.preview_url) for meta in chunk)
        )
        for meta, data in zip(chunk, fetched):
            if not data:
                CHANNEL.warning(
                    f"试听下载失败，仍只留元数据：{meta.name or meta.id}",
                    source="engines",
                    engine=key,
                    voice_id=meta.id,
                )
                continue
            fmt = container_of_bytes(data[:16]) or "mp3"
            voice_id = platform_voice_id(key, meta.id)
            try:
                _rel, absolute = await asyncio.to_thread(
                    archive.write_audio,
                    key,
                    engine.label,
                    meta.id,
                    data,
                    fmt=fmt,
                    voice_id=voice_id,
                    groups=meta.archive_path,
                )
                if service is not None:
                    await asyncio.to_thread(
                        service.sync_voice_samples, voice_id, absolute.parent
                    )
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它条目
                CHANNEL.warning(
                    f"试听入库失败：{meta.name or meta.id}（{exc}）",
                    source="engines",
                    engine=key,
                    voice_id=meta.id,
                )
                continue
            saved += 1
    if saved and service is not None:
        # 落完就让索引看见这批样例：否则列表与详情页会以为它们还没有样例。
        service.invalidate_generated(key)
    CHANNEL.info(
        f"{engine.label} 试听已入库 {saved} 条（共 {len(pending)} 条待存）。",
        source="engines",
        engine=key,
        saved=saved,
    )
    return saved


def _pending_previews(
    key: str, engine: Any, items: tuple[Any, ...], service: Any = None
) -> list[Any]:
    """这一批里**还缺样例**的条目。

    **按音色认，不按目录认**：这条音色已经有样例就跳过，不管它现在该落在哪个目录——
    拿着"目标目录空不空"判断，会让同一条音色每换一次归档就重下一遍（此前每份样例
    都躺着两三段就是这么做出来的）。试听本来就是"给这条音色听个响"，不是生成产物。

    目录遍历与产物索引扫描都是同步 I/O，由调用方放到线程里跑。
    """
    pending: list[Any] = []
    for meta in items:
        if not str(getattr(meta, "preview_url", "") or "").strip():
            continue
        if service is not None and service.sample_files_of(key, platform_voice_id(key, meta.id)):
            continue
        folder = archive.voice_dir(
            key, engine.label, meta.id, create=False, groups=meta.archive_path
        )
        # 索引可能过期（刚写完没重建）：目录里已经有音频也算有。
        if folder.is_dir() and any(folder.iterdir()):
            continue
        pending.append(meta)
    return pending


# --------------------------------------------------------------------------- #
# 清除与克隆/设计
# --------------------------------------------------------------------------- #


def clear_engine_voices_for(
    service: Any,
    key: str,
    *,
    engines: dict[str, EnginePlugin] | None = None,
) -> dict[str, Any]:
    """清除这台引擎在库里的全部音色条目，返回 ``{key, label, removed}``。

    只删库：平台音色的条目就是音色 id 与元数据；已生成的样例在引擎保存目录里，
    不进回收站、不动磁盘，由用户自行处理。没有这台引擎也能清（插件已卸载时
    ``key`` 就是库里的来源名）。
    """
    source = (key or "").strip()
    if not source:
        raise EngineError("缺少引擎标识。")
    pool = engines if engines is not None else list_engines()
    engine = pool.get(source)
    label = engine.label if engine else source
    removed = service.clear_source_voices(source)
    CHANNEL.info(
        f"{label} 的音色条目已清除：{removed} 条。",
        source="engines",
        engine=source,
        removed=removed,
    )
    return {"key": source, "label": label, "removed": removed}


async def clone_voice_for(
    engine: EnginePlugin,
    cfg: BaseModel,
    service: Any,
    req: CloneRequest,
) -> VoiceMeta:
    """克隆一个音色，成功即入库（它已是可用的平台音色）。

    不支持克隆抛 :class:`EngineError`（400，这次请求做不到）而非
    :class:`EngineConfigError`（404，没有这台引擎）。
    """
    key = engine.key
    caps = engine.capabilities()
    designing = bool(req.design_prompt.strip())
    if designing and not caps.voice_design:
        raise EngineError(f"{engine.label} 不支持音色设计。")
    if not designing and not (caps.voice_cloning or caps.sample_cloning):
        raise EngineError(f"{engine.label} 不支持音色克隆。")
    # 克隆是计费操作，与合成排队：本机引擎声明 1 时，克隆也不能插队并行。
    async with ratelimit.permit(key, cfg, concurrency=ratelimit.limit_for(engine, cfg)):
        meta = await engine.clone_voice(cfg, req)
    if designing:
        payload = {"design_prompt": req.design_prompt.strip()}
        if caps.design_platform_id:
            # 平台保存了这条音色：凭据是 id，描述只留作来路（见 credential_of）。
            # 这类**不算**设计音色——合成时发的是 id，与平台预置音色一个道理，
            # 所以它按普通平台音色归档（见 placement 与 HubDB.DESIGN_MATCH）。
            payload["voice_id"] = meta.id.strip()
            meta = replace(
                meta,
                archive_path=placement.platform_groups(meta.category),
            )
        else:
            # 描述就是凭据：以后每次合成带着它走设计模型，归「设计音色」那一组。
            # 分类留空——它不属于平台编好的那些用途类，别为了归档编一个填进这一格。
            meta = replace(
                meta,
                archive_path=placement.design_groups(engine.label, meta.category),
            )
        service.add_platform_voice(key, meta, payload=payload)
    elif caps.sample_cloning:
        # 平台没有音色 id：这条音色就是这段样本。复制进它自己的样例目录，
        # 以后每次合成都按 payload.ref_audio 把样本带给引擎（voiceclone 模型）。
        source = Path(req.audio_path)
        suffix = source.suffix.lower().lstrip(".") or "wav"
        allowed = tuple(fmt.lower().lstrip(".") for fmt in caps.sample_formats) or (
            "mp3",
            "wav",
        )
        if suffix not in allowed:
            raise EngineError(
                f"{engine.label} 的复刻样本只认 {' / '.join(allowed)}，当前是 .{suffix}。"
            )
        try:
            if source.stat().st_size > _MAX_SAMPLE_BYTES:
                raise EngineError(
                    f"音源超过 {_MAX_SAMPLE_BYTES // 1024 // 1024} MB。"
                )
            data = await asyncio.to_thread(source.read_bytes)
        except OSError as exc:
            raise EngineError(f"读不到音源文件：{source}") from exc
        voice_id = platform_voice_id(key, meta.id)
        _rel, absolute = await asyncio.to_thread(
            archive.write_audio,
            key,
            engine.label,
            meta.name,
            data,
            fmt=suffix,
            voice_id=voice_id,
            text=req.transcript or "",
        )
        await asyncio.to_thread(
            service.add_platform_voice, key, meta, payload={"ref_audio": str(absolute)}
        )
        await asyncio.to_thread(service.sync_voice_samples, voice_id, absolute.parent)
    else:
        # 换回了平台 voice_id 的克隆：它仍是一条平台音色，按平台给的分类归档
        # （与拉清单时同一处规则）；平台没给分类才退「我的克隆」。
        meta = replace(
            meta,
            category=meta.category or placement.CLONE_DIR,
            archive_path=placement.clone_groups(meta.category),
        )
        service.add_platform_voice(key, meta)
    CHANNEL.info(
        f"已{'设计' if designing else '克隆'}并入库：{meta.name}（{engine.label}）",
        source="engines",
        engine=key,
        voice_id=meta.id,
    )
    return meta
