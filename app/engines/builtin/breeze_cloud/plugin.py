"""Breeze Blue 引擎插件——**BreezeTTS 2 的官方云端**（要密钥、按字计费、并发受套餐限制）。

模型与本地那台是同一个 ``breeze-tts-2``，接口却是另一套：音色是平台上的 ``voice_id``，
参考音频要先「克隆」成音色；正文、表演指令、``voice_settings`` 在 JSON 里。

**为什么单独成一台，而不是在本地插件里按下拉地址分流**：

- ``kind`` 是静态声明的。同一个条目无法既"无需密钥、不出本机"又"要密钥、按字计费、
  受并发限制"——界面会把云端请求渲染成本地请求的形状（无密钥格、无计费提示）。
- 请求层几乎没有共用代码：这里是 ``xi-api-key`` + ``voice_id`` 路径 + ``instructions``，
  那边是 base64 参考音频 + ``options.instruction``。能复用的只有情绪指令表与标签写法。
- 音色寻址方式不同：本地音色 = 一段参考音频（每次随请求发），云端音色 = 平台 id。
  两个条目并列，用户按音色能不能落到这台来判断，与核心的凭据判定一致。

**可复用的两件事**：情绪 → 表演指令那张表（同一模型、同一种自然语言指令），以及音频
标签的中文拼写（官方中文正文用 ``[笑]`` 那一套）。英文标签不复用本地那份：云端文档给的是
``(laughs)``，本地 README 给的是 ``(laugh)``，照抄会让英文正文里的标签失效。

**设置页没有「引导指令」这一格**：指令是生成页那一次请求的表演要求，做常驻默认会让每条
都带上同一句话，而云端按字计费。指令的现成说法仍复用 BreezeTTS 2 那份数据文件。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.domain.marks import render_marks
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
from app.engines.builtin.breeze_cloud import client
from app.engines.builtin.breeze_cloud.mapping import (
    MAPPING,
    MARK_MAP,
    MARK_MAP_EN,
    strength_to_cfg,
    with_emotion,
)
from app.engines.builtin.breeze_cloud.settings import BreezeCloudSettings
from app.engines.mapping import EngineMapping, apply_mapping

__all__ = ["BreezeCloudEngine", "mark_map_for"]

SAMPLE_NOTE = (
    "克隆：音频 3 秒以上、5 MB 以内，平台只取前 60 秒并自动转写，无需逐字稿。"
    "设计：一句话描述 + 预览文本，按预览脚本计费一次。"
)

#: 单请求正文上限（官方：默认 1000 字符，提额后最高 2000）。
MAX_CHARS = 1000

#: 中文/日文/韩文字符：用来决定情绪与标签写哪一套，以及克隆时的参考语言。
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
_LATIN = re.compile(r"[A-Za-z]")

#: 面板映射表里的「无落点」原因。云端固定输出与平台固定参数单独列。
_ONLY_TABLE: dict[str, str] = {
    "voice_id": "路径参数：平台上的音色 id（清单或克隆返回）。",
    "format": "查询参数：按容器补成 24kHz profile（wav_24000 等）。",
    "sample_rate": "由输出 profile 固定为 24kHz。",
    "bitrate": "由输出 profile 固定。",
    "channels": "输出固定单声道。",
}

_UNSUPPORTED: dict[str, str] = {
    "reference_audio": "合成只认平台音色 id；参考音频请用「音色克隆」建成音色。",
    "reference_text": "克隆时由平台自己转写参考音频，合成请求不带逐字稿。",
    "reference_language": "参考语言在克隆时由平台判定，合成请求没有这一格。",
    "temperature": "采样温度由平台固定，不可指定。",
    "depth_temperature": "采样参数由平台固定，不可指定。",
    "top_k": "采样参数由平台固定，不可指定。",
    "top_p": "采样参数由平台固定，不可指定。",
    "max_tokens": "生成上限由平台按正文长度决定。",
    "seed": "平台没有种子参数，同一段文本的结果无法逐字节复现。",
    "text_chunk_size": "分段由平台按标点处理（中文超 500 字自动分最多 5 段）。",
    "text_chunk_mode": "分段方式由平台决定，不可指定。",
    "pitch": "平台只有语速与音量，没有音高参数。",
    "lead_silence": "平台没有前静默参数。",
    "lag_silence": "平台没有后静默参数；需要留白只能在成品上拼接。",
}


def _as_settings(cfg: BaseModel) -> BreezeCloudSettings:
    """把框架递来的配置收窄成本引擎模型；类型不对即实现错误，立即炸掉。"""
    assert isinstance(cfg, BreezeCloudSettings)
    return cfg


def mark_map_for(text: str) -> dict[str, str]:
    """按正文语言挑标签写法：中文（含日韩）用方括号中文词，英文用圆括号复数式。"""
    raw = text or ""
    return MARK_MAP if len(_CJK.findall(raw)) >= len(_LATIN.findall(raw)) else MARK_MAP_EN


class BreezeCloudEngine(EnginePlugin):
    """Breeze Blue 官方云端语音合成（``breeze-tts-2``）。"""

    key = "breeze_cloud"
    label = "BreezeTTS Cloud"
    version = "1.0.0"
    #: 注册页带邀请参数：点「获取 API Key」直接进注册流程。
    homepage = "https://breezeblue.ai/zh?code=ZAX9KC"
    homepage_label = "获取 API Key"
    intro = "与本地同一模型，音色与计费在云端。"
    promo = "每日免费 400 积分"

    @classmethod
    def settings_schema(cls) -> type[BaseModel]:
        return BreezeCloudSettings

    @classmethod
    def voice_pull_fields(cls) -> tuple[str, ...]:
        """拉取清单那几格画在「音色」页：拉哪一批、怎么拉，不是常驻配置。"""
        return ("voice_scope", "voice_language", "voice_category", "download_preview")

    def voice_pull_key(self, cfg: BaseModel) -> str:
        """同一组筛选条件共用一条拉取进度（换个分类就是另一条，从头拉）。"""
        settings = _as_settings(cfg)
        return f"{settings.voice_scope}|{settings.voice_language}|{settings.voice_category}"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            kind=KIND_CLOUD,
            voice_listing=True,
            voice_cloning=True,
            # 合成只认平台音色 id：参考音频走克隆，不随请求发。
            reference_audio=False,
            # 一句描述 → 预览 → 保存成音色（见 client.create_design_voice）。
            voice_design=True,
            # 保存后平台给出 voice_id：那条音色的凭据是 id，不是描述。
            design_platform_id=True,
            # 清单按页返回；核心把下一页写回配置，下次从那里继续。
            voice_paging=True,
            # 每条带 preview_url：核心把它下载成样例，库里才有得听。
            preview_sample=True,
            instruction_control=True,
            # 情绪没有枚举字段，写成一句表演指令（落点与指令同一格），属于翻译。
            emotion_control=False,
            max_chars=MAX_CHARS,
            # 官方声明 51 种（multilingual 模型）；这里列常用 20 种，其余照正文交给平台。
            languages=(
                "zh",
                "en",
                "ja",
                "ko",
                "es",
                "fr",
                "de",
                "ru",
                "pt",
                "it",
                "ar",
                "tr",
                "vi",
                "id",
                "th",
                "nl",
                "pl",
                "uk",
                "hi",
                "ms",
            ),
            cross_lingual=True,
            language_note="官方声明 51 种；此处列常用 20 种，其余按正文交给 multilingual 模型",
            language_hint="音色的口音由参考音频决定，语言只影响读法与断句。",
        )

    def synthesis_spec(self) -> SynthesisSpec:
        return SynthesisSpec(
            requires=("voice_id",),
            formats=("wav", "mp3", "flac"),
            reference_formats=(),
            needs_transcript=False,
        )

    def mapping(self) -> EngineMapping:
        return MAPPING

    def unsupported(self) -> dict[str, str]:
        return {**_ONLY_TABLE, **_UNSUPPORTED}

    def dynamic_mappings(self) -> dict[str, tuple[str, str]]:
        """有落点但映射表表达不了的项：情绪并进 ``instructions``。"""
        return {
            "emotion": ("instructions", "写成「情绪：X。」并到表演指令前面。"),
        }

    def mark_map(self) -> dict[str, str]:
        """正文里的语气词标签（中文那套）；英文正文由 :meth:`prepare_text` 换写法。"""
        return MARK_MAP

    def prepare_text(self, text: str) -> str:
        """写法随正文语言变：中文 ``[笑]`` / 英文 ``(laughs)``；不认的标签删掉。"""
        return render_marks(text, mark_map_for(text))

    def readiness(self, cfg: BaseModel) -> str:
        if not getattr(cfg, "configured", False):
            return "还没填 API Key。"
        return ""

    def ui_sections(self) -> tuple[UiSection, ...]:
        """音色页补一句两条路的要求：克隆的音频规格、设计的计费方式。"""
        return tuple(
            UiSection(section.key, section.label, SAMPLE_NOTE, dict(section.meta))
            if section.key == "clone"
            else section
            for section in super().ui_sections()
        )

    # ------------------------------------------------------------------ #
    # 装配
    # ------------------------------------------------------------------ #

    def build_body(self, cfg: BreezeCloudSettings, req: SynthesisRequest) -> dict[str, Any]:
        """统一参数 → ``/v1/text-to-speech/{voice_id}`` 请求体（不含路径与查询参数）。

        顺序：情绪并进指令 → 按映射表落上游给的值 → 补配置默认。指令没给时不写
        ``instructions``（发了空串是"要求一句空指令"，与"没要求"不是一回事）。

        ``guidance_scale`` 的默认与本地同口径：**有指令才补**。没有指令时发 4 只是
        让模型脱离参考音色，云端自己的默认（1.0 + 参考引导）更接近原始音色。
        """
        values = dict(req.as_values())
        instruction = with_emotion(
            str(values.get("instruction") or "").strip(),
            str(values.get("emotion") or "").strip(),
        )
        if instruction:
            values["instruction"] = instruction
        else:
            values.pop("instruction", None)

        body = apply_mapping(MAPPING, values)

        # 模型与语言：只在配置里填了才发。留空是"由平台按语言/正文决定"。
        model = (cfg.model_id or "").strip()
        if model:
            body.setdefault("model_id", model)
        language = (cfg.language_code or "").strip()
        if language:
            body.setdefault("language_code", language)

        voice_settings: dict[str, Any] = body.setdefault("voice_settings", {})
        if instruction and "guidance_scale" not in voice_settings:
            voice_settings["guidance_scale"] = strength_to_cfg(cfg.guidance_scale)
        if not voice_settings:
            body.pop("voice_settings", None)
        return body

    # ------------------------------------------------------------------ #
    # 能力
    # ------------------------------------------------------------------ #

    async def list_voices(self, cfg: BaseModel, *, token: str = "") -> VoiceList:
        """拉一批清单（``token`` 是上次留下的游标，空 = 从头拉）。

        归类、分类名与归档分组都在 :mod:`app.engines.builtin.breeze_cloud.voices`
        里按平台字段定；这里只把筛选条件与游标递给客户端。
        """
        settings = _as_settings(cfg)
        return await client.fetch_voices(
            settings,
            label=self.label,
            voice_type=settings.voice_scope,
            token=token,
            language=settings.voice_language,
            category=settings.voice_category,
        )

    async def count_voices(self, cfg: BaseModel) -> tuple[int | None, str]:
        settings = _as_settings(cfg)
        return await client.count_voices(
            settings,
            label=self.label,
            voice_type=settings.voice_scope,
            language=settings.voice_language,
            category=settings.voice_category,
        )

    async def download_sample(self, cfg: BaseModel, url: str) -> bytes | None:
        return await client.download_preview(_as_settings(cfg), url, label=self.label)

    async def synthesize(self, cfg: BaseModel, req: SynthesisRequest) -> SynthesisResult:
        settings = _as_settings(cfg)
        body = self.build_body(settings, req)
        fmt = (req.format or settings.output_format or "wav").strip()
        return await client.synthesize(
            settings,
            body,
            voice_id=req.voice_id,
            output_format=fmt,
            label=self.label,
        )

    async def clone_voice(self, cfg: BaseModel, req: CloneRequest) -> VoiceMeta:
        """两条路：给描述走设计，给音频走克隆。两条都以「预览 → 保存」结束。

        平台一律生成 ``voice_id``，不接受指定。参考语言优先用配置里的语言；配置
        留空时按描述/预览文本的字符判（中文样本与中文描述都必须报 ``zh``，平台不会
        替你从描述里猜语言）。
        """
        settings = _as_settings(cfg)
        design = (req.design_prompt or "").strip()
        if (req.voice_id or "").strip():
            raise EngineError(
                f"{self.label} 的音色 id 由平台生成，不能指定——把「音色 id」留空即可。"
            )

        language = (settings.language_code or "").strip()
        if design:
            probe = f"{design}{req.preview_text or ''}"
            code = language or ("zh" if _CJK.search(probe) else "en")
            name = (req.name or "").strip() or design[:16]
            result = await client.create_design_voice(
                settings,
                name=name,
                description=design,
                text=(req.preview_text or "").strip(),
                language_code=code,
                guidance_scale=strength_to_cfg(settings.guidance_scale),
                label=self.label,
            )
            return VoiceMeta(
                id=str(result.get("voice_id") or "").strip(),
                name=str(result.get("name") or name).strip(),
                # 描述是这条音色唯一的凭据：改它等于改音色。
                description=design,
                tags=("设计",),
            )

        path = (req.audio_path or "").strip()
        if not path:
            raise EngineError(f"音色克隆需要参考音频，音色设计需要描述（{SAMPLE_NOTE}）。")

        name = (req.name or "").strip() or Path(path).stem or "未命名音色"
        if not language:
            probe = f"{req.transcript or ''}{name}"
            language = "zh" if _CJK.search(probe) else "en"

        result = await client.create_voice(
            settings,
            name=name,
            audio_path=path,
            language_code=language,
            label=self.label,
        )
        return VoiceMeta(
            id=str(result.get("voice_id") or "").strip(),
            name=str(result.get("name") or name).strip(),
            description=f"克隆自 {Path(path).name}",
            tags=("克隆",),
        )
