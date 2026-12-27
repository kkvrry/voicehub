export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  audio_url: string
  created: number
  error?: boolean
  audio_error?: string
  notes?: string[]
}

export interface Session {
  id: string
  created: number
  messages: ChatMessage[]
}

export interface Character {
  id: string
  name: string
  intro: string
  persona: string
  voice_id: string
  voice_name: string
  voice_engine: string
  voice_engines: string[]
  voice_cover: string
  voice_local: boolean
  voice_sample_mode: 'emotion' | 'fixed'
  voice_sample_file: string
  background: string
  portrait: string
  portrait_x: number
  portrait_y: number
  portrait_scale: number
  sessions: Session[]
  active_session: string
}

export interface LlmProvider {
  key: string
  label: string
  ready?: boolean
  note?: string
}

export interface LlmModel {
  id: string
  label?: string
}

export interface VoiceSample {
  file: string
  emotion?: string
  is_main?: boolean
  duration?: number
  audio_url?: string
}

export interface EngineChoice {
  key: string
  label: string
  kind?: string
  available: boolean
  note?: string
}

export interface VoiceItem {
  id: string
  name?: string
  shown_name?: string
  description?: string
  engines?: string[]
  cover_url?: string
  is_local?: boolean
  category?: string
  source?: string
  favorite?: boolean
}
