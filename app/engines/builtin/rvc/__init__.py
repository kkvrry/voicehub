"""RVC 变声引擎插件包——**一台引擎一个目录**。

- :mod:`plugin`   元信息、能力、音色清单与变声装配——入口
- :mod:`settings` 配置模型（服务地址、模型、音色目录、移调与检索）
- :mod:`client`   ``POST /v1/tasks/run`` 调用与响应解析

注册表扫到本目录的 :class:`RvcEngine` 即完成接入，主代码零改动。它是**声→声**
的变声（保时长），与 TTS 引擎并列存在于引擎清单里。
"""

from app.engines.builtin.rvc.plugin import RvcEngine

__all__ = ["RvcEngine"]
