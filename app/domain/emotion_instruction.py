"""情绪 → 一句引导指令：没有情绪枚举、但有自由文本指令的引擎共用的翻译表。

为什么放在 domain
----------------

同一张表要被 BreezeTTS 2 / CosyVoice3 / DotTTS 共用。措辞是产品决定，不是某台
引擎的私有参数——改一句，三台一起变，不各写一份迟早对不上。

**语言跟着正文走**：官方要求指令语言与正文语言一致（BreezeTTS 2 的 README 原话是
``Match the instruction language to the target text``；CosyVoice3 / DotTTS 的
instruct 模板同样按自然语言理解）。所以值成对存：中文正文用中文句，英文正文用
英文句。判法是"拉丁字母比中文字符多"——与 Breeze 选括号的尺子同一把。

**认不出的自定义情绪不丢**：套模板 ``用「X」的语气朗读。`` / ``Speak in a "X"
tone.``，至少让那个词进到模型能读懂的位置。空情绪返回空串，调用方按"没要求"处理。
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from app.domain.emotions import canonical_emotion

__all__ = ["EMOTION_INSTRUCTIONS", "emotion_instruction"]

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")
_LATIN = re.compile(r"[A-Za-z]")

#: 规范情绪词 → ``(中文写法, 英文写法)``。
#:
#: 键是 :data:`~app.domain.models.EMOTIONS` 里的规范词；同义写法（兴奋 / 愤怒 /
#: 恐惧…）先经 :func:`~app.domain.emotions.canonical_emotion` 归一，免得同一情绪
#: 因为用词不同而落到模板句上。
#:
#: 为什么不在 ``instructions.json`` 里：那份文件是"给人挑的现成说法"，而这里是
#: "情绪必须有个落点"的映射，前者可以删改、后者删掉就是功能缺口。
EMOTION_INSTRUCTIONS: dict[str, tuple[str, str]] = {
    # 正向愉悦
    "开心": ("用开心、轻快的语气朗读。", "Speak in a happy, cheerful tone."),
    "兴奋": ("语速偏快，起音上扬，透出兴奋感。", "Speak in an excited, upbeat tone at a brisker pace."),
    "欣慰": ("语气温和舒展，带着欣慰暖意朗读。", "Speak in a gratified, warm, relaxed tone."),
    "得意": ("声调微挑上扬，松弛而得意地朗读。", "Speak in a smug, relaxed, rising tone."),
    "释然": ("气息彻底放松，尾音舒展平稳落下。", "Speak in a relieved, relaxed tone with settled endings."),
    # 柔情恳切
    "温柔": ("音量柔和，语速舒缓，字音圆润轻落。", "Speak in a gentle, warm tone with a soft, unhurried pace."),
    "感动": ("语速放缓，气息微颤带真诚起伏。", "Speak in a moved tone with a slight emotional tremor."),
    "害羞": ("音量收轻，气息偏弱，语速微带迟疑。", "Speak in a shy, quiet tone with soft, hesitant breath."),
    "撒娇": ("声调偏软，尾音刻意拉长并微微上翘。", "Speak in a coquettish, soft tone, drawing out upward endings."),
    "恳求": ("音量放轻贴近，语速急切而诚恳请求。", "Speak in a pleading, urgent, close and earnest tone."),
    # 伤感低落
    "悲伤": ("语气悲伤低落，语速放慢，尾音收弱。", "Speak in a sad, low tone, slower with fading endings."),
    "崩溃": ("气息急促失控，带哭腔起伏强烈地朗读。", "Speak in a breaking, sobbing tone with unstable breath."),
    "委屈": ("声线偏软低回，句尾微颤带委屈收弱。", "Speak in a wronged, subdued tone with trembling weak endings."),
    "失望": ("语速偏缓，尾音沉落收短，透出失落。", "Speak in a disappointed tone with falling, cut-short endings."),
    "失落": ("音量收轻，语速放缓，尾音低落消散。", "Speak in a wistful, downcast tone trailing off softly."),
    "愧疚": ("压低音量，语速略缓，咬字收敛发紧。", "Speak in a guilty, lowered, slightly restrained tone."),
    "无奈": ("语速放缓，句尾轻叹泄气并自然落下。", "Speak in a resigned, unhurried tone with a soft drop."),
    # 强硬对抗
    "愤怒": ("音量增强，重音强硬紧绷，语速偏快。", "Speak in an angry, firm, intense tone."),
    "烦躁": ("语速偏急，咬字生硬短促，透出不耐。", "Speak in an irritable, clipped, impatient tone."),
    "嫉妒": ("压低声线，咬字紧绷带刺，略显冷硬。", "Speak in a jealous, tight, slightly sharp tone."),
    "轻蔑": ("语调偏平带冷笑感，句尾轻挑后收短。", "Speak in a contemptuous, sneering tone with clipped endings."),
    "嘲讽": ("起伏刻意上挑带讽意，重音拖长刺耳。", "Speak in a sarcastic tone with exaggerated rising stress."),
    "厌恶": ("声线发紧发硬，咬字干脆嫌弃地收住。", "Speak in a disgusted, tense, curtly dismissive tone."),
    # 紧张惊疑
    "恐惧": ("音量放轻，气息不稳发颤，语速紧促。", "Speak in a frightened, quiet, trembling tone."),
    "焦急": ("语速明显加快，停顿极短，起音偏高。", "Speak in an urgent, hurried tone with minimal pauses."),
    "忐忑": ("语速迟疑微顿，气息略紧，尾音不稳。", "Speak in an uneasy, hesitant, slightly shaky tone."),
    "担忧": ("压低声线，语速略缓，重音发紧发沉。", "Speak in a worried, lowered, slightly tense tone."),
    "疑惑": ("句尾明显上扬，语速微顿带迟疑感。", "Speak in a puzzled, hesitant tone with rising endings."),
    "惊讶": ("起音骤然抬高，语速略快，尾音上扬。", "Speak in a surprised tone with a sharp rise."),
    # 平稳克制
    "平静": ("语气平静舒缓，语速均匀，起伏较小。", "Speak in a calm, steady, even tone."),
    "严肃": ("咬字端正收住，语速适中，不带笑意。", "Speak in a serious, contained tone without warmth."),
    "坚定": ("吐字笃定有力，重音落在实词，收尾稳。", "Speak in a determined, resolute tone with firm endings."),
    "冷漠": ("语调平直无波，少重音，疏离冷淡。", "Speak in a cold, flat, detached tone."),
    "厌倦": ("语速偏慢散漫，音量微弱，少起伏。", "Speak in a weary, listless, low-energy tone."),
    # 旧词直通：候选里没有它了，但老项目的行还写着——照旧给一句，
    # 别让它掉到模板句（「用「中性」的语气朗读。」读起来不像话）。
    "中性": ("用自然、平稳的语气朗读。", "Speak in a natural, neutral tone."),
}


def emotion_instruction(
    emotion: str,
    text: str,
    *,
    overrides: Mapping[str, tuple[str, str]] | None = None,
) -> str:
    """情绪 → 引导指令；空情绪返回空串。

    正文语言按"中文字符与拉丁字母谁多"判，于是"中文正文配中文指令、英文正文配
    英文指令"不需要调用方再说一遍。

    ``overrides`` 给某一台引擎换更具体的说法（键仍是规范情绪词）：有的 instruct
    模板对短句、温和句响应很弱，同一档情绪写得更具体才动得起来。没覆盖到的情绪
    仍走共用表。

    认不出的自定义情绪走模板：中文正文 ``用「X」的语气朗读。``，英文正文
    ``Speak in a "X" tone.``——至少让那个词进到模型能读懂的位置，而不是当作
    "没有情绪"丢掉。
    """
    raw = (emotion or "").strip()
    if not raw:
        return ""
    key = canonical_emotion(raw) or raw
    pair = (overrides or {}).get(key) or EMOTION_INSTRUCTIONS.get(key)
    english = len(_LATIN.findall(text or "")) > len(_CJK.findall(text or ""))
    if pair is not None:
        return pair[1] if english else pair[0]
    return f'Speak in a "{key}" tone.' if english else f"用「{key}」的语气朗读。"
