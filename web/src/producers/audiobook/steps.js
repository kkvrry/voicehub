// @ts-check
// 步骤卡的摆位：状态词、说明与能否点击全部来自后端（detail.steps）。
// 这里只决定卡片上放哪句话，不重算任何判据——判据散到前端就会和按钮对不上。

/**
 * @param {any} step
 * @param {{ label?: string, icon?: any }} [meta]
 */
export function stepCard(step, meta = {}) {
  const running = Boolean(step?.running)
  const blocked = step?.runnable === false
  const detail = String(step?.detail || '')
  return {
    label: String(meta.label || step?.label || ''),
    status: running ? '进行中' : String(step?.text || ''),
    detail: detail || String(step?.note || ''),
    blocked,
    // 不能点时说清缺什么；能点时说这一步现在什么状况。
    tooltip: blocked ? String(step?.reason || '') : detail || String(step?.note || ''),
  }
}
