<template>
  <!-- 引擎清单：适配到的全部引擎与它们的启停状态，按部署形态分栏。
       分栏本身就是那句通稿（"本地推理 / 云端计费"）——每行因此只写这一台自己的事，
       由插件声明（`intro` / `promo`），前端不认识任何一家。 -->
  <Teleport :to="overlayTarget">
    <Transition name="vh-modal">
      <div v-if="store.catalogOpen" class="vh-root" @click.self="close">
        <div
          ref="panelEl"
          class="vh-modal catalog-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="vh-catalog-title"
          tabindex="-1"
        >
          <header class="catalog-head">
            <div class="catalog-head-main">
              <h2 id="vh-catalog-title" class="catalog-title">引擎清单</h2>
              <p class="catalog-note">{{ summary }}</p>
            </div>
            <button class="sh-btn is-icon" title="关闭" aria-label="关闭" @click="close">
              <X :size="16" :stroke-width="1.8" />
            </button>
          </header>

          <div v-if="rows.length" class="catalog-body">
            <section v-for="group in groups" :key="group.kind" class="catalog-group">
              <div class="catalog-group-head">
                <span class="catalog-group-name">{{ group.label }}</span>
                <span class="catalog-group-rule" aria-hidden="true"></span>
                <span class="catalog-group-count">{{ group.rows.length }}</span>
              </div>
              <ul class="catalog-list">
                <li
                  v-for="row in group.rows"
                  :key="row.key"
                  class="catalog-row"
                  :class="{ 'is-on': row.enabled }"
                  @contextmenu="openRowMenu(row, $event)"
                >
                  <img v-if="row.icon_url" class="catalog-icon" :src="row.icon_url" alt="" />
                  <span v-else class="catalog-icon is-placeholder" aria-hidden="true">◻</span>
                  <span class="catalog-text">
                    <span class="catalog-name">
                      {{ row.label }}
                      <span v-if="row.promo" class="catalog-promo">{{ row.promo }}</span>
                    </span>
                    <span class="catalog-sub" :class="{ 'is-warn': showNote(row) }">
                      {{ subtitle(row) }}
                    </span>
                  </span>
                  <!-- 已启用的才谈得上"去哪配"：入口贴着它的开关，不另设第三处。 -->
                  <button
                    v-if="row.enabled"
                    type="button"
                    class="catalog-open"
                    :title="`打开「${row.label}」的设置`"
                    @click="configure(row)"
                  >
                    设置
                  </button>
                  <ToggleSwitch
                    :model-value="row.enabled"
                    :label="`启用 ${row.label}`"
                    :disabled="busyKey === row.key"
                    @update:model-value="onEnabled(row, $event)"
                  />
                </li>
              </ul>
            </section>
          </div>

          <p v-else class="catalog-empty">没有适配的引擎。</p>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
// @ts-check
import { computed, ref } from 'vue'
import { X } from 'lucide-vue-next'
import { actions, say, store } from '../store'
import { overlayTarget } from '../composables/overlayTarget'
import { openObjectMenu } from '../composables/contextMenu'
import { useModalA11y } from '../composables/modalA11y'
import ToggleSwitch from './ui/ToggleSwitch.vue'

/** 这一层常驻：挂的是**壳登记的那个元素**，不是挂载时 query 出来的一个——
 *  壳会被整个换掉（进设置页），绑死旧元素就再也画不出来（见 composables/overlayTarget）。 */
const panelEl = ref(/** @type {any} */ (null))
const busyKey = ref('')

const rows = computed(() => store.engineCatalog || [])

/** 分栏次序：本地在前（不联网、不花钱，先看它）。未声明的形态排在最后。 */
const KIND_ORDER = ['local', 'cloud']

/** 按 `kind` 分栏，栏名取后端给的那半个词（"本地" → "本地引擎"）。
 *  形态只有这一处判据：清单里没有一台引擎的名字出现在前端代码里。 */
const groups = computed(() => {
  /** @type {Map<string, any>} */
  const byKind = new Map()
  for (const row of rows.value) {
    const kind = row.kind || 'local'
    if (!byKind.has(kind)) {
      byKind.set(kind, {
        kind,
        label: `${row.kind_label || kind}引擎`,
        short: row.kind_label || kind,
        rows: [],
      })
    }
    byKind.get(kind).rows.push(row)
  }
  const rank = (/** @type {string} */ kind) => {
    const index = KIND_ORDER.indexOf(kind)
    return index < 0 ? KIND_ORDER.length : index
  }
  return [...byKind.values()].sort(
    (/** @type {any} */ a, /** @type {any} */ b) => rank(a.kind) - rank(b.kind)
  )
})

/** 抬头那句：各形态几台、启用几台。两个数字都在清单里，不让用户自己数。 */
const summary = computed(() => {
  if (!rows.value.length) return ''
  const parts = groups.value.map(
    (/** @type {any} */ group) => `${group.short} ${group.rows.length} 台`
  )
  const on = rows.value.filter(/** @param {any} row */ (row) => row.enabled).length
  if (!on) return `${parts.join(' · ')}。都未启用——启用的才会出现在音色来源、生成页与生产方候选里。`
  return `${parts.join(' · ')}，启用 ${on} 台。`
})

/**
 * 未就绪且不是"只差密钥"时，把原因摆出来——只差密钥的那句在形态说明里已经说过。
 *
 * @param {any} row
 */
function showNote(row) {
  return !row.ready && !row.needs_key && Boolean(row.note)
}

/**
 * 每行第二句：这一台拿什么换什么。插件没声明 `intro` 时退回形态说明（第三方插件）。
 *
 * @param {any} row
 */
function subtitle(row) {
  return showNote(row) ? row.note : row.intro || row.kind_note || ''
}

/**
 * 模板里的箭头函数在类型检查下会被当成属性访问；转成方法。
 * @param {any} row
 * @param {boolean} value
 */
function onEnabled(row, value) {
  void setEnabled(row, value)
}

/** 行右键：只给开关这一件事，和行上的 ToggleSwitch 同一个动作。 */
/**
 * @param {any} row
 * @param {MouseEvent} event
 */
function openRowMenu(row, event) {
  openObjectMenu(
    'engine.row',
    {
      enabled: Boolean(row.enabled),
      busy: busyKey.value === row.key,
      toggle: () => setEnabled(row, !row.enabled),
    },
    { event }
  )
}

/**
 * 开关：就地生效，留在清单里。连开两台是常事，切走反而断了手。
 *
 * @param {any} row
 * @param {boolean} value
 */
async function setEnabled(row, value) {
  if (busyKey.value) return
  busyKey.value = row.key
  try {
    await (value ? actions.enableEngine(row.key) : actions.disableEngine(row.key))
  } catch (error) {
    say(String(error instanceof Error ? error.message : String(error)))
  } finally {
    busyKey.value = ''
  }
}

/**
 * @param {any} row
 */
async function configure(row) {
  store.catalogOpen = false
  await actions.openEngine(row.key)
}

function close() {
  if (busyKey.value) return
  store.catalogOpen = false
}

/**
 * Esc 走共用弹层行为：忙碌时 `close()` 自己会拦住，同一条判据不重复写。
 */
useModalA11y({ open: () => store.catalogOpen, panel: panelEl, onClose: () => close() })
</script>

<style scoped>
.catalog-card {
  width: min(660px, 100%);
  max-height: min(82vh, 860px);
}
.catalog-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 18px 18px 12px 22px;
  border-bottom: 1px solid var(--sh-line);
}
.catalog-head-main {
  flex: 1 1 auto;
  min-width: 0;
}
.catalog-title {
  margin: 0;
  font-size: 14.5px;
  font-weight: 650;
  color: var(--sh-text);
}
.catalog-note {
  margin: 4px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--sh-text-4);
}
/* 主体自己滚：分栏再长，抬头也不跟着滚出去。 */
.catalog-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 4px 10px 12px;
  overflow-y: auto;
}
.catalog-group + .catalog-group {
  margin-top: 6px;
}
/* 栏头：名字 + 一条横线 + 台数。横线只做分隔，不承担信息。 */
.catalog-group-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px 4px;
}
.catalog-group-name {
  flex: none;
  font-size: 11.5px;
  font-weight: 650;
  color: var(--sh-text-3);
}
.catalog-group-rule {
  flex: 1 1 auto;
  height: 1px;
  background: var(--sh-line-soft);
}
.catalog-group-count {
  flex: none;
  font-size: 10.5px;
  font-weight: 600;
  color: var(--sh-text-4);
}
.catalog-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.catalog-row {
  display: flex;
  align-items: center;
  gap: 11px;
  min-height: 52px;
  padding: 6px 12px;
  border-radius: var(--sh-r-md);
  transition: background var(--sh-t-fast) var(--sh-ease);
}
.catalog-row:hover {
  background: var(--sh-hover);
}
.catalog-icon {
  flex: none;
  width: 26px;
  height: 26px;
  border-radius: 6px;
  object-fit: contain;
}
.catalog-icon.is-placeholder {
  display: grid;
  place-items: center;
  background: var(--sh-chip-bg, rgba(128, 140, 160, 0.14));
  color: var(--sh-text-4);
  font-size: 11px;
}
.catalog-text {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.catalog-name {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--sh-text);
}
/* 活动标签：只在真有额度或时效时出现，常年免费的不挂——挂满就没人看了。 */
.catalog-promo {
  flex: none;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--sh-ok-soft);
  color: var(--sh-ok);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 16px;
}
.catalog-sub {
  overflow: hidden;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--sh-text-4);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.catalog-sub.is-warn {
  color: var(--sh-warn);
}
/* 停用的那一行整体压低一档：名字仍读得清，但不是当下的工作集。
   第二句不跟着压——它已经是最淡的一级，再压就只剩一团灰。 */
.catalog-row:not(.is-on) .catalog-name,
.catalog-row:not(.is-on) .catalog-icon {
  opacity: 0.62;
}
.catalog-open {
  flex: none;
  padding: 2px 4px;
  border: 0;
  border-radius: var(--sh-r-xs);
  background: transparent;
  color: var(--sh-text-3);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: color var(--sh-t-fast) var(--sh-ease);
}
.catalog-open:hover {
  color: var(--sh-accent);
}
.catalog-open:focus-visible {
  outline: 2px solid var(--sh-accent);
  outline-offset: 1px;
}
.catalog-empty {
  margin: 0;
  padding: 26px 22px 30px;
  font-size: 12.5px;
  color: var(--sh-text-3);
  text-align: center;
}
</style>
