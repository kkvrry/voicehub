"""Fish Audio S2 Pro 的 HTTP 调用——打本机 audio.cpp 的 ``POST /v1/audio/speech``。

连接池、请求日志、错误解包、503 重试标记与音频最小长度校验全部复用
:mod:`app.engines.audio_http`，这里只收口端点身份。
"""

from __future__ import annotations

from typing import Any

from app.engines.audio_http import SpeechEndpoint, speak
from app.engines.base import SynthesisResult
from app.engines.builtin.fish_s2_pro.settings import FishS2ProSettings

__all__ = ["synthesize"]

_ENDPOINT = SpeechEndpoint(label="Fish Audio S2 Pro", engine="fish_s2_pro")


async def synthesize(
    cfg: FishS2ProSettings, body: dict[str, Any], *, label: str = _ENDPOINT.label
) -> SynthesisResult:
    """合成。``body`` 由 :meth:`FishS2ProEngine.build_body` 装配好。"""
    endpoint = (
        _ENDPOINT
        if label == _ENDPOINT.label
        else SpeechEndpoint(label=label, engine="fish_s2_pro")
    )
    return await speak(cfg, body, endpoint)
