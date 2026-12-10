// 全局状态——单一数据源：左栏选中、筛选、列表、详情、播放器都只有这一份，
// 各域只从这里读写，不留副本。
import { reactive } from 'vue'
import type {
  AsrStatusResponse,
  AudioCounts,
  AudioEngineBucket,
  AudioHistoryItem,
  AuditionJob,
  AvatarSource,
  EngineInfo,
  LexiconState,
  LlmModelItem,
  LlmProviderInfo,
  LogLine,
  MarksResponse,
  PlayerTrack,
  ProducerInfo,
  SpecResponse,
  SynthJob,
  SynthPinned,
  SynthRecording,
  SynthValues,
  TagCloudItem,
  TextGroup,
  TreeResponse,
  VocabPair,
  VoiceItem,
  VoiceSample,
} from '../types/api'

export interface TreeSelection {
  kind: 'all' | 'local' | 'platform' | 'design' | string
  root?: string
  category?: string
  name?: string
}

/** 列表筛选：五个固定格 + 按当前选中附加的 source / root / category / design。 */
export interface VoiceFilters {
  q: string
  gender: string
  age: string
  language: string
  tag: string
  [key: string]: string | number | undefined
}

export interface AvatarJobState {
  running: boolean
  done: number
  total: number
  failed: number
  name: string
  stopping: boolean
}

export interface AvatarMatchState {
  open: boolean
  total: number
  source: string
}

export interface AsrJobState {
  running: boolean
  done: number
  total: number
  failed: number
  stopping: boolean
}

export interface PlayerState {
  url: string
  label: string
  sub: string
  queue: PlayerTrack[]
  index: number
  /** 手动队列：放完当前这条不自动接下一段，上/下一段只由用户点。 */
  manual: boolean
  playing: boolean
  position: number
  duration: number
  error: string
}

export interface LlmState {
  providers: LlmProviderInfo[]
  key: string
  models: LlmModelItem[]
  modelsReason: string
  testing: boolean
}

export interface PickState {
  voiceId: string
  file: string
  mode: string
  rev: number
}

export interface ListenState {
  file: string
  running: boolean
  text: string
  model: string
  language: string
  languageCode: string
  languageWritten: boolean
  error: string
}

export interface AudioLibraryState {
  items: AudioHistoryItem[]
  counts: AudioCounts
  engines: AudioEngineBucket[]
  total: number
  unabsorbed: number
  hasMore: boolean
  loading: boolean
  error: string
  q: string
  source: string
  engine: string
  range: string
  absorbed: string
  selected: string[]
}

export interface SynthState {
  text: string
  voiceId: string
  engines: string[]
  values: SynthValues
  samples: VoiceSample[]
  recording: SynthRecording | null
  pinned: SynthPinned | null
}

export interface AuditionState {
  text: string
  values: SynthValues
  job: AuditionJob | null
  running: boolean
}

export interface LogsState {
  lines: LogLine[]
  cursor: number
  dropped: boolean
  connected: boolean
}

export interface LogStats {
  total: number
  warning: number
  error: number
}

export type NoticeKind = 'info' | 'success' | 'warn' | 'error' | string
export type PluginKind = 'tts' | 'llm' | 'asr' | string
export type AppView =
  | 'library'
  | 'audio'
  | 'synth'
  | 'engine'
  | 'logs'
  | 'settings'
  | 'producer'
  | string

export interface AppState {
  tree: TreeResponse
  voices: VoiceItem[]
  /** 生成页那个音色下拉用的（不带筛选） */
  allVoices: VoiceItem[]
  /** 当前筛选下剩哪些标签、各剩几条（范围刻意排除 tag，见 api.tags） */
  tagCloud: TagCloudItem[]
  /** 右侧抽屉里那个音色（带 samples） */
  detail: VoiceItem | null
  /** 左栏选中：{ kind: 'all' } | { kind: 'local', root, category } |
   *  { kind: 'platform', name, category }（平台音色按分类归档，同样能选到类）| { kind: 'design' } */
  selection: TreeSelection
  filters: VoiceFilters
  showHidden: boolean
  loading: boolean
  /** 上一次拉列表失败的理由（空 = 正常），列表空了要说得出为什么 */
  loadError: string
  notice: string
  /** 提示的档次（info / success / warn / error）与时间戳；时间戳给动画换 key。 */
  noticeKind: NoticeKind
  noticeAt: number
  /** 匹配头像的进度（toast 里显示，可停止）。 */
  avatarJob: AvatarJobState
  /** 头像来源清单（后端下发：具体站点，前端不写死）。取到一次就留着。 */
  avatarSources: AvatarSource[]
  /** 「匹配头像」的来源选择弹层：`total` 是这次要补的音色数。 */
  avatarMatch: AvatarMatchState
  /** 正在挑头像的那条音色（卡片右键与详情共用） */
  avatarPick: VoiceItem | null
  /** 连接时补逐字稿那一轮的进度（toast 里显示，可停止）。 */
  asrJob: AsrJobState
  /** 播放条状态，不属于任何一页：`<audio>` 实例与队列都在 playback.js。 */
  player: PlayerState
  /** 解析后的实际主题 'light' | 'dark'（applyTheme 会同步到 <html data-theme>） */
  theme: 'light' | 'dark' | string
  /** 用户选择：'light' | 'dark' | 'system'（设置页「外观」那一栏绑这个） */
  themeMode: 'light' | 'dark' | 'system' | string
  /** 已启用的引擎自描述（含掩码后的当前配置、通道、页面分区） */
  engines: EngineInfo[]
  /** 适配清单：发现到的全部引擎（含未启用）。 */
  engineCatalog: EngineInfo[]
  /** 「引擎清单」那一层开着没有。它是引擎页的一部分，不单独占一个视图。 */
  catalogOpen: boolean
  pluginKind: PluginKind
  engineKey: string
  engineSection: string
  llm: LlmState
  asr: AsrStatusResponse
  /** 「指定音色」请求：左侧音色卡点「指定」时把音色放进来，生产方取走后清空。 */
  assignVoice: VoiceItem | null
  assignMode: string
  railModeOverride: string
  assignTarget: string
  pick: PickState
  producers: ProducerInfo[]
  disabledProducers: string[]
  producer: {
    key: string
  }
  listen: ListenState
  view: AppView
  audio: AudioLibraryState
  spec: SpecResponse
  markGroups: MarksResponse
  synth: SynthState
  synthJobs: SynthJob[]
  synthRunning: boolean
  audition: AuditionState
  texts: TextGroup[]
  lexicon: LexiconState
  logs: LogsState
  logStats: LogStats
  logSources: string[]
}

export const store: AppState = reactive<AppState>({
  tree: {
    roots: [],
    engines: [],
    total: undefined,
    design: undefined,
    vocab: { genders: [], ages: [], languages: [], tones: [], timbres: [] },
  },
  voices: [],
  allVoices: [],
  tagCloud: [],
  detail: null,
  selection: { kind: 'all' },
  filters: { q: '', gender: '', age: '', language: '', tag: '' },
  showHidden: true,
  loading: false,
  loadError: '',
  notice: '',
  noticeKind: 'info',
  noticeAt: 0,
  avatarJob: {
    running: false,
    done: 0,
    total: 0,
    failed: 0,
    name: '',
    stopping: false,
  },
  avatarSources: [],
  avatarMatch: { open: false, total: 0, source: '' },
  avatarPick: null,
  asrJob: {
    running: false,
    done: 0,
    total: 0,
    failed: 0,
    stopping: false,
  },
  player: {
    url: '',
    label: '',
    sub: '',
    queue: [],
    index: 0,
    manual: false,
    playing: false,
    position: 0,
    duration: 0,
    error: '',
  },
  theme: 'light',
  themeMode: 'system',
  engines: [],
  engineCatalog: [],
  catalogOpen: false,
  pluginKind: 'tts',
  engineKey: '',
  engineSection: 'settings',
  llm: {
    providers: [],
    key: '',
    models: [],
    modelsReason: '',
    testing: false,
  },
  asr: {
    engines: [],
    current: '',
    auto: true,
    ready: false,
    note: '',
    options: {
      auto_transcript: true,
      writeback: true,
      transcribe_recordings: true,
      language_writeback: true,
    },
  },
  assignVoice: null,
  assignMode: 'assign',
  railModeOverride: '',
  assignTarget: '角色',
  pick: {
    voiceId: '',
    file: '',
    mode: '',
    rev: 0,
  },
  producers: [],
  disabledProducers: [],
  producer: {
    key: '',
  },
  listen: {
    file: '',
    running: false,
    text: '',
    model: '',
    language: '',
    languageCode: '',
    languageWritten: false,
    error: '',
  },
  view: 'library',
  audio: {
    items: [],
    counts: { all: 0, record: 0, loopback: 0, engine: 0 },
    engines: [],
    total: 0,
    unabsorbed: 0,
    hasMore: false,
    loading: false,
    error: '',
    q: '',
    source: 'all',
    engine: '',
    range: 'all',
    absorbed: '',
    selected: [],
  },
  spec: {
    groups: [],
    fields: [],
  },
  markGroups: {
    common: [],
    engines: [],
    participants: [],
  },
  synth: {
    text: '',
    voiceId: '',
    engines: [],
    values: {},
    samples: [],
    recording: null,
    pinned: null,
  },
  synthJobs: [],
  synthRunning: false,
  audition: {
    text: '',
    values: {},
    job: null,
    running: false,
  },
  texts: [],
  lexicon: {
    emotions: {
      defaults: [],
      hidden: [],
      renamed: {},
      custom: [],
      effective: [],
      groups: [],
      default_groups: [],
    },
    instructions: {
      defaults: [],
      hidden: [],
      renamed: {},
      custom: [],
      effective: [],
    },
  },
  logs: {
    lines: [],
    cursor: 0,
    dropped: false,
    connected: false,
  },
  logStats: { total: 0, warning: 0, error: 0 },
  logSources: [],
})

/** 性别 / 年龄感 / 语言的候选词表——由后端给（`/api/v1/tree` 的 `vocab`），前端不写第二份。 */
export const vocab = {
  get genders(): VocabPair[] {
    return store.tree.vocab?.genders || []
  },
  get ages(): VocabPair[] {
    return store.tree.vocab?.ages || []
  },
  get languages(): VocabPair[] {
    return store.tree.vocab?.languages || []
  },
  /** 角色卡的两组固定标签：语调（怎么念）/ 音色（声音质地）。 */
  get tones(): VocabPair[] {
    return store.tree.vocab?.tones || []
  },
  get timbres(): VocabPair[] {
    return store.tree.vocab?.timbres || []
  },
}

/** 值 → 显示名。词表里没有的值**原样显示**（旧数据/手改过的值不该变成空白）。 */
export function labelOf(pairs: readonly VocabPair[], value: string): string {
  if (!value) return ''
  const found = pairs.find((pair) => pair[0] === value)
  return found ? found[1] : value
}
