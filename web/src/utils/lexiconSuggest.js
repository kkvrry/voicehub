// @ts-check
// 词表分栏构造、微提示汇总与实时同义词联想（纯函数，无 Vue 依赖，便于单元测试与多组件复用）。
//
// 原则（docs/voice-taxonomy.md §2）：
// - 规范锚点负责界面展示；
// - 同义词绝不铺进按钮墙，仅用于输入框实时联想与搜索过滤；
// - 对旧后端（无 taxonomy / hints / synonyms）与未加载态安全降级，永不抛错。

/**
 * @typedef {import('../types/api').EmotionGroup} EmotionGroup
 * @typedef {import('../types/api').InstructionGroup} InstructionGroup
 * @typedef {import('../types/api').InstructionPreset} InstructionPreset
 * @typedef {import('../types/api').LexiconInstructions} LexiconInstructions
 * @typedef {import('../types/api').LexiconTaxonomy} LexiconTaxonomy
 * @typedef {import('../types/api').TagOptionGroup} TagOptionGroup
 * @typedef {import('../types/api').TagSection} TagSection
 * @typedef {import('../types/api').VocabPair} VocabPair
 */

/**
 * @typedef {Object} LexiconSuggestion
 * @property {string} word 推荐的规范词
 * @property {string} via 命中的同义词（规范词直配时为空串）
 * @property {'exact' | 'synonym' | 'prefix' | 'contains'} kind 命中类型
 * @property {string} hint 该规范词的听感微提示（可为空串）
 */

/** @typedef {Record<string, string | string[]>} SynonymMap */

/**
 * 将分组轴转成 `TagOptionGroup[]`，剔除空组与组内重复词。
 *
 * @param {Array<{ label?: string, words?: string[] }> | null | undefined} axes
 * @returns {TagOptionGroup[]}
 */
function axesToGroups(axes) {
  if (!Array.isArray(axes)) return []
  /** @type {TagOptionGroup[]} */
  const groups = []
  for (const axis of axes) {
    const label = String(axis?.label || '').trim()
    /** @type {Set<string>} */
    const seen = new Set()
    /** @type {VocabPair[]} */
    const options = []
    for (const raw of axis?.words || []) {
      const word = String(raw || '').trim()
      if (!word || seen.has(word)) continue
      seen.add(word)
      options.push([word, word])
    }
    if (options.length) groups.push({ label: label || '其他', options })
  }
  return groups
}

/**
 * 规范化 `[value, label]` 候选对，过滤空白项。
 *
 * @param {VocabPair[] | null | undefined} pairs
 * @returns {VocabPair[]}
 */
function cleanPairs(pairs) {
  if (!Array.isArray(pairs)) return []
  /** @type {VocabPair[]} */
  const out = []
  /** @type {Set<string>} */
  const seen = new Set()
  for (const pair of pairs) {
    const value = String(pair?.[0] ?? '').trim()
    const label = String(pair?.[1] ?? value).trim()
    if (!value || seen.has(value)) continue
    seen.add(value)
    out.push([value, label || value])
  }
  return out
}

/**
 * 将后端 `taxonomy` 转为角色卡分栏（感性 / 音色 / 语态）。
 * 若 `taxonomy` 未加载或为空（兼容旧后端），回落为 `vocab.tones` / `vocab.timbres` 单栏。
 *
 * @param {Partial<LexiconTaxonomy> | null | undefined} taxonomy
 * @param {{ tones?: VocabPair[], timbres?: VocabPair[] } | null | undefined} [fallbackVocab]
 * @returns {TagSection[]}
 */
export function buildTaxonomySections(taxonomy, fallbackVocab) {
  /** @type {TagSection[]} */
  const sections = []

  /** @type {Map<string, VocabPair[]>} */
  const archetypeGroupMap = new Map()
  /** @type {Set<string>} */
  const seenArchetypes = new Set()
  for (const item of taxonomy?.archetypes || []) {
    const name = String(item?.name || '').trim()
    if (!name || seenArchetypes.has(name)) continue
    seenArchetypes.add(name)
    const groupLabel = String(item?.group || '').trim() || '感性原型'
    let list = archetypeGroupMap.get(groupLabel)
    if (!list) {
      list = []
      archetypeGroupMap.set(groupLabel, list)
    }
    list.push([name, name])
  }
  if (archetypeGroupMap.size) {
    sections.push({
      key: 'archetypes',
      label: '感性',
      groups: [...archetypeGroupMap.entries()].map(([label, options]) => ({ label, options })),
    })
  }

  const timbreGroups = axesToGroups(taxonomy?.timbre_axes)
  if (timbreGroups.length) {
    sections.push({
      key: 'timbre',
      label: '音色',
      groups: timbreGroups,
    })
  }

  const deliveryGroups = axesToGroups(taxonomy?.delivery_axes)
  if (deliveryGroups.length) {
    sections.push({
      key: 'delivery',
      label: '语态',
      groups: deliveryGroups,
    })
  }

  if (sections.length) return sections

  // 安全降级：未加载词表或旧后端未提供 taxonomy 时，回落原语调 / 音色分组。
  const tones = cleanPairs(fallbackVocab?.tones)
  const timbres = cleanPairs(fallbackVocab?.timbres)
  /** @type {TagOptionGroup[]} */
  const fallbackGroups = []
  if (tones.length) fallbackGroups.push({ label: '语调', options: tones })
  if (timbres.length) fallbackGroups.push({ label: '音色', options: timbres })
  return fallbackGroups.length ? [{ key: 'default', label: '标签', groups: fallbackGroups }] : []
}

/**
 * 汇总声音特征听感微提示：合并 `taxonomy.hints` 与感性原型的 `hint` + 推荐声学特征 `traits`。
 *
 * @param {Partial<LexiconTaxonomy> | null | undefined} taxonomy
 * @returns {Record<string, string>}
 */
export function buildTaxonomyHints(taxonomy) {
  /** @type {Record<string, string>} */
  const map = {}
  const rawHints = taxonomy?.hints
  if (rawHints && typeof rawHints === 'object') {
    for (const [key, value] of Object.entries(rawHints)) {
      const k = String(key || '').trim()
      const v = String(value || '').trim()
      if (k && v) map[k] = v
    }
  }
  for (const item of taxonomy?.archetypes || []) {
    const name = String(item?.name || '').trim()
    if (!name) continue
    const baseHint = String(item?.hint || map[name] || '').trim()
    const traits = (item?.traits || [])
      .map((t) => String(t || '').trim())
      .filter((t) => Boolean(t) && t !== name)
    if (baseHint && traits.length) {
      map[name] = `${baseHint} · 倾向：${traits.join('、')}`
    } else if (baseHint) {
      map[name] = baseHint
    } else if (traits.length) {
      map[name] = `倾向：${traits.join('、')}`
    }
  }
  return map
}

/**
 * 按用户对情绪词表的隐藏与重命名，对齐情绪微提示（重命名后的词仍继承原词微提示）。
 *
 * @param {Record<string, string> | null | undefined} rawHints
 * @param {Record<string, string> | null | undefined} [renamed]
 * @returns {Record<string, string>}
 */
export function resolveEmotionHints(rawHints, renamed) {
  /** @type {Record<string, string>} */
  const out = {}
  if (!rawHints || typeof rawHints !== 'object') return out
  const renameMap = renamed && typeof renamed === 'object' ? renamed : {}
  for (const [key, value] of Object.entries(rawHints)) {
    const word = String(key || '').trim()
    const hint = String(value || '').trim()
    if (!word || !hint) continue
    out[word] = hint
    const alias = String(renameMap[word] || '').trim()
    if (alias) out[alias] = hint
  }
  return out
}

/**
 * 按用户对情绪词表的隐藏与重命名，对齐情绪同义词目标。
 *
 * @param {Record<string, string> | null | undefined} rawSynonyms
 * @param {{ hidden?: string[], renamed?: Record<string, string> } | null | undefined} [options]
 * @returns {Record<string, string>}
 */
export function resolveEmotionSynonyms(rawSynonyms, options) {
  /** @type {Record<string, string>} */
  const out = {}
  if (!rawSynonyms || typeof rawSynonyms !== 'object') return out
  const hiddenSet = new Set((options?.hidden || []).map((w) => String(w || '').trim()).filter(Boolean))
  const renameMap = options?.renamed && typeof options.renamed === 'object' ? options.renamed : {}
  for (const [syn, rawTarget] of Object.entries(rawSynonyms)) {
    const key = String(syn || '').trim()
    const baseTarget = String(rawTarget || '').trim()
    if (!key || !baseTarget || hiddenSet.has(baseTarget)) continue
    const target = String(renameMap[baseTarget] || baseTarget).trim()
    if (target) out[key] = target
  }
  return out
}

/**
 * 归一化同义词条目：既支持 `Record<string, string>`，也支持 `Record<string, string[]>`。
 *
 * @param {string | string[] | undefined} value
 * @returns {string[]}
 */
function normalizeTargets(value) {
  if (Array.isArray(value)) {
    return value.map((item) => String(item || '').trim()).filter(Boolean)
  }
  const single = String(value ?? '').trim()
  return single ? [single] : []
}

/**
 * 通用实时联想：按「规范词精确 → 同义词精确 → 规范词前缀 → 同义词前缀 → 规范词包含 → 同义词包含 → 输入含同义词」排序。
 * 同一规范词只出现一次，保留最高优先级命中原因。
 *
 * @param {string} query
 * @param {{
 *   canonical?: Iterable<string>,
 *   synonyms?: SynonymMap | null,
 *   hints?: Record<string, string> | null,
 *   exclude?: Iterable<string>,
 *   limit?: number,
 * }} [options]
 * @returns {LexiconSuggestion[]}
 */
export function suggestFromLexicon(query, options = {}) {
  const rawQuery = String(query ?? '').trim()
  if (!rawQuery) return []
  const needle = rawQuery.toLowerCase()
  const limit = Math.max(1, options.limit ?? 6)
  const hints = options.hints && typeof options.hints === 'object' ? options.hints : {}
  const excludeSet = new Set(Array.from(options.exclude || [], (w) => String(w || '').trim()))

  /** @type {string[]} */
  const canonicalList = []
  /** @type {Set<string>} */
  const seenCanon = new Set()
  for (const raw of options.canonical || []) {
    const word = String(raw || '').trim()
    if (!word || seenCanon.has(word)) continue
    seenCanon.add(word)
    canonicalList.push(word)
  }

  /** @type {Array<[string, string[]]>} */
  const synEntries = []
  const rawSynonyms = options.synonyms
  if (rawSynonyms && typeof rawSynonyms === 'object') {
    for (const [synKey, rawVal] of Object.entries(rawSynonyms)) {
      const key = String(synKey || '').trim()
      const targets = normalizeTargets(rawVal)
      if (key && targets.length) synEntries.push([key, targets])
    }
  }

  /** @type {Map<string, { rank: number, item: LexiconSuggestion }>} */
  const best = new Map()

  /**
   * @param {string} word
   * @param {number} rank
   * @param {string} via
   * @param {LexiconSuggestion['kind']} kind
   */
  function offer(word, rank, via, kind) {
    if (!word || excludeSet.has(word)) return
    const prev = best.get(word)
    if (prev && prev.rank <= rank) return
    best.set(word, {
      rank,
      item: {
        word,
        via,
        kind,
        hint: String(hints[word] || '').trim(),
      },
    })
  }

  // 1. 规范词匹配
  for (const word of canonicalList) {
    const lower = word.toLowerCase()
    if (lower === needle) offer(word, 1, '', 'exact')
    else if (lower.startsWith(needle)) offer(word, 3, '', 'prefix')
    else if (lower.includes(needle)) offer(word, 5, '', 'contains')
  }

  // 2. 同义词匹配（绝不展开为按钮墙，只在打字命中时浮出推荐规范词）
  for (const [synKey, targets] of synEntries) {
    const lower = synKey.toLowerCase()
    let rank = 0
    if (lower === needle) rank = 2
    else if (lower.startsWith(needle)) rank = 4
    else if (lower.includes(needle)) rank = 6
    else if (needle.length >= 2 && lower.length >= 2 && needle.includes(lower)) rank = 7
    if (!rank) continue
    for (const target of targets) {
      offer(target, rank, synKey, 'synonym')
    }
  }

  return Array.from(best.values())
    .sort((a, b) => a.rank - b.rank)
    .slice(0, limit)
    .map((entry) => entry.item)
}

/**
 * 情绪输入实时联想。
 *
 * @param {string} query
 * @param {{
 *   groups?: EmotionGroup[] | null,
 *   synonyms?: SynonymMap | null,
 *   hints?: Record<string, string> | null,
 *   exclude?: Iterable<string>,
 *   limit?: number,
 * }} [options]
 * @returns {LexiconSuggestion[]}
 */
export function suggestEmotions(query, options = {}) {
  /** @type {string[]} */
  const canonical = []
  for (const group of options.groups || []) {
    for (const word of group?.words || []) canonical.push(word)
  }
  return suggestFromLexicon(query, {
    canonical,
    synonyms: options.synonyms,
    hints: options.hints,
    exclude: options.exclude,
    limit: options.limit ?? 5,
  })
}

/**
 * 角色卡 / 样例标签实时联想（跨所有分栏与分组检索，不受当前选中 tab 限制）。
 *
 * @param {string} query
 * @param {{
 *   sections?: TagSection[] | null,
 *   groups?: TagOptionGroup[] | null,
 *   synonyms?: SynonymMap | null,
 *   hints?: Record<string, string> | null,
 *   exclude?: Iterable<string>,
 *   limit?: number,
 * }} [options]
 * @returns {LexiconSuggestion[]}
 */
export function suggestTags(query, options = {}) {
  /** @type {string[]} */
  const canonical = []
  for (const section of options.sections || []) {
    for (const group of section?.groups || []) {
      for (const pair of group?.options || []) {
        if (pair?.[0]) canonical.push(String(pair[0]))
      }
    }
  }
  for (const group of options.groups || []) {
    for (const pair of group?.options || []) {
      if (pair?.[0]) canonical.push(String(pair[0]))
    }
  }
  return suggestFromLexicon(query, {
    canonical,
    synonyms: options.synonyms,
    hints: options.hints,
    exclude: options.exclude,
    limit: options.limit ?? 6,
  })
}

/**
 * 清洗引导指令条目列表，过滤空短名/空正文，并保留可选的 `text_en` 与 `group`。
 *
 * @param {InstructionPreset[] | null | undefined} items
 * @returns {InstructionPreset[]}
 */
function cleanInstructionItems(items) {
  if (!Array.isArray(items)) return []
  /** @type {InstructionPreset[]} */
  const out = []
  for (const item of items) {
    const label = String(item?.label ?? '').trim()
    const text = String(item?.text ?? '').trim()
    if (!label || !text) continue
    const textEn = String(item?.text_en ?? '').trim()
    const group = String(item?.group ?? '').trim()
    /** @type {InstructionPreset} */
    const entry = { label, text }
    if (textEn) entry.text_en = textEn
    if (group) entry.group = group
    out.push(entry)
  }
  return out
}

/**
 * 规范化引导指令分组；兼容旧后端（无 `groups` 时安全降级为单组平铺，组名为空串）。
 *
 * @param {Partial<LexiconInstructions> | null | undefined} instructions
 * @returns {InstructionGroup[]}
 */
export function buildInstructionGroups(instructions) {
  if (Array.isArray(instructions?.groups)) {
    /** @type {InstructionGroup[]} */
    const groups = []
    for (const rawGroup of instructions.groups) {
      const items = cleanInstructionItems(rawGroup?.items)
      if (!items.length) continue
      groups.push({
        label: String(rawGroup?.label ?? '').trim(),
        items,
      })
    }
    if (groups.length) return groups
  }
  const flat = cleanInstructionItems(instructions?.effective)
  return flat.length ? [{ label: '', items: flat }] : []
}

/**
 * 判断目标正文的主导语言：拉丁字母数 > CJK 汉字数判为 `'en'`，否则 `'zh'`；
 * 两者皆无（空串、纯数字或标点）返回 `''`。
 *
 * @param {string | null | undefined} text
 * @returns {'en' | 'zh' | ''}
 */
export function detectTextLanguage(text) {
  const raw = String(text ?? '')
  const latin = (raw.match(/[A-Za-z]/g) || []).length
  const cjk = (raw.match(/[\u3400-\u4dbf\u4e00-\u9fff]/g) || []).length
  if (!latin && !cjk) return ''
  return latin > cjk ? 'en' : 'zh'
}

/**
 * 按目标正文语言选择将要填入的引导指令正文：
 * 目标正文判为 `'en'` 且条目存在非空 `text_en` 时返回英文版，否则返回中文/默认 `text`。
 *
 * @param {Partial<InstructionPreset> | null | undefined} item
 * @param {string | null | undefined} [targetText]
 * @returns {string}
 */
export function resolveInstructionText(item, targetText = '') {
  const base = String(item?.text ?? '')
  const en = String(item?.text_en ?? '').trim()
  if (en && detectTextLanguage(targetText) === 'en') return en
  return base
}

/**
 * 判断引导指令预设胶囊是否处于激活态：同时兼容中文 `text` 与英文 `text_en`。
 *
 * @param {string | null | undefined} currentValue
 * @param {Partial<InstructionPreset> | null | undefined} item
 * @returns {boolean}
 */
export function isInstructionActive(currentValue, item) {
  const current = String(currentValue ?? '').trim()
  if (!current) return false
  const zh = String(item?.text ?? '').trim()
  const en = String(item?.text_en ?? '').trim()
  return (Boolean(zh) && current === zh) || (Boolean(en) && current === en)
}

/**
 * 点选引导指令胶囊后的新值：已激活（匹配中文或英文任一版本）则取消清空，否则填入语言匹配文本。
 *
 * @param {string | null | undefined} currentValue
 * @param {Partial<InstructionPreset> | null | undefined} item
 * @param {string | null | undefined} [targetText]
 * @returns {string}
 */
export function toggleInstructionPreset(currentValue, item, targetText = '') {
  return isInstructionActive(currentValue, item) ? '' : resolveInstructionText(item, targetText)
}
