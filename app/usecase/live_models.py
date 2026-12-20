"""本地运行时生产方正在运行的模型 → 引擎可用性。

一处探测，供识别的自动选择与引擎清单共用。这里只回答"此刻有没有对应模型在跑"，
不改写引擎的就绪语义：云引擎与用户自行部署的服务不经过托管运行时，照旧可用。
核心只通过生产方插件契约发现提供方与族名别名，不认识任何具体生产方。
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterable
from typing import Any

from app.engines.base import KIND_LOCAL
from app.engines.registry import list_asr_engines, list_engines
from app.infra.loghub import CHANNEL
from app.producers import registry as producer_registry

__all__ = ["invalidate", "live_engine_keys", "running_models"]

#: 运行时探测短缓存窗口，避免每个接口各打一遍本地实例。
_TTL = 5.0
_guard = threading.Lock()
_cached: tuple[float, list[dict[str, Any]]] | None = None
_aliases_cache: tuple[Any, dict[str, str]] | None = None


def invalidate() -> None:
    """丢掉运行中模型与族名别名缓存（实例启停后立即刷新可用性）。"""
    global _cached, _aliases_cache
    with _guard:
        _cached = None
        _aliases_cache = None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _family_aliases(*, fresh: bool = False) -> dict[str, str]:
    """汇总已注册生产方声明的「引擎 key → 运行时模型族名」别名映射。"""
    global _aliases_cache
    discover_fn = producer_registry.discover
    if not fresh:
        with _guard:
            if _aliases_cache is not None and _aliases_cache[0] is discover_fn:
                return dict(_aliases_cache[1])
    aliases: dict[str, str] = {}
    try:
        plugins = discover_fn()
    except Exception:  # noqa: BLE001 - 插件发现失败退回同名匹配
        return aliases
    for plugin in plugins:
        try:
            for engine_key, family in plugin.model_family_aliases().items():
                if engine_key and family:
                    aliases.setdefault(engine_key, family)
        except Exception as exc:  # noqa: BLE001 - 单个插件异常不拦住其余插件
            CHANNEL.debug(
                f"生产方「{plugin.key}」模型族名别名读取失败：{exc}",
                source="producers",
                producer=plugin.key,
            )
    with _guard:
        _aliases_cache = (discover_fn, dict(aliases))
    return aliases


def running_models(*, fresh: bool = False) -> list[dict[str, Any]]:
    """运行实例注册的模型 ``[{id, family, task, path, package, url}]``。

    只取已构造且声明了运行态模型探测的生产方服务，不为读状态去构造它（构造可能按
    自动启动清单拉进程）。读不到或未安装对应插件时返回空表——没有可报告的模型不等于
    没有可用引擎。
    """
    global _cached
    now = time.monotonic()
    if not fresh:
        with _guard:
            if _cached is not None and now - _cached[0] < _TTL:
                return [dict(row) for row in _cached[1]]
    rows: list[dict[str, Any]] = []
    try:
        from app.usecase.producers import started_service

        providers = producer_registry.live_model_providers()
    except Exception:  # noqa: BLE001 - 插件发现或运行时读不到就是没有可报告的模型
        providers = []
    for plugin in providers:
        try:
            service = started_service(plugin.key)
            if service is not None:
                rows.extend(dict(row) for row in plugin.live_models(service))
        except Exception as exc:  # noqa: BLE001 - 单个运行时读不到不拦住其余提供方
            CHANNEL.debug(
                f"生产方「{plugin.key}」运行态模型探测失败：{exc}",
                source="producers",
                producer=plugin.key,
            )
    with _guard:
        _cached = (time.monotonic(), rows)
    return [dict(row) for row in rows]


def live_engine_keys(
    keys: Iterable[str] | None = None, *, fresh: bool = False
) -> dict[str, dict[str, str]]:
    """``{engine_key: {id, family, url}}``：按族名把运行中模型归到本项目的引擎 key。

    ``keys`` 限定只关心哪几台；默认合成与识别全量。别名表由已注册生产方通过
    :meth:`ProducerPlugin.model_family_aliases` 自声明，核心不维护第二份对照。
    """
    known_tts = list_engines()
    wanted = (
        set(keys)
        if keys is not None
        else set(known_tts) | set(list_asr_engines())
    )
    aliases = _family_aliases(fresh=fresh)
    # 只有本机引擎跑在托管运行时上；云端引擎（如与本机家族同名的 ``fish_audio``）
    # 不参与家族名归位，避免抢占本机引擎（``fish_s2_pro``）的运行态。
    by_family: dict[str, str] = {}
    for key in sorted(wanted):
        plugin = known_tts.get(key)
        if plugin is not None and plugin.capabilities().kind != KIND_LOCAL:
            continue
        for name in (aliases.get(key, ""), key):
            norm = _norm(name)
            if norm:
                by_family[norm] = key
    out: dict[str, dict[str, str]] = {}
    for row in running_models(fresh=fresh):
        key = by_family.get(_norm(row.get("family") or ""))
        if not key or key in out:
            continue
        out[key] = {
            "id": str(row.get("id") or ""),
            "family": str(row.get("family") or ""),
            "url": str(row.get("url") or ""),
        }
    return out
