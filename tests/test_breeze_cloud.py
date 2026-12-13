"""BreezeTTS Cloud 插件：**照官方文档核过的那些点**，每一条都钉一个断言。

没有真实网络请求——假 httpx 客户端既能离线跑，又能断言"到底发了什么"（路径、查询串、
头部、请求体）。

这一家容易被写错的六处，正是下面钉的重点：

1. **鉴权头是 ``xi-api-key``**，不是 ``Authorization: Bearer``；
2. **``voice_id`` 在路径上、``output_format`` 在查询串上**，都不进请求体；要 24kHz 的
   WAV 必须写 profile ``wav_24000``，写裸 ``wav`` 拿到的是别的档位；
3. **情绪并进 ``instructions``**（平台没有情绪字段），且必须有指令时才补 CFG——
   没有指令发 4.0 只会让模型脱离参考音色；
4. **克隆是两步**：``clone`` 只回 ``generated_voice_id``，``save`` 才换成 ``voice_id``；
5. **英文标签是复数式**（``(laughs)``），照抄本地那份 ``(laugh)`` 会让标签失效；
6. **单请求正文上限 1000 字符**（声明在 capabilities，由核心拦截）。
"""

from __future__ import annotations

import asyncio
import json
from typing import ClassVar, Self

import httpx
import pytest

from app.engines.base import KIND_CLOUD, CloneRequest, EngineError, SynthesisRequest
from app.engines.builtin.breeze_cloud import client as bc_client
from app.engines.builtin.breeze_cloud.mapping import MARK_MAP, MARK_MAP_EN, strength_to_cfg
from app.engines.builtin.breeze_cloud.plugin import BreezeCloudEngine, mark_map_for
from app.engines.builtin.breeze_cloud.settings import BreezeCloudSettings
from app.engines.builtin.breeze_cloud.voices import parse_voice_list


def _cfg(**over: object) -> BreezeCloudSettings:
    data: dict[str, object] = {"api_key": "brz_test"}
    data.update(over)
    return BreezeCloudSettings(**data)  # type: ignore[arg-type]


def _request(text: str = "他停下脚步。", *, format: str = "", **extra: object) -> SynthesisRequest:
    return SynthesisRequest(
        text=text,
        voice_id="voc_test",
        format=format,
        extra={key: value for key, value in extra.items() if value is not None},
    )


# --------------------------------------------------------------------------- #
# 假 httpx
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(
        self,
        payload: object = None,
        *,
        status_code: int = 200,
        content: bytes = b"\x00" * 400,
        content_type: str = "audio/wav",
        headers: dict[str, str] | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.content = content
        self.text = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
        self.headers = {"content-type": content_type, **(headers or {})}

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("不是 JSON")
        return self._payload


class _FakeAsyncClient:
    """按顺序消费 ``responses``；用完后一直复用最后一个（克隆那两步各要一份）。"""

    calls: ClassVar[list[dict[str, object]]] = []
    responses: ClassVar[list[_FakeResponse]] = []
    #: 连接池会问一句"这个 client 还开着吗"；替身照实回答。
    is_closed = False

    def __init__(self, **kwargs: object) -> None:
        self.init_kwargs = kwargs

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    def _next(self) -> _FakeResponse:
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]

    async def get(self, path: str, **kwargs: object) -> _FakeResponse:
        _FakeAsyncClient.calls.append({"method": "GET", "path": path, "init": self.init_kwargs, **kwargs})
        return self._next()

    async def post(self, path: str, **kwargs: object) -> _FakeResponse:
        _FakeAsyncClient.calls.append({"method": "POST", "path": path, "init": self.init_kwargs, **kwargs})
        return self._next()


@pytest.fixture()
def fake_http(monkeypatch: pytest.MonkeyPatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.responses = [_FakeResponse()]
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #


class TestSettings:
    def test_every_field_declares_a_label(self):
        for name, field in BreezeCloudSettings.model_fields.items():
            extra = field.json_schema_extra or {}
            assert extra.get("label"), f"{name} 没有 label"

    def test_api_key_is_secret(self):
        assert BreezeCloudEngine.secret_fields() == frozenset({"api_key"})

    def test_default_host_is_official(self):
        assert _cfg().host == "https://api.breeze.blue"
        assert _cfg(base_url="https://proxy.example/").host == "https://proxy.example"

    def test_no_instruction_field(self):
        """设置页不放引导指令：指令是单次请求的表演要求，不是常驻配置。"""
        assert "instruction" not in BreezeCloudSettings.model_fields

    def test_not_configured_without_key(self):
        assert not _cfg(api_key="").configured
        assert BreezeCloudEngine().readiness(_cfg(api_key="")) == "还没填 API Key。"


# --------------------------------------------------------------------------- #
# 装配
# --------------------------------------------------------------------------- #


class TestBody:
    def test_text_and_language(self):
        body = BreezeCloudEngine().build_body(_cfg(language_code="zh"), _request())
        assert body["text"] == "他停下脚步。"
        assert body["language_code"] == "zh"

    def test_emotion_joins_instructions(self):
        body = BreezeCloudEngine().build_body(
            _cfg(), _request(instruction="轻柔地念", emotion="开心")
        )
        assert body["instructions"] == "情绪：开心。轻柔地念"

    def test_no_instruction_no_cfg(self):
        """没有指令就不发 CFG：云端默认 1.0 + 参考引导更贴近原音色。"""
        body = BreezeCloudEngine().build_body(_cfg(), _request())
        assert "instructions" not in body
        assert "voice_settings" not in body

    def test_cfg_defaults_from_config_when_instruction_present(self):
        body = BreezeCloudEngine().build_body(
            _cfg(guidance_scale=0.5), _request(instruction="轻声")
        )
        assert body["voice_settings"]["guidance_scale"] == 4.0

    def test_cfg_from_request_wins(self):
        body = BreezeCloudEngine().build_body(
            _cfg(guidance_scale=1.0), _request(instruction="轻声", guidance_scale=0.5)
        )
        assert body["voice_settings"]["guidance_scale"] == 4.0

    def test_strength_maps_to_one_through_ten(self):
        assert strength_to_cfg(0.5) == 4.0
        assert strength_to_cfg(1.0) == 8.0
        assert strength_to_cfg(0.0) == 1.0
        assert strength_to_cfg(2.0) == 10.0

    def test_speed_and_volume_stay_ratios(self):
        body = BreezeCloudEngine().build_body(
            _cfg(), _request(speed=1.1, volume=1.2, instruction="轻声")
        )
        assert body["voice_settings"]["speed"] == 1.1
        assert body["voice_settings"]["volume"] == 1.2

    def test_model_omitted_when_blank(self):
        assert "model_id" not in BreezeCloudEngine().build_body(_cfg(), _request())
        body = BreezeCloudEngine().build_body(_cfg(model_id="breeze-tts-2"), _request())
        assert body["model_id"] == "breeze-tts-2"

    def test_reference_audio_is_not_sent(self):
        body = BreezeCloudEngine().build_body(
            _cfg(), _request(reference_audio="D:/a.wav", reference_text="x")
        )
        assert "voice_ref" not in body and "reference_text" not in body


class TestMarks:
    def test_chinese_map_uses_brackets(self):
        assert MARK_MAP["笑"] == "[笑]"
        assert BreezeCloudEngine().prepare_text("他说[[笑]]。") == "他说[笑]。"

    def test_english_map_uses_third_person(self):
        """英文是 ``(laughs)``：照抄本地的 ``(laugh)`` 会让标签失效。"""
        assert MARK_MAP_EN["笑"] == "(laughs)"
        assert BreezeCloudEngine().prepare_text("He [[笑]].") == "He (laughs)."

    def test_map_picked_by_text_language(self):
        assert mark_map_for("中文正文") is MARK_MAP
        assert mark_map_for("English text") is MARK_MAP_EN

    def test_unknown_tag_is_dropped(self):
        assert BreezeCloudEngine().prepare_text("a[[嘶嘶声]]b") == "ab"


# --------------------------------------------------------------------------- #
# 能力
# --------------------------------------------------------------------------- #


class TestCapabilities:
    def test_cloud_and_key_cloning(self):
        caps = BreezeCloudEngine().capabilities()
        assert caps.kind == KIND_CLOUD
        assert caps.voice_cloning and caps.voice_listing and caps.voice_design
        # 设计完平台给出 voice_id：核心据此把凭据记成平台 id（不是描述）。
        assert caps.design_platform_id
        # 设计完平台给出 voice_id：核心据此把凭据记成平台 id（不是描述）。
        assert caps.design_platform_id and caps.voice_design
        assert not caps.reference_audio
        assert caps.max_chars == 1000

    def test_voice_id_is_required(self):
        assert BreezeCloudEngine().synthesis_spec().requires == ("voice_id",)

    def test_format_is_a_query_param_not_unsupported(self):
        """格式有真正的落点（查询串的 profile），面板要说清，而不是当成"不支持"。"""
        note = BreezeCloudEngine().unsupported()["format"]
        assert "查询参数" in note and "24kHz" in note

    def test_homepage_points_to_signup(self):
        engine = BreezeCloudEngine()
        assert engine.homepage_label == "获取 API Key"
        assert "breezeblue.ai" in engine.homepage


# --------------------------------------------------------------------------- #
# 合成
# --------------------------------------------------------------------------- #


class TestSynthesize:
    def test_path_query_and_header(self, fake_http):
        fake_http.responses = [_FakeResponse(content=b"W" * 400)]
        result = asyncio.run(
            BreezeCloudEngine().synthesize(_cfg(), _request())
        )
        call = fake_http.calls[0]
        assert call["path"] == "/v1/text-to-speech/voc_test"
        assert call["params"] == {"output_format": "wav_24000", "delivery": "sync"}
        header = call["init"]["headers"]
        assert header == {"xi-api-key": "brz_test"}
        assert result.format == "wav"

    def test_request_format_overrides_config(self, fake_http):
        fake_http.responses = [_FakeResponse(content=b"W" * 400)]
        asyncio.run(
            BreezeCloudEngine().synthesize(_cfg(output_format="wav"), _request(format="mp3"))
        )
        assert fake_http.calls[0]["params"]["output_format"] == "mp3_24000_128"

    def test_missing_key_is_refused_before_sending(self, fake_http):
        with pytest.raises(EngineError, match="API Key"):
            asyncio.run(BreezeCloudEngine().synthesize(_cfg(api_key=""), _request()))
        assert fake_http.calls == []

    def test_429_is_retryable(self, fake_http):
        fake_http.responses = [
            _FakeResponse(
                {"ok": False, "code": "GENERATION_CONCURRENCY_EXCEEDED", "detail": "slow down"},
                status_code=429,
                content_type="application/json",
                headers={"retry-after": "3"},
            )
        ]
        with pytest.raises(EngineError) as err:
            asyncio.run(BreezeCloudEngine().synthesize(_cfg(), _request()))
        assert err.value.retryable
        assert "slow down" in str(err.value)

    def test_401_reports_platform_text(self, fake_http):
        fake_http.responses = [
            _FakeResponse(
                {"ok": False, "code": "UNAUTHORIZED", "detail": "invalid key"},
                status_code=401,
                content_type="application/json",
            )
        ]
        with pytest.raises(EngineError, match="invalid key"):
            asyncio.run(BreezeCloudEngine().synthesize(_cfg(), _request()))

    def test_unsupported_container_is_refused_locally(self, fake_http):
        with pytest.raises(EngineError, match="不支持输出格式"):
            asyncio.run(
                BreezeCloudEngine().synthesize(_cfg(), _request(format="ogg"))
            )
        assert fake_http.calls == []


# --------------------------------------------------------------------------- #
# 音色
# --------------------------------------------------------------------------- #


class TestVoices:
    def test_parse_platform_fields(self):
        items = parse_voice_list(
            {
                "voices": [
                    {
                        "voice_id": "voc_1",
                        "name": "晓岚",
                        "voice_type": "default",
                        "origin": "cloned",
                        "primary_category_code": "roleplay",
                        "language_code": "zh",
                        "gender": "female",
                        "age": "middle_aged",
                        "tone": ["warm"],
                        "tags": ["旁白"],
                        "description": "沉稳",
                    }
                ]
            }
        )
        assert items[0].id == "voc_1"
        # 分类取平台回填的 primary_category_code；origin 只是制作方式，不参与归类。
        assert items[0].category == "角色扮演"
        # 引擎保存目录就是平台本身：分类直接落在它下面，不再套一层。
        assert items[0].archive_path == ("角色扮演",)
        assert items[0].age == "middle"
        assert items[0].gender == "female"
        assert items[0].language == "zh"
        # tone 是平台枚举码，译成中文；tags 是用户自由文本，原样留。
        # 平台的 origin（克隆/设计）是它的制作方式，不是音色特征，不写成标签。
        assert items[0].tags == ("温暖", "旁白")

    def test_next_token_is_reported(self, fake_http, monkeypatch):
        monkeypatch.setattr(bc_client, "PAGE_LIMIT", 1)
        fake_http.responses = [
            _FakeResponse(
                {
                    "voices": [{"voice_id": "voc_1", "name": "甲"}],
                    "has_more": True,
                    "next_page_token": "t2",
                    "total": 300,
                },
                content_type="application/json",
            )
        ]
        voices = asyncio.run(BreezeCloudEngine().list_voices(_cfg()))
        assert voices.next_token == "t2"
        assert voices.total == 300
        assert "下次自动从这里继续" in voices.cost_note

    def test_filters_and_token_reach_the_query(self, fake_http):
        fake_http.responses = [
            _FakeResponse({"voices": [], "has_more": False}, content_type="application/json")
        ]
        asyncio.run(
            BreezeCloudEngine().list_voices(
                _cfg(voice_language="zh", voice_category="narration"), token="t1"
            )
        )
        assert fake_http.calls[0]["params"] == {
            "page_size": "100",
            "next_page_token": "t1",
            "language_code": "zh",
            "primary_category_code": "narration",
        }

    def test_the_filter_does_not_fake_a_category_tag(self, fake_http):
        """分类是每条音色自带的字段：筛选条件不该再往标签里补一个。"""
        fake_http.responses = [
            _FakeResponse(
                {"voices": [{"voice_id": "voc_1", "name": "甲", "tone": ["warm"]}], "has_more": False},
                content_type="application/json",
            )
        ]
        voices = asyncio.run(
            BreezeCloudEngine().list_voices(_cfg(voice_category="narration"))
        )
        assert voices.items[0].tags == ("温暖",)

    def test_no_category_means_no_tag(self, fake_http):
        """筛选留空时不能把「全部」当成标签写进每条音色。"""
        fake_http.responses = [
            _FakeResponse(
                {"voices": [{"voice_id": "voc_1", "name": "甲"}], "has_more": False},
                content_type="application/json",
            )
        ]
        voices = asyncio.run(BreezeCloudEngine().list_voices(_cfg()))
        assert voices.items[0].tags == ()

    def test_archiving_follows_the_platform_category_not_the_language(self):
        """目录按平台官方分类分；语言只进音色自己那一格，方言不重复写进标签。"""
        items = parse_voice_list(
            {
                "voices": [
                    {
                        "voice_id": "voc_zh",
                        "name": "甲",
                        "voice_type": "default",
                        "language_code": "zh",
                        "primary_category_code": "narration",
                    },
                    {
                        "voice_id": "voc_es",
                        "name": "乙",
                        "voice_type": "default",
                        "language_code": "es",
                        "primary_category_code": "learning",
                    },
                    {
                        "voice_id": "voc_dialect",
                        "name": "丙",
                        "voice_type": "default",
                        "language_code": "zh",
                        "accent": "mandarin_northeastern",
                        "primary_category_code": "narration",
                    },
                    {
                        "voice_id": "voc_clone",
                        "name": "丁",
                        "voice_type": "personal",
                        "origin": "cloned",
                        "language_code": "zh",
                        "primary_category_code": "gaming",
                    },
                    {
                        "voice_id": "voc_design",
                        "name": "戊",
                        "voice_type": "personal",
                        "origin": "designed",
                        "language_code": "en",
                        "primary_category_code": "roleplay",
                    },
                ]
            }
        )
        by_id = {item.id: item for item in items}
        # 同分类的音色无论什么语言，都进同一个分类目录。
        assert by_id["voc_zh"].archive_path == ("旁白叙事",)
        assert by_id["voc_es"].archive_path == ("教学",)
        # 克隆仍是平台音色：平台给分类就与拉回来的同组。
        assert by_id["voc_clone"].archive_path == ("游戏",)
        # 平台自己"设计"出来的公开音色也带 voice_id，合成照 id 走——它与平台预置音色
        # 一个道理，按分类落，不单算一类（真正靠描述生成的那类见下面的用例）。
        assert by_id["voc_design"].archive_path == ("角色扮演",)
        # 方言写进语言格（方言名，不是「中文」），标签不再重复写它。
        assert by_id["voc_dialect"].language == "cmn-db"
        assert by_id["voc_dialect"].tags == ()

    def test_preview_url_is_parsed(self):
        items = parse_voice_list(
            {"voices": [{"voice_id": "v", "name": "x", "preview_url": "https://cdn.example/a.mp3"}]}
        )
        assert items[0].preview_url == "https://cdn.example/a.mp3"

    def test_download_does_not_send_the_api_key(self, fake_http):
        """试听在平台的对象存储上：绝不能把 xi-api-key 发给第三方域名。"""
        fake_http.responses = [_FakeResponse(content=b"ID3" + b"\x00" * 64)]
        data = asyncio.run(
            BreezeCloudEngine().download_sample(_cfg(), "https://cdn.example/a.mp3")
        )
        assert data
        call = fake_http.calls[0]
        assert call["path"] == "https://cdn.example/a.mp3"
        assert call["init"]["headers"] == {}

    def test_download_rejects_oversized(self, fake_http, monkeypatch):
        monkeypatch.setattr(bc_client, "MAX_PREVIEW_BYTES", 8)
        fake_http.responses = [_FakeResponse(content=b"x" * 64)]
        assert asyncio.run(
            BreezeCloudEngine().download_sample(_cfg(), "https://cdn.example/a.mp3")
        ) is None

    def test_pagination_follows_the_token(self, fake_http):
        """平台按游标翻页：跟上 ``next_page_token``，首页不带 ``page``。"""
        fake_http.responses = [
            _FakeResponse(
                {
                    "voices": [{"voice_id": "voc_1", "name": "甲"}],
                    "has_more": True,
                    "next_page_token": "t2",
                    "total": 2,
                },
                content_type="application/json",
            ),
            _FakeResponse(
                {"voices": [{"voice_id": "voc_2", "name": "乙"}], "has_more": False, "total": 2},
                content_type="application/json",
            ),
        ]
        voices = asyncio.run(BreezeCloudEngine().list_voices(_cfg()))
        assert [item.id for item in voices.items] == ["voc_1", "voc_2"]
        assert fake_http.calls[1]["params"] == {"page_size": "100", "next_page_token": "t2"}
        assert voices.next_token == "" and voices.cost_note == ""

    def test_truncation_keeps_the_cursor(self, fake_http, monkeypatch):
        """到了上限仍有余量：清单照给，游标留着，下次接着拉。"""
        monkeypatch.setattr(bc_client, "MAX_VOICES", 1)
        monkeypatch.setattr(bc_client, "PAGE_LIMIT", 1)
        fake_http.responses = [
            _FakeResponse(
                {
                    "voices": [{"voice_id": "voc_1", "name": "甲"}],
                    "has_more": True,
                    "next_page_token": "t2",
                    "total": 900,
                },
                content_type="application/json",
            )
        ]
        voices = asyncio.run(BreezeCloudEngine().list_voices(_cfg()))
        assert len(voices.items) == 1
        assert voices.next_token == "t2"
        assert "下次自动从这里继续" in voices.cost_note

    def test_unknown_tone_code_kept_as_is(self):
        items = parse_voice_list(
            {"voices": [{"voice_id": "v", "name": "x", "tone": ["warm", "brand_new"]}]}
        )
        assert items[0].tags == ("温暖", "brand_new")

    def test_missing_key_says_why(self):
        voices = asyncio.run(BreezeCloudEngine().list_voices(_cfg(api_key="")))
        assert voices.items == () and "API Key" in voices.why


class TestClone:
    def test_two_step_clone(self, fake_http, tmp_path):
        sample = tmp_path / "样本.wav"
        sample.write_bytes(b"RIFF" + b"\x00" * 4096)
        fake_http.responses = [
            _FakeResponse({"generated_voice_id": "gvi_1"}, content_type="application/json"),
            _FakeResponse({"voice_id": "voc_new"}, content_type="application/json"),
        ]
        meta = asyncio.run(
            BreezeCloudEngine().clone_voice(
                _cfg(language_code="zh"),
                CloneRequest(name="旁白", audio_path=str(sample)),
            )
        )
        assert meta.id == "voc_new"
        assert fake_http.calls[0]["path"] == "/v1/voice-previews/clone"
        assert fake_http.calls[0]["data"] == [
            ("name", "旁白"),
            ("reference_language_code", "zh"),
        ]
        assert fake_http.calls[1]["path"] == "/v1/voice-previews/gvi_1/save"
        assert fake_http.calls[1]["json"] == {"voice_name": "旁白", "language_code": "zh"}

    def test_oversized_sample_is_refused_before_upload(self, fake_http, tmp_path, monkeypatch):
        monkeypatch.setattr(bc_client, "MAX_SAMPLE_BYTES", 128)
        sample = tmp_path / "big.wav"
        sample.write_bytes(b"RIFF" + b"\x00" * 4096)
        with pytest.raises(EngineError, match="5 MB"):
            asyncio.run(
                BreezeCloudEngine().clone_voice(
                    _cfg(), CloneRequest(name="x", audio_path=str(sample))
                )
            )
        assert fake_http.calls == []

    def test_design_goes_through_preview_then_save(self, fake_http):
        fake_http.responses = [
            _FakeResponse(
                {"previews": [{"generated_voice_id": "gvi_d1"}]},
                content_type="application/json",
            ),
            _FakeResponse({"voice_id": "voc_design"}, content_type="application/json"),
        ]
        meta = asyncio.run(
            BreezeCloudEngine().clone_voice(
                _cfg(language_code="zh"),
                CloneRequest(
                    name="旁白",
                    design_prompt="中年男声，低沉、语速慢、吐字清晰",
                    preview_text="这是预览。",
                ),
            )
        )
        assert meta.id == "voc_design" and meta.tags == ("设计",)
        design = fake_http.calls[0]
        assert design["path"] == "/v1/voice-previews/design"
        assert design["params"] == {"output_format": "mp3"}
        assert design["json"]["voice_description"].startswith("中年男声")
        assert design["json"]["preview_count"] == 1
        assert design["json"]["text"] == "这是预览。"
        assert design["json"]["language_code"] == "zh"
        assert design["json"]["guidance_scale"] == 4.0
        assert fake_http.calls[1]["path"] == "/v1/voice-previews/gvi_d1/save"
        assert fake_http.calls[1]["json"]["voice_name"] == "旁白"
        assert fake_http.calls[1]["json"]["language_code"] == "zh"
        assert fake_http.calls[1]["json"]["tags"] == ["设计"]

    def test_design_without_preview_text_lets_platform_write_it(self, fake_http):
        fake_http.responses = [
            _FakeResponse(
                {"previews": [{"generated_voice_id": "gvi_d2"}]},
                content_type="application/json",
            ),
            _FakeResponse({"voice_id": "voc_d2"}, content_type="application/json"),
        ]
        asyncio.run(
            BreezeCloudEngine().clone_voice(
                _cfg(), CloneRequest(name="x", design_prompt="温柔女声，气息轻")
            )
        )
        assert "text" not in fake_http.calls[0]["json"]
        # 配置里语言留空 → 按描述里的中文判 zh（平台不会替你猜）。
        assert fake_http.calls[0]["json"]["language_code"] == "zh"

    def test_short_design_is_refused_locally(self, fake_http):
        with pytest.raises(EngineError, match="至少 3 个字"):
            asyncio.run(
                BreezeCloudEngine().clone_voice(
                    _cfg(), CloneRequest(name="x", design_prompt="男")
                )
            )
        assert fake_http.calls == []

    def test_too_long_design_is_refused_locally(self, fake_http):
        with pytest.raises(EngineError, match="上限 500 字"):
            asyncio.run(
                BreezeCloudEngine().clone_voice(
                    _cfg(), CloneRequest(name="x", design_prompt="低" * 501)
                )
            )
        assert fake_http.calls == []

    def test_voice_id_cannot_be_chosen(self, fake_http):
        with pytest.raises(EngineError, match="不能指定"):
            asyncio.run(
                BreezeCloudEngine().clone_voice(
                    _cfg(), CloneRequest(name="x", voice_id="mine", design_prompt="低沉男声")
                )
            )


class TestPreviewSyncToHubDB:
    """BreezeTTS Cloud 拉清单下载试听后立即写入 hub.db，且二次刷新保留本地样例。"""

    def test_refresh_downloads_preview_and_syncs_into_hub_db(
        self, fake_http, service, tmp_path, monkeypatch
    ):
        from conftest import make_wav

        from app.usecase.engines import refresh_voices, save_engine_settings

        wav_path = tmp_path / "preview.wav"
        make_wav(wav_path, seconds=0.6)
        wav_bytes = wav_path.read_bytes()

        fake_http.responses = [
            _FakeResponse(
                {
                    "voices": [
                        {
                            "voice_id": "voc_p1",
                            "name": "晓岚",
                            "primary_category_code": "narration",
                            "preview_url": "https://cdn.example/voc_p1.wav",
                        }
                    ],
                    "has_more": False,
                    "total": 1,
                },
                content_type="application/json",
            ),
            _FakeResponse(content=wav_bytes, content_type="audio/wav"),
        ]
        save_engine_settings(
            "breeze_cloud", {"api_key": "brz_test", "download_preview": True}
        )

        result = asyncio.run(refresh_voices(service, "breeze_cloud"))
        assert result["ok"] is True
        assert result["previews"] == 1

        # 立即落入 hub.db（list_voices 零读盘即可见 folder / main_sample / sample_count）
        listed = service.list_voices(source="breeze_cloud")
        assert len(listed) == 1
        assert listed[0].folder
        assert listed[0].sample_count == 1
        assert listed[0].main_sample.endswith(".wav")

        detail = service._db.get_voice("breeze_cloud:voc_p1", with_samples=True)
        assert detail is not None
        assert len(detail.samples) == 1
        assert detail.samples[0].duration == pytest.approx(0.6, abs=0.05)

        # 二次刷新仅更新元数据，保留已同步的 folder / samples 且不重复下载
        fake_http.responses = [
            _FakeResponse(
                {
                    "voices": [
                        {
                            "voice_id": "voc_p1",
                            "name": "晓岚二版",
                            "primary_category_code": "narration",
                            "preview_url": "https://cdn.example/voc_p1.wav",
                        }
                    ],
                    "has_more": False,
                    "total": 1,
                },
                content_type="application/json",
            ),
        ]
        again = asyncio.run(refresh_voices(service, "breeze_cloud", restart=True))
        assert again["ok"] is True
        assert again["previews"] == 0
        after = service._db.get_voice("breeze_cloud:voc_p1", with_samples=True)
        assert after is not None
        assert after.display == "晓岚二版"
        assert after.folder == detail.folder
        assert [s.file for s in after.samples] == [detail.samples[0].file]
