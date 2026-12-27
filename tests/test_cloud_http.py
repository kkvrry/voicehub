"""云端引擎公共 HTTP 工具与标签解析测试。"""

from __future__ import annotations

import asyncio
from typing import ClassVar, Self

import httpx
import pytest

from app.engines.base import CODE_RATE_LIMITED, EngineError
from app.engines.cloud_http import (
    MAX_PREVIEW_BYTES,
    cloud_client,
    download_preview_bytes,
    raise_for_http_error,
)
from app.engines.traits import parse_tags


class _FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        content: bytes = b"ID3" + b"\x00" * 32,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self.content = content
        self.text = text


class _FakeAsyncClient:
    calls: ClassVar[list[dict[str, object]]] = []
    responses: ClassVar[list[_FakeResponse]] = []
    error: ClassVar[Exception | None] = None
    is_closed = False

    def __init__(self, **kwargs: object) -> None:
        self.init_kwargs = kwargs

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def get(self, path: str, **kwargs: object) -> _FakeResponse:
        _FakeAsyncClient.calls.append(
            {"method": "GET", "path": path, "init": self.init_kwargs, **kwargs}
        )
        if _FakeAsyncClient.error is not None:
            raise _FakeAsyncClient.error
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


@pytest.fixture()
def fake_http(monkeypatch: pytest.MonkeyPatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.responses = [_FakeResponse()]
    _FakeAsyncClient.error = None
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


class TestCloudClient:
    def test_strips_trailing_slash_and_sets_cloud_defaults(self, fake_http):
        async def _run() -> None:
            async with cloud_client(
                "https://api.example.com///",
                timeout=15,
                headers={"Authorization": "Bearer secret"},
            ) as client:
                await client.get("/v1/ping")

        asyncio.run(_run())
        init = fake_http.calls[0]["init"]
        assert init["base_url"] == "https://api.example.com"
        assert init["timeout"] == 15.0
        assert init["headers"] == {"Authorization": "Bearer secret"}
        assert init["trust_env"] is True
        assert init["follow_redirects"] is True


class TestRaiseForHttpError:
    def test_noop_below_400(self):
        raise_for_http_error(_FakeResponse(status_code=200), label="Demo")
        raise_for_http_error(_FakeResponse(status_code=302), label="Demo")

    def test_429_sets_rate_limited_and_retryable(self):
        with pytest.raises(EngineError) as err:
            raise_for_http_error(
                _FakeResponse(status_code=429, text="quota exceeded"),
                label="MOSS",
            )
        assert err.value.code == CODE_RATE_LIMITED
        assert err.value.retryable is True
        assert "HTTP 429" in str(err.value)
        assert "quota exceeded" in str(err.value)

    def test_429_without_reason_uses_fallback_sentence(self):
        with pytest.raises(EngineError) as err:
            raise_for_http_error(_FakeResponse(status_code=429, text=""), label="MOSS")
        assert err.value.code == CODE_RATE_LIMITED
        assert err.value.retryable is True
        assert "请稍后再试" in str(err.value)

    def test_non_429_includes_label_step_hint_and_reason(self):
        with pytest.raises(EngineError) as err:
            raise_for_http_error(
                _FakeResponse(status_code=403, text="forbidden"),
                label="MOSS",
                step="合成",
                hints={403: "密钥没有权限"},
                reason_fn=lambda r: f"detail={r.text}",
            )
        assert err.value.code == "engine_failed"
        assert err.value.retryable is False
        msg = str(err.value)
        assert "MOSS" in msg
        assert "合成" in msg
        assert "HTTP 403" in msg
        assert "密钥没有权限" in msg
        assert "detail=forbidden" in msg

    def test_default_reason_truncates_text_to_300_chars(self):
        long_text = "x" * 500
        with pytest.raises(EngineError) as err:
            raise_for_http_error(
                _FakeResponse(status_code=500, text=long_text),
                label="Demo",
            )
        assert "x" * 300 in str(err.value)
        assert "x" * 301 not in str(err.value)


class TestDownloadPreviewBytes:
    def test_downloads_absolute_url_with_empty_headers_and_empty_base_url(self, fake_http):
        fake_http.responses = [_FakeResponse(status_code=200, content=b"ID3DATA")]
        data = asyncio.run(
            download_preview_bytes(
                "https://cdn.example/sample.mp3",
                base_url="https://api.example.com",
                headers={"Authorization": "Bearer leaked"},
            )
        )
        assert data == b"ID3DATA"
        call = fake_http.calls[0]
        assert call["path"] == "https://cdn.example/sample.mp3"
        assert call["init"]["base_url"] == ""
        assert call["init"]["headers"] == {}

    def test_supports_relative_url_with_base_url(self, fake_http):
        fake_http.responses = [_FakeResponse(status_code=200, content=b"WAVDATA")]
        data = asyncio.run(
            download_preview_bytes("/preview/a.wav", base_url="https://cdn.example/")
        )
        assert data == b"WAVDATA"
        call = fake_http.calls[0]
        assert call["path"] == "/preview/a.wav"
        assert call["init"]["base_url"] == "https://cdn.example"
        assert call["init"]["headers"] == {}

    def test_rejects_blank_or_relative_without_base_url(self, fake_http):
        assert asyncio.run(download_preview_bytes("")) is None
        assert asyncio.run(download_preview_bytes("/relative.mp3")) is None
        assert fake_http.calls == []

    @pytest.mark.parametrize("status_code", [199, 301, 404, 500])
    def test_rejects_non_2xx(self, fake_http, status_code: int):
        fake_http.responses = [_FakeResponse(status_code=status_code, content=b"data")]
        assert asyncio.run(download_preview_bytes("https://cdn.example/a.mp3")) is None

    def test_rejects_empty_and_oversized_body(self, fake_http):
        fake_http.responses = [_FakeResponse(status_code=200, content=b"")]
        assert asyncio.run(download_preview_bytes("https://cdn.example/a.mp3")) is None

        fake_http.responses = [_FakeResponse(status_code=200, content=b"x" * 17)]
        assert (
            asyncio.run(
                download_preview_bytes("https://cdn.example/a.mp3", max_bytes=16)
            )
            is None
        )
        assert MAX_PREVIEW_BYTES == 8 * 1024 * 1024

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectError("boom"),
            OSError("disk/socket"),
            EngineError("bad url"),
        ],
    )
    def test_swallows_network_os_and_engine_errors(self, fake_http, exc: Exception):
        fake_http.error = exc
        assert asyncio.run(download_preview_bytes("https://cdn.example/a.mp3")) is None


class TestParseTags:
    def test_splits_string_on_commas_and_semicolons_and_deduplicates(self):
        assert parse_tags("新闻, 旁白，有声书; 故事；新闻, , ") == (
            "新闻",
            "旁白",
            "有声书",
            "故事",
        )

    def test_normalizes_iterables_and_preserves_order(self):
        assert parse_tags([" 温柔 ", "温暖", "", "温柔", None]) == ("温柔", "温暖")
        assert parse_tags(tag for tag in ("甲", "乙", "甲")) == ("甲", "乙")

    def test_ignores_non_tag_types(self):
        assert parse_tags(None) == ()
        assert parse_tags(123) == ()
        assert parse_tags({"a": 1}) == ()
        assert parse_tags(b"abc") == ()
