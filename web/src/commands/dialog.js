// @ts-check
// 顶栏命令的通用弹层状态：命令只声明说明与字段，这里负责取当前显示列表快照、
// 校验并执行。壳只挂一枚 CommandDialog，读这一份状态——不认识任何具体命令。
import { reactive } from 'vue'
import { say, visibleVoices } from '../store'

export const commandDialog = reactive({
  open: false,
  title: '',
  note: '',
  /** @type {any[]} */
  fields: [],
  /** @type {Record<string, string>} */
  values: {},
  confirmLabel: '确定',
  danger: false,
  error: '',
})

/** @type {any[]} */
let pendingTargets = []
/** @type {((targets: any[], values: Record<string, string>) => unknown) | null} */
let pendingSubmit = null
/** @type {((values: Record<string, string>, targets: any[]) => string) | null} */
let pendingValidate = null

/** @param {unknown} error */
function errorText(error) {
  return error instanceof Error ? error.message : String(error)
}

/** @param {any} command */
export async function openCommand(command) {
  const targets = typeof command.targets === 'function' ? command.targets() : visibleVoices()
  const guard = (typeof command.guard === 'function' ? command.guard(targets) : '') ||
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
  /** @type {Record<string, string>} */
  const values = {}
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

export function closeCommandDialog() {
  commandDialog.open = false
  commandDialog.error = ''
  commandDialog.fields = []
  commandDialog.values = {}
  pendingTargets = []
  pendingSubmit = null
  pendingValidate = null
}

export async function submitCommandDialog() {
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
