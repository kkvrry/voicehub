"""Breeze Blue 云端配置——**前端照这个模型的 JSON Schema 渲染表单**。

三类字段：

1. **凭据与地址**（``api_key`` / ``base_url``）：官方云平台要密钥，接口按量计费。
2. **合成**（``model_id`` / ``language_code`` / ``guidance_scale``）：请求里没给时用它们。
3. **并发与超时**：账号的并发额度摆在设置页，团队共用时按实际额度填。

**没有「引导指令」这一格**：它是生成页那一次请求的表演指令，不是这台引擎的常驻配置。
放在设置页会让"每一条都带同一句话"变成默认行为，而云端按字计费、指令又随正文语言走。

``guidance_scale`` 沿用统一规范的 0–1 刻度（0.5 = 官方推荐的 4.0），换算在映射表里。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.engines.base import ui_hints

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_GUIDANCE_SCALE",
    "LANGUAGE_CHOICES",
    "OUTPUT_CHOICES",
    "VOICE_CATEGORY_CHOICES",
    "VOICE_LANGUAGE_CHOICES",
    "VOICE_SCOPE_CHOICES",
    "BreezeCloudSettings",
]

#: 官方云平台地址（文档：``https://api.breeze.blue/v1``）。
DEFAULT_BASE_URL = "https://api.breeze.blue"

#: 统一刻度上的默认值：0.5 换算为官方推荐的 CFG 4.0。
DEFAULT_GUIDANCE_SCALE = 0.5

#: 常用语言。留空 = 不发送 ``language_code``，由平台按正文本体判断。
LANGUAGE_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "自动"),
    ("zh", "中文"),
    ("en", "英语"),
    ("ja", "日语"),
    ("ko", "韩语"),
    ("es", "西班牙语"),
    ("fr", "法语"),
    ("de", "德语"),
    ("ru", "俄语"),
    ("pt", "葡萄牙语"),
    ("it", "意大利语"),
)

#: 输出容器。云端按 ``output_format`` 的 profile 取码率，映射在 ``client`` 里。
OUTPUT_CHOICES: tuple[tuple[str, str], ...] = (
    ("wav", "WAV 24kHz"),
    ("mp3", "MP3 24kHz 128kbps"),
    ("flac", "FLAC 24kHz"),
)

#: 「刷新」时可用的语言筛选：``("", "全部")`` + 常用语言（与合成语言分开，
#: 那是"念什么"，这里只是"拉哪一批目录条目"）。
VOICE_LANGUAGE_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "全部"),
    ("zh", "中文"),
    ("en", "英语"),
    ("ja", "日语"),
    ("ko", "韩语"),
    ("es", "西班牙语"),
    ("fr", "法语"),
    ("de", "德语"),
    ("ru", "俄语"),
    ("pt", "葡萄牙语"),
    ("it", "意大利语"),
)

#: 平台的用途分类（``primary_category_code``）。**只作用于公开目录**，且不回填到
#: 音色条目——所以按类拉取时由这里把类名写进标签，否则拉回来就不知道它属于哪一类。
VOICE_CATEGORY_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "全部"),
    ("narration", "旁白叙事"),
    ("social-media", "社交媒体"),
    ("ads-brand", "广告与品牌"),
    ("podcast", "播客与主持"),
    ("learning", "教学"),
    ("support-agents", "客服与智能体"),
    ("roleplay", "角色扮演"),
    ("gaming", "游戏"),
    ("animation", "动画"),
    ("cinematic", "影视感"),
    ("wellness", "健康疗愈"),
    ("stylized", "风格化"),
)

#: 「刷新」音色时的拉取范围（平台的 ``voice_type``）。
VOICE_SCOPE_CHOICES: tuple[tuple[str, str], ...] = (
    ("all", "平台音色 + 我的音色"),
    ("default", "仅平台音色"),
    ("personal", "仅我的音色"),
)


class BreezeCloudSettings(BaseModel):

    api_key: str = Field(
        default="",
        description="在 Breeze Blue 开发者页面创建，完整 Key 只展示一次。",
        json_schema_extra=ui_hints(
            "API Key", group="连接与密钥", widget="password", secret=True
        ),
    )
    base_url: str = Field(
        default=DEFAULT_BASE_URL,
        description="官方地址，只在走中转/代理时改。",
        json_schema_extra=ui_hints("服务地址", group="连接与密钥"),
    )
    model_id: str = Field(
        default="",
        description=(
            "留空即由平台按语言选（中文/英文落在 breeze-tts-2，其余落在 "
            "breeze-tts-2-multilingual）。显式写死时语言不匹配会直接报错，不会自动换。"
        ),
        json_schema_extra=ui_hints(
            "模型 ID", group="合成", placeholder="留空 = 由平台决定"
        ),
    )
    language_code: str = Field(
        default="",
        description=(
            "合成的语言，同时决定默认模型。留空 = 不发送，由平台按正文判断（此时长文本"
            "不走中文分段）。中文有声书建议显式选中文：超过 500 字会由平台分最多 5 段。"
        ),
        json_schema_extra=ui_hints(
            "语言", group="合成", widget="select", choices=LANGUAGE_CHOICES
        ),
    )
    output_format: str = Field(
        default="wav",
        description="默认输出容器。请求里指定了格式时以请求为准。",
        json_schema_extra=ui_hints(
            "输出格式", group="输出", widget="select", choices=OUTPUT_CHOICES
        ),
    )
    voice_scope: str = Field(
        default="all",
        description="「刷新」时的来源：平台目录、我保存的，或两者。",
        json_schema_extra=ui_hints(
            "拉取范围", group="音色清单", widget="select", choices=VOICE_SCOPE_CHOICES
        ),
    )
    voice_language: str = Field(
        default="",
        description=(
            "只拉这种语言的音色。与「合成语言」无关：那是念什么，这一格只是筛目录。"
            "留空 = 不限。"
        ),
        json_schema_extra=ui_hints(
            "拉取语言", group="音色清单", widget="select", choices=VOICE_LANGUAGE_CHOICES
        ),
    )
    voice_category: str = Field(
        default="",
        description=(
            "只拉这个用途分类的音色（平台只对公开目录生效）。拉回来的条目会带上分类标签。"
        ),
        json_schema_extra=ui_hints(
            "拉取分类", group="音色清单", widget="select", choices=VOICE_CATEGORY_CHOICES
        ),
    )
    download_preview: bool = Field(
        default=True,
        description=(
            "拉取时把平台试听音频存为该音色的样例（每条几十到几百 KB）：库里能直接试听，"
            "也能作为跨引擎复刻的素材。关掉只留元数据。"
        ),
        json_schema_extra=ui_hints("下载试听", group="音色清单", widget="switch"),
    )
    voice_page: int = Field(
        default=1,
        ge=1,
        description=(
            "分页位置：每次刷新拉 5 页（最多 500 条），拉完自动写成下一页，"
            "下次从这里继续；改回 1 从头重拉。"
        ),
        json_schema_extra=ui_hints("起始页", group="音色清单", widget="number"),
    )
    guidance_scale: float = Field(
        default=DEFAULT_GUIDANCE_SCALE,
        ge=0.0,
        le=1.0,
        description=(
            "指令强度（0–1）。0.5 对应官方推荐的 4.0，1.0 对应上限 10.0；"
            "请求里没给时用这一格。没有指令时它不影响输出。"
        ),
        json_schema_extra=ui_hints("指令强度", group="合成", widget="number"),
    )
    concurrency: int = Field(
        default=4,
        ge=1,
        le=32,
        description="同时在跑的请求数。上限按账号套餐填，超限会被平台拒绝（429）。",
        json_schema_extra=ui_hints("合成并发", group="并发", widget="number"),
    )
    timeout: float = Field(
        default=120.0,
        gt=0,
        description="单次请求超时（秒）。中文长句走同步接口时按需上调。",
        json_schema_extra=ui_hints("超时", group="连接与密钥", widget="number"),
    )

    @property
    def host(self) -> str:
        """实际要打的主机：留空回落官方地址。"""
        return (self.base_url or "").strip().rstrip("/") or DEFAULT_BASE_URL

    @property
    def configured(self) -> bool:
        return bool((self.api_key or "").strip())
