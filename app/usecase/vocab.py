"""用户词表用例：情绪候选与引导指令预设的**生效值**。

产地
----

- 默认情绪：:data:`~app.domain.models.EMOTION_GROUPS`（基础 / 复合 / 态度三组，
  基础 9 + 复合 13 + 态度 5；基础那一组与 MiMo 官方的基础情绪表逐字一致，
  见 ``docs/request-spec.md`` §4.5）；
- 默认引导指令：由全局声学引导指令库（:mod:`~app.domain.instruction_presets`）打底，
  再合并已发现引擎 ``instructions.json`` 中未重复的特色条目（如方言）。曾在前端按引擎
  合并（``presetsOf``），现在后端一次算清：设置页显示的"生效值"就是生成页、试听、
  行参数弹框实际看到的那一份，不会两处对不上。引导指令是自由文本，不支持的引擎
  发请求时那一项会被剔掉，所以合并不按引擎启停增减（见 :func:`_default_instructions`）。

生效规则（两节同一条）
--------------------

- 默认条目按原顺序排，``hidden``（删除）里的不出现；
- ``renamed`` 把默认条目原地改名：位置与分组不变（情绪按默认分组，预设按原顺序）；
- ``custom`` 里与默认**同名**的（情绪是用词、预设是短名）就地覆盖默认的文字，
  不新增一行——想改一句默认预设的措辞，加一条同名自定义即可；
- 其余自定义条目追加在末尾。

删除只改候选表：项目里已经写下的情绪、引导指令是行自己的数据，不因这里删词而变化。
"""

from __future__ import annotations

import re
from typing import Any

from app.domain.emotions import EMOTION_SYNONYMS
from app.domain.instruction_presets import (
    CUSTOM_PRESET_GROUP,
    ENGINE_FEATURE_GROUP,
    INSTRUCTION_GROUP_LABELS,
    INSTRUCTION_PRESETS,
)
from app.domain.models import EMOTION_CHOICES, EMOTION_GROUPS
from app.domain.taxonomy import EMOTION_HINTS, taxonomy_payload
from app.engines.registry import list_engines
from app.infra import vocab as vocab_store
from app.infra.vocab import (
    MAX_CUSTOM_EMOTIONS,
    MAX_CUSTOM_PRESETS,
    MAX_PRESET_TEXT_CHARS,
    MAX_WORD_CHARS,
    VocabError,
)

__all__ = [
    "emotion_groups",
    "emotion_state",
    "emotions",
    "instruction_groups",
    "instruction_state",
    "instructions",
    "save",
    "state",
    "taxonomy",
]


def _default_emotions() -> list[str]:
    """仓库里的默认情绪词（顺序即界面顺序）。"""
    return [word for word, _ in EMOTION_CHOICES]


def _preset_key(text: str) -> str:
    """预设正文的归一形式：去空白与标点、忽略大小写。

    短名不同、句子相同（「朗读」与「旁白」都写「有声书旁白…」）是同一条；
    标点差异（句号/感叹号）也不该在菜单里占两行。
    """
    return re.sub(r"[\s，。；！？、,.!?;:：\"'“”‘’()（）\[\]【】<>《》-]+", "", text or "").lower()


def _default_instructions() -> list[dict[str, str]]:
    """全局默认引导指令库 + **所有已发现**引擎 ``instructions.json`` 的未重复特色条目。

    与启停无关。这一格是自由文本，预设在语义上就是"可以照抄的一句话"，不指向哪台
    引擎；按已启用收束只会让一张静态的说法表随开关增减——停用一台，候选里凭空虚少
    一段，读起来像被删了。发给不认这一格的引擎也无害：装配时按插件声明的参数表
    过滤掉（``usecase/gateway.py``），不报错。

    先加载全局默认指令库（中英双语成对、按场景分组），再合并引擎插件声明中
    短名与正文（含英文正文）均未重复的特色条目（如方言），归入「引擎特色」组。
    """
    merged: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    seen_texts: set[str] = set()
    for preset in INSTRUCTION_PRESETS:
        label = preset["label"]
        text = preset["text"]
        text_en = preset["text_en"]
        seen_labels.add(label)
        for candidate in (text, text_en):
            key = _preset_key(candidate)
            if key:
                seen_texts.add(key)
        merged.append(
            {
                "label": label,
                "text": text,
                "text_en": text_en,
                "group": preset["group"],
            }
        )
    for plugin in list_engines().values():
        for label, text in plugin.field_presets().get("instruction", ()):
            key = _preset_key(text)
            if label in seen_labels or (key and key in seen_texts):
                continue
            seen_labels.add(label)
            if key:
                seen_texts.add(key)
            merged.append(
                {
                    "label": label,
                    "text": text,
                    "group": ENGINE_FEATURE_GROUP,
                }
            )
    return merged


def emotion_state() -> dict[str, Any]:
    """情绪那一节的六件套：默认 / 删除 / 改名 / 自定义 / 生效 / 分组。"""
    user = vocab_store.load_emotions()
    defaults = _default_emotions()
    known = set(defaults)
    # 删一个不在默认里的词没有意义（仓库删词后会留下这种过期条目）：读时滤掉。
    hidden = [word for word in user["hidden"] if word in known]
    hidden_set = set(hidden)
    # 改名只认还在的默认词；删掉的那条不参与生效值。
    renamed = {
        word: target
        for word, target in user["renamed"].items()
        if word in known and word not in hidden_set
    }
    custom = user["custom"]
    effective: list[str] = []
    for word in defaults:
        if word in hidden_set:
            continue
        value = renamed.get(word, word)
        if value not in effective:
            effective.append(value)
    effective += [word for word in custom if word not in effective]
    return {
        "defaults": defaults,
        "hidden": hidden,
        "renamed": renamed,
        "custom": custom,
        "effective": effective,
        "groups": _emotion_groups(hidden, renamed, custom),
        # 默认分组不受删除与改名影响：设置页据此把默认行摆在原组里，删除后可恢复。
        "default_groups": [
            {"label": label, "words": list(words)} for label, words in EMOTION_GROUPS
        ],
        "hints": dict(EMOTION_HINTS),
        "synonyms": dict(EMOTION_SYNONYMS),
    }


def _emotion_groups(
    hidden: list[str], renamed: dict[str, str], custom: list[str]
) -> list[dict[str, Any]]:
    """按 :data:`~app.domain.models.EMOTION_GROUPS` 摆好的生效词；自定义词单独一组。

    分组只是界面上的摆法，**不改生效值**：拼起来与 ``effective`` 逐项相同。
    空组不摆（一整组都被删掉时不该留一个空标题）；手改文件造成的重名也只留一项。
    """
    hidden_set = set(hidden)
    seen: set[str] = set()
    groups: list[dict[str, Any]] = []
    for label, words in EMOTION_GROUPS:
        kept: list[str] = []
        for word in words:
            if word in hidden_set:
                continue
            value = renamed.get(word, word)
            if value in seen:
                continue
            seen.add(value)
            kept.append(value)
        if kept:
            groups.append({"label": label, "words": kept})
    extra = [word for word in custom if word not in seen]
    if extra:
        groups.append({"label": "自定义", "words": extra})
    return groups


def _instruction_groups_from(
    items: list[dict[str, str]], *, include_custom: bool = False
) -> list[dict[str, Any]]:
    """按预设自带 ``group`` 顺序分组摆好；空组不返回。"""
    grouped: dict[str, list[dict[str, str]]] = {}
    order: list[str] = []
    for item in items:
        group_name = item.get("group") or (
            CUSTOM_PRESET_GROUP if include_custom else ENGINE_FEATURE_GROUP
        )
        if group_name not in grouped:
            grouped[group_name] = []
            order.append(group_name)
        grouped[group_name].append(dict(item))
    preferred = [*INSTRUCTION_GROUP_LABELS, ENGINE_FEATURE_GROUP]
    if include_custom:
        preferred.append(CUSTOM_PRESET_GROUP)
    ordered_names = [name for name in preferred if name in grouped]
    ordered_names.extend(name for name in order if name not in ordered_names)
    return [{"label": name, "items": grouped[name]} for name in ordered_names if grouped[name]]


def instruction_state() -> dict[str, Any]:
    """引导指令那一节的七件套：默认 / 删除 / 改名 / 自定义 / 生效 / 分组 / 默认分组。"""
    user = vocab_store.load_instructions()
    defaults = _default_instructions()
    labels = {item["label"] for item in defaults}
    hidden = [label for label in user["hidden"] if label in labels]
    hidden_set = set(hidden)
    renamed = {
        label: target
        for label, target in user["renamed"].items()
        if label in labels and label not in hidden_set
    }
    custom = user["custom"]
    by_label = {item["label"]: item for item in custom}
    effective_defaults: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in defaults:
        key = item["label"]
        if key in hidden_set:
            continue
        # 同名自定义就地顶替默认的文字（位置不变）；改名只换显示名。
        label = renamed.get(key, key)
        if label in seen:
            continue
        override = by_label.get(key)
        entry: dict[str, str] = {
            "label": label,
            "text": (override or item)["text"],
            "group": item["group"],
        }
        if override is not None:
            if override.get("text_en"):
                entry["text_en"] = override["text_en"]
        elif item.get("text_en"):
            entry["text_en"] = item["text_en"]
        effective_defaults.append(entry)
        seen.add(label)
    extra = [
        dict(item)
        for item in custom
        if item["label"] not in labels and item["label"] not in seen
    ]
    effective = [*effective_defaults, *extra]
    groups = _instruction_groups_from(effective_defaults)
    if extra:
        groups.append({"label": CUSTOM_PRESET_GROUP, "items": [dict(item) for item in extra]})
    return {
        "defaults": defaults,
        "hidden": hidden,
        "renamed": renamed,
        "custom": custom,
        "effective": effective,
        "groups": groups,
        "default_groups": _instruction_groups_from(defaults),
    }


def emotions() -> list[str]:
    """生效的情绪候选（生成页规范、创作页下拉、分析提示词都读它）。"""
    return emotion_state()["effective"]


def emotion_groups() -> list[dict[str, Any]]:
    """生效情绪的分组摆法：``[{"label", "words"}, …]``（创作页下拉按它分组）。"""
    return emotion_state()["groups"]


def instructions() -> list[dict[str, str]]:
    """生效的引导指令预设（设置页展示与下游各页点选同一份）。"""
    return instruction_state()["effective"]


def instruction_groups() -> list[dict[str, Any]]:
    """生效引导指令的分组摆法：``[{"label", "items"}, …]``。"""
    return instruction_state()["groups"]


def taxonomy() -> dict[str, Any]:
    """双轨「感性原型 + 声学轴」词表与联想索引（随 ``GET /api/v1/vocab`` 下发）。"""
    return taxonomy_payload()


def state() -> dict[str, Any]:
    """设置页「词表」与全站统一词表那一栏的整包。"""
    return {
        "emotions": emotion_state(),
        "instructions": instruction_state(),
        "taxonomy": taxonomy(),
    }


# --------------------------------------------------------------------------- #
# 保存
# --------------------------------------------------------------------------- #


def _clean_renames(
    renamed: dict[str, str] | None, known: set[str]
) -> dict[str, str]:
    """默认条目改名：只认还在默认里的键，空值与同名条目丢掉。"""
    cleaned: dict[str, str] = {}
    for key, value in (renamed or {}).items():
        word = str(key or "").strip()
        target = str(value or "").strip()
        if word not in known or not target or target == word:
            continue
        if len(target) > MAX_WORD_CHARS:
            raise VocabError(
                f"「{word}」改名太长：「{target[:MAX_WORD_CHARS]}……」超过 {MAX_WORD_CHARS} 字。"
            )
        cleaned[word] = target
    return cleaned


def _check_custom_emotions(custom: list[str], default_words: set[str]) -> list[str]:
    """自定义情绪词：不空、不长、不与生效中的默认词重名、不超量。"""
    if len(custom) > MAX_CUSTOM_EMOTIONS:
        raise VocabError(
            f"自定义情绪词太多：{len(custom)} 个，最多 {MAX_CUSTOM_EMOTIONS} 个。"
        )
    seen: set[str] = set()
    for word in custom:
        if word in default_words:
            raise VocabError(f"「{word}」是默认情绪词，无需重复添加。")
        if word in seen:
            raise VocabError(f"情绪词重复：「{word}」。")
        seen.add(word)
        if len(word) > MAX_WORD_CHARS:
            raise VocabError(f"情绪词太长：「{word[:MAX_WORD_CHARS]}……」超过 {MAX_WORD_CHARS} 字。")
    return custom


def _check_emotion_labels(
    hidden: list[str], renamed: dict[str, str], custom: list[str]
) -> None:
    """生效值里不能出现两个同名词：改名撞上默认、自定义撞上改名都拦下。"""
    hidden_set = set(hidden)
    seen: set[str] = set()
    for word in _default_emotions():
        if word in hidden_set:
            continue
        value = renamed.get(word, word)
        if value in seen:
            raise VocabError(f"改名后出现重名：「{value}」。")
        seen.add(value)
    for word in custom:
        if word in seen:
            raise VocabError(f"「{word}」与默认词或改名后的词重复。")
        seen.add(word)


def _check_custom_instructions(custom: list[dict[str, str]]) -> list[dict[str, str]]:
    """自定义预设：短名与句子都要有、短名不重复、不超长、不超量。"""
    if len(custom) > MAX_CUSTOM_PRESETS:
        raise VocabError(
            f"自定义预设太多：{len(custom)} 条，最多 {MAX_CUSTOM_PRESETS} 条。"
        )
    seen: set[str] = set()
    for item in custom:
        label = item["label"]
        if label in seen:
            raise VocabError(f"预设短名重复：「{label}」。")
        seen.add(label)
        if len(label) > MAX_WORD_CHARS:
            raise VocabError(f"预设短名太长：「{label[:MAX_WORD_CHARS]}……」超过 {MAX_WORD_CHARS} 字。")
        if len(item["text"]) > MAX_PRESET_TEXT_CHARS:
            raise VocabError(
                f"「{label}」的句子超过 {MAX_PRESET_TEXT_CHARS} 字：{item['text'][:20]}……"
            )
        text_en = item.get("text_en") or ""
        if text_en and len(text_en) > MAX_PRESET_TEXT_CHARS:
            raise VocabError(
                f"「{label}」的英文句子超过 {MAX_PRESET_TEXT_CHARS} 字：{text_en[:20]}……"
            )
    return custom


def _check_instruction_labels(
    hidden: list[str], renamed: dict[str, str], custom: list[dict[str, str]]
) -> None:
    """生效预设的短名不能重复；自定义只覆盖默认的文字，不另占一行。"""
    defaults = _default_instructions()
    default_labels = {item["label"] for item in defaults}
    hidden_set = set(hidden)
    seen: set[str] = set()
    for item in defaults:
        if item["label"] in hidden_set:
            continue
        label = renamed.get(item["label"], item["label"])
        if label in seen:
            raise VocabError(f"改名后预设重名：「{label}」。")
        seen.add(label)
    for item in custom:
        if item["label"] in default_labels:
            continue
        if item["label"] in seen:
            raise VocabError(f"「{item['label']}」与默认预设或改名后的名字重复。")
        seen.add(item["label"])


def save_emotions(
    hidden: list[str], custom: list[str], renamed: dict[str, str] | None = None
) -> dict[str, Any]:
    """保存情绪那一节（整节替换差别），回新的整包。

    删除只进 ``hidden``：项目行上的情绪是行自己的数据，这里不动它。
    """
    defaults = _default_emotions()
    known = set(defaults)
    hidden = [word for word in hidden if word in known]
    cleaned = _clean_renames(renamed, known)
    hidden_set = set(hidden)
    active = {
        cleaned.get(word, word) for word in defaults if word not in hidden_set
    }
    _check_custom_emotions(custom, active)
    _check_emotion_labels(hidden, cleaned, custom)
    vocab_store.save_emotions(hidden, custom, cleaned)
    return emotion_state()


def save_instructions(
    hidden: list[str],
    custom: list[dict[str, str]],
    renamed: dict[str, str] | None = None,
) -> dict[str, Any]:
    """保存指令那一节（整节替换差别），回新的整包。"""
    known = {item["label"] for item in _default_instructions()}
    hidden = [label for label in hidden if label in known]
    cleaned = _clean_renames(renamed, known)
    _check_custom_instructions(custom)
    _check_instruction_labels(hidden, cleaned, custom)
    vocab_store.save_instructions(hidden, custom, cleaned)
    return instruction_state()


def save(
    *, emotions: dict[str, Any] | None = None, instructions: dict[str, Any] | None = None
) -> dict[str, Any]:
    """按节局部保存：没给的那一节不动（用户文件里那一份原样保留）。

    :param emotions: ``{"hidden", "renamed", "custom"}``；``None`` = 这一节不改。
    :param instructions: 同形状，``custom`` 是 ``[{"label","text"}]``。
    """
    if emotions is not None:
        save_emotions(
            emotions.get("hidden") or [],
            emotions.get("custom") or [],
            emotions.get("renamed") or {},
        )
    if instructions is not None:
        save_instructions(
            instructions.get("hidden") or [],
            instructions.get("custom") or [],
            instructions.get("renamed") or {},
        )
    return state()
