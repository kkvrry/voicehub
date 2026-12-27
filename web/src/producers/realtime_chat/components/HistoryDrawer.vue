<template>
  <!-- 右侧精简历史抽屉：呼出直接显示对话列表，点选某段对话直接查看消息详情。 -->
  <Transition name="rc-history">
    <aside v-if="char && open" ref="historyEl" class="rc-history" aria-label="历史对话">
      <header class="rc-history-head">
        <button
          v-if="view === 'messages'"
          type="button"
          class="rc-tool is-icon"
          title="返回对话列表"
          aria-label="返回对话列表"
          @click="emit('update:view', 'list')"
        >
          <ArrowLeft :size="14" :stroke-width="1.8" />
        </button>
        <div class="rc-history-title">
          <h2>{{ view === 'list' ? '历史对话' : sessionTitle() }}</h2>
          <span class="rc-history-meta">
            {{ view === 'list' ? `${sessions.length} 个` : `${sessionCount()} 条` }}
          </span>
        </div>
        <div class="rc-history-acts">
          <button
            type="button"
            class="rc-tool is-icon"
            title="新建对话"
            aria-label="新建对话"
            @click="onNewSession"
          >
            <Plus :size="14" :stroke-width="1.8" />
          </button>
          <button
            type="button"
            class="rc-tool is-icon"
            :title="isFullscreen ? '退出全屏' : '全屏'"
            :aria-label="isFullscreen ? '退出全屏' : '全屏'"
            @click="emit('toggleFullscreen')"
          >
            <Minimize2 v-if="isFullscreen" :size="14" :stroke-width="1.8" />
            <Maximize2 v-else :size="14" :stroke-width="1.8" />
          </button>
          <button
            type="button"
            class="rc-tool is-icon"
            title="收起历史对话"
            aria-label="收起历史对话"
            @click="close"
          >
            <X :size="14" :stroke-width="1.8" />
          </button>
        </div>
      </header>

      <!-- 直接展示对话列表：不再嵌套在二级按钮里。 -->
      <div v-if="view === 'list'" class="rc-toc-body">
        <div
          v-for="row in orderedSessions"
          :key="row.id"
          class="rc-toc-row"
          :class="{ 'is-active': row.id === current?.id }"
        >
          <button type="button" class="rc-toc-main" @click="openSession(row.id)">
            <span class="rc-toc-title">{{ sessionTitle(row) }}</span>
            <span class="rc-toc-sub">
              {{ sessionDate(row.created) }} · {{ sessionCount(row) }} 条
              <template v-if="row.id === current?.id"> · 当前</template>
            </span>
          </button>
          <div v-if="confirmId === row.id" class="rc-toc-confirm">
            <button
              type="button"
              class="rc-danger"
              :disabled="Boolean(state.busy)"
              @click="dropSession(row.id)"
            >
              删除
            </button>
            <button type="button" @click="confirmId = ''">取消</button>
          </div>
          <button
            v-else
            type="button"
            class="rc-toc-del"
            :disabled="Boolean(state.busy)"
            title="删除对话"
            aria-label="删除对话"
            @click="confirmId = row.id"
          >
            <Trash2 :size="14" :stroke-width="1.8" />
          </button>
        </div>
      </div>

      <!-- 选中某段对话后的消息流。 -->
      <div v-else ref="chatEl" class="rc-script">
        <template v-if="messages.length">
          <div class="rc-stamp">{{ sessionDate(current?.created) }}</div>
          <div
            v-for="(message, index) in messages"
            :key="message.id"
            class="rc-line"
            :class="[
              message.role,
              {
                'is-error': message.error,
                'is-playing': message.id === state.speakingId,
              },
            ]"
          >
            <span v-if="speakerOf(index)" class="rc-who">{{ speakerOf(index) }}</span>
            <p class="rc-said">{{ message.text }}</p>
            <div v-if="hasAudioActs(message)" class="rc-line-acts">
              <button
                v-if="message.audio_url"
                type="button"
                class="rc-mini"
                :class="{ 'is-on': message.id === state.speakingId }"
                title="播放这一句"
                aria-label="播放这一句"
                @click="playMessage(message)"
              >
                <Play :size="12" :stroke-width="1.8" fill="currentColor" />
              </button>
              <button
                v-else
                type="button"
                class="rc-mini"
                :disabled="Boolean(state.synthesizingId)"
                title="合成这一句"
                aria-label="合成这一句"
                @click="retryAudio(message)"
              >
                <Loader2
                  v-if="message.id === state.synthesizingId"
                  class="rc-spin"
                  :size="12"
                  :stroke-width="1.8"
                />
                <Volume2 v-else :size="12" :stroke-width="1.8" />
              </button>
              <span v-if="state.synthesizingId === message.id" class="rc-tag">合成中</span>
              <span v-else-if="message.audio_error" class="rc-tag is-warn" :title="message.audio_error">
                无语音
              </span>
            </div>
            <span
              v-else-if="message.audio_error"
              class="rc-tag is-warn"
              :title="message.audio_error"
            >
              无语音
            </span>
          </div>

          <div v-if="state.busy === 'thinking'" class="rc-typing" role="status">
            <i /><i /><i />
          </div>
        </template>

        <div v-else class="rc-blank">
          <p class="rc-blank-line">暂无聊天记录</p>
        </div>

        <div v-if="state.liveText" class="rc-line user is-live">
          <span class="rc-who">你</span>
          <p class="rc-said">{{ state.liveText }}</p>
        </div>
      </div>
    </aside>
  </Transition>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowLeft,
  Loader2,
  Maximize2,
  Minimize2,
  Play,
  Plus,
  Trash2,
  Volume2,
  X,
} from 'lucide-vue-next'
import {
  messages,
  newSession,
  playMessage,
  removeSession,
  retryAudio,
  session,
  sessionCount,
  sessionDate,
  sessionTitle,
  sessions,
  setSession,
  state,
} from '../store'
import type { Character, ChatMessage } from '../types'

const props = defineProps<{
  char: Character | null
  open: boolean
  view: 'list' | 'messages'
  isFullscreen: boolean
}>()

const emit = defineEmits<{
  'update:view': [value: 'list' | 'messages']
  close: []
  toggleFullscreen: []
  widthChange: [width: number]
  focusInput: []
}>()

const current = session
/** 目录里最新的一份排在最上：找的是"刚才那一段"。 */
const orderedSessions = computed(() => [...sessions.value].reverse())

const historyEl = ref<HTMLElement | null>(null)
const chatEl = ref<HTMLElement | null>(null)
const confirmId = ref('')
let historyObserver: ResizeObserver | null = null

/** 换人时才写名字：连续几句都是同一个人说话时，只有第一句带名字。
 *  出错的那一行永远写"出错"，免得读者以为那句话是角色说的。 */
function speakerOf(index: number): string {
  const message = messages.value[index]
  if (!message) return ''
  if (message.error) return '出错'
  if (!startsTurn(index)) return ''
  return message.role === 'user' ? '你' : props.char?.name || ''
}

/** 这一行要不要那枚播放 / 合成的小按钮：只给说出来的话，且得真有事可做。 */
function hasAudioActs(message: ChatMessage): boolean {
  if (!message || message.role !== 'assistant' || message.error) return false
  return Boolean(message.audio_url || props.char?.voice_id)
}

function startsTurn(index: number): boolean {
  if (index === 0) return true
  return messages.value[index - 1]?.role !== messages.value[index]?.role
}

function scrollToBottom() {
  const el = chatEl.value
  if (el) el.scrollTop = el.scrollHeight
}

function close() {
  confirmId.value = ''
  emit('close')
}

function onNewSession() {
  newSession()
  confirmId.value = ''
  emit('update:view', 'messages')
  void nextTick(() => {
    scrollToBottom()
    emit('focusInput')
  })
}

function openSession(id: string) {
  setSession(id)
  confirmId.value = ''
  emit('update:view', 'messages')
  void nextTick(() => {
    scrollToBottom()
  })
}

function dropSession(id: string) {
  if (state.busy) return
  removeSession(id)
  confirmId.value = ''
  void nextTick(scrollToBottom)
}

watch(
  () => props.open,
  () => {
    confirmId.value = ''
  }
)

watch(
  () => [messages.value.length, state.busy],
  async () => {
    await nextTick()
    scrollToBottom()
  }
)

watch(
  () => current.value?.id,
  async () => {
    await nextTick()
    scrollToBottom()
  }
)

watch(
  () => historyEl.value,
  (el) => {
    historyObserver?.disconnect()
    historyObserver = null
    if (!el) {
      emit('widthChange', 0)
      return
    }
    emit('widthChange', el.offsetWidth || 0)
    if (typeof ResizeObserver !== 'undefined') {
      historyObserver = new ResizeObserver(() => {
        emit('widthChange', historyEl.value?.offsetWidth || 0)
      })
      historyObserver.observe(el)
    }
  },
  { flush: 'post' }
)

onMounted(() => {
  void nextTick(scrollToBottom)
})

onBeforeUnmount(() => {
  historyObserver?.disconnect()
})
</script>

<style scoped>
/* ---- 右侧精简历史抽屉 ---------------------------------------------- */

.rc-history {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  z-index: 5;
  display: flex;
  width: clamp(260px, 26%, 340px);
  flex-direction: column;
  border-left: 1px solid color-mix(in srgb, var(--sh-media-text) 16%, transparent);
  background: color-mix(in srgb, var(--sh-media-bg) 34%, transparent);
  box-shadow: -12px 0 36px color-mix(in srgb, var(--sh-media-bg) 22%, transparent);
  backdrop-filter: blur(var(--sh-blur)) saturate(1.1);
}

.rc-history-enter-active,
.rc-history-leave-active {
  transition: transform 0.24s var(--sh-ease), opacity 0.2s var(--sh-ease);
}

.rc-history-enter-from,
.rc-history-leave-to {
  transform: translateX(100%);
  opacity: 0;
}

.rc-history-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--sh-gap-2);
  padding: 14px 12px 10px 16px;
  border-bottom: 1px solid color-mix(in srgb, var(--sh-media-text) 10%, transparent);
}

.rc-history-title {
  display: flex;
  min-width: 0;
  align-items: baseline;
  gap: var(--sh-gap-2);
}

.rc-history-title h2 {
  margin: 0;
  color: var(--rc-ink);
  font-size: 13.5px;
  font-weight: 600;
  white-space: nowrap;
}

.rc-history-meta {
  color: var(--rc-sub);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.rc-history-acts {
  display: flex;
  align-items: center;
  gap: 2px;
  margin-left: auto;
}

.rc-tool {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 28px;
  padding: 0 7px;
  border: 0;
  border-radius: var(--sh-r-xs);
  background: none;
  color: color-mix(in srgb, var(--sh-media-text) 74%, transparent);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: background var(--sh-t) var(--sh-ease), color var(--sh-t) var(--sh-ease);
}

.rc-tool:hover {
  background: color-mix(in srgb, var(--sh-media-text) 12%, transparent);
  color: var(--rc-ink);
}

.rc-tool:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}

.rc-tool.is-icon {
  width: 28px;
  padding: 0;
}

.rc-tool-n {
  color: color-mix(in srgb, var(--sh-media-text) 60%, transparent);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.rc-script {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px 18px 16px;
  scrollbar-width: thin;
  scrollbar-color: color-mix(in srgb, var(--sh-media-text) 22%, transparent) transparent;
}

.rc-script::-webkit-scrollbar {
  width: 6px;
}

.rc-script::-webkit-scrollbar-thumb {
  border-radius: 4px;
  background: color-mix(in srgb, var(--sh-media-text) 20%, transparent);
}

.rc-stamp {
  margin: 0 0 14px;
  color: color-mix(in srgb, var(--sh-media-text) 48%, transparent);
  font-size: 11px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.rc-line {
  margin: 0 0 14px;
  animation: rc-rise 0.3s var(--sh-ease) both;
}

.rc-line.user {
  padding-left: 10px;
  border-left: 2px solid color-mix(in srgb, var(--sh-accent) 46%, transparent);
}

@keyframes rc-rise {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.rc-who {
  display: block;
  margin-bottom: 3px;
  color: color-mix(in srgb, var(--sh-warn) 44%, var(--sh-media-text));
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.rc-line.user .rc-who {
  color: color-mix(in srgb, var(--sh-accent) 40%, var(--sh-media-text));
}

.rc-line.is-error .rc-who {
  color: var(--rc-danger);
}

.rc-said {
  margin: 0;
  color: var(--rc-ink);
  font-size: 13.5px;
  line-height: 1.75;
  overflow-wrap: anywhere;
  text-wrap: pretty;
  white-space: pre-wrap;
}

.rc-line.user .rc-said {
  color: color-mix(in srgb, var(--sh-media-text) 88%, transparent);
  font-size: 13px;
}

.rc-line.is-error .rc-said {
  color: var(--rc-danger);
  font-size: 12.5px;
}

.rc-line.is-live .rc-said {
  color: color-mix(in srgb, var(--sh-media-text) 62%, transparent);
}

/* 正在念的那一句：字提亮到暖色。 */
.rc-line.is-playing .rc-said {
  color: var(--rc-warm);
}

.rc-line-acts {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  margin-top: 4px;
  opacity: 0;
  transition: opacity var(--sh-t-fast) var(--sh-ease);
}

.rc-line:hover .rc-line-acts,
.rc-line:focus-within .rc-line-acts,
.rc-line.is-playing .rc-line-acts {
  opacity: 1;
}

.rc-mini {
  display: inline-grid;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 1px solid color-mix(in srgb, var(--sh-media-text) 20%, transparent);
  border-radius: 50%;
  background: color-mix(in srgb, var(--sh-media-bg) 36%, transparent);
  color: color-mix(in srgb, var(--sh-media-text) 82%, transparent);
  cursor: pointer;
  transition: border-color var(--sh-t) var(--sh-ease), color var(--sh-t) var(--sh-ease);
}

.rc-mini:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--sh-accent) 60%, transparent);
  color: var(--rc-ink);
}

.rc-mini.is-on {
  border-color: color-mix(in srgb, var(--sh-warn) 56%, transparent);
  color: var(--rc-warm);
}

.rc-mini:disabled {
  cursor: progress;
  opacity: 0.55;
}

.rc-tag {
  color: color-mix(in srgb, var(--sh-media-text) 56%, transparent);
  font-size: 10.5px;
  cursor: default;
}

.rc-tag.is-warn {
  color: color-mix(in srgb, var(--sh-warn) 58%, var(--sh-media-text));
  cursor: help;
}

/* 三个点：她在想。 */
.rc-typing {
  display: flex;
  align-items: center;
  gap: 5px;
  height: 20px;
  margin: 0 0 14px;
}

.rc-typing i {
  display: block;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--sh-media-text) 74%, transparent);
  animation: rc-dot 1.2s infinite;
}

.rc-typing i:nth-child(2) {
  animation-delay: 0.16s;
}

.rc-typing i:nth-child(3) {
  animation-delay: 0.32s;
}

@keyframes rc-dot {
  0%,
  60%,
  100% {
    opacity: 0.3;
    transform: translateY(0);
  }
  30% {
    opacity: 1;
    transform: translateY(-3px);
  }
}

.rc-blank {
  display: flex;
  height: 100%;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  animation: rc-rise 0.3s var(--sh-ease-out) both;
}

.rc-blank-line {
  margin: 0;
  color: color-mix(in srgb, var(--sh-media-text) 62%, transparent);
  font-size: 13px;
}

/* ---- 历史对话列表（与半透明历史抽屉统一） ---------------------------- */

.rc-toc-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 10px 14px;
  scrollbar-width: thin;
  scrollbar-color: color-mix(in srgb, var(--sh-media-text) 22%, transparent) transparent;
}

.rc-toc-row {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-bottom: 4px;
  border: 1px solid transparent;
  border-radius: var(--sh-r-sm);
  transition: background var(--sh-t) var(--sh-ease), border-color var(--sh-t) var(--sh-ease);
}

.rc-toc-row:hover {
  background: color-mix(in srgb, var(--sh-media-text) 10%, transparent);
}

.rc-toc-row.is-active {
  border-color: color-mix(in srgb, var(--sh-accent) 32%, transparent);
  background: color-mix(in srgb, var(--sh-accent) 18%, transparent);
}

.rc-toc-main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 3px;
  padding: 9px 6px 9px 10px;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.rc-toc-title {
  overflow: hidden;
  color: var(--rc-ink);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rc-toc-row.is-active .rc-toc-title {
  color: var(--rc-ink);
  font-weight: 600;
}

.rc-toc-sub {
  color: var(--rc-sub);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.rc-toc-del {
  display: grid;
  flex: none;
  place-items: center;
  width: 26px;
  height: 26px;
  margin-right: 4px;
  border: 0;
  border-radius: var(--sh-r-xs);
  background: none;
  color: color-mix(in srgb, var(--sh-media-text) 64%, transparent);
  cursor: pointer;
  opacity: 0;
  transition: opacity var(--sh-t) var(--sh-ease), background var(--sh-t) var(--sh-ease),
    color var(--sh-t) var(--sh-ease);
}

.rc-toc-row:hover .rc-toc-del,
.rc-toc-row:focus-within .rc-toc-del {
  opacity: 1;
}

.rc-toc-del:hover {
  background: color-mix(in srgb, var(--sh-danger) 24%, transparent);
  color: var(--rc-danger);
}

.rc-toc-del:disabled {
  cursor: default;
  opacity: 0.3;
}

.rc-toc-del:disabled:hover {
  background: none;
  color: color-mix(in srgb, var(--sh-media-text) 50%, transparent);
}

.rc-toc-confirm {
  display: flex;
  flex: none;
  align-items: center;
  gap: 4px;
  padding-right: 6px;
  color: var(--rc-sub);
  font-size: 11px;
}

.rc-toc-confirm button {
  height: 24px;
  padding: 0 7px;
  border: 1px solid color-mix(in srgb, var(--sh-media-text) 20%, transparent);
  border-radius: var(--sh-r-2xs);
  background: color-mix(in srgb, var(--sh-media-bg) 42%, transparent);
  color: var(--rc-ink);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}

.rc-toc-confirm .rc-danger {
  border-color: color-mix(in srgb, var(--sh-danger) 48%, transparent);
  background: color-mix(in srgb, var(--sh-danger) 24%, transparent);
  color: var(--rc-danger);
}

.rc-toc-confirm button:disabled {
  cursor: default;
  opacity: 0.45;
}

.rc-spin {
  animation: rc-spin 0.9s linear infinite;
}

@keyframes rc-spin {
  to {
    transform: rotate(360deg);
  }
}

@container room (max-width: 960px) {
  .rc-history {
    width: clamp(248px, 32%, 310px);
  }
}

@container room (max-width: 640px) {
  .rc-history {
    width: min(300px, 86%);
    box-shadow: var(--sh-shadow-2);
  }
}
</style>
