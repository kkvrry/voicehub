// @ts-check
// 配音工作区的状态与动作。宿主只保留「当前打开哪一家生产方」。
import { computed, reactive } from 'vue'
import { api as hostApi } from '../../api'
import { store as hostStore } from '../../store'
import { say } from '../../store/shell'
import * as api from './api'

const LAST_KEY = 'vh.dubbing.project'
const PANEL_KEY = 'vh.dubbing.panel'
const PANEL_MAX_KEY = 'vh.dubbing.panel-max'

/**
 * @typedef {import('./types').DubbingCue} DubbingCue
 * @typedef {import('./types').DubbingRole} DubbingRole
 * @typedef {import('./types').DubbingJob} DubbingJob
 * @typedef {import('./types').DubbingCut} DubbingCut
 * @typedef {import('./types').DubbingDetail} DubbingDetail
 * @typedef {import('./types').DubbingCueEffectiveStatus} DubbingCueEffectiveStatus
 * @typedef {import('./types').TimelineCommandKind} TimelineCommandKind
 */

/** @param {string} key */
function readNumber(key) {
  const value = Number(window.localStorage.getItem(key) || 0)
  return Number.isFinite(value) && value > 0 ? value : 0
}

export const state = reactive({
  loaded: false,
  projects: /** @type {Record<string, any>[]} */ ([]),
  storage: '',
  asr: { ready: false, note: '' },
  currentId: '',
  detail: /** @type {DubbingDetail | null} */ (null),
  /** 下区视图：时间轴 / 字幕，同一块区域二选一。默认字幕——配音的日常动作是改字与听音。 */
  view: /** @type {'timeline' | 'subtitle'} */ ('subtitle'),
  /** 预览上的字幕叠加：off | text | role。 */
  overlay: /** @type {'off' | 'text' | 'role'} */ ('role'),
  /** 下区高度（px）。0 = 按窗口比例算一个默认值，拖动分隔条后是用户定的像素。 */
  panelHeight: readNumber(PANEL_KEY),
  /** 下区占满整列：改字幕时把预览整块收起来。 */
  panelMax: window.localStorage.getItem(PANEL_MAX_KEY) === '1',
  selectedCue: '',
  /** 多选：字幕表里勾中的段；批量改角色 / 配音 / 删除都读这一份。 */
  selectedIds: /** @type {string[]} */ ([]),
  /** 上一次勾选的位置：Shift 连选取它到当前行。 */
  anchorId: '',
  playTime: 0,
  playing: false,
  /** 预览播放倍速（0.75 / 1 / 1.25 / 1.5 / 2）。 */
  playbackRate: 1,
  /** 时间轴缩放倍数（1–16）与待提交裁剪入/出点（ms）。 */
  timelineZoom: 1,
  cutInMs: /** @type {number | null} */ (null),
  cutOutMs: /** @type {number | null} */ (null),
  /** 让预览媒体跳到某个时间点：`n` 递增，组件只在变化时执行一次。 */
  seek: { at: 0, n: 0 },
  /** 触发预览播放/暂停切换（全局 Space 快捷键）。 */
  playToggle: { n: 0 },
  /** 路由到时间轴视图的快捷键指令（split / merge / delete / set-in / set-out）。 */
  timelineCmd: { kind: /** @type {TimelineCommandKind | ''} */ (''), n: 0 },
  /** 试听某一段原声：从 `start` 播到 `end` 就停（`n` 递增触发一次）。 */
  audition: { start: 0, end: 0, n: 0 },
  /** 让预览停下来（逐段音频要独占播放，不能和原声一起响）。 */
  pause: { n: 0 },
  uploading: false,
  /** 正在等本机文件选择框 / 引用导入：与上传分开，按钮上说清在做哪一件事。 */
  linking: false,
  /** 离散编辑请求在飞锁：防止双击分割 / 删段 / 裁剪 / 撤销发出并发写。 */
  mutating: false,
  /** 分轨步骤里选中的模型 id：换项目后由界面按可用清单重置。 */
  separationModel: '',
  busy: '',
  error: '',
  message: '',
  /** 正在编辑的段 id（空 = 没人在打字）：轮询回来时只放行其他段。 */
  editing: '',
  /** 没写进库的段 id：行上标「未保存」，后台还在重试。 */
  pending: /** @type {Record<string, boolean>} */ ({}),
})

let pollTimer = 0
let pollToken = 0
/** 本地写库的次数与在飞数量：轮询快照比它旧就不能落地，否则会擦掉刚改的字。 */
let writeRev = 0
let writesInFlight = 0

/**
 * 没写进库的改动：`cueId -> { projectId, patch }`。留着退避重试，界面照旧显示它。
 * @type {Map<string, { projectId: string, patch: Record<string, any> }>}
 */
const pendingWrites = new Map()
let retryTimer = 0
let retryDelay = 1500

/**
 * 包一次写库：进场和落地都算一次版本变化。
 * @template T
 * @param {() => Promise<T>} action
 * @returns {Promise<T>}
 */
async function mutate(action) {
  writesInFlight += 1
  writeRev += 1
  try {
    return await action()
  } finally {
    writesInFlight -= 1
    writeRev += 1
  }
}

/**
 * 把没写进去的改动盖在服务端数据上（只盖当前项目的那几条）。
 * @param {DubbingCue[]} list
 * @returns {DubbingCue[]}
 */
function withPending(list) {
  if (!pendingWrites.size) return list
  return list.map((cue) => {
    const item = pendingWrites.get(cue.id)
    return item && item.projectId === state.currentId ? { ...cue, ...item.patch } : cue
  })
}

/** @param {string} cueId */
function forgetWrite(cueId) {
  pendingWrites.delete(cueId)
  delete state.pending[cueId]
}

function armRetry() {
  if (retryTimer) return
  retryTimer = window.setTimeout(() => {
    retryTimer = 0
    void flushPending()
  }, retryDelay)
}

/** 重试所有没写进去的改动；还失败就翻倍延时再来，成功后回到 1.5 秒。 */
async function flushPending() {
  if (!pendingWrites.size) {
    retryDelay = 1500
    return
  }
  for (const [cueId, item] of [...pendingWrites]) {
    if (item.projectId !== state.currentId) continue
    try {
      const updated = await mutate(() => api.updateCue(item.projectId, cueId, item.patch))
      forgetWrite(cueId)
      const list = /** @type {DubbingCue[]} */ (state.detail?.cues || [])
      const at = list.findIndex((cue) => cue.id === cueId)
      if (at >= 0) list[at] = updated
    } catch (error) {
      const status = /** @type {{ status?: number }} */ (error)?.status
      // 请求本身不被接受（段落已删）：留着也没用，别再重试。
      if (status && status < 500) forgetWrite(cueId)
    }
  }
  if (pendingWrites.size) {
    retryDelay = Math.min(15000, Math.round(retryDelay * 2))
    armRetry()
  } else {
    retryDelay = 1500
  }
}

export const project = computed(() => state.detail?.project || null)
export const cues = computed(() => /** @type {DubbingCue[]} */ (state.detail?.cues || []))
export const roles = computed(() => /** @type {DubbingRole[]} */ (state.detail?.roles || []))
export const steps = computed(() => state.detail?.steps || [])
export const job = computed(() => state.detail?.job || null)
export const mixReady = computed(() => Boolean(state.detail?.paths?.mix))
/** 后台任务、离散编辑或上传在飞时为 true：时间轴与结构变更操作共用此防连点口径。 */
export const working = computed(
  () =>
    Boolean(state.busy) ||
    state.mutating ||
    state.uploading ||
    state.linking ||
    state.detail?.job?.state === 'running'
)
export const cuts = computed(() => {
  const raw = project.value?.options?.cuts
  return Array.isArray(raw) ? normalizeCuts(raw, Number(project.value?.duration_ms) || 0) : []
})

/**
 * 段落当前有效状态（时间轴与字幕表唯一判据）：兼顾未保存、原声、音频缺失与过期。
 * @param {DubbingCue} cue
 * @returns {DubbingCueEffectiveStatus}
 */
export function cueEffectiveStatus(cue) {
  if (state.pending[cue.id]) return 'unsaved'
  const role = roleOf(cue)
  const dub = role ? role.mode === 'tts' || role.mode === 'rvc' : Boolean(cue.dub)
  if (!dub) return 'keep'
  if (cue.state === 'failed') return 'failed'
  if (cue.state === 'stale' && cue.audio && cue.audio_ok !== false) return 'stale'
  if (cue.state === 'ready' && cue.audio && cue.audio_ok !== false) return 'ready'
  return 'empty'
}

/** @param {DubbingCue} cue */
export function roleOf(cue) {
  const list = roles.value
  if (!list.length) return null
  return list.find((role) => role.id === cue.role_id) || list[0]
}

/** @param {DubbingCue} cue */
export function roleName(cue) {
  return roleOf(cue)?.name || '旁白'
}

export function selectedCue() {
  return cues.value.find((cue) => cue.id === state.selectedCue) || null
}

const pickedCues = computed(() =>
  cues.value.filter((cue) => state.selectedIds.includes(cue.id))
)

export function clearPicks() {
  state.selectedIds = []
  state.anchorId = ''
}

/** @param {string} id */
export function togglePick(id) {
  state.selectedIds = state.selectedIds.includes(id)
    ? state.selectedIds.filter((/** @type {string} */ item) => item !== id)
    : [...state.selectedIds, id]
  state.anchorId = id
}

/**
 * Shift 连选：范围由表格按当前筛选结果给出，这里只负责替换这段区间。
 * @param {string[]} ids
 */
export function pickRange(ids) {
  const keep = state.selectedIds.filter((/** @type {string} */ id) => !ids.includes(id))
  state.selectedIds = [...new Set([...keep, ...ids])]
  state.anchorId = ids[ids.length - 1] || state.anchorId
}

/** @param {string[]} ids */
export function setPicks(ids) {
  state.selectedIds = [...new Set(ids)]
  state.anchorId = ids[ids.length - 1] || ''
}

/** 选中段对应的角色：左栏「指定」先落到这个角色。 */
export const activeRoleId = computed(() => {
  const cue = selectedCue()
  const list = roles.value
  if (!list.length) return ''
  if (cue) return cue.role_id || list[0].id
  const picked = pickedCues.value[0]
  return picked?.role_id || list[0].id
})

/** 有旧音频但文本/音色已改、或干脆没配音的段：导出的成片会和字幕对不上。 */
export const exportBlockers = computed(() => {
  const stats = state.detail?.stats
  return {
    stale: Number(stats?.stale || 0),
    failed: Number(stats?.failed || 0),
    pending: Number(stats?.pending || 0),
    unvoiced: Number(stats?.unvoiced || 0),
  }
})

let errorTimer = 0
/** 这一次由界面发起的任务：跑完要把结果说一声（尤其是"有 N 段失败"）。 */
let watchingJob = ''

/**
 * 任务落定：失败或部分失败时给出原因。以前只在行上写"失败"，用户不知道是引擎没起。
 * @param {DubbingJob | null} job
 */
function reportJob(job) {
  if (!job || !job.id || job.id !== watchingJob || job.state === 'running') return
  watchingJob = ''
  void loadOverview()
  if (job.state === 'failed') {
    fail(new Error(job.message || '任务没有完成。'))
    return
  }
  if (job.state === 'cancelled') {
    say('已取消。', { kind: 'warn' })
    return
  }
  if (job.state === 'interrupted') {
    say(job.message || '任务已中断。', { kind: 'warn' })
    return
  }
  if (job.kind === 'assemble' || job.kind === 'export' || job.kind === 'separate') {
    if (job.message) {
      say(job.message, {
        kind: job.kind === 'assemble' && job.message.includes('截断') ? 'warn' : 'success',
      })
    }
    return
  }
  if (job.failed) {
    say(job.message || `有 ${job.failed} 段没有成功。`, { kind: 'warn' })
  }
}

/** @param {unknown} error */
function fail(error) {
  const text = error instanceof Error ? error.message : String(error)
  state.error = text
  // 页内底栏是唯一提示：同一句话再弹一次 toast 只是把屏幕占满两次。
  // 日志仍要留一条，事后排查看得到。
  void hostApi.clientLog(text, 'error')
  // 底栏那句是"这一次没成功"的说明，不是常驻状态：留八秒够读完。
  if (errorTimer) window.clearTimeout(errorTimer)
  errorTimer = window.setTimeout(() => {
    if (state.error === text) state.error = ''
  }, 8000)
  return text
}

/**
 * 把播放头移到某处：预览媒体与段落表共用同一个入口。
 * @param {number} seconds
 */
export function seekTo(seconds) {
  const at = Math.max(0, Number(seconds) || 0)
  state.playTime = at
  state.seek = { at, n: state.seek.n + 1 }
}

/** 切换预览播放 / 暂停（全局 Space 快捷键入口）。 */
export function togglePreviewPlay() {
  state.playToggle = { n: state.playToggle.n + 1 }
}

/**
 * 相对微调播放头位置（秒），自动夹取到片长范围。
 * @param {number} deltaSeconds
 */
export function nudgePlayTime(deltaSeconds) {
  const durationSec = Math.max(0, Number(project.value?.duration_ms) || 0) / 1000
  const next = Math.min(durationSec, Math.max(0, (Number(state.playTime) || 0) + deltaSeconds))
  seekTo(next)
}

/**
 * 调整预览播放倍速。
 * @param {number} rate
 */
export function setPlaybackRate(rate) {
  const allowed = [0.75, 1, 1.25, 1.5, 2]
  state.playbackRate = allowed.includes(rate) ? rate : 1
}

/**
 * 把全局快捷键转发到当前时间轴视图。
 * @param {TimelineCommandKind} kind
 */
export function dispatchTimelineCommand(kind) {
  state.timelineCmd = { kind, n: state.timelineCmd.n + 1 }
}

/**
 * 试听一段原声：预览从这一段开头放到结尾。
 * @param {DubbingCue | null} cue
 */
export function auditionCue(cue) {
  if (!cue) return
  const start = cue.start_ms / 1000
  const end = cue.end_ms / 1000
  state.playTime = start
  state.seek = { at: start, n: state.seek.n + 1 }
  state.audition = { start, end, n: state.audition.n + 1 }
}

/** 让预览停下：逐段配音要独占声音。 */
export function pausePreview() {
  state.pause = { n: state.pause.n + 1 }
}

/**
 * 下区高度：抽屉式地用一次记一次，下次打开还是这个高度。
 * @param {number} pixels
 */
export function setPanelHeight(pixels) {
  const value = Math.max(0, Math.round(Number(pixels) || 0))
  state.panelHeight = value
  if (value > 0) window.localStorage.setItem(PANEL_KEY, String(value))
  else window.localStorage.removeItem(PANEL_KEY)
}

export function togglePanelMax() {
  state.panelMax = !state.panelMax
  window.localStorage.setItem(PANEL_MAX_KEY, state.panelMax ? '1' : '0')
}

export async function loadOverview() {
  try {
    const payload = await api.overview()
    state.projects = payload.projects || []
    state.storage = payload.storage || ''
    state.asr = payload.asr || { ready: false, note: '' }
    state.loaded = true
    state.error = ''
    return payload
  } catch (error) {
    fail(error)
    return null
  }
}

/** 打开插件时调用：恢复上次的项目，没有就保持空态。

    每次都重拉一遍项目列表：别的标签页删了项目、或上次退在导入中途，
    列表与磁盘可能已经对不上。
 */
export async function open() {
  hostStore.assignTarget = '角色'
  await loadOverview()
  if (state.currentId) {
    await refresh({ silent: true })
    return
  }
  const remembered = window.localStorage.getItem(LAST_KEY) || ''
  const exists = state.projects.some((/** @type {Record<string, any>} */ item) => item.id === remembered)
  if (exists) await select(remembered)
}

/** @param {string} id */
export async function select(id) {
  stopPolling()
  state.currentId = id || ''
  state.detail = null
  state.selectedCue = ''
  clearPicks()
  state.playTime = 0
  state.timelineZoom = 1
  state.cutInMs = null
  state.cutOutMs = null
  hostStore.assignTarget = '角色'
  if (!id) {
    window.localStorage.removeItem(LAST_KEY)
    return
  }
  window.localStorage.setItem(LAST_KEY, id)
  await refresh()
}

export async function refresh({ silent = false } = {}) {
  const id = state.currentId
  if (!id) return null
  const rev = writeRev
  try {
    const payload = await api.detail(id)
    // 快照比本地旧：请求发出后这边改过库（或在飞），落地就会把用户刚敲的字擦掉。
    // 丢掉这份，等下一轮——写库落地后 writeRev 又变了，下一轮必然拿到新数据。
    if (quietStale(rev)) return null
    // 没写进去的那几段盖在服务端数据上：重试成功前，界面不能先"变回原样"。
    const fresh = withPending(payload.cues)
    if (state.editing) {
      // 只保住正在改的那一段，其余照常更新：以前整表冻结，合成进度在编辑时全停。
      const local = new Map(
        /** @type {DubbingCue[]} */ (state.detail?.cues || []).map((cue) => [cue.id, cue])
      )
      state.detail = {
        ...payload,
        cues: fresh.map((cue) =>
          cue.id === state.editing ? local.get(cue.id) || cue : cue
        ),
      }
    } else {
      state.detail = { ...payload, cues: fresh }
    }
    state.error = ''
    reportJob(payload.job)
    if (
      state.selectedCue &&
      !payload.cues.some((/** @type {DubbingCue} */ cue) => cue.id === state.selectedCue)
    ) {
      state.selectedCue = ''
    }
    // 段落被删掉后多选里会留下不存在的 id：留给批量操作只会报"找不到这一段"。
    const ids = new Set(payload.cues.map((/** @type {DubbingCue} */ cue) => cue.id))
    state.selectedIds = state.selectedIds.filter((/** @type {string} */ itemId) => ids.has(itemId))
    if (state.anchorId && !ids.has(state.anchorId)) state.anchorId = ''
    if (payload.job && payload.job.state === 'running') schedulePoll()
    return payload
  } catch (error) {
    if (!silent) fail(error)
    return null
  }
}

/**
 * 这份快照能不能落地：在飞时不能，版本变了也不能（变了就再拉一轮）。
 * @param {number} rev
 */
function quietStale(rev) {
  if (!writesInFlight && rev === writeRev) return false
  schedulePoll()
  return true
}

function stopPolling() {
  pollToken += 1
  if (pollTimer) window.clearTimeout(pollTimer)
  pollTimer = 0
}

function schedulePoll() {
  const token = ++pollToken
  if (pollTimer) window.clearTimeout(pollTimer)
  pollTimer = window.setTimeout(async () => {
    if (token !== pollToken) return
    await refresh({ silent: true })
  }, 1000)
}

/** @param {File} file */
export async function uploadFile(file) {
  state.uploading = true
  try {
    const payload = await api.upload(file, file.name.replace(/\.[^.]+$/, ''))
    await loadOverview()
    state.detail = payload
    state.currentId = payload.project.id
    clearPicks()
    window.localStorage.setItem(LAST_KEY, state.currentId)
    state.selectedCue = payload.cues?.[0]?.id || ''
    state.timelineZoom = 1
    state.cutInMs = null
    state.cutOutMs = null
    say(`已导入「${payload.project.name}」。`, { kind: 'success' })
    return payload
  } catch (error) {
    fail(error)
    return null
  } finally {
    state.uploading = false
  }
}

/** 引用本机文件建项目：先由宿主问路径，再让后端登记；源文件不复制进项目。 */
export async function linkLocalProject() {
  if (state.linking) return null
  state.linking = true
  try {
    const picked = await api.pickSource()
    const path = String(picked?.path || '')
    if (!path) return null
    const payload = await api.link(path, '')
    await loadOverview()
    state.detail = payload
    state.currentId = payload.project.id
    clearPicks()
    window.localStorage.setItem(LAST_KEY, state.currentId)
    state.selectedCue = payload.cues?.[0]?.id || ''
    state.timelineZoom = 1
    state.cutInMs = null
    state.cutOutMs = null
    say(`已引用「${payload.project.source_name}」，原片留在原处。`, { kind: 'success' })
    return payload
  } catch (error) {
    fail(error)
    return null
  } finally {
    state.linking = false
  }
}

/** 引用的源文件被移动、改名后重新指定；后端校验时长与音轨。 */
export async function relinkSource() {
  if (!state.currentId || state.linking) return null
  state.linking = true
  try {
    const picked = await api.pickSource()
    const path = String(picked?.path || '')
    if (!path) return null
    state.detail = await api.relink(state.currentId, path)
    await loadOverview()
    say('已重新指定源文件；混音需要重新贴齐。', { kind: 'success' })
    return state.detail
  } catch (error) {
    fail(error)
    return null
  } finally {
    state.linking = false
  }
}

/** @param {File} file */
export async function importSubtitles(file) {
  if (!state.currentId || !file) return null
  state.uploading = true
  try {
    const payload = await api.importSubtitles(state.currentId, file)
    state.detail = payload
    clearPicks()
    state.selectedCue = payload.cues?.[0]?.id || ''
    await loadOverview()
    say(`已导入字幕：${payload.stats?.total || payload.cues?.length || 0} 段。`, {
      kind: 'success',
    })
    return payload
  } catch (error) {
    fail(error)
    return null
  } finally {
    state.uploading = false
  }
}

/** @param {string} name */
export async function renameProject(name) {
  if (!state.currentId) return null
  try {
    state.detail = await mutate(() => api.rename(state.currentId, name))
    await loadOverview()
    return state.detail
  } catch (error) {
    fail(error)
    return null
  }
}

export async function removeProject() {
  const id = state.currentId
  if (!id) return
  try {
    await api.remove(id)
    for (const [cueId, item] of [...pendingWrites]) {
      if (item.projectId === id) forgetWrite(cueId)
    }
    stopPolling()
    state.detail = null
    state.currentId = ''
    window.localStorage.removeItem(LAST_KEY)
    await loadOverview()
    say('项目已删除。', { kind: 'success' })
  } catch (error) {
    fail(error)
  }
}

/**
 * @param {() => Promise<any>} action
 * @param {string} label
 */
async function runJob(action, label) {
  state.busy = label
  try {
    const payload = await action()
    if (state.detail) state.detail = { ...state.detail, job: payload }
    watchingJob = payload.id
    schedulePoll()
    return payload
  } catch (error) {
    fail(error)
    return null
  } finally {
    state.busy = ''
  }
}

export function transcribe() {
  return runJob(() => api.transcribe(state.currentId), 'transcribe')
}

/** 分轨：用户点一次就重跑一次，换模型后旧产物被覆盖。 */
export function separate(model = '') {
  return runJob(() => api.separate(state.currentId, model), 'separate')
}

export async function removeSeparation() {
  if (!state.currentId) return null
  try {
    state.detail = await mutate(() => api.removeSeparation(state.currentId))
    say('已移除分轨；混音回到整条原声。', { kind: 'success' })
    return state.detail
  } catch (error) {
    fail(error)
    return null
  }
}

export function synthAll() {
  return runJob(() => api.synth(state.currentId), 'synth')
}

/** @param {string} cueId */
export function synthOne(cueId) {
  // 用户点名「重配这一段」：同一个键也重新请求引擎，不拿旧产物糊弄。
  return runJob(() => api.synth(state.currentId, [cueId], true), 'synth')
}

export function assemble() {
  return runJob(() => api.assemble(state.currentId), 'assemble')
}

export function exportFilm(allowIncomplete = false) {
  return runJob(() => api.exportFilm(state.currentId, allowIncomplete), 'export')
}

/**
 * 批量改角色：角色的「配音 / 原声」处理方式决定这些段要不要重配。
 * @param {string} roleId
 */
export async function applyRoleToSelection(roleId) {
  const ids = [...state.selectedIds]
  if (!ids.length) return null
  try {
    const payload = await mutate(() => api.batchCues(state.currentId, {
      action: 'role',
      cue_ids: ids,
      role_id: roleId || '',
    }))
    if (state.detail) {
      state.detail.cues = payload.data
      state.detail.stats = payload.stats
    }
    const role = roles.value.find((item) => item.id === roleId) || roles.value[0]
    say(`已把 ${ids.length} 段改为「${role?.name || '旁白'}」。`, { kind: 'success' })
    void refresh({ silent: true })
    return payload
  } catch (error) {
    fail(error)
    return null
  }
}

/** 只重配选中的段：保留原声的段与缺音色的段由后端跳过。 */
export async function synthSelection() {
  const ids = [...state.selectedIds]
  if (!ids.length) return null
  return runJob(() => api.synth(state.currentId, ids, true), 'synth')
}

export async function deleteSelection() {
  const ids = [...state.selectedIds]
  if (!ids.length) return null
  return guardedEdit(async () => {
    try {
      const payload = await mutate(() => api.batchCues(state.currentId, {
        action: 'delete',
        cue_ids: ids,
      }))
      if (state.detail) {
        state.detail.cues = payload.data
        state.detail.stats = payload.stats
      }
      const first = state.selectedCue
      clearPicks()
      if (first && !payload.data.some((/** @type {DubbingCue} */ cue) => cue.id === first)) {
        state.selectedCue = ''
      }
      say(`已删除 ${ids.length} 段。`, { kind: 'success' })
      // 批量删除响应同样不带统计与撤销状态：补一次详情，撤销按钮立刻可用。
      void refresh({ silent: true })
      return payload
    } catch (error) {
      fail(error)
      return null
    }
  })
}

/**
 * @param {DubbingCue} cue
 * @param {Record<string, any>} patch
 */
export async function patchCue(cue, patch) {
  const list = /** @type {DubbingCue[]} */ (state.detail?.cues || [])
  const index = list.findIndex((item) => item.id === cue.id)
  const before = index >= 0 ? { ...list[index] } : null
  // 先上屏：写库这几十毫秒里，用户看到的也该是自己刚敲的那一句。
  if (index >= 0) list[index] = { ...list[index], ...patch }
  try {
    const updated = await mutate(() => api.updateCue(state.currentId, cue.id, patch))
    forgetWrite(cue.id)
    const cuesNow = /** @type {DubbingCue[]} */ (state.detail?.cues || [])
    const at = cuesNow.findIndex((item) => item.id === cue.id)
    if (at >= 0 && state.detail) state.detail.cues[at] = updated
    // 改时间码会写一条撤销日志：补拉一次详情，撤销按钮立刻更新。
    if ('start_ms' in patch || 'end_ms' in patch) {
      void refresh({ silent: true })
    }
    return updated
  } catch (error) {
    const status = /** @type {{ status?: number }} */ (error)?.status
    // 请求本身不被接受（段落已删、参数不合法）：退回原样，别把界面留在假状态。
    if (status && status < 500) {
      if (before) {
        const cuesNow = /** @type {DubbingCue[]} */ (state.detail?.cues || [])
        const at = cuesNow.findIndex((item) => item.id === cue.id)
        if (at >= 0 && state.detail) state.detail.cues[at] = before
      }
      fail(error)
      return null
    }
    // 5xx / 服务重启 / 断网：这次改动不能丢。留在界面上，后台退避重试，
    // 行上显示"未保存"——以前它的表现就是"改完自己变回去了"。
    // 同一段先后改了两格（先改字、再换角色）时按补丁合并，后一次不能把前一次盖掉。
    const queued = pendingWrites.get(cue.id)
    pendingWrites.set(cue.id, {
      projectId: state.currentId,
      patch: { ...(queued?.patch || {}), ...patch },
    })
    state.pending[cue.id] = true
    fail(error)
    armRetry()
    return null
  }
}

/**
 * @param {DubbingRole} role
 * @param {Record<string, any>} patch
 */
export async function patchRole(role, patch) {
  try {
    const updated = await mutate(() => api.updateRole(state.currentId, role.id, patch))
    const list = /** @type {DubbingRole[]} */ (state.detail?.roles || [])
    const index = list.findIndex((item) => item.id === role.id)
    if (index >= 0) list[index] = updated
    // 换音色会把该角色名下的段标成过期：重拉一次状态，行上的标记才会变。
    await refresh({ silent: true })
    return updated
  } catch (error) {
    fail(error)
    return null
  }
}

/** @param {string} name */
export async function createRole(name) {
  try {
    const role = await mutate(() => api.addRole(state.currentId, { name }))
    state.detail?.roles.push(role)
    return role
  } catch (error) {
    fail(error)
    return null
  }
}

/** @param {DubbingRole} role */
export async function removeRole(role) {
  try {
    await mutate(() => api.deleteRole(state.currentId, role.id))
    await refresh()
  } catch (error) {
    fail(error)
  }
}

/**
 * 离散编辑防连点锁：在飞时忽略重复触发，避免并发分割/删除/裁剪/撤销。
 * @template T
 * @param {() => Promise<T | null>} task
 * @returns {Promise<T | null>}
 */
async function guardedEdit(task) {
  if (state.mutating || Boolean(state.busy) || state.detail?.job?.state === 'running') {
    return null
  }
  state.mutating = true
  try {
    return await task()
  } finally {
    state.mutating = false
  }
}

/**
 * @param {DubbingCue} cue
 * @param {number} atMs
 */
export async function splitCue(cue, atMs) {
  return guardedEdit(async () => {
    try {
      const payload = await mutate(() => api.splitCue(state.currentId, cue.id, atMs))
      if (state.detail) state.detail.cues = payload.data
      await refresh({ silent: true })
      return payload.data
    } catch (error) {
      fail(error)
      return null
    }
  })
}

/**
 * 统一在播放头处分割段落（时间轴、快捷键、右键菜单共用唯一口径）。
 * @param {DubbingCue | null} cue
 */
export async function splitCueAtPlayhead(cue) {
  if (!cue) return null
  const at = Math.round((Number(state.playTime) || 0) * 1000)
  if (at <= Number(cue.start_ms) + 40 || at >= Number(cue.end_ms) - 40) {
    fail(new Error('请先将播放头移到该段落内部再分割。'))
    return null
  }
  return splitCue(cue, at)
}

/** @param {DubbingCue} cue */
export async function mergeCue(cue) {
  return guardedEdit(async () => {
    try {
      const payload = await mutate(() => api.mergeCue(state.currentId, cue.id))
      if (state.detail) state.detail.cues = payload.data
      await refresh({ silent: true })
      return payload.data
    } catch (error) {
      fail(error)
      return null
    }
  })
}

/** @param {DubbingCue} cue */
export async function removeCue(cue) {
  await guardedEdit(async () => {
    try {
      const payload = await mutate(() => api.deleteCue(state.currentId, cue.id))
      if (state.detail) state.detail.cues = payload.data
      if (state.selectedCue === cue.id) state.selectedCue = ''
      state.selectedIds = state.selectedIds.filter((/** @type {string} */ id) => id !== cue.id)
      // 删除响应只回段落表：统计与"可撤销"都在详情里，得马上跟上，不能等下一轮轮询。
      void refresh({ silent: true })
      return payload.data
    } catch (error) {
      fail(error)
      return null
    }
  })
}

/**
 * 规范化并合并重叠/相邻裁剪区间，供时间轴展示、保存与预览跳过共用。
 * @param {DubbingCut[]} list
 * @param {number} [durationMs]
 * @returns {DubbingCut[]}
 */
export function normalizeCuts(list, durationMs = 0) {
  const cap = Number.isFinite(durationMs) && durationMs > 0 ? Math.round(durationMs) : 0
  /** @type {DubbingCut[]} */
  const clean = []
  for (const item of list || []) {
    if (!item || typeof item !== 'object') continue
    let start = Math.round(Number(item.start_ms))
    let end = Math.round(Number(item.end_ms))
    if (!Number.isFinite(start) || !Number.isFinite(end)) continue
    start = Math.max(0, start)
    if (cap > 0) {
      start = Math.min(cap, start)
      end = Math.min(cap, end)
    }
    if (start < end) clean.push({ start_ms: start, end_ms: end })
  }
  clean.sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms)
  /** @type {DubbingCut[]} */
  const merged = []
  for (const item of clean) {
    const prev = merged[merged.length - 1]
    if (prev && item.start_ms <= prev.end_ms) {
      prev.end_ms = Math.max(prev.end_ms, item.end_ms)
    } else {
      merged.push({ ...item })
    }
  }
  return merged
}

/**
 * 保存项目 options（音量增益、非破坏性裁剪区间等）。
 * @param {Record<string, any>} patch
 */
export async function updateOptions(patch) {
  if (!state.currentId) return null
  const run = async () => {
    try {
      state.detail = await mutate(() => api.saveOptions(state.currentId, patch))
      return state.detail
    } catch (error) {
      fail(error)
      return null
    }
  }
  return 'cuts' in patch ? guardedEdit(run) : run()
}

/**
 * 轨道音量：`dub_gain` / `original_gain` / `accompaniment_gain`，−60 dB 为静音。
 * @param {string} key
 * @param {number | string} value
 */
export async function saveTrackGain(key, value) {
  return updateOptions({ [key]: Number(value) })
}

/**
 * 保存非破坏性裁剪区间 `options.cuts`（自动排序合并，至少保留 100ms）。
 * @param {DubbingCut[]} nextCuts
 */
export async function saveCuts(nextCuts) {
  if (!state.currentId) return null
  const durationMs = Math.max(0, Number(project.value?.duration_ms) || 0)
  const clean = normalizeCuts(nextCuts, durationMs)
  const cutTotal = clean.reduce((sum, item) => sum + (item.end_ms - item.start_ms), 0)
  if (durationMs > 0 && durationMs - cutTotal < 100) {
    fail(new Error('至少需保留 0.1 秒内容，不能将全片裁空。'))
    return null
  }
  return updateOptions({ cuts: clean })
}

/**
 * 新增一个裁剪区间并合并保存。
 * @param {number} startMs
 * @param {number} endMs
 */
export async function addCut(startMs, endMs) {
  return saveCuts([...cuts.value, { start_ms: startMs, end_ms: endMs }])
}

/**
 * 移除指定索引的裁剪区间（恢复该段内容）。
 * @param {number} index
 */
export async function removeCutAt(index) {
  return saveCuts(cuts.value.filter((_, i) => i !== index))
}

/** 清空全部裁剪区间。 */
export async function clearCuts() {
  return saveCuts([])
}

/** 可撤销的步数与下一步撤的是什么。 */
export const undoInfo = computed(() => ({
  count: Number(state.detail?.undo?.count || 0),
  label: String(state.detail?.undo?.label || ''),
}))

/** 撤销最近一次可回退编辑（删段 / 裁剪区间 / 分割 / 合并 / 起止时间调整）。 */
export async function undoLast() {
  if (!state.currentId || !undoInfo.value.count) return null
  return guardedEdit(async () => {
    try {
      state.detail = await mutate(() => api.undo(state.currentId))
      // 撤销会改段落表与裁剪区间：选中项与多选都可能指向已经不存在的行。
      const list = /** @type {DubbingCue[]} */ (state.detail?.cues || [])
      const alive = new Set(list.map((cue) => cue.id))
      if (!alive.has(state.selectedCue)) state.selectedCue = ''
      state.selectedIds = state.selectedIds.filter((/** @type {string} */ id) => alive.has(id))
      say('已撤销。', { kind: 'success' })
      return state.detail
    } catch (error) {
      fail(error)
      return null
    }
  })
}
