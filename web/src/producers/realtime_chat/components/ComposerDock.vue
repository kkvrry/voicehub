<template>
  <!-- 底部居中悬浮输入栏：语音图标、浅浅的输入框与模型选择收成一条轻薄雾面胶囊，不挡人物与场景。 -->
  <div class="rc-dock">
    <div v-if="state.chatError || state.liveText || busyHint" class="rc-dock-meta">
      <div v-if="state.chatError" class="rc-dock-pill is-error" role="alert">
        <AlertCircle :size="14" :stroke-width="1.8" aria-hidden="true" />
        <span>{{ state.chatError }}</span>
      </div>
      <div v-if="state.liveText" class="rc-dock-pill is-live">
        <span class="rc-dock-live-dot" aria-hidden="true" />
        <span>{{ state.liveText }}</span>
      </div>
      <div v-else-if="busyHint" class="rc-dock-pill">
        <span>{{ busyHint }}</span>
      </div>
    </div>

    <div
      class="rc-dock-bar"
      :class="{
        'is-active': Boolean(state.draft.trim()) || Boolean(state.listening) || modelOpen,
        'is-listening': state.listening === 'listening',
      }"
    >
      <button
        type="button"
        class="rc-mic"
        :class="{
          'is-on': state.listening === 'listening',
          'is-hearing': state.micSpeaking,
        }"
        :disabled="!hostStore.asr?.ready || state.listening === 'connecting'"
        :title="listenTitle"
        :aria-label="state.listening === 'listening' ? '停止语音对话' : '开始语音对话'"
        @click="listenToggle"
      >
        <Loader2
          v-if="state.listening === 'connecting'"
          class="rc-spin"
          :size="16"
          :stroke-width="1.8"
        />
        <Mic v-else :size="16" :stroke-width="1.8" />
      </button>

      <textarea
        ref="inputEl"
        v-model="state.draft"
        class="rc-input"
        rows="1"
        maxlength="1000"
        placeholder="说点什么，或点麦克风语音对话…"
        aria-label="输入对话内容"
        @keydown.enter.exact="onEnter"
        @input="autosize"
      />

      <!-- 模型选择：紧凑胶囊，向上展开，不占用画面视线。 -->
      <span ref="modelWrapEl" class="rc-model-wrap">
        <button
          type="button"
          class="rc-model"
          :class="{ 'is-open': modelOpen, 'is-warn': Boolean(providerNote()) }"
          :title="modelFullHint()"
          aria-label="选择对话模型"
          aria-haspopup="dialog"
          :aria-expanded="modelOpen"
          @click="toggleModel"
        >
          <Cpu :size="14" :stroke-width="1.8" aria-hidden="true" />
          <span class="rc-model-name">{{ modelHint() }}</span>
        </button>
        <Transition name="rc-menu">
          <div v-if="modelOpen" class="rc-model-pop" role="dialog" aria-label="对话模型">
            <label class="rc-field is-flat">
              <span>服务</span>
              <select
                :value="state.data?.llm_provider || ''"
                class="sh-field"
                @change="onProviderChange"
              >
                <option value="">默认 · {{ defaultProviderLabel }}</option>
                <option v-for="item in providers" :key="item.key" :value="item.key">
                  {{ item.label }}{{ item.ready ? '' : '（未就绪）' }}
                </option>
              </select>
            </label>
            <label class="rc-field is-flat">
              <span>模型</span>
              <select
                v-if="models.length"
                :value="state.data?.llm_model || ''"
                class="sh-field"
                @change="onModelChange"
              >
                <option value="">服务默认模型</option>
                <option v-for="item in models" :key="item.id" :value="item.id">
                  {{ item.label || item.id }}
                </option>
              </select>
              <input
                v-else
                class="sh-field"
                :value="state.data?.llm_model || ''"
                placeholder="留空使用服务配置的模型"
                autocomplete="off"
                @input="onModelInput"
              />
            </label>
            <p v-if="state.modelsBusy" class="rc-note">读取模型清单…</p>
            <p v-else-if="state.modelsReason" class="rc-note">{{ state.modelsReason }}</p>
            <p v-if="providerNote()" class="rc-note is-warn">{{ providerNote() }}</p>
          </div>
        </Transition>
      </span>

      <button
        type="button"
        class="rc-send"
        :disabled="!canSend"
        :title="canSend ? '发送（Enter）' : '先写一句'"
        aria-label="发送"
        @click="sendDraft"
      >
        <Loader2 v-if="state.busy === 'thinking'" class="rc-spin" :size="16" :stroke-width="1.8" />
        <ArrowUp v-else :size="16" :stroke-width="1.8" />
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { AlertCircle, ArrowUp, Cpu, Loader2, Mic } from 'lucide-vue-next'
import { store as hostStore } from '../../../store'
import {
  listenToggle,
  modelFullHint,
  modelHint,
  providerNote,
  sendDraft,
  session,
  setModel,
  setProvider,
  state,
  syncModels,
} from '../store'
import type { Character, LlmModel, LlmProvider } from '../types'

const props = defineProps<{
  char: Character
  modelOpen: boolean
}>()

const emit = defineEmits<{
  'update:modelOpen': [value: boolean]
  openModel: []
}>()

const inputEl = ref<HTMLTextAreaElement | null>(null)
const modelWrapEl = ref<HTMLElement | null>(null)

const providers = computed(() => state.providers as LlmProvider[])
const models = computed(() => state.models as LlmModel[])
const canSend = computed(() => Boolean(props.char && state.draft.trim() && !state.busy))

const defaultProviderLabel = computed(() => {
  const key = hostStore.llm?.key || ''
  const found = providers.value.find((item) => item.key === key)
  return found?.label || '宿主默认'
})

/** 输入框右下的那句话：正在发生的事优先，其次才是模型名。 */
const busyHint = computed(() => {
  if (state.busy === 'thinking') return '正在想…'
  if (state.busy === 'speaking') return '正在合成语音…'
  if (state.listening === 'connecting') return '正在打开麦克风…'
  if (state.listening === 'listening') {
    return state.micSpeaking ? '在听你说…' : '麦克风开着，说完一句自动发送'
  }
  return ''
})

/** 「对话」按钮的悬浮说明：没配引擎说去哪儿配，开着说怎么停。 */
const listenTitle = computed(() => {
  if (!hostStore.asr?.ready) return '先去「引擎 → 识别」配一档'
  if (state.listening === 'listening') return '麦克风常开，说完一段自动发送；点这里停止'
  return '麦克风常开，说完一段自动发送'
})

function toggleModel() {
  const next = !props.modelOpen
  emit('openModel')
  emit('update:modelOpen', next)
  if (next) void syncModels()
}

function onDocPointer(event: PointerEvent) {
  const target = event.target as Node | null
  if (props.modelOpen && !(target && modelWrapEl.value?.contains(target))) {
    emit('update:modelOpen', false)
  }
}

function autosize() {
  const el = inputEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 132)}px`
}

/** Enter 发送；输入法组字期间的 Enter 是确认候选词，不能当发送。 */
function onEnter(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  sendDraft()
}

function onProviderChange(event: Event) {
  setProvider((event.target as HTMLSelectElement).value)
}

function onModelChange(event: Event) {
  setModel((event.target as HTMLSelectElement).value)
}

function onModelInput(event: Event) {
  setModel((event.target as HTMLInputElement).value)
}

watch(
  () => session.value?.id,
  async () => {
    await nextTick()
    autosize()
  }
)

watch(
  () => state.focusTick,
  async () => {
    await nextTick()
    inputEl.value?.focus()
  }
)

/** 发送清空草稿后把输入框高度收回到单行。 */
watch(
  () => state.draft,
  (val) => {
    if (!val && inputEl.value) inputEl.value.style.height = ''
  }
)

onMounted(() => {
  window.addEventListener('pointerdown', onDocPointer)
})

onBeforeUnmount(() => {
  window.removeEventListener('pointerdown', onDocPointer)
})

defineExpose({
  focusInput: () => inputEl.value?.focus(),
})
</script>

<style scoped>
/* ---- 居中悬浮输入栏（浅浅的对话框 + 语音 + 模型） ------------------ */

.rc-dock {
  position: absolute;
  bottom: 20px;
  left: calc((100% - var(--rc-history-w, 0px)) / 2);
  z-index: 4;
  display: flex;
  width: min(560px, calc(100% - var(--rc-history-w, 0px) - 36px));
  flex-direction: column;
  align-items: center;
  gap: var(--sh-gap-2);
  pointer-events: none;
  transform: translateX(-50%);
  transition: left var(--sh-t-slow) var(--sh-ease), width var(--sh-t-slow) var(--sh-ease);
}

.rc-dock-meta {
  display: flex;
  max-width: 100%;
  flex-direction: column;
  align-items: center;
  gap: var(--sh-gap-1);
}

.rc-dock-pill {
  display: inline-flex;
  max-width: 100%;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border: 1px solid color-mix(in srgb, var(--sh-media-text) 14%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--sh-media-bg) 42%, transparent);
  color: color-mix(in srgb, var(--sh-media-text) 86%, transparent);
  font-size: 12px;
  line-height: 1.45;
  backdrop-filter: blur(12px);
  pointer-events: auto;
}

.rc-dock-pill span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rc-dock-pill.is-error {
  border-color: color-mix(in srgb, var(--sh-danger) 42%, transparent);
  background: color-mix(in srgb, var(--sh-media-bg) 56%, var(--sh-danger) 14%);
  color: var(--rc-danger);
}

.rc-dock-pill.is-live {
  border-color: color-mix(in srgb, var(--sh-accent) 42%, transparent);
  color: var(--rc-ink);
}

.rc-dock-live-dot {
  width: 6px;
  height: 6px;
  flex: none;
  border-radius: 50%;
  background: var(--sh-accent);
  animation: rc-mic-pulse 1.1s ease-in-out infinite;
}

.rc-dock-bar {
  display: flex;
  width: 100%;
  align-items: flex-end;
  gap: var(--sh-gap-2);
  padding: 6px 8px;
  border: 1px solid color-mix(in srgb, var(--sh-media-text) 16%, transparent);
  border-radius: 26px;
  background: color-mix(in srgb, var(--sh-media-bg) 26%, transparent);
  box-shadow:
    0 12px 34px color-mix(in srgb, var(--sh-media-bg) 24%, transparent),
    inset 0 1px 0 color-mix(in srgb, var(--sh-media-text) 14%, transparent);
  opacity: 0.82;
  pointer-events: auto;
  backdrop-filter: blur(14px) saturate(1.14);
  transition: opacity var(--sh-t) var(--sh-ease), background var(--sh-t) var(--sh-ease),
    border-color var(--sh-t) var(--sh-ease), box-shadow var(--sh-t) var(--sh-ease);
}

.rc-dock-bar:hover,
.rc-dock-bar:focus-within,
.rc-dock-bar.is-active {
  opacity: 1;
  border-color: color-mix(in srgb, var(--sh-media-text) 28%, transparent);
  background: color-mix(in srgb, var(--sh-media-bg) 44%, transparent);
  box-shadow:
    0 14px 38px color-mix(in srgb, var(--sh-media-bg) 34%, transparent),
    inset 0 1px 0 color-mix(in srgb, var(--sh-media-text) 20%, transparent);
}

.rc-dock-bar.is-listening {
  border-color: color-mix(in srgb, var(--sh-accent) 52%, transparent);
}

.rc-mic {
  display: grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 50%;
  background: color-mix(in srgb, var(--sh-media-text) 8%, transparent);
  color: color-mix(in srgb, var(--sh-media-text) 78%, transparent);
  cursor: pointer;
  transition: color var(--sh-t) var(--sh-ease), background var(--sh-t) var(--sh-ease),
    border-color var(--sh-t) var(--sh-ease), box-shadow var(--sh-t) var(--sh-ease);
}

.rc-mic:hover:not(:disabled) {
  background: color-mix(in srgb, var(--sh-media-text) 16%, transparent);
  color: var(--rc-ink);
}

.rc-mic:disabled {
  cursor: not-allowed;
  opacity: 0.42;
}

.rc-mic.is-on {
  border-color: color-mix(in srgb, var(--sh-accent) 56%, transparent);
  background: color-mix(in srgb, var(--sh-accent) 24%, transparent);
  color: var(--rc-ink);
}

.rc-mic.is-hearing {
  background: color-mix(in srgb, var(--sh-accent) 36%, transparent);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--sh-accent) 22%, transparent);
  color: var(--rc-ink);
}

.rc-mic.is-hearing :where(svg) {
  animation: rc-mic-pulse 1.1s ease-in-out infinite;
}

.rc-mic:focus-visible,
.rc-model:focus-visible,
.rc-send:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}

@keyframes rc-mic-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}

.rc-input {
  flex: 1;
  min-width: 0;
  min-height: 34px;
  max-height: 108px;
  padding: 6px 4px;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--rc-ink);
  font: inherit;
  font-size: 14px;
  line-height: 1.55;
  resize: none;
  scrollbar-width: thin;
  text-shadow: 0 1px 12px color-mix(in srgb, var(--sh-media-bg) 78%, transparent);
}

.rc-input::placeholder {
  color: color-mix(in srgb, var(--sh-media-text) 56%, transparent);
}

.rc-send {
  display: grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid transparent;
  border-radius: 50%;
  background: var(--sh-accent);
  color: var(--sh-accent-contrast);
  cursor: pointer;
  transition: filter var(--sh-t) var(--sh-ease), opacity var(--sh-t) var(--sh-ease),
    background var(--sh-t) var(--sh-ease);
}

.rc-send:hover:not(:disabled) {
  filter: brightness(1.06);
}

.rc-send:disabled {
  background: color-mix(in srgb, var(--sh-media-text) 14%, transparent);
  color: color-mix(in srgb, var(--sh-media-text) 46%, transparent);
  cursor: default;
}

/* 对话模型：收在输入栏右侧的一枚紧凑胶囊，向上展开。 */
.rc-model-wrap {
  position: relative;
  display: inline-flex;
  flex: none;
  align-items: center;
}

.rc-model {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 152px;
  height: 30px;
  margin-bottom: 2px;
  padding: 0 10px;
  border: 1px solid color-mix(in srgb, var(--sh-media-text) 12%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--sh-media-text) 7%, transparent);
  color: color-mix(in srgb, var(--sh-media-text) 76%, transparent);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: color var(--sh-t) var(--sh-ease), background var(--sh-t) var(--sh-ease),
    border-color var(--sh-t) var(--sh-ease);
}

.rc-model:hover,
.rc-model.is-open {
  border-color: color-mix(in srgb, var(--sh-media-text) 24%, transparent);
  background: color-mix(in srgb, var(--sh-media-text) 14%, transparent);
  color: var(--rc-ink);
}

.rc-model.is-warn {
  border-color: color-mix(in srgb, var(--sh-warn) 38%, transparent);
  color: var(--rc-warm);
}

.rc-model-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rc-model-pop {
  position: absolute;
  right: 0;
  bottom: calc(100% + 12px);
  z-index: 6;
  display: flex;
  width: 280px;
  flex-direction: column;
  gap: var(--sh-gap-2);
  padding: 13px 14px 11px;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-md);
  background: var(--sh-panel);
  box-shadow: var(--sh-shadow-2);
}

.rc-field {
  display: block;
  margin-bottom: var(--sh-gap-3);
}

.rc-field.is-flat {
  margin-bottom: 0;
}

.rc-field > span {
  display: block;
  margin-bottom: 5px;
  color: var(--sh-text-3);
  font-size: 11.5px;
}

.rc-note {
  margin: 6px 0 0;
  color: var(--sh-text-4);
  font-size: 11.5px;
  line-height: 1.55;
}

.rc-note.is-warn {
  color: var(--sh-warn);
}

.rc-model-pop .rc-note {
  margin: 0;
  color: var(--sh-text-3);
}

.rc-model-pop .rc-note.is-warn {
  color: var(--sh-warn);
}

.rc-menu-enter-active,
.rc-menu-leave-active {
  transition: opacity 0.16s var(--sh-ease), transform 0.18s var(--sh-ease);
}

.rc-menu-enter-from,
.rc-menu-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

.rc-spin {
  animation: rc-spin 0.9s linear infinite;
}

@keyframes rc-spin {
  to {
    transform: rotate(360deg);
  }
}

@container room (max-width: 640px) {
  .rc-dock {
    bottom: 14px;
    width: calc(100% - 28px);
  }

  .rc-model-name {
    display: none;
  }

  .rc-model {
    width: 30px;
    padding: 0;
    justify-content: center;
  }

  .rc-model-pop {
    right: -40px;
    width: min(270px, calc(100vw - 40px));
  }
}

@container room (min-width: 1400px) {
  .rc-dock {
    bottom: 26px;
    width: min(600px, calc(100% - var(--rc-history-w, 0px) - 48px));
  }
}
</style>
