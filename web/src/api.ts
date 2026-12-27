// HTTP 层唯一出口——组件不直接 fetch。
// 错误统一取后端 error.message（过渡期回落到 detail），原样展示。
import type {
  AbsorbAudioRequest,
  AbsorbAudioResponse,
  ApiError,
  ApiListEnvelope,
  AsrFillStatus,
  AsrProbeResponse,
  AsrStatusResponse,
  AudioHistoryResponse,
  AvatarCandidatesResponse,
  AvatarGenerateResponse,
  AvatarStatusResponse,
  CaptureStatus,
  ClearEngineVoicesResponse,
  CloneVoiceOptions,
  CloneVoiceResponse,
  DeleteAudioResponse,
  DeleteVoiceResponse,
  DesignPromptResponse,
  EmbeddingProviderInfo,
  EngineInfo,
  FoldersResponse,
  HealthResponse,
  JsonRecord,
  LexiconState,
  LlmChatResponse,
  LlmDefaultResponse,
  LlmModelsResponse,
  LlmProviderInfo,
  LlmTestResponse,
  LogsResponse,
  MarksResponse,
  OutputPreviewResponse,
  OutputResponse,
  ProducerInfo,
  PronunciationEntry,
  PronunciationsResponse,
  RecordingUploadResponse,
  RefreshEngineResponse,
  ReleaseCheck,
  SapiInstallBody,
  SapiPatch,
  SapiStatus,
  ScanJob,
  ServicePatch,
  ServiceStatus,
  SpecResponse,
  StorageResponse,
  SynthesizeResponse,
  TagCloudItem,
  TextGroup,
  TextsEnvelope,
  TranscribeResponse,
  TreeResponse,
  VoiceCountResponse,
  VoiceItem,
} from './types/api'

export interface RequestOptions {
  method?: string
  /** JSON 请求体；由 request 自己序列化 */
  body?: unknown
  /** 毫秒；0 = 不设上限 */
  timeout?: number
  signal?: AbortSignal
  /** 附加请求头（如 Idempotency-Key） */
  headers?: Record<string, string>
}

export interface DownloadBlobOptions {
  /** 毫秒；0 = 不设上限 */
  timeout?: number
  signal?: AbortSignal
  /** 延后释放 ObjectURL 的毫秒数，避免与浏览器异步下载发生竞态 */
  revokeDelayMs?: number
}

/** 普通请求的超时：后端假死时不能让界面无限转圈。长任务逐条覆盖。 */
const DEFAULT_TIMEOUT = 30_000
/** 导出下载（ZIP / M4B 打包）的默认超时。 */
const DEFAULT_DOWNLOAD_TIMEOUT = 600_000
/** 触发 `<a download>` 后延后释放 blob URL，避免浏览器尚未接管流即被回收。 */
const DEFAULT_REVOKE_DELAY_MS = 10_000

/** 401：令牌过期或被换掉。带着当前地址回登录页（没设令牌时不会发生）。 */
export function toLogin(): Error {
  const next = `${window.location.pathname}${window.location.search}`
  window.location.assign(`/login?next=${encodeURIComponent(next)}`)
  return new Error('登录已失效，正在返回登录页。')
}

/**
 * 是不是超时取消。`AbortSignal.timeout` 抛的是 DOMException，不是 Error 子类，
 * 只能按 `name` 判。
 */
export function isTimeout(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    (error as { name?: unknown }).name === 'TimeoutError'
  )
}

// 泛型默认 any 仅兼容尚未迁移 TS 的 .js 生产方 api.js；宿主 api 均显式传入具体 DTO 类型。
export async function request<T = any>(
  path: string,
  options: RequestOptions = {}
): Promise<T> {
  // `timeout: 0` = 不设上限（合并、导出这类按分钟计的请求）；
  // 调用方自己带的 signal 优先，超时不再叠加。
  const { timeout = DEFAULT_TIMEOUT, headers: extraHeaders, ...rest } = options
  const signal = rest.signal || (timeout > 0 ? AbortSignal.timeout(timeout) : undefined)
  const headers: Record<string, string> = {
    ...(rest.body ? { 'Content-Type': 'application/json' } : {}),
    ...(extraHeaders || {}),
  }
  let resp: Response
  try {
    resp = await fetch(path, {
      headers: Object.keys(headers).length ? headers : undefined,
      ...rest,
      signal,
      body: rest.body ? JSON.stringify(rest.body) : undefined,
    })
  } catch (error) {
    // 调用方主动 abort（合并进度轮询）是正常收尾，原样往上抛。
    if (rest.signal) throw error
    if (isTimeout(error)) {
      throw new Error(`请求超时：本地服务没有响应（${Math.round(timeout / 1000)} 秒）。`)
    }
    throw error
  }
  if (resp.status === 401) throw toLogin()
  if (!resp.ok) {
    const error: ApiError = new Error(await errorMessage(resp))
    // 带上状态码：调用方要分得清"这次请求不被接受"（4xx，重试没意义）
    // 与"服务端一时写不进去"（5xx，值得退避重试）。
    error.status = resp.status
    throw error
  }
  return (await resp.json()) as T
}

/** 集合端点统一信封：`{object: "list", data: [...]}` → 数组。 */
export async function listRequest<T = any>(
  path: string,
  options: RequestOptions = {}
): Promise<T[]> {
  const payload = await request<T[] | ApiListEnvelope<T>>(path, options)
  return Array.isArray(payload) ? payload : payload.data || []
}

/**
 * 文案端点统一信封：`{object: "texts", groups: [...]}` → 分组数组。
 * 读、写、恢复默认三个动作都走这里，store 里只会有数组。
 */
async function textsRequest(path: string, options: RequestOptions = {}): Promise<TextGroup[]> {
  const payload = await request<TextsEnvelope>(path, options)
  return Array.isArray(payload.groups) ? payload.groups : []
}

/** 后端错误体 → 一句中文说明；取不到时用状态码。插件自己的上传口也用这一份。 */
export async function errorMessage(resp: Response): Promise<string> {
  let detail = `${resp.status}`
  try {
    const data = (await resp.json()) as {
      error?: { message?: unknown }
      detail?: unknown
    }
    const candidate = data?.error?.message || data?.detail
    if (typeof candidate === 'string' && candidate) detail = candidate
  } catch {
    /* 非 JSON 错误页，用状态码 */
  }
  return typeof detail === 'string' ? detail : '请求失败'
}

/**
 * 拉取二进制并交给浏览器保存：统一收口超时、401 登录跳转、错误体提取，
 * 并在触发下载后延后释放 ObjectURL，避免浏览器异步接管流之前的释放竞态。
 */
export async function downloadBlob(
  path: string,
  filename: string,
  options: DownloadBlobOptions = {}
): Promise<Blob> {
  const {
    timeout = DEFAULT_DOWNLOAD_TIMEOUT,
    signal: userSignal,
    revokeDelayMs = DEFAULT_REVOKE_DELAY_MS,
  } = options
  const signal = userSignal || (timeout > 0 ? AbortSignal.timeout(timeout) : undefined)
  let resp: Response
  try {
    resp = await fetch(path, { signal })
  } catch (error) {
    if (userSignal) throw error
    if (isTimeout(error)) {
      throw new Error(`下载超时：本地服务没有响应（${Math.round(timeout / 1000)} 秒）。`)
    }
    throw error
  }
  if (resp.status === 401) throw toLogin()
  if (!resp.ok) {
    const error: ApiError = new Error(await errorMessage(resp))
    error.status = resp.status
    throw error
  }
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  try {
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.click()
  } catch (error) {
    URL.revokeObjectURL(url)
    throw error
  }
  const schedule =
    typeof window !== 'undefined' && typeof window.setTimeout === 'function'
      ? window.setTimeout.bind(window)
      : globalThis.setTimeout.bind(globalThis)
  const timer: unknown = schedule(() => URL.revokeObjectURL(url), revokeDelayMs)
  if (
    typeof timer === 'object' &&
    timer !== null &&
    'unref' in timer &&
    typeof (timer as { unref?: unknown }).unref === 'function'
  ) {
    ;(timer as { unref: () => void }).unref()
  }
  return blob
}

/** 上传一段音频（multipart）。录音是浏览器录的，不是库里的文件，只能这么送上去。 */
async function uploadAudio<T = unknown>(
  path: string,
  audio: Blob & { name?: string },
  fields: Record<string, string> = {}
): Promise<T> {
  const form = new FormData()
  form.append('file', audio, audio.name || '录音.wav')
  for (const [name, value] of Object.entries(fields)) form.append(name, value)
  let resp: Response
  try {
    resp = await fetch(path, {
      method: 'POST',
      body: form,
      // 转写可能要等服务把整段听完；上传本身不该无限挂着。
      signal: AbortSignal.timeout(180_000),
    })
  } catch (error) {
    if (isTimeout(error)) throw new Error('上传超时：本地服务没有响应。')
    throw error
  }
  if (resp.status === 401) throw toLogin()
  if (!resp.ok) {
    throw new Error(await errorMessage(resp))
  }
  return (await resp.json()) as T
}

/**
 * 通用 multipart 上传。音视频导入按 GB 计，所以默认**不设超时**——
 * 界面靠后端进度与取消，而不是把一个传了半天的请求掐掉。
 */
export async function uploadFile<T = any>(
  path: string,
  file: File | Blob,
  fields: Record<string, string> = {},
  timeout = 0
): Promise<T> {
  const form = new FormData()
  const name = (file as { name?: string }).name || 'file'
  form.append('file', file, name)
  for (const [key, value] of Object.entries(fields)) form.append(key, String(value))
  let resp: Response
  try {
    resp = await fetch(path, {
      method: 'POST',
      body: form,
      signal: timeout > 0 ? AbortSignal.timeout(timeout) : undefined,
    })
  } catch (error) {
    if (isTimeout(error)) throw new Error('上传超时：本地服务没有响应。')
    throw error
  }
  if (resp.status === 401) throw toLogin()
  if (!resp.ok) {
    throw new Error(await errorMessage(resp))
  }
  return (await resp.json()) as T
}

function query(params: Record<string, unknown> = {}): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value) search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  health: () => request<HealthResponse>('/api/v1/health'),
  // 只查 GitHub 的最新正式发布：不下载、不替换文件。`refresh` 跳过一分钟缓存。
  release: (refresh = false) =>
    request<ReleaseCheck>(`/api/v1/release${refresh ? '?refresh=1' : ''}`, { timeout: 20_000 }),
  // 监听范围、https 与令牌：只回答"现在生效的是什么"，改完要重启进程。
  service: () => request<ServiceStatus>('/api/v1/service'),
  /** 只提交改过的字段：`lan` / `https` / `access_token` 落盘待重启，`autostart` 立刻生效。 */
  saveService: (body: ServicePatch) =>
    request<ServiceStatus>('/api/v1/service', { method: 'PUT', body }),
  // Windows SAPI 5 系统朗读桥接：读状态、改音色/默认、安装与卸载。
  sapi: () => request<SapiStatus>('/api/v1/sapi'),
  /** 更新 SAPI 桥接音色与是否设为系统默认音色（无需提权，立刻生效）。 */
  saveSapi: (body: SapiPatch) => request<SapiStatus>('/api/v1/sapi', { method: 'PUT', body }),
  /** 安装或重装 SAPI 桥接（编译 + 注册 HKLM，会触发 UAC 提权）。 */
  installSapi: (body: SapiInstallBody = {}) =>
    request<SapiStatus>('/api/v1/sapi/install', { method: 'POST', body, timeout: 180_000 }),
  /** 卸载 SAPI 桥接并恢复系统原默认音色。 */
  uninstallSapi: () =>
    request<SapiStatus>('/api/v1/sapi/uninstall', { method: 'POST', timeout: 120_000 }),
  tree: (params: Record<string, unknown> = {}) =>
    request<TreeResponse>(`/api/v1/tree${query(params)}`),
  folders: () => request<FoldersResponse>('/api/v1/folders'),
  // 保存扫描根会同步扫一遍（大库几十秒），不能按普通请求的 30 秒掐断。
  saveFolders: (folders: string[]) =>
    request<FoldersResponse>('/api/v1/folders', {
      method: 'PUT',
      body: { folders },
      timeout: 600_000,
    }),
  /**
   * 生成结果目录（全局那一层）。每台引擎可在自己的设置里另指一处（`saveEngineOutput`）；
   * 全局目录下面生成过的东西是普通本地音色，会被扫进来。
   */
  output: () => request<OutputResponse>('/api/v1/output'),
  // 目录迁移会搬文件，按文件量计；只改路径时也很快。
  saveOutput: (dir: string) =>
    request<OutputResponse>('/api/v1/output', { method: 'PUT', body: { dir }, timeout: 600_000 }),
  /** 改全局生成目录前问一句：旧目录里有没有东西要一起搬（不碰文件）。 */
  previewOutput: (dir: string) =>
    request<OutputPreviewResponse>('/api/v1/output/preview', { method: 'POST', body: { dir } }),
  /** 存储位置（数据 / 生成结果 / 缓存 / 日志 / 识别权重）与各自占用。 */
  storage: () => request<StorageResponse>('/api/v1/storage'),
  /** 只发改过的项；空串 = 回默认。 */
  saveStorage: (patch: JsonRecord) =>
    request<StorageResponse>('/api/v1/storage', { method: 'PUT', body: patch }),
  /** 让服务在资源管理器里打开这个目录。 */
  openStorage: (key: string) =>
    request<JsonRecord>('/api/v1/storage/open', { method: 'POST', body: { key } }),
  /** 向量模型：状态、按需下载、删除。模型文件不随安装包分发。 */
  embeddingProviders: () => listRequest<EmbeddingProviderInfo>('/api/v1/embeddings/providers'),
  embeddingProvider: (key: string) =>
    request<EmbeddingProviderInfo>(`/api/v1/embeddings/providers/${encodeURIComponent(key)}`),
  downloadEmbedding: (key: string) =>
    request<EmbeddingProviderInfo>(
      `/api/v1/embeddings/providers/${encodeURIComponent(key)}/download`,
      { method: 'POST' }
    ),
  removeEmbedding: (key: string) =>
    request<EmbeddingProviderInfo>(
      `/api/v1/embeddings/providers/${encodeURIComponent(key)}/remove`,
      { method: 'POST' }
    ),
  /** 起一次后台扫描，立刻回任务快照（`state: running`）；配 `scanStatus` 轮询。 */
  scan: () => request<ScanJob>('/api/v1/scan', { method: 'POST' }),
  /** 最近一次扫描的进度：`state` running / done / failed / idle。 */
  scanStatus: () => request<ScanJob>('/api/v1/scan/status'),
  voices: (filters: Record<string, unknown> = {}) =>
    listRequest<VoiceItem>(`/api/v1/voices${query(filters)}`),
  /** 历史：录音、内录、生成物的同一张表。筛选与计数都由后端算。 */
  audio: (filters: Record<string, unknown> = {}) =>
    request<AudioHistoryResponse>(`/api/v1/audio${query(filters)}`),
  /** 入库：把这几条音频复制进目标音色并登记为样例。 */
  absorbAudio: (body: AbsorbAudioRequest) =>
    request<AbsorbAudioResponse>('/api/v1/audio/absorb', { method: 'POST', body }),
  /** 移入回收站：生成物连 sidecar 记录一起摘。 */
  deleteAudio: (body: { ids: string[] }) =>
    request<DeleteAudioResponse>('/api/v1/audio', { method: 'DELETE', body }),
  /** 各标签剩几条（`tag` 之外的筛选都算），给界面那排可点的标签用。 */
  tags: (filters: Record<string, unknown> = {}) =>
    listRequest<TagCloudItem>(`/api/v1/tags${query(filters)}`),
  /** 合成请求的规范——界面那张表由它渲染，加一项参数不用改前端。 */
  spec: () => request<SpecResponse>('/api/v1/spec'),
  /** 语气词标签的分组（通用 / 各台引擎），由后端跨引擎算，与勾选无关。 */
  marks: () => request<MarksResponse>('/api/v1/marks'),
  // 一次合成长则几分钟：超时给足，但仍有上限——服务假死时界面要能报错而不是永远转圈。
  synthesize: (payload: JsonRecord) =>
    request<SynthesizeResponse>('/api/v1/synthesize', {
      method: 'POST',
      body: payload,
      timeout: 600_000,
    }),
  voice: (id: string) => request<VoiceItem>(`/api/v1/voices/${encodeURIComponent(id)}`),
  updateVoice: (id: string, patch: JsonRecord) =>
    request<VoiceItem>(`/api/v1/voices/${encodeURIComponent(id)}`, { method: 'PUT', body: patch }),
  updateSample: (id: string, file: string, patch: JsonRecord) =>
    request<VoiceItem>(
      `/api/v1/voices/${encodeURIComponent(id)}/samples/${encodeURIComponent(file)}`,
      { method: 'PUT', body: patch }
    ),
  setMainSample: (id: string, file: string) =>
    request<VoiceItem>(`/api/v1/voices/${encodeURIComponent(id)}/main-sample`, {
      method: 'POST',
      body: { file },
    }),
  /** 移除一条样例。文件进回收站（可还原）——只摘记录的话，下次扫描它又回来了。 */
  deleteSample: (id: string, file: string) =>
    request<VoiceItem>(
      `/api/v1/voices/${encodeURIComponent(id)}/samples/${encodeURIComponent(file)}`,
      { method: 'DELETE' }
    ),
  setPrefs: (id: string, prefs: JsonRecord) =>
    request<VoiceItem>(`/api/v1/voices/${encodeURIComponent(id)}/prefs`, {
      method: 'POST',
      body: prefs,
    }),
  /** 在资源管理器里打开这条音色的文件夹（服务得在本机跑，且这条音色有本地目录）。 */
  revealVoice: (id: string) =>
    request<JsonRecord>(`/api/v1/voices/${encodeURIComponent(id)}/reveal`, { method: 'POST' }),
  /** 移除一条音色。本地音色的文件会进回收站（可还原），不是只删库里那一行。 */
  deleteVoice: (id: string) =>
    request<DeleteVoiceResponse>(`/api/v1/voices/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  deletePlatformVoice: (id: string) =>
    request<DeleteVoiceResponse>(`/api/v1/platform-voices/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  // ---- 引擎（插件）----
  engines: () => listRequest<EngineInfo>('/api/v1/engines'),
  /** 适配清单：发现到的全部引擎（含未启用），「引擎清单」照它画。 */
  engineCatalog: () => listRequest<EngineInfo>('/api/v1/engines/catalog'),
  /** 启用 / 停用。停用不动配置与库内音色，只是不再出现在各处。 */
  setEngineEnabled: (key: string, enabled: boolean) =>
    request<EngineInfo>(`/api/v1/engines/${encodeURIComponent(key)}/enabled`, {
      method: 'PUT',
      body: { enabled },
    }),
  engineSettings: (key: string) =>
    request<EngineInfo>(`/api/v1/engines/${encodeURIComponent(key)}/settings`),
  /**
   * 两个框架认识的口子走同一具请求体：`_clear: [...]` 清空某个机密项，
   * `_reset: true` 恢复插件默认（非机密回落，机密保留）。
   */
  saveEngineSettings: (key: string, values: JsonRecord) =>
    request<EngineInfo>(`/api/v1/engines/${encodeURIComponent(key)}/settings`, {
      method: 'PUT',
      body: values,
    }),
  /** 这台引擎的音色通道（音色从哪来、怎么供）。空 `mode` = 回到插件能力推导的默认。 */
  saveEngineChannel: (key: string, patch: JsonRecord) =>
    request<EngineInfo>(`/api/v1/engines/${encodeURIComponent(key)}/channel`, {
      method: 'PUT',
      body: patch,
    }),
  // 这台引擎的音色保存目录。与设置分开：它是框架给的一格，不属于 settings_schema。
  // 保存前先问 preview：旧目录里有没有东西要一起搬（不搬的话库里的旧路径就失效了）。
  previewEngineOutput: (key: string, dir: string) =>
    request<OutputPreviewResponse>(`/api/v1/engines/${encodeURIComponent(key)}/output/preview`, {
      method: 'POST',
      body: { dir },
    }),
  saveEngineOutput: (key: string, dir: string, migrate = false) =>
    request<OutputResponse>(`/api/v1/engines/${encodeURIComponent(key)}/output`, {
      method: 'PUT',
      body: { dir, migrate },
      timeout: 600_000,
    }),
  /** 按当前筛选条件轻量查询平台音色总数与对应进度（不落盘、不入库）。 */
  countEngineVoices: (key: string, filters: Record<string, unknown> = {}) =>
    request<VoiceCountResponse>(`/api/v1/engines/${encodeURIComponent(key)}/voices/count`, {
      method: 'POST',
      body: filters,
      timeout: 20_000,
    }),
  // 拉平台音色清单是一次外部网络请求，慢的时候十几秒。
  // restart = 丢掉记住的游标，这一组筛选条件从头拉；不给就接着上次的位置拉一批。
  refreshEngine: (key: string, restart = false) =>
    request<RefreshEngineResponse>(`/api/v1/engines/${encodeURIComponent(key)}/refresh`, {
      method: 'POST',
      body: { restart },
      timeout: 180_000,
    }),
  /** 清除这台引擎在库里的音色条目（只删库，磁盘上的文件不动）。 */
  clearEngineVoices: (key: string) =>
    request<ClearEngineVoicesResponse>(`/api/v1/engines/${encodeURIComponent(key)}/voices`, {
      method: 'DELETE',
    }),
  /** 音色克隆走 multipart；音源可以是上传文件，也可以是库里已有样例的 id + 文件名。 */
  cloneVoice: async (
    key: string,
    { file, ...fields }: CloneVoiceOptions
  ): Promise<CloneVoiceResponse> => {
    const form = new FormData()
    if (file) form.append('file', file)
    for (const [name, value] of Object.entries(fields)) {
      form.append(name, value ? String(value) : '')
    }
    let resp: Response
    try {
      resp = await fetch(`/api/v1/engines/${encodeURIComponent(key)}/clone`, {
        method: 'POST',
        body: form,
        // 克隆要训练平台侧的音色，按分钟计。
        signal: AbortSignal.timeout(600_000),
      })
    } catch (error) {
      if (isTimeout(error)) throw new Error('克隆超时：本地服务没有响应。')
      throw error
    }
    if (resp.status === 401) throw toLogin()
    if (!resp.ok) {
      throw new Error(await errorMessage(resp))
    }
    return (await resp.json()) as CloneVoiceResponse
  },
  /** 让对话模型写一句设计描述：只回一句话，不建音色。 */
  designPrompt: (payload: JsonRecord) =>
    request<DesignPromptResponse>('/api/v1/voices/design-prompt', {
      method: 'POST',
      body: payload,
      timeout: 180_000,
    }),

  // ---- 对话模型（LLM 插件）----
  // 与引擎同构、不同契约：那边"给文本出声"，这边"给消息回消息"。
  // 密钥读回来恒为空串；`_clear` 清空、`_reset` 恢复默认走同一具请求体。
  llmProviders: () => listRequest<LlmProviderInfo>('/api/v1/llm/providers'),
  llmProvider: (key: string) =>
    request<LlmProviderInfo>(`/api/v1/llm/providers/${encodeURIComponent(key)}`),
  saveLlmSettings: (key: string, values: JsonRecord) =>
    request<LlmProviderInfo>(`/api/v1/llm/providers/${encodeURIComponent(key)}/settings`, {
      method: 'PUT',
      body: values,
    }),
  /** 默认模型（不带 provider 的调用落到它）。 */
  setDefaultLlm: (key: string) =>
    request<LlmDefaultResponse>('/api/v1/llm/default', { method: 'PUT', body: { key } }),
  /** 平台模型清单：拉不到是 `ok:false` + 理由，不是异常。 */
  llmModels: (key: string) =>
    request<LlmModelsResponse>(`/api/v1/llm/providers/${encodeURIComponent(key)}/models`, {
      timeout: 120_000,
    }),
  /** 连通自检：一句极短的话，失败同样返回 200 + `ok:false`。 */
  testLlm: (key: string) =>
    request<LlmTestResponse>(`/api/v1/llm/providers/${encodeURIComponent(key)}/test`, {
      method: 'POST',
      timeout: 180_000,
    }),
  llmChat: (payload: JsonRecord) =>
    request<LlmChatResponse>('/api/v1/llm/chat', {
      method: 'POST',
      body: payload,
      timeout: 180_000,
    }),

  // ---- 日志 ----
  // `logs(since)` 是快照（首屏与重连补帧）；`logStreamUrl(since)` 给的是一个地址
  // 而非 promise——EventSource 只认 URL，装配那条流的事在 store/log.js 里。

  /** `since` 之后的那一段（正序）+ 当前游标 + "中间缺了一段"的标记。 */
  logs: (since = 0, limit = 1000) =>
    request<LogsResponse>(`/api/v1/logs?since=${since}&limit=${limit}`),
  logStreamUrl: (since = 0) => `/api/v1/logs/stream?since=${since}`,
  /** 界面上的提示也写进日志链路（失败不打扰用户：toast 已经说过了）。 */
  clientLog: (message: string, level = 'info') =>
    request<JsonRecord>('/api/v1/logs', {
      method: 'POST',
      body: { message, level, source: 'ui' },
    }).catch(() => {}),

  // ---- 头像匹配 ----
  // 来源只给候选图片；服务端负责下载、裁成方形、命名与落盘。一次只查一个来源，
  // `source` 取 `avatarStatus()` 下发的 key。
  avatarStatus: () => request<AvatarStatusResponse>('/api/v1/avatar/status'),
  generateAvatar: (voiceId: string, source: string) =>
    request<AvatarGenerateResponse>(`/api/v1/avatar/voices/${encodeURIComponent(voiceId)}`, {
      method: 'POST',
      body: { source },
      timeout: 180_000,
    }),
  /** 裁好的候选图（缩略图 + 出处），**不落盘**；挑好后再 apply。 */
  avatarCandidates: (voiceId: string, source: string) =>
    request<AvatarCandidatesResponse>(
      `/api/v1/avatar/voices/${encodeURIComponent(voiceId)}/candidates`,
      {
        method: 'POST',
        body: { source },
        timeout: 180_000,
      }
    ),
  applyAvatar: (voiceId: string, token: string) =>
    request<VoiceItem>(`/api/v1/avatar/voices/${encodeURIComponent(voiceId)}/apply`, {
      method: 'POST',
      body: { token },
    }),

  // ---- 语音识别 ----
  // 识别是另一类插件（"音频 → 文字"），与合成引擎共用发现与配置，接口自成一组：
  // 没有"安装/下载"——模型从哪来是插件自己的事。

  /** 每台识别引擎的说明、当前值与就绪情况（不探网络，很便宜）。 */
  asr: () => request<AsrStatusResponse>('/api/v1/asr'),
  /** 「连接时自动识别」那一轮的进度（toast 轮询它）。 */
  asrFill: () => request<AsrFillStatus>('/api/v1/asr/fill'),
  /** 停止补逐字稿：当前这条收尾后不再开始下一条。 */
  cancelAsrFill: () => request<JsonRecord>('/api/v1/asr/fill/cancel', { method: 'POST' }),
  /** 当前用哪台。空串 = 自动，按引擎顺序用当前开着的服务。 */
  setAsrCurrent: (key: string) =>
    request<AsrStatusResponse>('/api/v1/asr/current', { method: 'PUT', body: { key } }),
  /** 应用层识别选项：自动识别 / 写回样例 / 录音转写。 */
  saveAsrOptions: (patch: JsonRecord) =>
    request<AsrStatusResponse>('/api/v1/asr/options', { method: 'PUT', body: patch }),
  /** 保存一台识别引擎的配置；`_clear` / `_reset` 的语义与合成引擎一致。 */
  saveAsrSettings: (key: string, patch: JsonRecord) =>
    request<AsrStatusResponse>(`/api/v1/asr/engines/${encodeURIComponent(key)}/settings`, {
      method: 'PUT',
      body: patch,
    }),
  /** 连一下这台引擎：能不能用、它有哪些模型。 */
  probeAsr: (key: string) =>
    request<AsrProbeResponse>(`/api/v1/asr/engines/${encodeURIComponent(key)}/probe`, {
      method: 'POST',
    }),
  /** 听一条样例。给的是"哪条音色的哪个文件"，不是一个路径。 */
  transcribe: (voiceId: string, file: string) =>
    request<TranscribeResponse>('/api/v1/asr/transcribe', {
      method: 'POST',
      body: { voice_id: voiceId, file },
      timeout: 180_000,
    }),
  /** 麦克风语音输入：一段录音 → 一句话。这段录音不属于任何音色，听完即删。 */
  dictate: (audio: Blob) => uploadAudio<TranscribeResponse>('/api/v1/asr/dictation', audio),
  /**
   * 麦克风录一段当参考音频：落盘并回路径（+ 顺手听出来的逐字稿）。
   * 不传 `transcribe` 时由服务端按「录音后自动转写」决定。
   */
  saveRecording: (audio: Blob, transcribe?: boolean) =>
    uploadAudio<RecordingUploadResponse>(
      '/api/v1/recordings',
      audio,
      transcribe === undefined ? {} : { transcribe: transcribe ? '1' : '0' }
    ),
  /** 补听一段已落盘的临时录音（自动转写关闭时的手动入口）。 */
  transcribeRecording: (name: string) =>
    request<TranscribeResponse>(`/api/v1/recordings/${encodeURIComponent(name)}/transcribe`, {
      method: 'POST',
    }),
  /** 内录状态：可用性、热键与注册结果。起停由托盘热键完成，页面只读状态。 */
  capture: () => request<CaptureStatus>('/api/v1/capture/status'),

  // ---- 文案库 ----
  // 生成样例时"挑一句现成的"那几组句子。它写在服务的数据目录里、设置页可改，
  // 不写死在前端：念什么口味是每个人自己的事，为加一句去改代码重构建太重了。

  texts: () => textsRequest('/api/v1/texts'),
  /** 整份替换；返回值仍是分组数组，保存后界面接着读它。 */
  saveTexts: (groups: TextGroup[]) =>
    textsRequest('/api/v1/texts', { method: 'PUT', body: { groups } }),
  /** 恢复默认那一份（并且从此算你改过的）。 */
  resetTexts: () => textsRequest('/api/v1/texts/reset', { method: 'POST' }),

  // ---- 用户词表 ----
  // 情绪候选与引导指令预设：默认在仓库（情绪词表 + 各引擎 instructions.json），
  // 用户差别在数据目录。整包给设置页；保存按节局部传（只传改过的那一节）。

  vocab: () => request<LexiconState>('/api/v1/vocab'),
  saveVocab: (patch: JsonRecord) =>
    request<LexiconState>('/api/v1/vocab', { method: 'PUT', body: patch }),
  /** 读音替换：词 → 同音词，合成前由网关作用到正文。 */
  pronunciations: () => request<PronunciationsResponse>('/api/v1/pronunciations'),
  savePronunciations: (entries: PronunciationEntry[]) =>
    request<PronunciationsResponse>('/api/v1/pronunciations', {
      method: 'PUT',
      body: { entries },
    }),

  // ---- 生产方插件 ----
  // 宿主只提供通用三件：清单、自描述、配置。书籍相关端点在插件自己的 api 里。
  producers: () => listRequest<ProducerInfo>('/api/v1/producers'),
  producer: (key: string) => request<ProducerInfo>(`/api/v1/producers/${key}`),
  setProducerEnabled: (key: string, enabled: boolean) =>
    request<ProducerInfo>(`/api/v1/producers/${key}/enabled`, {
      method: 'PUT',
      body: { enabled },
    }),
  saveProducer: (key: string, body: JsonRecord) =>
    request<ProducerInfo>(`/api/v1/producers/${key}/settings`, { method: 'PUT', body }),
  /** 打开某个配置字段指向的目录（如创作项目的项目目录）。 */
  openProducerField: (key: string, field: string) =>
    request<JsonRecord>(`/api/v1/producers/${key}/settings/open`, {
      method: 'POST',
      body: { field },
    }),
  /** 生产方声明的 AI 提示词（设置页「词表」里编辑的那几组）。 */
  producerPrompts: (key: string) => request<JsonRecord>(`/api/v1/producers/${key}/prompts`),
  saveProducerPrompts: (key: string, patch: JsonRecord) =>
    request<JsonRecord>(`/api/v1/producers/${key}/prompts`, { method: 'PUT', body: patch }),
}
