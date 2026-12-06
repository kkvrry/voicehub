"""配音生产方配置。

设置页只画「项目」一组：切分阈值、贴齐、导出这些都在工作区右列改，
参数离使用现场只有一步；这里存的是它们共用的默认值。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.domain.uischema import ui_hints

__all__ = [
    "AUDIO_FORMAT_CHOICES",
    "ENCODING_CHOICES",
    "LOUDNESS_CHOICES",
    "SETTINGS_PAGE_GROUPS",
    "DubbingSettings",
]

AUDIO_FORMAT_CHOICES: tuple[tuple[str, str], ...] = (
    ("mp3", "MP3"),
    ("m4a", "M4A（AAC）"),
    ("wav", "WAV"),
)

ENCODING_CHOICES: tuple[tuple[str, str], ...] = (
    ("utf-8", "UTF-8"),
    ("utf-8-sig", "UTF-8（带 BOM）"),
    ("gb18030", "GB18030"),
)

#: 混音响度目标：视频平台按 −16 LUFS 更稳，播客按 −19，纯校对不需要动。
LOUDNESS_CHOICES: tuple[tuple[str, str], ...] = (
    ("video", "视频（−16 LUFS）"),
    ("podcast", "播客（−19 LUFS）"),
    ("off", "不校准"),
)

#: 响度预设 → ffmpeg ``loudnorm`` 参数。
LOUDNESS_TARGETS: dict[str, str] = {
    "video": "I=-16:TP=-1.5:LRA=11",
    "podcast": "I=-19:TP=-2:LRA=11",
    "off": "",
}

GROUP_PROJECT = "项目"
GROUP_SPLIT = "切分与识别"
GROUP_SYNTH = "合成与贴齐"
GROUP_EXPORT = "导出"

SETTINGS_PAGE_GROUPS: tuple[str, ...] = (GROUP_PROJECT,)


def _at(step: str, label: str, **kwargs: Any) -> dict[str, Any]:
    """字段归属的流水线步骤：工作区按 ``step`` 把参数画进对应步骤卡，
    不再另抄一份分组表。步骤 key 与 ``service.STEP_MANIFEST`` 一致。"""
    return ui_hints(label, step=step, **kwargs)


class DubbingSettings(BaseModel):
    project_dir: str = Field(
        default="",
        description="项目存储目录；留空使用服务数据目录。",
        json_schema_extra=ui_hints("项目目录", group=GROUP_PROJECT),
    )

    # ---- 切分与识别 -------------------------------------------------------
    silence_db: float = Field(
        default=-35.0,
        ge=-60.0,
        le=-10.0,
        description="低于此值视为停顿，越接近 0 切得越碎。",
        json_schema_extra=_at(
            "transcribe", "静音阈值（dB）", widget="number", group=GROUP_SPLIT
        ),
    )
    silence_min: float = Field(
        default=0.35,
        ge=0.1,
        le=3.0,
        description="短于此时长的停顿不切分。",
        json_schema_extra=_at(
            "transcribe", "最短停顿（秒）", widget="number", group=GROUP_SPLIT
        ),
    )
    max_segment: float = Field(
        default=15.0,
        ge=5.0,
        le=60.0,
        description="无停顿时的最长硬切时长。",
        json_schema_extra=_at(
            "transcribe", "最长段（秒）", widget="number", group=GROUP_SPLIT
        ),
    )
    speaker_diar: bool = Field(
        default=False,
        description="自动区分说话人并建角色（需 audio.cpp 分离模型）。",
        json_schema_extra=_at(
            "transcribe", "说话人分离", widget="switch", group=GROUP_SPLIT
        ),
    )

    # ---- 合成与贴齐 -------------------------------------------------------
    fit: bool = Field(
        default=True,
        description="超长段先加速贴齐，仍超出则按原时隙截断。",
        json_schema_extra=_at("align", "变速贴齐", widget="switch", group=GROUP_SYNTH),
    )
    max_speed: float = Field(
        default=1.35,
        ge=1.05,
        le=2.0,
        description="加速贴齐上限，超过 1.4 听感偏赶。",
        json_schema_extra=_at(
            "align",
            "最大倍率",
            widget="number",
            group=GROUP_SYNTH,
            enabled_when=("fit", "true"),
        ),
    )
    concurrency: int = Field(
        default=1,
        ge=1,
        le=8,
        description="同时合成数，本机单模型建议为 1。",
        json_schema_extra=_at("synth", "并发合成", widget="number", group=GROUP_SYNTH),
    )
    loudness: str = Field(
        default="video",
        description="混音响度校准目标。",
        json_schema_extra=_at(
            "align",
            "响度目标",
            widget="select",
            choices=LOUDNESS_CHOICES,
            group=GROUP_SYNTH,
        ),
    )

    # ---- 导出 -------------------------------------------------------------
    audio_format: str = Field(
        default="m4a",
        description="纯音频导出格式；视频固定导出 MP4。",
        json_schema_extra=_at(
            "export",
            "音频格式",
            widget="select",
            choices=AUDIO_FORMAT_CHOICES,
            group=GROUP_EXPORT,
        ),
    )
    bitrate: str = Field(
        default="192k",
        description="有损音频默认码率。",
        json_schema_extra=ui_hints("码率", group=GROUP_EXPORT),
    )
    subtitle_formats: str = Field(
        default="srt",
        description="逗号分隔：srt / vtt / lrc / txt / ass。",
        json_schema_extra=_at("export", "字幕格式", group=GROUP_EXPORT),
    )
    subtitle_max_chars: int = Field(
        default=0,
        ge=0,
        le=80,
        description="单行字幕最大字数，0 为不切。",
        json_schema_extra=ui_hints("每行最多字数", widget="number", group=GROUP_EXPORT),
    )
    subtitle_encoding: str = Field(
        default="utf-8",
        description="字幕文件默认编码。",
        json_schema_extra=ui_hints(
            "字幕编码",
            widget="select",
            choices=ENCODING_CHOICES,
            group=GROUP_EXPORT,
        ),
    )
    burn_subtitles: bool = Field(
        default=False,
        description="视频导出时封装可开关字幕轨。",
        json_schema_extra=_at("export", "内嵌字幕轨", widget="switch", group=GROUP_EXPORT),
    )
