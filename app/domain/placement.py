"""音色在引擎保存目录里的**归档分组**：套在音色目录上面的那一层目录。

平台的音色库上万条，平铺在引擎保存目录下就分不清谁是谁。归类规则只有这一份：

- 平台音色（含平台给我的克隆，它们有 ``voice_id``）→ ``<平台官方分类>/<音色>``
- 设计音色（用一段文字生成的）→ ``设计音色/<音色>``

**引擎保存目录本身就是"这一个平台"**（BreezeTTS Cloud 那个文件夹），所以平台分类
直接落在它下面，不再套一层「平台音色」——左栏那一行引擎就是这些分类的根；克隆回来的
音色平台也会给它分类，于是和拉回来的那些落进同一个分类文件夹，按「我的/平台的」另立
一栏会让同一个平台分成两半。

**语言不参与建目录**：它写进音色自己的「语言」那一格（方言就写方言名，不写成中文），
外语按标签标清。目录只回答"这一条是干什么用的"，要按语言找用筛选栏。

**只有设计音色另起一组**：它是"用文字生成"的那一类身份，左栏本来就为它单列一行
（:data:`app.infra.db.DESIGN_MATCH`），目录里也就照着分成同一个文件夹——两处口径
一致，点左栏那一行看到的就是这个目录里的东西。

各家插件按自己的平台语义给分组（:attr:`VoiceMeta.archive_path`），入库时写进这条
音色的 ``payload``——**归类跟着音色走**，之后谁给它写样例（拉试听、克隆后试听、
生成页落盘）都照同一处拼路径，不会各写各的。

路径拼装在 :mod:`app.infra.archive`；这里只管"分哪一层、叫什么名字"。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "ARCHIVE_KEY",
    "CLONE_DIR",
    "DESIGN_DIR",
    "UNCATEGORIZED",
    "clone_groups",
    "design_groups",
    "groups_of",
    "platform_groups",
    "with_groups",
]

#: 写在音色 ``payload`` 里的键名。
ARCHIVE_KEY = "archive_path"

#: 设计音色（用一段文字生成的那一类）单独一组，与左栏那一行同名。
DESIGN_DIR = "设计音色"
#: 克隆回来但没有平台分类（平台编好的类里没有它）时落这里，不凭空编一个分类。
CLONE_DIR = "我的克隆"
#: 平台没给分类（个人音色、或分类码认不出）时落这里，不凭空编一个分类。
UNCATEGORIZED = "未分类"


def platform_groups(category: str) -> tuple[str, ...]:
    """平台目录里的音色：``<平台官方分类>``（引擎保存目录就是平台本身，不再套一层）。

    分类名由插件按平台语义给（这里是中文说法）；平台没给分类就落
    :data:`UNCATEGORIZED`，不凭空编一个。
    """
    return (str(category or "").strip() or UNCATEGORIZED,)


def clone_groups(category: str = "") -> tuple[str, ...]:
    """克隆出来的平台音色（有 voice_id）：与平台音色同组，按平台给的分类落。

    克隆仍是一条平台音色，不是另一种身份；平台没给分类才退 :data:`CLONE_DIR`。
    """
    return (str(category or "").strip() or CLONE_DIR,)


def design_groups(_platform_label: str = "", _category: str = "") -> tuple[str, ...]:
    """设计音色：``设计音色``。

    参数留着是给调用方读代码时明白"这两项与归档无关"：描述跨引擎复用，
    设计出来的音色不分平台、也不属于平台编好的分类。
    """
    return (DESIGN_DIR,)


def groups_of(payload: Mapping[str, Any] | None) -> tuple[str, ...]:
    """这条音色的归档分组（没有就空——与老布局一样直接落在引擎保存目录下）。"""
    raw = (payload or {}).get(ARCHIVE_KEY)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[str] = []
    for part in raw:
        text = str(part or "").strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def with_groups(payload: Mapping[str, Any] | None, groups: Sequence[str]) -> dict[str, Any]:
    """把分组写进 ``payload``（其余键原样保留）。分组为空时不留这个键。"""
    out = dict(payload or {})
    clean = [str(part).strip() for part in groups if str(part or "").strip()]
    if clean:
        out[ARCHIVE_KEY] = clean
    else:
        out.pop(ARCHIVE_KEY, None)
    return out
