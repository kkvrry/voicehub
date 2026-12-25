<template>
  <div ref="anchorEl" class="vtag-field" @click.stop>
    <button
      v-for="tag in tags"
      :key="tag"
      type="button"
      class="vchip"
      :class="[`tone-${toneOf(tag)}`]"
      :title="chipTitle(tag)"
      @click.stop="toggle"
    >
      {{ tag }}
    </button>
    <button
      type="button"
      class="vchip is-blank"
      :class="{ 'is-icon': modelValue.length && !addLabel }"
      :title="modelValue.length ? `添加/删除${addLabel || label}` : `添加${addLabel || label}`"
      @click.stop="toggle"
    >
      <Plus :size="12" :stroke-width="2" />
      <span v-if="addLabel || !modelValue.length">{{ addLabel || label }}</span>
    </button>

    <!-- 宽度按"一屏能摆几行"定：分栏模式略宽，确保多轴胶囊清晰不拥挤。 -->
    <Popover
      :open="open"
      :anchor="anchorEl || undefined"
      :width="sectionList.length > 1 ? 348 : 320"
      :label="label"
      @close="close"
    >
      <div class="vpop-head">{{ label }}<span v-if="modelValue.length" class="vpop-hint">点一下移除</span></div>
      <div v-if="modelValue.length" class="vpop-grid">
        <button
          v-for="tag in tags"
          :key="tag"
          type="button"
          class="vchip is-active"
          :class="[`tone-${toneOf(tag)}`]"
          :title="selectedTitle(tag)"
          @click="remove(tag)"
        >
          {{ tag
          }}<span class="vchip-x"><X :size="11" :stroke-width="2" /></span>
        </button>
      </div>

      <!-- 多分栏（感性 / 音色 / 语态）：首屏默认第一栏直观轻盈，按需切换其余轴。 -->
      <div v-if="sectionList.length > 1" class="vpop-tabs" role="tablist" :aria-label="`${label}分类`">
        <button
          v-for="sec in sectionList"
          :key="sec.key"
          type="button"
          role="tab"
          class="vpop-tab"
          :class="{ 'is-active': sec.key === activeSection?.key }"
          :aria-selected="sec.key === activeSection?.key"
          @click="selectSection(sec.key)"
        >
          {{ sec.label }}
        </button>
      </div>

      <!-- 固定候选：点一下加、再点一下去掉，与自填词落在同一串标签里；独立滚动区保持页签与输入框常驻可见。 -->
      <div v-if="visibleGroups.length" ref="scrollEl" class="vpop-scroll">
        <template v-for="group in visibleGroups" :key="group.label">
          <div class="vpop-sub">{{ group.label }}</div>
          <div class="vpop-grid">
            <button
              v-for="pair in group.options"
              :key="pair[0]"
              type="button"
              class="vchip"
              :class="[`tone-${toneOf(pair[0])}`, { 'is-active': has(pair[0]) }]"
              :title="hintOf(pair[0]) || undefined"
              @click="toggleTag(pair[0])"
            >
              {{ pair[1] }}
            </button>
          </div>
        </template>
      </div>

      <!-- 打字实时联想规范词（同义词绝不铺进按钮墙，仅在输入命中时浮出）。 -->
      <div v-if="suggestions.length" class="vpop-suggest" role="group" aria-label="联想规范词">
        <span class="vpop-suggest-cap">联想</span>
        <div class="vpop-suggest-list">
          <button
            v-for="item in suggestions"
            :key="item.word"
            type="button"
            class="vchip vpop-suggest-chip"
            :class="[`tone-${toneOf(item.word)}`, { 'is-active': has(item.word) }]"
            :title="suggestTitle(item)"
            @mousedown.prevent="pickSuggestion(item.word)"
          >
            <span>{{ item.word }}</span>
            <span v-if="item.via" class="vpop-suggest-via">· {{ item.via }}</span>
          </button>
        </div>
      </div>

      <form class="vpop-custom" @submit.prevent="add">
        <input
          ref="inputEl"
          v-model="draft"
          type="text"
          maxlength="20"
          :placeholder="`新${label}，回车添加`"
        />
      </form>
    </Popover>
  </div>
</template>

<script setup>
// @ts-check
/** 自由标签：一串自己打的词（「活泼」「俏皮」「御姐」…）。
 *
 *  颜色**不是硬编码的灰**：同一个词在情绪胶囊上是什么色，在这里就该是什么色
 *  —— 一个词两处两个长相，比没有颜色更让人以为是两回事。默认走 `tones.js` 那一个
 *  统一解析（语义词表 → 按词散列），所以自己打的词也有颜色，而且同一个词永远是同一个色。
 *  调用方要另一套判断，就把 `tone-of` 传进来。
 */
import { computed, nextTick, ref } from 'vue'
import { Plus, X } from 'lucide-vue-next'
import Popover from './Popover.vue'
import { toneOf as defaultToneOf } from './tones'
import { suggestTags } from '../../utils/lexiconSuggest'

const props = defineProps({
  modelValue: { type: Array, default: () => [] },
  label: { type: String, default: '标签' },
  /** 「＋」那颗上常显的字。默认只在空的时候写名字（一行里只有它一簇时够用）；
   *  同一行摆着两簇（样例上的情绪与标签）就得一直写着，否则两颗「＋」分不清谁是谁。 */
  addLabel: { type: String, default: '' },
  toneOf: { type: Function, default: defaultToneOf },
  /** 固定候选：`[{ label, options: [[值, 说法], …] }]`；选中的仍在 `modelValue` 里。 */
  groups: { type: Array, default: () => [] },
  /** 分栏候选：`[{ key, label, groups: [{ label, options }] }]`；多栏时顶部显示切换 tab。 */
  sections: { type: Array, default: () => [] },
  /** 听感微提示：`Record<string, string>`，悬停展示在候选胶囊上。 */
  hints: { type: Object, default: () => ({}) },
  /** 同义词索引：`Record<string, string | string[]>`，仅用于输入框实时联想，不铺按钮墙。 */
  synonyms: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['change'])

// Array 型 prop 推出来是 unknown[]；按真实形状收窄一次。
const tags = computed(() => /** @type {string[]} */ (props.modelValue))
const groupList = computed(() => /** @type {import('../../types/api').TagOptionGroup[]} */ (props.groups || []))
const sectionList = computed(() =>
  (/** @type {import('../../types/api').TagSection[]} */ (props.sections || [])).filter(
    (sec) => Array.isArray(sec?.groups) && sec.groups.length > 0
  )
)
const hintMap = computed(() => /** @type {Record<string, string>} */ (props.hints || {}))
const synonymMap = computed(() => /** @type {Record<string, string | string[]>} */ (props.synonyms || {}))

const open = ref(false)
const anchorEl = ref(/** @type {HTMLElement | null} */ (null))
const inputEl = ref(/** @type {HTMLInputElement | null} */ (null))
const scrollEl = ref(/** @type {HTMLElement | null} */ (null))
const draft = ref('')
const activeSectionKey = ref('')

/**
 * 切换标签页签时将候选列表滚回顶部，避免上一栏的滚动位置带入新栏。
 *
 * @param {string} key
 */
function selectSection(key) {
  activeSectionKey.value = key
  if (scrollEl.value) scrollEl.value.scrollTop = 0
}

const activeSection = computed(
  () => sectionList.value.find((sec) => sec.key === activeSectionKey.value) || sectionList.value[0] || null
)

const visibleGroups = computed(() =>
  sectionList.value.length ? activeSection.value?.groups || [] : groupList.value
)

const suggestions = computed(() => {
  if (!draft.value.trim()) return []
  return suggestTags(draft.value, {
    sections: sectionList.value,
    groups: groupList.value,
    synonyms: synonymMap.value,
    hints: hintMap.value,
    limit: 6,
  })
})

/** @param {string} word */
function hintOf(word) {
  return hintMap.value[String(word || '')] || ''
}

/** @param {string} tag */
function chipTitle(tag) {
  const hint = hintOf(tag)
  return hint ? `${tag}：${hint}（点击编辑）` : `点击编辑「${tag}」`
}

/** @param {string} tag */
function selectedTitle(tag) {
  const hint = hintOf(tag)
  return hint ? `${hint}（点一下移除）` : '点一下移除'
}

/** @param {import('../../utils/lexiconSuggest').LexiconSuggestion} item */
function suggestTitle(item) {
  const parts = []
  if (item.via) parts.push(`同义：${item.via}`)
  if (item.hint) parts.push(item.hint)
  parts.push(has(item.word) ? '已选中' : '点击选中规范词')
  return parts.join(' · ')
}

async function toggle() {
  open.value = !open.value
  if (!open.value) return
  draft.value = ''
  activeSectionKey.value = sectionList.value[0]?.key || ''
  await nextTick()
  inputEl.value?.focus()
}

function close() {
  open.value = false
}

function add() {
  const value = draft.value.trim()
  if (!value) return
  draft.value = ''
  if (!props.modelValue.includes(value)) emit('change', [...props.modelValue, value])
}

/**
 * 点击联想胶囊直接选中规范词；若一次同义词对应多个规范词（如 烟酒嗓 → 低沉、烟嗓），
 * 还有未选中的联想词时保留草稿方便连点，全部选中后自动清空。
 *
 * @param {string} word
 */
function pickSuggestion(word) {
  const value = String(word || '').trim()
  if (!value) return
  const next = has(value) ? [...tags.value] : [...tags.value, value]
  if (!has(value)) emit('change', next)
  const picked = new Set(next)
  if (!suggestions.value.some((item) => !picked.has(item.word))) {
    draft.value = ''
  }
  void nextTick(() => inputEl.value?.focus())
}

/** @param {string} tag */
function remove(tag) {
  emit(
    'change',
    tags.value.filter((item) => item !== tag)
  )
}

/** @param {string} tag */
function has(tag) {
  return tags.value.includes(tag)
}

/**
 * 候选点一下：有就去掉，没有就加到末尾（与手打的一条路，只是不用打字）。
 *
 * @param {string} tag
 */
function toggleTag(tag) {
  emit('change', has(tag) ? tags.value.filter((item) => item !== tag) : [...tags.value, tag])
}
</script>

<style scoped>
.vpop-tabs {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  margin-top: 8px;
  padding: 2px;
  border-radius: var(--sh-r-sm);
  background: var(--sh-chip);
  border: 1px solid var(--sh-line-soft);
}
.vpop-head + .vpop-tabs {
  margin-top: 0;
}
.vpop-tab {
  border: 0;
  border-radius: var(--sh-r-xs);
  padding: 3px 10px;
  background: transparent;
  color: var(--sh-text-3);
  font-family: inherit;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.5;
  cursor: pointer;
  transition: background 0.12s, color 0.12s;
}
.vpop-tab:hover {
  color: var(--sh-text);
  background: var(--sh-hover);
}
.vpop-tab.is-active {
  background: var(--sh-panel);
  color: var(--sh-accent);
  box-shadow: var(--sh-shadow-1);
}
.vpop-tab:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}
.vpop-scroll {
  max-height: min(300px, 42vh);
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  margin-top: 8px;
  padding-right: 2px;
}
.vpop-head + .vpop-scroll {
  margin-top: 0;
}
.vpop-scroll > .vpop-sub:first-child {
  margin-top: 0;
}
.vpop-suggest {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin-top: 9px;
  padding-top: 8px;
  border-top: 1px solid var(--sh-line-soft);
}
.vpop-suggest-cap {
  flex: none;
  margin-top: 4px;
  font-size: 10.5px;
  color: var(--sh-text-3);
}
.vpop-suggest-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  min-width: 0;
}
.vpop-suggest-via {
  font-size: 10px;
  opacity: 0.72;
}
</style>
