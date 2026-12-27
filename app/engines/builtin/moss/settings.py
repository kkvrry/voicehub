"""MOSS 2.0 云端配置——前端照此模型的 JSON Schema 渲染设置与拉取表单。"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.engines.base import ui_hints

__all__ = [
    "AUDIO_FORMAT_CHOICES",
    "DEFAULT_DESIGN_MODEL",
    "DEFAULT_HOST",
    "DEFAULT_MODEL",
    "DESIGN_MODEL_CHOICES",
    "MODEL_CHOICES",
    "SCENE_LABELS",
    "STYLE_LABELS",
    "VOICE_GENDER_CHOICES",
    "VOICE_LANGUAGE_CHOICES",
    "VOICE_SCENE_CHOICES",
    "VOICE_SCOPE_CHOICES",
    "VOICE_STYLE_CHOICES",
    "MossSettings",
]

#: 官方 API 地址（MOSS 2.0 新接入地址）。
DEFAULT_HOST = "https://api.moss.cn"

#: 默认合成模型与音色设计模型（仅限 MOSS 2.0）。
DEFAULT_MODEL = "moss-tts-2.0-pro-preview"
DEFAULT_DESIGN_MODEL = "moss-voice-design-2.0"

MODEL_CHOICES: tuple[tuple[str, str], ...] = (
    ("moss-tts-2.0-pro-preview", "MOSS TTS 2.0 Pro（高表现力，推荐）"),
    ("moss-tts-2.0-flash-preview", "MOSS TTS 2.0 Flash（快速，支持目标时长）"),
)

DESIGN_MODEL_CHOICES: tuple[tuple[str, str], ...] = (
    ("moss-voice-design-2.0", "MOSS Voice Design 2.0"),
)

AUDIO_FORMAT_CHOICES: tuple[tuple[str, str], ...] = (
    ("mp3", "MP3（推荐）"),
    ("wav", "WAV"),
    ("flac", "FLAC"),
    ("aac", "AAC"),
    ("opus", "Opus"),
    ("pcm", "PCM"),
)

VOICE_SCOPE_CHOICES: tuple[tuple[str, str], ...] = (
    ("all", "公开音色 + 我的音色"),
    ("public", "仅公开音色"),
    ("private", "仅我的音色"),
)

#: 公开音色库 ``GET /v1/audio/voices/public`` 支持的 12 种语言筛选值。
VOICE_LANGUAGE_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "全部"),
    ("zh-CN", "中文"),
    ("en-US", "英语"),
    ("ja-JP", "日语"),
    ("ko-KR", "韩语"),
    ("french", "法语"),
    ("german", "德语"),
    ("spanish", "西班牙语"),
    ("pt-PT", "葡萄牙语"),
    ("russian", "俄语"),
    ("farsi", "波斯语"),
    ("norwegian", "挪威语"),
    ("polish", "波兰语"),
)

#: 公开音色库 25 个 ``scene_tags`` 场景键 → 中文名（同时用于筛选下拉与归档分类兜底）。
SCENE_LABELS: dict[str, str] = {
    "audiobook": "有声书",
    "audio_drama": "广播剧",
    "character_dubbing": "角色配音",
    "narration": "旁白解说",
    "podcast": "播客",
    "anime": "动漫",
    "game": "游戏",
    "film_tv": "影视",
    "film_tv_commentary": "影视解说",
    "documentary": "纪录片",
    "news_broadcast": "新闻播报",
    "customer_service": "客服",
    "education": "教育教学",
    "advertising": "广告营销",
    "digital_human": "数字人",
    "entertainment": "娱乐",
    "live_stream": "直播",
    "people": "人物访谈",
    "social_media": "社交媒体",
    "sports": "体育",
    "trending_play": "潮玩互动",
    "dialogue_broadcast": "对话播报",
    "narration_knowledge": "知识科普",
    "natural_speech": "自然口语",
    "short_content_marketing": "短视频营销",
}

VOICE_SCENE_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "全部"),
    *tuple(SCENE_LABELS.items()),
)

#: 公开音色库 31 个 ``style_tags`` 风格键 → 中文名。
STYLE_LABELS: dict[str, str] = {
    "warm": "温暖",
    "gentle": "温柔",
    "calm": "沉稳",
    "natural": "自然",
    "professional": "专业",
    "lively": "活泼",
    "bright": "明亮",
    "brisk": "轻快",
    "sweet": "甜美",
    "cute": "可爱",
    "magnetic": "磁性",
    "aloof": "高冷",
    "ancient_style": "古风",
    "cyberpunk": "赛博朋克",
    "domineering_ceo": "霸总",
    "funny": "幽默",
    "lazy": "慵懒",
    "mature_sister": "御姐",
    "melancholic": "忧郁",
    "mysterious": "神秘",
    "passionate": "热情",
    "playful": "俏皮",
    "scheming": "腹黑",
    "sexy": "性感",
    "tsundere": "傲娇",
    "villain": "反派",
    "youthful": "青春",
    "casual": "随性",
    "confident": "自信",
    "intimate": "亲密",
    "upbeat": "昂扬",
}

VOICE_STYLE_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "全部"),
    *tuple(STYLE_LABELS.items()),
)

VOICE_GENDER_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "全部"),
    ("female", "女声"),
    ("male", "男声"),
    ("neutral", "中性"),
)


class MossSettings(BaseModel):
    api_key: str = Field(
        default="",
        description="在 MOSS 开放平台创建的 API Key（Authorization: Bearer）。",
        json_schema_extra=ui_hints(
            "API Key", group="连接与密钥", widget="password", secret=True
        ),
    )
    host: str = Field(
        default=DEFAULT_HOST,
        description="官方地址 https://api.moss.cn，仅在走代理或中转时修改。",
        json_schema_extra=ui_hints("服务地址", group="连接与密钥"),
    )
    model: str = Field(
        default=DEFAULT_MODEL,
        description=(
            "MOSS 2.0 合成模型：Pro 表现力更高（推荐）；Flash 推理更快且支持目标时长。"
        ),
        json_schema_extra=ui_hints(
            "合成模型", group="合成", widget="select", choices=MODEL_CHOICES
        ),
    )
    design_model: str = Field(
        default=DEFAULT_DESIGN_MODEL,
        description="音色设计所用模型（同步 URL 模式配合 create_voice 返回可复用 voice_id）。",
        json_schema_extra=ui_hints(
            "设计模型", group="合成", widget="select", choices=DESIGN_MODEL_CHOICES
        ),
    )
    audio_format: str = Field(
        default="mp3",
        description="默认输出音频格式；请求里指定格式时以请求为准。",
        json_schema_extra=ui_hints(
            "输出格式", group="输出", widget="select", choices=AUDIO_FORMAT_CHOICES
        ),
    )
    voice_scope: str = Field(
        default="all",
        description="拉取公开音色库、我的私有音色，或两者。",
        json_schema_extra=ui_hints(
            "拉取范围", group="音色清单", widget="select", choices=VOICE_SCOPE_CHOICES
        ),
    )
    voice_language: str = Field(
        default="",
        description="仅对公开音色库生效；留空拉取全部语种。",
        json_schema_extra=ui_hints(
            "拉取语言", group="音色清单", widget="select", choices=VOICE_LANGUAGE_CHOICES
        ),
    )
    voice_scene: str = Field(
        default="",
        description="按场景分类筛选公开音色（同时决定入库后的分类目录）。",
        json_schema_extra=ui_hints(
            "拉取场景", group="音色清单", widget="select", choices=VOICE_SCENE_CHOICES
        ),
    )
    voice_style: str = Field(
        default="",
        description="按风格标签筛选公开音色；留空不限。",
        json_schema_extra=ui_hints(
            "拉取风格", group="音色清单", widget="select", choices=VOICE_STYLE_CHOICES
        ),
    )
    voice_gender: str = Field(
        default="",
        description="按性别筛选公开音色；留空不限。",
        json_schema_extra=ui_hints(
            "拉取性别", group="音色清单", widget="select", choices=VOICE_GENDER_CHOICES
        ),
    )
    voice_keyword: str = Field(
        default="",
        description="按音色名称或 voice_id 关键字检索（公开与私有库均支持）。",
        json_schema_extra=ui_hints(
            "关键字", group="音色清单", placeholder="名称或音色 ID"
        ),
    )
    download_preview: bool = Field(
        default=True,
        description="拉取时将平台试听音频落盘为音色样例，便于库内试听与跨引擎参考。",
        json_schema_extra=ui_hints("下载试听", group="音色清单", widget="switch"),
    )
    concurrency: int = Field(
        default=4,
        ge=1,
        le=32,
        description="同时进行的合成请求数（MOSS 2.0 单账号默认上限 4）。",
        json_schema_extra=ui_hints("合成并发", group="并发", widget="number"),
    )
    rpm: int = Field(
        default=70,
        ge=1,
        le=600,
        description="每分钟请求配额（MOSS 2.0 共享限流默认 70 RPM）。",
        json_schema_extra=ui_hints("每分钟上限 (RPM)", group="并发", widget="number"),
    )
    timeout: float = Field(
        default=120.0,
        gt=0,
        description="单次请求超时（秒）。",
        json_schema_extra=ui_hints("超时", group="连接与密钥", widget="number"),
    )

    @field_validator("host", mode="before")
    @classmethod
    def _clean_host(cls, value: object) -> str:
        text = str(value or "").strip().rstrip("/")
        return text or DEFAULT_HOST

    @property
    def configured(self) -> bool:
        return bool((self.api_key or "").strip())
