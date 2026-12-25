<template>
  <div ref="box" class="combo" :class="{ 'combo-wide': wide }">
    <div class="combo-box">
      <input
        class="field-input combo-input"
        :value="value ?? ''"
        :aria-label="field.label"
        :placeholder="placeholder"
        @input="onInput"
        @focus="onFocus"
        @keydown.esc="open = false"
        @keydown.enter.prevent="takeActive"
        @keydown.down.prevent="move(1)"
        @keydown.up.prevent="move(-1)"
      />
      <button
        type="button"
        class="combo-caret"
        :title="`候选（${flatItems.length} 条）`"
        aria-label="候选"
        @mousedown.prevent
        @click="toggle"
      >
        ▾
      </button>
    </div>
    <!-- 自己画的下拉：候选要"点开就是全部"，原生 `<input list>` 会按框里的值过滤。
         `up`：贴着滚动容器底边往下开会被裁掉，放不下就朝上开。 -->
    <ul v-if="open && flatItems.length" ref="menu" class="combo-menu" :class="{ up: dropUp }">
      <li v-for="(item, index) in flatItems" :key="item.value === '' ? '__blank__' : String(item.value)">
        <div v-if="item.group" class="combo-group" role="presentation">{{ item.group }}</div>
        <button
          type="button"
          :data-combo-index="index"
          :class="{ on: item.value === (value ?? ''), hot: index === active }"
          @mousedown.prevent="take(item.value)"
        >
          {{ item.label }}
        </button>
      </li>
    </ul>
  </div>
</template>

<script setup>
// @ts-check
/** 候选 + 手输的组合框。与 select 的差别：下拉关不住人，框里照样能自己打——
 *  候选从来不是白名单。值不进组件，改动 emit 出去；空串 = "没要求"。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({
  field: { type: Object, required: true },
  //: 平铺候选：``[[值, 说法], …]``（未传分组候选时使用）。
  rows: { type: Array, default: () => [] },
  //: 分组候选：``[{ label, words }, …]``；词表驱动字段（如情绪）走这一路。
  groups: { type: Array, default: () => [] },
  //: 分组模式下置顶的空选项（如 ``['', '不指定']``）；非空即启用分组模式。
  blankOption: { type: Array, default: null },
  value: { type: [String, Number], default: '' },
  placeholder: { type: String, default: '' },
  //: 单行框在多列网格里只占一格；想让它占一整行时由调用方说。
  wide: { type: Boolean, default: false },
})
const emit = defineEmits(['update'])

/** 摊平后的候选项列表：组标题挂在每组第一项上，键盘上下键按同一索引直走。 */
const flatItems = computed(() => {
  const groupList = /** @type {import('../types/api').EmotionGroup[]} */ (props.groups || [])
  const blank = /** @type {[string, string] | null} */ (props.blankOption)
  if (groupList.length || blank) {
    /** @type {Array<{ value: string | number, label: string, group: string }>} */
    const out = []
    const seen = new Set()
    if (blank && blank.length >= 2) {
      out.push({ value: blank[0], label: String(blank[1]), group: '' })
      seen.add(blank[0])
    }
    for (const group of groupList) {
      const words = (group?.words || []).filter((word) => {
        if (!word || seen.has(word)) return false
        seen.add(word)
        return true
      })
      words.forEach((word, at) => {
        out.push({
          value: word,
          label: word,
          group: at === 0 ? String(group.label || '') : '',
        })
      })
    }
    return out
  }
  return (/** @type {Array<[string | number, string]>} */ (props.rows || [])).map((pair) => ({
    value: pair[0],
    label: String(pair[1]),
    group: '',
  }))
})

/** 键盘走到第几条（-1 = 还没走过）。 */
const active = ref(-1)
const open = ref(false)
/** 下拉朝上开还是朝下开（估计的菜单高度 240px）。 */
const dropUp = ref(false)
const box = ref(/** @type {HTMLDivElement | null} */ (null))
const menu = ref(/** @type {HTMLUListElement | null} */ (null))

function onFocus() {
  open.value = true
  dropUp.value = needsToFlip()
}

function toggle() {
  open.value = !open.value
  if (open.value) dropUp.value = needsToFlip()
}

/** 头顶还有多少地方比"下面那张菜单要占的地方"更紧，就朝上开。 */
function needsToFlip() {
  const rect = box.value?.getBoundingClientRect()
  if (!rect) return false
  return rect.bottom + 240 > window.innerHeight
}

/**
 * @param {number} step
 */
function move(step) {
  if (!open.value) {
    open.value = true
    dropUp.value = needsToFlip()
  }
  const count = flatItems.value.length
  if (!count) return
  active.value = (active.value + step + count) % count
  void nextTick(() => {
    menu.value
      ?.querySelector(`[data-combo-index="${active.value}"]`)
      ?.scrollIntoView({ block: 'nearest' })
  })
}

/** @param {Event} event */
function onInput(event) {
  emit('update', props.field.key, /** @type {HTMLInputElement} */ (event.target).value)
}

/** 回车取键盘走到的那一条；没走过就不猜。 */
function takeActive() {
  const item = flatItems.value[active.value]
  if (open.value && active.value >= 0 && item) {
    take(item.value)
  }
}

/**
 * @param {any} value
 */
function take(value) {
  emit('update', props.field.key, value)
  open.value = false
  active.value = -1
}

/**
 * 点到别处就收起。不挂 blur：它比菜单那一下 mousedown 先到，
 * "点候选"会变成"先把菜单关掉"，所以监听整个文档、只在外面才关。
 *
 * @param {any} event
 */
function onDocClick(event) {
  if (open.value && box.value && !box.value.contains(event.target)) open.value = false
}
onMounted(() => document.addEventListener('mousedown', onDocClick))
onBeforeUnmount(() => document.removeEventListener('mousedown', onDocClick))
</script>

<style scoped>
.combo-group {
  margin-top: 4px;
  padding: 5px 8px 2px;
  border-top: 1px solid var(--sh-line-soft);
  color: var(--sh-text-3);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.03em;
}
li:first-child > .combo-group {
  margin-top: 0;
  border-top: 0;
}
</style>
