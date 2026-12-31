<h1 align="center">VoiceHub</h1>

<p align="center">
  <strong>管好一条音色，让它把整本书读完。</strong><br>
  本地优先的多引擎有声书、配音与音色生产工作台
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3da639?style=flat-square" alt="License: MIT"></a>
  <a href="https://github.com/kkvrry/voicehub/releases"><img src="https://img.shields.io/github/v/release/kkvrry/voicehub?style=flat-square&color=1f6feb" alt="Latest Release"></a>
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Vue_3-42b883?style=flat-square&logo=vuedotjs&logoColor=white" alt="Vue 3">
  <img src="https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite">
  <img src="https://img.shields.io/badge/platform-Windows-59636e?style=flat-square" alt="Platform: Windows">
</p>

<p align="center">
  <a href="#核心亮点">亮点</a> ·
  <a href="#工作区总览">工作区</a> ·
  <a href="#支持的引擎">引擎</a> ·
  <a href="#开放接入">开放接入</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#文档">文档</a>
</p>

---

VoiceHub 是一个**本地优先、单进程部署**的有声书与语音生产工作台。它以**音色**为中心，把 **6 家云端 TTS、9 款本机 TTS、声音转换、2 款 ASR 与本地对话/向量模型**收进同一套工作台——从整理音色库、电子书分章拆句、AI 角色分析、一键合成质检，到视频配音变声、音色清理与系统朗读桥接，全链路数据留在你自己的磁盘上，整个 `data/` 拷走即可换机器。

<p align="center">
  <img src="assets/screenshots/library.png" alt="音色库：左侧分类树，中间卡片列表，顶部筛选与标签">
</p>
<p align="center"><sub>音色库 —— 分类树、双轨声音特征筛选、标签与收藏</sub></p>

## 核心亮点

- **一条音色贯穿全程，换引擎不重做**
  试听、样例、角色分配、生成与成品全部指向同一条音色；修改角色/情绪/参数后旧音频自动保留，改回原样即可命中复用，不重复消耗付费额度。
- **统一表达词表，一次打标跨引擎适配**
  内置双轨声音特征词表：**6 组 34 情绪 + 25 感性原型 + 6 音色轴 + 5 语态轴**，配声学微提示、同义词实时联想与中英双语引导指令库，发送时按正文语言自动匹配中/英文指令。
- **有声书「一键执行」+ 自动质检闭环**
  支持书级方针与预检计划（`auto/plan`），从分章一路推进到合并导出；合成后可跑**声学前置检查 + ASR 无声调拼音回读比对**（同音字算一致、数字折叠等价），自动定位静音、截断与错漏读。
- **真·插件化 + 可托管本地运行时**
  TTS、ASR、LLM、向量模型与生产方全部采用「一个目录 = 一个插件」自描述契约；核心不捆绑模型权重，另提供 **`audio.cpp` 运行时托管工作区**，可一键下载/更新运行包、切换镜像并管理本机推理实例。
- **音频采集、清理与识别闭环**
  内置 **WebSocket 连续语音听写**（服务端 Silero VAD 分段）、**连接时自动补齐逐字稿**、**WASAPI 系统内录 + 托盘全局热键**，以及可裁剪、降噪、分离、带宽扩展的音色处理工作区。
- **开放接口 + Windows 系统级接入**
  除 `/api/v1` 外，原生提供 **OpenAI 兼容端点**（`/models`、`/audio/speech`、`/audio/transcriptions`）、阅读 App 直出 `/tts`，以及 **Windows SAPI 桥接**——Word、阅读器与系统朗读可直接调用本机音色库。

## 工作区总览

| 工作区 | 定位 | 关键能力 |
|---|---|---|
| **音色库 & 生成** | 音色资产与多引擎试听 | 本地 + 6 家平台音色统一入库（`hub.db`）、多样例管理、双轨词表筛选、单音色多引擎扇出对比 |
| **创作（`audiobook`）** | 有声书生产 | `.txt`/`.md`/`.epub`/`.mobi`/`.azw3`/`.srt` 导入、分章拆句、AI 分析与分配、**一键执行**、**自动质检**、BGM 混音、M4B/ZIP/字幕导出 |
| **配音（`dubbing`）** | 音视频配音、变声与字幕 | 抽音轨/人声分轨、停顿转录或 SRT/VTT 导入、**RVC / CosyVoice3 零样本变声重制**、时间轴与字幕双视图、变速贴齐、响度标准化 |
| **音色处理（`voiceclean`）** | 参考音频精修 | 波形框选裁剪、「人声分离 → 降噪 → 带宽扩展」链式处理、A/B 试听、安全替换原样例（原件进回收站） |
| **运行时（`audiocpp`）** | 本机推理托管 | 运行包下载与原地更新、镜像切换、实例启停与官方模型接口管理 |

## 功能细节

### 音色库与双轨词表

- **统一索引**：本地文件夹音色与平台音色（MiniMax、Fish Audio、Kitta Audio、BreezeTTS Cloud、MOSS、MiMo）统一写入 `hub.db` 并与 `voice.json` 双写同步，按官方分类归档、同卡展示与筛选。
- **声音特征词表**：6 组 34 规范情绪、25 个感性原型（6 气质象限）、6 音色轴、5 语态轴，附声学微提示与同义词实时联想；引导指令以中英双语成对存储，下发时自动匹配正文语言。
- **逐字稿与采集**：支持手填、`.txt` 读取、单条识别、**连接时自动补齐缺失逐字稿**（`auto_on_connect`）；浏览器录音自动重采样为 16 kHz WAV 并检测低音量；Windows 桌面托盘支持 **WASAPI loopback 系统内录**与全局热键起停。
- **可选语义向量**：内置 `bge-small-zh-v1.5`（512 维 INT8 ONNX，约 23 MB，按需下载，CPU 即可推理）。
- **安全删除**：删除本地音色或替换原样例时原件进系统回收站，可还原。

<p align="center">
  <img src="assets/screenshots/voice-detail.png" alt="音色详情：头像、标签、多条样例与主样例标记">
</p>
<p align="center"><sub>音色详情 —— 多条样例管理、主样例切换与特征标签编辑</sub></p>

### 有声书（`audiobook`）

- **导入与预处理**：支持 `.txt` / `.md` / `.markdown` / `.epub` / `.mobi` / `.azw3` / `.azw` / `.prc` 与 `.srt` 字幕项目；正则分章先预览再落盘；台词优先拆句，只切不改字。
- **AI 分析与配音分配**：对话模型推断说话人与情绪（支持批处理、只补未标注、自定义提示词与角色合并）。可编辑分配表支持逐角色选引擎与方式（预置 / 参考音频克隆 / 音色设计）；无对白书籍支持按章分配。
- **一键执行（`auto`）**：提供书级方针、预检计划（`auto/plan`）与编排执行器，支持外部 Agent 调用契约，覆盖全书流水线并按策略在关键节点停手确认。
- **自动质检（`qc`）**：旁路只读行音频，先跑**声学前置检查**（静音、尾音截断、时长异常），再做 **ASR 无声调拼音回读比对**（同音字算一致、数字段折叠等价）；可选疑似行阻断合并。
- **逐行合成与成品**：并发受引擎上限约束，失败可单行重试，改回原样自动恢复；支持单章/整本合并、静音/码率调节、BGM 混音（响度标准化）、SRT/LRC 字幕、分章 ZIP 与章节内嵌 M4B 导出。
- **按章执行**：章节右键可单独「分析本章对白」（只补未标注）、「合成本章语音」（只补未完成，缺音色先拦下）、「合并本章成品」，或「一键生成本章成品」串起分析、合成与合并；遇缺音色、未认人对白或合成失败停下并报原因，处理后重跑自动跳过已完成部分。

<p align="center">
  <img src="assets/screenshots/producer.png" alt="有声书创作页：流程步骤、逐行表格（角色 / 文本 / 情绪 / 音频 / 状态）与章节栏">
</p>
<p align="center"><sub>创作 —— 分章、拆句、分析、生成、质检、合并一体化；行表逐行可改</sub></p>

### 配音、变声与字幕（`dubbing`）

- **两条轻重路径**：支持音视频重配、变声重制（**RVC / CosyVoice3 零样本变声**），也支持「纯音频拖入即出 SRT」的仅字幕轻路径。
- **转录与编辑**：可选人声分轨，按停顿切段（−35 dB / 0.35 s 可调）或直接导入 SRT / VTT；字幕视图行内改字、换角色、拖时间码，失焦即提交并只重跑改动段，`Ctrl+K` 拆分、`Ctrl+J` 合并。
- **贴齐与导出**：按原时间码补静音、长段加速贴齐、越界顺延计数；响度可选视频 −16 / 播客 −19 LUFS；视频封装 MP4（画面拷贝、可选字幕轨），音频出 MP3 / M4A / WAV，字幕支持 SRT / VTT / LRC / TXT / ASS。

### 生成、语音识别与桌面体验

- **扇出生成**：同一音色可同时勾选多台引擎合成对比，表单字段、能力与映射由后端及插件自声明下发，前端零厂商分支。
- **语音识别与连续听写**：内置 `qwen3_asr` 与 `sense_asr` 插件；`/api/v1/asr/stream` WebSocket 由核心 **Silero VAD** 状态机分段（静音 700 ms 收段、起音回填 60 ms、本机引擎支持 `partial` 实时预览）。
- **外观与常驻**：支持 **5 套外观主题**（原色 / 纸质 / 青瓷 / 玻璃 / 舞台）× 浅/深色切换；Windows 下支持无窗口托盘常驻与开机自启。

<p align="center">
  <img src="assets/screenshots/synth.png" alt="生成页：左侧参考音频列，中间正文与语气词、情绪、引擎勾选，右侧合成参数与引导指令">
</p>
<p align="center"><sub>生成 —— 一条音色同时扇出给多台引擎，参数表单由插件自声明</sub></p>

## 支持的引擎

### 云端 TTS（6）

| 引擎 | 能力与音色来源 |
|---|---|
| MiniMax | 平台清单 + 克隆（国内站 / 国际站密钥不通用） |
| Fish Audio | 平台清单（含公开音色库）+ 克隆；情绪与演法写入正文标签 |
| Kitta Audio | 平台清单 + 克隆；供应商无关 v3 协议，情绪并入引导指令 |
| BreezeTTS Cloud | Breeze Blue 官方托管；平台清单 + 克隆 + 描述设计，按字计费 |
| MOSS | MOSS 2.0；公开/私有音色库（按场景归档）+ 克隆 + 描述设计 |
| MiMo | 预置音色 + 参考音频复刻 + 描述设计 |

### 本机 TTS 与声音转换（10）

| 引擎 | 能力与音色来源 |
|---|---|
| GPT-SoVITS | 参考音频 + 参考文本克隆 |
| BreezeTTS 2 | 音色库供给 + 一句话描述音色 |
| IndexTTS2 | 音色库供给，带情感控制 |
| dots.tts | 音色库供给 |
| VoxCPM2 | 参考音频克隆 + 一句话描述音色 |
| CosyVoice3 | 参考音频克隆 + 跨语种 + 指令控制 + **零样本变声** |
| Fish Audio S2 Pro | 参考音频克隆 + 方括号表达标签与语气词 |
| Qwen3-TTS | 参考音频克隆（需逐字稿），10 种语言 |
| OmniVoice | 参考音频克隆（需逐字稿），600+ 语言 |
| RVC | **声音转换**（模型清单式变声，用于配音工作区） |

### 语音识别（2）

| 引擎 | 形态与说明 |
|---|---|
| Qwen3-ASR | 本机 / 局域网外部服务（30 种语言 + 22 种中文方言） |
| SenseVoice-Small | 本机 / 局域网 `audio.cpp` 实例（21 种语言） |

> 云端引擎填 API Key，本机引擎填服务地址；核心不下载权重，除用户显式在 **`audio.cpp`** 工作区触发的运行时与模型管理外，所有推理服务需自行启动。

## 开放接入

### OpenAI 兼容端点（`/api/v1`）

第三方阅读 App、客户端与脚本可直接接入，无需额外插件：

| 端点 | 用途 |
|---|---|
| `GET /models` | 列出 `tts-1` / `tts-1-hd` / `gpt-4o-mini-tts` / `auto`、已启用引擎 key 与当前识别引擎 |
| `POST /audio/speech` | 语音合成：`voice` 填音色 ID 或名称，支持 mp3 / opus / aac / flac / wav / pcm（按需经 ffmpeg 转码） |
| `POST /audio/transcriptions` | 语音转写：上传音频，支持 `json` / `text` / `verbose_json` |
| `GET/POST /tts` | 第三方阅读 App 直出音频接口 |
| `WS /asr/stream` | 连续麦克风流式听写（服务端 Silero VAD 分段） |

```bash
curl http://127.0.0.1:17865/api/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"model":"tts-1","voice":"胡桃","input":"你好。"}' -o out.mp3
```

回环请求默认免令牌；配置 `access_token` / `VOICEHUB_TOKEN` 后非回环请求带 `Authorization: Bearer <令牌>` 或 `X-VoiceHub-Token`。

### Windows 系统朗读（SAPI 桥接）

安装 SAPI 语音引擎后，所有走 SAPI 的程序（阅读器、Word、资源管理器、无障碍朗读）都能直接使用 VoiceHub 的音色与自动路由；本机服务不可用时自动回落系统默认音色。

```powershell
powershell -ExecutionPolicy Bypass -File packaging/sapi_bridge/install.ps1
```

前置要求：Rust 工具链（编译原生桩）与 .NET Framework 编译器。默认不修改系统默认音色，需切换可加 `-SetDefault`。详情见 [`docs/sapi-bridge.md`](docs/sapi-bridge.md)。

## 快速开始

### 启动方式

| 方式 | 命令 | 说明 |
|---|---|---|
| Windows 便携包 | 从 [Releases](https://github.com/kkvrry/voicehub/releases) 下载解压 | 开箱即用，含便携 FFmpeg |
| 源码 · Windows | `start.bat` | 自动 `uv sync`，前端缺失或过期时自动构建 |
| 源码 · macOS / Linux / Git Bash | `./start.sh` | 同上（测试与打包仅在 Windows CI 验证，无托盘） |
| 托盘常驻 | `start-tray.vbs` | 无窗口运行，支持开机自启与内录热键 |
| 本地打便携包 | `uv sync --group package` → `uv run --group package python packaging/build.py` | 产出 `dist/` 与 zip |
| 触发发版 | `git tag v0.1.7 && git push --tags` | `release.yml` 自动打包、按凭据可选签名并上传 Release |

源码运行需要 [uv](https://docs.astral.sh/uv/getting-started/installation/) 与 Node.js（构建前端）。

### 三步上手

1. 启动后访问 <http://127.0.0.1:17865>。
2. 在「设置 → 目录」添加音色库扫描根，或在「引擎」启用云端/本机引擎并填写密钥或地址。
3. 在「生成」页挑一条音色试听；切到「创作」导入书稿即可开始生产有声书（或用「配音」处理音视频与字幕）。

### 常用运行参数

- **监听地址与端口**：`--host` / `--port`、`VOICEHUB_HOST` / `VOICEHUB_PORT` 或 `config.json`。
- **局域网与 HTTPS**：`--host 0.0.0.0` 建议同时配置 `VOICEHUB_TOKEN`（`access_token`）；非回环默认启用自签 HTTPS（浏览器麦克风需要 https 或 localhost），可用 `--https` / `--no-https` 或设置页覆盖。
- **数据目录与单实例**：默认 `./data`，可用 `VOICEHUB_DATA_DIR` 指定；同一数据目录仅允许一个服务进程（`data/service.lock`）。

## 开发

```bash
uv sync
uv run python -m uvicorn app.main:app --reload --port 17865     # 后端
cd web && npm install && npm run dev                            # 前端开发（代理 /api）
cd web && npm run typecheck && npm test && npm run build        # 类型检查、单测与构建

uv run ruff check app/ tests/                                   # 静态检查
uv run pytest                                                   # 后端测试
uv run python scripts/smoke.py --base http://127.0.0.1:17865    # 接口冒烟（会写入扫描根，勿对正式数据跑）
node scripts/shot.mjs http://127.0.0.1:17865/ ./.shots/vh-shots # 界面自检 + 截图
```

### 项目结构

```text
app/                 FastAPI 后端（同时托管前端构建产物）
  domain/            模型、双轨词表、双语预设与纯规则（零 IO）
  usecase/           音色库、引擎调度、合成网关、ASR/流式听写、内录
  infra/             原子写、SQLite、配置、受管子进程、FFmpeg、日志
  engines/builtin/   16 款 TTS/VC + 2 款 ASR 插件（一目录一插件）
  llm/builtin/       对话模型通道（DeepSeek、LM Studio）
  embedding/builtin/ 本地语义向量插件（bge-small-zh-v1.5）
  producers/builtin/ 内置工作区（audiobook / dubbing / voiceclean / audiocpp）
  api/               HTTP / WebSocket 路由（唯一前缀 /api/v1）
web/                 Vue 3 + TypeScript + Vite 前端
packaging/           便携包打包脚本、托盘壳与 SAPI 桥接
data/                config.json、hub.db、项目库、缓存、录音、日志
```

## 文档

| 文件 | 说明 |
|---|---|
| [`docs/design.md`](docs/design.md) | 总体架构、音色模型、插件协议、ASR/流式识别、API 与前端规范 |
| [`docs/request-spec.md`](docs/request-spec.md) | 合成请求字段、单位、取值、语气词与映射边界 |
| [`docs/voice-taxonomy.md`](docs/voice-taxonomy.md) | 双轨声音特征词表、情绪与引导指令双语预设规范 |
| [`docs/engine-integration.md`](docs/engine-integration.md) | 引擎接入契约、目录结构、请求链路与接入步骤 |
| [`docs/audiobook-flow.md`](docs/audiobook-flow.md) | 有声书数据模型、阶段、状态、质检、失效与成品规则 |
| [`docs/audiobook-auto.md`](docs/audiobook-auto.md) | 有声书一键执行：书级方针、预检与编排执行器 |
| [`docs/media-pipeline.md`](docs/media-pipeline.md) | 配音工作区：数据、变声、剪辑、执行与导出 |
| [`docs/sapi-bridge.md`](docs/sapi-bridge.md) | Windows SAPI 桥接：令牌注册、格式协商与回落 |

## 使用边界

音色克隆与复刻只用于自有声音或已获得授权的声音；接入平台时遵守其服务条款，产物与用途由使用者负责。仓库内的引擎图标除 DeepSeek 与 LM Studio 外均为自绘；DeepSeek 与 LM Studio 图标仅用于标识对应服务。

## 相关项目

除随包附带的 FFmpeg 外，本仓库不包含也不分发下列引擎的代码与模型权重：

- 云端服务：[Fish Audio](https://fish.audio) · [Kitta Audio](https://kittaaudio.com) · [MOSS](https://platform.moss.cn) · [MiMo-Audio](https://github.com/XiaomiMiMo/MiMo-Audio)
- 本机 TTS / 变声：[GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) · [IndexTTS](https://github.com/index-tts/index-tts) · [CosyVoice](https://github.com/FunAudioLLM/CosyVoice) · [Breeze TTS 2](https://github.com/breezeblue-ai/breeze-tts) · [VoxCPM](https://github.com/OpenBMB/VoxCPM) · [Fish Speech](https://github.com/fishaudio/fish-speech) · [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) · [OmniVoice](https://github.com/k2-fsa/OmniVoice) · [audio.cpp](https://github.com/0xShug0/audio.cpp)
- 语音识别：[Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) · [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)
- 基础设施：[FFmpeg](https://ffmpeg.org) · [uv](https://docs.astral.sh/uv)

## 许可证

VoiceHub 服务端与前端采用 [MIT](LICENSE) © 2026 kkvrry。项目自身的运行依赖均为宽松许可（MIT / BSD / Apache-2.0），不引入 copyleft 义务。

通过插件接入的 TTS 引擎、模型权重与云服务各有独立的许可与商用条款，请自行确认。
