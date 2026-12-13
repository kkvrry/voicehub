"""对外契约：错误体、信封、版本前缀、幂等与提示结构。

这一份钉的是**调用方依赖的形状**，不是内部实现：

- 错误体必须有 ``type`` / ``code`` / ``param`` / ``request_id`` 四个字段——
  调用方按它们分支，改名字等于破坏契约；
- 集合端点必须是 ``{object: "list", data: [...]}``，单个资源带 ``object``；
- 接口只挂在 ``/api/v1`` 一个前缀下，``/api`` 不再提供 JSON 端点；
- 同一 ``Idempotency-Key`` 重复提交只调用一次引擎；内容不同则 409。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from app.engines.base import SynthesisResult

# --------------------------------------------------------------------------- #
# 错误体
# --------------------------------------------------------------------------- #


def test_a_missing_resource_returns_a_structured_error(client) -> None:
    resp = client.get("/api/v1/voices/ghost")
    assert resp.status_code == 404
    body = resp.json()
    error = body["error"]
    assert error["type"] == "not_found_error"
    assert error["code"] == "voice_not_found"
    assert error["param"] is None
    assert error["message"]
    # 过渡字段：旧读取方仍按 detail 取消息。
    assert body["detail"] == error["message"]


def test_request_id_is_echoed_and_carried_in_the_error_body(client) -> None:
    resp = client.get("/api/v1/voices/ghost", headers={"X-Request-Id": "req-contract-1"})
    assert resp.headers["X-Request-Id"] == "req-contract-1"
    assert resp.json()["error"]["request_id"] == "req-contract-1"


def test_a_generated_request_id_is_present_when_the_client_sends_none(client) -> None:
    resp = client.get("/api/v1/voices/ghost")
    assert resp.headers["X-Request-Id"].startswith("req-")
    assert resp.json()["error"]["request_id"] == resp.headers["X-Request-Id"]


def test_an_unknown_route_uses_the_same_error_shape(client) -> None:
    resp = client.get("/api/v1/unknown-endpoint")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_a_validation_failure_names_the_field(client) -> None:
    resp = client.post("/api/v1/synthesize", json={"engine": "minimax"})
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["param"] == "voice_id"
    assert "参数 voice_id" in error["message"]


def test_extra_cannot_overwrite_the_explicit_fields(client) -> None:
    """``extra`` 是映射扩展位，不是第二份请求体。

    装配顺序是核心字段在前、``extra`` 最后覆盖（参考音频要靠这一条覆盖样例），
    所以 ``extra.text`` 会让校验与日志看顶层、发出去的是另一句。入口直接拒绝。
    """
    resp = client.post(
        "/api/v1/synthesize",
        json={
            "engine": "minimax",
            "voice_id": "x",
            "text": "顶层这句。",
            "extra": {"text": "extra 里那句。", "speed": 1.2},
        },
    )
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["param"] == "extra"
    assert "text" in error["message"]
    assert "Value error" not in error["message"]


def test_reference_audio_may_still_override_through_extra(client) -> None:
    """参考音频/逐字稿是 ``extra`` 的**合法**用途（生成页就是这样覆盖已存样例的）。"""
    from app.api.views import SynthesizeIn

    body = SynthesizeIn(
        engine="minimax",
        voice_id="x",
        text="你好。",
        extra={"reference_audio": "/tmp/a.wav", "reference_text": "你好"},
    )
    assert body.extra["reference_audio"] == "/tmp/a.wav"


# --------------------------------------------------------------------------- #
# 信封与前缀
# --------------------------------------------------------------------------- #


def test_collection_endpoints_use_the_list_envelope(client) -> None:
    for path in ("/api/v1/voices", "/api/v1/engines", "/api/v1/tags"):
        payload = client.get(path).json()
        assert payload["object"] == "list"
        assert isinstance(payload["data"], list)
        assert payload["has_more"] is False


def test_the_bare_api_prefix_serves_no_endpoint(client) -> None:
    """只有一个前缀：``/api`` 下不再挂路由。"""
    assert client.get("/api/voices").status_code == 404


def test_a_delete_returns_an_id_and_a_deleted_flag(client, seed_platform_voice) -> None:
    voice = seed_platform_voice(voice_id="MX_DEL", name="待删除")
    resp = client.delete(f"/api/v1/platform-voices/{voice.id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "id": voice.id,
        "object": "platform_voice",
        "deleted": True,
        "trashed": [],
    }


def test_health_reports_version_and_engine_states(client) -> None:
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["version"]
    assert isinstance(body["uptime_s"], int)
    assert set(body["engines"]) >= {"minimax"}
    assert set(body["engines"].values()) <= {"ready", "not_configured", "error"}
    # 默认只绑回环：界面不该显示「局域网开放」。
    assert body["lan_open"] is False


def test_health_flags_an_open_lan(client, monkeypatch) -> None:
    """绑到通配且没有令牌：设置页据此标出"同网段都能操作"。"""
    from app.api import views

    monkeypatch.delenv("VOICEHUB_TOKEN", raising=False)
    monkeypatch.setattr(views, "_BIND_HOST", "0.0.0.0")
    assert client.get("/api/v1/health").json()["lan_open"] is True


def test_service_reports_the_effective_listen_scope(client) -> None:
    """`/service` 答的是"现在生效什么"，不是"配置里写了什么"。"""
    body = client.get("/api/v1/service").json()
    assert body["object"] == "service"
    assert body["lan"] is False
    assert body["token_set"] is False
    assert body["port"] > 0


def test_autostart_is_unsupported_without_the_launcher(client) -> None:
    """源码态没有启动器：不给假开关，写注册表直接拒绝。"""
    body = client.get("/api/v1/service").json()
    assert body["autostart_supported"] is False
    assert body["autostart_enabled"] is False

    resp = client.put("/api/v1/service", json={"autostart": True})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "autostart_unsupported"


def test_saving_the_listen_scope_writes_config_and_asks_for_a_restart(client) -> None:
    """地址在进程启动时绑定：保存只落盘，兑现要重启。"""
    from app.infra import secrets as secret_store
    from app.infra.config import load_config

    resp = client.put("/api/v1/service", json={"lan": True, "access_token": "s3cret"})
    assert resp.status_code == 200
    assert resp.json()["restart_required"] is True

    config = load_config()
    assert config.host == "0.0.0.0"
    assert secret_store.reveal(config.access_token) == "s3cret"


def test_https_is_a_restart_setting(client) -> None:
    """https 与地址、令牌同一套语义：保存只落盘，`/service` 报现在**生效**的 scheme。"""
    from app.infra.config import load_config

    body = client.get("/api/v1/service").json()
    assert body["scheme"] == "http"
    assert body["https"] == "auto"

    resp = client.put("/api/v1/service", json={"https": "off"})
    assert resp.status_code == 200
    assert resp.json()["restart_required"] is True
    assert resp.json()["https"] == "off"
    assert load_config().https == "off"

    # 只认三态：界面把值拼错时不能静默落成 auto。
    assert client.put("/api/v1/service", json={"https": "maybe"}).status_code == 422


# --------------------------------------------------------------------------- #
# 幂等与提示
# --------------------------------------------------------------------------- #


def _fake_synthesis(monkeypatch, *, notes: tuple[str, ...] = ()) -> dict[str, int]:
    """把网关与归档替换成内存实现；返回调用计数。"""
    calls = {"n": 0}

    async def fake_synthesize(*args: Any, **kwargs: Any) -> SynthesisResult:
        calls["n"] += 1
        return SynthesisResult(
            audio=b"RIFF" + b"\x00" * 64,
            format="wav",
            notes=notes,
            prep_notes=(("audio_transcoded", "参考音频已转换。"),),
        )

    def fake_write(*args: Any, **kwargs: Any) -> tuple[str, Path]:
        return "相对/文件.wav", Path("C:/tmp/文件.wav")

    monkeypatch.setattr("app.api.sections.studio.gateway.synthesize", fake_synthesize)
    monkeypatch.setattr("app.api.sections.studio.archive.write_audio", fake_write)
    return calls


def test_the_same_idempotency_key_replays_the_first_result(client, monkeypatch) -> None:
    calls = _fake_synthesis(monkeypatch)
    body = {"engine": "minimax", "voice_id": "ghost", "text": "第一行。", "persist": "cache"}
    first = client.post(
        "/api/v1/synthesize", json=body, headers={"Idempotency-Key": "k-1"}
    )
    second = client.post(
        "/api/v1/synthesize", json=body, headers={"Idempotency-Key": "k-1"}
    )
    assert first.status_code == second.status_code == 200
    assert calls["n"] == 1
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["object"] == "synthesis"


def test_an_in_flight_key_is_held_until_the_result_lands(library) -> None:
    """同一键的并发请求只能有一个去调引擎：其余的是"处理中"，不是重放也不是再打一次。"""
    from app.usecase.library import LibraryError

    assert library.idempotent_begin("k-flight", "fp", ttl=3600) == ("new", None)
    assert library.idempotent_begin("k-flight", "fp", ttl=3600) == ("pending", None)
    with pytest.raises(LibraryError) as conflict:
        library.idempotent_begin("k-flight", "other", ttl=3600)
    assert conflict.value.code == "idempotency_key_conflict"
    library.idempotent_store("k-flight", "fp", {"id": "first"}, ttl=3600)
    assert library.idempotent_begin("k-flight", "fp", ttl=3600) == ("replay", {"id": "first"})


def test_a_failed_synthesis_releases_the_key(client, monkeypatch) -> None:
    """引擎报错后键要放开：否则用户重试会一直撞"处理中"，或等 24 小时。"""
    from app.api.errors import ApiError

    calls = {"n": 0}

    async def boom(*args: Any, **kwargs: Any):
        calls["n"] += 1
        raise ApiError(status=502, code="engine_failed", message="上游挂了。")

    monkeypatch.setattr("app.api.sections.studio.gateway.synthesize", boom)
    body = {"engine": "minimax", "voice_id": "ghost", "text": "重试。", "persist": "cache"}
    first = client.post("/api/v1/synthesize", json=body, headers={"Idempotency-Key": "k-retry"})
    second = client.post("/api/v1/synthesize", json=body, headers={"Idempotency-Key": "k-retry"})
    assert first.status_code == second.status_code == 502
    assert calls["n"] == 2


def test_a_reused_key_with_different_content_is_a_conflict(client, monkeypatch) -> None:
    _fake_synthesis(monkeypatch)
    client.post(
        "/api/v1/synthesize",
        json={"engine": "minimax", "voice_id": "ghost", "text": "第一行。", "persist": "cache"},
        headers={"Idempotency-Key": "k-2"},
    )
    resp = client.post(
        "/api/v1/synthesize",
        json={"engine": "minimax", "voice_id": "ghost", "text": "第二行。", "persist": "cache"},
        headers={"Idempotency-Key": "k-2"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "idempotency_key_conflict"


def test_warnings_carry_source_and_code(client, monkeypatch) -> None:
    _fake_synthesis(monkeypatch, notes=("情绪词未识别，已忽略。",))
    resp = client.post(
        "/api/v1/synthesize",
        json={"engine": "minimax", "voice_id": "ghost", "text": "一行。", "persist": "cache"},
    )
    warnings = resp.json()["warnings"]
    assert [w["source"] for w in warnings] == ["engine", "hub"]
    assert warnings[0]["code"] == "engine_note"
    assert warnings[1]["code"] == "audio_transcoded"
    # notes 保留为消息列表（兼容旧读取方）。
    assert resp.json()["notes"] == ["情绪词未识别，已忽略。", "参考音频已转换。"]


# --------------------------------------------------------------------------- #
# 三种生成各归各
# --------------------------------------------------------------------------- #


def test_default_persist_streams_bytes_and_writes_nothing(client, monkeypatch) -> None:
    """第三方那条路：不落盘、直接回音频字节，元数据走响应头。"""
    _fake_synthesis(monkeypatch)

    def explode(*args: Any, **kwargs: Any) -> tuple[str, Path]:
        raise AssertionError("persist=none 不应写盘")

    monkeypatch.setattr("app.api.sections.studio.archive.write_audio", explode)
    resp = client.post(
        "/api/v1/synthesize",
        json={"engine": "minimax", "voice_id": "ghost", "text": "你好。"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("audio/wav")
    assert resp.content.startswith(b"RIFF")
    meta = json.loads(unquote(resp.headers["x-voicehub-meta"]))
    assert meta["persist"] == "none"
    assert meta["bytes"] == len(resp.content)
    assert "audio_url" not in meta


def test_persist_cache_returns_a_url(client, monkeypatch) -> None:
    """VoiceHub 生成页那条路：落缓存目录，回 JSON + 可播放地址。"""
    _fake_synthesis(monkeypatch)
    resp = client.post(
        "/api/v1/synthesize",
        json={"engine": "minimax", "voice_id": "ghost", "text": "你好。", "persist": "cache"},
    )
    body = resp.json()
    assert body["persist"] == "cache"
    assert body["saved_rel"] == "相对/文件.wav"
    assert body["audio_url"].startswith("/api/v1/generated/")


def test_delete_generated_moves_the_cache_file_to_trash(client, monkeypatch) -> None:
    """删除生成产物：文件进回收站，sidecar 里那条记录跟着摘掉；再删一次就是 404。"""
    from app.infra import archive
    from app.infra.sidecar import read_sidecar

    rel, path = archive.write_audio(
        "minimax",
        "MiniMax",
        "胡桃",
        b"RIFF-fake",
        fmt="wav",
        voice_id="v1",
        text="你好。",
        as_sample=False,
    )
    assert path.is_file() and path.name in read_sidecar(path.parent).samples
    # 真往回收站里扔会污染测试机，换成"删掉"
    monkeypatch.setattr(archive, "move_to_trash", lambda target: Path(target).unlink())

    resp = client.delete(f"/api/v1/generated/{rel}", params={"engine": "minimax"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] is True and body["object"] == "generated"
    assert not path.exists()
    assert path.name not in read_sidecar(path.parent).samples

    again = client.delete(f"/api/v1/generated/{rel}", params={"engine": "minimax"})
    assert again.status_code == 404


def test_delete_generated_refuses_a_file_outside_that_engines_cache(client) -> None:
    """相对路径的第一段就是引擎的目录：拿别的引擎来删一律 404，缺 engine 一律 400。

    不校验这一段的话，删某台引擎的产物就能顺着 ``..`` 之外的路子删到隔壁那条。
    """
    from app.infra import archive

    rel, path = archive.write_audio(
        "minimax", "MiniMax", "胡桃", b"RIFF-fake", fmt="wav", as_sample=False
    )
    assert client.delete(f"/api/v1/generated/{rel}", params={"engine": "mimo"}).status_code == 404
    assert client.delete(f"/api/v1/generated/{rel}").status_code == 400
    assert path.is_file()


def test_persist_none_replays_the_same_bytes_for_an_idempotency_key(
    client, monkeypatch
) -> None:
    """不落盘也要保住幂等：重放的是第一次的音频，不是再调一次引擎。"""
    calls = _fake_synthesis(monkeypatch)
    body = {"engine": "minimax", "voice_id": "ghost", "text": "第一行。"}
    first = client.post(
        "/api/v1/synthesize", json=body, headers={"Idempotency-Key": "k-none"}
    )
    second = client.post(
        "/api/v1/synthesize", json=body, headers={"Idempotency-Key": "k-none"}
    )
    assert first.status_code == second.status_code == 200
    assert calls["n"] == 1
    assert first.content == second.content


# --------------------------------------------------------------------------- #
# 存储位置
# --------------------------------------------------------------------------- #


def test_storage_lists_the_four_places(client) -> None:
    """数据 / 生成结果 / 缓存 / 日志。

    "识别权重目录"那一行随内置识别一起删了：识别现在是一类插件，权重在哪由
    插件自己说（``settings_schema`` 里那几格），核心不该再摆一个它不认识的目录。
    """
    body = client.get("/api/v1/storage").json()
    assert [entry["key"] for entry in body["entries"]] == [
        "data",
        "output",
        "cache",
        "log",
    ]
    data = body["entries"][0]
    assert data["editable"] is False
    # 生效路径与配置原值分开给：界面显示前者、输入框绑后者。
    assert data["path"]
    assert data["value"] == ""


def test_storage_reports_the_cache_policy(client) -> None:
    """回收线随存储一起下发：界面那两格显示的必须是**后端生效值**。"""
    body = client.get("/api/v1/storage").json()
    assert body["cache"] == {"limit_mb": 512, "keep_days": 30}


def test_storage_saves_the_cache_policy(client) -> None:
    body = client.put("/api/v1/storage", json={"cache_limit_mb": 0, "cache_keep_days": 7}).json()
    assert body["cache"] == {"limit_mb": 0, "keep_days": 7}
    assert client.get("/api/v1/storage").json()["cache"] == {"limit_mb": 0, "keep_days": 7}


def test_storage_rejects_an_out_of_range_cache_policy(client) -> None:
    """越界不夹到边界：界面写 99999 却按 3650 生效是更难查的错。"""
    resp = client.put("/api/v1/storage", json={"cache_keep_days": -1})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "cache_setting_out_of_range"
    resp = client.put("/api/v1/storage", json={"cache_limit_mb": 999999})
    assert resp.status_code == 400


def test_storage_rejects_a_relative_path(client) -> None:
    resp = client.put("/api/v1/storage", json={"cache_dir": "relative\\cache"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "storage_dir_relative"


def test_storage_roundtrips_a_custom_cache_dir(client, tmp_path) -> None:
    target = tmp_path / "cache-custom"
    body = client.put("/api/v1/storage", json={"cache_dir": str(target)}).json()
    entry = next(item for item in body["entries"] if item["key"] == "cache")
    assert entry["path"] == str(target)
    assert entry["value"] == str(target)

    # 空串 = 回默认：生效路径回到数据目录下，原值清空。
    body = client.put("/api/v1/storage", json={"cache_dir": ""}).json()
    entry = next(item for item in body["entries"] if item["key"] == "cache")
    assert entry["value"] == ""
    assert entry["path"].endswith("cache")


# --------------------------------------------------------------------------- #
# 错误码表
# --------------------------------------------------------------------------- #


def test_every_error_code_is_registered() -> None:
    """``CODES`` 是唯一产地：代码里抛出的字符串错误码必须能在表里查到。

    扫描范围限定在错误构造上（``EngineError`` / ``ApiError`` / ``invalid`` 等），
    普通字典里的 ``code=`` 不算错误码。``code=常量`` 由常量本身保证，这里只收集
    字符串字面量。
    """
    from app.api.errors import CODES

    constructors = {
        "ApiError",
        "EngineError",
        "AsrError",
        "LlmError",
        "LibraryError",
        "AvatarError",
        "ProducerError",
        "TrashError",
        "invalid",
        "not_found",
        "engine_failed",
        "internal",
    }
    root = Path(__file__).resolve().parents[1] / "app"
    found: set[str] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else ""
            )
            if name not in constructors:
                continue
            for keyword in node.keywords:
                if (
                    keyword.arg == "code"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    found.add(keyword.value.value)

    missing = sorted(found - set(CODES))
    assert not missing, "这些错误码没有登记在 app/api/v1/errors.py::CODES：" + "、".join(missing)


# --------------------------------------------------------------------------- #
# 生产方步骤契约：静态描述、动态状态与编排建议
# --------------------------------------------------------------------------- #


def test_audiobook_producer_steps_declare_their_run_entry() -> None:
    """步骤的静态契约：依赖、可否自动执行、动作入口——前端不再写 URL 映射。"""
    from app.producers.builtin.audiobook.plugin import AudiobookProducer

    steps = {step["key"]: step for step in AudiobookProducer().describe()["steps"]}
    assert list(steps) == ["chapters", "sentences", "analysis", "audio", "qc", "merge"]
    for step in steps.values():
        assert isinstance(step["depends_on"], list)
        assert isinstance(step["auto"], bool)
        assert isinstance(step["destructive"], bool)
        assert step["run"]["method"] == "POST"
        assert step["run"]["kind"] in ("sync", "job")
        assert step["run"]["path"].startswith("/projects/{project_id}")
    assert steps["audio"]["depends_on"] == ["analysis"]
    assert steps["audio"]["run"]["exclusive"] is True
    assert steps["qc"]["run"]["exclusive"] is False
    assert steps["merge"]["run"]["path"] == "/projects/{project_id}/steps/merge"
    assert steps["chapters"]["auto"] is False


def test_audiobook_detail_exposes_step_states_and_auto_plan(tmp_path: Path) -> None:
    """详情下发的动态契约：状态词、判据、卡点与下一步都在后端算好。"""
    from app.producers.builtin.audiobook.pipeline import AudiobookService
    from app.producers.builtin.audiobook.settings import AudiobookSettings

    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings())
    project_id = svc.create("契约验证", "第一章 正文")["id"]
    svc.store.replace_chapters(project_id, [("章节一", "正文")])
    chapter = svc.store.chapters(project_id)[0]
    svc.store.replace_rows(
        chapter["id"],
        [
            {"text": "他说。", "kind": "narration", "speaker": "旁白"},
            {"text": "“你好。”", "kind": "dialogue", "speaker": "对话"},
        ],
    )

    detail = svc.detail(project_id)
    steps = {step["key"]: step for step in detail["steps"]}
    assert list(steps) == ["chapters", "sentences", "analysis", "audio", "qc", "merge"]
    for step in steps.values():
        assert step["state"] in ("todo", "partial", "done", "outdated", "blocked")
        assert isinstance(step["text"], str) and step["text"]
        assert isinstance(step["detail"], str)
        assert isinstance(step["counts"], dict)
        assert isinstance(step["running"], bool)
        assert isinstance(step["runnable"], bool)
        assert isinstance(step["reason"], str)
    assert steps["chapters"]["state"] == "done"
    assert steps["sentences"]["state"] == "done"
    assert steps["analysis"]["state"] == "todo"
    assert steps["analysis"]["counts"]["done"] == 0
    assert steps["analysis"]["counts"]["pending"] == 1
    assert steps["qc"]["state"] == "blocked"
    assert steps["merge"]["state"] == "blocked"

    assert [issue["key"] for issue in detail["issues"]] == ["failed", "broken", "suspect"]
    auto = detail["auto"]
    assert auto["next"] == "analysis"
    assert auto["remaining"][0] == "analysis"
    assert auto["blocked"]["step"] == "analysis"
    assert {item["key"] for item in auto["actions"]} == {
        "analysis",
        "audio",
        "qc",
        "merge",
    }

    row = detail["chapters"][0]
    assert row["merge_state"] == "none"
    assert row["stage_label"] == "分章"


def test_merge_state_trusts_a_legacy_product_without_signature() -> None:
    """本功能上线前合的章没有签名：无法证明过期，就不说「可重新合并」。"""
    from app.producers.builtin.audiobook.settings import AudiobookSettings
    from app.producers.builtin.audiobook.steps import merge_state_of

    settings = AudiobookSettings()
    chapter = {
        "rows": 156,
        "done": 156,
        "stage": "merged",
        "audio": "merged/001-x.m4a",
        "merge_sig": "",
        "ordinal": 1,
    }
    assert merge_state_of(chapter, [], settings=settings, kind="book") == "done"


def test_merge_state_flags_a_product_built_from_part_of_the_rows() -> None:
    """只生成了几行就合的章：文件在但缺文本，按需重做。"""
    from app.producers.builtin.audiobook.settings import AudiobookSettings
    from app.producers.builtin.audiobook.steps import merge_state_of

    settings = AudiobookSettings()
    chapter = {
        "rows": 231,
        "done": 3,
        "stage": "merged",
        "audio": "merged/001-x.m4a",
        "merge_sig": "{}",
        "ordinal": 1,
    }
    assert merge_state_of(chapter, [], settings=settings, kind="book") == "outdated"


def test_analysis_is_skipped_when_the_book_has_no_dialogue(tmp_path: Path) -> None:
    """没有拆出对白行时，分析这一步没有对象：标「无需分析」，不挡后续步骤。"""
    from app.producers.builtin.audiobook.pipeline import AudiobookService
    from app.producers.builtin.audiobook.settings import AudiobookSettings

    svc = AudiobookService(tmp_path / "producer", lambda: AudiobookSettings())
    project_id = svc.create("纯叙述", "正文")["id"]
    svc.store.replace_chapters(project_id, [("章节一", "正文")])
    chapter = svc.store.chapters(project_id)[0]
    svc.store.replace_rows(
        chapter["id"],
        [
            {"text": "第一段。", "kind": "narration", "speaker": "旁白"},
            {"text": "第二段。", "kind": "narration", "speaker": "旁白"},
        ],
    )

    detail = svc.detail(project_id)
    steps = {step["key"]: step for step in detail["steps"]}
    assert steps["analysis"]["state"] == "na"
    assert steps["analysis"]["text"] == "无需分析"
    assert steps["analysis"]["detail"] == "没有对白行"
    assert steps["analysis"]["runnable"] is False
    # 分析不参与编排：下一步直接是生成。
    assert detail["auto"]["next"] == "audio"
    assert "analysis" not in [item["key"] for item in detail["auto"]["actions"]]


# --------------------------------------------------------------------------- #
# 有声书一键执行契约
# --------------------------------------------------------------------------- #


def test_audiobook_auto_policy_plan_errors_and_write_gate(client) -> None:
    """一键执行端点形状、方针校验、预检错误码、幂等异常释放与写闸门。"""
    from app.api.errors import CODES

    for code in (
        "auto_policy_incomplete",
        "auto_policy_unsupported",
        "auto_blocked",
        "auto_destructive",
        "auto_in_progress",
    ):
        assert code in CODES

    base = "/api/v1/producers/audiobook"
    created = client.post(
        f"{base}/projects",
        json={"name": "契约书稿", "text": "第一章 开始\n这是一段正文。"},
    )
    assert created.status_code == 200
    project_id = created.json()["id"]

    # 未确认方针：GET policy / GET auto/plan / POST auto
    pol = client.get(f"{base}/projects/{project_id}/policy")
    assert pol.status_code == 200
    assert pol.json()["confirmed"] is False

    plan = client.get(f"{base}/projects/{project_id}/auto/plan")
    assert plan.status_code == 200
    plan_body = plan.json()
    assert plan_body["policy_confirmed"] is False
    assert plan_body["ready"] is False
    assert "_block_code" not in plan_body
    for field in (
        "policy",
        "policy_confirmed",
        "needs",
        "steps",
        "next",
        "remaining",
        "blocked",
        "actions",
        "destructive",
        "environment",
        "estimate",
        "ready",
        "reasons",
    ):
        assert field in plan_body

    # 预检未通过带幂等键 → 400 auto_policy_incomplete，且释放占位不卡死同一键
    resp = client.post(
        f"{base}/projects/{project_id}/auto",
        headers={"Idempotency-Key": "k-abandon-1"},
        json={},
    )
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "auto_policy_incomplete"
    assert err["type"] == "invalid_request_error"

    # 同一键再次提交仍返回 400（未被卡在 409 pending）
    resp2 = client.post(
        f"{base}/projects/{project_id}/auto",
        headers={"Idempotency-Key": "k-abandon-1"},
        json={},
    )
    assert resp2.status_code == 400
    assert resp2.json()["error"]["code"] == "auto_policy_incomplete"

    # 草稿方针只读预检：不写库、不改变 policy_confirmed
    draft_ok = client.post(
        f"{base}/projects/{project_id}/auto/plan",
        json={"version": 1, "dialogue": False, "narrator": {"strategy": "keep"}},
    )
    assert draft_ok.status_code == 200
    assert draft_ok.json()["policy_confirmed"] is True
    assert draft_ok.json()["needs"]["dialogue"] is False
    assert client.get(f"{base}/projects/{project_id}/policy").json()["confirmed"] is False

    draft_bad = client.post(
        f"{base}/projects/{project_id}/auto/plan",
        json={"version": 99},
    )
    assert draft_bad.status_code == 400
    assert draft_bad.json()["error"]["code"] == "auto_policy_unsupported"

    # 非法方针版本/取值 → 400 auto_policy_unsupported
    bad_ver = client.put(f"{base}/projects/{project_id}/policy", json={"version": 99})
    assert bad_ver.status_code == 400
    assert bad_ver.json()["error"]["code"] == "auto_policy_unsupported"
    assert bad_ver.json()["error"]["type"] == "invalid_request_error"

    bad_strat = client.put(
        f"{base}/projects/{project_id}/policy",
        json={"version": 1, "dialogue": False, "narrator": {"strategy": "magic"}},
    )
    assert bad_strat.status_code == 400
    assert bad_strat.json()["error"]["code"] == "auto_policy_unsupported"

    # 合法方针写入 + 已有行后改拆句选项触发 409 auto_destructive
    client.post(f"{base}/projects/{project_id}/split", json={"pattern_key": ""})
    client.post(f"{base}/projects/{project_id}/steps/sentences", json={"scope": "all"})
    saved = client.put(
        f"{base}/projects/{project_id}/policy",
        json={
            "version": 1,
            "dialogue": False,
            "split": {"mode": "paragraph", "max_chars": 120},
            "narrator": {"strategy": "keep"},
            "allow_destructive": False,
        },
    )
    assert saved.status_code == 200
    assert saved.json()["confirmed"] is True

    destr = client.post(f"{base}/projects/{project_id}/auto", json={})
    assert destr.status_code == 409
    assert destr.json()["error"]["code"] == "auto_destructive"
    assert destr.json()["error"]["type"] == "invalid_request_error"

    # 模拟一个活跃父任务验证写闸门（409 auto_in_progress）
    from app.usecase.producers import _RUNTIMES

    runtime = _RUNTIMES.get("audiobook")
    assert runtime is not None
    svc = runtime.get()
    active_parent = svc.store.create_job(project_id, "auto", 3, exclusive=False)
    try:
        gate = client.put(
            f"{base}/projects/{project_id}/policy",
            json={"version": 1, "dialogue": False},
        )
        assert gate.status_code == 409
        assert gate.json()["error"]["code"] == "auto_in_progress"

        dup = client.post(f"{base}/projects/{project_id}/auto", json={})
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "auto_in_progress"

        latest = client.get(f"{base}/projects/{project_id}/auto")
        assert latest.status_code == 200
        assert latest.json()["job"]["id"] == active_parent["id"]
    finally:
        svc.store.update_job(active_parent["id"], state="done")

