"""分配范围：音色库按目录切出来的可选块。

范围只决定「从哪些音色里挑」，不改「哪条音色能落到哪台引擎」——那条仍由
:func:`voice_assign.allowed_engines` 判。键是自解释的字符串：

- ``all``：整个音色库
- ``local:<绝对目录>``：本地库这棵树上的一个目录，含全部子目录
- ``engine:<引擎 key>``：某台引擎下的平台音色

目录键按路径前缀相认，父目录天然包含子目录，所以界面不让父、子同时进已选
清单，几块的条数可以直接相加。设计音色不进范围：它的凭据是描述，不能当候选。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from app.infra.db import path_key

__all__ = ["ALL", "ENGINE", "LOCAL", "is_design", "matches", "normalize", "tree"]

ALL = "all"
LOCAL = "local:"
ENGINE = "engine:"


def is_design(voice: Any) -> bool:
    """设计音色只能按描述重建，不作为候选。"""
    return bool(str((getattr(voice, "payload", None) or {}).get("design_prompt") or "").strip())


def _prefix(value: str) -> str:
    return path_key(value).rstrip("\\")


def _under(folder: str, prefix: str) -> bool:
    """``folder`` 是否落在 ``prefix`` 这个目录里（折形后比较，含本目录）。"""
    return folder == prefix or folder.startswith(prefix + "\\")


def normalize(raw: Any) -> list[str]:
    """请求里的范围 → 干净的键表；有一条 ``all`` 就收成全库。

    未知键直接丢掉：范围是收窄条件，解析不了的部分不该把候选砍光。
    """
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    picked: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        if text == ALL:
            return [ALL]
        if text.startswith(LOCAL) and text[len(LOCAL) :].strip():
            picked.append(LOCAL + text[len(LOCAL) :].strip())
        elif text.startswith(ENGINE) and text[len(ENGINE) :].strip():
            picked.append(ENGINE + text[len(ENGINE) :].strip())
    # 父目录会把子目录整段盖住：留着只会让「已选」多算一遍。
    folders = [text for text in picked if text.startswith(LOCAL)]
    out: list[str] = []
    for text in picked:
        if text.startswith(LOCAL) and any(
            other != text and _under(_prefix(text[len(LOCAL) :]), _prefix(other[len(LOCAL) :]))
            for other in folders
        ):
            continue
        if text not in out:
            out.append(text)
    return out


def matches(voice: Any, tokens: Iterable[str]) -> bool:
    """这条音色在不在所选范围里；空表与 ``all`` 都算全库（不筛）。

    设计音色只在具体范围里被排除：它的凭据是描述，不能当候选；而「全部」
    与不传范围等价，行为不能因为界面上多点了一次而变化。
    """
    keys = list(tokens)
    if not keys or ALL in keys:
        return True
    if is_design(voice):
        return False
    folder = path_key(str(getattr(voice, "folder", "") or ""))
    is_local = bool(getattr(voice, "is_local", False))
    source = str(getattr(voice, "source", "") or "")
    for token in keys:
        if token.startswith(LOCAL):
            if is_local and folder and _under(folder, _prefix(token[len(LOCAL) :])):
                return True
        elif token.startswith(ENGINE) and not is_local and source == token[len(ENGINE) :]:
            return True
    return False


def _folder_label(path: str) -> str:
    """根目录在树上只写文件夹名：绝对路径读不出层级，也挤掉子目录的位置。"""
    return os.path.basename(path.rstrip("\\/")) or path


def _local_nodes(raw: Sequence[Mapping[str, Any]], base: str) -> list[dict[str, Any]]:
    """``LibraryService.tree`` 的分类节点 → 带绝对目录的范围节点。"""
    out: list[dict[str, Any]] = []
    for item in raw:
        name = str(item.get("name") or "")
        rel = str(item.get("path") or name)
        folder = os.path.join(base, rel.replace("/", os.sep)) if rel else base
        out.append(
            {
                "key": LOCAL + folder,
                "name": name or folder,
                "kind": "local",
                "count": 0,
                "children": _local_nodes(item.get("children") or (), folder),
            }
        )
    return out


def _walk(nodes: Sequence[dict[str, Any]], chain: tuple[dict[str, Any], ...] = ()):
    for node in nodes:
        link = (*chain, node)
        yield node, link
        yield from _walk(node["children"], link)


def _prune(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for node in nodes:
        node["children"] = _prune(node["children"])
        if node["count"]:
            kept.append(node)
    return kept


def tree(
    library: Any, info: Mapping[str, Mapping[str, Any]], voices: Sequence[Any]
) -> dict[str, Any]:
    """可选范围：本地库的目录树 + 各引擎，带子树条数。

    条数只算**能用的音色**（``voices`` 已按引擎能力滤过），这样界面上写多少就
    能挑到多少。目录结构仍取 ``library.tree``：分类只是磁盘上的目录，不能按
    音色反推。库只给得出音色清单时（老调用、测试替身）只出引擎那几块。
    """
    roots: Sequence[Mapping[str, Any]] = []
    read_tree = getattr(library, "tree", None)
    if callable(read_tree):
        roots = (read_tree() or {}).get("roots") or []
    local: list[dict[str, Any]] = []
    for root in roots:
        base = str(root.get("path") or "")
        if not base:
            continue
        local.append(
            {
                "key": LOCAL + base,
                # 与左栏目录树同一个名字；完整路径只留给 title。
                "name": _folder_label(base),
                "path": base,
                "kind": "local",
                "count": 0,
                "children": _local_nodes(root.get("children") or (), base),
            }
        )
    index = [(_prefix(node["key"][len(LOCAL) :]), chain) for node, chain in _walk(local)]
    engines: dict[str, int] = {}
    for voice in voices:
        if is_design(voice):
            continue
        if not bool(getattr(voice, "is_local", False)):
            source = str(getattr(voice, "source", "") or "")
            if source:
                engines[source] = engines.get(source, 0) + 1
            continue
        folder = path_key(str(getattr(voice, "folder", "") or ""))
        best: tuple[int, tuple[dict[str, Any], ...]] | None = None
        for prefix, chain in index:
            if not _under(folder, prefix):
                continue
            if best is None or len(prefix) > best[0]:
                best = (len(prefix), chain)
        if best is not None:
            for node in best[1]:
                node["count"] += 1
    buckets = _prune(local)
    for key in sorted(engines, key=lambda item: str(info.get(item, {}).get("label") or item)):
        buckets.append(
            {
                "key": ENGINE + key,
                "name": str(info.get(key, {}).get("label") or key),
                "kind": "engine",
                "count": engines[key],
                "children": [],
            }
        )
    return {"total": len(voices), "buckets": buckets}
