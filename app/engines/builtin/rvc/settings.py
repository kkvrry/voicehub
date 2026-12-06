"""RVC 变声引擎的配置模型——前端照这个模型的 JSON Schema 渲染表单。

音色（``.pth``）放在 ``voice_dir`` 里，引擎按目录扫描成可选音色；其余是连接参数
与变声默认值，逐条随请求可覆盖。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.engines.base import ui_hints

__all__ = ["DEFAULT_BASE_URL", "DEFAULT_MODEL", "RvcSettings"]

#: 默认服务地址——与其它本机 engine 同一台 audio.cpp 推理服务（hub 起的实例从 18090 起）。
DEFAULT_BASE_URL = "http://127.0.0.1:18090"

#: 模型 id——必须与 ``GET /v1/models`` 里的 ``id`` 一致（audio.cpp 按 ``rvc`` 家族加载）。
DEFAULT_MODEL = "rvc"


class RvcSettings(BaseModel):
    base_url: str = Field(
        default=DEFAULT_BASE_URL,
        description="本机 audio.cpp 推理服务的地址（模型列表见 /v1/models）。",
        json_schema_extra=ui_hints("服务地址", group="连接与服务"),
    )
    model: str = Field(
        default=DEFAULT_MODEL,
        description="RVC 模型 id，须与 /v1/models 里那一条的 id 一致。",
        json_schema_extra=ui_hints("模型", group="连接与服务"),
    )
    voice_dir: str = Field(
        default="",
        description="RVC 音色（.pth / .pt）所在目录；留空只列内置音色。",
        json_schema_extra=ui_hints("音色目录", group="音色"),
    )
    semitone_shift: int = Field(
        default=0,
        ge=-24,
        le=24,
        description="半音移调：男声转女声等按两者音高差调整，0 为不变。",
        json_schema_extra=ui_hints("移调（半音）", group="变声", widget="number"),
    )
    retrieval_blend: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="检索索引混合率：0 关闭；大于 0 需在音色旁放同名 .index 文件。",
        json_schema_extra=ui_hints("检索混合", group="变声", widget="number"),
    )
    timeout: float = Field(
        default=600.0,
        ge=30.0,
        description="单次变声请求超时（秒）。长音频要慢慢等。",
        json_schema_extra=ui_hints("超时", group="连接与服务", widget="number"),
    )

    @property
    def host(self) -> str:
        """可用的服务地址：补协议、去尾部斜杠；留空则回落默认端口。"""
        raw = (self.base_url or "").strip().rstrip("/") or DEFAULT_BASE_URL
        return raw if "://" in raw else f"http://{raw}"
