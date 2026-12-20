"""路由分区「storage」：只注册本域的接口；路径前缀与错误约定见 :mod:`app.api.routes`。"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from app.api.errors import ApiError, not_found
from app.api.localonly import require_local
from app.api.schemas import OutputOut, StorageOut
from app.api.views import (
    OutputIn,
    StorageIn,
    StorageOpenIn,
    _absolute_dir,
    _cache_number,
    _cache_policy,
    _storage_entries,
)
from app.infra import archive
from app.infra import migrate as migrate_mod
from app.infra.config import data_dir, load_config, update_config
from app.infra.loghub import install_logging
from app.infra.shell import open_folder
from app.usecase.engines import preview_engine_output_dir, save_engine_output_dir
from app.usecase.library import LibraryService

__all__ = ["register"]


def register(router: APIRouter, service: LibraryService, version: str) -> None:
    @router.get("/output", response_model=OutputOut, summary="读取生成目录", tags=["synthesis"])
    def output() -> dict[str, Any]:
        """全局生成目录与各引擎的覆盖目录。"""
        config = load_config()
        return {
            "object": "output_config",
            "dir": str(archive.default_root()),
            "custom": bool(config.output_dir.strip()),
            "engines": archive.configured_dirs(),
        }

    @router.post("/output/preview", summary="预览全局目录迁移", tags=["synthesis"])
    def preview_output(body: OutputIn) -> dict[str, Any]:
        """改全局生成目录前看一眼：旧目录里有没有东西要一起搬（不碰文件）。"""
        previous = str(archive.default_root())
        target = body.dir.strip() or str(data_dir() / "generated")
        if previous == target:
            return {"object": "output_preview", "needed": False, "reason": ""}
        plan = migrate_mod.plan_move(Path(previous), Path(target))
        return {
            "object": "output_preview",
            "needed": not plan.empty,
            "reason": plan.note,
            "source": plan.source,
            "target": plan.target,
            "entries": plan.entries,
            "audio": plan.audio,
            "bytes": plan.bytes,
        }

    @router.put("/output", response_model=OutputOut, summary="保存生成目录", tags=["synthesis"])
    def save_output(body: OutputIn, request: Request) -> dict[str, Any]:
        """修改全局生成目录。**不校验存在**：目录可能位于未挂载的移动盘。

        该设置只决定写入位置，不触发重扫。

        ``migrate=true`` 时把旧目录里的东西搬到新目录（界面先用
        ``POST /output/preview`` 问过用户）；默认不搬——改一项配置不该挪用户文件。

        只认本机来源：``migrate`` 会移动并删除源目录，是数据破坏面。
        """
        require_local(
            request,
            code="output_local_only",
            message="生成目录只能在本机修改：改目录并迁移会移动、删除旧目录里的文件。",
        )
        previous = str(archive.default_root())
        # 与 /storage 同口径：绝对路径、且不是盘根/系统目录。
        new_output = _absolute_dir(body.dir, "生成结果目录")
        update_config(lambda cfg: setattr(cfg, "output_dir", new_output))
        target = str(archive.default_root())
        moved: dict[str, Any] | None = None
        if body.migrate and previous and previous != target:
            plan = migrate_mod.plan_move(Path(previous), Path(target))
            if plan.entries:
                moved = asdict(migrate_mod.apply_move(plan))
        payload = output()
        payload["previous_dir"] = previous if previous != target else ""
        payload["moved"] = moved
        return payload

    @router.post("/engines/{key}/output/preview", summary="预览目录迁移", tags=["synthesis"])
    def preview_engine_output(key: str, body: OutputIn) -> dict[str, Any]:
        """保存前预览：本次修改是否需要迁移旧目录内容（不触碰文件）。"""
        return {
            "object": "output_preview",
            **preview_engine_output_dir(key, body.dir),
        }

    @router.put("/engines/{key}/output", summary="保存引擎生成目录", tags=["synthesis"])
    def save_engine_output(key: str, body: OutputIn, request: Request) -> dict[str, Any]:
        """修改该引擎的音色保存目录；``migrate=true`` 时迁移旧目录内容。

        空串表示恢复默认（全局根下的引擎子目录）。只认本机来源，理由同 ``/output``。
        """
        require_local(
            request,
            code="output_local_only",
            message="引擎保存目录只能在本机修改：迁移会移动、删除旧目录里的文件。",
        )
        return {
            "object": "engine_output",
            **save_engine_output_dir(
                key, _absolute_dir(body.dir, "引擎保存目录"), migrate=body.migrate
            ),
        }

    # ---- 存储位置 --------------------------------------------------------

    @router.get("/storage", response_model=StorageOut, summary="存储位置与占用", tags=["synthesis"])
    def storage() -> dict[str, Any]:
        """四处落盘位置 + 转换产物的回收线。"""
        return {"object": "storage", "entries": _storage_entries(), "cache": _cache_policy()}

    @router.put("/storage", response_model=StorageOut, summary="保存存储位置", tags=["synthesis"])
    def save_storage(body: StorageIn, request: Request) -> dict[str, Any]:
        """只改传了的项；空串 = 回默认；相对路径一律 400。

        缓存 / 日志要当场建得出来——建不出来（非法字符、盘不在）回 400
        并把系统那句话带上，而不是等第一次写日志时才 500。
        生成结果目录不校验存在：它可能指在未挂载的移动盘上，这条与 ``/output`` 一致。
        日志目录改完立即生效（文件落点跟着换），其余目录下一次读写就生效。
        改目录**不搬旧文件**：旧目录里的东西原地保留，界面会说明。
        回收线（``cache_limit_mb`` / ``cache_keep_days``）下一次转换写盘时生效；
        ``0`` = 那条规则不启用。

        改目录只认本机来源：路径是自由的，指到别处等于把后续产物写到任意位置；
        只改回收线（两个数字）不受此限。
        """
        if body.output_dir is not None or body.cache_dir is not None or body.log_dir is not None:
            require_local(
                request,
                code="storage_local_only",
                message="存储目录只能在本机修改；回收线可以在任意设备调整。",
            )
        previous_output = str(archive.default_root())
        pending: list[tuple[str, str, str]] = []
        new_output_dir = (
            _absolute_dir(body.output_dir, "生成结果目录")
            if body.output_dir is not None
            else None
        )
        new_cache_dir = (
            _absolute_dir(body.cache_dir, "缓存目录") if body.cache_dir is not None else None
        )
        if new_cache_dir is not None:
            pending.append((new_cache_dir, "缓存目录", "storage_dir_unusable"))
        new_log_dir = (
            _absolute_dir(body.log_dir, "日志目录") if body.log_dir is not None else None
        )
        if new_log_dir is not None:
            pending.append((new_log_dir, "日志目录", "storage_dir_unusable"))
        new_cache_limit = (
            _cache_number(body.cache_limit_mb, "缓存上限", 102400)
            if body.cache_limit_mb is not None
            else None
        )
        new_cache_days = (
            _cache_number(body.cache_keep_days, "保留天数", 3650)
            if body.cache_keep_days is not None
            else None
        )
        for value, label, code in pending:
            if not value:
                continue
            try:
                Path(value).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ApiError(
                    status=400,
                    code=code,
                    message=f"{label}建不出来：{exc}。换一个本机可写的目录。",
                ) from exc

        def _apply_storage(cfg) -> None:
            if new_output_dir is not None:
                cfg.output_dir = new_output_dir
            if new_cache_dir is not None:
                cfg.cache_dir = new_cache_dir
            if new_log_dir is not None:
                cfg.log_dir = new_log_dir
            if new_cache_limit is not None:
                cfg.cache_limit_mb = new_cache_limit
            if new_cache_days is not None:
                cfg.cache_keep_days = new_cache_days

        update_config(_apply_storage)
        moved: dict[str, Any] | None = None
        target_output = str(archive.default_root())
        if body.output_dir is not None and body.migrate_output and previous_output != target_output:
            plan = migrate_mod.plan_move(Path(previous_output), Path(target_output))
            if plan.entries:
                moved = asdict(migrate_mod.apply_move(plan))
        if body.log_dir is not None:
            install_logging()  # 文件落点换到新目录（重复调用是安全的）
        return {
            "object": "storage",
            "entries": _storage_entries(),
            "cache": _cache_policy(),
            "moved": moved,
        }

    @router.post("/storage/open", summary="打开存储目录", tags=["synthesis"])
    def open_storage(body: StorageOpenIn, request: Request) -> dict[str, Any]:
        """在资源管理器里打开这个目录（服务在本机运行才做得到）。

        只认本机来源：窗口弹在**宿主机**桌面上，不是请求方那台机器。
        """
        require_local(
            request, code="reveal_local_only", message="「打开目录」只能在本机使用。"
        )
        entry = next((item for item in _storage_entries() if item["key"] == body.key), None)
        if entry is None:
            raise not_found("storage_not_found", "没有这个存储位置。")
        path = Path(entry["path"])
        if not path.exists():
            raise ApiError(
                status=400,
                code="storage_missing",
                message="目录还不存在——先保存一次设置或生成一次。",
            )
        try:
            open_folder(path)
        except OSError as exc:
            raise ApiError(
                status=400, code="storage_open_failed", message=f"打不开这个目录：{exc}"
            ) from exc
        return {"object": "storage_open", "key": body.key, "path": str(path)}
