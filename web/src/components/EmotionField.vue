<template>
  <!-- 情绪：按词表分组铺开成标签（与语气词同一套 chip），再点一次取消；
       末行提供「不指定」与自定义输入框（候选不是白名单，规范里就是 combo）。 -->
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
    </div>
  </div>
</template>

<script setup>
// @ts-check
import { computed, ref, watch } from 'vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  /** 分组后的情绪候选：`[{ label, words }]`（来自 `actions.emotionGroups()`）。 */
  groups: { type: Array, default: () => [] },
})
const emit = defineEmits(['update'])

const groupList = computed(() =>
  (/** @type {import('../types/api').EmotionGroup[]} */ (props.groups || [])).filter(
    (group) => Array.isArray(group?.words) && group.words.length > 0
  )
)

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
</style>
