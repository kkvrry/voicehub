"""``GET /v1/voices`` 的响应解析。

官方响应体：

.. code-block:: json

    {
      "voices": [
        {"voice_id": "voc_x", "name": "晓岚", "origin": "cloned", "voice_type": "personal",
         "language_code": "zh", "gender": "female", "age": "young",
         "tone": ["warm"], "tags": [], "description": "…"}
      ],
      "has_more": false, "total": 1, "page": 1, "page_size": 100
    }

平台给的元数据比别家全（性别、年龄、语气词、语言都有），所以只有缺失时才退回
:func:`app.engines.traits.read_traits` 从名称与说明里认。
"""

from __future__ import annotations

from typing import Any

from app.domain.models import LANGUAGES
from app.engines.base import VoiceMeta
from app.engines.traits import read_traits

__all__ = ["parse_voice_list"]

#: 平台的性别/年龄代码 → 本项目代码。平台多出来的取值原样丢弃（界面不认就留空）。
_AGE_OF = {"child": "child", "young": "young", "middle_aged": "middle", "old": "senior"}

#: ``origin`` → 界面上的分类名。
_CATEGORY_OF = {"cloned": "克隆", "designed": "设计", "default": "平台"}

#: 平台的 ``tone`` 代码 → 中文。**代码是平台给的那 20 个稳定值**（不是我们编的）；
#: 表里没有的原样保留——平台新增值时不至于显示成空白，也不至于被悄悄丢掉。
_TONE_OF: dict[str, str] = {
    "warm": "温暖",
    "calm": "平静",
    "bright": "明亮",
    "gentle": "轻柔",
    "energetic": "有活力",
    "authoritative": "权威",
    "sincere": "真诚",
    "weary": "疲惫",
    "precise": "精准",
    "refined": "雅致",
    "urgent": "急切",
    "friendly": "友好",
    "articulate": "清晰",
    "steady": "稳重",
    "playful": "俏皮",
    "compassionate": "富同情",
    "reflective": "沉静",
    "measured": "克制",
    "rhythmic": "有节奏",
    "passionate": "热情",
}

#: 平台的 ``tone`` 代码 → 中文。**代码是平台给的那 20 个稳定值**（不是我们编的）；
#: 表里没有的原样保留——平台新增值时不至于显示成空白，也不至于被悄悄丢掉。
_TONE_OF: dict[str, str] = {
    "warm": "温暖",
    "calm": "平静",
    "bright": "明亮",
    "gentle": "轻柔",
    "energetic": "有活力",
    "authoritative": "权威",
    "sincere": "真诚",
    "weary": "疲惫",
    "precise": "精准",
    "refined": "雅致",
    "urgent": "急切",
    "friendly": "友好",
    "articulate": "清晰",
    "steady": "稳重",
    "playful": "俏皮",
    "compassionate": "富同情",
    "reflective": "沉静",
    "measured": "克制",
    "rhythmic": "有节奏",
    "passionate": "热情",
}


def _voice_items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("voices")
    if not isinstance(raw, list):
        raw = payload.get("items")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _tags_of(item: dict[str, Any]) -> tuple[str, ...]:
    tags: list[str] = []
    for key in ("tone", "tags"):
        raw = item.get(key)
        if isinstance(raw, str):
            parts = [part.strip() for part in raw.split(",")]
        elif isinstance(raw, (list, tuple)):
            parts = [str(part).strip() for part in raw]
        else:
            continue
        if key == "tone":
            # 语气词是平台枚举码：译成中文再入库，标签栏才与其它引擎的说法一致。
            parts = [_TONE_OF.get(part, part) for part in parts]
        if key == "tone":
            # 语气词是平台枚举码：译成中文再入库，标签栏才与其它引擎的说法一致。
            parts = [_TONE_OF.get(part, part) for part in parts]
        for part in parts:
            if part and part not in tags:
                tags.append(part)
    return tuple(tags)


def parse_voice_list(payload: Any) -> tuple[VoiceMeta, ...]:
    """响应体 → 音色清单。``voice_id`` 是发给平台的值，名称只给界面。"""
    items: list[VoiceMeta] = []
    seen: set[str] = set()
    for item in _voice_items(payload):
        voice_id = str(item.get("voice_id") or "").strip()
        if not voice_id or voice_id in seen:
            continue
        seen.add(voice_id)
        name = str(item.get("name") or "").strip()
        description = str(item.get("description") or "").strip()
        traits = read_traits(voice_id=voice_id, name=name, description=description)
        language = str(item.get("language_code") or "").strip().lower()
        items.append(
            VoiceMeta(
                id=voice_id,
                name=name,
                description=description,
                category=_CATEGORY_OF.get(str(item.get("origin") or "").strip(), ""),
                tags=_tags_of(item),
                gender=str(item.get("gender") or "").strip() or traits.gender,
                age=_AGE_OF.get(str(item.get("age") or "").strip(), "") or traits.age,
                language=language if language in LANGUAGES else traits.language,
                preview_url=str(item.get("preview_url") or "").strip(),
            )
        )
    return tuple(items)
