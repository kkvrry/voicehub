"""Fish Audio S2 Pro 引擎插件——本机 audio.cpp 里的多语种零样本表达型 TTS。

**与云端 ``fish_audio`` 的分工**：

- 云端 ``fish_audio``：按量计费、平台音色 ID（``reference_id``）、支持 mp3/wav/pcm/opus
  与 ``prosody.speed`` / ``prosody.volume``；
- 本机 ``fish_s2_pro``（本插件）：跑在 audio.cpp 的 ``fish_audio`` 家族 GGUF 上，
  无密钥、不出本机、零样本克隆（``voice_ref`` + ``reference_text``）、固定输出 WAV、
  支持 AR 采样控制（``temperature`` / ``top_p`` / ``top_k``）与 ``tag_aware`` 长文本分块。

**两条发声路径**：

1. **零样本克隆**（给了 ``reference_audio``）：把本机 WAV 路径落进 ``voice_ref``，
   同时带 ``reference_text`` 逐字稿（核心在 ``needs_transcript=True`` 下会自动用 ASR 补齐）。
   若给了参考音频却没有逐字稿，发前直接报错，不静默退化。
2. **自由音色**（没给 ``reference_audio``）：不发 ``voice_ref`` / ``reference_text``，
   由模型自行采样音色。

**表达控制**：

- 情绪（``emotion``）与引导指令（``instruction``）在 S2 Pro 里没有独立字段，统一作为
  ``[标签]`` 拼在正文开头（情绪在前、指令在后），与正文内的 ``[[笑]]`` → ``[laughing]``
  共享同一套方括号语法。两者落点相同，不触发「只发一路」。
- 正文语气词由网关统一调用一次 ``prepare_text`` 翻译；表外标签按 ``[{name}]`` 透传。

**没有的能力如实不声明**：没有内置音色清单、不注册平台音色 ID、没有独立音色设计字段、
没有原生语速 / 音量 / 音高 / 前后静默 / 语言开关。上游给了无落点项时在结果 ``notes``
里逐条报「未发送」，不静默丢弃。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.engines.base import (
    KIND_LOCAL,
    Capabilities,
    EngineError,
    EnginePlugin,
    SynthesisRequest,
    SynthesisResult,
    SynthesisSpec,
    param_label,
)
from app.engines.builtin.fish_s2_pro import client
from app.engines.builtin.fish_s2_pro.mapping import (
    CHUNK_MODES,
    MAPPING,
    MARK_MAP,
    MARK_PASSTHROUGH,
)
from app.engines.builtin.fish_s2_pro.settings import FishS2ProSettings
from app.engines.fish_tags import prepare_fish_text, with_expression_tags
from app.engines.mapping import EngineMapping, apply_mapping
from app.engines.seed import resolve_seed as _resolve_seed
from app.infra.loghub import CHANNEL

__all__ = ["MAPPING", "RANDOM_SEED", "FishS2ProEngine", "resolve_seed"]

#: 种子写成负数（约定 ``-1``）= 随机：由插件抽一个非负整数发出去并回报，方便复现。
RANDOM_SEED = -1

#: 上游给了、这一家没有落点且值得随请求报出来的项 → 原因（同时进入参数映射页）。
_UNSUPPORTED: dict[str, str] = {
    "guidance_scale": "本引擎无指令强度参数；表演强弱直接写在 [标签] 里。",
    "speed": "本机 audio.cpp 的 fish_audio 家族无语速倍率参数；快慢可写在 [标签] 里。",
    "volume": "本引擎无原生音量参数。",
    "pitch": "本引擎无原生音高参数。",
    "lead_silence": "本引擎无前静默参数；句内停顿请用 [[停顿]]（落 [pause]）。",
    "lag_silence": "本引擎无后静默参数；句内停顿请用 [[停顿]]（落 [pause]）。",
    "language": "模型按正文自动判定 80+ 语言，没有独立语言参数。",
    "reference_language": "模型按参考音频与逐字稿自动判定，没有参考语言参数。",
}

#: 只在面板参数映射表里出现的恒定量说明（不随每次请求报「未发送」）。
_TABLE_ONLY: dict[str, str] = {
    "voice_id": "以参考音频代表音色，没有内置音色 ID；不给参考音频时由模型自选声音。",
    "format": "输出固定为 WAV。",
    "sample_rate": "输出采样率由模型声码器固定，不可指定。",
    "bitrate": "输出固定为 WAV，无码率参数。",
}


def _as_settings(cfg: BaseModel) -> FishS2ProSettings:
    assert isinstance(cfg, FishS2ProSettings)
    return cfg


def _provided(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def resolve_seed(value: Any) -> tuple[int, str]:
    """决定本次发出的种子（负数 = 随机，抽到的非负整数写回结果说明）。"""
    seed, note = _resolve_seed(value, engine="fish_s2_pro", ceiling=2**31 - 1)
    if seed is None:
        raise EngineError("种子缺失。")
    return seed, note


class FishS2ProEngine(EnginePlugin):
    """Fish Audio S2 Pro（本机 audio.cpp，``family = fish_audio``）。"""

    key = "fish_s2_pro"
    label = "Fish Audio S2 Pro"
    version = "1.0.0"
    homepage = "https://github.com/fishaudio/fish-speech"
    intro = "本机 S2 Pro 零样本克隆，方括号标签控制情绪与演法。"

    @classmethod
    def settings_schema(cls) -> type[BaseModel]:
        return FishS2ProSettings

    def capabilities(self) -> Capabilities:
        return Capabilities(
            kind=KIND_LOCAL,
            voice_listing=False,
            voice_cloning=False,
            voice_design=False,
            reference_audio=True,
            instruction_control=True,
            emotion_control=True,
            # audio.cpp 按 text_chunk_size（默认 200）+ tag_aware 自动切块，不设硬字数上限。
            max_chars=0,
            # 本机单模型服务：并发只会增加排队时间。
            max_concurrency=1,
            # 官方与 model_specs 均声明 80+ 语言、按正文自动判定；此处列统一词表覆盖的 17 种。
            languages=(
                "zh",
                "yue",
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
                "nl",
                "tr",
                "uk",
                "id",
                "vi",
            ),
            cross_lingual=True,
            dialects=("粤语",),
            language_note="模型标称支持 80+ 语言、按正文自动判定；此处列统一词表覆盖的 17 种。",
        )

    def synthesis_spec(self) -> SynthesisSpec:
        return SynthesisSpec(
            # 两条路都通：给参考音频走零样本克隆，不给则由模型自挑声音。
            requires=(),
            formats=("wav",),
            reference_formats=("wav",),
            # 克隆时 audio.cpp 需要参考文本对齐音色上下文；核心会自动识别并写回样例。
            needs_transcript=True,
            # 建议 10–30s 短样例；超过 30s 会挤占上下文并显著拖慢推理，下限 0 不拒短样例。
            reference_duration=(0.0, 30.0),
            extra_schema={
                "type": "object",
                "properties": {
                    "temperature": {
                        "type": "number",
                        "title": "采样温度",
                        "default": 0.8,
                        "exclusiveMinimum": 0,
                        "exclusiveMaximum": 2,
                    },
                    "top_p": {
                        "type": "number",
                        "title": "核采样 Top-P",
                        "default": 0.8,
                        "exclusiveMinimum": 0,
                        "maximum": 1,
                    },
                    "top_k": {
                        "type": "integer",
                        "title": "采样候选 Top-K",
                        "default": 30,
                        "minimum": 1,
                    },
                    "max_tokens": {
                        "type": "integer",
                        "title": "每块生成上限",
                        "default": 1024,
                        "minimum": 0,
                    },
                    "text_chunk_size": {
                        "type": "integer",
                        "title": "分块字数",
                        "default": 200,
                        "minimum": 0,
                    },
                    "text_chunk_mode": {
                        "type": "string",
                        "title": "分块方式",
                        "enum": list(CHUNK_MODES),
                        "default": "tag_aware",
                    },
                },
            },
        )

    def mapping(self) -> EngineMapping:
        return MAPPING

    def unsupported(self) -> dict[str, str]:
        return {**_UNSUPPORTED, **_TABLE_ONLY}

    def dynamic_mappings(self) -> dict[str, tuple[str, str]]:
        """有落点但静态映射表表达不了的项：情绪与指令拼进正文前缀，种子按 -1 抽样。"""
        return {
            "emotion": ("input", "规范情绪词译为英文 [标签] 写在正文开头；未收录词原样保留。"),
            "instruction": ("input", "作为 [自由文本标签] 写在正文开头（排在情绪之后）。"),
            "seed": ("seed", "固定种子；-1 由插件抽样发送，抽到的值写回结果说明。"),
        }

    def mark_map(self) -> dict[str, str]:
        return MARK_MAP

    def mark_passthrough(self) -> str:
        """S2 Pro 接受自由文本方括号标签，表外标签按 ``[名]`` 原样发出。"""
        return MARK_PASSTHROUGH

    def prepare_text(self, text: str) -> str:
        """按 Fish S2 规则翻译语气词标签：停顿按秒数分档，并在标签边界补齐空格。"""
        return prepare_fish_text(text)

    # ------------------------------------------------------------------ #
    # 装配
    # ------------------------------------------------------------------ #

    def build_body(self, cfg: FishS2ProSettings, req: SynthesisRequest) -> dict[str, Any]:
        """只要请求体的场合（与其余本机引擎同一形状）。"""
        return self.build_body_with_notes(cfg, req)[0]

    def build_body_with_notes(
        self, cfg: FishS2ProSettings, req: SynthesisRequest
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        """统一参数 → ``/v1/audio/speech`` 请求体 + 结果说明。

        装配顺序：先落上游显式值，再补配置默认值；情绪与引导指令拼成正文开头的
        ``[标签]``（网关已执行过一次 ``prepare_text``，此处不再重复翻译语气词）。
        """
        values = dict(req.as_values())
        raw_text = str(values.get("text") or "")
        emotion = str(values.get("emotion") or "").strip()
        instruction = str(values.get("instruction") or "").strip()
        if raw_text:
            tagged = with_expression_tags(raw_text, emotion, instruction)
            values["text"] = tagged
            if tagged != raw_text:
                CHANNEL.info(
                    f"情绪/指令拼入正文前缀：{tagged[:120]}",
                    source="engine",
                    engine=self.key,
                )

        body = apply_mapping(MAPPING, values, None)
        body["model"] = cfg.model
        notes: list[str] = []

        # ---- 参考音频与逐字稿：给了参考音频就必须读得到且带逐字稿 ----
        reference = str(body.get("voice_ref") or "").strip()
        if reference:
            source = Path(reference)
            if not source.is_file():
                raise EngineError(
                    f"{self.label} 读不到参考音频：{reference}（文件不存在或已被移动）。"
                )
            body["voice_ref"] = str(source)
            # reference_text 是请求一等字段，不在 SPEC_FIELDS 里，由样例自动带出。
            transcript = str(values.get("reference_text") or "").strip()
            if not transcript:
                raise EngineError(
                    f"{self.label} 克隆音色需要参考音频的逐字稿：请给这条音色的样例补上说话内容。"
                )
            body["reference_text"] = transcript
        else:
            body.pop("voice_ref", None)
            body.pop("reference_text", None)

        # ---- 采样与分块：上游显式值优先，缺省再补配置默认值 ----
        options: dict[str, Any] = body.setdefault("options", {})
        self._guard_options(options, label=self.label)

        options.setdefault("temperature", float(cfg.temperature))
        options.setdefault("top_p", float(cfg.top_p))
        options.setdefault("top_k", int(cfg.top_k))
        if "max_tokens" in options and int(options["max_tokens"]) <= 0:
            options.pop("max_tokens", None)
        elif "max_tokens" not in options and int(cfg.max_tokens or 0) > 0:
            options["max_tokens"] = int(cfg.max_tokens)
        if "text_chunk_size" in options and int(options["text_chunk_size"]) <= 0:
            options.pop("text_chunk_size", None)
        elif "text_chunk_size" not in options and int(cfg.text_chunk_size or 0) > 0:
            options["text_chunk_size"] = int(cfg.text_chunk_size)
        options.setdefault("text_chunk_mode", cfg.text_chunk_mode)

        # ---- 种子：-1 = 随机，由插件抽样发送并把抽到的数报回来 ----
        raw_seed = values.get("seed")
        seed, seed_note = resolve_seed(raw_seed if _provided(raw_seed) else cfg.seed)
        body["seed"] = seed
        notes.append(seed_note)

        ignored = [param_label(key) for key in _UNSUPPORTED if _provided(values.get(key))]
        if ignored:
            notes.append("未发送：" + "、".join(ignored) + "。")
        return body, tuple(notes)

    @staticmethod
    def _guard_options(options: dict[str, Any], *, label: str) -> None:
        """发前拦下明显越界的扩展参数，避免把坏值发给推理服务。"""
        if "temperature" in options:
            temp = float(options["temperature"])
            if not (0.0 < temp < 2.0):
                raise EngineError(f"{label} 的采样温度须在 (0, 2) 区间（收到 {temp}），没有发出去。")
        if "top_p" in options:
            top_p = float(options["top_p"])
            if not (0.0 < top_p <= 1.0):
                raise EngineError(f"{label} 的 top_p 须在 (0, 1] 区间（收到 {top_p}），没有发出去。")
        if "top_k" in options:
            top_k = int(options["top_k"])
            if top_k <= 0:
                raise EngineError(f"{label} 的 top_k 须为正整数（收到 {top_k}），没有发出去。")
        if "text_chunk_mode" in options:
            mode = str(options["text_chunk_mode"]).strip()
            if mode == "default":
                mode = "word_budget"
            if mode not in CHUNK_MODES:
                raise EngineError(
                    f"{label} 不支持分块方式 {mode!r}（可选：{' / '.join(CHUNK_MODES)}），没有发出去。"
                )
            options["text_chunk_mode"] = mode

    # ------------------------------------------------------------------ #
    # 合成
    # ------------------------------------------------------------------ #

    async def synthesize(self, cfg: BaseModel, req: SynthesisRequest) -> SynthesisResult:
        settings = _as_settings(cfg)
        body, notes = self.build_body_with_notes(settings, req)
        result = await client.synthesize(settings, body, label=self.label)
        return SynthesisResult(
            audio=result.audio,
            format=result.format,
            cost_note=result.cost_note,
            notes=notes,
            subtitle_url=result.subtitle_url,
        )
