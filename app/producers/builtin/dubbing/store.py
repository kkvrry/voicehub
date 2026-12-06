"""配音项目存储：一个 SQLite 文件，四张表。

项目 → 段落 → 角色 → 任务。段落是合成的单位，时间码是它与源音频唯一的连接；
角色是"这一段谁来说"的对象，段落只记角色 id——换音色不必逐段改。

所有写入走短连接 + WAL：合成与识别是后台线程，读多写少，够用。
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from app.infra.sqlite import connect as sqlite_connect

__all__ = ["DubbingStore"]

#: 写库撞上"一时读写不了"时重试几次：Windows 上文件被杀软/索引短暂占住、
#: WAL 还没建好，SQLite 会直接报 readonly / locked，隔几十毫秒再来一次就好。
_WRITE_ATTEMPTS = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    -- 1 = 只记路径，源文件留在原处；0 = 上传后复制进项目目录。
    source_linked INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'audio',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    stream_index INTEGER NOT NULL DEFAULT 0,
    audio_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    options TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    -- 段落内容、角色去向或混音选项最后一次变化（微秒）：删段、删角色、改处理方式
    -- 不会留下新的 cue.updated_at，混音是否过期只能看这个项目级时间。
    content_at TEXT NOT NULL DEFAULT '',
    -- 上一次贴齐实际使用的设置指纹：改了响度/贴齐/字幕设置后，
    -- 旧混音即使文件更新也不能再算当前版本。
    assemble_key TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS roles (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'tts',
    engine TEXT NOT NULL DEFAULT '',
    -- 1 = 引擎由宿主按当前运行实例选：engine 记上一次选中的那台，开始合成前重选。
    engine_auto INTEGER NOT NULL DEFAULT 0,
    voice_id TEXT NOT NULL DEFAULT '',
    voice_name TEXT NOT NULL DEFAULT '',
    sample_mode TEXT NOT NULL DEFAULT '',
    sample_file TEXT NOT NULL DEFAULT '',
    params TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_roles_project ON roles(project_id);
CREATE TABLE IF NOT EXISTS cues (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    start_ms INTEGER NOT NULL DEFAULT 0,
    end_ms INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    role_id TEXT NOT NULL DEFAULT '',
    audio TEXT NOT NULL DEFAULT '',
    audio_key TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'empty',
    error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cues_project ON cues(project_id, start_ms);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'running',
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_project ON jobs(project_id, created_at);
-- 撤销日志：只记「删除段落」与「改裁剪区间」两类可回退的操作。
-- payload 是回退所需的前像（被删段落的整行、被改前的 cuts），按 id 顺序回放。
CREATE TABLE IF NOT EXISTS undo_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_undo_project ON undo_log(project_id, id);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _now_precise() -> str:
    """段落时间戳带微秒：同一秒内改完再混音的先后顺序也要分得清。"""
    return datetime.now().isoformat(timespec="microseconds")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _loads(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class DubbingStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "dubbing.db"
        root.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            # 旧库没有样例策略两列：空 = 还没在「指定音色」里选过，保持原来的
            # 主样例行为；用户在弹层里选定后才写 emotion / fixed。
            columns = {
                str(row["name"]) for row in conn.execute("PRAGMA table_info(roles)")
            }
            for name in ("sample_mode", "sample_file"):
                if name not in columns:
                    conn.execute(
                        f"ALTER TABLE roles ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                    )
            # 自动引擎是 0/1；旧库里的角色都是钉死的引擎，默认 0。
            if "engine_auto" not in columns:
                conn.execute(
                    "ALTER TABLE roles ADD COLUMN engine_auto INTEGER NOT NULL DEFAULT 0"
                )
            # 旧调用方把 auto 直接写在 engine 上：转成自动标记，等下一次合成再选实际引擎。
            conn.execute(
                "UPDATE roles SET engine_auto = 1, engine = '' WHERE engine = 'auto'"
            )
            project_columns = {
                str(row["name"]) for row in conn.execute("PRAGMA table_info(projects)")
            }
            if "content_at" not in project_columns:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN content_at TEXT NOT NULL DEFAULT ''"
                )
            if "assemble_key" not in project_columns:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN assemble_key TEXT NOT NULL DEFAULT ''"
                )
            if "source_linked" not in project_columns:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN source_linked INTEGER NOT NULL DEFAULT 0"
                )
        self.reclaim_jobs()

    def _conn(self):
        return sqlite_connect(self.path)

    def _write(self, action: Callable[[], None]) -> None:
        """跑一次写库；撞上 readonly / locked 就退避重试，别把一次抖动当成失败。"""
        for attempt in range(_WRITE_ATTEMPTS):
            try:
                action()
                return
            except sqlite3.OperationalError as exc:
                text = str(exc).lower()
                transient = any(word in text for word in ("readonly", "locked", "busy"))
                if not transient or attempt == _WRITE_ATTEMPTS - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))

    # ---- 项目 -------------------------------------------------------------

    @staticmethod
    def _project_out(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["options"] = _loads(item.get("options") or "{}")
        # 链接标记对调用方是布尔值：SQLite 里存 0/1，界面与接口不要再各转一次。
        item["source_linked"] = bool(item.get("source_linked"))
        return item

    def list_projects(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY updated_at DESC"
            ).fetchall()
            out = []
            for row in rows:
                item = self._project_out(row)
                stats = conn.execute(
                    "SELECT COUNT(*) AS cues,"
                    " SUM(CASE WHEN state = 'ready' THEN 1 ELSE 0 END) AS ready"
                    " FROM cues WHERE project_id = ?",
                    (item["id"],),
                ).fetchone()
                item["cue_count"] = int(stats["cues"] or 0)
                item["ready_count"] = int(stats["ready"] or 0)
                out.append(item)
            return out

    def project(self, project_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
        return self._project_out(row) if row else None

    def create_project(
        self,
        *,
        name: str,
        source_name: str,
        source_path: str,
        kind: str,
        duration_ms: int,
        stream_index: int = 0,
        audio_path: str = "",
        options: dict[str, Any] | None = None,
        source_linked: bool = False,
    ) -> dict[str, Any]:
        project_id = _id("prj")
        now = _now()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO projects (id, name, source_name, source_path,"
                " source_linked, kind, duration_ms, stream_index, audio_path,"
                " status, options, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)",
                (
                    project_id,
                    name,
                    source_name,
                    source_path,
                    1 if source_linked else 0,
                    kind,
                    int(duration_ms),
                    int(stream_index),
                    audio_path,
                    json.dumps(options or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        created = self.project(project_id)
        assert created is not None
        return created

    def update_project(self, project_id: str, **fields: Any) -> None:
        allowed = {
            "name",
            "source_name",
            "source_path",
            "source_linked",
            "kind",
            "duration_ms",
            "stream_index",
            "audio_path",
            "status",
            "options",
            "assemble_key",
        }
        sets: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = ?")
            values.append(
                json.dumps(value, ensure_ascii=False) if key == "options" else value
            )
        if not sets:
            return
        sets.append("updated_at = ?")
        values.extend([_now(), project_id])

        def apply() -> None:
            with self._conn() as conn:
                conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", values)

        self._write(apply)

    def touch(self, project_id: str) -> None:
        """标记"内容变了"：混音/成片是否过期只看这个时间与 cue.updated_at。

        删段、删角色、改处理方式、改原声音量都不会顺带写某条 cue 的 updated_at；
        不在这里记一笔，detail 仍会把上一版混音当成当前的。
        """
        now = _now()
        content_at = _now_precise()

        def apply() -> None:
            with self._conn() as conn:
                conn.execute(
                    "UPDATE projects SET content_at = ?, updated_at = ? WHERE id = ?",
                    (content_at, now, project_id),
                )

        self._write(apply)

    def delete_project(self, project_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM cues WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM roles WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM jobs WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    # ---- 角色 -------------------------------------------------------------

    @staticmethod
    def _role_out(row: Any) -> dict[str, Any]:
        item = dict(row)
        # 旧库还留着 color 列；颜色现在由前端按角色名推导，不再读写这一格。
        item.pop("color", None)
        item["params"] = _loads(item.get("params") or "{}")
        # 升级前调用方可能已经把引擎写成 auto：按自动标记读，下一次合成时补上实际引擎。
        item["engine_auto"] = bool(item.get("engine_auto")) or item.get("engine") == "auto"
        if item.get("engine") == "auto":
            # 还没解析过的自动档不能当具体引擎下发：否则合成会拿 "auto" 去撞网关。
            item["engine"] = ""
        return item

    def roles(self, project_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM roles WHERE project_id = ? ORDER BY created_at",
                (project_id,),
            ).fetchall()
        return [self._role_out(row) for row in rows]

    def role(self, role_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone()
        return self._role_out(row) if row else None

    def add_role(
        self,
        project_id: str,
        *,
        name: str,
        mode: str = "tts",
        engine: str = "",
        engine_auto: bool = False,
        voice_id: str = "",
        voice_name: str = "",
        sample_mode: str = "",
        sample_file: str = "",
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        role_id = _id("rol")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO roles (id, project_id, name, mode, engine, engine_auto,"
                " voice_id, voice_name, sample_mode, sample_file, params, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    role_id,
                    project_id,
                    name,
                    mode,
                    engine,
                    1 if engine_auto else 0,
                    voice_id,
                    voice_name,
                    sample_mode,
                    sample_file,
                    json.dumps(params or {}, ensure_ascii=False),
                    _now(),
                ),
            )
        created = self.role(role_id)
        assert created is not None
        return created

    def update_role(self, role_id: str, **fields: Any) -> None:
        allowed = {
            "name",
            "mode",
            "engine",
            "engine_auto",
            "voice_id",
            "voice_name",
            "sample_mode",
            "sample_file",
            "params",
        }
        sets: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = ?")
            if key == "params":
                values.append(json.dumps(value, ensure_ascii=False))
            elif key == "engine_auto":
                values.append(1 if value else 0)
            else:
                values.append(value)
        if not sets:
            return
        values.append(role_id)

        def apply() -> None:
            with self._conn() as conn:
                conn.execute(f"UPDATE roles SET {', '.join(sets)} WHERE id = ?", values)

        self._write(apply)

    def delete_role(self, role_id: str) -> list[str]:
        """删除角色：它名下的段落退回旁白（``role_id`` 清空），不跟着删。

        返回受影响的段落 id：调用方要按新角色重算这些段的合成键与状态。
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT project_id FROM roles WHERE id = ?", (role_id,)
            ).fetchone()
            project_id = str(row["project_id"]) if row else ""
            cues = conn.execute(
                "SELECT id FROM cues WHERE role_id = ?", (role_id,)
            ).fetchall()
            conn.execute("UPDATE cues SET role_id = '' WHERE role_id = ?", (role_id,))
            conn.execute("DELETE FROM roles WHERE id = ?", (role_id,))
            if project_id:
                now = _now_precise()
                conn.execute(
                    "UPDATE projects SET content_at = ?, updated_at = ? WHERE id = ?",
                    (now, _now(), project_id),
                )
        return [str(item["id"]) for item in cues]

    # ---- 段落 -------------------------------------------------------------

    def cues(self, project_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM cues WHERE project_id = ? ORDER BY ordinal",
                (project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def cue(self, cue_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM cues WHERE id = ?", (cue_id,)).fetchone()
        return dict(row) if row else None

    def replace_cues(
        self, project_id: str, items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """整批替换段落（重新识别用）：旧产物指针对应不上新段落，一并清掉。"""
        now = _now_precise()
        with self._conn() as conn:
            conn.execute("DELETE FROM cues WHERE project_id = ?", (project_id,))
            for index, item in enumerate(items, start=1):
                conn.execute(
                    "INSERT INTO cues (id, project_id, ordinal, start_ms, end_ms, text,"
                    " role_id, audio, audio_key, state, error, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, '', '', 'empty', '', ?)",
                    (
                        _id("cue"),
                        project_id,
                        index,
                        int(item.get("start_ms") or 0),
                        int(item.get("end_ms") or 0),
                        str(item.get("text") or ""),
                        str(item.get("role_id") or ""),
                        now,
                    ),
                )
            conn.execute(
                "UPDATE projects SET content_at = ?, updated_at = ? WHERE id = ?",
                (now, _now(), project_id),
            )
        return self.cues(project_id)

    def update_cue(self, cue_id: str, **fields: Any) -> None:
        allowed = {
            "ordinal",
            "start_ms",
            "end_ms",
            "text",
            "role_id",
            "audio",
            "audio_key",
            "state",
            "error",
        }
        sets: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = ?")
            values.append(value)
        if not sets:
            return
        sets.append("updated_at = ?")
        values.extend([_now_precise(), cue_id])

        def apply() -> None:
            with self._conn() as conn:
                conn.execute(f"UPDATE cues SET {', '.join(sets)} WHERE id = ?", values)

        self._write(apply)

    def delete_cue(self, cue_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM cues WHERE id = ?", (cue_id,))

    def restore_cue(self, row: dict[str, Any]) -> bool:
        """把一条被删的段落整行放回原位（原 id、原序号、原产物指针）。

        回退必须用原 id：逐段音频按 cue id 命名，换 id 就得重配一遍。
        id 已被占用（理论上不会）时返回 False，由调用方决定怎么报。
        """
        cue_id = str(row.get("id") or "")
        if not cue_id:
            return False

        def apply() -> None:
            with self._conn() as conn:
                exists = conn.execute(
                    "SELECT 1 FROM cues WHERE id = ?", (cue_id,)
                ).fetchone()
                if exists:
                    return
                conn.execute(
                    "INSERT INTO cues (id, project_id, ordinal, start_ms, end_ms, text,"
                    " role_id, audio, audio_key, state, error, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        cue_id,
                        str(row.get("project_id") or ""),
                        int(row.get("ordinal") or 1),
                        int(row.get("start_ms") or 0),
                        int(row.get("end_ms") or 0),
                        str(row.get("text") or ""),
                        str(row.get("role_id") or ""),
                        str(row.get("audio") or ""),
                        str(row.get("audio_key") or ""),
                        str(row.get("state") or "empty"),
                        str(row.get("error") or ""),
                        str(row.get("updated_at") or _now_precise()),
                    ),
                )

        self._write(apply)
        return self.cue(cue_id) is not None

    def renumber(self, project_id: str) -> None:
        """按时间顺序重排序号：删段、并段后会留出空洞，界面上的「第 N 段」必须连续。"""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id FROM cues WHERE project_id = ? ORDER BY start_ms, ordinal",
                (project_id,),
            ).fetchall()
            for position, row in enumerate(rows, start=1):
                conn.execute(
                    "UPDATE cues SET ordinal = ? WHERE id = ?", (position, row["id"])
                )

    def insert_cue(
        self,
        project_id: str,
        *,
        after_ordinal: int,
        start_ms: int,
        end_ms: int,
        text: str,
        role_id: str = "",
    ) -> dict[str, Any]:
        """在指定序号后插入一段（拆分用）：后面的序号整体后移一格。

        拆分出来的后半句继承原段落的角色；不给 ``role_id`` 时才会落到旁白。
        """
        cue_id = _id("cue")
        now = _now_precise()
        with self._conn() as conn:
            conn.execute(
                "UPDATE cues SET ordinal = ordinal + 1"
                " WHERE project_id = ? AND ordinal > ?",
                (project_id, after_ordinal),
            )
            conn.execute(
                "INSERT INTO cues (id, project_id, ordinal, start_ms, end_ms, text,"
                " role_id, state, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'empty', ?)",
                (
                    cue_id,
                    project_id,
                    after_ordinal + 1,
                    int(start_ms),
                    int(end_ms),
                    text,
                    role_id,
                    now,
                ),
            )
            conn.execute(
                "UPDATE projects SET content_at = ?, updated_at = ? WHERE id = ?",
                (now, _now(), project_id),
            )
        created = self.cue(cue_id)
        assert created is not None
        return created

    def stats(self, project_id: str) -> dict[str, int]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total,"
                " SUM(CASE WHEN state = 'ready' THEN 1 ELSE 0 END) AS ready,"
                " SUM(CASE WHEN state = 'failed' THEN 1 ELSE 0 END) AS failed,"
                " SUM(CASE WHEN state = 'stale' THEN 1 ELSE 0 END) AS stale"
                " FROM cues WHERE project_id = ?",
                (project_id,),
            ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "ready": int(row["ready"] or 0),
            "failed": int(row["failed"] or 0),
            "stale": int(row["stale"] or 0),
        }

    # ---- 撤销日志 ---------------------------------------------------------

    def push_undo(self, project_id: str, kind: str, payload: dict[str, Any]) -> int:
        """记一条可回退的操作；返回日志 id（回退时按它定位）。"""
        now = _now_precise()

        def apply() -> None:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO undo_log (project_id, kind, payload, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        project_id,
                        kind,
                        json.dumps(payload, ensure_ascii=False),
                        now,
                    ),
                )

        self._write(apply)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id FROM undo_log WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return int(row["id"]) if row else 0

    def undo_entries(self, project_id: str) -> list[dict[str, Any]]:
        """按写入顺序列出日志（新的在后）。"""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM undo_log WHERE project_id = ? ORDER BY id",
                (project_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["payload"] = _loads(item.get("payload") or "{}")
            out.append(item)
        return out

    def drop_undo(self, project_id: str, entry_id: int) -> None:
        """删掉一条日志：回退成功或它已无法回退时调用。"""
        def apply() -> None:
            with self._conn() as conn:
                conn.execute(
                    "DELETE FROM undo_log WHERE id = ? AND project_id = ?",
                    (int(entry_id), project_id),
                )

        self._write(apply)

    def clear_undo(self, project_id: str) -> None:
        """整批替换段落或删项目后清空：前像对应的段落已经不存在，回退没有意义。"""

        def apply() -> None:
            with self._conn() as conn:
                conn.execute("DELETE FROM undo_log WHERE project_id = ?", (project_id,))

        self._write(apply)

    # ---- 任务 -------------------------------------------------------------

    def start_job(self, project_id: str, kind: str, total: int = 0) -> dict[str, Any]:
        job_id = _id("job")
        now = _now()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO jobs (id, project_id, kind, state, total, created_at,"
                " updated_at) VALUES (?, ?, ?, 'running', ?, ?, ?)",
                (job_id, project_id, kind, int(total), now, now),
            )
        job = self.job(job_id)
        assert job is not None
        return job

    def job(self, job_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def update_job(self, job_id: str, **fields: Any) -> None:
        allowed = {"state", "total", "done", "failed", "message", "cancel_requested"}
        sets: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = ?")
            values.append(value)
        if not sets:
            return
        sets.append("updated_at = ?")
        values.extend([_now(), job_id])

        def apply() -> None:
            with self._conn() as conn:
                conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", values)

        self._write(apply)

    def latest_job(self, project_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE project_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return dict(row) if row else None

    def cancel_job(self, job_id: str) -> None:
        self.update_job(job_id, cancel_requested=1)

    def reclaim_jobs(self) -> None:
        """进程重启后，把上次留下的 running 任务标成中断：没有线程会再推进它们。"""
        with self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET state = 'interrupted', message = '服务重启，"
                "任务已中断；已完成的段落保留。', updated_at = ? WHERE state = 'running'",
                (_now(),),
            )
