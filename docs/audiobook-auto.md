# 有声书一键执行

> 内置生产方 `app/producers/builtin/audiobook/` 的「一键执行 / 一键继续」设计契约与实现说明：按钮语义、书级方针、预检、编排执行器、存储与闸门、外部 Agent 的 HTTP 契约及前端落点。
> 数据模型、阶段规则与失效口径见 [audiobook-flow.md](audiobook-flow.md)；本文只写一键执行这一层，不重复阶段细节。

## 1. 目标与边界

### 1.1 按钮语义

| 现场 | 行为 |
|---|---|
| 没有运行状态 | 从头开始，一路跑到这本书合并完成 |
| 已有进行中的过程 / 运行状态 | 继续走完，补全所有步骤到合并完成 |
| 编排进行中 | 同一个位置变成「停止」 |

「继续」不靠记忆上一次跑到哪，而靠**每次执行前重算步骤状态**：产物齐全度 × 签名一致性是唯一真值，行指纹命中即跳过、合并签名命中即跳过。所以「一键执行」在语义上等于**幂等的「补全到合并完成」**——同一条链调一次和调三次结果相同，已完成的不重做、不重复计费。

### 1.2 范围与架构边界

- **进程内粗粒度编排，HTTP 只做薄控制面**：多步流水线的推进、重试判定、音色复核与状态结算全部在服务进程内直接调用 Python 服务层完成，避免前端或外部 Agent 逐个拼装几十个细粒度接口造成状态碎片与错误放大；HTTP 只暴露极少数粗粒度端点（预检、写方针、启动、查状态、取消）。
- **为什么外部 Agent 以 HTTP 为第一契约**：同一数据目录由单实例锁（`data/service.lock`）独占，外部调用方不能另起进程直接导入代码写 SQLite。经由运行中服务的 HTTP 接口调用，天然支持跨进程、跨语言与局域网访问，同时统一过单实例写闸门与幂等通道。本阶段不做内部 Agent、不做 MCP server、不做 CLI、不做 skill；后续若需要给本地 AI 工具提供 CLI 或 MCP 入口，也应定位为 **HTTP 之上的极薄适配层**，不绕开服务进程。
- **薄路由、厚服务**：`api.py` 只做请求解析、调服务层与错误映射；凡编排器与 HTTP 共用的校验、复核、写闸门、取消联动与音色应用逻辑，必须下沉到服务层，确保业务能力首先是纯 Python 函数，HTTP 只是它的一层薄壳。
- **不新增状态真值**：步骤状态仍只在 `steps.py` 生成，产物与签名仍是判据来源。
- **不写插件全局设置**：方针是**书级意图**，不落 `config.json`。

### 1.3 为什么方针先行

「这本书需不需要对话」决定后面有没有步骤：

- **需要对话**：拆句要识别对白 → 分析要认人 → 旁白之外每个角色还要一颗音色。
- **不需要对话**：整本按旁白念 → 分析这一步是「无需分析」（`na`，不算欠账）→ **只需要确认一颗旁白**。

所以一键执行的第一步不是开跑，而是确认方针；方针没确认就跑，等于让执行器替用户猜「这本书要不要分角色」，猜错要重拆、重做音频。

## 2. 现状：可复用的基础与缺口

### 2.1 已经有的基础

| 能力 | 位置 | 一键执行怎么用 |
|---|---|---|
| 步骤静态契约（依赖、可否自动、是否破坏性、动作入口、`kind`、`exclusive`） | `steps.py::_STEP_SPECS` | 编排器按它决定调哪个入口、要不要放行，不写死路径 |
| 步骤动态状态与编排描述 | `steps.py::project_steps` / `_auto_plan` | 每步推进前重算一次；`next` / `remaining` / `blocked` / `actions` 直接用 |
| 唯一任务工厂（心跳、终态兜底、收尾回调、停机取消） | `pipeline.py::_start_job` | 父任务与子任务都走它，不另造一套 |
| 项目级闸门 | `pipeline.py::running_job` / `_ensure_idle`（每次先 `reclaim_jobs`） | 子任务照旧独占；父任务不占独占名额（见 §5.1） |
| 行级占位 | `store_rows.py::claim_row` / `release_row` | 不绕过 |
| 行指纹与合并签名 | `fingerprint.py` / `signature.py` / `merge_stage._can_skip` | 「继续」不重做的依据 |
| 过期音频复活 | `pipeline.py::_settle_stale` | 推进前先结算，避免把能复活的行排进待生成 |
| 引擎停机语义 | `audio_stage.py::AudioStage.synthesize` 内 `halt_engine` | 剩余行留「待生成」，子任务仍正常结束为 `done`；一键执行靠重算步骤状态停手 |
| 音色写入 | `store_voices.set_voice` / `set_voices` / `set_chapter_voices` | `set_voices` / `set_chapter_voices` 返回真正变化的角色/章，调用方只作废这些；`set_voice` 直接覆写且无返回值，「只补空缺」与复核过滤需在服务层完成 |
| AI 与随机分配 | `assist/voice_assign.py`（`VoiceAssignTask`、`random_assignment`、`_random_pool` / `_random_picks`） | 角色分配复用既有任务与随机入口；旁白随机复用其底层候选池与挑选函数，不写第二条判定链 |

### 2.2 缺口

1. **没有序列执行器**：`_auto_plan` 只描述，不执行。
2. **没有跨步父任务**：`jobs` 一个 `kind` 一个任务，没有父子与计划快照。
3. **没有书级方针**：拆句选项之外全是插件全局设置；「这本书要不要对话」只存在于 `projects.split_dialogue` 这一列里，没有意图与生效之分。
4. **音色分配不在链路里**：`audio` 步在有行没音色时 `runnable=false`，新书一键执行必然卡在生成前。
5. **部分业务复核与取消联动仍在路由层**：`voices/batch`、`chapter-voices` 的复核过滤写在 `api.py`；`POST /jobs/{id}/cancel` 只置库标志、不触发同步合并取消，编排器无法直接复用。
6. **插件没有幂等通道**：宿主的幂等表在 `hub.db`，插件用不上。
7. **编排进行中没有写闸门**：父任务 `exclusive=0`，现有 `running_job()` 拦不住并行会话的写操作与单步触发。
8. **预检可能跑两趟**：全局「生成后预检」开着时，`_after_audio` 会自动起一趟。

`interrupted`（进程崩了留下的任务）**不自动恢复**——这是有意的：再次调用即续跑，自动重启反而会在用户不知情时花钱。

## 3. 方针（policy）

### 3.1 定位

方针是这本书的**意图**：一次确认、可反复执行。执行器负责把它落到既有设置与映射上，落地的结果仍然走原来的字段与判据。

- 写方针**不立即改**任何生效设置；由执行器在对应步骤之前落地。
- 方针不新增状态真值：它只决定「这一步按什么参数跑」。

### 3.2 字段

| 字段 | 取值 | 缺省 | 落到哪 |
|---|---|---|---|
| `version` | `1` | `1` | 不认识的版本直接拒绝 |
| `dialogue` | `true` / `false` | 未确认 | `projects.split_dialogue`，在拆句前落地 |
| `chapters.pattern_key` | 分章模式键 | 项目已有值 | `split_project`，**只在没有章时**执行 |
| `split.mode` | `rule` / `paragraph` / `none` | 项目已有值 | `save_split_options`（服务层校验后落库） |
| `split.quote` | 引号写法键 | 项目已有值 | 同上 |
| `split.max_chars` | 50–2000 | 项目已有值 | 同上 |
| `narrator.strategy` | `keep` / `voice` / `random` / `manual` | `keep` | `voices['旁白']`；按章时走 `chapter_voices` |
| `narrator.engine` / `voice_id` / `voice_name` / `sample_mode` / `sample_file` | 音色凭据 | 空 | 服务层音色应用（复用复核与 `design_rev`） |
| `narrator.overwrite` | `true` / `false` | `false` | 覆盖已有旁白音色 → 破坏性 |
| `narrator.scope` | 音色范围键（同 `voice_scope`：`all` / `local:<目录>` / `engine:<key>`） | `["all"]` | 随机分配时的候选范围 |
| `narrator.chapters[]` | `[{chapter_id, engine, voice_id, …}]` | 空 | 服务层按章音色应用（仅全书无对白时生效） |
| `roles.strategy` | `keep` / `random` / `ai` / `manual` | `keep` | 服务层批量音色应用 |
| `roles.scope` | 音色范围键 | `["all"]` | 候选范围 |
| `roles.choices` | `{角色: {engine, mode, …}}` | `{}` | 收窄候选，复用 `voice_assign` 的偏好解析 |
| `roles.overwrite` | `true` / `false` | `false` | 覆盖已有音色 → 破坏性 |
| `qc.strategy` | `off` / `on` / `block` | 跟随全局「生成后预检」 | 预检步；`block` = 有疑似行就停在合并前（仍受全局底线约束，见 §3.4） |
| `merge.force` | `true` / `false` | `false` | `merge_all(force=…)` |
| `allow_destructive` | `true` / `false` | `false` | 放行会重建产物的动作 |

分析跑不跑**没有单独开关**：它由 `dialogue` 决定——有对白就认人，没有对白这一步本来就是 `na`。给「有对白但不做分析」留一个开关只会造出一批写着占位「对话」、又没有音色的行，卡在生成前。

### 3.3 两条分支与字幕项目

| | `dialogue = true` | `dialogue = false` |
|---|---|---|
| 拆句 | 识别对白 | 整篇按旁白 |
| 分析 | 认人 + 标情绪 | `na`（无需分析，不算欠账） |
| 要确认的音色 | 旁白 + 每个角色 | **一颗旁白** |
| 分配表 | 按角色 | 按章（`chapter_voices` 只在无对白时生效） |

预检必须把「这本书要确认几颗音色」算出来：`dialogue=false` 是 1，`dialogue=true` 是 1 + 角色数。无对白时 `chapter_voices` 为空即可——`mapping_for` 会回落到 `voices['旁白']`，与「只需要确认一个旁白」完全一致。

**字幕项目（`kind == "subtitle"`）**：导入时已有章节、行与原字幕时间码（`start_ms` / `end_ms`），`steps.py` 已隐藏 `chapters` 与 `sentences` 两步。一键执行对字幕项目**永不触发分章或重拆句**（重拆会丢失时间码），`split.*` 与 `chapters.*` 字段忽略；`dialogue` 按现有行是否含对白自动推导（或仅用于确认是否执行对白分析，不改行结构）。

### 3.4 与既有设置的关系

- 插件全局设置（合成并发、合并格式、响度、字幕、BGM、预检开关、分析通道 / 模型 / 提示词）**保持原位**，一键执行按现状读取，方针不覆盖。
- **预检与全局设置的边界**：`qc.strategy` 控制编排器是否跑 `qc` 步及是否在合并前按疑似行停手；但当全局开启「疑似行阻断合并」（`qc_block_merge=true`）时，`merge_stage` 的阻断底线仍生效（即使 `qc.strategy` 为 `on` 或 `off`，若已有疑似行仍会被合并闸门拦下，预检 `auto/plan` 需如实暴露该阻断原因）；当全局 `qc_acoustic` 与 `qc_asr` 均为关时，`qc.strategy="on"` / `"block"` 在预检期即标为不可执行。
- 方针与 `projects.split_*` **解耦**：写方针不改拆句选项，执行器在拆句前通过 `save_split_options` 落地。选项变了而章里已有行 → 重拆会重建产物 → 需要 `allow_destructive`。
- 音色只补空缺：已指定的不动（旁白与角色口径一致，覆盖已有音色均需对应 `overwrite=true` 且 `allow_destructive=true`）。这是「继续」语义的关键，也是幂等的关键——底层 `set_voices` / `set_chapter_voices` 只返回真正变化的角色或章节，只作废这些音频。

### 3.5 校验与存储

- `PUT` 时校验取值（模式、引号、字数上限、范围键、策略词表）；未知字段忽略；`version` 不认识 → 拒绝。
- 引擎与音色是否仍可用**不在写入时判**，留到执行时复核（音色可能被删、引擎可能没启用）。
- 存储：`projects.policy`，JSON 文本，空串 = 方针未确认。老项目读出空方针 → 预检按「未确认」处理，不猜。
- 迁移走 `store._migrate`（`ALTER TABLE … ADD COLUMN`），老库零改动可用。

## 4. 预检（plan）

### 4.1 `GET /projects/{project_id}/auto/plan`

只读：不写库、不建任务、不动产物。它回答「现在按当前方针一键执行，会发生什么、还差什么」。

| 字段 | 内容 |
|---|---|
| `policy` / `policy_confirmed` | 当前方针与是否已确认 |
| `needs` | `dialogue` 判定、`voices_required`、`voices_missing`（还差几颗、分别是谁） |
| `steps` | 每步 `state` / `runnable` / `reason` / `counts` / `running`——直接来自 `project_steps` |
| `next` / `remaining` / `blocked` / `actions` | 直接来自 `_auto_plan` |
| `destructive` | 会重建产物的动作清单（重分章、整章重拆、覆盖音色、强制重合并）及各自影响 |
| `environment` | 已启用引擎、分析通道就绪度、ASR 可用性 |
| `estimate` | 待生成行数、待合并章数（不给耗时承诺） |
| `ready` / `reasons` | 现在能不能跑；不能跑的原因逐条列出 |

### 4.2 与 `detail.auto` 的关系

`detail.auto` 保持原样（前端与契约测试已依赖）。`auto/plan` 是它的**超集**：同一份 `project_steps` 结果 + 方针 + 音色缺口 + 破坏性清单。判据仍只在 `steps.py` 生成，别处不写第二份。

## 5. 编排执行器

### 5.1 父任务

- `kind = "auto"`，**`exclusive = 0`**。理由：`running_job` / `_ensure_idle` 只看 `exclusive = 1` 的最新任务，父任务若占独占名额，会挡住自己起的子任务。
- 仍走 `_start_job`：心跳、终态兜底、`shutdown()` 取消全部复用。
- 同一项目同时只允许一个在跑的父任务：`jobs` 上加部分唯一索引（`kind='auto' AND state IN ('running','cancelling')`），并在起任务前再查一次。
- `total` / `done` = 计划步数 / 已完成步数；`message` = 当前步的一句话；计划与进度快照写进 `jobs.plan`。
- 详情页的 `job` 字段取的是「最近一条任务」，子任务完成后 `detail.job` 会停在刚 `done` 的子任务上（而父任务仍在推进后续同步步骤如合并）。因此一键执行的权威状态是 `GET …/auto`，同时 `detail` 附带精简的 `auto_job`（当前在跑或最近一次父任务摘要），避免前端刷新页面后因 `detail.job` 已终态而停止轮询；步骤卡上的 `running` 仍按子任务的 `kind` 与 `merge_running` 判。

### 5.2 串行推进

每一步的循环：**重算 `project_steps` → 判 `runnable` 与破坏性 → 调该步既有入口 → 等终态 → 重算验证结果 → 记 `plan.steps[i]`**。

- 不绕过既有闸门：`claim_row`、`_ensure_idle`、合并锁、`reclaim_jobs`、单实例锁照旧生效。
- 等终态：优先直接 `await` 子任务对象（`_start_job` 建的那个）；拿不到时退化为轮询 `store.job`。子任务标完终态后它的收尾回调已经跑完，不会与下一步撞锁。
- **防死循环与结果判据**：每个步骤在一轮编排内至多执行一次。推进结束后必须重算 `project_steps`——即使子任务 `jobs.state` 落为 `done`（例如 `audio` 步遇到引擎停机、停用引擎跳过或单行失败，或 `analysis` 仍有模型漏标行），只要该步状态未达到 `done` / `na`，编排器就立即停手并把父任务落为 `blocked` 或 `failed`，不继续推进到 `merge`，也不自动循环重试。

### 5.3 每步的执行语义

| 步骤 | 一键执行怎么做 | 停手条件 |
|---|---|---|
| `chapters` | 仅 `kind="book"` 且**没有章**时跑 `split_project(pattern_key)`；字幕项目跳过 | 已有章且模式与方针不一致 → 破坏性，需放行 |
| `sentences` | 仅 `kind="book"`：先经 `save_split_options` 落方针拆句选项；默认 `scope="pending"`（只补没行的章），`todo` 时等价全拆；字幕项目跳过 | 已有行且选项与当前不同 → 重拆破坏性，需放行 |
| `analysis` | `dialogue=false` 或没有对白行 → 跳过（`na`） | 任一请求失败即整步失败；或结束后仍有未标注对白行（`state != "done"`）→ 停手 |
| 音色 | 按方针补空缺，不覆盖已有（见 §5.4） | 策略是 `manual` 且仍缺音色，或应用后仍缺音色 → 停手 |
| `audio` | `prepare_audio`（放线程）+ `start_audio_planned`（事件循环线程） | 结束后重算 `audio.state != "done"`（含引擎停机留「待生成」、单行失败、停用引擎跳过）→ 停手，不进合并 |
| `qc` | `off` 跳过；`on` 跑完不额外阻断；`block` 有疑似行则停在合并前 | `qc` 不可运行（如声学与 ASR 全关）；或 `block` 且完整章里有疑似行 → 停手 |
| `merge` | `merge_all(force=…)` 放线程（ffmpeg 同步阻塞） | 中途失败或被全局 `qc_block_merge` 阻断；保留已完成章（签名已写回，再点只补剩下的） |

`merge` 步的 `force` 由方针自身表达（`merge.force`），不再要求 `allow_destructive`——它只覆盖成品，不动行与行音频。

「音色」不是步骤卡上的一步，是编排器在 `audio` 之前插的一个动作：现有链路里它只能由人点，所以 `audio` 步在缺音色时 `runnable=false`；一键执行要跑通就必须把这一步收进链路。

### 5.4 音色分配

- **只补空缺，不动已指定的**。覆盖已有旁白（`narrator.overwrite=true`）或已有角色（`roles.overwrite=true`）均会作废音频，属破坏性，需要 `allow_destructive=true` 放行。
- 旁白：`keep`（已有就不动）/ `voice`（走服务层复核后写入，不同值覆写需放行）/ `random`（无对白且按章时复用 `_random_chapters`；单颗旁白复用 `voice_assign` 的 `_random_pool` 与 `_random_picks`，因 `speakers()` 不含旁白，不能直接传给角色版 `random_assignment`）/ `manual`（不自动，缺了就停手）。
- 角色：`keep` / `random`（`random_assignment`）/ `ai`（`VoiceAssignTask` 出提案 → 走与 `PUT /voices/batch` **同一条**服务层复核与应用路径）/ `manual`。
- 应用必须复用同一条复核链（音色仍在库里、能落到这台引擎、`design_revision` 一并记下），不写第二条判定链：`api.py` 里 `voices`、`voices/batch` 与 `chapter-voices` 的复核与应用逻辑统一下沉到服务层，HTTP 与编排器共用。
- 一键执行**不弹人工预览**（那就不是一键了）；提案原文与 `reason` 记进 `plan` 快照，事后可查；`plan.steps` 里记下 `applied` / `skipped`。
- 旁白不走 AI 匹配：`speakers()` 不含旁白，AI 任务没有旁白的台词上下文可依据。

### 5.5 破坏性放行

`allow_destructive=false`（默认）时，遇到会重建产物的动作就停在 `blocked`，把原因与影响写进 `plan.blocked`。用户或 Agent 改方针放行后再次调用即继续。放行只对当前方针生效，不记在别处。

### 5.6 取消

取消逻辑从路由层下沉到 `service.cancel_job(job_id)`（`POST /jobs/{job_id}/cancel` 直接调用它）：

- 置父任务 `cancel_requested = 1`；
- 立即联带取消归属该父任务（`parent_id` 匹配）且正在跑的子任务，并在当前处于合并步时同步调用 `output.cancel(project_id)`，不等 `merge_all` 线程自然结束；
- 执行器在每步边界与等待子任务时同样检查取消标志。取消后已完成的步骤与产物全部保留。

### 5.7 失败与续跑

父任务的 `jobs.state` 只有在整本跑到合并完成时才是 `done`；其余终态都带 `plan.status` 说明停在哪：

| 终态 | `plan.status` | 含义 |
|---|---|---|
| `done` | `done` | 合并完成 |
| `failed` | `blocked` | 停在卡点（缺音色、破坏性未放行、引擎停机、预检阻断）：`plan.blocked` 给出步骤、原因与下一步 |
| `failed` | `failed` | 某步真的失败（分析请求失败、合并中途失败）：`plan.blocked` 给出步骤与上游原话 |
| `cancelled` | `cancelled` | 用户或 Agent 取消 |
| `interrupted` | `interrupted` | 进程没了；再次调用即续跑 |

- 不自动重试：失败与卡点都等下一次调用。
- 续跑不重复计费：行指纹命中即跳过，合并签名命中即跳过。

## 6. 存储扩展

| 位置 | 改动 | 用途 |
|---|---|---|
| `jobs.parent_id` | `TEXT NOT NULL DEFAULT ''` | 子任务指向父任务 |
| `jobs.plan` | `TEXT NOT NULL DEFAULT ''` | 父任务的计划与进度快照（JSON） |
| `projects.policy` | `TEXT NOT NULL DEFAULT ''` | 书级方针（JSON） |
| 新表 `auto_requests` | `key` / `fingerprint` / `job_id` / `pending` / `created_at` | 插件自己的幂等键 |
| 部分唯一索引 | `jobs(project_id) WHERE kind='auto' AND state IN ('running','cancelling')` | 同一项目至多一个在跑的父任务 |

幂等表的四态语义（`new` / `replay` / `pending` / `conflict`）与宿主 `idempotent_begin` 一致，但落在插件自己的库里：插件拿不到 `hub.db`，也不该为此改宿主。

## 7. 幂等与并发

### 7.1 幂等

`POST /projects/{project_id}/auto` 认 `Idempotency-Key` 头：

| 状态 | 行为 |
|---|---|
| `new` | 抢占占位 → 预检通过后建父任务、回填 `job_id` 并清 `pending`，返回 202 与任务 id |
| `replay` | 返回同一父任务（202），不重跑 |
| `pending` | 同一键的另一次请求在跑 → 409（`auto_in_progress`） |
| `conflict` | 键相同但请求内容不同 → 409（`idempotency_key_conflict`） |

指纹 = 项目 id + 方针 + 请求体（不含时间）。**预检拒绝或建任务前抛异常时必须 `abandon` 释放 `auto_requests` 占位**，避免同一键被永久卡死在 409；过旧记录按时间窗口清理（与宿主幂等策略对齐）。

**不带 `Idempotency-Key` 时**：受「同一项目只允许一个在跑的父任务」保护，若已有在跑父任务直接返回 **409 `auto_in_progress`**（与 §8.4 统一，不静默吞掉冲突）。

### 7.2 写闸门

父任务 `exclusive = 0`，既有 `running_job()`（只查 `exclusive = 1`）拦不住编排期间的外部写入。需在服务层新增统一闸门 `_ensure_no_auto(project_id)`（在写入与单步入口调用，HTTP 与内部调用共用），有在跑的父任务时返回 **409 `auto_in_progress`**，拒绝会与编排互相踩的操作：

- 文本与结构：分章、改拆句选项、拆句 / 重拆章、文本处理应用、改章节正文、清空章行、删章、删项目；
- 行与角色：改行、批量改行、拆 / 并行、自动合并旁白、删行、改行参数、单行重试、合并角色；
- 音色与方针：单/批量角色音色、按章音色、改方针；
- 手动单步触发：手动启动 `analysis` / `audio` / `qc` / `merge`。

读接口与取消（`GET`、`POST /jobs/{id}/cancel`）不受影响。

### 7.3 与既有闸门的关系

不绕过任何既有闸门。父任务 `exclusive = 0` 是唯一的新增例外，理由见 §5.1；它不放开行级占位，也不放开合并锁。

## 8. 外部 Agent 的 HTTP 契约

### 8.1 端点

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/projects/{project_id}/policy` | 读方针（未确认时为空） |
| `PUT` | `/projects/{project_id}/policy` | 写方针（只校验，不落地） |
| `GET` | `/projects/{project_id}/auto/plan` | 预检：会发生什么、还差什么 |
| `POST` | `/projects/{project_id}/auto/plan` | 草稿方针只读预检（不落库，用于界面实时预览） |
| `POST` | `/projects/{project_id}/auto` | 起编排，202 + 父任务 |
| `GET` | `/projects/{project_id}/auto` | 读在跑 / 最近一次父任务与 `plan` 快照 |
| `GET` | `/jobs/{job_id}` | 任务进度（复用） |
| `POST` | `/jobs/{job_id}/cancel` | 取消（复用） |

### 8.2 起编排前的预检

`POST …/auto` 先跑一遍预检：**`ready=false` 时不建任务**，按原因返回 `auto_policy_incomplete` / `auto_blocked` / `auto_destructive`。这样外部 Agent 不会拿到一个「刚建就已经卡住」的任务，预检不过的原因直接落在错误体里。预检通过才建父任务、返回 202。

### 8.3 最小调用循环

1. `GET …/auto/plan` → 读 `needs` / `blocked` / `ready`。
2. 方针未确认或要改 → `PUT …/policy`（先定 `dialogue`，再定旁白与角色策略）。
3. `POST …/auto`（带 `Idempotency-Key`）→ 202 + 父任务 id。
4. 轮询 `GET /jobs/{id}`（或 `GET …/auto`）直到终态；`plan.status` 是 `blocked` / `failed` 时读 `plan.blocked`，补齐后回到第 3 步。
5. `plan.status` 是 `done` → `GET …/export` 取成品。

### 8.4 错误码

新错误码登记在 `app/api/errors.py::CODES`（唯一产地，契约测试会扫）：

| code | 场景 | 状态码 |
|---|---|---|
| `auto_policy_incomplete` | 方针没确认：缺 `dialogue` | 400 |
| `auto_policy_unsupported` | 方针版本或取值不认识 | 400 |
| `auto_blocked` | 预检判定现在跑不了：缺旁白 / 角色音色、没有已启用引擎、分析通道未就绪、疑似行阻断 | 400 |
| `auto_destructive` | 会重建产物，需要放行 | 409 |
| `auto_in_progress` | 已有编排在跑，或幂等键 `pending` | 409 |

`ProducerError` 现在无自定义构造参数，且宿主异常处理器固定返回 `status=400, type="engine_error"`。为了让插件能准确表达 400/409 与请求侧错误，给 `ProducerError` 加**只限关键字**的 `code` / `status` / `error_type`（缺省保持 `code="producer_error", status=400`，不破坏现有单参数位置调用），宿主处理器读 `getattr(exc, "status", 400)` 与 `getattr(exc, "error_type", "")`（409 及请求/方针类错误落 `invalid_request_error`，而非 `engine_error`）。复用已有错误码 `idempotency_key_conflict`（409）表达幂等键内容冲突，不另造重复码。

### 8.5 契约要求

- **可轮询**：所有长动作都落在 `jobs` 上，`GET /jobs/{id}` 是唯一进度入口。
- **可取消**：一个入口取消整条链。
- **幂等**：同一键重放不重跑、不重复计费。
- **错误可分支**：`code` 稳定，调用方不解析文案。
- **状态自解释**：`plan` 里每步带 `state` / `reason`，Agent 不必猜。

## 9. 前端

### 9.1 按钮

紧跟在 `.producer-flow-head` 的「制作流程」标题之后，**不动** `.producer-steps` 的 grid 列数与断点。文案按状态：没有运行状态 →「执行」；有进行中的任务或未完成步骤 →「继续」；编排进行中 →「停止」。

### 9.2 方针弹窗

新增 `AutoPolicyDialog.vue`：

- 第一屏就是「这本书有没有对白」（有对白 / 全篇旁白），默认跟随前序拆句/正文状态（未确认时取后端推导的 `needs.dialogue`；用户在前序步骤手动改拆句选项时，已有方针同步跟随）。
- 按分支显示要确认的音色：无对白只一颗旁白（已按章指定时同样识别）；有对白列出角色与分配策略（保留 / 随机 / AI / 手动）。
- 底部显示预检结果与破坏性确认；弹窗内预览走 `POST …/auto/plan` 只读预检，仅在点击「仅保存方针」或「执行 / 继续」时落库。
- 数据全部来自 `auto/plan` 与 `policy`，前端不写判据。

### 9.3 状态与轮询

`store.js` 加 `autoPlan` / `policy` / `autoJob` / `runAuto` / `cancelAuto`；轮询复用 `startPoll`，合并进度复用 `withMergeProgress`。刷新恢复时以 `detail.auto_job`（或 `GET …/auto`）一并判断活跃状态，避免子任务完成而父任务仍在推进合并时停掉轮询。`api.js` 按现有命名规范加接口（`key` 为第一参，长任务逐条覆盖 `timeout`）。

### 9.4 前端测试

`tests/js/audiobook_steps.test.mjs` 钉住 `stepCard()` 的 `label` / `status` / `detail` / `tooltip` / `blocked`；新按钮不改 `stepCard()`，只补一条「文案按状态」的断言。`scripts/shot.mjs` 不覆盖创作页，属已知缺口。

## 10. 链路梳理的副产品

1. **入口统一**：`_STEP_SPECS.run` 已经是每步的入口声明，编排器按它调，编排器里不再写死路径。
2. **薄路由、厚服务落地**：`voices` / `voices/batch` / `chapter-voices` 的复核与应用、写闸门以及 `cancel_job` 的父子/合并取消联动从 `api.py` 下沉到服务层，HTTP 与编排器共用同一套纯 Python 入口。
3. **预检归属明确**：编排进行中由编排器负责预检，`_after_audio` 在有在跑的父任务时让路，不再两趟。
4. **同源**：`detail.auto` 与 `auto/plan` 读同一份 `project_steps`，判据不复制。

## 11. 契约与测试覆盖

- `tests/test_api_contract.py`：新端点形状、方针校验、幂等四态与异常 `abandon`、错误码登记（含 `status` / `type`）、写闸门；既有 `detail.auto` 断言保持不变。
- `tests/test_audiobook_auto.py`：无对白书只确认一颗旁白即跑通与幂等跳过；旁白随机分配；有对白书缺角色音色 → `blocked`；字幕项目跳过 `chapters` / `sentences` 并保留原时间码；`audio` 引擎停机停手不进 `merge`；合并进行中取消及时打断；`interrupted` 续跑只补剩余行；老库迁移兼容。
- `tests/js/audiobook_steps.test.mjs`：`stepCard()` 契约与 `autoButtonLabel()` 状态文案。

## 12. 模块地图

| 模块 | 职责 |
|---|---|
| `app/producers/builtin/audiobook/policy.py` | 方针校验、缺省合并、序列化与幂等指纹 |
| `app/producers/builtin/audiobook/voice_ops.py` | 音色分配复核与应用（HTTP 与编排器共用） |
| `app/producers/builtin/audiobook/auto_stage.py` | 只读预检、父任务编排执行器与幂等入口 |
| `app/producers/builtin/audiobook/store.py` | `projects.policy`、`jobs.parent_id/plan`、部分唯一索引与 `auto_requests` |
| `app/producers/builtin/audiobook/chapter_stage.py` | 本章合成预检与单章一键流水线（`chapter_auto` 父任务） |
| `web/src/producers/audiobook/AutoPolicyDialog.vue` | 书级方针配置与预检确认弹窗 |
| `web/src/producers/audiobook/chapterActions.ts` | 章节右键菜单四个生产动作的状态判据与调用 |

## 13. 按章执行与单章一键流水线

创作页章节右键菜单提供四个章级生产动作，只作用于右键那一章，不改动顶部流程卡的全书入口：

- **分析本章对白**：`POST /projects/{project_id}/steps/analysis` 带 `{"chapter_id": "…", "pending_only": true}`。
  本章分析默认只补未标注（`speaker` 仍为「对话」的行），不覆盖已确认角色；`chapter_id` 非空时行过滤与章阶段失效都只落在本章。不传 `chapter_id` 的调用保持原全书语义与 `analysis_scope` 设置。
- **合成本章语音**：`POST /projects/{project_id}/steps/audio` 带 `{"chapter_id": "…"}`。合成计划只排本章未完成 / 过期 / 失败的行，已是最新的行按指纹跳过；本章存在未分配音色或引擎已停用时直接 400 拦下并写明原因，不悄悄漏行。`chapter_id` 为空时不传 body 的原调用方式完全不变。
- **合并本章成品**：复用既有 `POST /projects/{project_id}/chapters/{chapter_id}/merge`（前端菜单在本章行未齐时禁用并提示缺几行）。
- **一键生成本章成品**：`POST /projects/{project_id}/chapters/{chapter_id}/auto` 返回 `202` 与父任务。实现见 `chapter_stage.py` 的 `ChapterStage`，`kind = "chapter_auto"`、库里 `exclusive = 0`：

1. **与书级方针隔离**：不使用 `kind = "auto"`，不写书级方针、幂等表或 `auto_job` 摘要；顶部书级「一键执行」按钮状态与方针弹窗不受影响。`detail.job` 在本流水线在跑时下发父任务行，前端轮询 `/jobs/{job_id}` 一个 id 即可跟到结束。
2. **父子与闸门**：父任务内部设 `auto_context(project_id)` 穿过 `_ensure_no_auto`；分析、合成子任务带 `parent_id` 且 `exclusive = 1`，子任务运行期间照常挡住行编辑。`_ensure_no_auto` 同时检查活动中的 `chapter_auto` 父任务，拦住流水线间隙与合并步的外部写入、单步触发与书级一键启动。`detail` 与 `auto` 预检的 `running` 不把编排器种类当成步骤卡种类。
3. **三步与卡点**：只补本章未标注对白（无待标注直接跳过；分析后仍有「对话」占位行则停下）→ 准备本章 `AudioPlan` 并检查缺音色 / 停用引擎（有才停下并列出说话人名，不发出 TTS 调用）→ 合成并核对本章每行都有可用音频（有失败 / 缺行不进入合并）→ `merge`（签名一致自动跳过）。
4. **进度与取消**：父任务 `total = 3`（完成步数），`message` 写明当前阶段与原因。`POST /jobs/{job_id}/cancel` 对 `chapter_auto` 同样联带取消在跑子任务与进行中的同步合并；`_wait_child` 兜底取消传播。
5. **续跑**：行标注、音频指纹与合并签名就是进度账本；停在中途后手动分配音色或处理失败行，再次点击「一键生成本章成品」只补剩余部分，已完成的行不重复请求模型或引擎。前端动作集中在 `chapterActions.ts`，菜单定义在 `menu.js` 的 `audiobook.chapter`。

## 14. 已知边界

- 旁白不支持 AI 匹配（`speakers()` 不含旁白）；要支持需扩 `VoiceAssignTask`，不在本次范围。
- `interrupted` 不自动恢复，靠再次调用续跑。
- 一键执行不弹人工预览：AI 提案直接应用，事后在 `plan` 快照里可查。
- 不给耗时预估，只给待生成行数与待合并章数。
- 跨进程仍只有一个服务实例（`data/service.lock`）；编排器不引入跨进程锁。
- 方针不覆盖插件全局设置（并发、合并格式、响度、字幕、BGM、预检开关、分析通道 / 模型 / 提示词）。
- 不内建 MCP / CLI；后续若需改善本地 AI 调用体验，在既有 HTTP 契约之上加极薄适配层，不绕开服务进程。
