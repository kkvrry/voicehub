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
import { store, vocab } from './state'
import {
  buildInstructionGroups,
  buildTaxonomyHints,
  buildTaxonomySections,
  resolveEmotionHints,
  resolveEmotionSynonyms,
  suggestEmotions as suggestEmotionsPure,
  suggestTags as suggestTagsPure,
} from '../utils/lexiconSuggest'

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

/**
 * 引导指令预设的分组数据源：生成页、生成样例弹窗、行参数弹框共用。
 * 旧后端未下发 `groups` 时安全降级为单组平铺（`label: ''`）。
 *
 * @returns {import('../types/api').InstructionGroup[]}
 */
export function instructionGroups() {
  return buildInstructionGroups(store.lexicon.instructions)
}

/** 情绪听感微提示（重命名后的词继承原词微提示；旧后端/未加载时安全回落为空对象）。 */
export function emotionHints() {
  return resolveEmotionHints(store.lexicon.emotions?.hints, store.lexicon.emotions?.renamed)
}

/** 情绪同义词映射（仅用于输入联想，不铺按钮墙；已隐藏词自动剔除，重命名词同步对齐）。 */
export function emotionSynonyms() {
  return resolveEmotionSynonyms(store.lexicon.emotions?.synonyms, {
    hidden: store.lexicon.emotions?.hidden,
    renamed: store.lexicon.emotions?.renamed,
  })
}

/**
 * 角色卡声音特征分栏（感性 / 音色 / 语态）。
 * 未加载词表或旧后端未提供 `taxonomy` 时，安全回落至 `/api/v1/tree` 的 `vocab.tones` / `vocab.timbres`。
 *
 * @param {{ tones?: import('../types/api').VocabPair[], timbres?: import('../types/api').VocabPair[] }} [fallbackVocab]
 */
export function taxonomySections(fallbackVocab = { tones: vocab.tones, timbres: vocab.timbres }) {
  return buildTaxonomySections(store.lexicon.taxonomy, fallbackVocab)
}

/** 声音特征微提示（合并 `taxonomy.hints` 与感性原型的听感说明 + 推荐声学特征）。 */
export function taxonomyHints() {
  return buildTaxonomyHints(store.lexicon.taxonomy)
}

/** 声音特征同义词映射（仅用于输入联想，不铺按钮墙）。 */
export function taxonomySynonyms() {
  const raw = store.lexicon.taxonomy?.synonyms
  return raw && typeof raw === 'object' ? raw : {}
}

/**
 * 基于当前生效情绪词表执行输入联想。
 *
 * @param {string} query
 * @param {number} [limit]
 */
export function suggestEmotions(query, limit = 5) {
  return suggestEmotionsPure(query, {
    groups: emotionGroups(),
    synonyms: emotionSynonyms(),
    hints: emotionHints(),
    limit,
  })
}

/**
 * 基于当前声音特征分栏执行标签输入联想。
 *
 * @param {string} query
 * @param {{ exclude?: Iterable<string>, limit?: number }} [options]
 */
export function suggestTags(query, options = {}) {
  return suggestTagsPure(query, {
    sections: taxonomySections(),
    synonyms: taxonomySynonyms(),
    hints: taxonomyHints(),
    exclude: options.exclude,
    limit: options.limit,
  })
}
