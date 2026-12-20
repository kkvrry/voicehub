"""audio.cpp 运行实例 → 引擎可用性：族名归位、读不到时的回退、清单字段。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.engines.registry import list_engines
from app.infra.config import load_config, save_config
from app.usecase import engines, live_models
from app.usecase import producers as producer_usecase


def test_family_alias_maps_to_engine_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """族名与 key 不同名时按 audio.cpp 那一份别名表归位，陌生族不进清单。"""
    monkeypatch.setattr(
        live_models,
        "running_models",
        lambda **_: [
            {"id": "x", "family": "index_tts2", "url": "http://127.0.0.1:18101"},
            {"id": "y", "family": "not_an_engine", "url": "http://127.0.0.1:18109"},
        ],
    )
    out = live_models.live_engine_keys(["indextts2", "cosyvoice3"])
    assert list(out) == ["indextts2"]
    assert out["indextts2"]["url"] == "http://127.0.0.1:18101"


def test_cloud_engine_does_not_steal_local_audiocpp_family(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """云端 ``fish_audio`` 不抢占本机 ``fish_s2_pro`` 对 audio.cpp ``fish_audio`` 家族的归位。"""
    monkeypatch.setattr(
        live_models,
        "running_models",
        lambda **_: [
            {"id": "fish_audio", "family": "fish_audio", "url": "http://127.0.0.1:18101"},
        ],
    )
    out = live_models.live_engine_keys(["fish_audio", "fish_s2_pro"])
    assert list(out) == ["fish_s2_pro"]
    assert out["fish_s2_pro"]["family"] == "fish_audio"
    assert out["fish_s2_pro"]["url"] == "http://127.0.0.1:18101"


def test_unreadable_runtime_is_empty_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """插件没构造或读状态失败就是没有可报告的模型，不该让清单报错。"""

    def boom(_key: str) -> Any:
        raise RuntimeError("audio.cpp 没起来")

    monkeypatch.setattr(producer_usecase, "started_service", boom)
    monkeypatch.setattr(live_models, "_cached", None)
    assert live_models.running_models(fresh=True) == []


def test_engine_payloads_carry_running(
    monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    """三份清单都带 running，只反映"有模型在跑"，不改 key 顺序与 ready。"""
    running = next(iter(list_engines()))
    other = next(key for key in list_engines() if key != running)
    config = load_config()
    config.engines_enabled = [running, other]
    save_config(config)
    monkeypatch.setattr(
        engines,
        "live_engine_keys",
        lambda: {running: {"id": "x", "family": running, "url": ""}},
    )
    rows = [
        {row["key"]: row for row in engines.catalog_payload()},
        {row["key"]: row for row in engines.engine_choices()},
    ]
    for table in rows:
        assert table[running]["running"] is True
        assert table[other]["running"] is False
    assert engines.settings_payload(running)["running"] is True
    assert engines.settings_payload(other)["running"] is False


def test_available_kind_by_deployment() -> None:
    """云端填了 Key 就可用，本地还得实例在跑；ready 与 running 各自不变。"""
    # 云端：就绪即可，running 恒假也算可用
    assert engines._available("cloud", ready=True, running=False) is True
    # 本地：光就绪不够，实例没起不可用
    assert engines._available("local", ready=True, running=False) is False
    assert engines._available("local", ready=True, running=True) is True
    # 无论哪种形态，没就绪就不可用
    assert engines._available("cloud", ready=False, running=True) is False
    assert engines._available("local", ready=False, running=True) is False


def test_cloud_engine_with_key_is_available(
    monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    """云引擎填了 Key（ready）即下发 available=True，不需要任何运行实例。"""
    cloud = next(k for k, e in list_engines().items() if e.capabilities().kind == "cloud")
    config = load_config()
    config.engines_enabled = [cloud]
    # 走密钥存储写 Key，保证 _stored 解密后 configured=True
    from app.infra import secrets as secret_store

    fields = list(list_engines()[cloud].secret_fields())
    assert fields  # 云引擎要有密钥字段，否则这个测试的前提不成立
    stored = secret_store.seal_fields({fields[0]: "test-key-for-available"}, fields)
    config.engines[cloud] = stored
    save_config(config)
    # 没有任何运行实例
    monkeypatch.setattr(engines, "live_engine_keys", dict)

    catalog = {row["key"]: row for row in engines.catalog_payload()}
    assert catalog[cloud]["ready"] is True
    assert catalog[cloud]["running"] is False
    assert catalog[cloud]["available"] is True
    assert engines.settings_payload(cloud)["available"] is True


def test_live_models_discovers_via_producer_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """核心仅通过 ProducerPlugin 宿主契约发现运行态模型与族名别名，不依赖具体插件 key。"""
    from fastapi import APIRouter

    from app.producers import registry as producer_registry
    from app.producers.base import ProducerPlugin

    class DummyRuntime(ProducerPlugin):
        key = "dummy_runtime"
        label = "Dummy Runtime"

        def service(self, root: Path) -> Any:
            return object()

        def router(self, service: Any) -> APIRouter:
            return APIRouter()

        def live_models(self, service: Any) -> list[dict[str, Any]]:
            return list(service.fetch())

        def model_family_aliases(self) -> dict[str, str]:
            return {"indextts2": "custom_idx_family"}

    class NonProvider(ProducerPlugin):
        key = "plain_producer"
        label = "Plain"

        def service(self, root: Path) -> Any:
            return object()

        def router(self, service: Any) -> APIRouter:
            return APIRouter()

    class FakeService:
        def fetch(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": "m1",
                    "family": "custom_idx_family",
                    "url": "http://127.0.0.1:19999",
                }
            ]

    started_lookups: list[str] = []

    def fake_started(key: str) -> Any:
        started_lookups.append(key)
        return FakeService() if key == "dummy_runtime" else None

    plugins = [NonProvider(), DummyRuntime()]
    monkeypatch.setattr(producer_registry, "discover", lambda: plugins)
    monkeypatch.setattr(producer_usecase, "started_service", fake_started)
    live_models.invalidate()

    rows = live_models.running_models(fresh=True)
    assert started_lookups == ["dummy_runtime"]
    assert rows == [{"id": "m1", "family": "custom_idx_family", "url": "http://127.0.0.1:19999"}]

    keys = live_models.live_engine_keys(["indextts2", "cosyvoice3"], fresh=True)
    assert list(keys) == ["indextts2"]
    assert keys["indextts2"]["url"] == "http://127.0.0.1:19999"


def test_live_models_degrades_gracefully_when_no_provider_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """移除 audiocpp 等运行时插件后，探测返回空表而不报错。"""
    from app.producers import registry as producer_registry

    monkeypatch.setattr(producer_registry, "discover", list)
    live_models.invalidate()

    assert live_models.running_models(fresh=True) == []
    assert live_models.live_engine_keys(["indextts2", "cosyvoice3"], fresh=True) == {}


def test_family_aliases_cached_until_invalidated_or_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_family_aliases() 缓存已发现的别名表，避免每次 live_engine_keys() 重复调用 discover()。"""
    from fastapi import APIRouter

    from app.producers import registry as producer_registry
    from app.producers.base import ProducerPlugin

    class AliasPlugin(ProducerPlugin):
        key = "alias_probe"
        label = "Alias Probe"

        def service(self, root: Path) -> Any:
            return object()

        def router(self, service: Any) -> APIRouter:
            return APIRouter()

        def model_family_aliases(self) -> dict[str, str]:
            return {"indextts2": "cached_idx_family"}

    discover_calls = 0

    def fake_discover() -> list[ProducerPlugin]:
        nonlocal discover_calls
        discover_calls += 1
        return [AliasPlugin()]

    monkeypatch.setattr(producer_registry, "discover", fake_discover)
    monkeypatch.setattr(
        live_models,
        "running_models",
        lambda **_: [{"id": "m1", "family": "cached_idx_family", "url": "http://127.0.0.1:18101"}],
    )
    live_models.invalidate()

    first = live_models.live_engine_keys(["indextts2"])
    second = live_models.live_engine_keys(["indextts2"])
    assert list(first) == ["indextts2"]
    assert list(second) == ["indextts2"]
    assert discover_calls == 1

    # fresh=True 主动刷新别名缓存
    live_models.live_engine_keys(["indextts2"], fresh=True)
    assert discover_calls == 2

    # invalidate() 清空后再次查询只触发一次 discover()
    live_models.invalidate()
    live_models.live_engine_keys(["indextts2"])
    live_models.live_engine_keys(["indextts2"])
    assert discover_calls == 3


def test_family_aliases_does_not_cache_transient_discovery_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """discover() 临时异常时退回空表，但不能把空表写死进缓存。"""
    from app.producers import registry as producer_registry

    attempts = 0

    def flaky_discover() -> list[Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient error")
        return []

    monkeypatch.setattr(producer_registry, "discover", flaky_discover)
    live_models.invalidate()

    assert live_models._family_aliases() == {}
    assert live_models._family_aliases() == {}
    assert attempts == 2
    # 第二次成功后已缓存，第三次不重复调用
    assert live_models._family_aliases() == {}
    assert attempts == 2


def test_core_layers_never_import_builtin_producers() -> None:
    """架构边界：核心层禁止直接 import app.producers.builtin.*。"""
    import ast

    repo_root = Path(__file__).resolve().parent.parent
    offenders: list[str] = []
    for rel in ("app/api", "app/usecase", "app/domain", "app/infra"):
        for py in (repo_root / rel).rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("app.producers.builtin"):
                            offenders.append(f"{py.relative_to(repo_root)}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod.startswith("app.producers.builtin"):
                        offenders.append(f"{py.relative_to(repo_root)}:{node.lineno}")
    assert offenders == []
