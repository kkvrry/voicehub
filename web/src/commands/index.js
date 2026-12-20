// @ts-check
// 顶栏斜杠命令：在搜索框里输入 / 后按关键字匹配，回车执行。命令集中登记，
// 顶栏只负责输入、候选与执行，不认识具体业务。新增命令在任一命令模块里
// 调 registerCommands() 登记；带字段的命令只声明字段，弹层由 CommandDialog 统一渲染。
import { libraryCommands } from './library.js'
import { openCommand } from './dialog.js'

/** @typedef {{ id: string, label: string, hint: string, keywords: string[], run: () => void }} Command */

/** @type {any[]} */
const COMMANDS = []

/**
 * 注册一组命令：每条命令声明目标列表、字段、提示与提交动作，这里只补一个
 * 触发弹层的 `run`，壳拿到的形状与普通命令一致。
 * @param {any[]} list
 */
export function registerCommands(list) {
  for (const def of list) {
    COMMANDS.push({ ...def, run: () => void openCommand(def) })
  }
}

registerCommands(libraryCommands)

/**
 * @param {string} text / 后面的输入；空串返回全部。
 * @returns {Command[]}
 */
export function searchCommands(text) {
  const q = text.trim().toLowerCase()
  if (!q) return COMMANDS
  return COMMANDS.filter((cmd) =>
    [cmd.id, cmd.label, cmd.hint, ...cmd.keywords].some((word) =>
      word.toLowerCase().includes(q)
    )
  )
}
