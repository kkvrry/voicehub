// @ts-check
// 用户词表：设置页「词表」那一栏的状态（情绪候选 + 引导指令预设）。
//
// 生效值在后端算（仓库默认 + 数据目录里的用户差别）：这里只存与转发。引导指令
// 的预设**不在前端按引擎合并**——曾有三处各合各的（生成页、试听、行参数弹框），
// 现在后端一次算清，各处读同一份 `instructions.effective`。
// 情绪候选同理：全站 UI 统一通过 `emotionGroups()` 读取后端算好的分组词表
// `store.lexicon.emotions.groups`，不混入引擎 `value_choices.emotion`。
import { ref } from 'vue'
import { api } from '../api'
import { store } from './state'

/** 取过没有：空的一份也是有效配置（用户可以把两节都删空），不能用"空不空"判断。
 *  用 ref 保持响应式，确保各页 computed 在加载完成或保存后立刻切换，无脏缓存。 */
const lexiconLoaded = ref(false)
/** 并发去重：同一时刻多处挂载调用 ensureLexicon 只发一次请求。
 * @type {Promise<void> | null} */
let inflight = null

/** 词表是否已从后端加载或保存过。 */
export function isLexiconLoaded() {
  return lexiconLoaded.value
}

/** 用到时才取（不是每个页面都要词表）。 */
export async function ensureLexicon() {
  if (lexiconLoaded.value) return
  if (!inflight) {
    inflight = loadLexicon().finally(() => {
      inflight = null
    })
  }
  await inflight
}

export async function loadLexicon() {
  store.lexicon = await api.vocab()
  lexiconLoaded.value = true
}

/**
 * 整节保存后后端回整份新状态，立即生效；同时刷新已加载 spec 中的 emotion 候选，
 * 避免任何仍读 spec 的回落路径留存旧词表。
 * @param {any} patch
 */
export async function saveLexicon(patch) {
  store.lexicon = await api.saveVocab(patch)
  lexiconLoaded.value = true
  const emotionField = store.spec.fields.find((field) => field.key === 'emotion')
  if (emotionField) {
    const words = store.lexicon.emotions?.effective || []
    emotionField.options = [
      ['', '不指定'],
      ...words.map(
        /** @param {string} word @returns {[string, string]} */
        (word) => [word, word]
      ),
    ]
  }
}

/**
 * 全站 UI 唯一情绪分组数据源（生成页、生成样例、样例行、历史入库、有声书共用）。
 *
 * - 词表已加载后只认 `store.lexicon.emotions.groups`（即使被用户全隐藏为空也不回落旧表）；
 * - 词表尚未加载时，若 `store.lexicon.emotions.groups` 已有数据直接用，否则回落到
 *   `store.spec.fields` 中 `emotion.options`（剔除空值「不指定」）。
 *
 * @returns {import('../types/api').EmotionGroup[]}
 */
export function emotionGroups() {
  const groups = (store.lexicon.emotions?.groups || []).filter(
    (group) => Array.isArray(group?.words) && group.words.length > 0
  )
  if (lexiconLoaded.value || groups.length) return groups
  const specField = store.spec.fields.find((field) => field.key === 'emotion')
  const fallbackWords = (specField?.options || [])
    .map((pair) => String(pair?.[0] || '').trim())
    .filter(Boolean)
  return fallbackWords.length ? [{ label: '情绪', words: fallbackWords }] : []
}

/** 引导指令预设的生效值：生成页、试听、行参数弹框共用。 */
export function instructionPresets() {
  return store.lexicon.instructions?.effective || []
}
