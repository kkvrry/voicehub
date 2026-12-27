"""统一参数 → MOSS 2.0 ``POST /v1/audio/speech`` 请求体映射。

MOSS 2.0 合成接口接收 OpenAI 风格的精简 JSON：``model`` / ``input`` / ``voice_id`` /
``language`` / ``response_format`` / ``delivery_method``，以及 Flash 模型专有的
``expected_duration_sec``。没有语速、音量、音高、情绪、引导指令或种子参数。
"""

from __future__ import annotations

from typing import Any

from app.engines.mapping import EngineMapping, ParamMapping, register_transform

__all__ = [
    "LANGUAGE_TO_MOSS",
    "MAPPING",
    "MARK_MAP",
    "MOSS_LANGUAGES",
    "MOSS_NATIVE_LANGUAGES",
    "UNSUPPORTED",
    "to_moss_language",
]

#: MOSS 2.0 官方支持的 42 语种英文全称（``POST /v1/audio/speech`` 的 ``language`` 值）。
MOSS_NATIVE_LANGUAGES: tuple[str, ...] = (
    "Arabic",
    "Belarusian",
    "Bosnian",
    "Bulgarian",
    "Catalan",
    "Chinese",
    "Croatian",
    "Czech",
    "Danish",
    "Dutch",
    "English",
    "Farsi",
    "Filipino",
    "Finnish",
    "French",
    "Georgian",
    "German",
    "Greek",
    "Hindi",
    "Hungarian",
    "Icelandic",
    "Indonesian",
    "Italian",
    "Japanese",
    "Korean",
    "Latvian",
    "Lithuanian",
    "Macedonian",
    "Malay",
    "Norwegian",
    "Polish",
    "Portuguese (Portugal)",
    "Romanian",
    "Russian",
    "Slovak",
    "Slovenian",
    "Spanish (Spain)",
    "Swahili",
    "Swedish",
    "Thai",
    "Turkish",
    "Ukrainian",
    "Vietnamese",
)

_NATIVE_BY_LOWER: dict[str, str] = {name.lower(): name for name in MOSS_NATIVE_LANGUAGES}

#: ISO / BCP-47 代码（小写）→ MOSS 2.0 英文全称。
LANGUAGE_TO_MOSS: dict[str, str] = {
    "ar": "Arabic",
    "be": "Belarusian",
    "bs": "Bosnian",
    "bg": "Bulgarian",
    "ca": "Catalan",
    "zh": "Chinese",
    "yue": "Chinese",
    "hr": "Croatian",
    "cs": "Czech",
    "da": "Danish",
    "nl": "Dutch",
    "en": "English",
    "fa": "Farsi",
    "fil": "Filipino",
    "tl": "Filipino",
    "fi": "Finnish",
    "fr": "French",
    "ka": "Georgian",
    "de": "German",
    "el": "Greek",
    "hi": "Hindi",
    "hu": "Hungarian",
    "is": "Icelandic",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "mk": "Macedonian",
    "ms": "Malay",
    "no": "Norwegian",
    "nb": "Norwegian",
    "nn": "Norwegian",
    "pl": "Polish",
    "pt": "Portuguese (Portugal)",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "es": "Spanish (Spain)",
    "sw": "Swahili",
    "sv": "Swedish",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
}

#: ``Capabilities.languages`` 声明（仅列项目 ``LANGUAGE_CHOICES`` 词表内且 MOSS 2.0 支持的语种）。
MOSS_LANGUAGES: tuple[str, ...] = (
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
    "nl",
    "tr",
    "uk",
    "id",
    "vi",
    "th",
    "hi",
    "ms",
    "bg",
    "bs",
    "ca",
    "cs",
    "da",
    "el",
    "fa",
    "fi",
    "hu",
    "is",
    "lt",
    "no",
    "pl",
    "ro",
    "sk",
    "sl",
    "sv",
    "sw",
    "tl",
)


def to_moss_language(value: Any) -> str | None:
    """ISO / BCP-47 代码或 MOSS 英文全称 → MOSS 2.0 ``language`` 取值；认不出返回 ``None``。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    lower = raw.lower()
    if lower in _NATIVE_BY_LOWER:
        return _NATIVE_BY_LOWER[lower]
    normalized = lower.replace("_", "-")
    if normalized in LANGUAGE_TO_MOSS:
        return LANGUAGE_TO_MOSS[normalized]
    primary = normalized.partition("-")[0]
    if primary in {"cmn", "wuu", "nan", "hsn"}:
        return "Chinese"
    return LANGUAGE_TO_MOSS.get(primary)


register_transform("moss_language", to_moss_language, label="ISO 代码 → MOSS 英文语种名")

#: MOSS 2.0 正文内联停顿标记（0.1–10.0 秒）。
MARK_MAP: dict[str, str] = {
    "停顿": "[pause {sec}s]",
}

#: ``SPEC_FIELDS`` 里无落点的规范参数及原因。
UNSUPPORTED: dict[str, str] = {
    "reference_audio": "MOSS 2.0 合成仅接受平台 voice_id，不支持内联参考音频；请先经「音色克隆」注册。",
    "reference_text": "MOSS 2.0 合成不接受参考音频与逐字稿。",
    "reference_language": "MOSS 2.0 合成不接受参考音频，无参考语言参数。",
    "emotion": "MOSS 2.0 合成接口无情绪参数，模型按正文语境自动演绎。",
    "instruction": "MOSS 2.0 合成接口无引导指令参数（仅「音色设计」模型支持 instruction）。",
    "guidance_scale": "MOSS 2.0 无指令强度参数。",
    "speed": "MOSS 2.0 无语速参数（Flash 模型可通过扩展参数 expected_duration_sec 控制目标时长）。",
    "volume": "MOSS 2.0 无音量参数。",
    "pitch": "MOSS 2.0 无音高参数。",
    "seed": "MOSS 2.0 无随机种子参数。",
    "lead_silence": "MOSS 2.0 无前静默参数；句中停顿可使用 [[停顿:秒]] 标记。",
    "lag_silence": "MOSS 2.0 无后静默参数；句中停顿可使用 [[停顿:秒]] 标记。",
    "sample_rate": "MOSS 2.0 合成接口不开放自定义采样率。",
    "bitrate": "MOSS 2.0 无码率参数，由平台按输出格式决定。",
}

MAPPING = EngineMapping(
    params=(
        ParamMapping(
            "text",
            "input",
            required=True,
            note="要合成的正文；支持 [[停顿:秒]]（转为 [pause Ns]）及拼音/IPA 读音覆盖。",
        ),
        ParamMapping(
            "voice_id",
            "voice_id",
            required=True,
            note="平台音色 ID（来自公开/私有音色库、音色克隆或音色设计）。",
        ),
        ParamMapping(
            "language",
            "language",
            transform="moss_language",
            drop_unmapped=True,
            note="换算为 MOSS 英文语种全称（如 zh → Chinese）；Pro 模型建议显式指定，Flash 留空可自动识别。",
        ),
        ParamMapping(
            "format",
            "response_format",
            note="输出容器（mp3 / wav / flac / aac / opus / pcm），留空使用配置默认。",
        ),
        ParamMapping(
            "expected_duration_sec",
            "expected_duration_sec",
            transform="number",
            label="目标时长（秒）",
            note="仅 moss-tts-2.0-flash-preview 支持（> 0）；使用 Pro 模型时将自动忽略并在提示中说明。",
            warning=True,
        ),
    ),
    constants={"delivery_method": "audio"},
    cautions=(
        "合成接口只认平台 voice_id：参考音频须先经「音色克隆」注册（≤ 10 MB、≤ 30 秒，支持 wav/mp3/m4a/flac）。",
        "计费：MOSS 2.0 三款音频模型统一 ¥0.20 / 万字符（4 积分 / 万字），失败任务不扣费。",
        "并发与限流：单账号合成并发上限 4（音色设计为 1），共享限流 70 RPM / 30,000 RPD。",
        "expected_duration_sec 仅 moss-tts-2.0-flash-preview 支持，moss-tts-2.0-pro-preview 不支持。",
    ),
)
