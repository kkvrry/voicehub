export type DubbingRoleMode = 'tts' | 'rvc' | 'original'

export type DubbingCueState = 'empty' | 'ready' | 'stale' | 'failed' | 'running'

export type DubbingCueEffectiveStatus =
  | 'unsaved'
  | 'keep'
  | 'failed'
  | 'stale'
  | 'ready'
  | 'empty'

export interface DubbingCut {
  start_ms: number
  end_ms: number
}

export interface DubbingCue {
  id: string
  project_id?: string
  ordinal: number
  start_ms: number
  end_ms: number
  text: string
  role_id: string
  audio?: string
  audio_key?: string
  audio_version?: string | number
  audio_ok?: boolean
  state: DubbingCueState | string
  error?: string
  dub?: boolean
  updated_at?: string
}

export interface DubbingRole {
  id: string
  name: string
  mode: DubbingRoleMode | string
  engine: string
  engine_auto?: boolean
  voice_id: string
  voice_name: string
  sample_mode?: string
  sample_file?: string
  params?: Record<string, unknown>
}

export interface DubbingJob {
  id: string
  kind: string
  state: 'running' | 'done' | 'failed' | 'cancelled' | 'interrupted' | string
  done: number
  total: number
  message?: string
  failed?: number
}

export interface DubbingStep {
  key: string
  label: string
  note?: string
  state: 'done' | 'run' | 'wait' | 'off' | string
  summary: string
}

export interface DubbingStats {
  total: number
  dubbed: number
  keep: number
  voiced: number
  ready: number
  stale: number
  failed: number
  pending: number
  unvoiced: number
}

export interface DubbingUndoInfo {
  count: number
  label: string
}

export interface DubbingProjectOptions {
  original_gain?: number
  dub_gain?: number
  accompaniment_gain?: number
  cuts?: DubbingCut[]
  stems?: Record<string, unknown>
}

export interface DubbingProject {
  id: string
  name: string
  kind: 'video' | 'audio' | string
  duration_ms: number
  source_name?: string
  source_path?: string
  source_linked?: boolean
  stream_index?: number
  content_at?: string
  options?: DubbingProjectOptions
}

export interface DubbingDetail {
  object?: string
  project: DubbingProject
  roles: DubbingRole[]
  cues: DubbingCue[]
  stats?: DubbingStats
  job: DubbingJob | null
  steps: DubbingStep[]
  source_ok?: boolean
  source_linked?: boolean
  paths?: Record<string, any>
  separation?: {
    ready: boolean
    stale: boolean
    files?: Record<string, string>
    model?: string
    label?: string
    models?: Array<{ id: string; label: string; note?: string }>
    note?: string
  }
  export?: {
    ready: boolean
    blockers: number
    stats: Record<string, number>
  }
  asr?: {
    ready: boolean
    note: string
  }
  settings?: Record<string, any>
  undo?: DubbingUndoInfo
}

export type TimelineCommandKind = 'split' | 'merge' | 'delete' | 'set-in' | 'set-out'
