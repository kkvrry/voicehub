<template>
  <aside class="castbar" aria-label="角色">
    <div class="castbar-head">
      <span class="castbar-title">角色</span>
      <span class="castbar-count">{{ roles.length }} 位</span>
    </div>

    <div class="castbar-list">
      <button
        v-for="role in roles"
        :key="role.id"
        type="button"
        class="role-chip"
        :class="{ 'is-on': role.id === activeRoleId, 'is-keep': role.mode === 'original' }"
        :title="`${role.name}：${rollSummary(role)}`"
        @click="openRole(role, $event)"
      >
        <span class="role-main">
          <span class="role-name-row">
            <span class="role-name">{{ role.name }}</span>
            <span class="role-mode" :class="`is-${role.mode}`">{{ modeLabel(role.mode) }}</span>
          </span>
          <span class="role-voice" :title="voiceLabel(role)">{{ voiceLabel(role) }}</span>
        </span>
        <span class="role-count">{{ rollSummary(role) }}</span>
      </button>

      <button ref="addEl" type="button" class="role-add" @click="addOpen = true">
        <Plus :size="14" :stroke-width="1.8" />
        角色
      </button>
    </div>

    <Popover
      :open="Boolean(roleOpen)"
      :anchor="roleAnchor"
      :width="352"
      label="角色设置"
      @close="roleOpen = ''"
    >
      <template v-if="role">
        <div class="rf-head">
          <input
            class="rf-name sh-field"
            :value="role.name"
            aria-label="角色名"
            @change="onRename(role, $event)"
            @keydown.enter.prevent="blurTarget($event)"
          />
        </div>

        <div class="rf-row">
          <span class="rf-label">处理方式</span>
          <SegmentedControl
            :model-value="role.mode"
            :options="MODE_OPTIONS"
            label="处理方式"
            @update:model-value="onMode(role, $event)"
          />
        </div>

        <div v-if="role.mode === 'tts'" class="rf-row is-stack">
          <span class="rf-label">音色 <em>共 {{ roleCount(role) }} 段</em></span>
          <p class="rf-voice">{{ voiceLabel(role) }}</p>
          <p class="rf-note">在左侧音色栏点「指定」绑定。</p>
        </div>
        <div v-else-if="role.mode === 'rvc'" class="rf-row is-stack">
          <template v-if="vcEngines.length">
            <span class="rf-label">变声引擎</span>
            <select
              class="sh-field rf-select"
              :value="role.engine"
              aria-label="变声引擎"
              @change="onVcEngine(role, $event)"
            >
              <option
                v-if="hasDisabledVcEngine"
                :value="role.engine"
                disabled
              >
                {{ role.engine }}（未启用）
              </option>
              <option v-for="item in vcEngines" :key="item.key" :value="item.key">
                {{ item.label }}
              </option>
            </select>
          </template>
          <template v-if="isRefVc">
            <span class="rf-label">目标音色 <em>共 {{ roleCount(role) }} 段</em></span>
            <p class="rf-voice">{{ voiceLabel(role) }}</p>
            <p class="rf-note">在左侧音色栏点「指定」绑定本地音色样例。</p>
          </template>
          <template v-else>
            <span class="rf-label">变声音色 <em>共 {{ roleCount(role) }} 段</em></span>
            <select
              class="sh-field rf-select"
              :value="role.voice_id"
              :disabled="vcLoading"
              aria-label="变声音色"
              @change="onVoice(role, $event)"
            >
              <option value="">选择音色…</option>
              <optgroup
                v-for="group in voiceGroups"
                :key="group.category"
                :label="group.category"
              >
                <option v-for="item in group.items" :key="item.id" :value="item.id">
                  {{ item.name }}
                </option>
              </optgroup>
            </select>
            <p v-if="vcNote" class="rf-note">
              {{ vcNote }}
            </p>
          </template>
        </div>
        <p v-else class="rf-note">保留原声，不参与合成。</p>

        <p class="rf-summary">{{ rollSummary(role) }}</p>

        <footer class="rf-foot">
          <button type="button" class="sh-btn is-sm is-danger" @click="remove(role)">
            <Trash2 :size="14" :stroke-width="1.8" />
            删除角色
          </button>
          <span class="rf-hint">删除后段落归入旁白</span>
        </footer>
      </template>
    </Popover>

    <Popover
      :open="addOpen"
      :anchor="addEl"
      :width="264"
      label="新建角色"
      @close="addOpen = false"
    >
      <form class="rf-add" @submit.prevent="create">
        <label class="rf-label" for="dub-new-role">角色名</label>
        <input
          id="dub-new-role"
          v-model="newName"
          class="sh-field"
          :placeholder="`角色 ${roles.length + 1}`"
          autocomplete="off"
        />
        <div class="rf-add-actions">
          <button type="button" class="sh-btn is-sm is-ghost" @click="addOpen = false">取消</button>
          <button type="submit" class="sh-btn is-sm is-primary" :disabled="!newName.trim()">
            新建
          </button>
        </div>
      </form>
    </Popover>
  </aside>
</template>

<script setup>
// @ts-check
// 角色条：横向一排「这一段由谁来说」。角色的音色、处理方式、改名与删除都在
// 点开的同一张小卡里；工作区不再为角色单占一整列，横向空间留给字幕。
import { computed, nextTick, ref } from 'vue'
import { Plus, Trash2 } from 'lucide-vue-next'
import Popover from '../../../components/ui/Popover.vue'
import SegmentedControl from '../../../components/ui/SegmentedControl.vue'
import { store as hostStore } from '../../../store'
import {
  activeRoleId,
  createRole,
  cues,
  patchRole,
  removeRole,
  roles,
} from '../store'
import { engineVoices } from '../api'

const MODE_OPTIONS = [
  { value: 'tts', label: '配音' },
  { value: 'rvc', label: '变声' },
  { value: 'original', label: '原声' },
]

const roleOpen = ref('')
const roleAnchor = ref(/** @type {any} */ (null))
const addOpen = ref(false)
const addEl = ref(/** @type {any} */ (null))
const newName = ref('')

/** 变声引擎自己的音色清单：来自引擎设置，不入音色库，选完只存 id 与名字。 */
const vcVoices = ref(/** @type {any[]} */ ([]))
const vcReason = ref('')
const vcLoading = ref(false)
let vcLoadSeq = 0

const role = computed(
  () => roles.value.find((/** @type {any} */ item) => item.id === roleOpen.value) || null
)

/**
 * 引擎能力统一以 `engine.capabilities` 为准，兼容清单/精简结构的扁平布尔。
 *
 * @param {any} engine
 */
function canVc(engine) {
  return Boolean(engine?.capabilities?.voice_conversion ?? engine?.can_vc)
}

/** @param {any} engine */
function usesReferenceAudio(engine) {
  return Boolean(engine?.capabilities?.reference_audio ?? engine?.uses_reference_audio)
}

/** 已启用且声明了声音转换能力的引擎（数据驱动，不写具体引擎名）。 */
const vcEngines = computed(() =>
  (hostStore.engines || []).filter(
    (/** @type {any} */ item) => item.enabled !== false && canVc(item)
  )
)

/** @param {string} key */
function vcEngineOf(key) {
  return (hostStore.engines || []).find(
    (/** @type {any} */ item) => item.key === key
  )
}

const activeVcEngine = computed(() => {
  const key = String(role.value?.engine || '')
  return vcEngineOf(key) || vcEngines.value[0] || null
})

/** 零样本变声引擎（如 CosyVoice3）直接复用音色库本地样例，不走平台清单下拉。 */
const isRefVc = computed(() => usesReferenceAudio(activeVcEngine.value))

/** 角色上存的变声引擎目前未启用：在下拉里保留一条只读占位，避免出现空白选中态。 */
const hasDisabledVcEngine = computed(() => {
  const key = String(role.value?.engine || '')
  return Boolean(key) && !vcEngines.value.some((/** @type {any} */ item) => item.key === key)
})

const voiceGroups = computed(() => {
  const groups = new Map()
  for (const item of vcVoices.value) {
    const key = item.category || '音色'
    if (!groups.has(key)) groups.set(key, { category: key, items: [] })
    groups.get(key).items.push(item)
  }
  return [...groups.values()]
})

const vcNote = computed(() => {
  if (vcLoading.value) return '正在读取音色…'
  if (!vcVoices.value.length) {
    const label = activeVcEngine.value?.label || '变声引擎'
    return vcReason.value || `请到「引擎 → ${label}」配置音色目录`
  }
  return ''
})

/** @param {string} mode */
function modeLabel(mode) {
  if (mode === 'tts') return '配音'
  if (mode === 'rvc') return '变声'
  return '原声'
}

/** @param {any} role */
async function loadVoices(role) {
  const engineKey = String(role?.engine || activeVcEngine.value?.key || '')
  if (!engineKey) {
    vcVoices.value = []
    vcReason.value = '请先在「引擎」页启用一台支持声音转换的引擎'
    vcLoading.value = false
    return
  }
  const seq = ++vcLoadSeq
  vcLoading.value = true
  vcReason.value = ''
  try {
    const data = await engineVoices(engineKey)
    if (seq !== vcLoadSeq) return
    vcVoices.value = data?.items || []
    vcReason.value = data?.ok ? '' : String(data?.reason || '')
  } catch (error) {
    if (seq !== vcLoadSeq) return
    vcVoices.value = []
    vcReason.value = String(/** @type {any} */ (error)?.message || error)
  } finally {
    if (seq === vcLoadSeq) vcLoading.value = false
  }
}

/** @param {any} role */
function mine(role) {
  return cues.value.filter(
    (/** @type {any} */ cue) => (cue.role_id || roles.value[0]?.id) === role.id
  )
}

/** @param {any} role */
function roleCount(role) {
  return mine(role).length
}

/** @param {any} role */
function rollSummary(role) {
  const list = mine(role)
  if (!role || role.mode === 'original') return `${list.length} 段 · 原声`
  if (!role.voice_id) return `${list.length} 段 · 未选音色`
  const ready = list.filter(
    (/** @type {any} */ cue) => cue.dub && cue.audio && cue.state === 'ready'
  ).length
  const verb = role.mode === 'rvc' ? '已变声' : '已配音'
  return `${list.length} 段 · ${ready} ${verb}`
}

/** @param {any} role */
function voiceLabel(role) {
  if (!role || role.mode === 'original') return '保留原声'
  if (!role.voice_id) return '未选音色'
  return role.voice_name || `${role.engine} / ${role.voice_id}`
}

/** @param {any} role @param {MouseEvent} event */
function openRole(role, event) {
  roleAnchor.value = event.currentTarget
  roleOpen.value = roleOpen.value === role.id ? '' : role.id
  if (role.mode === 'rvc' && !usesReferenceAudio(vcEngineOf(String(role.engine || '')))) {
    void loadVoices(role)
  }
}

/** @param {any} role @param {Event} event */
async function onRename(role, event) {
  const target = /** @type {HTMLInputElement | null} */ (event.target)
  const name = String(target?.value || '').trim()
  if (!name || name === role.name) return
  await patchRole(role, { name })
}

/** @param {Event} event */
function blurTarget(event) {
  /** @type {HTMLInputElement | null} */ (event.target)?.blur()
}

/** @param {any} role @param {any} value */
async function onMode(role, value) {
  const mode = String(value)
  if (mode === role.mode) return
  const updated = await patchRole(role, { mode })
  // 切到变声且当前变声引擎有内置/目录音色清单时拉一份供下拉挑选。
  if (
    mode === 'rvc' &&
    updated &&
    !usesReferenceAudio(vcEngineOf(String(updated.engine || '')))
  ) {
    void loadVoices(updated)
  }
}

/** @param {any} role @param {Event} event */
async function onVcEngine(role, event) {
  const target = /** @type {HTMLSelectElement | null} */ (event.target)
  const engine = String(target?.value || '')
  if (!engine || engine === role.engine) return
  const updated = await patchRole(role, { engine })
  if (updated && !usesReferenceAudio(vcEngineOf(engine))) {
    void loadVoices(updated)
  } else {
    vcVoices.value = []
    vcReason.value = ''
  }
}

/** @param {any} role @param {Event} event */
async function onVoice(role, event) {
  const target = /** @type {HTMLSelectElement | null} */ (event.target)
  const id = String(target?.value || '')
  const found = vcVoices.value.find((/** @type {any} */ item) => item.id === id)
  await patchRole(role, { voice_id: id, voice_name: found?.name || id })
}

async function create() {
  const value = newName.value.trim()
  if (!value) return
  const created = await createRole(value)
  if (created) {
    newName.value = ''
    addOpen.value = false
    await nextTick()
    roleOpen.value = created.id
  }
}

/** @param {any} role */
async function remove(role) {
  if (!window.confirm(`删除角色「${role.name}」？它名下的段落会退回旁白。`)) return
  roleOpen.value = ''
  await removeRole(role)
}
</script>

<style scoped>
.castbar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  margin: 0 22px 10px;
  padding: 7px 10px;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-md);
  background: var(--sh-panel);
  box-shadow: var(--sh-shadow-1);
}

.castbar-head {
  flex: none;
  display: flex;
  align-items: baseline;
  gap: 7px;
  max-width: 238px;
  padding-right: 10px;
  border-right: 1px solid var(--sh-line-soft);
}

.castbar-title {
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--sh-text-3);
}

.castbar-count {
  font-size: 10.5px;
  color: var(--sh-text-4);
}

.castbar-list {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
}

.castbar-list::-webkit-scrollbar { display: none; }

.role-chip {
  flex: none;
  display: flex;
  align-items: center;
  gap: 7px;
  max-width: 230px;
  height: 42px;
  padding: 4px 9px 4px 8px;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-xs);
  background: var(--sh-field);
  text-align: left;
}

.role-chip:hover {
  border-color: var(--sh-accent-ring);
  background: var(--sh-hover);
}

.role-chip.is-on {
  border-color: var(--sh-accent);
  background: var(--sh-accent-soft);
}

.role-chip.is-keep { opacity: 0.82; }

.role-main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.role-name-row {
  display: flex;
  align-items: baseline;
  gap: 5px;
  min-width: 0;
}

.role-name {
  max-width: 108px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 600;
  color: var(--sh-text);
}

.role-mode {
  flex: none;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--sh-chip);
  color: var(--sh-text-3);
  font-size: 9.5px;
  font-weight: 600;
  line-height: 15px;
}

.role-mode.is-tts {
  background: var(--sh-accent-soft);
  color: var(--sh-accent);
}

.role-mode.is-rvc {
  background: var(--sh-ok-soft);
  color: var(--sh-ok);
}

.role-voice {
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10px;
  color: var(--sh-text-4);
}

.role-count {
  flex: none;
  margin-left: 2px;
  font-size: 10px;
  color: var(--sh-text-4);
  font-variant-numeric: tabular-nums;
}

.role-add {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 30px;
  padding: 0 10px;
  border: 1px dashed var(--sh-line);
  border-radius: 999px;
  color: var(--sh-text-3);
  font-size: 11.5px;
}

.role-add:hover {
  border-color: var(--sh-accent-ring);
  color: var(--sh-accent);
  background: var(--sh-accent-soft);
}

.rf-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.rf-name {
  flex: 1;
  min-width: 0;
  height: 30px;
  font-weight: 600;
}

.rf-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
}

.rf-row.is-stack {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
}

.rf-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--sh-text-3);
}

.rf-label em {
  margin-left: 5px;
  font-style: normal;
  font-weight: 400;
  color: var(--sh-text-4);
}

.rf-voice {
  margin: 0;
  padding: 6px 8px;
  border-radius: var(--sh-r-xs);
  background: var(--sh-field);
  font-size: 11.5px;
  color: var(--sh-text-2);
  word-break: break-all;
}

/* 变声音色：引擎自带清单通常只有几十条，原生下拉够用，也省得再养一个弹层。 */
.rf-select {
  width: 100%;
  min-width: 0;
}

.rf-note {
  margin: 8px 0 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--sh-text-4);
}

.rf-summary {
  margin: 11px 0 0;
  padding-top: 9px;
  border-top: 1px solid var(--sh-line-soft);
  font-size: 11px;
  color: var(--sh-text-3);
  font-variant-numeric: tabular-nums;
}

.rf-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}

.rf-hint {
  min-width: 0;
  font-size: 10px;
  color: var(--sh-text-4);
  line-height: 1.4;
}

.rf-add {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.rf-add input { height: 30px; }

.rf-add-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 3px;
}
</style>
