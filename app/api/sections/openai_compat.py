"""OpenAI 音频接口薄适配：挂在唯一前缀 ``/api/v1`` 下，直接复用宿主合成与识别用例。

- ``GET /api/v1/models``：列出常用别名、已启用 TTS 引擎与当前 ASR 引擎；
- ``POST /api/v1/audio/speech``：字段翻译后走 :func:`app.usecase.gateway.synthesize`，
  引擎原生不支持目标容器时通过 ffmpeg 转码，产物不落盘；
- ``POST /api/v1/audio/transcriptions``：接收上传音频后走 :func:`app.usecase.asr.transcribe_file`。
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from app.api.errors import ApiError
from app.api.views import _read_audio, _temp_audio, resolve_voice_id
from app.infra import ffmpeg
from app.infra.media import audio_mime
from app.usecase import asr, gateway
from app.usecase.engines import active_engines
from app.usecase.library import LibraryService

__all__ = ["OpenAISpeechIn", "register"]

#: OpenAI 标准 TTS 模型别名：统一路由到 ``auto``（由宿主自动选在线本地引擎）。
_TTS_ALIASES: tuple[str, ...] = ("tts-1", "tts-1-hd", "gpt-4o-mini-tts")
_TTS_ALIAS_SET = frozenset(_TTS_ALIASES)

#: OpenAI Audio Speech 支持的目标输出格式。
_SPEECH_FORMATS = frozenset({"mp3", "opus", "aac", "flac", "wav", "pcm"})

#: OpenAI Audio Transcriptions 支持的响应格式。
_TRANSCRIPTION_FORMATS = frozenset({"json", "text", "verbose_json"})


class OpenAISpeechIn(BaseModel):
    """OpenAI ``/audio/speech`` 请求体（兼容常用字段与少量透传扩展位）。"""

    model: str = "tts-1"
    input: str
    voice: str
    response_format: str = "mp3"
    speed: float | None = None
    instructions: str = ""
    #: 以下为可选透传位：标准 OpenAI 客户端不传，支持附加字段的调用方可借此用上宿主能力。
    emotion: str = ""
    sample_file: str = ""
    match_emotion: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


def _resolve_engine_key(model: str) -> str:
    """``model`` → 引擎键；标准 OpenAI TTS 别名或留空一律落到 ``auto``。"""
    cleaned = str(model or "").strip()
    if not cleaned or cleaned.lower() in _TTS_ALIAS_SET:
        return "auto"
    return cleaned


def _engine_format_hint(engine_key: str, target_format: str) -> str:
    """询问目标引擎是否原生接受 ``target_format``；不接受时留空，合成后再由 ffmpeg 转码。"""
    if engine_key == "auto":
        return ""
    engine = active_engines().get(engine_key)
    if engine is None:
        return target_format
    formats = engine.synthesis_spec().formats
    if not formats or target_format in formats:
        return target_format
    return ""


def _transcode_audio(audio: bytes, source_format: str, target_format: str) -> bytes:
    """将引擎输出的音频字节转换为目标容器；所有阻塞 IO 与子进程均在工作线程内执行。"""
    src_ext = (source_format or ffmpeg.container_of_bytes(audio) or "wav").strip().lower()
    with tempfile.TemporaryDirectory(prefix="voicehub-openai-") as tmp_dir:
        root = Path(tmp_dir)
        source = root / f"source.{src_ext}"
        source.write_bytes(audio)
        if target_format == "pcm":
            binary = ffmpeg.find_ffmpeg()
            if not binary:
                raise ffmpeg.FfmpegError(
                    "转码 PCM 需要 ffmpeg：本机未找到。请安装并加入 PATH，"
                    "或在设置里把「ffprobe 路径」指向它的安装目录。"
                )
            target = root / "output.pcm"
            ffmpeg.run_ffmpeg(
                [
                    binary,
                    "-hide_banner",
                    "-nostdin",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(source),
                    "-vn",
                    "-f",
                    "s16le",
                    "-acodec",
                    "pcm_s16le",
                    "-ar",
                    "24000",
                    "-ac",
                    "1",
                    str(target),
                ],
                timeout=120.0,
                what="转码音频（pcm）",
            )
            return target.read_bytes()
        target = root / f"output.{target_format}"
        ffmpeg.encode_audio(
            source,
            target,
            rate=0,
            channels=0,
            bitrate="192k",
            timeout=120.0,
        )
        return target.read_bytes()


def register(router: APIRouter, service: LibraryService, version: str) -> None:
    @router.get("/models", summary="可用模型清单（OpenAI 兼容）", tags=["engines"])
    def list_models() -> dict[str, Any]:
        """返回 OpenAI 客户端探活/下拉所需的模型列表：标准别名 + 已启用引擎 + 当前识别引擎。"""
        ids: list[str] = [*_TTS_ALIASES, "auto", *active_engines().keys(), "whisper-1"]
        current_asr = asr.current_key()
        if current_asr:
            ids.append(current_asr)
        unique = list(dict.fromkeys(ids))
        return {
            "object": "list",
            "data": [
                {
                    "id": model_id,
                    "object": "model",
                    "created": 0,
                    "owned_by": "voicehub",
                }
                for model_id in unique
            ],
            "has_more": False,
        }

    @router.post("/audio/speech", summary="语音合成（OpenAI 兼容）", tags=["synthesis"])
    async def audio_speech(body: OpenAISpeechIn) -> Response:
        """OpenAI ``/audio/speech`` 薄适配：走宿主统一网关，产物不落盘，响应体为音频字节。"""
        text = body.input.strip()
        if not text:
            raise ApiError(
                status=400,
                code="tts_text_required",
                message="要念的正文是空的。",
                param="input",
            )
        raw_voice = body.voice.strip()
        if not raw_voice:
            raise ApiError(
                status=400,
                code="tts_target_required",
                message="缺少音色（voice）。",
                param="voice",
            )
        target_format = (body.response_format or "mp3").strip().lower()
        if target_format not in _SPEECH_FORMATS:
            raise ApiError(
                status=400,
                code="invalid_value",
                message=f"不支持的输出格式「{body.response_format}」，可选 mp3 / opus / aac / flac / wav / pcm。",
                param="response_format",
            )

        extra = {
            k: v
            for k, v in dict(body.extra or {}).items()
            if k not in {"text", "voice_id", "emotion", "format"}
        }
        if body.speed is not None:
            if not 0.25 <= body.speed <= 4.0:
                raise ApiError(
                    status=400,
                    code="tts_speed_invalid",
                    message="speed 应在 0.25 到 4.0 之间。",
                    param="speed",
                )
            extra["speed"] = min(2.0, max(0.5, float(body.speed)))
        instruction = body.instructions.strip()
        if instruction:
            extra["instruction"] = instruction

        engine_key = _resolve_engine_key(body.model)
        voice_id = await resolve_voice_id(service, raw_voice)
        requested_format = _engine_format_hint(engine_key, target_format)

        result = await gateway.synthesize(
            service,
            engine_key=engine_key,
            voice_id=voice_id,
            text=text,
            emotion=body.emotion.strip(),
            format=requested_format,
            extra=extra,
            sample_file=body.sample_file.strip(),
            match_emotion=body.match_emotion,
        )
        if not result.audio:
            raise ApiError(
                status=502,
                code="engine_no_audio",
                message="引擎未返回音频。",
                type="engine_error",
            )

        audio = result.audio
        actual_format = (result.format or ffmpeg.container_of_bytes(audio) or "").strip().lower()
        if actual_format != target_format:
            try:
                audio = await asyncio.to_thread(
                    _transcode_audio, audio, actual_format, target_format
                )
            except ffmpeg.FfmpegError as exc:
                raise ApiError(
                    status=500,
                    code="tts_transcode_failed",
                    message=str(exc),
                    type="internal_error",
                ) from exc

        return Response(
            content=audio,
            media_type=audio_mime(target_format),
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/audio/transcriptions", summary="语音转文字（OpenAI 兼容）", tags=["asr"])
    async def audio_transcriptions(
        file: UploadFile | None = File(None, description="待识别音频"),  # noqa: B008
        model: str = Form("whisper-1"),
        response_format: str = Form("json"),
        language: str = Form(""),
        prompt: str = Form(""),
        temperature: float | None = Form(None),
    ) -> Any:
        """OpenAI ``/audio/transcriptions`` 薄适配：上传音频后走当前识别引擎，临时文件听完即删。"""
        _ = (model, language, prompt, temperature)
        if file is None:
            raise ApiError(
                status=400,
                code="dictation_required",
                message="没收到音频。",
                param="file",
            )
        fmt = (response_format or "json").strip().lower()
        if fmt not in _TRANSCRIPTION_FORMATS:
            raise ApiError(
                status=400,
                code="invalid_value",
                message=f"不支持的 response_format「{response_format}」，可选 json / text / verbose_json。",
                param="response_format",
            )
        raw = await _read_audio(file)
        path = _temp_audio(raw, Path(file.filename or "").suffix)
        try:
            result = await asyncio.to_thread(asr.transcribe_file, path)
        finally:
            path.unlink(missing_ok=True)
        text = str(result.get("text") or "")
        if fmt == "text":
            return PlainTextResponse(text)
        if fmt == "verbose_json":
            return {
                "task": "transcribe",
                "language": str(result.get("language") or ""),
                "duration": float(result.get("duration") or 0.0),
                "text": text,
            }
        return {"text": text}
