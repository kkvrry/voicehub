"""路由分区「producers」：只注册本域的接口；路径前缀与错误约定见 :mod:`app.api.routes`。"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response

from app.api.embeddings import build_embedding_router
from app.api.errors import ApiError, not_found
from app.api.localonly import require_local
from app.api.schemas import DeleteOut
from app.api.views import resolve_voice_id
from app.infra import archive
from app.infra.media import audio_mime
from app.infra.trash import TrashError
from app.usecase import gateway
from app.usecase import producers as producer_uc
from app.usecase.library import LibraryService

__all__ = ["register"]


def register(router: APIRouter, service: LibraryService, version: str) -> None:
    # ---- 朗读引擎（第三方阅读 App）-------------------------------------
    #
    # 「阅读」这类 App 的 HTTP 朗读引擎只会「给一段字、要一段音频」，注入方式是
    # URL 模板或表单，发不了本项目的 JSON 请求体。这一层只做形状转换：合成仍走
    # gateway，产物不落盘，响应体就是音频字节（与 persist="none" 同一条路）。

    async def _tts_params(request: Request) -> dict[str, str]:
        """GET 取 query；POST 兼容表单、JSON 与裸 ``a=b&c=d``。

        有的 App 发 POST 却不带 Content-Type，按表单解析比直接 400 有用。
        """
        params = {key: value for key, value in request.query_params.items()}
        if request.method != "POST":
            return params
        raw = await request.body()
        if not raw:
            return params
        if "json" in request.headers.get("content-type", "").lower():
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(
                    status=400, code="tts_body_invalid", message="请求体不是合法 JSON。"
                ) from exc
            if isinstance(payload, dict):
                params.update({str(k): str(v) for k, v in payload.items() if v is not None})
            return params
        try:
            body = raw.decode("utf-8")
            pairs = parse_qs(
                body, keep_blank_values=True, encoding="utf-8", errors="strict"
            )
        except UnicodeDecodeError as exc:
            raise ApiError(
                status=400,
                code="tts_body_encoding",
                message="请求体不是 UTF-8 文本。",
            ) from exc
        params.update({key: values[0] for key, values in pairs.items()})
        return params

    @router.get("/tts", summary="朗读引擎接口（GET）", tags=["synthesis"])
    @router.post("/tts", summary="朗读引擎接口（POST）", tags=["synthesis"])
    async def tts(request: Request) -> Response:
        """给第三方阅读 App 直接朗读的一层薄适配。

        参数：``text`` / ``engine`` / ``voice_id`` 必填；``emotion`` / ``format``
        可选；``speak_speed`` 按「阅读」的刻度收（语速 × 10，10 = 原速）；
        ``instruction``（引导指令）与 ``guidance_scale``（指令强度 0–1）原样
        走 ``extra``，认不认由引擎的映射表决定（BreezeTTS 两格都认）。
        """
        params = await _tts_params(request)
        text = (params.get("text") or "").strip()
        engine = (params.get("engine") or "").strip()
        voice_id = (params.get("voice_id") or "").strip()
        if not text:
            raise ApiError(status=400, code="tts_text_required", message="要念的正文是空的。")
        if not engine or not voice_id:
            raise ApiError(
                status=400,
                code="tts_target_required",
                message="engine 与 voice_id 都要给。",
            )
        extra: dict[str, Any] = {}
        raw_speed = (params.get("speak_speed") or "").strip()
        if raw_speed:
            try:
                # App 的滑杆能到 0 或 30 以上：夹进规范区间，别让越界值打断朗读。
                extra["speed"] = min(2.0, max(0.5, float(raw_speed) / 10.0))
            except ValueError as exc:
                raise ApiError(
                    status=400, code="tts_speed_invalid", message="speak_speed 要是数字。"
                ) from exc
        instruction = (params.get("instruction") or "").strip()
        if instruction:
            extra["instruction"] = instruction
        raw_guidance = (params.get("guidance_scale") or "").strip()
        if raw_guidance:
            try:
                guidance = float(raw_guidance)
            except ValueError as exc:
                raise ApiError(
                    status=400,
                    code="tts_guidance_invalid",
                    message="guidance_scale 要是 0–1 的数字。",
                ) from exc
            if not 0.0 <= guidance <= 1.0:
                raise ApiError(
                    status=400,
                    code="tts_guidance_range",
                    message="guidance_scale 的范围是 0–1（0.5 相当于 BreezeTTS 的 CFG 4）。",
                )
            extra["guidance_scale"] = guidance
        # 音色解析要读库（同步 IO）：放在纯参数校验之后，形状错了不必先查一遍库。
        voice_id = await resolve_voice_id(service, voice_id)
        result = await gateway.synthesize(
            service,
            engine_key=engine,
            voice_id=voice_id,
            text=text,
            emotion=(params.get("emotion") or "").strip(),
            format=(params.get("format") or "").strip(),
            extra=extra,
        )
        if not result.audio:
            raise ApiError(
                status=502, code="engine_no_audio", message="引擎未返回音频。", type="engine_error"
            )
        return Response(
            content=result.audio,
            media_type=audio_mime(result.format),
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/generated/{name:path}", summary="取回生成音频", tags=["synthesis"])
    def generated(name: str, engine: str = "") -> FileResponse:
        """按相对路径取回音频。

        路径穿越一律 404，不返回"路径不合法"——后者会泄露目录结构。
        带 ``engine`` 时先查该引擎的保存目录与缓存目录，否则按候选根依次尝试。
        """
        from app.usecase.engines import require_engine

        key = engine.strip()
        label = ""
        if key:
            try:
                label = require_engine(key).label
            except Exception:  # noqa: BLE001 - 引擎不存在时退回候选根
                key = ""
        target = archive.resolve_generated(name, engine_key=key, label=label)
        if target is None:
            raise not_found("not_found", "音频文件不存在，可能已被清理。")
        return FileResponse(str(target))

    @router.delete(
        "/generated/{name:path}",
        response_model=DeleteOut,
        summary="删除生成音频",
        tags=["synthesis"],
    )
    def delete_generated(name: str, engine: str = "") -> dict[str, Any]:
        """把生成页跑出来的一条音频移进回收站（可还原）。

        ``name`` 与取回音频时是同一段相对路径（``引擎/音色/文件``）。删的是**缓存里
        那一份**：音色保存目录里的样例不归这里，那条要走「移除样例」（它还要动库里的
        记录）。``engine`` 必填——缓存路径的第一段按它核对，缺了就没法确认删的是谁家的。
        """
        from app.usecase.engines import EngineConfigError, require_engine

        key = engine.strip()
        if not key:
            raise ApiError(
                status=400, code="engine_required", message="删除生成音频需要指明引擎。"
            )
        try:
            plugin = require_engine(key)
        except EngineConfigError:
            raise not_found("not_found", "音频文件不存在，可能已被清理。") from None
        target = archive.generated_cache_file(name, plugin.label)
        if target is None or not target.is_file():
            raise not_found("not_found", "音频文件不存在，可能已被清理。")
        try:
            archive.discard_audio(target)
        except TrashError as exc:
            # 与「移除样例」同一条兜底：有的环境文件已经进了回收站却回一个错误码。
            if target.exists():
                raise ApiError(status=500, code="trash_failed", message=str(exc)) from exc
        return {"id": name, "object": "generated", "deleted": True, "trashed": [str(target)]}

    # ---- 生产方插件 ------------------------------------------------------
    # 生产方自带工作区与路由；宿主只列清单、存配置、发图标。
    # 具体接口在 ``/producers/{key}/...`` 下，由各插件自己的 router 提供。

    @router.get("/producers", tags=["producers"], summary="已安装生产方")
    def producers_of() -> dict[str, Any]:
        return {"object": "list", "data": producer_uc.list_payload()}

    @router.get("/producers/{key}", tags=["producers"], summary="生产方详情")
    def producer_of(key: str) -> dict[str, Any]:
        return producer_uc.settings_payload(key)

    @router.put("/producers/{key}/enabled", tags=["producers"], summary="启用 / 停用生产方")
    def producer_enabled(key: str, body: dict[str, Any]) -> dict[str, Any]:
        """停用会真的把它的服务收掉；启用会立刻构造（含插件的自动启动）。"""
        return producer_uc.set_enabled(key, bool((body or {}).get("enabled")))

    @router.put("/producers/{key}/settings", tags=["producers"], summary="保存生产方配置")
    def producer_settings(key: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
        """插件可以声明"配置里含本机可执行文件/路径"（``settings_local_only``）。"""
        plugin = producer_uc.find(key)
        if plugin.settings_local_only:
            require_local(
                request,
                code="producer_settings_local_only",
                message=f"「{plugin.label}」的设置只能在本机修改：它会指定并执行本机程序。",
            )
        return producer_uc.save_settings(key, body or {})

    @router.post("/producers/{key}/settings/open", tags=["producers"], summary="打开配置指向的目录")
    def producer_open_field(key: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
        require_local(
            request, code="reveal_local_only", message="「打开目录」只能在本机使用。"
        )
        field = str(body.get("field") or "").strip()
        if not field:
            raise not_found("field_required", "没有说要打开哪个字段。")
        return producer_uc.open_field(key, field)

    @router.get("/producers/{key}/icon", tags=["producers"], summary="生产方图标")
    def producer_icon(key: str) -> Response:
        return Response(
            content=producer_uc.find(key).icon_svg(),
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    router.include_router(build_embedding_router())
    return router
