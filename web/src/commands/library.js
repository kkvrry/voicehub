// @ts-check
// 音色库管理命令：全部作用于触发那一刻「当前显示的列表」——与服务端筛选和
// 「显示已隐藏」同一口径（visibleVoices 快照）。若目标为空或条件不成立，命令
// 自己返回一句原因；需要输入的命令只声明字段，弹层由 CommandDialog 统一渲染。
// 新增命令只在本数组加一条声明，不改壳、不碰后端。
import { api } from '../api'
import { actions, say, store } from '../store'
import { avatarTargets, ensureAvatarSources, generateAvatars } from '../store/avatar'

/** @param {unknown} error */
function errorText(error) {
  return error instanceof Error ? error.message : String(error)
}

/** 批量写完只刷新一次：列表、标签云、左栏树与当前详情一起对齐。 */
async function reloadList() {
  try {
    await actions.refresh()
  } catch (error) {
    say(`刷新列表失败：${errorText(error)}`, { kind: 'error' })
  }
}

/**
 * 对一批音色限并发执行，逐条吞掉异常并汇总；每条返回 `'skip'` 表示未改动。
 * 进度走 busy toast，结束后由命令自己用一句结果替换。
 *
 * @param {any[]} targets
 * @param {number} concurrency
 * @param {string} verb
 * @param {(voice: any) => Promise<'changed' | 'skip'>} worker
 */
async function applyBatch(targets, concurrency, verb, worker) {
  const total = targets.length
  let next = 0
  let finished = 0
  let changed = 0
  let skipped = 0
  let failed = 0
  let firstError = ''
  const runner = async () => {
    for (;;) {
      const index = next
      next += 1
      if (index >= total) return
      try {
        const result = await worker(targets[index])
        if (result === 'skip') skipped += 1
        else changed += 1
      } catch (error) {
        failed += 1
        if (!firstError) firstError = errorText(error)
      }
      finished += 1
      if (total > 1) say(`正在${verb} ${finished}/${total}…`, { kind: 'busy', log: false })
    }
  }
  const width = Math.min(Math.max(1, concurrency), total)
  await Promise.all(Array.from({ length: width }, () => runner()))
  return { total, changed, skipped, failed, firstError }
}

/**
 * 结果怎么说：改了才说「已完成」，全部失败按错误报；有成功也有失败降为警告。
 *
 * @param {string[]} parts
 * @param {{ changed: number, failed: number }} result
 */
function finish(parts, result) {
  const kind = result.failed ? (result.changed ? 'warn' : 'error') : result.changed ? 'success' : 'info'
  say(`${parts.join('；')}。`, { kind })
}

/**
 * @param {any[]} targets
 * @returns {{ value: string, label: string }[]}
 */
function tagOptions(targets) {
  const counts = new Map()
  for (const voice of targets) {
    for (const tag of Array.isArray(voice.tags) ? voice.tags : []) {
      const value = String(tag || '').trim()
      if (!value) continue
      counts.set(value, (counts.get(value) || 0) + 1)
    }
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0]), 'zh'))
    .map(([tag, count]) => ({ value: tag, label: `${tag}（${count}）` }))
}

/** @param {any[]} targets */
function hasTags(targets) {
  return targets.some((voice) => (Array.isArray(voice.tags) ? voice.tags : []).length > 0)
}

/** @param {any[]} targets */
function noTagsGuard(targets) {
  if (!targets.length) return '当前列表没有音色。'
  return hasTags(targets) ? '' : '当前列表的音色没有标签。'
}

export const libraryCommands = [
  {
    id: 'avatar',
    label: '匹配头像',
    hint: '为当前列表缺头像的音色补图',
    keywords: ['avatar', '头像', '配图', '匹配'],
    targets: avatarTargets,
    guard: (/** @type {any[]} */ targets) => {
      if (store.avatarJob.running) return '头像匹配正在进行。'
      return targets.length ? '' : '当前列表里的音色都已有头像。'
    },
    prepare: () => ensureAvatarSources(),
    fields: () => [
      {
        key: 'source',
        label: '搜索来源',
        widget: 'chips',
        required: true,
        options: store.avatarSources.map((item) => ({
          value: item.key,
          label: item.label,
          title: item.hint || item.label,
          hint: item.hint || '',
        })),
      },
    ],
    note: (/** @type {any[]} */ targets) =>
      `当前列表缺头像的 ${targets.length} 个音色，已有图的不覆盖；预计约 ${Math.max(
        1,
        Math.round((targets.length * 3) / 60)
      )} 分钟，可在提示里停止。`,
    confirmLabel: '开始匹配',
    submit: async (/** @type {any[]} */ targets, /** @type {Record<string, string>} */ values) => {
      await generateAvatars(targets, String(values.source || '').trim())
    },
  },
  {
    id: 'remove',
    label: '批量移除音色',
    hint: '移除当前列表的音色（本地文件进回收站）',
    keywords: ['delete', 'remove', 'trash', '删除', '移除', '批量删除', '清理'],
    note: (/** @type {any[]} */ targets) =>
      `将移除当前列表的 ${targets.length} 个音色。本地音色的文件移入回收站（可还原），平台音色只删除库中记录。`,
    confirmLabel: '移除',
    danger: true,
    submit: async (/** @type {any[]} */ targets) => {
      let trashed = 0
      const result = await applyBatch(targets, 2, '移除', async (voice) => {
        const removed = await api.deleteVoice(voice.id)
        trashed += Array.isArray(removed.trashed) ? removed.trashed.length : 0
        if (store.detail && store.detail.id === voice.id) store.detail = null
        return 'changed'
      })
      if (result.changed) await reloadList()
      const parts = [
        result.changed ? `已移除 ${result.changed} 个音色` : '没有移除音色',
      ]
      if (trashed) parts.push(`${trashed} 项移入回收站`)
      if (result.failed) parts.push(`失败 ${result.failed} 个（${result.firstError}）`)
      finish(parts, result)
    },
  },
  {
    id: 'add-tag',
    label: '批量加标签',
    hint: '给当前列表的音色加上一个标签',
    keywords: ['tag', 'label', 'add', '标签', '加标签', '批量标签'],
    fields: [
      {
        key: 'tag',
        label: '标签',
        widget: 'text',
        required: true,
        placeholder: '输入标签名',
        maxlength: 20,
      },
    ],
    note: (/** @type {any[]} */ targets) =>
      `将给当前列表的 ${targets.length} 个音色加上指定标签，已有该标签的跳过。`,
    confirmLabel: '添加',
    submit: async (/** @type {any[]} */ targets, /** @type {Record<string, string>} */ values) => {
      const tag = String(values.tag || '').trim()
      const result = await applyBatch(targets, 4, '写入标签', async (voice) => {
        const tags = Array.isArray(voice.tags) ? voice.tags : []
        if (tags.includes(tag)) return 'skip'
        await api.updateVoice(voice.id, { tags: [...tags, tag] })
        return 'changed'
      })
      if (result.changed) await reloadList()
      const parts = []
      if (result.changed) {
        parts.push(`已为 ${result.changed} 个音色加上标签「${tag}」`)
        if (result.skipped) parts.push(`${result.skipped} 个已有该标签跳过`)
      } else if (result.skipped) {
        parts.push(`当前列表的音色都已带标签「${tag}」`)
      } else {
        parts.push(`没有音色加上标签「${tag}」`)
      }
      if (result.failed) parts.push(`失败 ${result.failed} 个（${result.firstError}）`)
      finish(parts, result)
    },
  },
  {
    id: 'remove-tag',
    label: '批量移除标签',
    hint: '从当前列表的音色中去掉一个标签',
    keywords: ['tag', 'label', 'remove', '标签', '删标签', '移除标签', '批量标签'],
    guard: noTagsGuard,
    fields: (/** @type {any[]} */ targets) => [
      {
        key: 'tag',
        label: '标签',
        widget: 'select',
        required: true,
        placeholder: '选择要移除的标签',
        options: tagOptions(targets),
      },
    ],
    note: (/** @type {any[]} */ targets) =>
      `将从当前列表的 ${targets.length} 个音色中移除指定标签，不含该标签的跳过。`,
    confirmLabel: '移除标签',
    submit: async (/** @type {any[]} */ targets, /** @type {Record<string, string>} */ values) => {
      const tag = String(values.tag || '').trim()
      const result = await applyBatch(targets, 4, '移除标签', async (voice) => {
        const tags = Array.isArray(voice.tags) ? voice.tags : []
        if (!tags.includes(tag)) return 'skip'
        await api.updateVoice(voice.id, {
          tags: tags.filter(/** @param {any} item */ (item) => item !== tag),
        })
        return 'changed'
      })
      if (result.changed) await reloadList()
      const parts = [
        result.changed
          ? `已从 ${result.changed} 个音色移除标签「${tag}」`
          : `当前列表没有音色带有标签「${tag}」`,
      ]
      if (result.skipped) parts.push(`跳过 ${result.skipped} 个`)
      if (result.failed) parts.push(`失败 ${result.failed} 个（${result.firstError}）`)
      finish(parts, result)
    },
  },
  {
    id: 'replace-tag',
    label: '批量替换标签',
    hint: '把当前列表的一个标签换成另一个',
    keywords: ['tag', 'label', 'replace', '标签', '替换', '替换标签', '批量替换'],
    guard: noTagsGuard,
    fields: (/** @type {any[]} */ targets) => [
      {
        key: 'from',
        label: '原标签',
        widget: 'select',
        required: true,
        placeholder: '选择原标签',
        options: tagOptions(targets),
      },
      {
        key: 'to',
        label: '新标签',
        widget: 'text',
        required: true,
        placeholder: '输入新标签',
        maxlength: 20,
      },
    ],
    note: (/** @type {any[]} */ targets) =>
      `将把当前列表（${targets.length} 个音色）里的原标签全部改为新标签，重复标签只留一个；不含原标签的跳过。`,
    confirmLabel: '替换',
    validate: (/** @type {Record<string, string>} */ values) => {
      if (String(values.from || '').trim() === String(values.to || '').trim()) {
        return '新标签不能与原标签相同。'
      }
      return ''
    },
    submit: async (/** @type {any[]} */ targets, /** @type {Record<string, string>} */ values) => {
      const from = String(values.from || '').trim()
      const to = String(values.to || '').trim()
      const result = await applyBatch(targets, 4, '替换标签', async (voice) => {
        const tags = Array.isArray(voice.tags) ? voice.tags : []
        if (!tags.includes(from)) return 'skip'
        /** @type {string[]} */
        const next = []
        for (const tag of tags) {
          const value = tag === from ? to : tag
          if (!next.includes(value)) next.push(value)
        }
        await api.updateVoice(voice.id, { tags: next })
        return 'changed'
      })
      if (result.changed) await reloadList()
      const parts = [
        result.changed
          ? `已将 ${result.changed} 个音色的标签「${from}」替换为「${to}」`
          : `当前列表没有音色带有标签「${from}」`,
      ]
      if (result.skipped) parts.push(`跳过 ${result.skipped} 个`)
      if (result.failed) parts.push(`失败 ${result.failed} 个（${result.firstError}）`)
      finish(parts, result)
    },
  },
]
