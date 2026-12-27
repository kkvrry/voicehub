"""MOSS 2.0 云端 HTTP 客户端。

端点清单（Base URL ``https://api.moss.cn``，鉴权 ``Authorization: Bearer <key>``）：
- ``POST /v1/audio/speech``：语音合成（``delivery_method="audio"`` 返回音频字节）
- ``GET  /v1/audio/voices/public``：公开音色库（游标分页 + 多维筛选）
- ``GET  /v1/audio/voices/private``：私有音色库（游标分页 + 关键字检索）
- ``POST /v1/audio/voices``：音色克隆/注册（multipart ``audio_sample`` ≤ 10 MB）
- ``POST /v1/audio/voice/generations``：音色设计（``delivery_method="url"`` + ``create_voice=true``）
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.domain import placement
from app.engines.audio_http import audio_bytes, loggable_body, net_error
from app.engines.base import EngineError, SynthesisResult, VoiceList, VoiceMeta
from app.engines.builtin.moss.settings import MossSettings
from app.engines.builtin.moss.voices import parse_voice_list
from app.engines.cloud_http import (
    cloud_client,
    download_preview_bytes,
    raise_for_http_error,
)
from app.engines.http_pool import post_within
from app.infra.loghub import CHANNEL

__all__ = [
    "CLONE_PATH",
    "DEFAULT_DESIGN_PREVIEW",
    "DESIGN_PATH",
    "MAX_SAMPLE_BYTES",
    "MAX_VOICES",
    "PAGE_LIMIT",
    "PAGE_SIZE",
    "PRIVATE_VOICES_PATH",
    "PUBLIC_VOICES_PATH",
    "SAMPLE_EXTS",
    "SPEECH_PATH",
    "create_design_voice",
    "create_voice",
    "download_preview",
    "fetch_voices",
    "headers",
    "synthesize",
]

SPEECH_PATH = "/v1/audio/speech"
PUBLIC_VOICES_PATH = "/v1/audio/voices/public"
PRIVATE_VOICES_PATH = "/v1/audio/voices/private"
CLONE_PATH = "/v1/audio/voices"
DESIGN_PATH = "/v1/audio/voice/generations"

PAGE_SIZE = 100
MAX_VOICES = 500
PAGE_LIMIT = MAX_VOICES // PAGE_SIZE
_CURSOR_ANCHOR_SEP = "@"
_FAST_FORWARD_PAGE_SIZE = 150
_MAX_FAST_FORWARD_PAGES = 40

#: 克隆音频上限（官方 10 MB、≤ 30 秒，仅接受 wav / mp3 / m4a / flac）。
MAX_SAMPLE_BYTES = 10 * 1024 * 1024
SAMPLE_EXTS: tuple[str, ...] = (".wav", ".mp3", ".m4a", ".flac")

DEFAULT_DESIGN_PREVIEW = "你好，这是一段用于确认音色效果的试听文本。"

_HINTS: dict[int, str] = {
    400: "请求参数不被接受",
    401: "API Key 无效或已过期",
    402: "账户余额或积分不足",
    403: "API Key 缺失/无效，或触发平台安全护栏",
    404: "音色或资源不存在",
    429: "超出限流（70 RPM）或并发上限",
    500: "平台内部错误",
    502: "上游服务异常",
    503: "服务暂不可用",
    504: "平台处理超时",
}


def headers(cfg: MossSettings) -> dict[str, str]:
    return {"Authorization": f"Bearer {cfg.api_key.strip()}"}


def _client(cfg: MossSettings):
    return cloud_client(cfg.host, timeout=float(cfg.timeout), headers=headers(cfg))


def _reason(response: Any) -> str:
    """解析 MOSS 错误信封 ``{"error": {"message", "type", "code"}}``。"""
    try:
        payload = response.json()
    except ValueError:
        text = (response.text or "").strip()
        return text[:200] if text else "（响应体为空）"
    if not isinstance(payload, dict):
        return str(payload)[:200]
    err = payload.get("error")
    if isinstance(err, dict):
        message = str(err.get("message") or "").strip()
        code = str(err.get("code") or err.get("type") or "").strip()
        if message and code:
            return f"{message}（code={code}）"
        return message or code or "未提供原因"
    if isinstance(err, str) and err.strip():
        return err.strip()
    detail = str(payload.get("detail") or payload.get("message") or "").strip()
    return detail or str(payload)[:200]


def _error_code(response: Any) -> str:
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "").strip().lower()
    return str(payload.get("code") or "").strip().lower()


async def synthesize(
    cfg: MossSettings,
    body: dict[str, Any],
    *,
    label: str,
) -> SynthesisResult:
    """同步合成（``POST /v1/audio/speech``，``delivery_method="audio"``）。"""
    import httpx

    if not cfg.configured:
        raise EngineError("请先填写 API Key。")

    CHANNEL.info(
        f"{label} 请求：" + json.dumps(loggable_body(body), ensure_ascii=False),
        source="engine",
        engine="moss",
    )
    try:
        async with _client(cfg) as client:
            response = await post_within(
                client,
                SPEECH_PATH,
                seconds=float(cfg.timeout),
                json=body,
            )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, step="合成") from exc

    raise_for_http_error(
        response,
        label=label,
        step="合成",
        hints=_HINTS,
        reason_fn=_reason,
    )
    audio = audio_bytes(response, label, hint="可能是音色不存在、正文无效或输出格式不受支持")
    fmt = str(body.get("response_format") or cfg.audio_format or "mp3").strip().lower()
    return SynthesisResult(audio=audio, format=fmt)


def _split_cursor(raw: str) -> tuple[str, str]:
    """拆分 ``<cursor>@<anchor_id>``；兼容无锚点的旧游标。"""
    text = (raw or "").strip()
    if _CURSOR_ANCHOR_SEP in text:
        cur, _, anchor = text.partition(_CURSOR_ANCHOR_SEP)
        return cur.strip(), anchor.strip()
    return text, ""


def _pack_cursor(cursor: str, anchor_id: str) -> str:
    """将服务端游标与本批末条音色 ID 打包，便于游标 10 分钟过期后自动快进续接。"""
    cur = (cursor or "").strip()
    if not cur:
        return ""
    anchor = (anchor_id or "").strip()
    return f"{cur}{_CURSOR_ANCHOR_SEP}{anchor}" if anchor else cur


async def _fast_forward_to_anchor(
    cfg: MossSettings,
    *,
    path: str,
    private: bool,
    base_params: dict[str, str],
    anchor_id: str,
    label: str,
) -> tuple[list[VoiceMeta], str, bool, str]:
    """游标过期时从首页用最大页长（150）快进到 ``anchor_id`` 之后，实现无感续接。"""
    import httpx

    current = ""
    for _ in range(_MAX_FAST_FORWARD_PAGES):
        params = dict(base_params)
        params["limit"] = str(_FAST_FORWARD_PAGE_SIZE)
        if current:
            params["after"] = current
        try:
            async with _client(cfg) as client:
                response = await client.get(path, params=params)
        except httpx.HTTPError as exc:
            return [], "", False, net_error(exc, cfg, label=label, step="拉音色清单").reason

        if response.status_code >= 400:
            try:
                raise_for_http_error(
                    response, label=label, step="拉音色清单", hints=_HINTS, reason_fn=_reason
                )
            except EngineError as exc:
                return [], "", False, exc.reason

        try:
            payload = response.json()
        except ValueError:
            return [], "", False, "拉音色清单失败：响应不是 JSON。"
        if not isinstance(payload, dict):
            break

        metas = list(parse_voice_list(payload, private=private))
        has_more = bool(payload.get("has_more"))
        next_cur = str(payload.get("next_cursor") or "").strip() if has_more else ""

        for idx, meta in enumerate(metas):
            if meta.id == anchor_id:
                return metas[idx + 1 :], next_cur, has_more and bool(next_cur), ""

        if not has_more or not next_cur:
            return (
                [],
                "",
                False,
                "MOSS 分页游标已过期，且原续接位置已不在当前筛选结果中（可能已拉完）；请换筛选条件再试。",
            )
        current = next_cur

    return (
        [],
        "",
        False,
        f"MOSS 分页游标已过期，快进超过 {_MAX_FAST_FORWARD_PAGES * _FAST_FORWARD_PAGE_SIZE} 条仍未定位到上次位置；建议按场景或风格细分筛选后拉取。",
    )


async def _fetch_endpoint_pages(
    cfg: MossSettings,
    *,
    path: str,
    private: bool,
    base_params: dict[str, str],
    cursor: str,
    max_items: int,
    max_pages: int,
    label: str,
) -> tuple[list[VoiceMeta], str, bool, str]:
    """拉取单个端点（公开或私有）最多 ``max_pages`` 页。

    返回 ``(items, packed_next_cursor, has_more, error_why)``。
    MOSS 服务端游标约 10 分钟过期；若遇到 ``400 cursor_invalid``：
    - 游标带有 ``anchor_id`` 时自动从首页快进到锚点之后续接，不重复拉第 1 页；
    - 无锚点的旧游标直接报错提示，不静默回退重拉。
    """
    import httpx

    collected: list[VoiceMeta] = []
    seen: set[str] = set()
    current, anchor_id = _split_cursor(cursor)
    pages = 0
    has_more = False
    fast_forwarded = False

    while pages < max_pages and len(collected) < max_items:
        params = dict(base_params)
        params["limit"] = str(min(PAGE_SIZE, max_items - len(collected)))
        if current:
            params["after"] = current

        try:
            async with _client(cfg) as client:
                response = await client.get(path, params=params)
        except httpx.HTTPError as exc:
            return collected, "", False, net_error(exc, cfg, label=label, step="拉音色清单").reason

        if (
            response.status_code == 400
            and current
            and not fast_forwarded
            and (_error_code(response) == "cursor_invalid" or "cursor" in _reason(response).lower())
        ):
            if not anchor_id:
                return (
                    collected,
                    "",
                    False,
                    "MOSS 分页游标有效期约 10 分钟，上次位置已过期；请换筛选条件或稍后重新拉取。",
                )
            fast_forwarded = True
            tail, next_cur, more, ff_why = await _fast_forward_to_anchor(
                cfg,
                path=path,
                private=private,
                base_params=base_params,
                anchor_id=anchor_id,
                label=label,
            )
            if ff_why:
                return collected, "", False, ff_why
            for meta in tail:
                if len(collected) >= max_items:
                    break
                if meta.id not in seen:
                    seen.add(meta.id)
                    collected.append(meta)
            has_more = more
            current = next_cur
            if not has_more or not current:
                has_more = False
                current = ""
                break
            continue

        if response.status_code >= 400:
            try:
                raise_for_http_error(
                    response,
                    label=label,
                    step="拉音色清单",
                    hints=_HINTS,
                    reason_fn=_reason,
                )
            except EngineError as exc:
                return collected, "", False, exc.reason

        try:
            payload = response.json()
        except ValueError:
            return collected, "", False, "拉音色清单失败：响应不是 JSON。"
        if not isinstance(payload, dict):
            break

        for meta in parse_voice_list(payload, private=private):
            if meta.id not in seen:
                seen.add(meta.id)
                collected.append(meta)

        pages += 1
        has_more = bool(payload.get("has_more"))
        current = str(payload.get("next_cursor") or "").strip() if has_more else ""
        if not has_more or not current:
            has_more = False
            current = ""
            break

    last_id = collected[-1].id if collected else anchor_id
    packed = _pack_cursor(current, last_id) if (has_more and current) else ""
    return collected, packed, bool(packed), ""


async def fetch_voices(
    cfg: MossSettings,
    *,
    label: str,
    scope: str = "all",
    token: str = "",
    language: str = "",
    scene: str = "",
    style: str = "",
    gender: str = "",
    keyword: str = "",
) -> VoiceList:
    """拉取 MOSS 2.0 音色清单（支持公开库、私有库及合并拉取与游标分页）。

    ``scope == "all"`` 时的分页游标格式：
    - ``""`` 或 ``"priv:<cursor>"``：先拉私有库，拉完自动切入公开库；
    - ``"pub:<cursor>"``：继续拉公开库。
    """
    if not cfg.configured:
        return VoiceList(why="还没填 API Key。")

    mode = (scope or "all").strip().lower()
    if mode not in {"public", "private", "all"}:
        mode = "all"

    pub_params: dict[str, str] = {}
    if keyword.strip():
        pub_params["keyword"] = keyword.strip()
    if language.strip():
        pub_params["language"] = language.strip()
    if gender.strip():
        pub_params["gender"] = gender.strip()
    if scene.strip():
        pub_params["scene_tags"] = scene.strip()
    if style.strip():
        pub_params["style_tags"] = style.strip()

    priv_params: dict[str, str] = {}
    if keyword.strip():
        priv_params["keyword"] = keyword.strip()

    collected: list[VoiceMeta] = []
    seen: set[str] = set()
    next_token = ""

    def _extend(rows: list[VoiceMeta]) -> None:
        for meta in rows:
            if meta.id not in seen:
                seen.add(meta.id)
                collected.append(meta)

    if mode == "public":
        raw_cursor = token.removeprefix("pub:").strip()
        rows, cursor, _has_more, why = await _fetch_endpoint_pages(
            cfg,
            path=PUBLIC_VOICES_PATH,
            private=False,
            base_params=pub_params,
            cursor=raw_cursor,
            max_items=MAX_VOICES,
            max_pages=PAGE_LIMIT,
            label=label,
        )
        if why and not rows:
            return VoiceList(why=why)
        _extend(rows)
        next_token = cursor

    elif mode == "private":
        raw_cursor = token.removeprefix("priv:").strip()
        rows, cursor, _has_more, why = await _fetch_endpoint_pages(
            cfg,
            path=PRIVATE_VOICES_PATH,
            private=True,
            base_params=priv_params,
            cursor=raw_cursor,
            max_items=MAX_VOICES,
            max_pages=PAGE_LIMIT,
            label=label,
        )
        if why and not rows:
            return VoiceList(why=why)
        _extend(rows)
        next_token = cursor

    else:
        # scope == "all"：先私有后公开，用 priv: / pub: 前缀维持分页位置。
        tok = (token or "").strip()
        if tok.startswith("pub:"):
            rows, cursor, _has_more, why = await _fetch_endpoint_pages(
                cfg,
                path=PUBLIC_VOICES_PATH,
                private=False,
                base_params=pub_params,
                cursor=tok.removeprefix("pub:"),
                max_items=MAX_VOICES,
                max_pages=PAGE_LIMIT,
                label=label,
            )
            if why and not rows:
                return VoiceList(why=why)
            _extend(rows)
            next_token = f"pub:{cursor}" if cursor else ""
        else:
            priv_cursor = tok.removeprefix("priv:") if tok.startswith("priv:") else tok
            priv_rows, priv_next, priv_more, priv_why = await _fetch_endpoint_pages(
                cfg,
                path=PRIVATE_VOICES_PATH,
                private=True,
                base_params=priv_params,
                cursor=priv_cursor,
                max_items=MAX_VOICES,
                max_pages=PAGE_LIMIT,
                label=label,
            )
            _extend(priv_rows)
            if priv_more and priv_next:
                next_token = f"priv:{priv_next}"
            else:
                remaining = MAX_VOICES - len(collected)
                if remaining > 0:
                    pub_rows, pub_next, pub_more, pub_why = await _fetch_endpoint_pages(
                        cfg,
                        path=PUBLIC_VOICES_PATH,
                        private=False,
                        base_params=pub_params,
                        cursor="",
                        max_items=remaining,
                        max_pages=max(1, remaining // PAGE_SIZE + (1 if remaining % PAGE_SIZE else 0)),
                        label=label,
                    )
                    _extend(pub_rows)
                    if pub_more and pub_next:
                        next_token = f"pub:{pub_next}"
                    elif pub_why and not collected:
                        return VoiceList(why=pub_why)
                else:
                    # 私有库恰好填满本批上限，下次直接从公开库首页开始。
                    next_token = "pub:"
                if priv_why and not collected:
                    return VoiceList(why=priv_why)

    items = tuple(collected)
    if items:
        cost_note = (
            f"本次取 {len(items)} 条，平台还有更多，下次刷新自动继续。"
            if next_token
            else f"本次取 {len(items)} 条，已到当前筛选末尾。"
        )
        return VoiceList(items=items, cost_note=cost_note, next_token=next_token)
    if mode == "private":
        return VoiceList(why="账号下还没有私有音色——先用「音色克隆」或「音色设计」创建一个。")
    return VoiceList(why="音色清单返回 0 条，换一个拉取范围或筛选条件再试。")


async def _probe_endpoint_count(
    cfg: MossSettings,
    *,
    path: str,
    private: bool,
    base_params: dict[str, str],
    label: str,
) -> tuple[int | None, str]:
    """轻量探测单个端点的条目数：``limit=1``。

    MOSS 官方当前为游标分页（通常无 ``total`` 字段）：
    - 若响应包含 ``total`` / ``total_count``，直接返回；
    - 若 ``has_more`` 为假，则 ``len(items)`` 即精确数量（如 0 条或 1 条）；
    - 否则返回 ``(None, "平台接口不返回筛选总数，按批游标拉取。")``。
    """
    import httpx

    params = dict(base_params)
    params["limit"] = "1"
    try:
        async with _client(cfg) as client:
            response = await client.get(path, params=params)
    except httpx.HTTPError as exc:
        return None, net_error(exc, cfg, label=label, step="统计音色数").reason

    if response.status_code >= 400:
        try:
            raise_for_http_error(
                response, label=label, step="统计音色数", hints=_HINTS, reason_fn=_reason
            )
        except EngineError as exc:
            return None, exc.reason

    try:
        payload = response.json()
    except ValueError:
        return None, "统计音色数失败：响应不是 JSON。"
    if not isinstance(payload, dict):
        return None, "平台接口不返回筛选总数，按批游标拉取。"

    for key in ("total", "total_count"):
        raw = payload.get(key)
        if raw is not None:
            try:
                return max(0, int(raw)), ""
            except (TypeError, ValueError):
                pass

    items = parse_voice_list(payload, private=private)
    has_more = bool(payload.get("has_more"))
    if not has_more:
        return len(items), ""
    return None, "平台接口不返回筛选总数，按批游标拉取。"


async def count_voices(
    cfg: MossSettings,
    *,
    label: str,
    scope: str = "all",
    language: str = "",
    scene: str = "",
    style: str = "",
    gender: str = "",
    keyword: str = "",
) -> tuple[int | None, str]:
    """按当前筛选条件轻量探测 MOSS 平台音色数。"""
    if not cfg.configured:
        return None, "还没填 API Key。"

    mode = (scope or "all").strip().lower()
    if mode not in {"public", "private", "all"}:
        mode = "all"

    pub_params: dict[str, str] = {}
    if keyword.strip():
        pub_params["keyword"] = keyword.strip()
    if language.strip():
        pub_params["language"] = language.strip()
    if gender.strip():
        pub_params["gender"] = gender.strip()
    if scene.strip():
        pub_params["scene_tags"] = scene.strip()
    if style.strip():
        pub_params["style_tags"] = style.strip()

    priv_params: dict[str, str] = {}
    if keyword.strip():
        priv_params["keyword"] = keyword.strip()

    if mode == "public":
        return await _probe_endpoint_count(
            cfg, path=PUBLIC_VOICES_PATH, private=False, base_params=pub_params, label=label
        )
    if mode == "private":
        return await _probe_endpoint_count(
            cfg, path=PRIVATE_VOICES_PATH, private=True, base_params=priv_params, label=label
        )

    priv_count, priv_note = await _probe_endpoint_count(
        cfg, path=PRIVATE_VOICES_PATH, private=True, base_params=priv_params, label=label
    )
    pub_count, pub_note = await _probe_endpoint_count(
        cfg, path=PUBLIC_VOICES_PATH, private=False, base_params=pub_params, label=label
    )
    if priv_count is not None and pub_count is not None:
        return priv_count + pub_count, ""
    return None, pub_note or priv_note or "平台接口不返回筛选总数，按批游标拉取。"


async def download_preview(cfg: MossSettings, url: str, *, label: str) -> bytes | None:
    """下载试听音频（不携带鉴权头，避免向对象存储泄露 API Key）。"""
    del label
    return await download_preview_bytes(url, base_url=cfg.host, timeout=float(cfg.timeout))


async def create_voice(
    cfg: MossSettings,
    *,
    name: str,
    audio_path: str,
    description: str = "",
    label: str,
) -> VoiceMeta:
    """音色克隆 / 注册（``POST /v1/audio/voices``，multipart ``audio_sample``）。"""
    import httpx

    if not cfg.configured:
        raise EngineError("请先填写 API Key。")
    source = Path(audio_path)
    if not source.is_file():
        raise EngineError(f"音源文件不存在：{audio_path}")
    if source.suffix.lower() not in SAMPLE_EXTS:
        raise EngineError(
            f"音源格式不受支持：{source.suffix or '（无扩展名）'}。"
            f"MOSS 2.0 仅接受 {' / '.join(ext.lstrip('.') for ext in SAMPLE_EXTS)}。"
        )
    size = source.stat().st_size
    if size > MAX_SAMPLE_BYTES:
        raise EngineError(
            f"音源 {size / 1024 / 1024:.1f} MB，超过 MOSS 2.0 上限 10 MB（建议 ≤ 30 秒清晰人声）。"
        )

    fields: dict[str, str] = {}
    clean_name = (name or "").strip() or source.stem or "未命名音色"
    fields["name"] = clean_name
    clean_desc = (description or "").strip()
    if clean_desc:
        fields["description"] = clean_desc

    try:
        async with _client(cfg) as client:
            with source.open("rb") as handle:  # noqa: ASYNC230 - 已拦截 ≤ 10 MB
                response = await client.post(
                    CLONE_PATH,
                    data=fields,
                    files={"audio_sample": (source.name, handle, "application/octet-stream")},
                )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, step="音色克隆") from exc

    raise_for_http_error(
        response,
        label=label,
        step="音色克隆",
        hints=_HINTS,
        reason_fn=_reason,
    )
    try:
        payload = response.json()
    except ValueError:
        raise EngineError(f"{label} 音色克隆返回的不是 JSON，无法获取音色 ID。") from None

    voice_id = str(
        (payload or {}).get("id") or (payload or {}).get("voice_id") or ""
    ).strip()
    if not voice_id:
        raise EngineError(f"{label} 音色克隆成功但响应缺少 id，无法入库。")
    returned_name = str((payload or {}).get("name") or clean_name).strip()
    return VoiceMeta(
        id=voice_id,
        name=returned_name,
        description=clean_desc or f"克隆自 {source.name}",
        category=placement.CLONE_DIR,
        tags=("克隆",),
        archive_path=placement.clone_groups(),
    )


async def create_design_voice(
    cfg: MossSettings,
    *,
    name: str,
    instruction: str,
    preview_text: str = "",
    label: str,
) -> VoiceMeta:
    """音色设计（``POST /v1/audio/voice/generations``，``create_voice=true`` 返回可复用 ``voice_id``）。"""
    import httpx

    if not cfg.configured:
        raise EngineError("请先填写 API Key。")
    desc = (instruction or "").strip()
    if not desc:
        raise EngineError("音色设计需要填写音色描述（instruction）。")

    script = (preview_text or "").strip() or DEFAULT_DESIGN_PREVIEW
    body: dict[str, Any] = {
        "model": (cfg.design_model or "moss-voice-design-2.0").strip(),
        "input": script,
        "instruction": desc,
        "response_format": (cfg.audio_format or "mp3").strip().lower(),
        "delivery_method": "url",
        "create_voice": True,
    }

    try:
        async with _client(cfg) as client:
            response = await post_within(
                client,
                DESIGN_PATH,
                seconds=float(cfg.timeout),
                json=body,
            )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, step="音色设计") from exc

    raise_for_http_error(
        response,
        label=label,
        step="音色设计",
        hints=_HINTS,
        reason_fn=_reason,
    )
    try:
        payload = response.json()
    except ValueError:
        raise EngineError(f"{label} 音色设计返回的不是 JSON，无法获取音色 ID。") from None

    voice_id = str((payload or {}).get("voice_id") or "").strip()
    if not voice_id:
        raise EngineError(f"{label} 音色设计成功但响应缺少 voice_id，无法入库。")
    preview_url = str((payload or {}).get("url") or "").strip()
    clean_name = (name or "").strip() or desc[:16]
    return VoiceMeta(
        id=voice_id,
        name=clean_name,
        description=desc,
        category=placement.UNCATEGORIZED,
        tags=("设计",),
        preview_url=preview_url,
        archive_path=placement.platform_groups(""),
    )
