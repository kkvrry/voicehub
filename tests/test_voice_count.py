"""平台音色按筛选条件轻量统计总数（count_voices）单元测试。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from app.engines.builtin.breeze_cloud import BreezeCloudEngine
from app.engines.builtin.breeze_cloud.settings import BreezeCloudSettings
from app.engines.builtin.fish_audio import FishAudioEngine
from app.engines.builtin.fish_audio.settings import FishAudioSettings
from app.engines.builtin.kitta import KittaEngine
from app.engines.builtin.kitta.settings import KittaSettings
from app.engines.builtin.mimo import MimoEngine
from app.engines.builtin.mimo.settings import MimoSettings
from app.engines.builtin.moss import MossEngine
from app.engines.builtin.moss.settings import MossSettings
from app.usecase.engines_catalog import count_voices_for


def _mock_client(handler: Any):
    return lambda *_args, **_kw: httpx.AsyncClient(
        base_url="https://mock.test",
        transport=httpx.MockTransport(handler),
    )


def test_breeze_cloud_count_voices_forwards_filters(monkeypatch: Any) -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"total": 342, "has_more": True, "voices": []})

    from app.engines.builtin.breeze_cloud import client as breeze_client

    monkeypatch.setattr(breeze_client, "_client", _mock_client(handler))
    cfg = BreezeCloudSettings(
        api_key="k",
        voice_scope="default",
        voice_language="zh",
        voice_category="audiobook",
    )
    total, note = asyncio.run(BreezeCloudEngine().count_voices(cfg))
    assert total == 342
    assert note == ""
    assert seen == [
        {
            "page_size": "1",
            "page": "1",
            "voice_type": "default",
            "language_code": "zh",
            "primary_category_code": "audiobook",
        }
    ]


def test_fish_and_kitta_count_voices(monkeypatch: Any) -> None:
    from app.engines.builtin.fish_audio import client as fish_client
    from app.engines.builtin.kitta import client as kitta_client

    monkeypatch.setattr(
        fish_client,
        "_client",
        _mock_client(lambda req: httpx.Response(200, json={"total": 1280, "items": []})),
    )
    monkeypatch.setattr(
        kitta_client,
        "_client",
        _mock_client(lambda req: httpx.Response(200, json={"total": 88, "items": []})),
    )

    assert "voice_scope" in FishAudioEngine.voice_pull_fields()
    assert "voice_scope" in KittaEngine.voice_pull_fields()

    fish_total, fish_note = asyncio.run(
        FishAudioEngine().count_voices(FishAudioSettings(api_key="k", voice_scope="public"))
    )
    kitta_total, kitta_note = asyncio.run(
        KittaEngine().count_voices(KittaSettings(api_key="k", voice_scope="all"))
    )
    assert (fish_total, fish_note) == (1280, "")
    assert (kitta_total, kitta_note) == (88, "")


def test_mimo_static_count_voices() -> None:
    total, note = asyncio.run(MimoEngine().count_voices(MimoSettings(api_key="")))
    assert total and total > 0
    assert note == ""


def test_moss_count_voices_exact_zero_and_cursor_only(monkeypatch: Any) -> None:
    from app.engines.builtin.moss import client as moss_client

    monkeypatch.setattr(
        moss_client,
        "_client",
        _mock_client(lambda req: httpx.Response(200, json={"object": "list", "data": [], "has_more": False})),
    )
    cfg = MossSettings(api_key="k", voice_scope="public", voice_scene="audiobook")
    total, note = asyncio.run(MossEngine().count_voices(cfg))
    assert (total, note) == (0, "")

    monkeypatch.setattr(
        moss_client,
        "_client",
        _mock_client(
            lambda req: httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"id": "v1", "name": "A"}],
                    "has_more": True,
                    "next_cursor": "c1",
                },
            )
        ),
    )
    total2, note2 = asyncio.run(MossEngine().count_voices(cfg))
    assert total2 is None
    assert "不返回" in note2


def test_count_voices_for_applies_temporary_pull_overrides(monkeypatch: Any) -> None:
    captured_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_params.append(dict(request.url.params))
        return httpx.Response(200, content=json.dumps({"total": 17, "voices": []}).encode())

    from app.engines.builtin.breeze_cloud import client as breeze_client

    monkeypatch.setattr(breeze_client, "_client", _mock_client(handler))
    engine = BreezeCloudEngine()
    base_cfg = BreezeCloudSettings(api_key="k", voice_scope="all", voice_language="", voice_category="")
    res = asyncio.run(
        count_voices_for(
            engine,
            base_cfg,
            overrides={
                "voice_scope": "default",
                "voice_language": "en",
                "api_key": "should-be-ignored",
            },
        )
    )
    assert res["ok"] is True
    assert res["total"] == 17
    assert res["pull_key"] == "default|en|"
    assert captured_params[0]["language_code"] == "en"
    assert base_cfg.voice_language == ""
