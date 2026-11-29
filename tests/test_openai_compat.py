"""OpenAI 音频薄适配测试：/api/v1/models、/api/v1/audio/speech、/api/v1/audio/transcriptions。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.api.sections import openai_compat
from app.engines.base import SynthesisResult
from app.infra import ffmpeg
from app.usecase import asr, gateway
from tests.conftest import make_wav, rescan_and_wait


def _seed_library(client, demo_library: Path) -> list[dict[str, Any]]:
    client.put("/api/v1/folders", json={"folders": [str(demo_library)]})
    rescan_and_wait(client)
    return client.get("/api/v1/voices").json()["data"]


# --------------------------------------------------------------------------- #
# GET /api/v1/models
# --------------------------------------------------------------------------- #


def test_models_lists_openai_aliases_and_active_engines(client) -> None:
    resp = client.get("/api/v1/models")
    assert resp.status_code == 200
    body = resp.json()
    assert body["object"] == "list"
    assert body["has_more"] is False
    ids = [item["id"] for item in body["data"]]
    assert "tts-1" in ids
    assert "tts-1-hd" in ids
    assert "gpt-4o-mini-tts" in ids
    assert "auto" in ids
    assert "whisper-1" in ids
    assert "minimax" in ids
    assert all(item["object"] == "model" and item["owned_by"] == "voicehub" for item in body["data"])


def test_models_excludes_disabled_engines(client) -> None:
    client.put("/api/v1/engines/minimax/enabled", json={"enabled": False})
    ids = [item["id"] for item in client.get("/api/v1/models").json()["data"]]
    assert "minimax" not in ids
    assert "tts-1" in ids


# --------------------------------------------------------------------------- #
# POST /api/v1/audio/speech
# --------------------------------------------------------------------------- #


def test_audio_speech_maps_openai_alias_and_voice_name(
    client, demo_library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    voices = _seed_library(client, demo_library)
    hutao = next(v for v in voices if v["name"] == "胡桃")
    captured: dict[str, Any] = {}

    async def fake_synthesize(service, **kwargs) -> SynthesisResult:
        captured.update(kwargs)
        return SynthesisResult(audio=b"RIFFfakewav", format="wav", engine="cosyvoice3")

    monkeypatch.setattr(gateway, "synthesize", fake_synthesize)

    resp = client.post(
        "/api/v1/audio/speech",
        json={
            "model": "tts-1",
            "voice": "胡桃",
            "input": "你好，世界。",
            "response_format": "wav",
            "speed": 1.25,
            "instructions": "轻快一点",
            "emotion": "开心",
        },
    )
    assert resp.status_code == 200
    assert resp.content == b"RIFFfakewav"
    assert resp.headers["content-type"].startswith("audio/wav")
    assert resp.headers["cache-control"] == "no-store"
    assert captured["engine_key"] == "auto"
    assert captured["voice_id"] == hutao["id"]
    assert captured["text"] == "你好，世界。"
    assert captured["format"] == ""
    assert captured["emotion"] == "开心"
    assert captured["extra"]["speed"] == 1.25
    assert captured["extra"]["instruction"] == "轻快一点"


def test_audio_speech_routes_explicit_engine_and_clamps_speed(
    client, demo_library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    voices = _seed_library(client, demo_library)
    hutao = next(v for v in voices if v["name"] == "胡桃")
    captured: dict[str, Any] = {}

    async def fake_synthesize(service, **kwargs) -> SynthesisResult:
        captured.update(kwargs)
        return SynthesisResult(audio=b"ID3mp3data", format="mp3", engine="minimax")

    monkeypatch.setattr(gateway, "synthesize", fake_synthesize)

    resp = client.post(
        "/api/v1/audio/speech",
        json={
            "model": "minimax",
            "voice": hutao["id"],
            "input": "测试语速截断",
            "response_format": "mp3",
            "speed": 3.5,
        },
    )
    assert resp.status_code == 200
    assert resp.content == b"ID3mp3data"
    assert resp.headers["content-type"].startswith("audio/mpeg")
    assert captured["engine_key"] == "minimax"
    assert captured["format"] == "mp3"
    assert captured["extra"]["speed"] == 2.0


def test_audio_speech_transcodes_when_engine_format_differs(
    client, demo_library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_library(client, demo_library)
    transcode_calls: list[tuple[str, str]] = []

    async def fake_synthesize(service, **kwargs) -> SynthesisResult:
        return SynthesisResult(audio=b"RIFFraw-wav", format="wav", engine="cosyvoice3")

    def fake_transcode(audio: bytes, src: str, dst: str) -> bytes:
        transcode_calls.append((src, dst))
        assert audio == b"RIFFraw-wav"
        return b"ID3converted"

    monkeypatch.setattr(gateway, "synthesize", fake_synthesize)
    monkeypatch.setattr(openai_compat, "_transcode_audio", fake_transcode)

    resp = client.post(
        "/api/v1/audio/speech",
        json={"model": "gpt-4o-mini-tts", "voice": "胡桃", "input": "默认转 mp3"},
    )
    assert resp.status_code == 200
    assert resp.content == b"ID3converted"
    assert resp.headers["content-type"].startswith("audio/mpeg")
    assert transcode_calls == [("wav", "mp3")]


def test_audio_speech_reports_transcode_failure(
    client, demo_library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_library(client, demo_library)

    async def fake_synthesize(service, **kwargs) -> SynthesisResult:
        return SynthesisResult(audio=b"RIFFraw-wav", format="wav", engine="cosyvoice3")

    def fail_transcode(audio: bytes, src: str, dst: str) -> bytes:
        raise ffmpeg.FfmpegError("ffmpeg 缺失")

    monkeypatch.setattr(gateway, "synthesize", fake_synthesize)
    monkeypatch.setattr(openai_compat, "_transcode_audio", fail_transcode)

    resp = client.post(
        "/api/v1/audio/speech",
        json={"model": "tts-1", "voice": "胡桃", "input": "转码失败", "response_format": "mp3"},
    )
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "tts_transcode_failed"


def test_audio_speech_validation_errors(client, demo_library: Path) -> None:
    _seed_library(client, demo_library)

    resp = client.post(
        "/api/v1/audio/speech", json={"model": "tts-1", "voice": "胡桃", "input": "   "}
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "tts_text_required"

    resp = client.post(
        "/api/v1/audio/speech", json={"model": "tts-1", "voice": "", "input": "你好"}
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "tts_target_required"

    resp = client.post(
        "/api/v1/audio/speech",
        json={"model": "tts-1", "voice": "胡桃", "input": "你好", "response_format": "wma"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_value"

    resp = client.post(
        "/api/v1/audio/speech",
        json={"model": "tts-1", "voice": "胡桃", "input": "你好", "speed": 5.0},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "tts_speed_invalid"

    resp = client.post(
        "/api/v1/audio/speech",
        json={"model": "tts-1", "voice": "不存在的音色", "input": "你好"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "tts_voice_not_found"


def test_transcode_audio_real_ffmpeg_wav_to_mp3_and_pcm(tmp_path: Path) -> None:
    if not ffmpeg.find_ffmpeg():
        pytest.skip("本机无 ffmpeg")
    sample = tmp_path / "in.wav"
    make_wav(sample, seconds=0.2)
    raw_wav = sample.read_bytes()

    mp3 = openai_compat._transcode_audio(raw_wav, "wav", "mp3")
    assert len(mp3) > 100
    assert ffmpeg.container_of_bytes(mp3) == "mp3"

    pcm = openai_compat._transcode_audio(raw_wav, "wav", "pcm")
    assert len(pcm) > 1000
    assert len(pcm) % 2 == 0


# --------------------------------------------------------------------------- #
# POST /api/v1/audio/transcriptions
# --------------------------------------------------------------------------- #


def test_audio_transcriptions_supports_json_text_and_verbose_json(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_paths: list[Path] = []

    def fake_transcribe(path: Path) -> dict[str, Any]:
        assert path.is_file()
        seen_paths.append(path)
        return {"text": "今天天气不错", "language": "zh", "duration": 1.25}

    monkeypatch.setattr(asr, "transcribe_file", fake_transcribe)

    resp = client.post(
        "/api/v1/audio/transcriptions",
        files={"file": ("clip.wav", b"RIFFfake", "audio/wav")},
        data={"model": "whisper-1"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"text": "今天天气不错"}
    assert not seen_paths[-1].exists()

    resp = client.post(
        "/api/v1/audio/transcriptions",
        files={"file": ("clip.wav", b"RIFFfake", "audio/wav")},
        data={"model": "whisper-1", "response_format": "text"},
    )
    assert resp.status_code == 200
    assert resp.text == "今天天气不错"
    assert resp.headers["content-type"].startswith("text/plain")

    resp = client.post(
        "/api/v1/audio/transcriptions",
        files={"file": ("clip.wav", b"RIFFfake", "audio/wav")},
        data={"model": "whisper-1", "response_format": "verbose_json"},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "task": "transcribe",
        "language": "zh",
        "duration": 1.25,
        "text": "今天天气不错",
    }


def test_audio_transcriptions_validation_errors(client) -> None:
    resp = client.post("/api/v1/audio/transcriptions", data={"model": "whisper-1"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "dictation_required"

    resp = client.post(
        "/api/v1/audio/transcriptions",
        files={"file": ("clip.wav", b"RIFFfake", "audio/wav")},
        data={"model": "whisper-1", "response_format": "srt"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_value"
