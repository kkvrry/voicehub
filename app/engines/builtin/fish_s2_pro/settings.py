"""Fish Audio S2 Pro（本机 audio.cpp）配置模型——前端照 JSON Schema 直接渲染表单。

分三组：连接与服务、采样、长文本与超时。

默认值取自 audio.cpp ``docs/models/fish_audio.md`` 与实机 ``/v1/models?include_params=true``：
温度 0.8、top_p 0.8、top_k 30（正整数）、分块方式 ``tag_aware``（避免把正文里的
``[标签]`` 从中间切断）。这些是请求级 ``options`` 的默认值，上游显式传值时优先用上游。
（服务端内部以固定 RAS 防复读，不接受 ``repetition_penalty`` 请求参数。）
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.engines.base import ui_hints

__all__ = [
    "CHUNK_MODE_CHOICES",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "FishS2ProSettings",
]

#: 本机 audio.cpp 的默认服务地址（避开其它本机引擎默认端口与 18100+ 自动分配段）。
DEFAULT_BASE_URL = "http://127.0.0.1:18095"

#: 模型 id——须与 ``GET /v1/models`` 里的 ``id`` 一致，默认取官方家族名 ``fish_audio``。
DEFAULT_MODEL = "fish_audio"

#: 长文本分块方式（与 audio.cpp 实机 ``/v1/models?include_params=true`` 枚举对齐）。
CHUNK_MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ("tag_aware", "tag_aware · 保护方括号标签（推荐）"),
    ("word_budget", "word_budget · 按词/字数常规分段"),
    ("japanese", "japanese · 日文标点分段"),
    ("endline", "endline · 按换行分段"),
)


class FishS2ProSettings(BaseModel):
    base_url: str = Field(
        default=DEFAULT_BASE_URL,
        description=(
            "提供 /v1/audio/speech 的本机 audio.cpp 服务地址；模型 id 以 GET /v1/models 为准。"
        ),
        json_schema_extra=ui_hints("服务地址", group="连接与服务"),
    )
    model: str = Field(
        default=DEFAULT_MODEL,
        description="发给服务的 model 字段，须与该实例注册的 models[].id 一致。",
        json_schema_extra=ui_hints("模型", group="连接与服务"),
    )
    temperature: float = Field(
        default=0.8,
        gt=0.0,
        lt=2.0,
        description="语义 token 采样温度，区间 (0, 2)（官方默认 0.8）。调低更稳，调高更活。",
        json_schema_extra=ui_hints("采样温度", group="采样", widget="number"),
    )
    top_p: float = Field(
        default=0.8,
        gt=0.0,
        le=1.0,
        description="核采样累积概率上限，区间 (0, 1]（官方默认 0.8）。",
        json_schema_extra=ui_hints("核采样 Top-P", group="采样", widget="number"),
    )
    top_k: int = Field(
        default=30,
        ge=1,
        description="每步采样候选数（官方默认 30，须为正整数）。",
        json_schema_extra=ui_hints("采样候选 Top-K", group="采样", widget="number"),
    )
    seed: int = Field(
        default=-1,
        description=(
            "生成种子。-1 = 每次随机（插件抽一个非负整数发出去并报回结果说明，便于满意后复现）；"
            "0 及以上 = 固定种子。"
        ),
        json_schema_extra=ui_hints("随机种子", group="采样", widget="number"),
    )
    max_tokens: int = Field(
        default=0,
        ge=0,
        description="每块最多生成的语义 token 数。0 = 用引擎默认（1024）。",
        json_schema_extra=ui_hints("每块生成上限", group="长文本与超时", widget="number"),
    )
    text_chunk_size: int = Field(
        default=0,
        ge=0,
        description="长文本每块最多多少个字符。0 = 用引擎默认（200）。",
        json_schema_extra=ui_hints("分块字数", group="长文本与超时", widget="number"),
    )
    text_chunk_mode: Literal["tag_aware", "word_budget", "japanese", "endline"] = Field(
        default="tag_aware",
        description="长文本切块方式；tag_aware 会避免把 [happy] 这类标签从中间切开。",
        json_schema_extra=ui_hints(
            "分块方式",
            group="长文本与超时",
            widget="select",
            choices=CHUNK_MODE_CHOICES,
        ),
    )
    timeout: float = Field(
        default=600.0,
        gt=0.0,
        description="单次请求超时（秒）。本机推理无并发优势，长文本需留足等待时间。",
        json_schema_extra=ui_hints("超时", group="长文本与超时", widget="number"),
    )

    @property
    def host(self) -> str:
        """可用的服务地址：补协议、去尾部斜杠；留空则回落默认端口。"""
        raw = (self.base_url or "").strip().rstrip("/") or DEFAULT_BASE_URL
        return raw if "://" in raw else f"http://{raw}"
