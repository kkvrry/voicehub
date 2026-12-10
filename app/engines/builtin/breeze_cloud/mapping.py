"""统一参数 → Breeze Blue 请求体：**这一家认哪些、不认哪些，全写在明面上**。

云端是 ElevenLabs 形状的接口（``POST /v1/text-to-speech/{voice_id}``）：音色是平台上的
一个 id，正文与表演指令在 JSON 里，风格参数挂在 ``voice_settings`` 之下。

==================  ==============================  ==================================
统一参数            云端字段                          备注
==================  ==============================  ==================================
``text``            ``text``                        单请求上限 1000 字符
``instruction``     ``instructions``                与正文同语言
``guidance_scale``  ``voice_settings.guidance_scale`` 0–1 → 1–10（0.5 → 4.0）
``speed``           ``voice_settings.speed``        0.5–2.0，原样
``volume``          ``voice_settings.volume``       0.2–2.0 倍率，原样
``use_speaker_boost`` ``voice_settings.use_speaker_boost`` 布尔
``language``        ``language_code``               两字母代码
==================  ==============================  ==================================

``voice_id`` 与 ``format`` **不在这张表里**：前者是 URL 上的路径段，后者是查询参数，
都不是请求体字段。两者由插件装配后交给 ``client``。

没有落点的项由插件的 ``unsupported()`` 逐条写原因：采样参数（``temperature`` /
``top_k`` / ``top_p`` / ``depth_temperature`` / ``max_tokens``）、``seed``、
``text_chunk_*``、``pitch``、前后静默、采样率与码率，以及内联参考音频。

``emotion`` **不在这张表里**：它写成一句表演指令并到 ``instructions``（见
``plugin.build_body``），静态映射表表达不了"两条合一格"。
"""

from __future__ import annotations

from app.engines.mapping import EngineMapping, ParamMapping, register_transform

__all__ = ["MAPPING", "MARK_MAP", "MARK_MAP_EN", "strength_to_cfg", "with_emotion"]


def strength_to_cfg(value):
    """统一「指令强度」（0–1）→ 云端 ``guidance_scale``（1–10）：0.5 → 4.0。

    下限取 1（云端区间从 1 开始），上限取 10。只留一位小数，与本地插件同一刻度——
    同一模型，两边的"中等强度"该落到同一个数上。
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(max(1.0, min(10.0, number * 8.0)), 1)


register_transform("strength_to_cloud_cfg", strength_to_cfg, label="强度 0–1 → CFG 1–10")

#: 语气词标签的**中文写法**：官方在中文正文里用方括号包中文词。
#:
#: 键是统一写法里的规范名（``domain.marks.MARKS``），值是云端的精确拼写——必须
#: 照抄，不能自行翻译；拼错的表现不是报错，而是那串字被当成正文念出来。
MARK_MAP: dict[str, str] = {
    "停顿": "[停顿]",
    "笑": "[笑]",
    "轻笑": "[轻笑]",
    "叹气": "[叹气]",
    "喘气": "[喘息]",
    "吸气": "[吸气]",
    "呼气": "[呼气]",
    "咳嗽": "[咳嗽]",
    "清嗓": "[清嗓]",
    "喷嚏": "[打喷嚏]",
    "吸鼻子": "[吸鼻子]",
    "喷鼻息": "[哼鼻子]",
    "咂嘴": "[咂嘴]",
    "哼唱": "[哼歌]",
    "呻吟": "[呻吟]",
    "打嗝": "[打嗝]",
}

#: 同一批标签的**英文写法**：英文正文用圆括号，动词取第三人称单数 / -ing 形式。
#:
#: 键与中文那份逐条相同；与本地引擎的 ``(laugh)`` 那一套**不是**同一个拼写——
#: 云端文档给的是 ``(laughs)``，照抄本地那份会让英文正文里的标签失效。
MARK_MAP_EN: dict[str, str] = {
    "停顿": "(pause)",
    "笑": "(laughs)",
    "轻笑": "(chuckles)",
    "叹气": "(sighs)",
    "喘气": "(breathing heavily)",
    "吸气": "(inhales)",
    "呼气": "(exhales)",
    "咳嗽": "(coughs)",
    "清嗓": "(clears throat)",
    "喷嚏": "(sneezes)",
    "吸鼻子": "(sniffs)",
    "喷鼻息": "(snorts)",
    "咂嘴": "(smacks lips)",
    "哼唱": "(humming)",
    "呻吟": "(groans)",
    "打嗝": "(burps)",
}

#: 这张表就是"云端要哪几个键"的答案。顺序即装配顺序，正名排在别名之后。
MAPPING = EngineMapping(
    params=(
        ParamMapping("text", "text", required=True, note="要合成的正文。"),
        ParamMapping(
            "instruction",
            "instructions",
            note="表演、语气、演法，用与正文相同的语言写；情绪会并到它前面。",
        ),
        ParamMapping("cfg", "voice_settings.guidance_scale", transform="number", note="别名，原值。"),
        ParamMapping(
            "cfg_scale", "voice_settings.guidance_scale", transform="number", note="别名，原值。"
        ),
        ParamMapping(
            "guidance_scale",
            "voice_settings.guidance_scale",
            transform="strength_to_cloud_cfg",
            note="统一强度 0–1 换算为 1–10（0.5 → 4.0）；没给时用配置里那一格。",
        ),
        ParamMapping(
            "speed", "voice_settings.speed", transform="number", note="语速倍率，平台区间 0.5–2.0。"
        ),
        ParamMapping(
            "volume", "voice_settings.volume", transform="number", note="音量倍率，平台区间 0.01–2.0。"
        ),
        ParamMapping(
            "use_speaker_boost",
            "voice_settings.use_speaker_boost",
            transform="bool",
            note="贴近参考音色；有指令且强度大于 1 时平台会忽略它。",
        ),
        ParamMapping("language", "language_code", note="两字母语言代码，原样发送。"),
    ),
    cautions=(
        "音色是平台上的 voice_id：参考音频要先经「音色克隆」建成音色，不能随请求上传。",
        "单请求正文上限 1000 字符；中文超过 500 字由平台自行分段，段间补 0.25 秒静音。",
        "按字计费（中文每字 2 个单位，10 个单位 = 1 积分）；调用即产生费用。",
        "``instructions`` 必须与正文同语言写，平台不会替你翻译。",
    ),
)


def with_emotion(instruction: str, emotion: str) -> str:
    """情绪并进表演指令：``情绪：X。`` + 原指令。

    云端只认自由文本 ``instructions``，没有情绪枚举字段。认不出的原样保留——
    这一格是自然语言，替用户删掉才是丢信息。
    """
    word = str(emotion or "").strip()
    if not word:
        return instruction
    head = f"情绪：{word}。"
    return f"{head}{instruction}".strip()
