"""RVC 变声引擎插件——本机 audio.cpp 里的声→声变声（voice conversion）。

**它和 TTS 引擎不是一类**：TTS 是"给文本出声"，RVC 是"给音频换音色"、**保时长**。
接入却仍是同一套引擎契约——把要转换的源音频放进 ``extra["source_audio"]``，
音色用统一的 ``voice_id``，音频从 :class:`SynthesisResult` 回来。这样任何调用方
（配音、生成页、以后的批处理）都能按引擎清单选它，不必各自实现一份。

音色来源两条：

- **内置**：audio.cpp 的 RVC 包自带 ``default`` / ``manthos`` / ``chocola`` / ``fraise``；
- **自定义**：配置里的 ``voice_dir`` 目录下的 ``.pth`` / ``.pt``，按文件名列出，
  选中时发 ``voice_model_path``。**不需要转 GGUF、不需要在本项目里训练**。

请求按 audio.cpp 的 ``POST /v1/tasks/run`` 发（见 :mod:`client`）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.engines.base import (
    KIND_LOCAL,
    Capabilities,
    EngineError,
    EnginePlugin,
    SynthesisRequest,
    SynthesisResult,
    SynthesisSpec,
    VoiceList,
    VoiceMeta,
)
from app.engines.builtin.rvc import client
from app.engines.builtin.rvc.settings import RvcSettings

__all__ = ["BUILTIN_VOICES", "RvcEngine"]

#: RVC 包自带音色（``voice_id`` → 界面名）。
BUILTIN_VOICES: tuple[tuple[str, str], ...] = (
    ("default", "默认（v2）"),
    ("manthos", "Manthos"),
    ("chocola", "Chocola"),
    ("fraise", "Fraise"),
)

_PTH_SUFFIXES = (".pth", ".pt")


class RvcEngine(EnginePlugin):
    """RVC（audio.cpp 的 ``/v1/tasks/run``，task=vc）。"""

    key = "rvc"
    label = "RVC 变声"
    version = "1.0.0"
    homepage = "https://github.com/0xShug0/audio.cpp"
    intro = "音频换音色，保时长；不合成文本。"

    @classmethod
    def settings_schema(cls) -> type[BaseModel]:
        return RvcSettings

    def capabilities(self) -> Capabilities:
        return Capabilities(
            kind=KIND_LOCAL,
            # 内置音色 + 目录里的 pth，都列得出来。
            voice_listing=True,
            # 吃音频、吐音频：正文为空是正常形状（见网关的空正文判据）。
            voice_conversion=True,
            # 本机单模型服务：一次只跑一条，并发只会排队。
            max_concurrency=1,
            # 变声与语种无关（吃音频，按输入语言走），不声明语言面。
        )

    def synthesis_spec(self) -> SynthesisSpec:
        """只要源音频；输出恒为 wav。源音频经 ``extra.source_audio`` 传入。"""
        return SynthesisSpec(
            requires=(),
            formats=("wav",),
            extra_schema={
                "type": "object",
                "properties": {
                    "source_audio": {
                        "type": "string",
                        "title": "源音频",
                        "description": "要变声的音频路径（服务端本机可读）。",
                    },
                    "semitone_shift": {
                        "type": "integer",
                        "title": "移调（半音）",
                        "minimum": -24,
                        "maximum": 24,
                    },
                    "retrieval_blend": {
                        "type": "number",
                        "title": "检索混合",
                        "minimum": 0,
                        "maximum": 1,
                    },
                },
            },
        )

    def dynamic_mappings(self) -> dict[str, tuple[str, str]]:
        """声明这几个 ``extra`` 键确有落点（网关据此放行，describe 照它展示）。"""
        return {
            "source_audio": ("request.audio", "要变声的源音频路径。"),
            "semitone_shift": ("request.options.semitone_shift", "半音移调。"),
            "retrieval_blend": ("request.options.retrieval_blend", "检索混合率。"),
        }

    async def list_voices(self, cfg: BaseModel, *, token: str = "") -> VoiceList:
        """内置音色 + ``voice_dir`` 目录里的 ``.pth``/``.pt``。

        自定义音色的 ``id`` 用**文件名（不含扩展名）**，不用完整路径：音色 id 会
        被上游当成平台音色名一路传下来，而 Windows 路径里的盘符冒号会被
        "引擎前缀"那段逻辑切错。真要用哪条，由 :meth:`_pth_path` 在合成时按目录
        重新找回来，目录换了也不用改库里存着的音色。
        """
        assert isinstance(cfg, RvcSettings)
        items = [
            VoiceMeta(id=key, name=name, category="内置音色")
            for key, name in BUILTIN_VOICES
        ]
        why = ""
        folder_raw = (cfg.voice_dir or "").strip()
        if folder_raw:
            folder = Path(folder_raw).expanduser()
            if not folder.is_dir():
                why = f"音色目录不存在：{folder}"
            else:
                found = 0
                seen = {key for key, _name in BUILTIN_VOICES}
                for path in sorted(folder.glob("*")):
                    if not (path.is_file() and path.suffix.lower() in _PTH_SUFFIXES):
                        continue
                    if path.stem in seen:
                        # 与内置键同名时让内置的那条留下：一个 id 只能指一个音色。
                        continue
                    seen.add(path.stem)
                    items.append(
                        VoiceMeta(id=path.stem, name=path.stem, category="自定义音色")
                    )
                    found += 1
                if not found:
                    why = "音色目录里没有 .pth 文件。"
        return VoiceList(items=tuple(items), why=why)

    @staticmethod
    def _pth_path(cfg: RvcSettings, voice: str) -> Path | None:
        """音色 id → ``.pth`` 路径；内置键或不在目录里返回 ``None``。

        认三种写法：目录里的文件名（清单里的 id，可以不带扩展名）、绝对/相对路径
        （手填或老数据）、带 ``rvc:`` 前缀的平台音色 id（从音色库指派过来的那种）。
        """
        name = voice.split(":", 1)[1].strip() if voice.lower().startswith("rvc:") else voice
        if not name:
            return None
        direct = Path(name).expanduser()
        if direct.suffix.lower() in _PTH_SUFFIXES and direct.is_file():
            return direct
        folder_raw = (cfg.voice_dir or "").strip()
        if not folder_raw:
            return None
        folder = Path(folder_raw).expanduser()
        if not folder.is_dir():
            return None
        stem = Path(name).name
        if stem != name:
            return None
        for suffix in _PTH_SUFFIXES:
            candidate = folder / f"{stem}{suffix}"
            if candidate.is_file():
                return candidate
        return None

    async def synthesize(self, cfg: BaseModel, req: SynthesisRequest) -> SynthesisResult:
        """源音频 → RVC 变声 → wav。音色在 ``voice_id``：内置键或 pth 文件名。"""
        assert isinstance(cfg, RvcSettings)
        source = str(req.extra.get("source_audio") or req.reference_audio or "").strip()
        if not source:
            raise EngineError(
                "RVC 变声需要源音频：请在请求的 source_audio 里给出音频路径。"
            )
        audio = Path(source).expanduser()
        if not audio.is_file():
            raise EngineError(f"RVC 读不到源音频：{source}（文件不存在或已被移动）。")

        options: dict[str, Any] = {}
        voice = str(req.voice_id or "").strip()
        if voice:
            pth = self._pth_path(cfg, voice)
            if pth is not None:
                options["voice_model_path"] = str(pth)
            else:
                options["voice_id"] = voice.split(":", 1)[-1]

        raw_semitone = req.extra.get("semitone_shift", cfg.semitone_shift)
        raw_blend = req.extra.get("retrieval_blend", cfg.retrieval_blend)
        try:
            semitone = int(raw_semitone)
        except (TypeError, ValueError) as exc:
            raise EngineError(f"semitone_shift 必须是整数，收到 {raw_semitone!r}。") from exc
        if not -24 <= semitone <= 24:
            raise EngineError(f"semitone_shift 超出范围（-24..24）：{semitone}。")
        try:
            blend = float(raw_blend)
        except (TypeError, ValueError) as exc:
            raise EngineError(f"retrieval_blend 必须是数字，收到 {raw_blend!r}。") from exc
        if not 0.0 <= blend <= 1.0:
            raise EngineError(f"retrieval_blend 超出范围（0.0..1.0）：{blend}。")
        options["semitone_shift"] = semitone
        options["retrieval_blend"] = blend

        return await client.convert(cfg, audio, options, label=self.label)
