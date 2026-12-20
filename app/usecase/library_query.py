"""音色库目录树与来源归属查询内部模块。

由 :mod:`app.usecase.library` 组合调用，负责：

- 左栏分类目录树聚合（:func:`_category_nodes` / :func:`build_tree`）；
- 落在引擎保存目录里的本地音色来源归属判定（:func:`resolve_voice_origins`）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from app.domain.models import Voice, platform_voice_id
from app.engines.registry import list_engines
from app.infra.config import load_config
from app.infra.db import HubDB, path_key
from app.infra.sidecar import Sidecar, read_sidecar
from app.usecase.engines import engine_entries
from app.usecase.library_scan import _GeneratedAudio


def _category_nodes(
    counts: Mapping[str, int] | Iterable[str],
) -> list[dict[str, Any]]:
    """一组相对分类路径 → 嵌套树（左栏一个根下的目录结构）。

    ``count`` 是**这一层**的音色数（点节点筛出的就是这个范围，含子层）；
    ``path`` 是回传的筛选值（整条相对路径）。节点只有目录——category 是磁盘上
    真实存在的路径，直接落在根下的音色没有分类层，挂在根那一行上。

    传 ``{路径: 条数}`` 时照这份数算每层合计（同一路径既可能是自己那一层、
    也可能是 ``三国杀/魏国`` 的上层）；传一组路径字时按"每层各算一条"累加。
    """
    tree: dict[str, list] = {}  # 名字 -> [子树音色数, 下一层]

    pairs = (
        list(counts.items())
        if isinstance(counts, Mapping)
        else [(str(rel), 1) for rel in counts]
    )
    for rel, n in pairs:
        node = tree
        for segment in rel.split("/"):
            entry = node.setdefault(segment, [0, {}])
            entry[0] += n
            node = entry[1]

    def emit(level: dict[str, list], parent: str) -> list[dict[str, Any]]:
        nodes = []
        for name in sorted(level):
            count, subs = level[name]
            path = name if not parent else f"{parent}/{name}"
            nodes.append(
                {
                    "name": name,
                    "path": path,
                    "count": count,
                    "children": emit(subs, path),
                }
            )
        return nodes

    return emit(tree, "")


def _engine_label(key: str) -> str:
    """引擎 key → 界面上的名字（插件不在时原样给 key，别让这一行没名字）。"""
    engine = list_engines().get(key)
    return engine.label if engine else key


def build_tree(
    db: HubDB,
    *,
    gender: str = "",
    age: str = "",
    language: str = "",
    tag: str = "",
    q: str = "",
    include_hidden: bool = True,
) -> dict[str, Any]:
    """左栏数据：用户配的扫描根（引擎保存目录不再是扫描根）。

    平台段的主语是插件而不是库里的行：装好引擎但没拉到音色时也必须出现。
    本地根下的分类是嵌套树，节点带 ``count``（子树音色数）与 ``path``（回传筛选值）；
    直接落在根下的音色由 ``total`` 算进来。

    计数按**属性**筛选收束（性别 / 年龄 / 语言 / 标签 / 关键词 / 是否含已隐藏），
    与列表同一口径；范围条件由左栏选中那一行自己给出，不在这里再套一遍。
    筛完 0 条的来源与目录照旧留在树上（计数写 0），树形不塌。
    """
    config = load_config()
    stats = db.tree(
        gender=gender, age=age, language=language, tag=tag, q=q, include_hidden=include_hidden
    )
    # 取 (目录, 分类, 命中数) 就够，不构造整条 Voice（解 JSON、算样例数是这里最贵的一段）。
    # 折形只做一次：下面是"每根 × 每条"，再折就是 O(根数 × 音色数) 次字符串操作。
    local = [
        (path_key(folder), category or "", hits)
        for folder, category, hits in db.local_folders(
            gender=gender,
            age=age,
            language=language,
            tag=tag,
            q=q,
            include_hidden=include_hidden,
        )
    ]

    def root_row(path: str, engine: dict[str, Any] | None = None) -> dict[str, Any]:
        # 分类归属：folder 折形后按「根 + 分隔符」匹配（共用 path_key；
        # 不带分隔符会让 d:\lib 把 d:\library 的音色也数进来）。
        prefix = path_key(path).rstrip("\\")
        rels: dict[str, int] = {}
        total = 0
        for folded, category, hits in local:
            if not (folded == prefix or folded.startswith(prefix + "\\")):
                continue
            total += hits
            # 直接在根下的音色不造节点（点根那一行就看得到）。
            if category:
                rels[category] = rels.get(category, 0) + hits
        return {
            "path": path,
            "exists": Path(path).is_dir(),
            # 引擎目录里音色就在根下，没有分类层。
            "children": [] if engine else _category_nodes(rels),
            "total": total,
            "engine": engine,
        }

    roots = [root_row(root) for root in config.folders]
    # 「全部音色」里的本地那一份：按行数（未筛）或命中数（筛后）算，不按各根相加——
    # 后者漏掉没挂在任何扫描根下的行。
    total_local = sum(hits for _folded, _category, hits in local)
    designed = int(stats.get("design", 0))
    # 平台分类按引擎给成嵌套树：引擎行要能像本地扫描根那样展开。计数与本地同源
    # （都在 :meth:`HubDB.tree` 里按 category 聚合），这里只把路径形状递过去。
    categories = stats.get("platform_categories") or {}
    # **出现与否**看未筛的条数（``*_all``），**显示多少**看筛后的条数：筛掉全部
    # 音色的引擎仍要在左栏占一行，否则一筛就"凭空消失"。
    counts_all = stats.get("platforms_all") or stats["platforms"]
    counts = stats["platforms"]
    engines = engine_entries(counts_all)
    for row in engines:
        source = str(row.get("source") or "")
        row["total"] = int(counts.get(source, 0))
        bucket = dict(categories.get(source, {}))
        bucket.pop("", None)
        row["children"] = _category_nodes(bucket)
    design_all = stats.get("design_platforms_all") or stats.get("design_platforms") or {}
    design_counts = stats.get("design_platforms") or {}
    return {
        "roots": roots,
        "engines": engines,
        # 设计音色：跨引擎的一组，左栏单列一行（有目录的形态，图标另设）。
        "design": designed,
        # 「设计音色」那一行下面按平台展开：设计音色不占平台分类，但要能看出
        # 是哪台生成的（样例只能来自真跑过的那一台）。
        "design_platforms": [
            {
                "source": source,
                "label": _engine_label(source),
                "count": int(design_counts.get(source, 0)),
            }
            for source in design_all
        ],
        # 库里一共多少条：本地 + 各引擎 + 设计音色。设计音色不在任何一台引擎的
        # 计数里（它们只归自己那一组），漏加这一段「全部音色」就会比列表少几条。
        "total": total_local + sum(counts.values()) + designed,
    }


def engine_voice_names(db: HubDB, engine_key: str) -> dict[str, str]:
    """这台引擎在库里的条目 → "名字 → 音色 id"（显示名、音色名、原显示名都能查），
    仅供老数据无 ``origin`` 时兜底，按需建表。"""
    table: dict[str, str] = {}
    for row in db.list_voices(source=engine_key):
        for name in (row.shown_name, row.name, row.display):
            if name:
                table.setdefault(name, row.id)
    return table


def linked_voice_id(
    engine_key: str,
    voice: Voice,
    table: dict[str, str],
    *,
    known: set[str],
    side: Sidecar,
) -> str:
    """这个文件夹里的音频属于库里哪条引擎音色，认不出返回空串。

    三步，从可靠到兜底：sidecar 记的归属（须确认音色还在库里）→
    文件夹名当平台音色 id → 按名字查该引擎的条目表。
    """
    recorded = side.origin.get("voice_id", "")
    if recorded and recorded in known:
        return recorded
    direct = platform_voice_id(engine_key, voice.name)
    if direct in known:
        return direct
    return table.get(voice.name, "")


def resolve_voice_origins(
    db: HubDB,
    voices: list[Voice],
    *,
    engine_roots_fn: Callable[[], list[tuple[str, str, str, Path]]],
    generated_index_fn: Callable[[str], _GeneratedAudio],
    engine_voice_names_fn: Callable[[str], dict[str, str]],
    linked_voice_id_fn: Callable[..., str],
) -> dict[str, dict[str, Any]]:
    """``{音色 id: 引擎信息}``——只给落在某台引擎保存目录里的本地音色。

    界面据此挂徽标，并把 ``voice_id``（库里对应的那条引擎音色）用于
    「生成样例」合成；认不出留空，照本地音色画。根归属与 :func:`build_tree`
    共用 :func:`path_key` 折形规则。
    """
    if not voices or not any(voice.folder and voice.is_local for voice in voices):
        return {}
    roots = [
        (key, label, kind_label, path_key(str(path)))
        for key, label, kind_label, path in engine_roots_fn()
    ]
    if not roots:
        return {}
    # 存在性判断一次查全表（原来每条音色两次 get_voice，是列表请求里最钝的 N+1）；
    # sidecar 也复用产物索引里已读好的那份，不逐条再开文件。
    known = db.voice_ids()
    out: dict[str, dict[str, Any]] = {}
    tables: dict[str, dict[str, str]] = {}
    sides: dict[str, _GeneratedAudio] = {}
    for voice in voices:
        if not voice.folder or not voice.is_local:
            continue
        norm = path_key(voice.folder)
        for key, label, kind_label, prefix in roots:
            if not (norm == prefix or norm.startswith(prefix + "\\")):
                continue
            if key not in tables:
                tables[key] = engine_voice_names_fn(key)
                sides[key] = generated_index_fn(key)
            side = sides[key].sides.get(Path(voice.folder))
            if side is None:
                side = read_sidecar(Path(voice.folder))
            out[voice.id] = {
                "key": key,
                "label": label,
                "kind_label": kind_label,
                "voice_id": linked_voice_id_fn(
                    key, voice, tables[key], known=known, side=side
                ),
            }
            break
    return out
