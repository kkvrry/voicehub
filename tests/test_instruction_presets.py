"""引导指令（Instruction）默认预设库的领域守卫测试。

核对 ``docs/voice-taxonomy.md`` §5.2 与 §5.3：
- 4 个场景分组，21 条默认预设（覆盖 §5.3 全部 12 条示范）；
- 每条默认预设具有 4 字中文短名 ``label`` + 中文 ``text``（<= 20 字）+ 英文 ``text_en``；
- 严格遵循三不写原则（不写性别/固有嗓音质地、不写精确倍速数字、不写正文副语言标记）；
- 全局情绪指令覆盖全部 34 规范词与旧词「中性」，中文指令均 <= 20 字；
- 全局库与 5 个引擎的 ``instructions.json`` 均合法且自然收敛。
"""

from __future__ import annotations

import re

from app.domain.emotion_instruction import EMOTION_INSTRUCTIONS
from app.domain.instruction_presets import (
    INSTRUCTION_GROUP_LABELS,
    INSTRUCTION_GROUPS,
    INSTRUCTION_PRESETS,
)
from app.domain.models import EMOTIONS
from app.engines.registry import list_engines
from app.usecase import vocab as vocab_uc

_FORBIDDEN_TIMBRE_OR_GENDER = (
    "男声",
    "女声",
    "男性",
    "女性",
    "老者",
    "老人",
    "少女",
    "少年",
    "大叔",
    "萝莉",
    "沙哑",
    "烟嗓",
    "浑厚",
    "尖细",
    "磁性",
)
_FORBIDDEN_MARK_CHARS = re.compile(r"[\[\]()（）【】<>《》]")
_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")
_HAS_LATIN = re.compile(r"[A-Za-z]")


class TestGlobalInstructionPresets:
    def test_group_structure_and_count(self):
        assert INSTRUCTION_GROUP_LABELS == ("旁白叙述", "情绪张力", "对话博弈", "轻柔亲近")
        assert len(INSTRUCTION_GROUPS) == 4
        assert len(INSTRUCTION_PRESETS) == 21

        # 覆盖 docs/voice-taxonomy.md §5.3 全部 12 条示范场景（播报腔统一为 4 字清晰播报）
        labels = {item["label"] for item in INSTRUCTION_PRESETS}
        assert {
            "自然口语",
            "平稳旁白",
            "清晰播报",
            "压抑怒火",
            "强作镇定",
            "悲伤克制",
            "惊喜上扬",
            "弦外有音",
            "轻蔑嘲讽",
            "欲言又止",
            "低声耳语",
            "温言安抚",
        } <= labels

    def test_each_preset_has_four_char_label_and_bilingual_pair_within_20_chars(self):
        for item in INSTRUCTION_PRESETS:
            label = item["label"]
            text = item["text"]
            text_en = item["text_en"]
            assert len(label) == 4, f"{label!r} 应为 4 字短名"
            assert all("\u4e00" <= ch <= "\u9fff" for ch in label), f"{label!r} 应全为中文"
            assert text.strip() and _HAS_CJK.search(text), f"{label} 中文指令无效: {text!r}"
            assert len(text) <= 20, f"{label} 中文指令超过 20 字({len(text)}): {text!r}"
            assert text_en.strip() and _HAS_LATIN.search(text_en), f"{label} 英文指令无效: {text_en!r}"
            assert not _HAS_CJK.search(text_en), f"{label} 英文指令不应混入中文: {text_en!r}"
            assert "\n" not in text and "\n" not in text_en

    def test_no_duplicate_labels_or_normalized_texts(self):
        labels = [item["label"] for item in INSTRUCTION_PRESETS]
        assert len(labels) == len(set(labels))

        zh_keys = [vocab_uc._preset_key(item["text"]) for item in INSTRUCTION_PRESETS]
        en_keys = [vocab_uc._preset_key(item["text_en"]) for item in INSTRUCTION_PRESETS]
        assert all(zh_keys) and len(zh_keys) == len(set(zh_keys))
        assert all(en_keys) and len(en_keys) == len(set(en_keys))

    def test_three_donts_acoustic_rules(self):
        for item in INSTRUCTION_PRESETS:
            for field in ("text", "text_en"):
                content = item[field]
                assert not re.search(r"\d", content), f"{item['label']}({field}) 含数字: {content!r}"
                assert "倍" not in content, f"{item['label']}({field}) 含倍速字样: {content!r}"
                assert not _FORBIDDEN_MARK_CHARS.search(content), (
                    f"{item['label']}({field}) 含副语言标记括号: {content!r}"
                )
                for forbidden in _FORBIDDEN_TIMBRE_OR_GENDER:
                    assert forbidden not in content, (
                        f"{item['label']}({field}) 含性别/嗓音质地词 {forbidden!r}: {content!r}"
                    )

    def test_emotion_instructions_cover_34_emotions_and_neutral_within_20_chars(self):
        assert "动情" not in EMOTION_INSTRUCTIONS
        assert set(EMOTION_INSTRUCTIONS) == set(EMOTIONS) | {"中性"}
        for key, (zh, en) in EMOTION_INSTRUCTIONS.items():
            assert zh.strip() and len(zh) <= 20, f"{key} 中文指令超过 20 字({len(zh)}): {zh!r}"
            assert en.strip() and _HAS_LATIN.search(en) and not _HAS_CJK.search(en), (
                f"{key} 英文指令无效: {en!r}"
            )
        # 厌恶不应与冷漠相同
        assert EMOTION_INSTRUCTIONS["厌恶"][0] != EMOTION_INSTRUCTIONS["冷漠"][0]


class TestEnginePresetsConvergence:
    def test_engine_instructions_follow_rules_and_converge(self):
        engines = list_engines()
        declared_labels: set[str] = set()
        for key in ("breeze_tts", "fish_audio", "indextts2", "kitta", "mimo"):
            presets = engines[key].field_presets().get("instruction", ())
            assert presets, f"{key} 的 instructions.json 不应为空"
            for label, text in presets:
                declared_labels.add(label)
                assert len(label) == 4, f"{key}:{label!r} 应为 4 字短名"
                assert not re.search(r"\d", text), f"{key}:{label} 含数字: {text!r}"
                assert not _FORBIDDEN_MARK_CHARS.search(text), f"{key}:{label} 含括号标记: {text!r}"
                for forbidden in _FORBIDDEN_TIMBRE_OR_GENDER:
                    assert forbidden not in text, f"{key}:{label} 含禁止词 {forbidden!r}"

        defaults = vocab_uc._default_instructions()
        default_labels = [item["label"] for item in defaults]
        assert len(default_labels) == len(set(default_labels))
        assert declared_labels <= set(default_labels)
