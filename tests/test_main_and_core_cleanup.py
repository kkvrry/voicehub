"""app.main 导入/生命周期清理、storage 路由拆分与 studio 幂等释放 shield 定向测试。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api.sections import producers as producers_section
from app.api.sections import storage as storage_section
from app.api.sections import studio as studio_section
from app.api.views import SynthesizeIn
from app.infra.instancelock import InstanceLock
from app.producers.registry import discover as discover_producers
from app.usecase import gateway
from app.usecase import producers as producers_uc
from app.usecase.library import LibraryService


def test_importing_app_main_has_no_runtime_side_effects(tmp_path: Path) -> None:
    """单纯 import app.main 不创建 service.lock / hub.db，也不触发 create_app()。"""
    fresh_data = tmp_path / "fresh_data"
    env = os.environ.copy()
    env["VOICEHUB_DATA_DIR"] = str(fresh_data)
    env.pop("NO_PROXY", None)
    env.pop("no_proxy", None)

    code = (
        "import app.main as m; "
        "assert m._DEFAULT_APP is None, 'unexpected default app created on import'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not (fresh_data / "service.lock").exists()
    assert not (fresh_data / "hub.db").exists()


def test_lazy_app_attr_supports_uvicorn_target(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """app.main:app 通过模块 __getattr__ 按需创建并缓存，兼容 uvicorn app.main:app。"""
    from app import main as app_main

    monkeypatch.setattr(app_main, "_DEFAULT_APP", None)
    first = app_main.app
    second = app_main.app
    assert isinstance(first, FastAPI)
    assert first is second
    with pytest.raises(AttributeError):
        _ = app_main.not_a_real_export


def test_create_app_is_lightweight_and_lifespan_runs_startup_and_lock(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app() 不做重型启动；_lifespan 接管实例锁、密钥迁移、自动识别与生产方启停。"""
    from app import main as app_main
    from app.usecase import migrate_secrets as migrate_mod

    migrate_calls = 0
    fill_calls = 0

    def spy_migrate() -> int:
        nonlocal migrate_calls
        migrate_calls += 1
        return 0

    def spy_fill(_service: Any, *, delay: float = 0) -> bool:
        nonlocal fill_calls
        fill_calls += 1
        return False

    monkeypatch.setattr(migrate_mod, "migrate", spy_migrate)
    monkeypatch.setattr(app_main.asr_usecase, "maybe_fill", spy_fill)

    audiobook = next(p for p in discover_producers() if p.key == "audiobook")

    app = app_main.create_app()
    assert migrate_calls == 0
    assert fill_calls == 0
    assert producers_uc.runtime_for(audiobook).started is False

    # create_app() 本身未占锁
    probe = InstanceLock(data_dir / "service.lock")
    assert probe.acquire() is True
    probe.release()

    with TestClient(app):
        assert migrate_calls == 1
        assert fill_calls == 1
        assert producers_uc.runtime_for(audiobook).started is True
        # lifespan 期间数据目录锁被持有
        contender = InstanceLock(data_dir / "service.lock")
        assert contender.acquire() is False
        assert contender.busy is True

    # 退出 lifespan 后释放生产方与数据目录锁
    assert producers_uc.runtime_for(audiobook).started is False
    after = InstanceLock(data_dir / "service.lock")
    assert after.acquire() is True
    after.release()


def test_lifespan_skips_producers_when_instance_lock_busy(data_dir: Path) -> None:
    """数据目录已被另一实例占锁时，lifespan 不启动任何生产方服务。"""
    from app import main as app_main

    audiobook = next(p for p in discover_producers() if p.key == "audiobook")
    holder = InstanceLock(data_dir / "service.lock")
    assert holder.acquire() is True
    try:
        with TestClient(app_main.create_app()):
            assert producers_uc.runtime_for(audiobook).started is False
    finally:
        holder.release()


def test_main_cli_creates_app_once_even_for_wildcard_host(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI main(--host 0.0.0.0) 只调用一次 create_app(host=host)，退出后释放实例锁。"""
    import uvicorn

    from app import main as app_main

    monkeypatch.setattr(
        sys,
        "argv",
        ["voicehub", "--host", "0.0.0.0", "--port", "17999", "--no-https", "--no-browser"],
    )
    monkeypatch.setattr(app_main, "_port_in_use", lambda _host, _port: False)

    calls: list[tuple[str | None, InstanceLock | None]] = []
    orig_create = app_main.create_app

    def spy_create(*, host: str | None = None, instance_lock: InstanceLock | None = None) -> FastAPI:
        calls.append((host, instance_lock))
        return orig_create(host=host, instance_lock=instance_lock)

    lock_held_during_run = False
    passed_server: Any = None

    def fake_run(server: Any, **_kwargs: Any) -> None:
        nonlocal lock_held_during_run, passed_server
        passed_server = server
        lock = getattr(server.state, "_instance_lock", None)
        lock_held_during_run = bool(lock is not None and lock.held)

    monkeypatch.setattr(app_main, "create_app", spy_create)
    monkeypatch.setattr(uvicorn, "run", fake_run)

    app_main.main()

    assert len(calls) == 1
    assert calls[0][0] == "0.0.0.0"
    assert calls[0][1] is not None
    assert passed_server is not None
    assert lock_held_during_run is True
    assert calls[0][1].held is False


def test_storage_routes_extracted_from_producers_section(service: LibraryService) -> None:
    """/output*、/engines/{key}/output*、/storage* 归入 storage 分区，producers 分区不再混装。"""
    storage_router = APIRouter()
    storage_section.register(storage_router, service, "0.1.0")
    storage_routes = {
        (route.path, method)
        for route in storage_router.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }
    expected_storage = {
        ("/output", "GET"),
        ("/output/preview", "POST"),
        ("/output", "PUT"),
        ("/engines/{key}/output/preview", "POST"),
        ("/engines/{key}/output", "PUT"),
        ("/storage", "GET"),
        ("/storage", "PUT"),
        ("/storage/open", "POST"),
    }
    assert storage_routes == expected_storage

    producers_router = APIRouter()
    producers_section.register(producers_router, service, "0.1.0")
    producers_paths = {
        route.path for route in producers_router.routes if isinstance(route, APIRoute)
    }
    assert not any(
        path.startswith(("/output", "/storage", "/engines/")) for path in producers_paths
    )
    assert {
        "/producers",
        "/producers/{key}",
        "/producers/{key}/enabled",
        "/producers/{key}/settings",
        "/producers/{key}/settings/open",
        "/producers/{key}/icon",
        "/tts",
        "/generated/{name:path}",
    } <= producers_paths


def test_synthesize_shields_idempotent_abandon_on_repeated_cancellation(
    service: LibraryService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """synthesize 在停机/二次取消期间仍通过 shield 完成 idempotent_abandon，释放占位行。"""
    router = APIRouter()
    studio_section.register(router, service, "0.1.0")
    endpoint = next(
        route.endpoint
        for route in router.routes
        if isinstance(route, APIRoute) and route.path == "/synthesize"
    )

    entered_gateway = asyncio.Event()
    abandon_started = threading.Event()
    allow_abandon_finish = threading.Event()
    abandon_finished = threading.Event()

    async def hanging_synthesize(*_args: Any, **_kwargs: Any) -> Any:
        entered_gateway.set()
        await asyncio.sleep(60)

    orig_abandon = service.idempotent_abandon

    def slow_abandon(key: str, fingerprint: str) -> None:
        abandon_started.set()
        allow_abandon_finish.wait(timeout=5.0)
        orig_abandon(key, fingerprint)
        abandon_finished.set()

    monkeypatch.setattr(gateway, "synthesize", hanging_synthesize)
    monkeypatch.setattr(service, "idempotent_abandon", slow_abandon)

    async def run() -> None:
        body = SynthesizeIn(engine="minimax", voice_id="v1", text="测试")
        task = asyncio.create_task(endpoint(body=body, idempotency_key="idem-shield-1"))
        await entered_gateway.wait()

        # 第一次取消：打断 gateway.synthesize，进入 except BaseException 的 abandon
        task.cancel()
        while not abandon_started.is_set():
            await asyncio.sleep(0.01)

        # 第二次取消：模拟停机时取消仍在收尾的任务；shield 必须护住后台线程继续完成
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        allow_abandon_finish.set()
        assert await asyncio.to_thread(abandon_finished.wait, 5.0) is True

    asyncio.run(run())

    # 占位已被释放，同键可立即重新抢占
    state, _ = service.idempotent_begin("idem-shield-1", "any-fp", ttl=3600)
    assert state == "new"
