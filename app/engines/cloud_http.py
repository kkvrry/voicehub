"""云端 TTS 插件共用的 HTTP 客户端、状态码翻译与试听下载。

各云端引擎仍保留自己的鉴权头、请求路径与错误信封解析；这里收口三处已在多台
云端插件间验证过的共性逻辑：

- :func:`cloud_client`：统一走 ``trust_env=True``、``follow_redirects=True`` 与
  去尾斜杠的 ``base_url``，复用进程内连接池；
- :func:`raise_for_http_error`：统一 429 限流（``CODE_RATE_LIMITED`` +
  ``retryable=True``）与 4xx/5xx 报错形状；
- :func:`download_preview_bytes`：固定 ``headers={}``（绝不把鉴权头带给第三方
  CDN / 对象存储），并兜底大小上限与异常静默返回 ``None``。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.engines.base import CODE_RATE_LIMITED, EngineError
from app.engines.http_pool import borrow

__all__ = [
    "MAX_PREVIEW_BYTES",
    "cloud_client",
    "download_preview_bytes",
    "raise_for_http_error",
]

#: 单条试听音频的默认上限（8 MB）。超过即跳过，避免把音色库撑大。
MAX_PREVIEW_BYTES = 8 * 1024 * 1024


def cloud_client(
    base_url: str,
    *,
    timeout: float,
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = True,
    **extra: Any,
) -> Any:
    """借用一个云端 HTTP 客户端（走系统代理、默认跟随重定向）。"""
    return borrow(
        base_url=base_url.rstrip("/"),
        timeout=float(timeout),
        headers=headers,
        trust_env=True,
        follow_redirects=follow_redirects,
        **extra,
    )


def raise_for_http_error(
    response: Any,
    *,
    label: str,
    step: str = "",
    hints: Mapping[int, str] | None = None,
    reason_fn: Callable[[Any], str] | None = None,
) -> None:
    """HTTP >= 400 时抛出统一形状的 :class:`EngineError`；< 400 无操作。"""
    code = int(response.status_code)
    if code < 400:
        return
    reason = (
        str(reason_fn(response) or "").strip()
        if reason_fn is not None
        else str(getattr(response, "text", "") or "").strip()[:300]
    )
    if code == 429:
        suffix = f"：{reason}" if reason else "，请稍后再试。"
        raise EngineError(
            f"{label} 请求频繁（HTTP 429）{suffix}",
            code=CODE_RATE_LIMITED,
            retryable=True,
        )
    action = f"{label} {step}失败" if step else f"{label} 请求失败"
    hint = (hints or {}).get(code, "")
    prefix = f"{hint}。" if hint else ""
    detail = f"。{reason}" if reason else ""
    raise EngineError(f"{action}：{prefix}HTTP {code}{detail}", code="engine_failed")


async def download_preview_bytes(
    url: str,
    *,
    base_url: str = "",
    timeout: float = 30.0,
    max_bytes: int = MAX_PREVIEW_BYTES,
    **extra: Any,
) -> bytes | None:
    """下载试听音频字节；绝不附带鉴权头，失败或超限返回 ``None``。"""
    import httpx

    target = (url or "").strip()
    if not target:
        return None
    if target.startswith(("http://", "https://")):
        client_base = ""
    elif base_url.strip():
        client_base = base_url
    else:
        return None

    extra.pop("headers", None)
    try:
        async with cloud_client(
            client_base,
            timeout=timeout,
            headers={},
            **extra,
        ) as client:
            response = await client.get(target)
    except (httpx.HTTPError, OSError, EngineError):
        return None
    if not (200 <= int(response.status_code) < 300):
        return None
    data = response.content
    if not data or len(data) > max_bytes:
        return None
    return data
