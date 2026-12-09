"""产物输入签名：设置快照、行音频清单、标签快照与批量文件签名。

一条规则贯穿全链路：**产物记录产出它时的输入签名；状态 = 产物齐全度 × 签名是否
仍等于当前输入签名**。合成与分析另外两处（``fingerprint``）管逐行指纹，这里管
「一份已发布的产物由什么输入拼成」：

- :func:`merge_settings`：合并设置的结构化快照，逐字段比对，能回答"哪一项变了"；
- :func:`audio_item` / :func:`audio_digest`：本章行音频清单的哈希；
- :func:`tags_snapshot`：只决定元数据的那一维；
- :func:`source_key` / :func:`source_keys`：行音频文件签名（后者 scandir 批量取，
  绝不逐个 stat——一万行逐个 stat 要一分多钟）；
- :func:`merge_signature` / :func:`merge_parts`：入库形状与解析。

行音频清单取**实际落盘文件签名**，不取行参数：参数改了没重新生成，行本来就
``stale``、合并会拒绝；改回去文件没动，不该重做。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.producers.base import ProducerError

__all__ = [
    "audio_digest",
    "audio_item",
    "bgm_library_key",
    "bgm_tracks",
    "file_signature",
    "file_signatures",
    "merge_parts",
    "merge_settings",
    "merge_signature",
    "source_key",
    "source_keys",
    "tags_snapshot",
]

#: 合并签名口径。加维度时必须加版本：老签名的比对结果不适用于新口径。
MERGE_SIG_VERSION = 1

#: 能当 BGM 的容器；与 ``MergeStage`` 抽曲时的判据同一份。
BGM_SUFFIXES = frozenset({".mp3", ".wav", ".flac", ".m4a", ".ogg"})


def _key(value: Any) -> str:
    """结构化取值的短哈希：字段顺序无关，中文按原文（不转义）。"""
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---- 文件签名 -------------------------------------------------------------


def source_key(path: Path) -> str:
    """单个文件的响度缓存键：路径 + 大小 + 写入时刻。"""
    stat = path.stat()
    return _key([2, str(path), stat.st_size, stat.st_mtime_ns])


def source_keys(paths: Sequence[Path]) -> dict[Path, str]:
    """一批文件的响度缓存键：按目录列一遍，不逐个 stat。

    实现与调用方共用同一口径（``[2, path, size, mtime_ns]``）；缺文件直接报出
    第一个名字——把不存在的路径当成空文件算，会让测量缓存永远命中错的那条。
    """
    wanted = set(paths)
    result: dict[Path, str] = {}
    for folder in {path.parent for path in wanted}:
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    path = folder / entry.name
                    if path in wanted and entry.is_file():
                        stat = entry.stat()
                        result[path] = _key([2, str(path), stat.st_size, stat.st_mtime_ns])
        except OSError as exc:
            raise ProducerError(f"无法读取行音频目录：{folder}") from exc
    missing = wanted - result.keys()
    if missing:
        raise ProducerError(f"行音频不存在：{next(iter(missing)).name}")
    return result


def file_signature(path: Path) -> str:
    """行音频的落盘签名：``大小:写入时刻``。"""
    stat = path.stat()
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def file_signatures(paths: Sequence[Path]) -> dict[Path, str]:
    """一批行音频的落盘签名（scandir 批量取）。

    合并入口用它实测：外部替换 / 覆盖文件只有实测能发现，入库的 ``rows.audio_sig``
    可能还停在上一版。
    """
    wanted = set(paths)
    result: dict[Path, str] = {}
    for folder in {path.parent for path in wanted}:
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    path = folder / entry.name
                    if path in wanted and entry.is_file():
                        stat = entry.stat()
                        result[path] = f"{stat.st_size}:{stat.st_mtime_ns}"
        except OSError as exc:
            raise ProducerError(f"无法读取行音频目录：{folder}") from exc
    missing = wanted - result.keys()
    if missing:
        raise ProducerError(f"行音频不存在：{next(iter(missing)).name}")
    return result


# ---- BGM 曲库 -------------------------------------------------------------


def bgm_tracks(folder: str) -> list[Path]:
    """BGM 目录里的可用曲目，按文件名排序（随机抽曲在调用方做）。"""
    base = Path(folder) if folder else None
    if not base or not base.is_dir():
        return []
    tracks = [
        path
        for path in base.iterdir()
        if path.is_file() and path.suffix.lower() in BGM_SUFFIXES
    ]
    return sorted(tracks, key=lambda path: path.name)


def bgm_library_key(folder: str) -> str:
    """曲库清单哈希：文件名 + 大小 + 写入时刻。

    曲目换了、重命名了或被替换成另一首，都要让签名不命中——BGM 参数改了必须
    生效；抽曲的随机性本身不进判据（同一份曲库重跑不该失效）。
    """
    items: list[list[Any]] = []
    for path in bgm_tracks(folder):
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append([path.name, stat.st_size, stat.st_mtime_ns])
    return _key(items)


# ---- 合并设置与标签 -------------------------------------------------------


def merge_settings(settings: Any, *, kind: str, ordinal: int) -> dict[str, Any]:
    """决定音频内容与文件名的设置快照。

    ``subtitle_fit*`` 只在字幕项目里参与（书稿项目这一路根本不读）；BGM 的三个
    参数只在开启时参与——关掉之后改音量不该让全书重做，但"关掉"本身要重做一次
    （导出会改用原声版）。``chapter_ordinal`` 进快照：删章会改变序号，成品文件名
    与标签里的 track 都跟着变。
    """
    subtitle = kind == "subtitle"
    bgm = bool(settings.bgm_enabled)
    return {
        "merge_format": str(settings.merge_format),
        "merge_bitrate": str(settings.merge_bitrate),
        "row_gap_ms": int(settings.row_gap_ms),
        "chapter_lead_ms": int(settings.chapter_lead_ms),
        "chapter_tail_ms": int(settings.chapter_tail_ms),
        "subtitle_srt": bool(settings.subtitle_srt),
        "subtitle_lrc": bool(settings.subtitle_lrc),
        "subtitle_fit": bool(settings.subtitle_fit) if subtitle else None,
        "subtitle_fit_max": round(float(settings.subtitle_fit_max), 3) if subtitle else None,
        "master_loudness_enabled": bool(settings.master_loudness_enabled),
        "master_loudness_preset": str(settings.master_loudness_preset),
        "master_loudness_target": round(float(settings.master_loudness_target), 2),
        "master_true_peak_db": round(float(settings.master_true_peak_db), 2),
        "chapter_ordinal": int(ordinal),
        "bgm_enabled": bgm,
        "bgm_gain_db": round(float(settings.bgm_gain_db), 2) if bgm else None,
        "bgm_normalize": bool(settings.bgm_normalize) if bgm else None,
        "bgm_tracks": bgm_library_key(str(settings.bgm_folder or "")) if bgm else None,
    }


def tags_snapshot(
    project: Mapping[str, Any],
    chapter: Mapping[str, Any],
    engines: Sequence[str],
) -> dict[str, str]:
    """只决定元数据的一维：书名、作者、章名、本章用到的引擎串。

    与 ``merge_stage._chapter_tags`` 同一份取值来源；改书名 / 改章名只需重写标签，
    不必重编码。
    """
    return {
        "name": str(project.get("name") or ""),
        "author": str(project.get("author") or ""),
        "title": str(chapter.get("title") or ""),
        "composer": "、".join(
            dict.fromkeys(str(item).strip() for item in engines if str(item).strip())
        ),
    }


# ---- 行音频清单 -----------------------------------------------------------


def audio_item(
    row: Mapping[str, Any],
    signature: str,
    *,
    gain_db: float = 0.0,
    file: str = "",
    subtitle: bool = False,
) -> dict[str, Any]:
    """清单的一项：读的是哪一版文件、叠加了哪一档均衡增益、派生文件叫什么。

    行级均衡是全书口径（按音色中位数），别的章某行音频变化可能改变本章增益，
    所以增益与派生文件名必须进清单。
    """
    item: dict[str, Any] = {
        "id": str(row["id"]),
        "audio": str(row.get("audio") or ""),
        "key": str(row.get("audio_key") or ""),
        "sig": signature,
        "gain_db": round(float(gain_db or 0.0), 4),
        "file": str(file or ""),
    }
    if subtitle:
        item["start_ms"] = int(row.get("start_ms") or 0)
        item["end_ms"] = int(row.get("end_ms") or 0)
    return item


def audio_digest(items: Sequence[Mapping[str, Any]]) -> str:
    """本章行音频清单的哈希：按 ordinal 升序给出，O(1) 比对。"""
    return _key([1, list(items)])


# ---- 合并签名 -------------------------------------------------------------


def merge_signature(*, settings: dict[str, Any], audio: str, tags: dict[str, str]) -> str:
    """入库形状：三个维度各自独立，便于回答"哪一维变了"。"""
    return json.dumps(
        {
            "v": MERGE_SIG_VERSION,
            "settings": settings,
            "audio": audio,
            "tags": tags,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def merge_parts(value: str) -> dict[str, Any] | None:
    """读出已入库的签名；口径不符或损坏一律当作"没有签名"（保守重做）。"""
    if not value:
        return None
    try:
        data = json.loads(value)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("v") != MERGE_SIG_VERSION:
        return None
    if not isinstance(data.get("settings"), dict) or not isinstance(data.get("tags"), dict):
        return None
    if not isinstance(data.get("audio"), str):
        return None
    return data
