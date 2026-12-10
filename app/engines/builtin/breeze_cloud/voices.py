"""``GET /v1/voices`` 的响应解析。

官方响应体（实测，字段比文档示例多几个）：

.. code-block:: json

    {
      "voices": [
        {"voice_id": "voc_x", "name": "晓岚", "origin": "cloned", "voice_type": "default",
         "primary_category_code": "roleplay", "language_code": "zh", "accent": "cantonese",
         "gender": "female", "age": "young", "tone": ["warm"], "tags": [],
         "preview_url": "https://…", "description": "…", "created_at_unix": 1795594679}
      ],
      "has_more": true, "next_page_token": "…", "total": 14124, "page": 1, "page_size": 100
    }

**平台给的元数据比别家全**（分类、口音、语气词、语言都有），所以只有缺失时才退回
:func:`app.engines.traits.read_traits` 从名称与说明里认。

**归类只在这一处定**（:func:`_placement_of`）：平台音色按平台分类落目录，我的克隆落
「我的克隆」，设计音色落「设计音色/<平台>/<分类>」。核心只照 ``VoiceMeta.archive_path``
拼路径，不认识这些名字。
"""

from __future__ import annotations

from typing import Any

from app.domain import placement
from app.domain.models import LANGUAGES
from app.engines.base import VoiceMeta
from app.engines.traits import read_traits

__all__ = [
    "UNCATEGORIZED",
    "parse_voice_list",
]

#: 平台没给分类（个人音色、或分类码认不出）时落这里，不凭空编一个分类。
UNCATEGORIZED = placement.UNCATEGORIZED

#: 平台的性别/年龄代码 → 本项目代码。平台多出来的取值原样丢弃（界面不认就留空）。
_AGE_OF = {"child": "child", "young": "young", "middle_aged": "middle", "old": "senior"}

#: 平台用途分类（``primary_category_code``）→ 中文名。**平台一共 12 类**，
#: 取值与 ``settings.VOICE_CATEGORY_CHOICES`` 一致（那张表给界面选，这张表给入库）。
_CATEGORY_OF: dict[str, str] = {
    "narration": "旁白叙事",
    "social-media": "社交媒体",
    "ads-brand": "广告与品牌",
    "podcast": "播客与主持",
    "learning": "教学",
    "support-agents": "客服与智能体",
    "roleplay": "角色扮演",
    "gaming": "游戏",
    "animation": "动画",
    "cinematic": "影视感",
    "wellness": "健康疗愈",
    "stylized": "风格化",
}

#: 平台口音（``accent``）→ ``(项目语言代码, 中文说法)``。
#:
#: 中文口音是**方言点**：项目语言词表里有的直接落进「语言」那一格（筛选与生成页
#: 都认它），同时打上中文标签。词表里没有的口音只留标签——平台新增取值时不至于
#: 悄悄丢掉。英文口音不在这里：那是口音不是语言，原样保留成标签。
_ACCENT_OF: dict[str, tuple[str, str]] = {
    "cantonese": ("yue", "粤语"),
    "mandarin_sichuan": ("cmn-cd", "四川话"),
    "mandarin_shaanxi": ("cmn-xa", "陕西话"),
    "mandarin_henan": ("cmn-zz", "河南话"),
    "mandarin_shanghai": ("wuu-sh", "上海话"),
    "mandarin_northeastern": ("cmn-db", "东北话"),
    "mandarin_beijing": ("cmn-bj", "北京话"),
    "mandarin_taiwan": ("cmn-tw", "台湾话"),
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


def _placement_of(item: dict[str, Any], *, platform_label: str) -> tuple[str, tuple[str, ...]]:
    """这条音色归哪一类、落在哪一层目录 → ``(分类名, 归档分组)``。

    - 公开目录（``voice_type=default``）：``<平台官方分类>/``
    - 我的克隆（``voice_type=personal``）：与平台音色同一组，按平台给的分类落
    - 平台自己"设计"出来的公开音色（``origin=designed`` 但有 ``voice_id``）：就是平台音色，
      按分类落；只有**靠一段描述现场生成**的那种才进 ``设计音色/``

    **语言不进目录**：它写在音色自己的「语言」那一格（方言写方言名），外语另打标签。

    引擎保存目录本身就是这个平台，所以分类直接落在它下面（见 :mod:`app.domain.placement`）；
    这里只判断走哪条。
    """
    voice_type = str(item.get("voice_type") or "").strip().lower()
    category = _CATEGORY_OF.get(str(item.get("primary_category_code") or "").strip(), "")
    if voice_type == "personal":
        return category or UNCATEGORIZED, placement.clone_groups(category)
    return category or UNCATEGORIZED, placement.platform_groups(category)


def _tags_of(item: dict[str, Any]) -> tuple[str, ...]:
    tags: list[str] = []

    def add(value: str) -> None:
        text = str(value or "").strip()
        if text and text not in tags:
            tags.append(text)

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
        for part in parts:
            add(part)

    # 方言已经写进「语言」那一格（`cmn-db` → 东北话），标签里不再重复；
    # 认不出的口音（英文口音那类）原样留成标签，它是口音不是语言。
    accent = str(item.get("accent") or "").strip()
    if accent and accent not in _ACCENT_OF:
        add(accent)
    return tuple(tags)


#: 中文方言的代码集合（语言词表里 ``cmn-`` / ``wuu-`` / ``nan-`` / ``hsn-`` / ``yue`` 那几条）。
_CHINESE_DIALECTS = frozenset(
    code
    for code in LANGUAGES
    if code.startswith(("cmn-", "wuu-", "nan-", "hsn-")) or code == "yue"
)


def _dialect_code(item: dict[str, Any]) -> str:
    """这条音色的方言码（口音认得出才有）：``mandarin_northeastern`` → ``cmn-db``。

    "语言"与"归档目录"都按它走同一处判断：口音比语言码更具体，标了「粤语」的中文
    音色就该按粤语算，而不是笼统的 ``zh``。
    """
    accent = str(item.get("accent") or "").strip()
    return _ACCENT_OF.get(accent, ("", ""))[0]


def _language_of(item: dict[str, Any], traits_language: str) -> tuple[str, str]:
    """→ ``(存进语言那一格的值, 平台原码记成的标签)``。

    项目语言词表只登记了常用语种与中文方言点；平台那 51 个码里词表没有的**不硬塞**
    （存进去界面也筛不出来），但原码记成标签——日后扩词表时不必重新拉一遍。
    """
    code = str(item.get("language_code") or "").strip().lower()
    dialect = _dialect_code(item)
    if dialect:
        # 口音比语言码更具体：中文音色标了「粤语」就该按粤语筛，而不是笼统的 zh。
        return dialect, ""
    if code and code in LANGUAGES:
        # 平台只说 "zh"，但描述/名称里写明了是哪种方言（"东北口音""四川口音"）：
        # 按方言落。语言的三个来源里它最具体，比笼统的 zh 有用。
        if code == "zh" and traits_language in _CHINESE_DIALECTS:
            return traits_language, ""
        return code, ""
    if code:
        # 词表里也没有的语言码：语言那一格留空，但原码记进标签。**不硬塞**（塞进去
        # 界面也筛不出来），也不假装认识——补词表是词表的事（app/domain/models.py）。
        return traits_language, f"语言 {code}"
    return traits_language, ""


def parse_voice_list(payload: Any, *, platform_label: str = "") -> tuple[VoiceMeta, ...]:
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
        language, language_tag = _language_of(item, traits.language)
        category, archive_path = _placement_of(item, platform_label=platform_label)
        tags = _tags_of(item)
        if language_tag and language_tag not in tags:
            tags = (*tags, language_tag)
        items.append(
            VoiceMeta(
                id=voice_id,
                name=name,
                description=description,
                category=category,
                tags=tags,
                gender=str(item.get("gender") or "").strip() or traits.gender,
                age=_AGE_OF.get(str(item.get("age") or "").strip(), "") or traits.age,
                language=language,
                preview_url=str(item.get("preview_url") or "").strip(),
                archive_path=archive_path,
            )
        )
    return tuple(items)
