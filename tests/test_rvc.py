"""RVC 变声引擎插件：注册、音色清单、请求装配与响应解析。

离线用例：假 HTTP 客户端记录"发了什么"，不触网。重点钉这几处：

1. 扫目录即接入，主代码零改动；
2. 音色 = 内置 4 个 + ``voice_dir`` 里的 ``.pth``/``.pt``；
3. 源音频经 ``extra.source_audio`` 传入，缺失或读不到**当场报错**；
4. 请求按 audio.cpp 的 ``POST /v1/tasks/run`` 发：``request.audio`` 路径、
   ``request.options`` 里的 ``voice_id`` / ``voice_model_path`` 与变声参数；
5. 响应 ``{"audio": <base64 WAV>}`` 解成字节。
"""

from __future__ import annotations

import base64
import json
import pathlib

import pytest

from app.engines.base import KIND_LOCAL, EngineError, SynthesisRequest
from app.engines.builtin.rvc import client
from app.engines.builtin.rvc.plugin import RvcEngine
from app.engines.builtin.rvc.settings import RvcSettings
from app.engines.registry import list_engines


def _cfg(**over: object) -> RvcSettings:
    data = {"base_url": "http://127.0.0.1:18090"}
    data.update(over)
    return RvcSettings(**data)


def _wav(size: int = 4096) -> bytes:
    head = b"RIFF" + (size - 8).to_bytes(4, "little") + b"WAVE"
    return head + b"\x00" * (size - len(head))


def _req(source: str, voice_id: str = "default", **extra: object) -> SynthesisRequest:
    payload = {"source_audio": source, **extra}
    return SynthesisRequest(text="", voice_id=voice_id, extra=payload)


class _FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_body: object = None,
        content: bytes = b"",
    ) -> None:
        self.status_code = status_code
        self._json = json_body
        self.content = content
        self.headers = {"content-type": "application/json"}
        self.text = json.dumps(json_body, ensure_ascii=False) if json_body is not None else ""

    def json(self) -> object:
        if self._json is None:
            raise ValueError("not json")
        return self._json


@pytest.fixture()
def fake_http(monkeypatch: pytest.MonkeyPatch):
    """替换 ``convert`` 里的连接与请求，记录真正发出去的 body。"""
    calls: dict[str, object] = {}

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

    def _open(cfg: object, **kw: object) -> _FakeClient:
        return _FakeClient()

    async def _post(cl: object, path: str, *, seconds: float, **kw: object):
        calls["path"] = path
        calls["seconds"] = seconds
        calls["json"] = kw.get("json")
        return calls["response"]

    calls["response"] = _FakeResponse(json_body={"audio": base64.b64encode(_wav()).decode()})
    monkeypatch.setattr(client, "open_client", _open)
    monkeypatch.setattr(client, "post_within", _post)
    return calls


@pytest.fixture()
def voice_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    (tmp_path / "butianv2.pth").write_bytes(b"\x00")
    (tmp_path / "kiki.PT").write_bytes(b"\x00")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    return tmp_path


# --------------------------------------------------------------------------- #
# 发现
# --------------------------------------------------------------------------- #


class TestRegistry:
    def test_the_registry_discovers_it_by_directory(self):
        engines = list_engines()
        assert "rvc" in engines
        assert isinstance(engines["rvc"], RvcEngine)


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #


class TestSettings:
    def test_every_field_declares_a_label(self):
        for name, field in RvcSettings.model_fields.items():
            extra = field.json_schema_extra or {}
            assert extra.get("label"), f"{name} 没有 label"

    def test_no_secret_fields(self):
        assert RvcEngine.secret_fields() == frozenset()

    def test_host_fills_in_a_missing_scheme(self):
        assert _cfg(base_url="127.0.0.1:18090").host == "http://127.0.0.1:18090"
        assert _cfg(base_url="http://127.0.0.1:18090/").host == "http://127.0.0.1:18090"
        assert _cfg(base_url="").host == "http://127.0.0.1:18090"


# --------------------------------------------------------------------------- #
# 能力
# --------------------------------------------------------------------------- #


class TestCapabilities:
    def test_declares_itself_local(self):
        assert RvcEngine().capabilities().kind == KIND_LOCAL

    def test_lists_voices_and_is_single_concurrency(self):
        caps = RvcEngine().capabilities()
        assert caps.voice_listing is True
        assert caps.max_concurrency == 1

    def test_accepts_the_source_audio_extra_key(self):
        assert RvcEngine().accepted_extra_keys() == frozenset(
            {"source_audio", "semitone_shift", "retrieval_blend"}
        )


# --------------------------------------------------------------------------- #
# 音色清单
# --------------------------------------------------------------------------- #


class TestListVoices:
    def test_lists_builtin_voices_without_a_directory(self):
        import asyncio

        result = asyncio.run(RvcEngine().list_voices(_cfg()))
        ids = [v.id for v in result.items]
        assert ids[:4] == ["default", "manthos", "chocola", "fraise"]
        assert result.why == ""

    def test_scans_pth_and_pt_from_the_voice_dir(self, voice_dir: pathlib.Path):
        import asyncio

        result = asyncio.run(RvcEngine().list_voices(_cfg(voice_dir=str(voice_dir))))
        custom = [v for v in result.items if v.category == "自定义音色"]
        names = sorted(v.name for v in custom)
        assert names == ["butianv2", "kiki"]

    def test_reports_a_missing_directory(self, tmp_path: pathlib.Path):
        import asyncio

        missing = tmp_path / "nope"
        result = asyncio.run(RvcEngine().list_voices(_cfg(voice_dir=str(missing))))
        assert "不存在" in result.why


# --------------------------------------------------------------------------- #
# 变声装配
# --------------------------------------------------------------------------- #


class TestSynthesize:
    def test_requires_a_source_audio(self):
        import asyncio

        with pytest.raises(EngineError, match="源音频"):
            asyncio.run(RvcEngine().synthesize(_cfg(), _req("")))

    def test_rejects_a_missing_source_file(self, tmp_path: pathlib.Path):
        import asyncio

        with pytest.raises(EngineError, match="读不到源音频"):
            asyncio.run(
                RvcEngine().synthesize(_cfg(), _req(str(tmp_path / "gone.wav")))
            )

    def test_builtin_voice_goes_to_voice_id(
        self, fake_http: dict, tmp_path: pathlib.Path
    ):
        import asyncio

        src = tmp_path / "in.wav"
        src.write_bytes(_wav())
        result = asyncio.run(
            RvcEngine().synthesize(_cfg(), _req(str(src), voice_id="manthos"))
        )
        body = fake_http["json"]
        assert fake_http["path"] == "/v1/tasks/run"
        assert body["model"] == "rvc"
        assert body["task"] == "vc"
        assert body["request"]["audio"] == str(src)
        assert body["request"]["options"]["voice_id"] == "manthos"
        assert "voice_model_path" not in body["request"]["options"]
        assert len(result.audio) > 200
        assert result.format == "wav"

    def test_pth_voice_goes_to_voice_model_path(
        self, fake_http: dict, tmp_path: pathlib.Path
    ):
        import asyncio

        src = tmp_path / "in.wav"
        src.write_bytes(_wav())
        pth = tmp_path / "voice.pth"
        pth.write_bytes(b"\x00")
        asyncio.run(RvcEngine().synthesize(_cfg(), _req(str(src), voice_id=str(pth))))
        options = fake_http["json"]["request"]["options"]
        assert options["voice_model_path"] == str(pth)
        assert "voice_id" not in options

    def test_shift_and_blend_default_from_settings(
        self, fake_http: dict, tmp_path: pathlib.Path
    ):
        import asyncio

        src = tmp_path / "in.wav"
        src.write_bytes(_wav())
        cfg = _cfg(semitone_shift=-3, retrieval_blend=0.5)
        asyncio.run(RvcEngine().synthesize(cfg, _req(str(src))))
        options = fake_http["json"]["request"]["options"]
        assert options["semitone_shift"] == -3
        assert options["retrieval_blend"] == 0.5

    def test_extra_overrides_settings(self, fake_http: dict, tmp_path: pathlib.Path):
        import asyncio

        src = tmp_path / "in.wav"
        src.write_bytes(_wav())
        req = _req(str(src), semitone_shift=5)
        asyncio.run(RvcEngine().synthesize(_cfg(semitone_shift=0), req))
        assert fake_http["json"]["request"]["options"]["semitone_shift"] == 5

    def test_rejects_invalid_shift_or_blend(self, tmp_path: pathlib.Path):
        import asyncio

        src = tmp_path / "in.wav"
        src.write_bytes(_wav())
        with pytest.raises(EngineError, match="semitone_shift"):
            asyncio.run(
                RvcEngine().synthesize(_cfg(), _req(str(src), semitone_shift="bad"))
            )
        with pytest.raises(EngineError, match="semitone_shift"):
            asyncio.run(
                RvcEngine().synthesize(_cfg(), _req(str(src), semitone_shift=99))
            )
        with pytest.raises(EngineError, match="retrieval_blend"):
            asyncio.run(
                RvcEngine().synthesize(_cfg(), _req(str(src), retrieval_blend=1.5))
            )

    def test_non_pth_file_is_not_treated_as_voice_model_path(
        self, fake_http: dict, tmp_path: pathlib.Path
    ):
        import asyncio

        src = tmp_path / "in.wav"
        src.write_bytes(_wav())
        secret = tmp_path / "secret.txt"
        secret.write_text("nope", encoding="utf-8")
        asyncio.run(RvcEngine().synthesize(_cfg(), _req(str(src), voice_id=str(secret))))
        options = fake_http["json"]["request"]["options"]
        assert "voice_model_path" not in options
