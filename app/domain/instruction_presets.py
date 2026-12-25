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
                "日常聊天口吻，语速适中，停顿随句意走。",
                "Speak naturally as in casual chat, moderate pace, relaxed pauses.",
            ),
            (
                "平稳旁白",
                "语调克制平稳，语速稍缓，句尾自然下沉。",
                "Narrate steadily and calmly, slightly slower, endings gently falling.",
            ),
            (
                "清晰播报",
                "咬字圆润清晰，节奏均匀，句间停顿规整。",
                "Deliver in a crisp broadcast style, even rhythm, neat pauses.",
            ),
            (
                "郑重其事",
                "吐字庄重笃定，语速略缓，实词重读收稳。",
                "Speak earnestly and solemnly, slightly slower, firm stress on key words.",
            ),
        ),
    ),
    (
        "情绪张力",
        (
            (
                "压抑怒火",
                "压低音量放慢语速，重音咬紧短促不喊。",
                "Lower your voice and slow down, tight clipped stress without shouting.",
            ),
            (
                "强作镇定",
                "语速刻意均匀平稳，句尾气息微紧发颤。",
                "Keep pace and volume deliberately steady, slight tension at endings.",
            ),
            (
                "悲伤克制",
                "放慢放轻，尾音下坠收短，克制不哭喊。",
                "Speak slowly and softly, endings falling short, restrained without crying.",
            ),
            (
                "惊喜上扬",
                "语速加快起音高，句尾明显上扬带笑意。",
                "Speak faster with higher onset, rising brightly at endings with a smile.",
            ),
            (
                "焦急催促",
                "语速明显加快，停顿极短，起音重音抬高。",
                "Speak briskly and urgently, minimal pauses, raised onset and stress.",
            ),
            (
                "哽咽难言",
                "带哭意断续放慢，气息微颤，句尾收弱。",
                "Speak slowly and haltingly with a tearful catch, trailing off weakly.",
            ),
            (
                "委屈低回",
                "音量放轻偏软，语速缓，尾音微颤下沉。",
                "Speak softly and gently, slower pace, endings trembling and dipping down.",
            ),
            (
                "厉声质问",
                "音量抬高咬字锐利，语速快，句尾上挑。",
                "Raise volume with crisp articulation, brisk pace, sharp rising endings.",
            ),
            (
                "激昂振奋",
                "气息饱满语速明快，音调高扬，收尾有力。",
                "Project with full breath and brisk pace, high pitch, decisive endings.",
            ),
        ),
    ),
    (
        "对话博弈",
        (
            (
                "弦外有音",
                "语速放缓，关键词前微顿轻重读，留余韵。",
                "Slow down, pause briefly before key words with light stress, open endings.",
            ),
            (
                "轻蔑嘲讽",
                "语调偏平带冷笑，尾音微挑收短，吐字松。",
                "Flat tone with a slight sneer, endings flicking up and clipped, loose.",
            ),
            (
                "欲言又止",
                "语速偏慢多次短顿，音量渐弱，句尾轻收。",
                "Speak slowly with hesitant pauses, volume tapering toward weak endings.",
            ),
            (
                "含笑调侃",
                "带笑意轻快弹跳，重音微挑，咬字轻巧。",
                "Speak with a playful smile, bouncy pace, light articulation, upward lilt.",
            ),
            (
                "敷衍冷淡",
                "语调平直少起伏，语速松散，句尾轻落。",
                "Flat pitch with minimal variation, loose pace, casual light endings.",
            ),
        ),
    ),
    (
        "轻柔亲近",
        (
            (
                "低声耳语",
                "极低音量贴耳轻说，气声偏多，缓慢柔和。",
                "Speak in a close soft whisper, high breathiness, slow and gentle pace.",
            ),
            (
                "温言安抚",
                "语速舒缓音量柔和，重音圆润，尾音轻落。",
                "Speak gently and soothingly, unhurried pace, rounded stress, soft endings.",
            ),
            (
                "柔声恳求",
                "放轻贴近，语速放缓，重音拉长尾音微扬。",
                "Speak softly and closely, unhurried pace, drawn-out stress, rising endings.",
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
