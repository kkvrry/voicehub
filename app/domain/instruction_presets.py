"""全局引导指令（``instruction``）默认预设库。

落地 ``docs/voice-taxonomy.md`` §5 规范：

1. **声学可执行公式**：``[核心姿态/情绪] + [语速与节奏] + [音高与尾音走势] + [音量/气息与咬字]``，
   避免抽象文学比喻，直接给出 TTS 模型可执行的发声动作。
2. **三不写原则**：不写性别与固有嗓音质地、不写精确倍速或数值、不写正文副语言标记。
3. **中英双语成对 + 4 字直觉短名 + 场景分组**：每条预设同时提供中文 ``text`` 与英文 ``text_en``，
   供前端与合成链路按正文语言自动匹配。
"""

from __future__ import annotations

from typing import TypedDict

__all__ = [
    "CUSTOM_PRESET_GROUP",
    "ENGINE_FEATURE_GROUP",
    "INSTRUCTION_GROUPS",
    "INSTRUCTION_GROUP_LABELS",
    "INSTRUCTION_PRESETS",
    "InstructionPresetSpec",
]


class InstructionPresetSpec(TypedDict):
    label: str
    text: str
    text_en: str
    group: str


ENGINE_FEATURE_GROUP = "引擎特色"
CUSTOM_PRESET_GROUP = "自定义"

#: 按场景分组的全局默认引导指令：``(组名, ((4字短名, 中文指令, 英文指令), ...))``。
INSTRUCTION_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "旁白叙述",
        (
            (
                "自然口语",
                "像面对面聊天一样自然放松，语速适中，停顿随意思走，不带朗读腔。",
                "Speak naturally as in a casual conversation, moderate pace, relaxed pauses, no announcer tone.",
            ),
            (
                "平稳旁白",
                "语气克制平稳，语速稍缓，字音清晰，句尾自然下沉收住。",
                "Narrate steadily and calmly, slightly slower, clear articulation, endings gently falling.",
            ),
            (
                "清晰播报",
                "咬字圆润清晰，节奏均匀，情绪幅度收窄，句间停顿规整。",
                "Deliver in a crisp broadcast style, even rhythm, restrained emotion, neat pauses between sentences.",
            ),
            (
                "郑重其事",
                "神情庄重笃定，语速略缓，一字一顿将重音落在实词上，句尾沉稳收住。",
                "Speak earnestly and solemnly, slightly slower pace, deliberate stress on key content words, firm downward endings.",
            ),
        ),
    ),
    (
        "情绪张力",
        (
            (
                "压抑怒火",
                "压低音量，语速放慢，重音咬得紧且短促，不提高嗓门。",
                "Speak in a lowered voice, slower pace, tight and clipped stress on key words, without shouting.",
            ),
            (
                "强作镇定",
                "语速刻意维持均匀，音量偏稳，句尾气息略微发紧发颤。",
                "Keep the pace deliberately steady and even, with a faint tension and slight tremor at the endings.",
            ),
            (
                "悲伤克制",
                "语速放慢，音量收轻，尾音自然下坠并略短，克制不哭喊。",
                "Speak slowly and softly, endings falling and slightly cut short, restrained without crying out.",
            ),
            (
                "惊喜上扬",
                "语速加快，起音偏高，重点词与句尾明显上扬，带着笑意与轻快气息。",
                "Speak faster with a higher onset, rising sharply on key words and endings, bright with a hint of a smile.",
            ),
            (
                "焦急催促",
                "语气紧迫急切，语速明显加快，句间停顿极短，起音与重音略抬高。",
                "Speak urgently and briskly, noticeably faster pace, minimal pauses between phrases, slightly raised onset and stress.",
            ),
            (
                "哽咽难言",
                "压着哭意勉强开口，语速断续偏慢，气息微颤不稳，句尾收弱带顿挫。",
                "Speak as if holding back tears, slow and halting pace, unsteady breath with a slight catch, trailing off weakly at endings.",
            ),
            (
                "委屈低回",
                "音量放轻放软，语速偏缓，句中微带停顿，尾音下沉回落显失落。",
                "Speak softly and gently, slower pace with slight hesitations, endings dipping down with a hurt undertone.",
            ),
            (
                "厉声质问",
                "音量抬高且咬字锐利，语速偏快干脆，关键词重压，句尾强势上挑。",
                "Speak sharply with raised volume and crisp articulation, brisk pace, heavy stress on key words, forceful rising endings.",
            ),
            (
                "激昂振奋",
                "气息饱满外放，语速明快有力，音调高扬开阔，句尾铿锵收住。",
                "Speak with full energy and open projection, brisk and vigorous pace, elevated pitch with decisive, resonant endings.",
            ),
        ),
    ),
    (
        "对话博弈",
        (
            (
                "弦外有音",
                "语速放缓，在关键词前微顿半拍并轻加重音，尾音留有余地。",
                "Slow down, pause briefly before key words with subtle emphasis, leaving the endings slightly open.",
            ),
            (
                "轻蔑嘲讽",
                "语调起伏扁平中带冷笑感，尾音微微上挑并拖短，吐字偏松。",
                "Flat tone tinted with a slight sneer, endings flicking up briefly, relaxed and dismissive articulation.",
            ),
            (
                "欲言又止",
                "语速偏慢，句中多次短暂停顿，音量逐词递减，句尾收弱。",
                "Speak slowly with hesitant pauses mid-sentence, volume tapering down toward a weak ending.",
            ),
            (
                "含笑调侃",
                "带着轻松打趣的笑意，语速轻快有弹性，重点词微挑上扬，咬字轻巧。",
                "Speak with a playful, teasing smile, lively and bouncy pace, light articulation with upward lilt on key words.",
            ),
            (
                "敷衍冷淡",
                "态度漫不经心，语调平直少起伏，语速偏松散，句尾敷衍轻落。",
                "Sound indifferent and perfunctory, flat pitch with minimal variation, loose unhurried pace, trailing off casually.",
            ),
        ),
    ),
    (
        "轻柔亲近",
        (
            (
                "低声耳语",
                "极低音量贴耳说话，气息比例明显增加，语速缓慢柔和。",
                "Speak in a soft close whisper, high breathiness, slow and gentle pace.",
            ),
            (
                "温言安抚",
                "语速舒缓，音量柔和饱满，重音圆润不生硬，句尾轻缓过渡。",
                "Speak gently and soothingly, unhurried pace, soft rounded stress, smooth transitions at endings.",
            ),
            (
                "柔声恳求",
                "声音放轻贴近，语速缓而诚恳，关键词略放软拉长，尾音微扬带求意。",
                "Speak softly and closely, unhurried and earnest pace, slightly drawn-out soft stress with gently rising pleading endings.",
            ),
        ),
    ),
)

INSTRUCTION_GROUP_LABELS: tuple[str, ...] = tuple(group for group, _ in INSTRUCTION_GROUPS)

INSTRUCTION_PRESETS: tuple[InstructionPresetSpec, ...] = tuple(
    {"label": label, "text": text, "text_en": text_en, "group": group}
    for group, items in INSTRUCTION_GROUPS
    for label, text, text_en in items
)
