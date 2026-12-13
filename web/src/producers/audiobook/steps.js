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

/**
 * 自动执行按钮文案：按运行状态与项目进度决定，前端不自算步骤判据。
 *
 * @param {{ autoRunning?: boolean, detail?: any }} ctx
 */
export function autoButtonLabel({ autoRunning = false, detail = null } = {}) {
  if (autoRunning) return '停止'
  const steps = Array.isArray(detail?.steps)
    ? detail.steps.filter(/** @param {any} s */ (s) => !s?.hidden)
    : []
  const hasProgress = steps.some(
    /** @param {any} s */ (s) =>
      s?.running || s?.state === 'done' || s?.state === 'partial' || s?.state === 'outdated'
  )
  const hasAutoHistory = Boolean(detail?.auto_job && detail.auto_job.state !== 'done')
  return hasProgress || hasAutoHistory ? '继续' : '执行'
}

/**
 * 推导方针弹窗默认的「是否区分对白」：已显式保存的方针优先，否则跟随后端按前序步骤算出的 needs.dialogue。
 *
 * @param {any} plan
 * @returns {'yes' | 'no'}
 */
export function defaultDialogueChoice(plan) {
  const explicit = plan?.policy?.dialogue
  const want = typeof explicit === 'boolean' ? explicit : Boolean(plan?.needs?.dialogue)
  return want ? 'yes' : 'no'
}
