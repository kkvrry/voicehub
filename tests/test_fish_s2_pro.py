"""本机 Fish Audio S2 Pro 插件：参数映射、标签翻译、边界守卫与 audio.cpp 联调契约。

离线单测：使用假 httpx 客户端断言发出的请求路径、请求体、默认值、越界拦截与错误处理。
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from typing import ClassVar, Self

import httpx
import pytest

from app.domain.request_spec import SPEC_FIELDS
from app.engines.base import KIND_LOCAL, EngineError, SynthesisRequest
from app.engines.builtin.fish_s2_pro.mapping import MAPPING, emotion_tag
from app.engines.builtin.fish_s2_pro.plugin import FishS2ProEngine, resolve_seed
from app.engines.builtin.fish_s2_pro.settings import FishS2ProSettings
from app.engines.registry import list_engines
from app.producers.builtin.audiocpp.runtime import FAMILY_ALIASES


def _cfg(**over: object) -> FishS2ProSettings:
    data: dict[str, object] = {"base_url": "http://127.0.0.1:18101"}
    data.update(over)
    return FishS2ProSettings(**data)  # type: ignore[arg-type]


def _wav(size: int = 4096) -> bytes:
    head = b"RIFF" + (size - 8).to_bytes(4, "little") + b"WAVE"
    return head + b"\x00" * (size - len(head))


_REF = ""


@pytest.fixture(autouse=True)
def _real_reference_audio(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """写一份带中文目录的小 WAV，验证本机路径直传行为。"""
    path = tmp_path / "某书" / "某角色 默认.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_wav(512))
    monkeypatch.setitem(globals(), "_REF", str(path))
    return str(path)


def _req(text: str = "他停下脚步，回头看了她一眼。", **over: object) -> SynthesisRequest:
    data: dict[str, object] = {
        "text": text,
        "voice_id": "角色甲",
        "reference_audio": _REF,
        "reference_text": "她站在原地，没有回头。",
    }
    data.update(over)
    return SynthesisRequest(**data)  # type: ignore[arg-type]


def _engine() -> FishS2ProEngine:
    return FishS2ProEngine()


class _FakeResponse:
    def __init__(
        self,
        *,
        content: bytes = b"",
        status_code: int = 200,
        content_type: str = "audio/wav",
        json_body: object = None,
    ) -> None:
        self.content = content
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self._json = json_body
        self.text = (
            json.dumps(json_body, ensure_ascii=False)
            if json_body is not None
            else content.decode("utf-8", "replace")
        )

    def json(self) -> object:
        if self._json is None:
            raise ValueError("not json")
        return self._json


class _FakeAsyncClient:
    calls: ClassVar[list[dict[str, object]]] = []
    response: _FakeResponse = _FakeResponse()
    raise_error: Exception | None = None
    is_closed: bool = False

    def __init__(self, **kwargs: object) -> None:
        self.init_kwargs = kwargs

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def post(self, path: str, **kwargs: object) -> _FakeResponse:
        _FakeAsyncClient.calls.append({"path": path, "init": self.init_kwargs, **kwargs})
        if _FakeAsyncClient.raise_error is not None:
            raise _FakeAsyncClient.raise_error
        return _FakeAsyncClient.response


@pytest.fixture()
def fake_http(monkeypatch: pytest.MonkeyPatch):
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.response = _FakeResponse(content=_wav(1024))
    _FakeAsyncClient.raise_error = None
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


# --------------------------------------------------------------------------- #
# 发现、配置与 audio.cpp 关联
# --------------------------------------------------------------------------- #


class TestDiscoveryAndSettings:
    def test_discovers_builtin_plugin_and_maps_audiocpp_family(self) -> None:
        engines = list_engines()
        assert "fish_s2_pro" in engines
        assert isinstance(engines["fish_s2_pro"], FishS2ProEngine)
        assert engines["fish_s2_pro"].label == "Fish Audio S2 Pro"
        assert FAMILY_ALIASES["fish_s2_pro"] == "fish_audio"

    def test_every_settings_field_has_a_label(self) -> None:
        for name, field in FishS2ProSettings.model_fields.items():
            extra = field.json_schema_extra or {}
            assert extra.get("label"), f"{name} 缺少 ui_hints label"

    def test_no_secrets_and_host_normalizes(self) -> None:
        assert FishS2ProEngine.secret_fields() == frozenset()
        assert _cfg(base_url="127.0.0.1:18101/").host == "http://127.0.0.1:18101"
        assert _cfg(base_url="").host == "http://127.0.0.1:18095"


# --------------------------------------------------------------------------- #
# 请求体装配与语义对齐
# --------------------------------------------------------------------------- #


class TestBuildBody:
    def test_clone_request_lands_on_voice_ref_and_reference_text(self) -> None:
        body, notes = _engine().build_body_with_notes(_cfg(seed=42), _req())
        assert body["model"] == "fish_audio"
        assert body["input"] == "他停下脚步，回头看了她一眼。"
        assert body["voice_ref"] == _REF
        assert body["reference_text"] == "她站在原地，没有回头。"
        assert body["seed"] == 42
        assert body["options"] == {
            "temperature": 0.8,
            "top_p": 0.8,
            "top_k": 30,
            "text_chunk_mode": "tag_aware",
        }
        assert "repetition_penalty" not in body["options"]
        assert any("42" in note for note in notes)

    def test_without_reference_audio_runs_unconditioned_tts(self) -> None:
        req = SynthesisRequest(text="随便说一句。", voice_id="")
        body = _engine().build_body(_cfg(seed=7), req)
        assert "voice_ref" not in body
        assert "reference_text" not in body
        assert body["input"] == "随便说一句。"

    def test_reference_audio_without_transcript_is_refused(self) -> None:
        with pytest.raises(EngineError, match="逐字稿"):
            _engine().build_body(_cfg(), _req(reference_text=""))

    def test_missing_reference_file_is_refused(self, tmp_path: pathlib.Path) -> None:
        ghost = str(tmp_path / "missing.wav")
        with pytest.raises(EngineError, match="读不到参考音频"):
            _engine().build_body(_cfg(), _req(reference_audio=ghost))

    @pytest.mark.parametrize(
        ("word", "tag"),
        [
            ("开心", "happy"),
            ("高兴", "happy"),
            ("愤怒", "angry"),
            ("恐惧", "scared"),
            ("委屈", "upset"),
            ("撒娇", "playful and sweet"),
            ("疑惑", "confused"),
            ("感动", "moved"),
            ("动容", "moved"),
            ("崩溃", "crying"),
            ("焦急", "urgent"),
            ("温柔", "gentle"),
            ("坚定", "determined"),
            ("嘲讽", "sarcastic"),
            ("烦躁", "irritable"),
            ("失落", "wistful"),
            ("怅然", "wistful"),
            ("厌恶", "disgusted"),
        ],
    )
    def test_emotion_translates_to_english_bracket_tag(self, word: str, tag: str) -> None:
        body = _engine().build_body(_cfg(), _req(emotion=word))
        assert body["input"] == f"[{tag}] 他停下脚步，回头看了她一眼。"

    def test_emotion_tags_cover_all_canonical_emotions_without_legacy_dongqing(self) -> None:
        from app.domain.models import EMOTIONS
        from app.engines.fish_tags import EMOTION_TAGS

        assert set(EMOTIONS) <= set(EMOTION_TAGS)
        assert set(EMOTION_TAGS) - set(EMOTIONS) == {"中性"}
        assert "动情" not in EMOTION_TAGS

    def test_neutral_emotion_emits_no_tag(self) -> None:
        assert emotion_tag("中性") == ""
        body = _engine().build_body(_cfg(), _req(emotion="中性"))
        assert body["input"] == "他停下脚步，回头看了她一眼。"

    def test_unknown_emotion_passes_through_in_brackets(self) -> None:
        assert emotion_tag("恍惚") == "恍惚"
        body = _engine().build_body(_cfg(), _req(emotion="恍惚"))
        assert body["input"] == "[恍惚] 他停下脚步，回头看了她一眼。"

    def test_emotion_and_instruction_combine_at_text_prefix(self) -> None:
        body = _engine().build_body(
            _cfg(), _req(emotion="悲伤", extra={"instruction": "[压低嗓音，语速放慢]"})
        )
        assert body["input"] == "[sad] [压低嗓音，语速放慢] 他停下脚步，回头看了她一眼。"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("你好[[笑]]啊", "你好[laughing] 啊"),
            ("街角的铺子关了很久，[[轻笑]]橱窗里还留着一张褪色的纸，[[呻吟]]写着夏季打折。", "街角的铺子关了很久，[chuckling] 橱窗里还留着一张褪色的纸，[groaning] 写着夏季打折。"),
            ("你好[[倒吸气]]啊", "你好[gasping] 啊"),
            ("你好[[清嗓]]啊", "你好[clearing throat] 啊"),
            ("你好[[停顿:0.3]]啊", "你好[short pause] 啊"),
            ("你好[[停顿:0.4]]啊", "你好[short pause] 啊"),
            ("你好[[停顿:0.8]]啊", "你好[pause] 啊"),
            ("你好[[停顿:1.5]]啊", "你好[long pause] 啊"),
            ("你好[[停顿]]啊", "你好[pause] 啊"),
            ("你好[[口哨]]啊", "你好[口哨] 啊"),
            ("[[叹气]][[轻笑]]算了", "[sighing] [chuckling] 算了"),
            ("太好了[[笑]]。", "太好了[laughing]。"),
            ("hello[[笑]]world", "hello [laughing] world"),
        ],
    )
    def test_marks_translate_and_unknown_marks_pass_through(
        self, text: str, expected: str
    ) -> None:
        engine = _engine()
        prepared = engine.prepare_text(text)
        assert prepared == expected
        body = engine.build_body(_cfg(), _req(text=prepared))
        assert body["input"] == expected

    def test_explicit_extra_options_override_settings_defaults(self) -> None:
        cfg = _cfg(temperature=0.8, top_p=0.8, top_k=30, max_tokens=512)
        req = _req(
            extra={
                "temperature": 0.6,
                "top_p": 0.9,
                "top_k": 50,
                "max_tokens": 2048,
                "text_chunk_size": 300,
                "text_chunk_mode": "default",
                "seed": 123,
            }
        )
        body = _engine().build_body(cfg, req)
        assert body["seed"] == 123
        assert body["options"] == {
            "temperature": 0.6,
            "top_p": 0.9,
            "top_k": 50,
            "max_tokens": 2048,
            "text_chunk_size": 300,
            "text_chunk_mode": "word_budget",
        }

    def test_random_seed_draws_non_negative_integer(self) -> None:
        seed, note = resolve_seed(-1)
        assert 0 <= seed <= 2**31 - 1
        assert str(seed) in note

    @pytest.mark.parametrize(
        ("extra", "match"),
        [
            ({"temperature": 2.0}, "采样温度"),
            ({"top_p": 0.0}, "top_p"),
            ({"top_k": 0}, "top_k"),
            ({"top_k": -1}, "top_k"),
            ({"text_chunk_mode": "bogus"}, "分块方式"),
        ],
    )
    def test_invalid_extra_options_are_blocked_before_sending(
        self, extra: dict[str, object], match: str
    ) -> None:
        with pytest.raises(EngineError, match=match):
            _engine().build_body(_cfg(), _req(extra=extra))

    def test_unsupported_params_are_reported_in_notes(self) -> None:
        _, notes = _engine().build_body_with_notes(
            _cfg(seed=1),
            _req(extra={"speed": 1.2, "volume": 1.5, "pitch": 1.1, "language": "zh"}),
        )
        joined = " ".join(notes)
        assert "未发送" in joined
        for word in ("语速", "音量", "音高", "正文语言"):
            assert word in joined


# --------------------------------------------------------------------------- #
# 契约与自描述
# --------------------------------------------------------------------------- #


class TestContractAndDescribe:
    def test_mapping_covers_every_spec_field(self) -> None:
        engine = _engine()
        placed = {item.source for item in engine.mapping().params}
        dynamic = set(engine.dynamic_mappings())
        unsupported = set(engine.unsupported())
        for field in SPEC_FIELDS:
            assert field.key in placed | dynamic | unsupported, field.key

    def test_capabilities_and_spec_are_honest(self) -> None:
        engine = _engine()
        caps = engine.capabilities()
        assert caps.kind == KIND_LOCAL
        assert caps.voice_listing is False
        assert caps.voice_cloning is False
        assert caps.voice_design is False
        assert caps.reference_audio is True
        assert caps.instruction_control is True
        assert caps.emotion_control is True
        assert caps.max_chars == 0
        assert caps.max_concurrency == 1
        assert engine.dual_expression() is False

        spec = engine.synthesis_spec()
        assert spec.requires == ()
        assert spec.formats == ("wav",)
        assert spec.reference_formats == ("wav",)
        assert spec.needs_transcript is True
        assert spec.reference_duration == (0.0, 30.0)

    def test_accepted_extra_includes_dynamic_and_option_keys(self) -> None:
        accepted = _engine().accepted_extra_keys()
        for key in (
            "instruction",
            "seed",
            "temperature",
            "top_p",
            "top_k",
            "max_tokens",
            "text_chunk_size",
            "text_chunk_mode",
        ):
            assert key in accepted
        assert "repetition_penalty" not in accepted

    def test_describe_payload_and_icon(self) -> None:
        engine = _engine()
        data = engine.describe()
        assert data["key"] == "fish_s2_pro"
        assert data["kind_label"] == "本地"
        assert all(row["label"] for row in data["mapping"])
        rows = {row["source"]: row for row in data["mapping"]}
        assert rows["emotion"]["target"] == "input"
        assert rows["instruction"]["target"] == "input"
        assert any("[short pause]" in line for line in MAPPING.cautions)
        svg = engine.icon_svg()
        assert svg.lstrip().startswith("<svg")


# --------------------------------------------------------------------------- #
# HTTP 调用
# --------------------------------------------------------------------------- #


class TestHttpSynthesize:
    def test_posts_to_openai_speech_endpoint(self, fake_http) -> None:
        result = asyncio.run(_engine().synthesize(_cfg(seed=9), _req(emotion="开心")))
        call = fake_http.calls[0]
        assert call["path"] == "/v1/audio/speech"
        assert call["init"]["base_url"] == "http://127.0.0.1:18101"
        assert call["json"]["model"] == "fish_audio"
        assert call["json"]["input"].startswith("[happy] ")
        assert call["json"]["voice_ref"] == _REF
        assert call["json"]["seed"] == 9
        assert result.format == "wav"
        assert len(result.audio) == 1024

    def test_503_is_retryable_and_4xx_mentions_label(self, fake_http) -> None:
        fake_http.response = _FakeResponse(
            status_code=503,
            content_type="application/json",
            json_body={"error": {"message": "server_busy"}},
        )
        with pytest.raises(EngineError) as exc:
            asyncio.run(_engine().synthesize(_cfg(seed=1), _req()))
        assert exc.value.retryable is True
        assert "Fish Audio S2 Pro" in str(exc.value)
