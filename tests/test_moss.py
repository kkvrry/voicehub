"""MOSS 2.0 云端语音合成插件单元测试（使用 httpx.MockTransport，离线可跑）。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.domain import placement
from app.domain.models import LANGUAGE_CHOICES
from app.domain.request_spec import SPEC_FIELDS
from app.engines.base import (
    CODE_RATE_LIMITED,
    KIND_CLOUD,
    CloneRequest,
    EngineError,
    SynthesisRequest,
)
from app.engines.builtin.moss import MossEngine
from app.engines.builtin.moss import client as moss_client
from app.engines.builtin.moss.mapping import to_moss_language
from app.engines.builtin.moss.settings import (
    DEFAULT_DESIGN_MODEL,
    DEFAULT_HOST,
    DEFAULT_MODEL,
    MossSettings,
)
from app.engines.builtin.moss.voices import parse_voice_list
from app.engines.registry import list_engines


def _cfg(**overrides: Any) -> MossSettings:
    data: dict[str, Any] = {"api_key": "moss_test_key"}
    data.update(overrides)
    return MossSettings(**data)


def _req(text: str = "欢迎来到有声书工作台。", *, format: str = "", **extra: Any) -> SynthesisRequest:
    return SynthesisRequest(
        text=text,
        voice_id="moss_voice_1",
        format=format,
        extra={k: v for k, v in extra.items() if v is not None},
    )


def _install_mock_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    """用 httpx.MockTransport 替换 cloud_http.cloud_client，记录所有发出请求。"""
    recorded: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda req: (recorded.append(req), handler(req))[1])

    @asynccontextmanager
    async def _fake_cloud_client(
        base_url: str,
        *,
        timeout: float,
        headers: Any = None,
        follow_redirects: bool = True,
        **extra: Any,
    ):
        del extra
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/") if base_url else "",
            headers=dict(headers or {}),
            timeout=float(timeout),
            follow_redirects=follow_redirects,
            transport=transport,
        ) as ac:
            yield ac

    monkeypatch.setattr("app.engines.cloud_http.cloud_client", _fake_cloud_client)
    monkeypatch.setattr("app.engines.builtin.moss.client.cloud_client", _fake_cloud_client)
    return recorded


# --------------------------------------------------------------------------- #
# 1. 身份、发现、能力、配置与契约完备性
# --------------------------------------------------------------------------- #


def test_discovery_and_identity() -> None:
    engines = list_engines()
    assert "moss" in engines
    engine = engines["moss"]
    assert isinstance(engine, MossEngine)
    assert engine.key == "moss"
    assert engine.label == "MOSS"
    assert engine.homepage == "https://platform.moss.cn"
    assert engine.homepage_label == "获取 API Key"
    assert "MOSS 2.0" in engine.intro
    assert "<svg" in engine.icon_svg()


def test_capabilities_and_spec_completeness() -> None:
    engine = MossEngine()
    caps = engine.capabilities()
    assert caps.kind == KIND_CLOUD
    assert caps.voice_listing is True
    assert caps.voice_paging is True
    assert caps.preview_sample is True
    assert caps.voice_cloning is True
    assert caps.voice_design is True
    assert caps.design_platform_id is True
    assert caps.reference_audio is False
    assert caps.instruction_control is False
    assert caps.emotion_control is False
    assert caps.max_concurrency == 4

    valid_lang_codes = {code for code, _ in LANGUAGE_CHOICES}
    assert caps.languages
    assert set(caps.languages).issubset(valid_lang_codes)

    spec = engine.synthesis_spec()
    assert spec.requires == ("voice_id",)
    assert spec.formats == ("mp3", "wav", "flac", "aac", "opus", "pcm")

    mapped_keys = {p.source for p in engine.mapping().params}
    dynamic_keys = set(engine.dynamic_mappings())
    unsupported_keys = set(engine.unsupported())
    spec_keys = {f.key for f in SPEC_FIELDS}
    assert spec_keys.issubset(mapped_keys | dynamic_keys | unsupported_keys)
    assert "expected_duration_sec" in engine.accepted_extra_keys()


def test_settings_readiness_pull_fields_and_pull_key() -> None:
    engine = MossEngine()
    empty = MossSettings()
    assert empty.host == DEFAULT_HOST
    assert empty.model == DEFAULT_MODEL
    assert empty.design_model == DEFAULT_DESIGN_MODEL
    assert empty.audio_format == "mp3"
    assert empty.concurrency == 4
    assert empty.rpm == 70
    assert empty.timeout == 120.0
    assert "api_key" in engine.secret_fields()
    assert engine.readiness(empty) != ""
    assert engine.readiness(_cfg()) == ""

    pull_fields = engine.voice_pull_fields()
    assert "download_preview" in pull_fields
    assert set(pull_fields) == {
        "voice_scope",
        "voice_language",
        "voice_scene",
        "voice_style",
        "voice_gender",
        "voice_keyword",
        "download_preview",
    }

    key_a = engine.voice_pull_key(_cfg(voice_scope="public", voice_scene="audiobook"))
    key_b = engine.voice_pull_key(_cfg(voice_scope="public", voice_scene="game"))
    key_c = engine.voice_pull_key(_cfg(voice_scope="private", voice_keyword="旁白"))
    assert key_a != key_b
    assert key_a != key_c
    assert MossSettings(host="https://proxy.example.com/").host == "https://proxy.example.com"
    assert MossSettings(host="").host == DEFAULT_HOST


# --------------------------------------------------------------------------- #
# 2. 参数映射、语种换算、Flash 专属参数守卫与语气词停顿翻译
# --------------------------------------------------------------------------- #


def test_language_transform_and_build_body() -> None:
    assert to_moss_language("zh") == "Chinese"
    assert to_moss_language("zh-CN") == "Chinese"
    assert to_moss_language("en-US") == "English"
    assert to_moss_language("pt") == "Portuguese (Portugal)"
    assert to_moss_language("es") == "Spanish (Spain)"
    assert to_moss_language("tl") == "Filipino"
    assert to_moss_language("fil") == "Filipino"
    assert to_moss_language("be") == "Belarusian"
    assert to_moss_language("French") == "French"
    assert to_moss_language("unknown_lang") is None

    engine = MossEngine()
    body, notes = engine.build_body(_cfg(), _req(language="zh", format="wav"))
    assert body == {
        "model": DEFAULT_MODEL,
        "input": "欢迎来到有声书工作台。",
        "voice_id": "moss_voice_1",
        "language": "Chinese",
        "response_format": "wav",
        "delivery_method": "audio",
    }
    assert notes == ()

    # 未收录语种被 drop_unmapped 剔除并写入 notes
    body_unmapped, notes_unmapped = engine.build_body(_cfg(), _req(language="xx-invalid"))
    assert "language" not in body_unmapped
    assert body_unmapped["response_format"] == "mp3"
    assert any("xx-invalid" in n for n in notes_unmapped)


def test_expected_duration_sec_flash_only_guard() -> None:
    engine = MossEngine()

    # Flash 模型接受正数 expected_duration_sec
    flash_cfg = _cfg(model="moss-tts-2.0-flash-preview")
    body, notes = engine.build_body(flash_cfg, _req(expected_duration_sec=3.5))
    assert body["expected_duration_sec"] == 3.5
    assert notes == ()

    # Pro 模型忽略并提示
    pro_cfg = _cfg(model="moss-tts-2.0-pro-preview")
    body_pro, notes_pro = engine.build_body(pro_cfg, _req(expected_duration_sec=3.5))
    assert "expected_duration_sec" not in body_pro
    assert any("expected_duration_sec" in n for n in notes_pro)

    # 非正数直接发前报错
    with pytest.raises(EngineError, match="大于 0"):
        engine.build_body(flash_cfg, _req(expected_duration_sec=0))


def test_pause_mark_translation() -> None:
    engine = MossEngine()
    assert engine.mark_map() == {"停顿": "[pause {sec}s]"}
    assert engine.prepare_text("你好[[停顿:1.0]]世界") == "你好[pause 1.0s]世界"
    assert engine.prepare_text("你好[[停顿]]世界") == "你好[pause 0.5s]世界"
    assert engine.prepare_text("短[[停顿:0.02]]长[[停顿:25]]") == "短[pause 0.1s]长[pause 10.0s]"
    assert engine.prepare_text("别名[[pause:2.25]]笑声[[笑]]结束") == "别名[pause 2.25s]笑声结束"


# --------------------------------------------------------------------------- #
# 3. 语音合成 HTTP 请求与错误翻译
# --------------------------------------------------------------------------- #


def test_synthesize_request_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    audio_payload = b"ID3" + b"\x00" * 512

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/audio/speech"
        assert request.headers["authorization"] == "Bearer moss_test_key"
        data = json.loads(request.content.decode("utf-8"))
        assert data["model"] == "moss-tts-2.0-flash-preview"
        assert data["input"] == "测试合成"
        assert data["voice_id"] == "moss_voice_1"
        assert data["language"] == "Chinese"
        assert data["expected_duration_sec"] == 2.5
        assert data["delivery_method"] == "audio"
        return httpx.Response(200, content=audio_payload, headers={"content-type": "audio/mpeg"})

    recorded = _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    res = asyncio.run(
        engine.synthesize(
            _cfg(model="moss-tts-2.0-flash-preview"),
            _req("测试合成", language="zh", expected_duration_sec=2.5),
        )
    )
    assert len(recorded) == 1
    assert res.audio == audio_payload
    assert res.format == "mp3"


@pytest.mark.parametrize(
    ("status", "err_code", "expected_code", "expected_retryable"),
    [
        (401, "authentication_error", "engine_failed", False),
        (402, "insufficient_credits", "engine_failed", False),
        (403, "permission_error", "engine_failed", False),
        (404, "voice_not_found", "engine_failed", False),
        (429, "rate_limit_exceeded", CODE_RATE_LIMITED, True),
        (500, "internal", "engine_failed", False),
    ],
)
def test_synthesize_error_translation(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    err_code: str,
    expected_code: str,
    expected_retryable: bool,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={"error": {"message": f"mock {err_code}", "type": "api_error", "code": err_code}},
        )

    _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    with pytest.raises(EngineError) as exc_info:
        asyncio.run(engine.synthesize(_cfg(), _req()))
    err = exc_info.value
    assert err.code == expected_code
    assert err.retryable is expected_retryable
    assert "MOSS" in err.reason
    assert f"HTTP {status}" in err.reason


# --------------------------------------------------------------------------- #
# 4. 音色清单解析、筛选、游标分页、归档分类与方言映射
# --------------------------------------------------------------------------- #


def test_parse_voice_list_public_private_dialects_and_fallback() -> None:
    public_payload = {
        "object": "list",
        "data": [
            {
                "id": "v_pub_1",
                "name": "粤语主播",
                "description": "温暖女声",
                "language": "zh-CN",
                "accent": "cantonese",
                "gender": "female",
                "age_range": "adult",
                "voice_tags": [
                    {"taxonomy_key": "scene", "tag_key": "audiobook", "label_zh": "有声书"},
                    {"taxonomy_key": "style", "tag_key": "warm", "label_zh": "温暖"},
                ],
                "display_assets": {
                    "preview_audio_url": "https://cdn.moss.cn/signed/v_pub_1.mp3?sig=1"
                },
                "preview_audio_url": "https://cdn.moss.cn/fallback.mp3",
            },
            {
                "id": "v_pub_2",
                "name": "老北京评书",
                "characteristics": {
                    "language": "zh-CN",
                    "accent": "beijing",
                    "gender": "male",
                    "age_range": "elder",
                    "tone": "magnetic",
                },
                "voice_tags": [{"taxonomy_key": "scene", "tag_key": "narration"}],
                "audio_sample_url": "https://cdn.moss.cn/v_pub_2.mp3",
            },
            {
                "id": "v_pub_3",
                "name": "四川少女",
                "language": "zh-CN",
                "accent": "sichuan",
                "gender": "neutral",
                "age_range": "juvenile",
            },
            {
                "id": "v_pub_4",
                "name": "温柔青年女声",
                "description": "一位来自东北话地区的温柔青年女性声音。",
            },
        ],
    }

    voices = parse_voice_list(public_payload, private=False)
    assert len(voices) == 4

    v1, v2, v3, v4 = voices
    assert v1.category == "有声书"
    assert v1.archive_path == placement.platform_groups("有声书")
    assert v1.language == "yue"
    assert v1.gender == "female"
    assert v1.age == "young"
    assert "温暖" in v1.tags
    assert v1.preview_url == "https://cdn.moss.cn/signed/v_pub_1.mp3?sig=1"

    assert v2.category == "旁白解说"
    assert v2.archive_path == ("旁白解说",)
    assert v2.language == "cmn-bj"
    assert v2.gender == "male"
    assert v2.age == "senior"
    assert "磁性" in v2.tags
    assert v2.preview_url == "https://cdn.moss.cn/v_pub_2.mp3"

    assert v3.category == placement.UNCATEGORIZED
    assert v3.archive_path == (placement.UNCATEGORIZED,)
    assert v3.language == "cmn-cd"
    assert v3.gender == "other"
    assert v3.age == "teen"

    # 无结构化字段时回落到 traits.read_traits
    assert v4.gender == "female"
    assert v4.age == "young"
    assert v4.language == "cmn-db"

    private_payload = {
        "object": "list",
        "data": [{"id": "v_priv_1", "name": "我的旁白", "visibility": "private"}],
    }
    priv_voices = parse_voice_list(private_payload, private=True)
    assert len(priv_voices) == 1
    assert priv_voices[0].category == placement.CLONE_DIR
    assert priv_voices[0].archive_path == placement.clone_groups()


def test_fetch_voices_public_filters_paging_and_cursor_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path == "/v1/audio/voices/public"
        assert request.url.params["language"] == "zh-CN"
        assert request.url.params["scene_tags"] == "audiobook"
        assert request.url.params["style_tags"] == "warm"
        assert request.url.params["gender"] == "female"
        assert request.url.params["keyword"] == "旁白"
        after = request.url.params.get("after", "")
        if after == "stale_cursor":
            return httpx.Response(
                400,
                json={"error": {"message": "invalid cursor", "code": "cursor_invalid"}},
            )
        if not after:
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "v_old", "name": "旧条目"},
                        {"id": "v_0", "name": "锚点条目"},
                        {
                            "id": "v_1",
                            "name": "女旁白",
                            "voice_tags": [{"taxonomy_key": "scene", "tag_key": "audiobook"}],
                        },
                    ],
                    "has_more": True,
                    "next_cursor": "fresh_c2",
                },
            )
        assert after == "fresh_c2"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"id": "v_2", "name": "续接条目"}],
                "has_more": False,
                "next_cursor": "",
            },
        )

    _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    cfg = _cfg(
        voice_scope="public",
        voice_language="zh-CN",
        voice_scene="audiobook",
        voice_style="warm",
        voice_gender="female",
        voice_keyword="旁白",
    )
    res = asyncio.run(engine.list_voices(cfg, token="stale_cursor@v_0"))
    assert calls == 3
    assert [v.id for v in res.items] == ["v_1", "v_2"]
    assert res.next_token == ""

    res_no_anchor = asyncio.run(engine.list_voices(cfg, token="stale_cursor"))
    assert not res_no_anchor.items
    assert "过期" in res_no_anchor.why


def test_fetch_voices_scope_all_private_then_public(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/audio/voices/private":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"id": "priv_1", "name": "私有音色"}],
                    "has_more": False,
                    "next_cursor": "",
                },
            )
        if request.url.path == "/v1/audio/voices/public":
            after = request.url.params.get("after", "")
            if not after:
                return httpx.Response(
                    200,
                    json={
                        "object": "list",
                        "data": [{"id": "pub_1", "name": "公开1"}],
                        "has_more": True,
                        "next_cursor": "cur_pub_2",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"id": "pub_2", "name": "公开2"}],
                    "has_more": False,
                    "next_cursor": "",
                },
            )
        raise AssertionError(f"unexpected path: {request.url.path}")

    _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    res = asyncio.run(engine.list_voices(_cfg(voice_scope="all")))
    assert [v.id for v in res.items] == ["priv_1", "pub_1", "pub_2"]
    assert res.items[0].archive_path == ("我的克隆",)
    assert res.items[1].archive_path == ("未分类",)
    assert res.next_token == ""


# --------------------------------------------------------------------------- #
# 5. 试听下载（绝不携带 Authorization 头）
# --------------------------------------------------------------------------- #


def test_download_sample_strips_auth_header(monkeypatch: pytest.MonkeyPatch) -> None:
    sample_bytes = b"RIFF" + b"\x00" * 300

    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in {k.lower() for k in request.headers}
        if str(request.url).endswith("ok.wav"):
            return httpx.Response(200, content=sample_bytes)
        return httpx.Response(403, text="expired")

    _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    ok = asyncio.run(engine.download_sample(_cfg(), "https://oss.moss.cn/signed/ok.wav"))
    assert ok == sample_bytes

    fail = asyncio.run(engine.download_sample(_cfg(), "https://oss.moss.cn/signed/expired.wav"))
    assert fail is None


# --------------------------------------------------------------------------- #
# 6. 音色克隆与音色设计
# --------------------------------------------------------------------------- #


def test_clone_voice_multipart_and_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 1024)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/audio/voices"
        assert request.headers["authorization"] == "Bearer moss_test_key"
        assert "multipart/form-data" in request.headers["content-type"]
        body_text = request.content.decode("utf-8", errors="ignore")
        assert 'name="audio_sample"' in body_text
        assert "sample.wav" in body_text
        assert "我的声音" in body_text
        return httpx.Response(
            200,
            json={"id": "moss_cloned_9", "object": "audio.voice", "name": "我的声音"},
        )

    _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    meta = asyncio.run(
        engine.clone_voice(
            _cfg(),
            CloneRequest(name="我的声音", audio_path=str(wav), transcript="试听文本"),
        )
    )
    assert meta.id == "moss_cloned_9"
    assert meta.name == "我的声音"
    assert meta.archive_path == placement.clone_groups()

    # 不支持的扩展名
    ogg = tmp_path / "bad.ogg"
    ogg.write_bytes(b"OggS" + b"\x00" * 100)
    with pytest.raises(EngineError, match="不受支持"):
        asyncio.run(engine.clone_voice(_cfg(), CloneRequest(name="x", audio_path=str(ogg))))

    # 超过 10 MB 守卫
    big = tmp_path / "big.mp3"
    big.write_bytes(b"\x00" * (moss_client.MAX_SAMPLE_BYTES + 1))
    with pytest.raises(EngineError, match="10 MB"):
        asyncio.run(engine.clone_voice(_cfg(), CloneRequest(name="x", audio_path=str(big))))

    # 自定义 voice_id 拒绝
    with pytest.raises(EngineError, match="留空"):
        asyncio.run(
            engine.clone_voice(_cfg(), CloneRequest(name="x", voice_id="custom", audio_path=str(wav)))
        )


def test_design_voice_creates_reusable_platform_id(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/audio/voice/generations"
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["model"] == "moss-voice-design-2.0"
        assert payload["instruction"] == "沉稳磁性的中年男声，语速偏慢。"
        assert payload["input"] == "夜深了，雨声渐歇。"
        assert payload["response_format"] == "mp3"
        assert payload["delivery_method"] == "url"
        assert payload["create_voice"] is True
        return httpx.Response(
            200,
            json={
                "id": "gen_1",
                "object": "audio.voice_generation",
                "status": "SUCCESS",
                "url": "https://oss.moss.cn/design/preview.mp3",
                "voice_id": "moss_designed_42",
            },
        )

    _install_mock_transport(monkeypatch, handler)
    engine = MossEngine()
    meta = asyncio.run(
        engine.clone_voice(
            _cfg(),
            CloneRequest(
                name="深夜旁白",
                design_prompt="沉稳磁性的中年男声，语速偏慢。",
                preview_text="夜深了，雨声渐歇。",
            ),
        )
    )
    assert meta.id == "moss_designed_42"
    assert meta.name == "深夜旁白"
    assert meta.preview_url == "https://oss.moss.cn/design/preview.mp3"
    assert meta.archive_path == placement.platform_groups("")
