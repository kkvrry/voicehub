"""Fish Audio S2+ 家族共用的表达标签与语气词翻译（云端 ``fish_audio`` 与本机 ``fish_s2_pro`` 共用）。

S2 Pro / S2.1 Pro 的表达控制统一使用正方形括号 ``[标签]``，不是专用 control token，
而是由模型按自然语言隐式映射到声学变化：

1. **情绪词表**（:data:`EMOTION_TAGS`）：优先落到官方 Emotion Reference 的 49 个标准情绪词
   （如 ``scared`` / ``upset`` / ``moved`` / ``confused`` / ``bored`` / ``nostalgic`` / ``proud``），
   避免冷门直译（如 ``coquettish`` / ``aggrieved``）；「中性」按规范不发标签。
2. **语气词表**（:data:`MARK_MAP`）：优先落到官方 Audio Effects 与 S2 Pro 模型卡高频写法
   （``[laughing]`` / ``[chuckling]`` / ``[sighing]`` / ``[groaning]`` / ``[gasping]`` /
   ``[clearing throat]`` / ``[inhale]`` / ``[exhale]`` / ``[panting]``）。
3. **停顿分档与空格边界**（:func:`prepare_fish_text`）：
   - ``[[停顿:秒]]`` 按时长分档映射为 ``[short pause]``（≤0.4s）/ ``[pause]``（≤1.0s）/
     ``[long pause]``（>1.0s）；
   - ``[tag]`` 后若紧跟正文字符（非空白、非句末/停顿标点），自动补一个空格，避免紧贴汉字影响
     分词与模型触发；若前一个字符是 ASCII 字母/数字，也在前侧补一个空格。
"""

from __future__ import annotations

import re

from app.domain.emotions import EMOTION_SYNONYMS as _EMOTION_SYNONYMS
from app.domain.marks import MARK_PATTERN, canonical_mark, normalize_marks

__all__ = [
    "EMOTION_SYNONYMS",
    "EMOTION_TAGS",
    "MARK_MAP",
    "MARK_PASSTHROUGH",
    "emotion_tag",
    "instruction_tag",
    "prepare_fish_text",
    "with_expression_tags",
]

#: 规范情绪词 → Fish Audio S2 方括号标签内容（英文，不含方括号）。
#:
#: 对照 ``docs.fish.audio/api-reference/emotion-reference``（Basic 24 + Advanced 25）：
#: 优先落官方标准情绪词，少量无单词对应项用简洁常用英文短语；认不出的自定义词原样透传。
#: 「中性」在项目规范里等于「没有情绪」，返回空串不发标签。
EMOTION_TAGS: dict[str, str] = {
    # 正向愉悦
    "开心": "happy",
    "兴奋": "excited",
    "欣慰": "satisfied",
    "得意": "proud",
    "释然": "relieved",
    # 柔情恳切
    "温柔": "gentle",
    "感动": "moved",
    "害羞": "shy",
    "撒娇": "playful and sweet",
    "恳求": "pleading",
    # 伤感低落
    "悲伤": "sad",
    "崩溃": "crying",
    "委屈": "upset",
    "失望": "disappointed",
    "失落": "wistful",
    "愧疚": "guilty",
    "无奈": "resigned",
    # 强硬对抗
    "愤怒": "angry",
    "烦躁": "irritable",
    "嫉妒": "jealous",
    "轻蔑": "contemptuous",
    "嘲讽": "sarcastic",
    "厌恶": "disgusted",
    # 紧张惊疑
    "恐惧": "scared",
    "焦急": "urgent",
    "忐忑": "anxious",
    "担忧": "worried",
    "疑惑": "confused",
    "惊讶": "surprised",
    # 平稳克制
    "平静": "calm",
    "严肃": "serious",
    "坚定": "determined",
    "冷漠": "indifferent",
    "厌倦": "bored",
    # 旧词兼容：候选表里已移出，老项目行仍可能携带
    "中性": "",
}

#: 同义词 → 规范词（与项目统一词表对齐）。
EMOTION_SYNONYMS: dict[str, str] = dict(_EMOTION_SYNONYMS)

#: 正文内嵌语气词标签：统一规范名（``domain.marks.MARKS``）→ Fish S2 原生方括号写法。
#:
#: 核对自 Fish Audio Emotion Reference（Audio Effects）与 S2 Pro 模型卡常见标签表：
#: 动作类统一采用动名词形式（``[chuckling]`` / ``[sighing]`` / ``[groaning]`` /
#: ``[gasping]`` / ``[clearing throat]`` / ``[coughing]`` / ``[sneezing]`` / ``[sniffing]``），
#: 呼吸对齐 S2 Pro 高频词 ``[inhale]`` / ``[exhale]``。
#: ``停顿`` 在此登记代表写法 ``[pause]``，实际翻译由 :func:`prepare_fish_text` 按秒数分档。
MARK_MAP: dict[str, str] = {
    "停顿": "[pause]",
    "笑": "[laughing]",
    "轻笑": "[chuckling]",
    "叹气": "[sighing]",
    "换气": "[inhale]",
    "喘气": "[panting]",
    "吸气": "[inhale]",
    "呼气": "[exhale]",
    "倒吸气": "[gasping]",
    "咳嗽": "[coughing]",
    "清嗓": "[clearing throat]",
    "喷嚏": "[sneezing]",
    "吸鼻子": "[sniffing]",
    "哼唱": "[humming]",
    "嗯": "[hmm]",
    "呻吟": "[groaning]",
}

#: 表外标签写法模板：Fish S2 接受自由文本方括号标签，原样带方括号发出。
MARK_PASSTHROUGH = "[{name}]"

#: 紧跟在 ``[tag]`` 后不需要额外补空格的字符（空白与常见收束/停顿标点）。
_NO_SPACE_AFTER = frozenset(" \t\r\n，。！？；：、,.!?;:）」』”’)]")

#: 紧邻在 ``[tag]`` 前需要补一个空格的字符（ASCII 单词/数字，避免 ``hello[laughing]`` 粘连）。
_ASCII_WORD_CHAR = re.compile(r"[A-Za-z0-9]")

_NORMALIZED_MARKS: dict[str, str] = normalize_marks(MARK_MAP)


def _strip_brackets(value: str) -> str:
    """剥掉标签内部的方括号，避免提前截断 ``[...]`` 语法。"""
    return value.replace("[", "").replace("]", "").strip()


def emotion_tag(word: str) -> str:
    """规范情绪词 → Fish S2 标签内容（不含方括号）；「中性」与空串返回空串，未收录词原样返回。"""
    text = _strip_brackets(str(word))
    if not text:
        return ""
    canonical = EMOTION_SYNONYMS.get(text, text)
    if canonical in EMOTION_TAGS:
        return _strip_brackets(EMOTION_TAGS[canonical])
    return _strip_brackets(canonical)


def instruction_tag(text: str) -> str:
    """引导指令 → Fish S2 标签内容（不含方括号）；空串表示未要求。"""
    return _strip_brackets(str(text))


def with_expression_tags(text: str, emotion: str, instruction: str) -> str:
    """把情绪与引导指令写成正文开头的 ``[标签]``（顺序固定：情绪在前、指令在后）。"""
    tags: list[str] = []
    emo = emotion_tag(emotion) if emotion else ""
    if emo:
        tags.append(f"[{emo}]")
    ins = instruction_tag(instruction) if instruction else ""
    if ins:
        tags.append(f"[{ins}]")
    return f"{' '.join(tags)} {text}" if tags else text


def _pause_tag(raw_arg: str | None) -> str:
    """``[[停顿:秒]]`` → 按时长分档的 S2 停顿标签（不假装支持精确秒数）。"""
    text = (raw_arg or "").strip()
    if not text:
        return "[pause]"
    try:
        seconds = float(text)
    except ValueError:
        return "[pause]"
    if seconds <= 0:
        return "[pause]"
    if seconds <= 0.4:
        return "[short pause]"
    if seconds <= 1.0:
        return "[pause]"
    return "[long pause]"


def prepare_fish_text(text: str) -> str:
    """把正文里的 ``[[标签]]`` 译成 Fish S2 方括号写法，并按停顿时长分档、规范空格边界。"""
    source = text or ""
    if "[[" not in source:
        return source

    pieces: list[str] = []
    cursor = 0
    length = len(source)

    for match in MARK_PATTERN.finditer(source):
        start, end = match.span()
        before = source[cursor:start]
        if before:
            pieces.append(before)

        name = canonical_mark(match.group(1))
        if name == "停顿":
            native = _pause_tag(match.group(2))
        else:
            native = _NORMALIZED_MARKS.get(name, "").strip()
            if not native:
                clean = _strip_brackets(name)
                native = MARK_PASSTHROUGH.format(name=clean) if clean else ""

        if native:
            prev_char = pieces[-1][-1] if pieces and pieces[-1] else ""
            if prev_char and _ASCII_WORD_CHAR.match(prev_char):
                pieces.append(" ")
            pieces.append(native)
            next_char = source[end] if end < length else ""
            if next_char and next_char not in _NO_SPACE_AFTER:
                pieces.append(" ")

        cursor = end

    if cursor < length:
        pieces.append(source[cursor:])
    return "".join(pieces)
