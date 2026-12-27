"""Breeze Blue 的 HTTP 调用——"怎么发"是这一家自己的事，留在它的目录里。

云端是 ElevenLabs 形状的接口（文档：``docs.breezeblue.ai``）：

==================================  ==================================================
用途                                端点
==================================  ==================================================
同步合成                            ``POST /v1/text-to-speech/{voice_id}``   音频字节出
音色清单                            ``GET  /v1/voices``                      ``voices`` 数组
克隆预览                            ``POST /v1/voice-previews/clone``        multipart
保存预览                            ``POST /v1/voice-previews/{id}/save``    换 ``voice_id``
==================================  ==================================================

**四处不显然的地方**：

1. **鉴权头是 ``xi-api-key``**，不是 ``Authorization: Bearer``。写成后者回 401，
   而那句 401 不解释头名，容易被当成密钥过期。
2. **``voice_id`` 在路径上，``output_format`` 在查询串上**，两者都不进请求体。
   请求体只放正文、指令与 ``voice_settings``。
3. **输出格式是 profile**：要 24kHz 的 WAV 得写 ``wav_24000``，只写 ``wav`` 拿到的是
   别的档位。这里按容器补成 24kHz 档，与本地引擎的输出对齐。
4. **克隆是两步**：``clone`` 只回 ``generated_voice_id``，还要 ``save`` 才变成可用的
   ``voice_id``，且 ``save`` 必填参考语言。少走第二步的表现是"克隆成功但合成 404"。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.engines.audio_http import audio_bytes, loggable_body, net_error
from app.engines.base import (
    EngineError,
    SynthesisResult,
    VoiceList,
    VoiceMeta,
)
from app.engines.builtin.breeze_cloud.settings import BreezeCloudSettings
from app.engines.builtin.breeze_cloud.voices import parse_voice_list
from app.engines.cloud_http import (
    MAX_PREVIEW_BYTES,
    cloud_client,
    download_preview_bytes,
    raise_for_http_error,
)
from app.engines.http_pool import post_within
from app.infra.loghub import CHANNEL

__all__ = [
    "CLONE_PATH",
    "CLONE_SAVE_PATH",
    "DESIGN_PATH",
    "MAX_SAMPLE_BYTES",
    "PROFILE_OF",
    "SAMPLE_EXTS",
    "TTS_PATH",
    "VOICES_PATH",
    "create_design_voice",
    "create_voice",
    "download_preview",
    "fetch_voices",
    "headers",
    "synthesize",
]

TTS_PATH = "/v1/text-to-speech"
VOICES_PATH = "/v1/voices"
CLONE_PATH = "/v1/voice-previews/clone"
DESIGN_PATH = "/v1/voice-previews/design"
#: 保存预览：``/v1/voice-previews/{generated_voice_id}/save``（前缀 + id + 后缀）。
CLONE_SAVE_PATH = "/v1/voice-previews/{}/save"

#: 音色清单每页多少条（平台上限 100）。
PAGE_SIZE = 100
#: 一批最多取多少条。公开音色库上万条（实测 14124 条），一次拉全既慢又没意义；
#: 按分类 / 语言分批拉，每批拉完记住游标，下次自动接着拉。
MAX_VOICES = 500
#: 一批最多翻几页（与 ``MAX_VOICES`` 是同一件事的两道闸）。
PAGE_LIMIT = MAX_VOICES // PAGE_SIZE

#: 参考音频上限（官方 5 MB）。
MAX_SAMPLE_BYTES = 5 * 1024 * 1024

#: 参考音频容器（官方列表）。
SAMPLE_EXTS: tuple[str, ...] = (
    ".aac",
    ".aiff",
    ".flac",
    ".m4a",
    ".mp3",
    ".oga",
    ".ogg",
    ".opus",
    ".wav",
    ".webm",
    ".wma",
)

#: 容器 → 平台的输出 profile。**写 profile，不写裸容器**：要 24kHz 就得多写那一截。
PROFILE_OF: dict[str, str] = {
    "wav": "wav_24000",
    "mp3": "mp3_24000_128",
    "flac": "flac_24000",
}

#: 状态码 → 一句事实说明（不含推测；平台原话接在后面）。
_HINTS: dict[int, str] = {
    400: "请求不被接受",
    401: "密钥无效或缺失",
    403: "密钥没有这项权限",
    404: "音色不存在，或还没保存",
    422: "字段取值不合法",
    429: "超出并发或额度",
    503: "模型当前不可用",
}


def headers(cfg: BreezeCloudSettings) -> dict[str, str]:
    return {"xi-api-key": cfg.api_key.strip()}


def profile_of(fmt: str) -> str:
    """容器 → profile；不认识的容器报出可选值，不猜一个相近的。"""
    key = (fmt or "wav").strip().lower()
    profile = PROFILE_OF.get(key)
    if not profile:
        raise EngineError(
            f"云端不支持输出格式「{fmt}」。可选：{'、'.join(PROFILE_OF)}。"
        )
    return profile


def _client(cfg: BreezeCloudSettings):
    # ``trust_env=True``：云端引擎在配了代理的机器上照常走代理。
    return cloud_client(
        cfg.host,
        headers=headers(cfg),
        timeout=float(cfg.timeout),
    )


def _reason(response: Any) -> str:
    """错误体 ``{ok: false, code, detail, error}`` → 平台原话。"""
    try:
        payload = response.json()
    except ValueError:
        text = (response.text or "").strip()
        return text[:200] if text else "（响应体是空的）"
    if not isinstance(payload, dict):
        return str(payload)[:200]
    detail = str(payload.get("detail") or payload.get("error") or "").strip()
    code = str(payload.get("code") or "").strip()
    if detail and code:
        return f"{detail}（code={code}）"
    return detail or code or "未提供原因"


def _retry_after(response: Any) -> str:
    raw = str(response.headers.get("retry-after") or "").strip()
    return f"平台建议 {raw} 秒后重试。" if raw else ""


async def fetch_voices(
    cfg: BreezeCloudSettings,
    *,
    label: str,
    voice_type: str = "all",
    token: str = "",
    language: str = "",
    category: str = "",
) -> VoiceList:
    """拉音色清单（``GET /v1/voices``）。**拉不到不抛异常**，理由写进 ``why``。

    平台按页返回（``has_more`` / ``next_page_token`` / ``total``）：一次最多取
    :data:`MAX_VOICES` 条（约 5 页），``next_token`` 带回下一页的游标，由核心按筛选
    组合记下来——下次刷新自动从那里继续，不用人记页码。官方明确"跟 token，别改
    page"（token 钉住同一份快照，页码会随排序漂移）。

    公开目录上万条，一次取全既慢又会把"全部音色"淹掉；按分类 / 语言分批拉更实用。
    """
    import httpx

    if not cfg.configured:
        return VoiceList(why="还没填 API Key。")

    collected: list[VoiceMeta] = []
    seen: set[str] = set()
    total = 0
    cursor = str(token or "").strip()
    pages = 0
    while pages < PAGE_LIMIT and len(collected) < MAX_VOICES:
        params: dict[str, str] = {"page_size": str(PAGE_SIZE)}
        if cursor:
            params["next_page_token"] = cursor
        else:
            params["page"] = "1"
        if voice_type in {"default", "personal"}:
            params["voice_type"] = voice_type
        if language.strip():
            params["language_code"] = language.strip()
        if category.strip():
            params["primary_category_code"] = category.strip()

        try:
            async with _client(cfg) as client:
                response = await client.get(VOICES_PATH, params=params)
        except httpx.HTTPError as exc:
            return VoiceList(why=net_error(exc, cfg, label=label, step="拉音色清单").reason)

        try:
            raise_for_http_error(
                response, label=label, step="拉音色清单", hints=_HINTS, reason_fn=_reason
            )
        except EngineError as exc:
            return VoiceList(why=exc.reason)
        try:
            payload = response.json()
        except ValueError:
            return VoiceList(why="拉音色清单失败：响应不是 JSON。")
        if not isinstance(payload, dict):
            break

        total = int(payload.get("total") or total or 0)
        for meta in parse_voice_list(payload, platform_label=label):
            if meta.id not in seen:
                seen.add(meta.id)
                collected.append(meta)
        pages += 1
        if not bool(payload.get("has_more")):
            cursor = ""
            break
        cursor = str(payload.get("next_page_token") or "").strip()
        if not cursor:
            # 平台说"还有"却没给游标：没法安全地接着翻（页码会随排序漂移），这一批到此为止。
            break

    items = tuple(collected)
    if items:
        notes: list[str] = []
        if cursor:
            span = f"平台共 {total} 条" if total else "平台还有更多"
            notes.append(f"{span}；本次取 {len(items)} 条，下次自动从这里继续。")
        elif total and len(items) < total:
            notes.append(f"平台共 {total} 条；本次取 {len(items)} 条，已到这一批的末尾。")
        return VoiceList(
            items=items, cost_note="".join(notes), total=total, next_token=cursor
        )
    if voice_type == "personal":
        return VoiceList(why="账号下还没有个人音色——先用「音色克隆」建一个。")
    return VoiceList(why="音色清单返回 0 条，换一个拉取范围或筛选条件再试。")


async def count_voices(
    cfg: BreezeCloudSettings,
    *,
    label: str,
    voice_type: str = "all",
    language: str = "",
    category: str = "",
) -> tuple[int | None, str]:
    """轻量查询当前筛选条件下的平台音色总数（仅请求 1 条，读取 ``total``）。"""
    import httpx

    if not cfg.configured:
        return None, "还没填 API Key。"

    params: dict[str, str] = {"page_size": "1", "page": "1"}
    if voice_type in {"default", "personal"}:
        params["voice_type"] = voice_type
    if language.strip():
        params["language_code"] = language.strip()
    if category.strip():
        params["primary_category_code"] = category.strip()

    try:
        async with _client(cfg) as client:
            response = await client.get(VOICES_PATH, params=params)
    except httpx.HTTPError as exc:
        return None, net_error(exc, cfg, label=label, step="统计音色数").reason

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
    if not isinstance(payload, dict) or payload.get("total") is None:
        return None, "平台接口未返回总数。"
    try:
        return max(0, int(payload["total"])), ""
    except (TypeError, ValueError):
        return None, "平台接口返回的总数无法解析。"


async def download_preview(cfg: BreezeCloudSettings, url: str, *, label: str) -> bytes | None:
    """下载一条试听音频。**失败返回 ``None``**：试听只是附加值，不阻断入库。

    底层固定不带鉴权头：``preview_url`` 指向平台的对象存储，把 ``xi-api-key`` 发给
    第三方域名等于泄露密钥。
    """
    return await download_preview_bytes(
        url,
        timeout=float(cfg.timeout),
        max_bytes=MAX_PREVIEW_BYTES,
    )


async def synthesize(
    cfg: BreezeCloudSettings,
    body: dict[str, Any],
    *,
    voice_id: str,
    output_format: str,
    label: str,
) -> SynthesisResult:
    """同步合成（``POST /v1/text-to-speech/{voice_id}``）。``body`` 由映射表装配好。"""
    import httpx

    if not cfg.configured:
        raise EngineError("请先填写 API Key。")
    if not voice_id.strip():
        raise EngineError("缺少音色 ID：云端只按平台上的音色合成，参考音频请走「音色克隆」。")

    profile = profile_of(output_format)
    params = {"output_format": profile, "delivery": "sync"}

    CHANNEL.info(
        f"{label} 请求：{voice_id} / {profile} / "
        + json.dumps(loggable_body(body), ensure_ascii=False),
        source="engine",
        engine="breeze_cloud",
    )
    try:
        async with _client(cfg) as client:
            response = await post_within(
                client,
                f"{TTS_PATH}/{voice_id.strip()}",
                seconds=float(cfg.timeout),
                params=params,
                json=body,
            )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, step="合成") from exc

    raise_for_http_error(
        response, label=label, step="合成", hints=_HINTS, reason_fn=_reason
    )

    audio = audio_bytes(response, label, hint="可能是正文为空、音色已删除或格式不受支持")
    # 格式照实际请求的 profile 写回容器名（``wav_24000`` → ``wav``）。
    return SynthesisResult(audio=audio, format=profile_of(output_format).split("_")[0])


async def _save_preview(
    client: Any,
    generated: str,
    *,
    name: str,
    language_code: str,
    description: str,
    tags: tuple[str, ...],
    label: str,
) -> str:
    """把预览保存成可用音色（``/voice-previews/{id}/save``），返回 ``voice_id``。

    克隆与设计共用这一步：两者都只拿到 ``generated_voice_id``，都要再保存才成为
    能用于合成的音色。``language_code`` 必填——它是平台区分"参考语言"与"合成语言"
    的唯一依据。
    """
    body: dict[str, Any] = {"voice_name": name, "language_code": language_code}
    if description:
        body["voice_description"] = description
    if tags:
        body["tags"] = list(tags)

    saved = await client.post(CLONE_SAVE_PATH.format(generated), json=body)

    def _save_reason(resp: Any) -> str:
        base = _reason(resp)
        if resp.status_code == 429:
            return f"{base} {_retry_after(resp)}".strip()
        return f"{base}（预览已生成，但没保存成音色，无法用于合成）"

    raise_for_http_error(
        saved, label=label, step="保存音色", hints=_HINTS, reason_fn=_save_reason
    )
    try:
        payload = saved.json()
    except ValueError:
        raise EngineError(f"{label} 保存音色返回的不是 JSON，无法取得音色 id。") from None

    voice_id = str(
        (payload or {}).get("voice_id") or (payload or {}).get("voiceId") or ""
    ).strip()
    if not voice_id:
        raise EngineError(f"{label} 保存成功但响应缺少 voice_id，无法入库。")
    return voice_id


async def create_voice(
    cfg: BreezeCloudSettings,
    *,
    name: str,
    audio_path: str,
    language_code: str,
    label: str,
) -> dict[str, Any]:
    """克隆两步走：上传样本拿预览 id，再保存成可用音色。

    本地能判的（文件在不在、容器收不收、超过 5 MB）排在发请求之前——上传一次是
    白花的，而且平台回的那句 400 只说"文件不被支持"。
    """
    import httpx

    if not cfg.configured:
        raise EngineError("请先填写 API Key。")
    source = Path(audio_path)
    if not source.is_file():
        raise EngineError(f"音源文件不存在：{audio_path}")
    if source.suffix.lower() not in SAMPLE_EXTS:
        raise EngineError(
            f"音源容器不受支持：{source.suffix or '（无扩展名）'}。"
            f"平台收：{'、'.join(ext.lstrip('.') for ext in SAMPLE_EXTS)}。"
        )
    size = source.stat().st_size
    if size > MAX_SAMPLE_BYTES:
        raise EngineError(
            f"音源 {size / 1024 / 1024:.1f} MB，超过平台上限 5 MB。切一段 3 秒以上的干净人声。"
        )

    fields: list[tuple[str, str]] = [("name", name)]
    code = (language_code or "").strip() or "zh"
    if code:
        fields.append(("reference_language_code", code))

    mime = "application/octet-stream"
    try:
        async with _client(cfg) as client:
            with source.open("rb") as handle:  # noqa: ASYNC230 - 不超过 5MB，一次读完
                response = await client.post(
                    CLONE_PATH,
                    data=fields,
                    files={"files": (source.name, handle, mime)},
                )
            raise_for_http_error(
                response, label=label, step="音色克隆", hints=_HINTS, reason_fn=_reason
            )
            try:
                preview = response.json()
            except ValueError:
                raise EngineError(f"{label} 克隆返回的不是 JSON，无法取得预览 id。") from None
            generated = str(
                (preview or {}).get("generated_voice_id")
                or (preview or {}).get("generatedVoiceId")
                or ""
            ).strip()
            if not generated:
                raise EngineError(f"{label} 克隆成功但响应缺少 generated_voice_id，无法入库。")

            voice_id = await _save_preview(
                client,
                generated,
                name=name,
                language_code=code,
                description="",
                tags=(),
                label=label,
            )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, step="音色克隆") from exc

    return {"voice_id": voice_id, "name": name}


async def create_design_voice(
    cfg: BreezeCloudSettings,
    *,
    name: str,
    description: str,
    text: str,
    language_code: str,
    guidance_scale: float,
    label: str,
) -> dict[str, Any]:
    """设计一个音色：描述 → 预览 → 保存成可用音色。

    与克隆同为两步，但第一步的料是一句话而不是音频。``preview_count`` 固定 1：
    一个候选就足以入库，而这个接口的计费按预览脚本一次算，与候选数无关。

    描述（3–500 字）与预览文本（3–500 字）的长度在本地先判——平台回的是 422，
    那一次预览照样算一次生成、照样排队。
    """
    import httpx

    if not cfg.configured:
        raise EngineError("请先填写 API Key。")
    words = (description or "").strip()
    if len(words) < 3:
        raise EngineError("音色描述至少 3 个字：一句话说清音色（性别、年龄感、音质、语气）。")
    if len(words) > 500:
        raise EngineError(f"音色描述上限 500 字，现在 {len(words)} 字。")

    body: dict[str, Any] = {
        "voice_description": words,
        "preview_count": 1,
        "guidance_scale": round(max(1.0, min(10.0, float(guidance_scale))), 1),
    }
    script = (text or "").strip()
    if script:
        if len(script) < 3:
            raise EngineError("预览文本至少 3 个字，或留空由平台生成。")
        if len(script) > 500:
            raise EngineError(f"预览文本上限 500 字，现在 {len(script)} 字。")
        body["text"] = script
    code = (language_code or "").strip()
    if code:
        body["language_code"] = code

    try:
        async with _client(cfg) as client:
            response = await client.post(
                DESIGN_PATH, params={"output_format": "mp3"}, json=body
            )
            raise_for_http_error(
                response, label=label, step="音色设计", hints=_HINTS, reason_fn=_reason
            )
            try:
                payload = response.json()
            except ValueError:
                raise EngineError(f"{label} 音色设计返回的不是 JSON。") from None

            previews = (payload or {}).get("previews")
            first = previews[0] if isinstance(previews, list) and previews else {}
            generated = str(
                (first or {}).get("generated_voice_id")
                or (first or {}).get("generatedVoiceId")
                or ""
            ).strip()
            if not generated:
                raise EngineError(f"{label} 设计成功但响应缺少 generated_voice_id，无法入库。")

            voice_id = await _save_preview(
                client,
                generated,
                name=name,
                language_code=code or "zh",
                description=words,
                tags=("设计",),
                label=label,
            )
    except httpx.HTTPError as exc:
        raise net_error(exc, cfg, label=label, step="音色设计") from exc

    return {"voice_id": voice_id, "name": name}
