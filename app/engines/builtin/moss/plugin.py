"""MOSS 2.0 云端语音合成插件。

仅接入 MOSS 2.0 模型家族：
- 合成：``moss-tts-2.0-pro-preview``（默认）、``moss-tts-2.0-flash-preview``
- 音色设计：``moss-voice-design-2.0``（同步 URL 模式配合 ``create_voice=true`` 返回可复用 ``voice_id``）
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from pydantic import BaseModel

from app.domain.marks import MARK_PATTERN, canonical_mark
from app.engines.base import (
    KIND_CLOUD,
    Capabilities,
    CloneRequest,
    EngineError,
    EnginePlugin,
    SynthesisRequest,
    SynthesisResult,
    SynthesisSpec,
    UiSection,
    VoiceList,
    VoiceMeta,
)
from app.engines.builtin.moss import client
from app.engines.builtin.moss.mapping import (
    MAPPING,
    MARK_MAP,
    MOSS_LANGUAGES,
    UNSUPPORTED,
)
from app.engines.builtin.moss.settings import (
    DEFAULT_DESIGN_MODEL,
    DEFAULT_MODEL,
    MossSettings,
)
from app.engines.mapping import EngineMapping, apply_mapping

__all__ = ["MossEngine"]

CLONE_NOTE = "上传 wav / mp3 / m4a / flac（≤ 10 MB、≤ 30 秒），注册为可长期复用的平台音色 ID。"
DESIGN_NOTE = (
    "输入自然语言音色描述与预览文本，由 moss-voice-design-2.0 生成试听并保存为可复用的平台音色 ID。"
)

#: ``expected_duration_sec`` 扩展参数 JSON Schema（供参数映射页渲染）。
_EXTRA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "expected_duration_sec": {
            "type": "number",
            "exclusiveMinimum": 0,
            "title": "目标时长（秒）",
            "description": "仅 moss-tts-2.0-flash-preview 支持，指定目标合成时长（秒）。",
        },
    },
}


def _as_settings(cfg: BaseModel) -> MossSettings:
    assert isinstance(cfg, MossSettings)
    return cfg


def _format_pause_seconds(raw: str | None) -> str:
    """将 ``[[停顿:秒]]`` 参数归一到 MOSS 2.0 区间 ``0.1``–``10.0`` 秒。"""
    try:
        value = float((raw or "").strip())
    except (TypeError, ValueError):
        value = 0.5
    if value <= 0:
        value = 0.5
    clamped = max(0.1, min(10.0, value))
    return f"{clamped:.1f}" if clamped * 10 == int(clamped * 10) else f"{clamped:.2f}"


class MossEngine(EnginePlugin):
    """MOSS 2.0 云端语音合成引擎。"""

    key = "moss"
    label = "MOSS"
    version = "1.0.0"
    homepage = "https://platform.moss.cn"
    homepage_label = "获取 API Key"
    intro = "MOSS 2.0 云端语音，支持 42 语种、公开/私有音色库、音色克隆与描述设计，¥0.20/万字。"

    @classmethod
    def settings_schema(cls) -> type[BaseModel]:
        return MossSettings

    @classmethod
    def voice_pull_fields(cls) -> tuple[str, ...]:
        return (
            "voice_scope",
            "voice_language",
            "voice_scene",
            "voice_style",
            "voice_gender",
            "voice_keyword",
            "download_preview",
        )

    def voice_pull_key(self, cfg: BaseModel) -> str:
        s = _as_settings(cfg)
        return (
            f"{s.voice_scope}|{s.voice_language}|{s.voice_scene}|"
            f"{s.voice_style}|{s.voice_gender}|{s.voice_keyword.strip()}"
        )

    def capabilities(self) -> Capabilities:
        return Capabilities(
            kind=KIND_CLOUD,
            voice_listing=True,
            voice_paging=True,
            preview_sample=True,
            voice_cloning=True,
            voice_design=True,
            design_platform_id=True,
            reference_audio=False,
            instruction_control=False,
            emotion_control=False,
            max_concurrency=4,
            languages=MOSS_LANGUAGES,
            cross_lingual=True,
            language_note=(
                "官方支持 42+ 语种；此处列项目词表内的 38 种，"
                "白俄罗斯语/克罗地亚语/格鲁吉亚语/拉脱维亚语/马其顿语可留空由模型判断。"
            ),
        )

    def synthesis_spec(self) -> SynthesisSpec:
        return SynthesisSpec(
            requires=("voice_id",),
            formats=("mp3", "wav", "flac", "aac", "opus", "pcm"),
            extra_schema=_EXTRA_SCHEMA,
        )

    def mapping(self) -> EngineMapping:
        return MAPPING

    def unsupported(self) -> dict[str, str]:
        return dict(UNSUPPORTED)

    def mark_map(self) -> dict[str, str]:
        return dict(MARK_MAP)

    def prepare_text(self, text: str) -> str:
        """将 ``[[停顿:秒]]`` 转为 ``[pause Ns]``（0.1–10.0 秒，缺省 0.5 秒），其余标签删除。"""

        def _replace(match: re.Match[str]) -> str:
            if canonical_mark(match.group(1)) == "停顿":
                return f"[pause {_format_pause_seconds(match.group(2))}s]"
            return ""

        return MARK_PATTERN.sub(_replace, text or "")

    def readiness(self, cfg: BaseModel) -> str:
        if not getattr(cfg, "configured", False):
            return "还没填 API Key。"
        return ""

    def ui_sections(self) -> tuple[UiSection, ...]:
        out: list[UiSection] = []
        for section in super().ui_sections():
            if section.key == "clone":
                out.append(UiSection(section.key, section.label, CLONE_NOTE, dict(section.meta)))
            elif section.key == "design":
                out.append(
                    UiSection(
                        section.key,
                        section.label,
                        DESIGN_NOTE,
                        {"model": DEFAULT_DESIGN_MODEL},
                    )
                )
            else:
                out.append(section)
        return tuple(out)

    # ------------------------------------------------------------------ #
    # 装配与合成
    # ------------------------------------------------------------------ #

    def build_body(
        self, cfg: MossSettings, req: SynthesisRequest
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        """统一请求 → ``POST /v1/audio/speech`` 请求体与提示列表。"""
        values = req.as_values()
        notes: list[str] = []
        body = apply_mapping(MAPPING, values)

        # 未能换算的语言已被 drop_unmapped 剔除，写入 notes 说明。
        raw_lang = str(values.get("language") or "").strip()
        if raw_lang and "language" not in body:
            notes.append(f"语言「{raw_lang}」不在 MOSS 2.0 语种表内，已按不指定发送。")

        model = (cfg.model or DEFAULT_MODEL).strip()
        body["model"] = model
        body.setdefault("response_format", (cfg.audio_format or "mp3").strip().lower())

        if "expected_duration_sec" in body:
            duration = body["expected_duration_sec"]
            if not isinstance(duration, (int, float)) or duration <= 0:
                raise EngineError("目标时长 expected_duration_sec 必须大于 0。")
            if "flash" not in model.lower():
                body.pop("expected_duration_sec")
                notes.append(
                    f"当前模型 {model} 不支持 expected_duration_sec，已忽略该参数（仅 moss-tts-2.0-flash-preview 支持）。"
                )

        return body, tuple(notes)

    async def synthesize(self, cfg: BaseModel, req: SynthesisRequest) -> SynthesisResult:
        settings = _as_settings(cfg)
        body, notes = self.build_body(settings, req)
        result = await client.synthesize(settings, body, label=self.label)
        if notes:
            return replace(result, notes=(*result.notes, *notes))
        return result

    # ------------------------------------------------------------------ #
    # 音色清单、试听、克隆与设计
    # ------------------------------------------------------------------ #

    async def list_voices(self, cfg: BaseModel, *, token: str = "") -> VoiceList:
        settings = _as_settings(cfg)
        return await client.fetch_voices(
            settings,
            label=self.label,
            scope=settings.voice_scope,
            token=token,
            language=settings.voice_language,
            scene=settings.voice_scene,
            style=settings.voice_style,
            gender=settings.voice_gender,
            keyword=settings.voice_keyword,
        )

    async def count_voices(self, cfg: BaseModel) -> tuple[int | None, str]:
        settings = _as_settings(cfg)
        return await client.count_voices(
            settings,
            label=self.label,
            scope=settings.voice_scope,
            language=settings.voice_language,
            scene=settings.voice_scene,
            style=settings.voice_style,
            gender=settings.voice_gender,
            keyword=settings.voice_keyword,
        )

    async def download_sample(self, cfg: BaseModel, url: str) -> bytes | None:
        return await client.download_preview(_as_settings(cfg), url, label=self.label)

    async def clone_voice(self, cfg: BaseModel, req: CloneRequest) -> VoiceMeta:
        settings = _as_settings(cfg)
        if (req.voice_id or "").strip():
            raise EngineError(
                f"{self.label} 的音色 ID 由平台生成，不能自定义——请将「音色 ID」留空。"
            )
        design = (req.design_prompt or "").strip()
        if design:
            return await client.create_design_voice(
                settings,
                name=(req.name or "").strip(),
                instruction=design,
                preview_text=(req.preview_text or "").strip(),
                label=self.label,
            )

        audio_path = (req.audio_path or "").strip()
        if not audio_path:
            raise EngineError(f"音色克隆需要参考音频，音色设计需要填写描述。（{CLONE_NOTE}）")
        return await client.create_voice(
            settings,
            name=(req.name or "").strip(),
            audio_path=audio_path,
            description=(req.transcript or "").strip(),
            label=self.label,
        )
