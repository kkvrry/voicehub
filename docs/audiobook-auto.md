# 有声书一键执行

> 内置生产方 `app/producers/builtin/audiobook/` 的「一键执行 / 一键继续」设计契约：按钮语义、书级方针、预检、编排执行器、存储与闸门、外部 Agent 的 HTTP 契约、前端落点与实施顺序。
> 数据模型、阶段规则与失效口径见 [audiobook-flow.md](audiobook-flow.md)；本文只写一键执行这一层，不重复阶段细节。
> 本文是设计契约，尚未实现；实施顺序见末节。

## 1. 目标与边界

### 1.1 按钮语义

| 现场 | 行为 |
|---|---|
| 没有运行状态 | 从头开始，一路跑到这本书合并完成 |
| 已有进行中的过程 / 运行状态 | 继续走完，补全所有步骤到合并完成 |
| 编排进行中 | 同一个位置变成「停止」 |

「继续」不靠记忆上一次跑到哪，而靠**每次执行前重算步骤状态**：产物齐全度 × 签名一致性是唯一真值，行指纹命中即跳过、合并签名命中即跳过。所以「一键执行」在语义上等于**幂等的「补全到合并完成」**——同一条链调一次和调三次结果相同，已完成的不重做、不重复计费。

### 1.2 范围

- 只保证 **HTTP 契约可被外部 Agent 调用**：可轮询、可取消、幂等、错误可按 `code` 分支、状态自解释。
- 不做内部 Agent、不做 MCP server、不做 CLI、不做 skill。
- 不新增状态真值：步骤状态仍只在 `steps.py` 生成，产物与签名仍是判据来源。
- 不写插件全局设置：方针是**书级意图**，不落 `config.json`。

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
| 引擎停机语义 | `audio_stage.halt_engine` | 剩余行留「待生成」，一键执行据此停手而不是硬撑 |
| 音色写入 | `store_voices.set_voice` / `set_voices` / `set_chapter_voices` | 只补空缺，返回真正变化的角色/章，只作废这些 |
| AI 与随机分配 | `assist/voice_assign.py`（`VoiceAssignTask`、`random_assignment`） | 方针里的分配策略直接复用，不写第二条判定链 |

### 2.2 缺口

1. **没有序列执行器**：`_auto_plan` 只描述，不执行。
2. **没有跨步父任务**：`jobs` 一个 `kind` 一个任务，没有父子与计划快照。
3. **没有书级方针**：拆句选项之外全是插件全局设置；「这本书要不要对话」只存在于 `projects.split_dialogue` 这一列里，没有意图与生效之分。
4. **音色分配不在链路里**：`audio` 步在有行没音色时 `runnable=false`，新书一键执行必然卡在生成前。
5. **插件没有幂等通道**：宿主的幂等表在 `hub.db`，插件用不上。
6. **编排进行中没有写闸门**：并行会话改行、换音色、删章会与编排互相踩。
7. **预检可能跑两趟**：全局「生成后预检」开着时，`_after_audio` 会自动起一趟。
8. **文档偏差**：`analysis_prompt` / `analysis_preset` 实际是插件全局设置，流程文档写成了「本项目」。方针不覆盖它们，文档随本次改动一并更正。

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
| `split.mode` | `rule` / `paragraph` / `none` | 项目已有值 | `set_split_options` |
| `split.quote` | 引号写法键 | 项目已有值 | 同上 |
| `split.max_chars` | 50–2000 | 项目已有值 | 同上 |
| `narrator.strategy` | `keep` / `voice` / `random` / `manual` | `keep` | `voices['旁白']`；按章时走 `chapter_voices` |
| `narrator.engine` / `voice_id` / `voice_name` / `sample_mode` / `sample_file` | 音色凭据 | 空 | `set_voice` |
| `narrator.scope` | 音色范围键（同 `voice_scope`：`all` / `local:<目录>` / `engine:<key>`） | `["all"]` | 随机分配时的候选范围 |
| `narrator.chapters[]` | `[{chapter_id, engine, voice_id, …}]` | 空 | `set_chapter_voices`（仅全书无对白时生效） |
| `roles.strategy` | `keep` / `random` / `ai` / `manual` | `keep` | `set_voices` |
| `roles.scope` | 音色范围键 | `["all"]` | 候选范围 |
| `roles.choices` | `{角色: {engine, mode, …}}` | `{}` | 收窄候选，复用 `voice_assign` 的偏好解析 |
| `roles.overwrite` | `true` / `false` | `false` | 覆盖已有音色 → 破坏性 |
| `qc.strategy` | `off` / `on` / `block` | 跟随全局「生成后预检」 | 预检步；`block` = 有疑似行就停在合并前 |
| `merge.force` | `true` / `false` | `false` | `merge_all(force=…)` |
| `allow_destructive` | `true` / `false` | `false` | 放行会重建产物的动作 |

分析跑不跑**没有单独开关**：它由 `dialogue` 决定——有对白就认人，没有对白这一步本来就是 `na`。给「有对白但不做分析」留一个开关只会造出一批写着占位「对话」、又没有音色的行，卡在生成前。

### 3.3 两条分支

| | `dialogue = true` | `dialogue = false` |
|---|---|---|
| 拆句 | 识别对白 | 整篇按旁白 |
| 分析 | 认人 + 标情绪 | `na`（无需分析，不算欠账） |
| 要确认的音色 | 旁白 + 每个角色 | **一颗旁白** |
| 分配表 | 按角色 | 按章（`chapter_voices` 只在无对白时生效） |

预检必须把「这本书要确认几颗音色」算出来：`dialogue=false` 是 1，`dialogue=true` 是 1 + 角色数。无对白时 `chapter_voices` 为空即可——`mapping_for` 会回落到 `voices['旁白']`，与「只需要确认一个旁白」完全一致。

### 3.4 与既有设置的关系

- 插件全局设置（合成并发、合并格式、响度、字幕、BGM、预检开关、分析通道 / 模型 / 提示词）**保持原位**，一键执行按现状读取，方针不覆盖。
- 方针与 `projects.split_*` **解耦**：写方针不改拆句选项，执行器在拆句前落地。选项变了而章里已有行 → 重拆会重建产物 → 需要 `allow_destructive`。
- 音色只补空缺：已指定的不动。这是「继续」语义的关键，也是幂等的关键——`set_voices` 只返回真正变化的角色，只作废这些角色的音频。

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
- 详情页的 `job` 字段取的是「最近一条任务」，编排进行中可能指向父任务也可能指向子任务；一键执行的权威状态是 `GET …/auto`，步骤卡上的 `running` 仍按子任务的 `kind` 判。

### 5.2 串行推进

每一步的循环：**重算 `project_steps` → 判 `runnable` 与破坏性 → 调该步既有入口 → 等终态 → 记 `plan.steps[i]`**。

- 不绕过既有闸门：`claim_row`、`_ensure_idle`、合并锁、`reclaim_jobs`、单实例锁照旧生效。
- 等终态：优先直接 `await` 子任务对象（`_start_job` 建的那个）；拿不到时退化为轮询 `store.job`。子任务标完终态后它的收尾回调已经跑完，不会与下一步撞锁。

### 5.3 每步的执行语义

| 步骤 | 一键执行怎么做 | 停手条件 |
|---|---|---|
| `chapters` | 只在**没有章**时跑 `split_project(pattern_key)` | 已有章且模式与方针不一致 → 破坏性，需放行 |
| `sentences` | 先落方针的拆句选项；默认 `scope="pending"`（只补没行的章），`todo` 时等价全拆 | 已有行且选项与当前不同 → 重拆破坏性，需放行 |
| `analysis` | `dialogue=false` 或没有对白行 → 跳过（`na`） | 任一请求失败即整步失败 → 停手，不往下走 |
| 音色 | 按方针补空缺，不覆盖已有（见 §5.4） | 策略是 `manual` 且仍缺音色 → 停手 |
| `audio` | `prepare_audio`（放线程）+ `start_audio_planned`（事件循环线程） | 引擎停机、剩余行留「待生成」→ 停手 |
| `qc` | `off` 跳过；`on` 跑完不阻断；`block` 有疑似行则停在合并前 | `block` 且完整章里有疑似行 → 停手 |
| `merge` | `merge_all(force=…)` 放线程（ffmpeg 同步阻塞） | 中途失败保留已完成章（签名已写回，再点只补剩下的） |

`merge` 步的 `force` 由方针自身表达（`merge.force`），不再要求 `allow_destructive`——它只覆盖成品，不动行与行音频。

「音色」不是步骤卡上的一步，是编排器在 `audio` 之前插的一个动作：现有链路里它只能由人点，所以 `audio` 步在缺音色时 `runnable=false`；一键执行要跑通就必须把这一步收进链路。

### 5.4 音色分配

- **只补空缺，不动已指定的**。覆盖（`roles.overwrite=true`）会作废音频，属破坏性，需要放行。
- 旁白：`keep`（已有就不动）/ `voice`（直接写）/ `random`（复用 `random_assignment` 的池与挑选）/ `manual`（不自动，缺了就停手）。
- 角色：`keep` / `random`（`random_assignment`）/ `ai`（`VoiceAssignTask` 出提案 → 走与 `PUT /voices/batch` **同一条**复核与应用路径）/ `manual`。
- 应用必须复用同一条复核链（音色仍在库里、能落到这台引擎、`design_revision` 一并记下），不写第二条判定链：`api.py` 里 `voices/batch` 与 `chapter-voices` 的应用逻辑下沉到服务层，HTTP 与编排器共用。
- 一键执行**不弹人工预览**（那就不是一键了）；提案原文与 `reason` 记进 `plan` 快照，事后可查；`plan.steps` 里记下 `applied` / `skipped`。
- 旁白不走 AI 匹配：`speakers()` 不含旁白，AI 任务没有旁白的台词上下文可依据。

### 5.5 破坏性放行

`allow_destructive=false`（默认）时，遇到会重建产物的动作就停在 `blocked`，把原因与影响写进 `plan.blocked`。用户或 Agent 改方针放行后再次调用即继续。放行只对当前方针生效，不记在别处。

### 5.6 取消

`POST /jobs/{auto_id}/cancel`：置父任务 `cancel_requested`；执行器在每步边界与等待子任务时检查；正在跑的子任务一并请求取消；正在跑的合并走 `output.cancel(project_id)`。取消后已完成的步骤与产物全部保留。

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
| `new` | 建父任务，返回 202 与任务 id |
| `replay` | 返回同一父任务，不重跑 |
| `pending` | 同一键的另一次请求在跑 → 409 |
| `conflict` | 键相同但请求内容不同 → 409 |

指纹 = 项目 id + 方针 + 请求体（不含时间）。没带 `Idempotency-Key` 时仍受「同一项目只允许一个在跑的父任务」保护：重复调用返回在跑的那个父任务，而不是再起一条链。

### 7.2 写闸门

有在跑的父任务时，拒绝会与编排互相踩的写操作：改行、拆 / 并行、删章、改章节正文、换音色、改拆句选项、删项目。统一一句原因 + 稳定错误码。读接口与取消不受影响。

### 7.3 与既有闸门的关系

不绕过任何既有闸门。父任务 `exclusive = 0` 是唯一的新增例外，理由见 §5.1；它不放开行级占位，也不放开合并锁。

## 8. 外部 Agent 的 HTTP 契约

### 8.1 端点

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/projects/{project_id}/policy` | 读方针（未确认时为空） |
| `PUT` | `/projects/{project_id}/policy` | 写方针（只校验，不落地） |
| `GET` | `/projects/{project_id}/auto/plan` | 预检：会发生什么、还差什么 |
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

`ProducerError` 现在固定翻 400。为了让插件能表达 409，给它加**只限关键字**的 `code` / `status`（缺省不变），宿主处理器读 `getattr(exc, "status", 400)`。现有调用都是单参数位置写法，不受影响。

### 8.5 契约要求

- **可轮询**：所有长动作都落在 `jobs` 上，`GET /jobs/{id}` 是唯一进度入口。
- **可取消**：一个入口取消整条链。
- **幂等**：同一键重放不重跑、不重复计费。
- **错误可分支**：`code` 稳定，调用方不解析文案。
- **状态自解释**：`plan` 里每步带 `state` / `reason`，Agent 不必猜。

## 9. 前端

### 9.1 按钮

放在 `.producer-flow-head` 右侧（`margin-left: auto`），**不动** `.producer-steps` 的 grid 列数与断点。文案按状态：没有运行状态 →「一键执行」；有进行中的任务或未完成步骤 →「一键继续」；编排进行中 →「停止」。

### 9.2 方针弹窗

新增 `AutoPolicyDialog.vue`：

- 第一屏就是「这本书有没有对白」（有对白 / 全篇旁白），这是最关键的一格。
- 按分支显示要确认的音色：无对白只一颗旁白；有对白列出角色与分配策略（保留 / 随机 / AI / 手动）。
- 底部显示预检结果与破坏性确认。
- 数据全部来自 `auto/plan` 与 `policy`，前端不写判据。

### 9.3 状态与轮询

`store.js` 加 `autoPlan` / `policy` / `runAuto` / `cancelAuto`；轮询复用 `startPoll`，合并进度复用 `withMergeProgress`。`api.js` 按现有命名规范加接口（`key` 为第一参，长任务逐条覆盖 `timeout`）。

### 9.4 前端测试

`tests/js/audiobook_steps.test.mjs` 钉住 `stepCard()` 的 `label` / `status` / `detail` / `tooltip` / `blocked`；新按钮不改 `stepCard()`，只补一条「文案按状态」的断言。`scripts/shot.mjs` 不覆盖创作页，属已知缺口。

## 10. 链路梳理的副产品

1. **入口统一**：`_STEP_SPECS.run` 已经是每步的入口声明，编排器按它调，编排器里不再写死路径。
2. **音色应用下沉**：`voices/batch` 与 `chapter-voices` 的复核与应用从 `api.py` 移到服务层，HTTP 与编排器共用一条链。
3. **预检归属明确**：编排进行中由编排器负责预检，`_after_audio` 在有在跑的父任务时让路，不再两趟。
4. **同源**：`detail.auto` 与 `auto/plan` 读同一份 `project_steps`，判据不复制。
5. **文档纠偏**：`analysis_prompt` / `analysis_preset` 是插件全局设置，流程文档与设置页文案一并更正。

## 11. 测试与文档同步

- `tests/test_api_contract.py`：新端点形状、方针校验、幂等四态、错误码登记、写闸门；现有 `detail.auto` 断言保持不变。
- 编排器单测：无对白书只确认一颗旁白即跑通；有对白书缺角色音色 → `blocked`；破坏性未放行 → `blocked`；`interrupted` 之后再调用只补剩下的；重复调用同一键不重跑。
- 文档：`audiobook-flow.md` §3.5 与 §8 加交叉引用；`AGENTS.md` 长期文档地图加一行。

## 12. 实施顺序

1. 存储扩展 + 方针读写 + `auto/plan`（纯读，零风险）。
2. 音色应用下沉到服务层。
3. 编排执行器 + 父任务 + 写闸门 + 幂等。
4. 前端按钮与方针弹窗。
5. 契约测试与文档同步。

## 13. 已知边界

- 旁白不支持 AI 匹配（`speakers()` 不含旁白）；要支持需扩 `VoiceAssignTask`，不在本次范围。
- `interrupted` 不自动恢复，靠再次调用续跑。
- 一键执行不弹人工预览：AI 提案直接应用，事后在 `plan` 快照里可查。
- 不给耗时预估，只给待生成行数与待合并章数。
- 跨进程仍只有一个服务实例（`data/service.lock`）；编排器不引入跨进程锁。
- 方针不覆盖插件全局设置（并发、合并格式、响度、字幕、BGM、预检开关、分析通道 / 模型 / 提示词）。
