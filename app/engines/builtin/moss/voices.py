"""MOSS 2.0 音色清单响应解析（公开库 ``/voices/public`` 与私有库 ``/voices/private``）。

公开音色带结构化 ``language`` / ``accent`` / ``gender`` / ``age_range`` / ``voice_tags``，
优先使用平台结构化字段，缺失时回落到 :func:`app.engines.traits.read_traits`。

归档规则（``VoiceMeta.category`` 与 ``VoiceMeta.archive_path`` 严格对齐）：
- 公开音色：取 ``voice_tags`` 中首个 ``taxonomy_key == "scene"`` 的中文名，兜底「未分类」，
  ``archive_path = placement.platform_groups(category)``；
- 私有音色：``category = "我的克隆"``，``archive_path = placement.clone_groups()``。
"""

from __future__ import annotations

from typing import Any

from app.domain import placement
from app.domain.models import LANGUAGES
from app.engines.base import VoiceMeta
from app.engines.builtin.moss.mapping import LANGUAGE_TO_MOSS
from app.engines.builtin.moss.settings import SCENE_LABELS, STYLE_LABELS
from app.engines.traits import parse_tags, read_traits

__all__ = [
    "extract_preview_url",
    "parse_voice_list",
]

#: MOSS ``age_range`` → 本项目年龄代码。
_AGE_MAP: dict[str, str] = {
    "child": "child",
    "juvenile": "teen",
    "adult": "young",
    "middle": "middle",
    "elder": "senior",
}

#: MOSS ``gender`` → 本项目性别代码。
_GENDER_MAP: dict[str, str] = {
    "female": "female",
    "male": "male",
    "neutral": "other",
}

#: MOSS 汉语方言口音（``accent``）→ 本项目方言语言代码。
_ACCENT_TO_DIALECT: dict[str, str] = {
    "cantonese": "yue",
    "sichuan": "cmn-cd",
    "dongbei": "cmn-db",
    "beijing": "cmn-bj",
    "henan": "cmn-zz",
    "taiwan": "cmn-tw",
    "shaanxi": "cmn-xa",
    "shanghai": "wuu-sh",
}

#: MOSS 公开库 ``language`` 筛选键与英文全称 → 本项目语言代码。
_LANG_TO_CODE: dict[str, str] = {
    "zh-cn": "zh",
    "en-us": "en",
    "ja-jp": "ja",
    "ko-kr": "ko",
    "pt-pt": "pt",
    "french": "fr",
    "german": "de",
    "spanish": "es",
    "russian": "ru",
    "farsi": "fa",
    "norwegian": "no",
    "polish": "pl",
    **{moss_name.lower(): code for code, moss_name in LANGUAGE_TO_MOSS.items() if code in LANGUAGES},
}

_CHINESE_DIALECTS = frozenset(
    code
    for code in LANGUAGES
    if code.startswith(("cmn-", "wuu-", "nan-", "hsn-")) or code == "yue"
)


def _voice_items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("data")
    if not isinstance(raw, list):
        raw = payload.get("voices")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _char_field(item: dict[str, Any], key: str) -> str:
    direct = item.get(key)
    if direct is not None and str(direct).strip():
        return str(direct).strip()
    chars = item.get("characteristics")
    if isinstance(chars, dict):
        nested = chars.get(key)
        if nested is not None and str(nested).strip():
            return str(nested).strip()
    return ""


def _scene_category(item: dict[str, Any]) -> str:
    """从 ``voice_tags`` 提取首个场景分类中文名，缺失返回 ``placement.UNCATEGORIZED``。"""
    raw_tags = item.get("voice_tags")
    if isinstance(raw_tags, list):
        for entry in raw_tags:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("taxonomy_key") or "").strip().lower() != "scene":
                continue
            label_zh = str(entry.get("label_zh") or "").strip()
            if label_zh:
                return label_zh
            tag_key = str(entry.get("tag_key") or "").strip().lower()
            if tag_key in SCENE_LABELS:
                return SCENE_LABELS[tag_key]
            label = str(entry.get("label") or "").strip()
            if label:
                return label
    return placement.UNCATEGORIZED


def _language_of(item: dict[str, Any], traits_language: str) -> tuple[str, str]:
    """返回 ``(语言代码, 额外语言标签)``：口音方言优先于泛化的 ``zh``。"""
    accent = _char_field(item, "accent").lower().replace("_", "-")
    if accent in _ACCENT_TO_DIALECT:
        return _ACCENT_TO_DIALECT[accent], ""

    raw_lang = _char_field(item, "language")
    if raw_lang:
        norm = raw_lang.lower().replace("_", "-")
        code = _LANG_TO_CODE.get(norm) or _LANG_TO_CODE.get(norm.partition("-")[0], "")
        if code and code in LANGUAGES:
            if code == "zh" and traits_language in _CHINESE_DIALECTS:
                return traits_language, ""
            return code, ""
        return traits_language, f"语言 {raw_lang}"
    return traits_language, ""


def _tags_of(item: dict[str, Any]) -> tuple[str, ...]:
    out: list[str] = []

    def add(value: str) -> None:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)

    raw_voice_tags = item.get("voice_tags")
    if isinstance(raw_voice_tags, list):
        for entry in raw_voice_tags:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("taxonomy_key") or "").strip().lower() == "scene":
                continue
            tag_key = str(entry.get("tag_key") or "").strip().lower()
            label = (
                str(entry.get("label_zh") or "").strip()
                or STYLE_LABELS.get(tag_key, "")
                or str(entry.get("label") or "").strip()
                or tag_key
            )
            add(label)

    for tag in parse_tags(item.get("tags")):
        add(STYLE_LABELS.get(tag.lower(), tag))

    tone = _char_field(item, "tone")
    if tone and tone.lower() != "unspecified":
        for part in parse_tags(tone):
            add(STYLE_LABELS.get(part.lower(), part))

    accent = _char_field(item, "accent")
    if accent:
        norm_accent = accent.lower().replace("_", "-")
        if norm_accent not in _ACCENT_TO_DIALECT and norm_accent != "standard-mandarin":
            add(accent)

    return tuple(out)


def extract_preview_url(item: dict[str, Any]) -> str:
    """提取试听音频 URL：优先 ``display_assets`` 中的签名地址，回落顶层字段。"""
    assets = item.get("display_assets")
    if isinstance(assets, dict):
        for key in ("preview_audio_url", "audio_sample_url"):
            url = str(assets.get(key) or "").strip()
            if url:
                return url
    for key in ("preview_audio_url", "audio_sample_url"):
        url = str(item.get(key) or "").strip()
        if url:
            return url
    return ""


def parse_voice_list(payload: Any, *, private: bool = False) -> tuple[VoiceMeta, ...]:
    """将 MOSS 列表响应体解析为 ``VoiceMeta`` 元组。"""
    items: list[VoiceMeta] = []
    seen: set[str] = set()
    for item in _voice_items(payload):
        voice_id = str(item.get("id") or item.get("voice_id") or "").strip()
        if not voice_id or voice_id in seen:
            continue
        seen.add(voice_id)

        name = str(item.get("name") or item.get("voice_name") or "").strip()
        description = str(item.get("description") or "").strip()
        traits = read_traits(voice_id=voice_id, name=name, description=description)

        is_private = private or str(item.get("visibility") or "").strip().lower() == "private"
        if is_private:
            category = placement.CLONE_DIR
            archive_path = placement.clone_groups()
        else:
            category = _scene_category(item)
            archive_path = placement.platform_groups(category)

        gender = _GENDER_MAP.get(_char_field(item, "gender").lower(), "") or traits.gender
        age = _AGE_MAP.get(_char_field(item, "age_range").lower(), "") or traits.age
        language, language_tag = _language_of(item, traits.language)

        tags = _tags_of(item)
        if not tags and traits.characteristics:
            tags = traits.characteristics
        if language_tag and language_tag not in tags:
            tags = (*tags, language_tag)

        items.append(
            VoiceMeta(
                id=voice_id,
                name=name or voice_id,
                description=description,
                category=category,
                tags=tags,
                gender=gender,
                age=age,
                language=language,
                preview_url=extract_preview_url(item),
                archive_path=archive_path,
            )
        )
    return tuple(items)
