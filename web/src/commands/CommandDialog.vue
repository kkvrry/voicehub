<template>
  <Teleport :to="overlayTarget">
    <Transition name="vh-modal">
      <div v-if="state.open" class="vh-root" @click.self="close">
        <div
          ref="panelEl"
          class="vh-modal sh-dialog cmd-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="vh-command-title"
          tabindex="-1"
        >
          <header class="sh-dialog-head">
            <h2 id="vh-command-title" class="sh-dialog-title">{{ state.title }}</h2>
            <button class="sh-btn is-icon" title="关闭" aria-label="关闭" @click="close">
              <X :size="16" :stroke-width="1.8" />
            </button>
          </header>

          <div class="sh-dialog-body">
            <p v-if="state.note" class="cmd-note">{{ state.note }}</p>

            <div v-for="field in state.fields" :key="field.key" class="cmd-field">
              <label
                v-if="field.widget !== 'chips'"
                class="cmd-label"
                :for="fieldId(field)"
              >{{ field.label }}</label>
              <span v-else class="cmd-label">{{ field.label }}</span>

              <select
                v-if="field.widget === 'select'"
                :id="fieldId(field)"
                v-model="state.values[field.key]"
                class="sh-field"
                :aria-label="field.label"
                @change="state.error = ''"
              >
                <option value="">{{ field.placeholder || `选择${field.label}` }}</option>
                <option v-for="opt in field.options || []" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>

              <div
                v-else-if="field.widget === 'chips'"
                class="cmd-chips"
                role="radiogroup"
                :aria-label="field.label"
              >
                <button
                  v-for="opt in field.options || []"
                  :key="opt.value"
                  type="button"
                  class="sh-btn is-ghost cmd-chip"
                  :class="{ 'is-on': state.values[field.key] === opt.value }"
                  role="radio"
                  :aria-checked="state.values[field.key] === opt.value"
                  :title="opt.title || opt.hint || opt.label"
                  @click="pick(field.key, opt.value)"
                >
                  {{ opt.label }}
                </button>
              </div>

              <input
                v-else
                :id="fieldId(field)"
                v-model="state.values[field.key]"
                class="sh-field"
                type="text"
                :maxlength="field.maxlength || 60"
                :placeholder="field.placeholder || ''"
                :aria-label="field.label"
                autocomplete="off"
                @input="state.error = ''"
                @keydown.enter.prevent="submit"
              />
            </div>

            <p v-if="state.error" class="cmd-error" role="alert">{{ state.error }}</p>
          </div>

          <footer class="sh-dialog-foot">
            <span v-if="footerHint" class="cmd-hint">{{ footerHint }}</span>
            <span class="cmd-spacer" />
            <ActionButton @click="close">取消</ActionButton>
            <ActionButton
              :variant="state.danger ? 'danger' : 'primary'"
              :disabled="!ready"
              @click="submit"
            >
              {{ state.confirmLabel }}
            </ActionButton>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
// @ts-check
import { computed, ref } from 'vue'
import { X } from 'lucide-vue-next'
import { overlayTarget } from '../composables/overlayTarget'
import { useModalA11y } from '../composables/modalA11y'
import ActionButton from '../components/ui/ActionButton.vue'
import {
  closeCommandDialog,
  commandDialog as state,
  submitCommandDialog,
} from './dialog'

const panelEl = ref(/** @type {HTMLElement | null} */ (null))

/** 必填项都有实值才能点确认：空白串不算填了。 */
const ready = computed(() =>
  state.fields.every(
    (field) => !field.required || Boolean(String(state.values[field.key] ?? '').trim())
  )
)

/** 胶囊组当前选中项的说明，摆在底栏左侧（如头像来源适合抓哪类角色）。 */
const footerHint = computed(() => {
  for (const field of state.fields) {
    if (field.widget !== 'chips') continue
    const options = /** @type {any[]} */ (field.options || [])
    const found = options.find((opt) => opt.value === state.values[field.key])
    if (found?.hint) return found.hint
  }
  return ''
})

/** @param {any} field */
function fieldId(field) {
  return `vh-command-${field.key}`
}

/** @param {string} key @param {string} value */
function pick(key, value) {
  state.values[key] = value
  state.error = ''
}

function close() {
  closeCommandDialog()
}

function submit() {
  if (!ready.value) return
  void submitCommandDialog()
}

useModalA11y({
  open: () => state.open,
  panel: panelEl,
  onClose: () => close(),
})
</script>

<style scoped>
.cmd-dialog {
  width: min(520px, 100%);
}
.cmd-note {
  margin: 0 0 14px;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--sh-text-3);
}
.cmd-field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.cmd-field + .cmd-field {
  margin-top: 12px;
}
.cmd-label {
  font-size: 11.8px;
  font-weight: 600;
  color: var(--sh-text-3);
}
.cmd-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cmd-chip {
  height: 27px;
  padding: 0 11px;
  border-radius: 999px;
  font-size: 12px;
}
.cmd-chip.is-on {
  color: var(--sh-accent);
  border-color: var(--sh-accent);
  background: var(--sh-accent-soft);
}
.cmd-hint {
  font-size: 11.8px;
  color: var(--sh-text-4);
}
.cmd-spacer {
  flex: 1;
}
.cmd-error {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--sh-danger);
}
</style>
