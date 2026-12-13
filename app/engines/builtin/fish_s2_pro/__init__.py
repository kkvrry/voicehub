"""Fish Audio S2 Pro 引擎插件包——**一台引擎一个目录**。

本目录承接本机 audio.cpp 里的 ``fish_audio`` 家族（``POST /v1/audio/speech``）：
多语种零样本克隆，情绪与引导指令通过正文方括号标签（``[happy]`` / ``[whispering]``）
表达。与云端 ``fish_audio``（按量计费、平台音色 ID）分立，删除本目录即移除本机接入。
"""

from app.engines.builtin.fish_s2_pro.plugin import FishS2ProEngine

__all__ = ["FishS2ProEngine"]
