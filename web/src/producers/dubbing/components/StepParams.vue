<template>
  <section class="wf-params" :aria-label="`${stepLabel}参数`">
    <header class="wf-params-head">
      <span class="wf-params-title">{{ stepLabel }}参数</span>
      <button
        type="button"
        class="wf-params-close"
        title="关闭"
        aria-label="关闭"
        @click="$emit('close')"
      >
        <X :size="14" :stroke-width="1.8" />
      </button>
    </header>
    <div v-if="schema" class="wf-params-body">
      <SchemaFields
        layout="rows"
        bare
        :schema="schema"
        :values="values"
        :id-prefix="`dub-step-${stepKey}`"
        :keywords="`配音 ${stepLabel}`"
      />
    </div>
    <p v-else class="wf-params-note">正在读取参数…</p>

    <footer v-if="keys.length" class="wf-params-foot">
      <button
        type="button"
        class="sh-btn is-sm is-ghost"
        :disabled="saving"
        @click="doReset"
      >恢复默认</button>
      <span v-if="dirty" class="wf-params-dirty">未保存</span>
      <button
        type="button"
        class="sh-btn is-sm is-primary"
        :disabled="saving || !dirty"
        @click="save"
      >{{ saving ? '保存中…' : '保存' }}</button>
    </footer>

    <p v-if="error" class="wf-params-error" role="alert">{{ error }}</p>
  </section>
</template>

<script setup>
// @ts-check
// 一步的参数格：字段按后端 schema 上的 `step` 归属，表单仍由宿主的
// SchemaFields 按 schema 画。这里只负责本步那几格的初值、恢复默认与保存。
import { computed, reactive, ref, watch } from 'vue'
import { X } from 'lucide-vue-next'
import SchemaFields from '../../../components/ui/SchemaFields.vue'
import { actions, store } from '../../../store'

const props = defineProps({
  stepKey: { type: String, required: true },
  stepLabel: { type: String, default: '' },
})

const emit = defineEmits(['saved', 'close'])

const values = reactive(/** @type {Record<string, any>} */ ({}))
const saving = ref(false)
const error = ref('')

const plugin = computed(
  () => (store.producers || []).find((item) => item.key === 'dubbing') || null
)

/** 本步的字段：顺序照 schema 声明，不另排。 */
const fields = computed(() =>
  Object.entries(plugin.value?.settings_schema?.properties || {}).filter(
    ([, spec]) => /** @type {any} */ (spec)?.step === props.stepKey
  )
)

const keys = computed(() => fields.value.map(([key]) => key))

/** 只留本步的字段，并去掉分组：参数格外面已经有步骤名，不再套第二层卡片。 */
const schema = computed(() => {
  if (!fields.value.length) return null
  /** @type {Record<string, any>} */
  const properties = {}
  for (const [key, spec] of fields.value) {
    const clean = { .../** @type {any} */ (spec) }
    delete clean.group
    properties[key] = clean
  }
  return { type: 'object', properties }
})

const dirty = computed(() => {
  const saved = plugin.value?.values || {}
  return keys.value.some((key) => values[key] !== saved[key])
})

/** @param {any} source */
function resetFrom(source) {
  for (const key of Object.keys(values)) delete values[key]
  const saved = source?.values || {}
  for (const key of keys.value) values[key] = saved[key]
}

watch(() => plugin.value?.values, () => {
  // 保存成功会换一份新值；用户手里的未保存改动不能被一次轮询冲掉。
  if (!dirty.value) resetFrom(plugin.value)
}, { deep: true })

watch(() => props.stepKey, () => {
  error.value = ''
  resetFrom(plugin.value)
}, { immediate: true })

// 插件清单比工作区晚到一步时，字段从「没有」变成「有几个」：
// 这一步必须补一次初值，否则 keys 有了、values 还是空的。
watch(() => keys.value.join('|'), () => resetFrom(plugin.value))

async function save() {
  if (!plugin.value) return
  saving.value = true
  error.value = ''
  try {
    const payload = /** @type {Record<string, any>} */ ({})
    for (const key of keys.value) payload[key] = values[key]
    const saved = await actions.saveProducerSettings('dubbing', payload)
    resetFrom(saved)
    emit('saved')
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure)
  } finally {
    saving.value = false
  }
}

async function doReset() {
  const properties = /** @type {Record<string, any>} */ (
    plugin.value?.settings_schema?.properties || {}
  )
  const payload = /** @type {Record<string, any>} */ ({})
  for (const key of keys.value) {
    if ('default' in (properties[key] || {})) payload[key] = properties[key].default
  }
  if (!Object.keys(payload).length) return
  saving.value = true
  error.value = ''
  try {
    const saved = await actions.saveProducerSettings('dubbing', payload)
    resetFrom(saved)
    emit('saved')
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure)
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.wf-params {
  display: flex;
  flex-direction: column;
  background: var(--sh-panel);
  border-radius: var(--sh-r-md);
  overflow: hidden;
}

.wf-params-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px 9px 14px;
  border-bottom: 1px solid var(--sh-line-soft);
}

.wf-params-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--sh-text);
}

.wf-params-close {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: var(--sh-r-xs);
  color: var(--sh-text-3);
  transition: background var(--sh-t-fast) ease, color var(--sh-t-fast) ease;
}

.wf-params-close:hover {
  background: var(--sh-chip);
  color: var(--sh-text);
}

.wf-params-close:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}

.wf-params-body {
  max-height: min(360px, 54vh);
  overflow-y: auto;
  padding: 4px 14px 8px;
}

.wf-params-body :deep(.sh-row) {
  grid-template-columns: minmax(0, 1fr);
  gap: 6px;
  padding: 10px 0;
  border-top: 1px solid var(--sh-line-soft);
}

.wf-params-body :deep(.sh-row:first-child) {
  border-top: 0;
}

.wf-params-body :deep(.sh-row-control) {
  justify-content: stretch;
  min-width: 0;
}

.wf-params-body :deep(.sh-row-title) {
  font-size: 12px;
  font-weight: 600;
  color: var(--sh-text);
}

.wf-params-body :deep(.sh-row-desc) {
  margin-top: 2px;
  font-size: 11px;
  line-height: 1.45;
  color: var(--sh-text-3);
}

.wf-params-body :deep(.sh-field) {
  width: 100%;
  min-width: 0;
  height: 32px;
  font-size: 12px;
}

.wf-params-note {
  margin: 0;
  padding: 16px 14px;
  font-size: 11.5px;
  color: var(--sh-text-4);
}

.wf-params-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 14px;
  border-top: 1px solid var(--sh-line-soft);
  background: var(--sh-field);
}

.wf-params-dirty {
  margin-left: auto;
  font-size: 10.5px;
  color: var(--sh-accent);
}

.wf-params-foot .is-primary {
  margin-left: auto;
}

.wf-params-dirty + .is-primary {
  margin-left: 0;
}

.wf-params-error {
  margin: 0;
  padding: 6px 14px 10px;
  font-size: 11px;
  color: var(--sh-danger);
  background: var(--sh-field);
}
</style>
