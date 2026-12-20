# Legado 语音链路整改方案

范围：`legado/` Android 客户端（听书 APK）。主项目后端只在标注「后端配合」项中涉及。
基线：2026-12-18 20:38 构建的 `dist/听书-3.26-debug.apk` 对应源码。

## 0. 目标与约束

1. 播放端不再整章一次性合成：改为窗口预取，默认提前 3 段，可设置（0–8）。
2. 手动按章节缓存成为正式入口，承担整章、多章、整书的离线准备；听书自动预取只服务当前播放。
3. 缓存键只随原文（`p{段号}-{sha1(text)}`）；换音色、换引擎、改配置不触发重合成。
4. 不改主项目 `/api/v1` 契约；需要后端能力时单列并标明可选。
5. 所有设置项文案克制：标题 + 必要一行说明，不复述控件本身已表达的信息。

## 一、核心改动：预取窗口 + 手动缓存

### 1.1 听书预取窗口（替换整章合成）

现状：`VoiceReadAloudService.downloadAndPlayAudios()` 在 `for (index in nowSpeak until paragraphs.size)` 中把本章剩余段全部合成并挂入 ExoPlayer 播放列表；`pauseReadAloud()` 不取消 `downloadTask`，暂停后仍继续合成整章。

目标语义：
- `prefetch` = 当前段之后预先合成到磁盘的段数；播放列表只挂当前段一项（单项 `setMediaItem`），切段时本地文件即时可用，不依赖列表索引推进。
- 合成后台任务只覆盖 `[nowSpeak, min(last, nowSpeak + prefetch)]`；`nowSpeak` 推进后窗口滑动，已落盘的段直接命中缓存。
- 暂停即取消进行中的合成任务；恢复时按当前位置重新补齐窗口。

设置项：
- `VoiceConfig.prefetchParagraphs: Int`，读 `voicehub_prefs` 的 `prefetch_paragraphs`，默认 `3`，越界回落到默认值。
- `pref_voice_settings.xml` 的「缓存与角色分析」分类新增 `NameListPreference`：key `prefetch_paragraphs`，标题「提前缓存段数」，options `0/1/2/3/5/8`，显示「仅当前段 / 1 段 / 2 段 / 3 段 / 5 段 / 8 段」，在 `arrays.xml` 增 `voice_prefetch_names`、`voice_prefetch_values`（沿用 `voice_breeze_language_*` 写法）。
- 说明：0 表示只合成当前段；不影响手动按章缓存与导出。

服务改造（`VoiceReadAloudService.kt`）：
- 拆分状态：
  - `prepared: PreparedChapter?` + `preparedChapterIndex`：同章只调一次 `VoiceManager.prepare()`，窗口反复补齐不再重复解析/分析；切章或正文变化（`textChapter` 引用变、`pageChanged`）时失效。
  - `currentAudio: File?`：当前段落盘文件。
  - `prefetchTask: Coroutine<*>?`：窗口合成任务（串行）。
- 播放流程：
  - `play()`：只做「取当前段 → 挂载播放 → 启动窗口预取」。当前段未缓存则等它合成；后续段在后台合成，不阻塞首播。
  - 切段（`STATE_ENDED`、`onMediaItemTransition`）：统一为一个推进点。单项播放列表下只由 `STATE_ENDED` 推进 `nowSpeak`/`readAloudNumber`；删除 `onMediaItemTransition` 里的 `playNext()`（避免播放列表多挂时双重推进）。推进后取下一段：已缓存直接 `setMediaItem` + `prepare()`；未缓存（`prefetch=0` 或预取落后）等待合成完成后播放；章末走 `nextChapter()`。
  - `pauseReadAloud()`：立即取消 `prefetchTask` 与待播段等待任务；当前段正在播放的不受影响。`resumeReadAloud()`：若当前段已挂载则 `exoPlayer.play()`，随后补齐窗口；若当前段从未挂载（首段合成中被暂停）重新走 `play()`。
  - 失败：当前段失败 → 现有「语音生成失败：原因」+ `stopSelf()`；预取段失败 → 不打断当前播放，暂停该窗口并记录原因，播到该段时重试一次，仍失败再走当前段失败提示。
- 窗口任务实现：
  - 循环 `while (next <= target)`，每段调用 `paragraphAudio(prepared, next)`；合成完成即写盘（已有原子写），不 `addMediaItem`。每完成一段重算 `target`（`nowSpeak` 可能已推进）。
  - 每段循环前 `ensureActive()`；取消异常不报错、不弹提示；已完成段保留在磁盘（续播/下次命中）。
  - `target` 上限为本段所在章的 `paragraphs.lastIndex`，不跨章预取。跨章仍由 `nextChapter()` 触发。
- 进度推进：`upPlayPos()` 仍按当前段已播比例换算；`STATE_ENDED` 时先 `playIndexJob?.cancel()`（已存在），再推进 `nowSpeak`，保持「当前段」与进度一致。

### 1.2 手动按章节缓存

现状：`VoiceManager.cacheChapters()` 存在但无任何入口；目录页只有导出/清除缓存。

入口（`TocActivity` + `book_toc.xml`）：
- 「更多」菜单 `menu_group_toc` 增加 `menu_voice_cache_chapters`：「缓存章节」。
- 点击进入多选对话框（复用 `chooseExportChapters` 的章节来源与并行结构）：
  - 列出非卷章节，标题带序号；已完整缓存的章节加后缀「（已缓存）」；默认选当前阅读章。
  - 支持「全选」「反选」（对话框底部中性按钮或标题栏内操作，二选一由实现决定；推荐对话框 `setNeutralButton` 弹简易选择项避免堆按钮）。
  - 标题「选择要缓存的章节」，确认按钮「缓存」。
- 执行：
  - 复用 `voiceTaskRunning` 互斥与现有进度对话框（`voiceTaskDialog`），改为 `setCancelable(true)`，取消即取消协程；`cacheChapters` 增加 `ensureActive()` 检查与可取消的合成。
  - 逐章进度文案：`准备 章节名`、`缓存 章节名 3/12`；结束后刷新目录缓存标记（`chapterListCallBack?.upChapterList(null)`）、发 `VOICE_CONFIG_CHANGED`、Toast `已缓存 N 章`（跳过已缓存/无正文的章不计，失败时 `缓存完成：N 章成功，M 章失败`）。
  - 已缓存段命中不再合成，天然断点续传。
- 同时把 `cacheChapters` 签名改为：
  ```kotlin
  suspend fun cacheChapters(
      book: Book,
      chapters: List<BookChapter>,
      onProgress: (String) -> Unit = {}
  )
  ```
  内部每段前 `currentCoroutineContext().ensureActive()`，并在章节/段落循环间保持可取消。

### 1.3 并发与临时目录

- `paragraphAudio` 当前使用全局 `cacheDir/voice_cache_tmp` 并在每次调用开头 `deleteRecursively()`：手动缓存与播放预取并行会互删临时文件。改为按段隔离：`cacheDir/voice_cache_tmp/<bookKey>/<chapterIndex>/<pkey>/`，完成或取消后只删本段目录。
- `paragraphAudio` 的全局 `buildLock` 串行所有合成（手动缓存与播放互相阻塞）。改为按段键加锁（`ConcurrentHashMap<String, Mutex>`，key=`bookKey/chapterIndex/pkey`），锁内先查一次磁盘（`findAudioByKey`），避免同段并发生成两份、也避免手动缓存卡住播放预取。生成后清理 map 中空锁。
- `VoiceManager.prepare()` 内 `analysis` 读写与 DeepSeek 调用：同章并发时串行即可（保留章节级锁或复用锁）。

## 二、播放与合成可靠性

| 编号 | 问题 | 做法 | 文件 |
|---|---|---|---|
| R1 | `onPlayerError` 只 `playNext()` 不恢复，ExoPlayer 停在错误态后续段不播 | 单项播放方案下统一为：记录错误、`playIndexJob?.cancel()`；当前段失败重取（清损坏文件后重合成一次）或跳过推进到下一段并 `play()`；连续 5 次停止并提示 | `VoiceReadAloudService` |
| R2 | 暂停后继续合成 | 与 1.1 合并：`pauseReadAloud()` 取消预取任务；网络请求可取消 | `VoiceReadAloudService`、`VoiceEngines` |
| R3 | 网络层无重试、不可取消、超时 180s | `VoiceEngines.request`：连接/读取超时降到合理值（连接 10s、读 60s，TTS 用 120s）；`suspendCancellableCoroutine` 或 `withContext(IO)` + `invokeOnCancellation { conn.disconnect() }` 支持取消；对超时/5xx/429 重试 2 次（1s、3s 退避，受 `ensureActive()` 约束），4xx 不重试；错误信息优先解析 `error.message`、`detail[].msg`（FastAPI 422 数组），其余截取前 160 字 | `VoiceEngines` |
| R4 | HTTPS 失败自动回退明文 HTTP，令牌明文发出 | 仅当主机为回环（`127.0.0.1`/`localhost`/`::1`）或私有网段（`10.`/`192.168.`/`172.16-31.`）时允许回退 `http://`，公网地址不回退 | `VoiceEngines.baseUrls` |
| R5 | 截断检测只覆盖 WAV，压缩格式不查；重试分片不复查 | 每条返回先判字节非空；WAV 保持现有 `wavDurationSeconds` 规则；对 mp3/m4a 增加体积下限（按 `bytes.size / textChars`，低于经验阈值触发拆片重发，保守阈值需真机采样一次再定），拆片重发后同样复查；最终仍异常则抛 `IOException("音频可能不完整")` 不写缓存 | `VoiceManager` |
| R6 | 段内多句失败丢弃前面已成功句子 | 段内句子按序号落临时目录（`voice_cache_tmp/<bookKey>/<chapterIndex>/<pkey>/sN.<ext>`），本次失败后保留目录；下次同段合成前若存在先校验非空后复用，成功编码整段后删除 | `VoiceManager.paragraphAudio` |
| R7 | `AudioExport` 解码循环无错误码/超时检查，可能卡死 | `feedPcm`/`decodeMedia`/结束冲刷循环加：错误码判断、连续 `continue` 次数上限、总超时（如 60s/段）与取消检查；PCM 切片按偶数字节对齐 | `AudioExport` |
| R8 | 分析缓存不在清理范围 | `clearChapterCache`/`clearBookCache`/`clearAllCache` 同步清 `analysis/`；`clearParagraphCache` 保留分析（与段落无关） | `VoiceManager` |
| R9 | 重跑目录规则后旧章节状态/分析按序号错位 | `TocViewModel` 的 `upBookAndToc`/`upTocRule` 成功后：清 `chapters/` 与 `analysis/` 的该书目录（音频按段键仍有效，保留），目录状态从「已缓存」恢复准确 | `TocViewModel`、`VoiceManager` |

## 三、目录、导出与缓存管理

| 编号 | 问题 | 做法 |
|---|---|---|
| M1 | 目录行状态逐行在主线程读 JSON | `ChapterListFragment` 在 `upChapterList` 后后台一次性计算 `Map<Int, String>`（`VoiceManager.chapterStatus` 的批量版），adapter 只查表；缓存变化事件（`VOICE_CONFIG_CHANGED`、清除缓存、导出/缓存完成）触发重算 |
| M2 | 导出无法取消、进度对话框不可关 | `exportChapters` 增加 `ensureActive()` 与取消检查（章节/段落循环之间），`voiceTaskDialog` 可取消；取消后删除 `voice_export_tmp`，已导出文件保留，Toast「已取消导出」 |
| M3 | 导出目录只用书名，同名书互相覆盖 | 目录名保持 `书名`（用户既有习惯），在导出前检查目标目录已有文件并在进度对话框标题注明「覆盖同名文件」；或追加 `-作者` 仅当存在同名作者书籍时（实现取更简单者，倾向提示覆盖） |
| M4 | 导出/缓存章节多选无全选反选 | 与 1.2 共用：给 `chooseExportChapters`、`chooseClearCacheChapters`、新缓存选择都加「全选/反选」 |
| M5 | 删除章节无批量操作、不可撤销 | 编辑态工具栏加「全选/清空」；撤销栈列为可选（成本高，删除已二次确认且会迁移缓存；先不加） |
| M6 | 书级缓存关闭后语义不清 | `VoiceConfig` 文案「保存语音缓存」保留，summary 说明「关闭后只在本次朗读临时生成」；`bookCacheEnabled=false` 时不写 `chapters/*.json`（已是 `markDone` 直接返回），确认目录不再显示缓存标记 |
| M7 | 缓存增长无上限 | 设置页「语音缓存」增加「缓存上限」（200MB/500MB/1GB/不限，默认不限）；超限时按章节状态文件 mtime 最旧先行清理（芯片级 LRU 成本高，先按最近使用/修改时间清理整章）；列为可选（优先级低） |

## 四、设置与交互

| 编号 | 问题 | 做法 |
|---|---|---|
| S1 | 任意设置变更（含收藏、拉取音色）退出设置页就调 `ReadAloud.upReadAloudClass()` 停朗读 | `VoiceSettingsActivity` 的 `markChanged` 改按 key 过滤：仅 `engine`/`enabled`/`default_*`/`roles_*`/`analysis_enabled`/`cache_enabled`/`vh_engine`/`vh_url`/`vh_token`/`mimo_key`/`breeze_key`/`deepseek_key` 触发重置；`voice_fav_*`、`voices_*`、`prefetch_paragraphs`、`breeze_language` 不重置 |
| S2 | 设置项切换缺少加载态与连接测试 | 「引擎配置」→ VoiceHub 增加「测试连接」偏好项：调 `/api/v1/engines`（或 `/api/v1/engines` 轻量 GET），成功 Toast「连接正常，N 个引擎」并写入 summary 上次结果；失败显示具体原因；`chooseVhEngine` 拉取期间对话框行文案「获取引擎…」 |
| S3 | VoiceHub 地址缺 `http://` 直接失败 | `vh_url` 保存时自动补 `http://`（仅当无 scheme 且有主机名），并规范去掉末尾 `/` |
| S4 | 音色选择器无 ViewHolder、不标当前选中、空态无引导 | `showVoicePicker`：adapter 复用 `convertView`（标准 ViewHolder）；当前默认音色行右侧加勾选标记（`ic_check` + accent）；列表为空时显示引导行「尚未拉取音色，请到 默认音色 → 拉取音色」（可点击直接触发拉取） |
| S5 | 角色音色入口仅在阅读页朗读设置内 | 目录页「更多」菜单加「角色音色」→ `RoleVoiceDialog.show(this, book)`；书面板 `VoiceBookPanelDialog` 当前进阅读页已可达，不重复加入口 |
| S6 | 面板「默认音色」改的是全局默认，易误解 | 标题改为「默认音色（全局）」；或书面板内直接打开 `showVoicePicker` 并 weak 提示，保留全局语义 |
| S7 | DeepSeek 分析整章分块重复发送全文、无失败重试 | 分析请求保持一次整章（DeepSeek 上下文需要），减少分块数按对白数自适应（80→120 条/块）；请求失败重试 1 次（退避 2s）；失败缓存 10 分钟内不重复请求（内存记录 `bookKey+chapterIndex+hash` 失败时间） |

## 五、架构级（较大改动，排最后）

| 编号 | 问题 | 做法 |
|---|---|---|
| A1 | 缓存目录按章节序号组织，删除/倒序/重跑目录都要迁移 | 目录改用 `bookKey/<chapterKey>`，`chapterKey = sha1(chapter.url.ifBlank { chapter.title })`；状态与音频统一按 chapterKey；迁移兼容：读取时若新目录不存在则回退读旧序号目录并迁移；保留现有 `remapChapterCaches` 仅作旧数据清理。影响：`audioDir`/`chapterFile`/`analysisFile`/清理与统计接口全部改为传 chapterKey。列为独立阶段，做完后第 2/3 节的序号迁移类问题自然消失 |
| A2 | VoiceHub「自动」音色聚合串行 N 次请求、不看 `available`、无来源标注 | 客户端先改：并行（`async`）拉取各本地引擎音色，过滤 `available==true`；音色名追加来源标识（`名称 · 引擎label`）或按引擎分组标题显示；无可用引擎时报「没有可用引擎（在电脑端确认已启动）」。后端可选配合：`GET /api/v1/engines/voices?scope=available` 一次返回聚合列表 |
| A3 | 分析情绪词固定 27 个，可能超出引擎 `value_choices` | 取 `/engines/{key}` 响应或 `/engines/{key}/voices` 里的 `value_choices`（若有）缓存到内存；`VoiceAnalyzer` 的 `{emotions}` 用该引擎可用词表（无则回落默认）；合成前 `VoiceEngines` 对不认识的 emotion 置空再发 |
| A4 | 请求未指定输出格式，默认多为 WAV，移动端流量大 | 后端 `/api/v1/tts` 已支持 `format` 参数；客户端在 `voicehubTts` 请求体加 `format: "mp3"`（服务端按引擎能力选择/转换；若引擎不支持 mp3 需服务端转码，确认主项目 `gateway.synthesize` 是否转码，否则维持按引擎默认）；引擎不支持时忽略字段回退默认即可（需服务端对未知 format 不报错，确认后再开） |
| A5 | 直连 MiMo/Breeze 协议与主项目插件重复 | 长期方向：Legado 只保留 VoiceHub 一条链路（本机/云均可经 VoiceHub 转发），MiMo/Breeze 直连降级为可选；不在本轮实施 |

## 六、实施顺序

1. **Phase 1（本次核心）**：1.1 预取窗口 + 设置项；1.2 手动按章缓存入口；1.3 临时目录与按段锁；R1/R2 播放恢复与暂停取消；R3 网络可取消/重试/错误解析；R8 分析缓存清理。
2. **Phase 2（体验补齐）**：R4/R5/R6/R7；M1（状态预计算）、M2（导出可取消）、M4（全选反选）；S1（设置过滤）、S4（选择器）、S5（角色音色入口）。
3. **Phase 3（可选/架构）**：S2/S3/S6/S7、M3/M5/M6/M7、A2 客户端聚合、A3 情绪表、A4 输出格式、A1 缓存按 chapterKey、A5。

每阶段完成需 `assembleAppDebug --offline` 通过并更新 `dist/听书-3.26-debug.apk`；无真机时在提交说明中标注未真机验证。

## 七、验证清单

- 预取窗口：未缓存章节起播，日志/文件确认只生成当前段+提前 N 段（`audio/<bookKey>/<idx>/` 文件数）；暂停后文件数不再增加；恢复后继续补齐；改设置为「仅当前段」验证段间切换正常、无进度错位（对齐 `upPlayPos`）。
- 手动缓存：目录页选章缓存，进度可取消；取消后重进能看到已完成段直接命中、未完成段继续；完成后目录行显示「已缓存」；整章完成后切换音色重新播放不重合成（缓存键不变）。
- 错误路径：停掉 VoiceHub 起播 → 「语音生成失败：无法连接 VoiceHub…」并停止；起播后中途停服务 → 当前段失败提示，重启服务可续播；导出中断网 → 弹窗显示原因。
- 并发：播放中触发手动缓存另一章 → 不互删临时目录、无重复合成同段。
- 设置：改收藏/拉取音色退出设置页 → 正在播放不被打断；改引擎/默认音色 → 朗读重置为下次生效。
- 回归：目录删除/倒序后缓存与正文状态一致；导出序号连续且位数按规则；删除章节后书签、进度、缓存迁移正常。
