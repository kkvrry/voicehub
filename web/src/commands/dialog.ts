// 顶栏命令的通用弹层状态：命令只声明说明与字段，这里负责取当前显示列表快照、
// 校验并执行。壳只挂一枚 CommandDialog，读这一份状态——不认识任何具体命令。
import { reactive } from 'vue'
import { say, visibleVoices } from '../store'
import type { VoiceItem } from '../types/api'

export interface CommandFieldOption {
  value: string
  label: string
  title?: string
  hint?: string
}

export interface CommandField {
  key: string
  label: string
  widget?: 'text' | 'select' | 'chips'
  required?: boolean
  placeholder?: string
  defaultValue?: string
  maxlength?: number
  options?: CommandFieldOption[]
}

export interface CommandDefinition {
  id: string
  label: string
  hint: string
  keywords: string[]
  targets?: () => VoiceItem[]
  guard?: (targets: VoiceItem[]) => string
  prepare?: (targets: VoiceItem[]) => unknown
  fields?: CommandField[] | ((targets: VoiceItem[]) => CommandField[])
  note?: string | ((targets: VoiceItem[]) => string)
  confirmLabel?: string
  danger?: boolean
  validate?: (values: Record<string, string>, targets: VoiceItem[]) => string
  submit?: (targets: VoiceItem[], values: Record<string, string>) => unknown
}

export interface CommandDialogState {
  open: boolean
  title: string
  note: string
  fields: CommandField[]
  values: Record<string, string>
  confirmLabel: string
  danger: boolean
  error: string
}

export const commandDialog = reactive<CommandDialogState>({
  open: false,
  title: '',
  note: '',
  fields: [],
  values: {},
  confirmLabel: '确定',
  danger: false,
  error: '',
})

let pendingTargets: VoiceItem[] = []
let pendingSubmit: ((targets: VoiceItem[], values: Record<string, string>) => unknown) | null = null
let pendingValidate: ((values: Record<string, string>, targets: VoiceItem[]) => string) | null = null

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

export async function openCommand(command: CommandDefinition): Promise<void> {
  const targets = typeof command.targets === 'function' ? command.targets() : visibleVoices()
  const guard =
    (typeof command.guard === 'function' ? command.guard(targets) : '') ||
    (targets.length ? '' : '当前列表没有音色。')
  if (guard) {
    say(guard, { kind: 'warn' })
    return
  }
  if (typeof command.prepare === 'function') {
    try {
      await command.prepare(targets)
    } catch (error) {
      say(errorText(error), { kind: 'error' })
      return
    }
  }
  const fields = typeof command.fields === 'function' ? command.fields(targets) : command.fields || []
  const values: Record<string, string> = {}
  for (const field of fields) values[field.key] = field.defaultValue ?? ''
  commandDialog.title = command.label
  commandDialog.note = typeof command.note === 'function' ? command.note(targets) : command.note || ''
  commandDialog.fields = fields
  commandDialog.values = values
  commandDialog.confirmLabel = command.confirmLabel || '确定'
  commandDialog.danger = Boolean(command.danger)
  commandDialog.error = ''
  commandDialog.open = true
  pendingTargets = targets
  pendingSubmit = command.submit || null
  pendingValidate = command.validate || null
}

export function closeCommandDialog(): void {
  commandDialog.open = false
  commandDialog.error = ''
  commandDialog.fields = []
  commandDialog.values = {}
  pendingTargets = []
  pendingSubmit = null
  pendingValidate = null
}

export async function submitCommandDialog(): Promise<void> {
  if (!commandDialog.open) return
  for (const field of commandDialog.fields) {
    const raw = String(commandDialog.values[field.key] ?? '').trim()
    if (field.required && !raw) {
      commandDialog.error =
        field.widget === 'select' || field.widget === 'chips'
          ? `请选择${field.label}。`
          : `请填写${field.label}。`
      return
    }
  }
  const values = { ...commandDialog.values }
  if (pendingValidate) {
    const message = pendingValidate(values, pendingTargets)
    if (message) {
      commandDialog.error = message
      return
    }
  }
  const targets = pendingTargets
  const submit = pendingSubmit
  closeCommandDialog()
  if (!submit) return
  try {
    await submit(targets, values)
  } catch (error) {
    say(errorText(error), { kind: 'error' })
  }
}
