<template>
  <!-- 分配范围：AI 匹配与随机分配同一个入口，只决定「从哪些音色里挑」。
       挂在「音色管理」之上，所以 z-index 比它高一层。 -->
  <Teleport :to="overlayTarget">
    <Transition name="vh-modal">
      <div v-if="open" class="vh-root scope-root" @click.self="close">
        <div
          ref="panelEl"
          class="vh-modal scope-card"
          role="dialog"
          aria-modal="true"
          aria-label="分配范围"
          tabindex="-1"
          @keydown.esc.stop="close"
        >
          <header class="scope-head">
            <h2 class="scope-title">分配范围</h2>
          </header>

          <!-- 整表重挑时先说明会覆盖现有选择：确认即执行，不再另弹一次。 -->
          <p v-if="hint" class="scope-hint">
            <TriangleAlert :size="13" :stroke-width="1.8" />
            <span>{{ hint }}</span>
          </p>

          <div class="scope-tree">
            <!-- 「全部」是这棵树的根：选了它就盖住下面每一块。 -->
            <div class="scope-row is-all" :class="{ 'is-picked': all }">
              <span class="scope-caret is-leaf" />
              <button
                type="button"
                class="scope-pick"
                :aria-pressed="all"
                @click="pickAll"
              >
                <Check v-if="all" :size="12" :stroke-width="2.4" />
                <span v-else class="scope-check-slot" />
                <span class="scope-folder is-empty" />
                <span class="scope-name">全部音色库</span>
                <span class="scope-count">{{ total }}</span>
              </button>
            </div>
            <div class="scope-rule" />
            <p v-if="!rows.length" class="scope-empty">
              音色库里没有能用于当前引擎的音色。
            </p>
            <div
              v-for="row in rows"
              :key="row.key"
              class="scope-row"
              :class="{ 'is-picked': isPicked(row.key), 'is-covering': covered(row.key) }"
              :style="{ paddingLeft: `${row.depth * 16 + 6}px` }"
            >
              <button
                v-if="row.children.length"
                type="button"
                class="scope-caret"
                :class="{ 'is-open': expanded.has(row.key) }"
                :aria-label="expanded.has(row.key) ? `收起 ${row.name}` : `展开 ${row.name}`"
                @click="toggleOpen(row.key)"
              >
                <ChevronRight :size="13" :stroke-width="2" />
              </button>
              <span v-else class="scope-caret is-leaf" />
              <button
                type="button"
                class="scope-pick"
                :aria-pressed="isPicked(row.key)"
                :title="covered(row.key) ? `只选「${row.name}」，取消上一级` : row.path || null"
                @click="toggle(row)"
              >
                <Check v-if="isPicked(row.key)" :size="12" :stroke-width="2.4" />
                <span v-else class="scope-check-slot" />
                <Folder
                  v-if="row.kind === 'local'"
                  class="scope-folder"
                  :size="13"
                  :stroke-width="1.8"
                />
                <span v-else class="scope-folder is-empty" />
                <span class="scope-name" :title="row.name">{{ row.name }}</span>
                <span class="scope-count">{{ row.count }}</span>
              </button>
              <span v-if="covered(row.key)" class="scope-in">已含</span>
            </div>
          </div>

          <div v-if="picked.length" class="scope-picked">
            <div class="scope-picked-head">
              <span class="scope-picked-label">
                已选 {{ picked.length }} 处 · {{ pickedCount }} 条
              </span>
              <button type="button" class="sh-btn is-sm is-ghost" @click="clearPicked">清空</button>
            </div>
            <div class="scope-chips">
              <span v-for="item in picked" :key="item.key" class="sh-chip">
                <span class="scope-chip-name" :title="item.name">{{ item.name }}</span>
                <button
                  type="button"
                  class="scope-chip-x"
                  :aria-label="`移除 ${item.name}`"
                  @click="drop(item.key)"
                >
                  <X :size="11" :stroke-width="2.2" />
                </button>
              </span>
            </div>
          </div>

          <footer class="scope-actions">
            <button type="button" class="sh-btn is-ghost" @click="close">取消</button>
            <button
              type="button"
              class="sh-btn is-primary"
              :disabled="busy || (!all && !picked.length)"
              @click="confirm"
            >
              {{ confirmText }}
            </button>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
// @ts-check
import { computed, reactive, ref, watch } from 'vue'
import { Check, ChevronRight, Folder, TriangleAlert, X } from 'lucide-vue-next'
import { overlayTarget } from '../../composables/overlayTarget'
import { useModalA11y } from '../../composables/modalA11y'

const props = defineProps({
  open: { type: Boolean, default: false },
  /** 这次要跑的动作：``ai`` 走模型，``random`` 只在本范围里随机。 */
  task: { type: String, default: 'ai' },
  /** 可选范围块：``{ key, name, count, children }``，来自 ``voice-options``。 */
  buckets: { type: Array, default: () => [] },
  /** 全库条数：与「全部音色库」那一行一起读。 */
  total: { type: Number, default: 0 },
  /** 上次确认的选择；打开时铺回来。 */
  selection: { type: Object, default: () => ({ all: true, items: [] }) },
  busy: { type: Boolean, default: false },
  /** 会覆盖现有选择时的说明；空 = 只补缺音色的行。 */
  hint: { type: String, default: '' },
})
const emit = defineEmits(['close', 'confirm'])

const panelEl = ref(/** @type {any} */ (null))
useModalA11y({ open: () => props.open, panel: panelEl, onClose: () => close() })

/** 全库；选中时下面的目录全部「已含」，不能再单独添加。 */
const all = ref(true)
/** @type {import('vue').Ref<any[]>} */
const picked = ref([])
const expanded = reactive(new Set())

watch(
  () => props.open,
  (open) => {
    if (!open) return
    all.value = Boolean(props.selection.all)
    picked.value = props.selection.all ? [] : [...props.selection.items]
    expanded.clear()
    // 与左栏目录树一致：默认全展开，直接点到任意一层。
    const openAll = /** @param {any[]} nodes */ (nodes) => {
      for (const node of nodes) {
        if (node.children?.length) expanded.add(node.key)
        openAll(node.children || [])
      }
    }
    openAll(/** @type {any[]} */ (props.buckets))
  },
  { immediate: true }
)

/** 展开的树的扁平行程：缩进按层数算，渲染只用一个列表。 */
const rows = computed(() => {
  /** @type {any[]} */
  const out = []
  /**
   * @param {any[]} nodes
   * @param {number} depth
   */
  const walk = (nodes, depth) => {
    for (const node of nodes) {
      out.push({ ...node, depth })
      if (node.children?.length && expanded.has(node.key)) walk(node.children, depth + 1)
    }
  }
  walk(props.buckets, 0)
  return out
})

/** @param {string} key */
const isPicked = (key) => picked.value.some((item) => item.key === key)

/**
 * 同一棵树上的包含关系（含自身）：``a`` 落在 ``b`` 里。
 *
 * 引擎块彼此独立，没有上下级；目录按路径前缀相认。
 *
 * @param {string} a
 * @param {string} b
 */
function within(a, b) {
  if (a === b) return true
  if (!a.startsWith('local:') || !b.startsWith('local:')) return false
  return a.toLowerCase().startsWith(`${b.toLowerCase()}\\`)
}

/**
 * 已被上一级盖住：仍可点，点一下收窄到这一层。
 *
 * @param {string} key
 */
function covered(key) {
  return picked.value.some((item) => item.key !== key && within(key, item.key))
}

const pickedCount = computed(() =>
  picked.value.reduce(/** @param {number} sum @param {any} item */ (sum, item) => sum + item.count, 0)
)

const confirmText = computed(() => (props.task === 'random' ? '开始随机分配' : '开始 AI 匹配'))

/** 选「全部」：清掉目录选择，两个状态永远只有一个是生效的。 */
function pickAll() {
  all.value = true
  picked.value = []
}

/** @param {string} key */
function toggleOpen(key) {
  if (expanded.has(key)) expanded.delete(key)
  else expanded.add(key)
}

/** @param {any} row */
function toggle(row) {
  if (isPicked(row.key)) {
    drop(row.key)
    return
  }
  // 点哪一层就只认哪一层：被它盖住的子级、盖住它的上级都让位，条数不会重复算。
  picked.value = picked.value.filter(
    (item) => !within(item.key, row.key) && !within(row.key, item.key)
  )
  picked.value = [
    ...picked.value,
    { key: row.key, name: row.name, path: row.path || '', count: row.count },
  ]
  all.value = false
}

/** @param {string} key */
function drop(key) {
  picked.value = picked.value.filter((item) => item.key !== key)
  // 目录全删光就是「全部」：空范围只会在界面上留下一个没法确认的状态。
  if (!picked.value.length) all.value = true
}

/** 清空已选：回到「全部音色库」。 */
function clearPicked() {
  picked.value = []
  all.value = true
}

function confirm() {
  emit('confirm', { all: all.value, items: all.value ? [] : picked.value })
}

function close() {
  emit('close')
}
</script>

<style scoped>
.scope-root {
  z-index: 50;
}
.scope-card {
  width: min(520px, 100%);
  max-height: min(78vh, 640px);
  padding: 18px 20px 14px;
  gap: 12px;
}
.scope-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.scope-title {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--sh-text);
}
.scope-hint {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  padding: 6px 9px;
  border-radius: var(--sh-r-sm);
  background: var(--sh-warn-soft);
  color: var(--sh-warn);
  font-size: 11.5px;
}
.scope-hint svg {
  flex: none;
}
.scope-tree {
  flex: 1 1 auto;
  min-height: 120px;
  overflow: auto;
  padding: 4px;
  border-radius: var(--sh-r-sm);
  border: 1px solid var(--sh-line);
  background: var(--sh-field);
}
.scope-row {
  position: relative;
  display: flex;
  align-items: center;
  gap: 2px;
  border-radius: 7px;
}
.scope-row.is-picked {
  background: var(--sh-accent-soft);
}
.scope-row.is-all {
  padding-left: 6px;
}
.scope-row.is-covering {
  opacity: 0.55;
}
.scope-caret {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 24px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--sh-text-3);
  cursor: pointer;
  transition: transform var(--sh-t) var(--sh-ease);
}
.scope-caret.is-open {
  transform: rotate(90deg);
}
.scope-caret.is-leaf {
  cursor: default;
}
.scope-pick {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  height: 26px;
  /* 右侧留出「已含」的位置：各行的条数才落在同一条线上。 */
  padding: 0 34px 0 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--sh-text-2);
  font: inherit;
  font-size: 12.4px;
  text-align: left;
  cursor: pointer;
}
.scope-pick:hover:not(:disabled) {
  color: var(--sh-text);
  background: var(--sh-hover);
}
.scope-pick:disabled {
  cursor: default;
}
.scope-pick svg {
  flex: none;
  color: var(--sh-accent);
}
.scope-check-slot {
  flex: none;
  width: 12px;
}
/* 目录图标：树上的每层都是磁盘目录，与左栏一致；引擎块留同宽空位对齐名字。 */
.scope-folder {
  flex: none;
  width: 13px;
  color: var(--sh-text-3);
}
.scope-pick .scope-folder {
  color: var(--sh-text-3);
}
.scope-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.scope-count {
  flex: none;
  margin-left: auto;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--sh-text-3);
}
.scope-in {
  position: absolute;
  right: 6px;
  top: 50%;
  transform: translateY(-50%);
  font-size: 10.5px;
  color: var(--sh-text-3);
  pointer-events: none;
}
.scope-empty {
  margin: 0;
  padding: 14px 10px;
  font-size: 12.4px;
  color: var(--sh-text-3);
}
/* 「全部」是根：与下面的目录之间画一条线，读起来是一棵树的根而不是同级的块。 */
.scope-rule {
  height: 1px;
  margin: 4px 6px;
  background: var(--sh-line);
}
.scope-picked {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.scope-picked-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.scope-picked-label {
  font-size: 11.6px;
  color: var(--sh-text-3);
}
.scope-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 76px;
  overflow: auto;
}
.scope-chip-name {
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.scope-chip-x {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 14px;
  height: 14px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: inherit;
  cursor: pointer;
}
.scope-chip-x:hover {
  color: var(--sh-danger);
}
.scope-actions {
  flex: none;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
