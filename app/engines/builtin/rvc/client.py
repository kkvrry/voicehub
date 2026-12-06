"""RVC 的 HTTP 调用——打 audio.cpp 的通用任务端点 ``POST /v1/tasks/run``。

请求体：``{"model": id, "task": "vc", "request": {"audio": 路径, "options": {...}}}``；
音频只收**服务端本机路径**（同机部署传路径，省一次编码）。响应形如
``{"audio": "<base64 WAV>"}``，也兼容 ``named_audio_outputs`` 等包装层。
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
from pathlib import Path
from typing import Any

from app.engines.audio_http import error_detail, loggable_body, net_error, open_client
from app.engines.base import CODE_UNREACHABLE, EngineError, SynthesisResult
from app.engines.builtin.rvc.settings import RvcSettings
from app.engines.http_pool import post_within
from app.infra.loghub import CHANNEL

__all__ = ["TASK_PATH", "convert"]

TASK_PATH = "/v1/tasks/run"

#: 低于这个字节数当"只有文件头"（wav 头 44 字节）。
_MIN_AUDIO_BYTES = 200


def _decode(raw: Any) -> bytes:
    """响应里的音频字段 → 字节；认不出返回空串。"""
    text = str(raw or "").strip()
    if not text:
        return b""
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    with contextlib.suppress(binascii.Error, ValueError):
        return base64.b64decode(text, validate=True)
    return b""


def _audio_of(payload: Any) -> bytes:
    """从响应里取音频：先认顶层 ``audio``，再认多路输出与包装层。"""
    if not isinstance(payload, dict):
        return b""
    for key in ("audio", "audio_base64", "wav", "data"):
        found = _decode(payload.get(key))
        if found:
            return found
    for key in ("named_audio_outputs", "outputs", "artifacts", "files"):
        rows = payload.get(key)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    found = _audio_of(row)
                    if found:
                        return found
    for key in ("result", "response", "output"):
        if key in payload:
            found = _audio_of(payload.get(key))
            if found:
                return found
    return b""


async def convert(
    cfg: RvcSettings,
    audio: Path,
    options: dict[str, Any],
    *,
    label: str = "RVC",
) -> SynthesisResult:
    """跑一次变声：``audio`` 是服务端本机可读的源音频路径。"""
    import httpx

    body = {
        "model": cfg.model,
        "task": "vc",
        "request": {"audio": str(audio), "options": dict(options)},
    }
    CHANNEL.info(
        f"{label} 请求：" + json.dumps(loggable_body(body), ensure_ascii=False),
        source="engine",
        engine="rvc",
    )
    try:
        async with open_client(cfg) as client:
            response = await post_within(
                client, TASK_PATH, seconds=float(cfg.timeout), json=body
            )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, code=CODE_UNREACHABLE) from exc

    if response.status_code >= 400:
        raise EngineError(f"{label} 拒绝了这次变声：{error_detail(response)}")

    with contextlib.suppress(ValueError):
        payload = response.json()
        result = _audio_of(payload)
        if len(result) >= _MIN_AUDIO_BYTES:
            CHANNEL.info(
                f"{label} 响应：{response.status_code} / {len(result)} 字节",
                source="engine",
                engine="rvc",
            )
            return SynthesisResult(audio=result, format="wav")

    raise EngineError(
        f"{label} 返回 {response.status_code} 但没有可用的音频"
        f"（响应开头 {response.content[:60].decode('utf-8', 'replace')!r}）。"
    )
