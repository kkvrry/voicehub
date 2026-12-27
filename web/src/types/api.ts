// 核心 /api/v1 响应 DTO 与全局状态共用结构类型。
// 只描述前后端契约与插件自描述形状，不绑定具体引擎或生产方插件 key。

export type JsonRecord = Record<string, unknown>

export interface ApiError extends Error {
  status?: number
}

export interface ApiListEnvelope<T> {
  object?: 'list'
  data?: T[]
}

export interface TextsEnvelope {
  object?: 'texts'
  groups?: TextGroup[]
}

export interface SettingsSchemaProperty {
  type?: string
  title?: string
  label?: string
  description?: string
  default?: unknown
  secret?: boolean
  enum?: unknown[]
  options?: unknown[]
  minimum?: number
  maximum?: number
  step?: number
  placeholder?: string
  multiline?: boolean
  widget?: string
  [key: string]: unknown
}

export interface SettingsSchema {
  type?: string
  title?: string
  description?: string
  required?: string[]
  properties?: Record<string, SettingsSchemaProperty>
  [key: string]: unknown
}

// ---- 系统、版本、监听与 SAPI ----

export interface HealthResponse {
  ok?: boolean
  status?: string
  version?: string
  [key: string]: unknown
}

export interface ReleaseLatest {
  tag: string
  version: string
  name: string
  published_at: string
  url: string
}

export interface ReleaseCurrent {
  version: string
  mode: 'source' | 'desktop'
  commit: string
  ahead: number
  dirty: boolean
  base_tag: string
}

export interface ReleaseCheck {
  current: ReleaseCurrent
  latest: ReleaseLatest | null
  update_available: boolean
  checked_at: string
  error: { code: string; message: string } | null
}

export type HttpsMode = 'auto' | 'on' | 'off'

export interface ServiceStatus {
  host?: string
  port?: number
  lan?: boolean
  config_lan?: boolean
  https?: HttpsMode | string
  scheme?: string
  token_set?: boolean
  autostart_supported?: boolean
  autostart_enabled?: boolean
  [key: string]: unknown
}

export interface ServicePatch {
  lan?: boolean
  https?: HttpsMode
  access_token?: string
  autostart?: boolean
}

export interface SapiStatus {
  supported?: boolean
  installed?: boolean
  is_default?: boolean
  can_install?: boolean
  voice_id?: string
  engine?: string
  endpoint?: string
  [key: string]: unknown
}

export interface SapiPatch {
  voice_id?: string
  is_default?: boolean
}

export interface SapiInstallBody {
  voice_id?: string
  set_default?: boolean
}

export interface CaptureStatus {
  available?: boolean
  reason?: string
  hotkey?: string
  hotkey_ok?: boolean | null
  hotkey_reason?: string
  recording?: boolean
  [key: string]: unknown
}

// ---- 目录、存储、扫描与向量模型 ----

export interface FoldersResponse {
  folders: string[]
  voices?: number
  samples?: number
  [key: string]: unknown
}

export interface OutputResponse {
  dir: string
  moved?: number
  [key: string]: unknown
}

export interface OutputPreviewResponse {
  needed?: boolean
  count?: number
  files?: number
  from?: string
  to?: string
  [key: string]: unknown
}

export interface StorageEntryDto {
  key: string
  label: string
  path: string
  value: string
  size: number
  files?: number
  note: string
  editable: boolean
  locked_by?: string
}

export interface CachePolicyDto {
  limit_mb: number
  keep_days: number
}

export interface StorageResponse {
  entries: StorageEntryDto[]
  cache?: Partial<CachePolicyDto>
  [key: string]: unknown
}

export interface ScanSummary {
  voices?: number
  samples?: number
  unchanged?: number
  [key: string]: unknown
}

export interface ScanJob {
  state: 'idle' | 'running' | 'done' | 'failed' | string
  phase?: string
  error?: string
  result?: ScanSummary
  [key: string]: unknown
}

export interface EmbeddingProviderInfo {
  key: string
  label: string
  description: string
  license: string
  dimension: number
  size: number
  path: string
  installed: boolean
  state: 'not_downloaded' | 'downloading' | 'ready' | 'error'
  progress: number
  note: string
}

// ---- 音色树、音色、样例与标签 ----

export type VocabPair = [string, string]

export interface TreeVocab {
  genders: VocabPair[]
  ages: VocabPair[]
  languages: VocabPair[]
  tones: VocabPair[]
  timbres: VocabPair[]
}

export interface TreeCategoryNode {
  name: string
  path?: string
  count?: number
  children?: TreeCategoryNode[]
  [key: string]: unknown
}

export interface TreeRootEngineRef {
  key: string
  label: string
  kind_label?: string
}

export interface TreeRootNode {
  path: string
  name?: string
  total: number
  count?: number
  exists?: boolean
  engine?: TreeRootEngineRef | null
  children: TreeCategoryNode[]
  [key: string]: unknown
}

export interface TreeEngineNode {
  key: string
  source: string
  label?: string
  name?: string
  total: number
  count?: number
  icon_url?: string
  kind_label?: string
  kind_note?: string
  enabled?: boolean
  installed?: boolean
  [key: string]: unknown
}

/** 左栏「设计音色」下面的平台分组：哪台生成的、有多少条。 */
export interface TreeDesignPlatform {
  source: string
  label: string
  count: number
}

export interface TreeResponse {
  roots: TreeRootNode[]
  engines: TreeEngineNode[]
  total?: number
  design?: number
  design_platforms?: TreeDesignPlatform[]
  vocab: TreeVocab
}

export interface VoiceSample {
  file: string
  path?: string
  audio_url?: string
  text?: string
  emotion?: string
  tags?: string[]
  is_main?: boolean
  duration?: number
  [key: string]: unknown
}

export interface VoiceEngineRef {
  key: string
  label?: string
  voice_id?: string
}

export interface VoiceItem {
  id: string
  name?: string
  shown_name?: string
  display?: string
  source: string
  category?: string
  root?: string
  description?: string
  gender?: string
  age?: string
  language?: string
  tone?: string
  timbre?: string
  tags?: string[]
  favorite?: boolean
  hidden?: boolean
  is_local?: boolean
  is_design?: boolean
  has_cover?: boolean
  cover_url?: string
  main_audio_url?: string
  sample_count: number
  samples: VoiceSample[]
  folder?: string
  engine?: VoiceEngineRef
  [key: string]: unknown
}

export interface TagCloudItem {
  tag: string
  count: number
}

export interface DeleteVoiceResponse {
  removed?: boolean
  trashed?: string[]
  [key: string]: unknown
}

// ---- 音频历史 ----

export interface AudioCounts {
  all: number
  record: number
  loopback: number
  engine: number
  [key: string]: number
}

export interface AudioEngineBucket {
  label: string
  count: number
}

export interface AudioHistoryItem {
  id: string
  source: 'record' | 'loopback' | 'engine' | string
  file?: string
  url?: string
  text?: string
  engine?: string
  voice_name?: string
  voice_id?: string
  duration: number
  created: number
  mtime?: number
  created_at?: number
  emotion: string
  absorbed?: unknown[]
  [key: string]: unknown
}

export interface AudioHistoryResponse {
  data: AudioHistoryItem[]
  counts: AudioCounts
  engines: AudioEngineBucket[]
  total: number
  unabsorbed: number
  has_more: boolean
}

export interface AbsorbAudioRequest {
  ids: string[]
  target: JsonRecord
}

export interface AbsorbAudioResponse {
  data?: Array<{ id?: string; name?: string; [key: string]: unknown }>
  [key: string]: unknown
}

export interface DeleteAudioResponse {
  removed: number
  [key: string]: unknown
}

// ---- 规范、语气词与合成 ----

export interface SpecGroup {
  key: string
  label: string
  description?: string
  [key: string]: unknown
}

export interface SpecField {
  key: string
  label?: string
  type: string
  widget?: string
  group?: string
  unit?: string
  min?: number
  max?: number
  step?: number
  default?: unknown
  description?: string
  options?: VocabPair[]
  [key: string]: unknown
}

export interface SpecResponse {
  groups: SpecGroup[]
  fields: SpecField[]
}

export interface MarkItem {
  name: string
  label?: string
  hint?: string
  missing?: string[]
  [key: string]: unknown
}

export interface MarkEngineGroup {
  key: string
  label: string
  any?: boolean
  note?: string
  marks: MarkItem[]
}

export interface MarkParticipant {
  key: string
  label: string
}

export interface MarksResponse {
  common: MarkItem[]
  engines: MarkEngineGroup[]
  participants: MarkParticipant[]
}

export interface SynthesizeResponse {
  audio_url: string
  format: string
  bytes: number
  cost_note: string
  saved_path?: string
  saved_rel?: string
  notes?: string[]
  [key: string]: unknown
}

export interface SynthValues {
  reference_audio?: string
  reference_text?: string
  emotion?: string
  format?: string
  instruction?: string
  seed?: number | string
  language?: string
  [key: string]: unknown
}

export interface SynthRecording {
  name: string
  path: string
  text: string
  audio_url: string
}

export interface SynthPinned {
  voiceId: string
  file: string
}

export interface SynthJob {
  key: string
  label: string
  state: 'running' | 'ok' | 'failed' | string
  detail: string
  audio_url: string
  cost_note: string
  saved_path?: string
  saved_rel?: string
  notes?: string[]
  stale: boolean
}

export interface AuditionJob {
  state: 'running' | 'ok' | 'failed' | string
  detail: string
  saved_rel: string
  notes: string[]
}

// ---- TTS 引擎插件 ----

export interface EngineMappingRow {
  source: string
  target?: string
  note?: string
  [key: string]: unknown
}

export interface EngineLanguagesInfo {
  supported_codes?: string[]
  dialect_codes?: string[]
  items?: Array<{ code: string; name: string }>
  dialects?: string[]
  note?: string
  hint?: string
  [key: string]: unknown
}

export interface EnginePageSection {
  key: string
  label: string
  note?: string
  meta?: { model?: string; [key: string]: unknown }
}

export interface EngineSynthesisSpec {
  requires?: string[]
  reference_formats?: string[]
  reference_duration?: number[]
  needs_transcript?: boolean
  formats?: string[]
  [key: string]: unknown
}

export interface EngineChannelInfo {
  mode?: string
  mode_label?: string
  mode_note?: string
  allowed_modes?: string[]
  default_mode?: string
  [key: string]: unknown
}

export interface EngineOutputInfo {
  dir?: string
  default?: string
  custom?: boolean
}

export interface EngineCapabilityNote {
  key: string
  label: string
  note: string
}

export interface EnginePullProgress {
  token?: string
  fetched?: number
  total?: number
  done?: boolean
  updated_at?: number
}

/** 拉取清单那一屏：哪些字段属于「拉取」（画在音色页）+ 进度。 */
export interface EnginePullInfo {
  fields?: string[]
  paging?: boolean
  key?: string
  progress?: EnginePullProgress
}

export interface EngineInfo {
  key: string
  label: string
  vendor?: string
  version?: string
  homepage?: string
  homepage_label?: string
  /** 一句话介绍：这一台拿什么换什么（插件声明）。 */
  intro?: string
  /** 活动标签（「限时免费」「每日免费 400 积分」）；空 = 不显示。 */
  promo?: string
  icon_url?: string
  enabled: boolean
  ready?: boolean
  available?: boolean
  needs_key?: boolean
  note?: string
  kind?: string
  kind_label?: string
  kind_note?: string
  values?: JsonRecord
  secrets_set?: string[]
  settings_schema?: SettingsSchema
  capabilities: Record<string, boolean | number | string | undefined>
  capability_notes?: EngineCapabilityNote[]
  page?: { sections?: EnginePageSection[] }
  mapping?: EngineMappingRow[]
  mapping_cautions?: string[]
  mapping_constants?: JsonRecord
  synthesis_spec?: EngineSynthesisSpec
  value_choices?: Record<string, unknown[]>
  marks?: MarkItem[]
  marks_passthrough?: boolean
  languages?: EngineLanguagesInfo
  channel?: EngineChannelInfo
  pull?: EnginePullInfo
  output?: EngineOutputInfo
  output_dir?: string
  [key: string]: unknown
}

export interface VoiceCountResponse {
  ok: boolean
  total: number | null
  note: string
  pull_key: string
  progress?: {
    token?: string
    fetched?: number
    total?: number
    done?: boolean
    updated_at?: number
  }
}

export interface RefreshEngineResponse {
  ok: boolean
  reason: string
  total?: number
  added?: number
  updated?: number
  cost_note?: string
  [key: string]: unknown
}

export interface ClearEngineVoicesResponse {
  removed: number
  [key: string]: unknown
}

export interface CloneVoiceOptions {
  file?: Blob
  [name: string]: unknown
}

export interface CloneVoiceResponse {
  id?: string
  voice_id?: string
  name: string
  [key: string]: unknown
}

export interface DesignPromptResponse {
  text: string
  [key: string]: unknown
}

// ---- 对话模型（LLM 插件） ----

export interface LlmAbility {
  key: string
  label: string
  note?: string
}

export interface LlmProviderInfo {
  key: string
  label: string
  vendor?: string
  version?: string
  homepage?: string
  icon_url?: string
  ready?: boolean
  needs_key?: boolean
  is_default?: boolean
  note?: string
  kind_note?: string
  values?: JsonRecord
  secrets_set?: string[]
  settings_schema?: SettingsSchema
  abilities?: LlmAbility[]
  [key: string]: unknown
}

export interface LlmModelItem {
  id: string
  label?: string
  name?: string
  context?: number
  context_length?: number
  abilities?: LlmAbility[]
  [key: string]: unknown
}

export interface LlmModelsResponse {
  ok?: boolean
  items?: LlmModelItem[]
  reason?: string
  [key: string]: unknown
}

export interface LlmTestResponse {
  ok: boolean
  latency_ms?: number
  note?: string
  message?: string
  [key: string]: unknown
}

export interface LlmDefaultResponse {
  key: string
  [key: string]: unknown
}

export interface LlmChatResponse {
  text?: string
  content?: string
  message?: unknown
  [key: string]: unknown
}

// ---- 日志 ----

export interface LogLine {
  seq: number
  at: string
  ts?: number | string
  time?: string
  level: string
  source?: string
  message: string
  [key: string]: unknown
}

export interface LogsResponse {
  lines: LogLine[]
  cursor: number
  dropped: boolean
}

// ---- 头像 ----

export interface AvatarSource {
  key: string
  label: string
  hint: string
}

export interface AvatarStatusResponse {
  ready?: boolean
  note?: string
  sources?: AvatarSource[]
}

export interface AvatarGenerateResponse {
  skipped?: boolean
  cover_url?: string
  [key: string]: unknown
}

export interface AvatarCandidate {
  token: string
  url?: string
  thumb_url?: string
  source?: string
  credit?: string
  [key: string]: unknown
}

export interface AvatarCandidatesResponse {
  candidates?: AvatarCandidate[]
  data?: AvatarCandidate[]
  [key: string]: unknown
}

// ---- 语音识别（ASR 插件） ----

export interface AsrOptions {
  auto_transcript: boolean
  auto_on_connect?: boolean
  writeback: boolean
  transcribe_recordings: boolean
  language_writeback: boolean
}

export interface AsrCapabilityReturn {
  key: string
  label: string
  note: string
  has: boolean
}

export interface AsrLanguageGroup {
  key: string
  label: string
  note: string
  items: { code: string; name: string }[]
}

export interface AsrEngineInfo {
  key: string
  label: string
  vendor: string
  version: string
  homepage: string
  kind: string
  kind_label: string
  kind_note: string
  icon_url: string
  ready: boolean
  note: string
  needs_key: boolean
  values: JsonRecord
  secrets_set: string[]
  settings_schema: SettingsSchema
  capabilities?: {
    languages?: string
    returns_language?: boolean
    returns_emotion?: boolean
    returns_events?: boolean
    timestamps?: boolean
  }
  returns?: AsrCapabilityReturn[]
  language_groups?: AsrLanguageGroup[]
  input?: { formats?: string[]; note?: string }
  streaming?: { supported?: boolean; note?: string }
  api_format?: { request: string; response: string }
}

export interface AsrStatusResponse {
  engines: AsrEngineInfo[]
  current: string
  auto: boolean
  ready: boolean
  note: string
  options: AsrOptions
}

export interface AsrFillStatus {
  running: boolean
  starting?: boolean
  done: number
  total: number
  failed: number
}

export interface AsrProbeResponse {
  ok: boolean
  message: string
  models?: string[]
  [key: string]: unknown
}

export interface TranscribeResponse {
  text: string
  model?: string
  language?: string
  language_code: string
  language_written?: boolean
  [key: string]: unknown
}

export interface RecordingUploadResponse {
  name: string
  path: string
  text?: string
  audio_url?: string
  [key: string]: unknown
}

// ---- 文案库、用户词表与读音替换 ----

export interface TextGroup {
  name: string
  lines: string[]
}

export interface EmotionGroup {
  label: string
  words: string[]
}

export interface TagOptionGroup {
  label: string
  options: VocabPair[]
}

export interface TagSection {
  key: string
  label: string
  groups: TagOptionGroup[]
}

export interface TaxonomyArchetype {
  name: string
  group?: string
  hint: string
  traits: string[]
}

export interface TaxonomyAxis {
  label: string
  words: string[]
}

export interface LexiconTaxonomy {
  archetypes: TaxonomyArchetype[]
  timbre_axes: TaxonomyAxis[]
  delivery_axes: TaxonomyAxis[]
  hints: Record<string, string>
  synonyms: Record<string, string[]>
}

export interface InstructionPreset {
  label: string
  text: string
  text_en?: string
  group?: string
}

export interface InstructionGroup {
  label: string
  items: InstructionPreset[]
}

export interface LexiconEmotions {
  defaults: string[]
  hidden: string[]
  renamed: Record<string, string>
  custom: string[]
  effective: string[]
  groups: EmotionGroup[]
  default_groups: EmotionGroup[]
  hints?: Record<string, string>
  synonyms?: Record<string, string>
}

export interface LexiconInstructions {
  defaults: InstructionPreset[]
  hidden: string[]
  renamed: Record<string, string>
  custom: InstructionPreset[]
  effective: InstructionPreset[]
  groups?: InstructionGroup[]
  default_groups?: InstructionGroup[]
}

export interface LexiconState {
  emotions: LexiconEmotions
  instructions: LexiconInstructions
  taxonomy?: LexiconTaxonomy
}

export interface PronunciationEntry {
  from?: string
  to?: string
  word?: string
  replace?: string
  enabled?: boolean
  [key: string]: unknown
}

export interface PronunciationsResponse {
  entries?: PronunciationEntry[]
  [key: string]: unknown
}

// ---- 生产方插件与播放器 ----

export interface ProducerStepInfo {
  key: string
  label?: string
  note?: string
  [key: string]: unknown
}

export interface ProducerAnalysisPreset {
  key: string
  label: string
  text: string
  note?: string
}

export interface ProducerValues {
  analysis_channel?: string
  analysis_model?: string
  analysis_scope?: string
  analysis_granularity?: string
  analysis_batch?: number
  analysis_concurrency?: number
  analysis_context?: string
  analysis_context_lines?: number
  analysis_prompt?: string
  analysis_preset?: string
  concurrency?: number
  qc_enabled?: boolean
  [key: string]: unknown
}

export interface ProducerInfo {
  key: string
  label: string
  description?: string
  version?: string
  homepage?: string
  icon_url?: string
  enabled?: boolean
  order?: number
  nav_section?: string
  voice_rail?: boolean
  rail_mode?: string
  steps?: ProducerStepInfo[]
  analysis_presets?: ProducerAnalysisPreset[]
  settings_schema?: SettingsSchema | null
  settings_group?: { key: string; label: string }
  values?: ProducerValues
  secrets_set?: string[]
  [key: string]: unknown
}

export interface PlayerTrack {
  url: string
  label: string
  sub: string
  voice: VoiceItem | null
  start?: number
  end?: number
}
