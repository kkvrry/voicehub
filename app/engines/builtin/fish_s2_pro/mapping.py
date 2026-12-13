"""统一参数 → 本机 Fish Audio S2 Pro（audio.cpp）请求体映射与标签翻译表。

服务端形状（audio.cpp ``POST /v1/audio/speech``，``family = fish_audio``）：

======================  =============================  ========================================
统一参数                audio.cpp 落点                 说明
======================  =============================  ========================================
``text``                ``input``                      正文；情绪与引导指令作为 ``[标签]`` 拼在开头
``reference_audio``     ``voice_ref``                  本机 WAV 绝对路径（零样本克隆）
``reference_text``      ``reference_text``             参考音频逐字稿（克隆路径必填）
``emotion``             ``input`` 开头 ``[标签]``      规范中文词译为 S2 英文标签，未收录原样放行
``instruction``         ``input`` 开头 ``[标签]``      自由文本演法标签，与情绪共用正文前缀
``seed``                ``seed``                       顶层非负整数；``-1`` 由插件抽样并回报
``temperature`` 等      ``options.*``                  采样与长文本分块参数（走 ``extra``）
======================  =============================  ========================================

本机推理服务端与云端 ``fish_audio`` 的差异：

- 模型运行在本机 GGUF，没有 ``prosody.speed`` / ``prosody.volume`` / 音色 ID / 格式 / 码率；
- 音色靠 ``voice_ref`` + ``reference_text`` 零样本克隆（不给参考音频时模型自挑声音）；
- 表达控制（情绪、演法、发声事件）仍共享同一套 S2 Pro 方括号标签语法（``[happy]`` /
  ``[laughing]`` / ``[whispering]``），长文本默认 ``tag_aware`` 分块防止切断标签。
"""

from __future__ import annotations

from app.engines.fish_tags import (
    EMOTION_SYNONYMS,
    EMOTION_TAGS,
    MARK_MAP,
    MARK_PASSTHROUGH,
    emotion_tag,
    instruction_tag,
)
from app.engines.mapping import EngineMapping, ParamMapping

__all__ = [
    "CHUNK_MODES",
    "EMOTION_SYNONYMS",
    "EMOTION_TAGS",
    "MAPPING",
    "MARK_MAP",
    "MARK_PASSTHROUGH",
    "emotion_tag",
    "instruction_tag",
]

#: 允许的长文本分块模式（与 ``settings.CHUNK_MODE_CHOICES`` 及实机 schema 同源）。
CHUNK_MODES: tuple[str, ...] = ("tag_aware", "word_budget", "japanese", "endline")


#: 统一参数与本机专有参数 → audio.cpp ``/v1/audio/speech`` 请求体。
MAPPING = EngineMapping(
    params=(
        ParamMapping(
            "text",
            "input",
            required=True,
            note="要合成的正文；情绪与引导指令会作为 [标签] 拼在正文开头。",
        ),
        ParamMapping(
            "reference_audio",
            "voice_ref",
            note="参考音频（本机 WAV 绝对路径）；提供时走零样本克隆（自动带出逐字稿），留空由模型自选声音。",
        ),
        # ---- 本机专有参数（经 extra 下发，前端照 extra_schema 渲染说明） ----
        ParamMapping(
            "temperature",
            "options.temperature",
            transform="number",
            note="语义 token 采样温度，区间 (0, 2)（默认 0.8）。",
        ),
        ParamMapping(
            "top_p",
            "options.top_p",
            transform="number",
            note="核采样累积概率上限，区间 (0, 1]（默认 0.8）。",
        ),
        ParamMapping(
            "top_k",
            "options.top_k",
            transform="int",
            note="采样候选数（默认 30，须为正整数）。",
        ),
        ParamMapping(
            "max_tokens",
            "options.max_tokens",
            transform="int",
            note="每块最大语义 token 数（默认 1024）。",
        ),
        ParamMapping(
            "text_chunk_size",
            "options.text_chunk_size",
            transform="int",
            note="长文本分块字符数（默认 200）。",
        ),
        ParamMapping(
            "text_chunk_mode",
            "options.text_chunk_mode",
            note="分块方式：tag_aware / word_budget / japanese / endline（默认 tag_aware）。",
        ),
    ),
    cautions=(
        "情绪与引导指令都写成正文开头的 [标签]，没有独立字段，也不触发「只发一路」。",
        "提供参考音频时必须同时提供逐字稿（核心会自动识别补齐）；不给参考音频时模型自挑声音。",
        "停顿按时长映射为 [short pause]（≤0.4s）/ [pause]（≤1.0s）/ [long pause]（>1.0s），不保证精确秒数。",
        "S2 的 [标签] 属自然语言表演提示而非固定音效槽，句中音效建议配合语义或拟声词语境更易触发。",
        "长文本默认按 tag_aware 切块，避免把 [happy] 这类方括号标签从中间切断。",
    ),
)
