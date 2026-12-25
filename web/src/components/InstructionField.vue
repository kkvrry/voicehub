<template>
  <!-- 引导指令：按场景分组展示预设姿态胶囊，悬停显示将要填入的完整声学指令；
       点选按当前正文语言自动填入中文或英文指令，再点一次取消（清空）。 -->
  <div class="instr-field">
    <div v-if="groupList.length" class="instr-groups">
      <div
        v-for="(group, idx) in groupList"
        :key="group.label || `g${idx}`"
        class="instr-group-row"
      >
        <span v-if="group.label" class="instr-group-label">{{ group.label }}</span>
        <div class="instr-group-chips">
          <button
            v-for="item in group.items"
            :key="item.label"
            type="button"
            class="mark-chip"
            :class="{ on: isActive(item) }"
            :aria-pressed="isActive(item)"
            :title="resolvedText(item)"
            @click="pick(item)"
          >
            {{ item.label }}
          </button>
        </div>
      </div>
    </div>
    <textarea
      class="field-textarea instr-area"
      :value="modelValue"
      placeholder="描述语气…"
      aria-label="引导指令"
      @input="onInput"
    ></textarea>
  </div>
</template>

<script setup>
// @ts-check
import { computed } from 'vue'
import {
  buildInstructionGroups,
  isInstructionActive,
  resolveInstructionText,
  toggleInstructionPreset,
} from '../utils/lexiconSuggest'

/**
 * @typedef {import('../types/api').InstructionGroup} InstructionGroup
 * @typedef {import('../types/api').InstructionPreset} InstructionPreset
 */

const props = defineProps({
  modelValue: { type: String, default: '' },
  /** 按场景分组的引导指令预设（来自 `actions.instructionGroups()`）。 */
  groups: { type: Array, default: () => [] },
  /** 兼容旧调用方：平铺预设列表 `[{ label, text, text_en? }]`。 */
  presets: { type: Array, default: () => [] },
  /** 当前目标正文：用于中/英文引导指令自动匹配。 */
  targetText: { type: String, default: '' },
})
const emit = defineEmits(['update'])

const groupList = computed(() =>
  buildInstructionGroups({
    groups: /** @type {InstructionGroup[]} */ (props.groups || []),
    effective: /** @type {InstructionPreset[]} */ (props.presets || []),
  })
)

/** @param {Event} event */
function onInput(event) {
  emit('update', /** @type {HTMLTextAreaElement} */ (event.target).value)
}

/** @param {InstructionPreset} item */
function resolvedText(item) {
  return resolveInstructionText(item, props.targetText)
}

/** @param {InstructionPreset} item */
function isActive(item) {
  return isInstructionActive(props.modelValue, item)
}

/**
 * 点同一颗 = 取消这一句（清空输入框）；未激活时按正文语言填入中/英指令。
 *
 * @param {InstructionPreset} item
 */
function pick(item) {
  emit('update', toggleInstructionPreset(props.modelValue, item, props.targetText))
}
</script>

<style scoped>
.instr-groups {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.instr-group-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}
.instr-group-label {
  flex: none;
  min-width: 48px;
  margin-right: 2px;
  font-size: 11px;
  font-weight: 600;
  color: var(--sh-text-3);
  line-height: 1;
}
.instr-group-chips {
  display: contents;
}
</style>
