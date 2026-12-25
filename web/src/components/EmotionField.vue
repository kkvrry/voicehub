<template>
  <!-- 情绪：按词表分组铺开成标签（与语气词同一套 chip），再点一次取消；
       末行提供「不指定」、自定义输入框与实时同义词联想（不铺按钮墙）。 -->
  <div class="emotion-groups">
    <div v-for="group in groupList" :key="group.label" class="emotion-group-row">
      <span class="emotion-group-label">{{ group.label }}</span>
      <div class="emotion-group-chips">
        <button
          v-for="word in group.words"
          :key="word"
          type="button"
          class="mark-chip"
          :class="{ on: modelValue === word }"
          :aria-pressed="modelValue === word"
          :title="hintOf(word) || undefined"
          @click="pick(word)"
        >
          {{ word }}
        </button>
      </div>
    </div>
    <div class="emotion-group-row is-actions">
      <button
        type="button"
        class="mark-chip"
        :class="{ on: !modelValue }"
        :aria-pressed="!modelValue"
        @click="pick('')"
      >
        不指定
      </button>
      <input
        class="tag-input emotion-custom-input"
        :value="draft"
        type="text"
        placeholder="自定义…"
        aria-label="自定义情绪"
        @input="onInput"
        @keydown.enter.prevent="commit"
        @blur="commit"
      />
      <span
        v-if="suggestions.length"
        class="emotion-suggest-list"
        role="group"
        aria-label="联想规范情绪"
      >
        <button
          v-for="item in suggestions"
          :key="item.word"
          type="button"
          class="emotion-suggest-btn"
          :class="{ on: modelValue === item.word }"
          :title="suggestTitle(item)"
          @mousedown.prevent="applySuggestion(item.word)"
        >
          归入：{{ item.word }}
        </button>
      </span>
    </div>
  </div>
</template>

<script setup>
// @ts-check
import { computed, ref, watch } from 'vue'
import { suggestEmotions } from '../utils/lexiconSuggest'

const props = defineProps({
  modelValue: { type: String, default: '' },
  /** 分组后的情绪候选：`[{ label, words }]`（来自 `actions.emotionGroups()`）。 */
  groups: { type: Array, default: () => [] },
  /** 听感微提示：`Record<string, string>`，悬停展示在胶囊上。 */
  hints: { type: Object, default: () => ({}) },
  /** 同义词映射：`Record<string, string | string[]>`，仅用于自定义框打字联想。 */
  synonyms: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['update'])

const groupList = computed(() =>
  (/** @type {import('../types/api').EmotionGroup[]} */ (props.groups || [])).filter(
    (group) => Array.isArray(group?.words) && group.words.length > 0
  )
)
const hintMap = computed(() => /** @type {Record<string, string>} */ (props.hints || {}))
const synonymMap = computed(() => /** @type {Record<string, string | string[]>} */ (props.synonyms || {}))

const knownWords = computed(() => {
  /** @type {Set<string>} */
  const words = new Set()
  for (const group of groupList.value) {
    for (const word of group.words) words.add(word)
  }
  return words
})

const isPreset = computed(() => !props.modelValue || knownWords.value.has(props.modelValue))
/** 手输框只装"候选之外"的那个词：选中候选或「不指定」时它保持空白。 */
const draft = ref(isPreset.value ? '' : props.modelValue)

watch(
  [() => props.modelValue, knownWords],
  ([value, words]) => {
    draft.value = !value || words.has(value) ? '' : value
  }
)

const suggestions = computed(() => {
  const query = draft.value.trim()
  if (!query) return []
  return suggestEmotions(query, {
    groups: groupList.value,
    synonyms: synonymMap.value,
    hints: hintMap.value,
    limit: 4,
  })
})

/** @param {string} word */
function hintOf(word) {
  return hintMap.value[String(word || '')] || ''
}

/** @param {import('../utils/lexiconSuggest').LexiconSuggestion} item */
function suggestTitle(item) {
  const parts = []
  if (item.via) parts.push(`同义：${item.via}`)
  if (item.hint) parts.push(item.hint)
  parts.push(`点击直接选中「${item.word}」`)
  return parts.join(' · ')
}

/** @param {Event} event */
function onInput(event) {
  draft.value = /** @type {HTMLInputElement} */ (event.target).value
}

/**
 * 点同一颗 = 取消（回到"不指定"）；点「不指定」直接清空。
 * @param {string} value
 */
function pick(value) {
  if (!value) {
    draft.value = ''
    if (props.modelValue !== '') emit('update', '')
    return
  }
  emit('update', props.modelValue === value ? '' : value)
}

/**
 * 点联想按钮直接归入规范词。
 * @param {string} word
 */
function applySuggestion(word) {
  draft.value = ''
  if (props.modelValue !== word) emit('update', word)
}

function commit() {
  const text = draft.value.trim()
  // 框里为空且当前选的是预设词或「不指定」：未动自定义输入，失焦时不清空已选预设。
  if (!text && isPreset.value) return
  if (text === props.modelValue) return
  emit('update', text)
}
</script>

<style scoped>
.emotion-groups {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.emotion-group-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.emotion-group-label {
  flex: none;
  min-width: 48px;
  margin-right: 2px;
  font-size: 11px;
  font-weight: 600;
  color: var(--sh-text-3);
  line-height: 1;
}
.emotion-group-chips {
  display: contents;
}
.emotion-custom-input {
  max-width: 180px;
}
.emotion-custom-input:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px var(--sh-accent-ring);
}
.emotion-suggest-list {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}
.emotion-suggest-btn {
  border: 1px dashed var(--sh-accent);
  border-radius: 999px;
  padding: 2px 9px;
  background: var(--sh-accent-soft);
  color: var(--sh-accent);
  font-family: inherit;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.5;
  cursor: pointer;
  transition: background 0.12s, border-color 0.12s;
}
.emotion-suggest-btn:hover,
.emotion-suggest-btn.on {
  border-style: solid;
  background: var(--sh-accent-soft);
}
.emotion-suggest-btn:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}
</style>
