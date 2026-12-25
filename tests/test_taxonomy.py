"""双轨「感性原型 + 声学轴」词表与微提示的领域守卫测试。"""

from __future__ import annotations

from app.domain.emotions import EMOTION_SYNONYMS
from app.domain.models import AGE_CHOICES, EMOTIONS, TIMBRES, TONES
from app.domain.taxonomy import (
    AGE_LABELS,
    ARCHETYPE_GROUPS,
    ARCHETYPE_NAMES,
    ARCHETYPES,
    DELIVERY_AXES,
    DELIVERY_WORDS,
    EMOTION_HINTS,
    TAXONOMY_HINTS,
    TAXONOMY_SYNONYMS,
    TIMBRE_AXES,
    TIMBRE_WORDS,
    VALID_ARCHETYPE_TRAITS,
    VALID_SYNONYM_TARGETS,
    taxonomy_payload,
)


class TestEmotionHintsAndSynonyms:
    def test_every_canonical_emotion_has_a_short_acoustic_hint(self):
        assert len(EMOTIONS) == 27
        assert set(EMOTION_HINTS) == set(EMOTIONS)
        for word in EMOTIONS:
            hint = EMOTION_HINTS[word]
            assert isinstance(hint, str) and hint.strip()
            assert 4 <= len(hint) <= 8, f"{word} hint length out of 4-8: {hint!r}"

    def test_vocab_reuses_canonical_emotion_synonyms(self, client):
        data = client.get("/api/v1/vocab").json()
        assert data["emotions"]["hints"] == EMOTION_HINTS
        assert data["emotions"]["synonyms"] == EMOTION_SYNONYMS


class TestAcousticAxes:
    def test_timbre_axes_cover_non_age_timbres_without_duplicates(self):
        labels = [label for label, _ in TIMBRE_AXES]
        assert labels == ["音高声区", "共鸣厚薄", "明暗温度", "声带质感", "气流鼻化", "清晰瑕疵"]

        words = [word for _, group in TIMBRE_AXES for word in group]
        assert len(words) == len(set(words)), "timbre_axes 不允许重复词"

        excluded = {"稚嫩", "苍老", "空灵", "清沙"}
        assert set(TIMBRES) - excluded <= TIMBRE_WORDS
        assert excluded.isdisjoint(TIMBRE_WORDS)
        assert {
            "气虚", "压喉", "齿音重", "闷糊", "饱满", "扁平", "空旷", "微沙", "纯净光滑", "颤抖"
        } <= TIMBRE_WORDS

    def test_delivery_axes_cover_all_tones_and_stay_orthogonal(self):
        labels = [label for label, _ in DELIVERY_AXES]
        assert labels == ["节奏起伏", "能量腔调", "亲和灵动", "稳重疏离"]

        words = [word for _, group in DELIVERY_AXES for word in group]
        assert len(words) == len(set(words)), "delivery_axes 不允许重复词"
        assert TIMBRE_WORDS.isdisjoint(DELIVERY_WORDS), "音色轴与语态轴正交无重叠"
        assert set(TONES) <= DELIVERY_WORDS
        assert {
            "自然口语", "播音腔", "朗读腔", "顿挫", "戏剧化", "阳光", "憨厚", "软萌", "知性", "阴郁"
        } <= DELIVERY_WORDS


class TestArchetypesAndSynonyms:
    def test_archetypes_count_groups_names_hints_and_trait_boundaries(self):
        assert len(ARCHETYPES) == 16
        assert ARCHETYPE_GROUPS == ("灵动幼态", "温润亲和", "沉稳气场", "风格张力")
        names = [item["name"] for item in ARCHETYPES]
        assert len(names) == len(set(names))
        assert ARCHETYPE_NAMES.isdisjoint(TIMBRE_WORDS), "感性原型不得与音色轴撞词"
        assert ARCHETYPE_NAMES.isdisjoint(DELIVERY_WORDS), "感性原型不得与语态轴撞词"
        assert {
            "空灵",
            "稚嫩",
            "少年感",
            "甜美灵动",
            "温柔治愈",
            "温润书卷",
            "知性干练",
            "憨直爽朗",
            "端庄大气",
            "清冷孤傲",
            "烟火大叔",
            "沧桑老练",
            "暗黑低语",
            "妖冶魅惑",
            "张扬不羁",
            "阴鸷城府",
        } == ARCHETYPE_NAMES
        # 复合重复词不进入原型按钮，而是走同义词联想
        assert {"空灵稚嫩", "仙气", "松弛少年"}.isdisjoint(ARCHETYPE_NAMES)

        assert AGE_LABELS == frozenset(label for _, label in AGE_CHOICES)
        for item in ARCHETYPES:
            assert item["group"] in ARCHETYPE_GROUPS
            hint = item["hint"]
            traits = item["traits"]
            assert 4 <= len(hint) <= 8, f"{item['name']} hint={hint!r}"
            assert traits, f"{item['name']} traits 不能为空"
            assert len(traits) == len(set(traits)), f"{item['name']} traits 有重复"
            for trait in traits:
                assert trait in VALID_ARCHETYPE_TRAITS, (
                    f"{item['name']} 的特征 {trait!r} 不在有效声学词或 age 标签内"
                )
            # 边界：traits 只能用中文 age 标签（儿童/少年/...），不得混入英文编码（child/teen/...）
            assert not any(trait in {"child", "teen", "young", "middle", "senior"} for trait in traits)

    def test_taxonomy_hints_cover_all_archetypes_and_axis_words(self):
        expected_words = ARCHETYPE_NAMES | TIMBRE_WORDS | DELIVERY_WORDS
        assert expected_words <= set(TAXONOMY_HINTS), (
            f"缺少微提示: {sorted(expected_words - set(TAXONOMY_HINTS))}"
        )
        for item in ARCHETYPES:
            assert TAXONOMY_HINTS[item["name"]] == item["hint"]
        for key, hint in TAXONOMY_HINTS.items():
            assert 4 <= len(hint) <= 8, f"{key} hint={hint!r}"

    def test_taxonomy_synonyms_point_to_valid_canonical_words(self):
        assert len(TAXONOMY_SYNONYMS) >= 40
        for natural_term in (
            "空灵稚嫩", "仙气", "清沙", "烟酒嗓", "娃娃音", "电音", "机械音", "棒读", "御姐", "萝莉", "大叔", "气泡音"
        ):
            assert natural_term in TAXONOMY_SYNONYMS
        assert TAXONOMY_SYNONYMS["空灵稚嫩"] == ["空灵", "稚嫩"]
        assert TAXONOMY_SYNONYMS["清沙"] == ["清亮", "微沙"]
        for term, targets in TAXONOMY_SYNONYMS.items():
            assert targets, f"{term} 同义目标为空"
            assert len(targets) == len(set(targets)), f"{term} 同义目标有重复"
            for target in targets:
                assert target in VALID_SYNONYM_TARGETS, f"{term} -> {target!r} 非有效规范词"

    def test_taxonomy_payload_shape(self):
        payload = taxonomy_payload()
        assert set(payload) == {"archetypes", "timbre_axes", "delivery_axes", "hints", "synonyms"}
        assert len(payload["timbre_axes"]) == 6
        assert len(payload["delivery_axes"]) == 4
