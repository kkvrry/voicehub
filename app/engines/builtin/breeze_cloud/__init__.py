"""Breeze Blue 云端插件包——BreezeTTS 2 的官方托管版（需密钥、按字计费）。

目录职责与 ``builtin/breeze_tts/`` 同一形状：

- :mod:`plugin`   元信息、能力声明、装配、情绪与标签规则——**入口**
- :mod:`settings` 配置模型（前端照它的 JSON Schema 渲染表单）
- :mod:`client`   HTTP 调用与错误翻译（路径参数、查询参数、两步克隆都在这里）
- :mod:`mapping`  统一参数 → 云端请求体 的映射表与标签写法
- :mod:`voices`   ``GET /v1/voices`` 的响应解析
- ``icon.svg``    平台图标（与本地那枚同形不同色）

与本地插件的分界：**能复用的只有情绪指令表与标签写法**，请求层各写一份。理由见
:mod:`plugin` 的模块 docstring（``kind`` 静态、凭据与计费不同、音色寻址方式不同）。

注册表扫到本目录的 :class:`BreezeCloudEngine` 即完成接入，主代码零改动。
"""

from app.engines.builtin.breeze_cloud.plugin import BreezeCloudEngine

__all__ = ["BreezeCloudEngine"]
