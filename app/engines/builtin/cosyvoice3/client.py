"""CosyVoice3 的 HTTP 调用——TTS 打 ``POST /v1/audio/speech``，变声打 ``POST /v1/tasks/run``。

连接池、请求日志、错误解包、503 重试标记与音频校验均复用 :mod:`app.engines.audio_http`，
这里只声明本引擎的端点身份。
"""

from __future__ import annotations

from typing import Any

from app.engines.audio_http import SpeechEndpoint, run_task, speak
from app.engines.base import SynthesisResult
from app.engines.builtin.cosyvoice3.settings import CosyVoice3Settings

__all__ = ["convert", "synthesize"]

_ENDPOINT = SpeechEndpoint(label="CosyVoice3", engine="cosyvoice3")


def _endpoint(label: str) -> SpeechEndpoint:
    return _ENDPOINT if label == _ENDPOINT.label else SpeechEndpoint(label=label, engine="cosyvoice3")


async def synthesize(
    cfg: CosyVoice3Settings, body: dict[str, Any], *, label: str = _ENDPOINT.label
) -> SynthesisResult:
    """文本合成。``body`` 由 :meth:`CosyVoice3Engine.build_body` 装配好。"""
    return await speak(cfg, body, _endpoint(label))


async def convert(
    cfg: CosyVoice3Settings, body: dict[str, Any], *, label: str = _ENDPOINT.label
) -> SynthesisResult:
    """零样本声音转换（audio.cpp 0.9.8+，``task=vc``）。"""
    return await run_task(cfg, body, _endpoint(label), action="变声")
