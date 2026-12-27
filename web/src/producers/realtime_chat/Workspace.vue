<template>
  <section
    ref="rootEl"
    class="app-panel rc"
    :class="{
      'is-fullscreen': isFullscreen,
      'is-speaking': Boolean(state.speakingId),
      'is-listening': state.listening === 'listening',
    }"
  >
    <!-- 房间：一张场景铺满工作区，立绘、气泡与悬浮输入栏落在画面上，不遮挡人物与背景。 -->
    <div
      ref="sceneEl"
      class="rc-scene has-image"
      :class="[`is-bg-${backgroundKey || 'custom'}`, { 'has-history': historyOpen }]"
      :style="[stageStyle, stageVars]"
    >
      <div class="rc-shade" aria-hidden="true" />
      <!-- 立绘：透明底，可拖动换位置、滚轮改大小，位置与大小跟着角色保存。 -->
      <div
        v-if="portraitImage"
        class="rc-figure-ground"
        :style="figureGroundStyle"
        aria-hidden="true"
      />
      <img
        v-if="portraitImage"
        ref="figureEl"
        class="rc-figure"
        :class="{ 'is-dragging': Boolean(portraitDrag), 'is-grounded': (char?.portrait_y ?? 0) <= 0.03 }"
        :src="portraitImage"
        :style="figureStyle"
        alt=""
        aria-hidden="true"
        title="拖动换位置，滚轮调大小"
        @load="onPortraitLoad"
        @pointerdown="startPortraitDrag"
        @wheel.prevent="onPortraitWheel"
      />

      <!-- 气泡跟随立绘位置与大小实时移动，自适应左右翻边与上下收边界，保证完整显示。 -->
      <Transition name="rc-bubble">
        <div
          v-if="bubbleVisible"
          ref="bubbleEl"
          class="rc-bubble"
          :class="[
            `is-tail-${bubbleLayout.tail}`,
            {
              'is-thinking': bubbleThinking,
              'is-speaking': Boolean(state.speakingId),
            },
          ]"
          :style="bubbleLayout.style"
          role="status"
        >
          <div v-if="bubbleThinking" class="rc-bubble-dots" aria-label="正在想">
            <i /><i /><i />
          </div>
          <template v-else>
            <div class="rc-bubble-scroll">
              <p class="rc-bubble-text">{{ bubbleText }}</p>
            </div>
            <button
              v-if="canDismissBubble"
              type="button"
              class="rc-bubble-close"
              title="收起气泡"
              aria-label="收起气泡"
              @click="dismissBubble"
            >
              <X :size="12" :stroke-width="1.8" />
            </button>
          </template>
        </div>
      </Transition>

      <header
        v-if="char"
        ref="plateEl"
        class="rc-plate"
        :class="{ 'is-open': rosterOpen }"
        title="滚轮切换角色"
        @wheel.prevent="onPlateWheel"
      >
        <div class="rc-name-row">
          <span ref="switchEl" class="rc-switch-wrap">
            <button
              type="button"
              class="rc-switch"
              :title="`切换角色（共 ${characters.length} 个，滚轮也能翻）`"
              aria-label="切换角色"
              aria-haspopup="menu"
              :aria-expanded="rosterOpen"
              @click="rosterOpen = !rosterOpen"
            >
              <ChevronsUpDown :size="14" :stroke-width="1.8" />
            </button>
            <Transition name="rc-menu">
              <div v-if="rosterOpen" class="rc-roster" role="menu">
                <button
                  v-for="item in characters"
                  :key="item.id"
                  type="button"
                  class="rc-roster-row"
                  :class="{ 'is-active': item.id === char.id }"
                  role="menuitemradio"
                  :aria-checked="item.id === char.id"
                  @click="switchChar(item.id)"
                >
                  <span class="rc-roster-name">{{ item.name }}</span>
                  <Check v-if="item.id === char.id" :size="14" :stroke-width="1.8" />
                </button>
                <button type="button" class="rc-roster-row is-add" role="menuitem" @click="onAddCharacter">
                  <Plus :size="14" :stroke-width="1.8" />
                  新建角色
                </button>
              </div>
            </Transition>
          </span>
          <h1 class="rc-name">{{ char.name }}</h1>
          <button
            type="button"
            class="rc-edit"
            title="编辑角色"
            aria-label="编辑角色"
            aria-haspopup="dialog"
            :aria-expanded="sheetOpen"
            @click="openSheet"
          >
            <PenLine :size="14" :stroke-width="1.8" />
          </button>
        </div>
        <p class="rc-intro">{{ introLine(char) }}</p>
      </header>

      <!-- 右上角轻量入口：只留历史记录开关与全屏，不遮挡人物与背景。 -->
      <div v-if="char && !historyOpen" class="rc-corner-acts">
        <button
          type="button"
          class="rc-corner-btn"
          :title="`查看历史对话（共 ${sessions.length} 个）`"
          aria-label="查看历史对话"
          :aria-expanded="historyOpen"
          @click="openHistory"
        >
          <History :size="16" :stroke-width="1.8" aria-hidden="true" />
          <span class="rc-corner-label">历史</span>
          <span v-if="sessions.length" class="rc-corner-n">{{ sessions.length }}</span>
        </button>
        <button
          type="button"
          class="rc-corner-btn is-icon"
          :title="isFullscreen ? '退出全屏' : '全屏'"
          :aria-label="isFullscreen ? '退出全屏' : '全屏'"
          @click="toggleFullscreen"
        >
          <Minimize2 v-if="isFullscreen" :size="16" :stroke-width="1.8" />
          <Maximize2 v-else :size="16" :stroke-width="1.8" />
        </button>
      </div>

      <ComposerDock
        v-if="char"
        ref="dockRef"
        v-model:model-open="modelOpen"
        :char="char"
        @open-model="rosterOpen = false"
      />

      <HistoryDrawer
        v-if="char"
        v-model:view="historyView"
        :char="char"
        :open="historyOpen"
        :is-fullscreen="isFullscreen"
        @close="closeHistory"
        @toggle-fullscreen="toggleFullscreen"
        @width-change="historyWidth = $event"
        @focus-input="focusInput"
      />

      <div v-if="!char" class="rc-blank is-scene">
        <p class="rc-blank-line">{{ state.error ? '对话状态没读出来。' : '载入中…' }}</p>
        <p v-if="state.error" class="rc-blank-sub">{{ state.error }}</p>
        <button v-if="state.error" type="button" class="sh-btn is-ghost is-sm" @click="refresh">
          再试一次
        </button>
      </div>

      <CharacterSheet v-model:open="sheetOpen" :char="char" />
    </div>
  </section>
</template>

<script setup>
// @ts-check
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  Check,
  ChevronsUpDown,
  History,
  Maximize2,
  Minimize2,
  PenLine,
  Plus,
  X,
} from 'lucide-vue-next'
import { say, store as hostStore } from '../../store'
import CharacterSheet from './components/CharacterSheet.vue'
import ComposerDock from './components/ComposerDock.vue'
import HistoryDrawer from './components/HistoryDrawer.vue'
import {
  active,
  addCharacter,
  backgroundOf,
  backgroundStyle,
  dismissBubble,
  introLine,
  listenStop,
  messages,
  PORTRAIT_SCALE,
  PORTRAIT_SCALE_MAX,
  PORTRAIT_SCALE_MIN,
  PORTRAIT_X,
  PORTRAIT_X_MAX,
  PORTRAIT_X_MIN,
  PORTRAIT_Y,
  PORTRAIT_Y_MAX,
  portraitSrc,
  refresh,
  scheduleSave,
  sessions,
  setActive,
  state,
  syncSpeaking,
} from './store'

const char = active
const characters = computed(() => state.data?.characters || [])

const rootEl = ref(/** @type {HTMLElement|null} */ (null))
const sceneEl = ref(/** @type {HTMLElement|null} */ (null))
const plateEl = ref(/** @type {HTMLElement|null} */ (null))
const figureEl = ref(/** @type {HTMLImageElement|null} */ (null))
const bubbleEl = ref(/** @type {HTMLElement|null} */ (null))
const dockRef = ref(/** @type {InstanceType<typeof ComposerDock>|null} */ (null))
const isFullscreen = ref(false)
/** 右侧精简历史抽屉默认收起；呼出时直接展示对话列表，点选进入对应消息流。 */
const historyOpen = ref(false)
/** @type {import('vue').Ref<'list'|'messages'>} */
const historyView = ref('list')
/** 角色设置由插件状态管：音色卡「创建」在浮层里把它打开，工作区这边跟着出现。 */
const sheetOpen = computed({
  get: () => state.sheetOpen,
  set: (value) => {
    state.sheetOpen = value
  },
})

/** 角色设置开着的时候，左栏那颗按钮是「指定」：点卡片给正在编辑的角色挑声音。
 *  收起后回到插件声明的「创建」——点卡片是新建一个角色。 */
watch(
  () => sheetOpen.value && Boolean(char.value),
  (editing) => {
    hostStore.railModeOverride = editing ? 'assign' : ''
  },
  { immediate: true }
)
const rosterOpen = ref(false)
const modelOpen = ref(false)
const switchEl = ref(/** @type {any} */ (null))

/** 换角色就是换屋里坐着的人：顺手收起下拉，别让它在下一张脸上还开着。 */
/** @param {string} id */
function switchChar(id) {
  rosterOpen.value = false
  setActive(id)
}

function onAddCharacter() {
  rosterOpen.value = false
  addCharacter()
}

/** 名牌上滚轮翻角色：一次滚动换一个人，触控板的惯性不连翻。 */
let wheelAcc = 0
let wheelAt = 0
/** @param {WheelEvent} event */
function onPlateWheel(event) {
  const list = characters.value
  const current = char.value
  if (list.length <= 1 || !current) return
  wheelAcc += event.deltaY
  const now = Date.now()
  if (Math.abs(wheelAcc) < 30 || now - wheelAt < 240) return
  const step = wheelAcc > 0 ? 1 : -1
  wheelAcc = 0
  wheelAt = now
  const at = list.findIndex((item) => item.id === current.id)
  const next = list[(at + step + list.length) % list.length]
  if (next) switchChar(next.id)
}

/** @param {PointerEvent} event */
function onDocPointer(event) {
  const target = /** @type {Node|null} */ (event.target)
  if (rosterOpen.value && !(target && switchEl.value?.contains(target))) {
    rosterOpen.value = false
  }
}

function syncFullscreen() {
  isFullscreen.value = document.fullscreenElement === rootEl.value
}

async function toggleFullscreen() {
  const el = rootEl.value
  if (!el) return
  try {
    if (document.fullscreenElement === el) await document.exitFullscreen()
    else await el.requestFullscreen()
  } catch {
    say('浏览器未允许全屏，可按 F11。', { kind: 'warn' })
  }
}

const stageStyle = computed(() => backgroundStyle(char.value))
const hasCustomBackground = computed(() => String(char.value?.background || '').startsWith('custom:'))
/** 当前选中的是哪张内置图：用了自己上传的图时两张都不亮。 */
const backgroundKey = computed(() =>
  hasCustomBackground.value ? '' : backgroundOf(char.value).key
)
/** 立绘图片地址；没选人就是空串，房间只剩背景。 */
const portraitImage = computed(() => portraitSrc(char.value))

/** @param {number} value @param {number} low @param {number} high */
function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value))
}

/** 立绘的站位与大小：x / y 是相对房间的比例，scale 是高度倍数。 */
const figureStyle = computed(() => {
  const target = char.value
  return {
    left: `${(target?.portrait_x ?? PORTRAIT_X) * 100}%`,
    bottom: `${(target?.portrait_y ?? PORTRAIT_Y) * 100}%`,
    height: `${(target?.portrait_scale ?? PORTRAIT_SCALE) * 100}%`,
  }
})

/** 立绘脚下的柔和接触投影，让人物贴合在房间地面上。 */
const figureGroundStyle = computed(() => {
  const target = char.value
  const px = target?.portrait_x ?? PORTRAIT_X
  const py = target?.portrait_y ?? PORTRAIT_Y
  const scale = target?.portrait_scale ?? PORTRAIT_SCALE
  const sw = Math.max(320, sceneSize.value.w)
  const sh = Math.max(280, sceneSize.value.h)
  const nat = portraitNatural.value
  const aspect = nat.w > 0 && nat.h > 0 ? nat.w / nat.h : 0.62
  const visW = Math.min(sw * 0.58, scale * sh * aspect)
  return {
    left: `${Math.round(px * sw + visW * 0.12)}px`,
    bottom: `${Math.max(0, Math.round(py * sh - 10))}px`,
    width: `${Math.round(visW * 0.76)}px`,
    opacity: clamp(1 - py * 2.2, 0.28, 0.9),
  }
})
const sceneSize = ref({ w: 960, h: 640 })
const plateBounds = ref({ right: 340, bottom: 120 })
const portraitNatural = ref({ w: 0, h: 0 })
const bubbleSize = ref({ w: 260, h: 76 })
const historyWidth = ref(0)

function onPortraitLoad() {
  const img = figureEl.value
  if (!img) return
  portraitNatural.value = { w: img.naturalWidth || 0, h: img.naturalHeight || 0 }
}

/** 窄屏下历史抽屉盖在画面上，不挤压中央输入栏；宽屏下居中区域自动让开历史抽屉。 */
const effectiveHistoryWidth = computed(() =>
  historyOpen.value && sceneSize.value.w > 640 ? historyWidth.value : 0
)

const stageVars = computed(() => ({
  '--rc-history-w': `${effectiveHistoryWidth.value}px`,
}))

/** 正在想：让气泡在立绘旁亮出三颗呼吸点，收起历史也能看见反馈。 */
const bubbleThinking = computed(() => state.busy === 'thinking')

/** 气泡文案：优先显示正在播放的那一句；其次显示本轮刚收到的回复（无语音或播完仍可读）。 */
const bubbleText = computed(() => {
  if (bubbleThinking.value) return ''
  const targetId = state.speakingId || state.lastReplyId
  if (!targetId) return ''
  const line = messages.value.find((row) => row.id === targetId)
  if (!line || line.role !== 'assistant' || line.error) return ''
  return String(line.text || '').trim()
})

const bubbleVisible = computed(() => bubbleThinking.value || Boolean(bubbleText.value))
const canDismissBubble = computed(
  () => !bubbleThinking.value && !state.speakingId && Boolean(state.lastReplyId)
)

/**
 * 气泡跟随立绘的实时几何：
 * - 按立绘的 portrait_x / portrait_y / portrait_scale 与真实宽高比算出可见轮廓；
 * - 锚定在立绘肩/头部高度，优先放右侧，右侧空间不足时自动翻到左侧；
 * - 依据气泡实测高度做上下收边界，并预留底部悬浮输入栏高度，保证任何字数都能完整显示。
 */
const bubbleLayout = computed(() => {
  const sw = Math.max(320, sceneSize.value.w)
  const sh = Math.max(280, sceneSize.value.h)
  const hw = effectiveHistoryWidth.value
  const stageW = Math.max(260, sw - hw)
  const safeLeft = 18
  const safeRight = Math.max(safeLeft + 200, stageW - 18)
  const safeTop = 20
  const dockReserve = 104
  const safeBottom = Math.max(safeTop + 120, sh - dockReserve)
  const maxBubbleH = Math.max(110, safeBottom - safeTop)
  const measuredH = Math.min(bubbleThinking.value ? 46 : Math.max(48, bubbleSize.value.h), maxBubbleH)

  if (!portraitImage.value) {
    const maxW = clamp(stageW - 64, 200, 460)
    const top = clamp(sh * 0.26, safeTop + 56, Math.max(safeTop + 56, safeBottom - measuredH))
    return {
      tail: 'none',
      style: {
        left: `${Math.round(stageW / 2)}px`,
        top: `${Math.round(top)}px`,
        maxWidth: `${Math.round(maxW)}px`,
        maxHeight: `${Math.round(maxBubbleH)}px`,
        transform: 'translateX(-50%)',
      },
    }
  }

  const px = char.value?.portrait_x ?? PORTRAIT_X
  const py = char.value?.portrait_y ?? PORTRAIT_Y
  const scale = char.value?.portrait_scale ?? PORTRAIT_SCALE
  const elLeft = px * sw
  const elHeight = scale * sh
  const elBottom = sh - py * sh
  const maxFigW = sw * 0.58
  const nat = portraitNatural.value
  const aspect = nat.w > 0 && nat.h > 0 ? nat.w / nat.h : 0.62
  let visW = elHeight * aspect
  let visH = elHeight
  if (visW > maxFigW) {
    visW = maxFigW
    visH = visW / aspect
  }
  const visLeft = elLeft
  const visRight = elLeft + visW
  const visTop = elBottom - visH

  // 头部/肩部锚点：立绘顶边被裁出上沿时从画面顶向下取，保证跟着人上下走。
  const visibleTop = Math.max(0, visTop)
  const anchorY = clamp(visibleTop + Math.min(visH * 0.16, 110), safeTop + 24, safeBottom - 44)

  // 立绘下半身裙摆通常比肩颈宽，向肩颈略微贴近一点，气泡才像贴着她在说话。
  const overlapRatio = aspect < 0.85 ? 0.13 : 0.08
  const overlap = Math.min(56, visW * overlapRatio)
  const rightStart = Math.max(safeLeft, visRight - overlap)
  const availRight = safeRight - rightStart
  const leftEnd = Math.min(safeRight, visLeft + overlap)
  const availLeft = leftEnd - safeLeft
  const preferRight = availRight >= 230 || availRight >= availLeft

  const desiredTop = anchorY - Math.min(34, measuredH * 0.32)

  if (preferRight) {
    const maxW = clamp(availRight, 180, 420)
    const left = clamp(rightStart, safeLeft, Math.max(safeLeft, safeRight - Math.min(maxW, 200)))
    const actualMaxW = clamp(safeRight - left, 160, 420)
    const minTop = left < plateBounds.value.right + 12 ? Math.max(safeTop, plateBounds.value.bottom + 14) : safeTop
    const top = clamp(desiredTop, minTop, Math.max(minTop, safeBottom - measuredH))
    const tailTop = clamp(anchorY - top, 20, Math.max(20, measuredH - 22))
    return {
      tail: 'left',
      style: {
        left: `${Math.round(left)}px`,
        top: `${Math.round(top)}px`,
        maxWidth: `${Math.round(actualMaxW)}px`,
        maxHeight: `${Math.round(Math.max(110, safeBottom - minTop))}px`,
        '--rc-tail-top': `${Math.round(tailTop)}px`,
      },
    }
  }

  const maxW = clamp(availLeft, 180, 420)
  const anchorRightEdge = clamp(leftEnd, safeLeft + Math.min(maxW, 200), safeRight)
  const actualMaxW = clamp(anchorRightEdge - safeLeft, 160, 420)
  const estLeft = anchorRightEdge - Math.min(actualMaxW, Math.max(180, bubbleSize.value.w))
  const minTop = estLeft < plateBounds.value.right + 12 ? Math.max(safeTop, plateBounds.value.bottom + 14) : safeTop
  const top = clamp(desiredTop, minTop, Math.max(minTop, safeBottom - measuredH))
  const tailTop = clamp(anchorY - top, 20, Math.max(20, measuredH - 22))
  return {
    tail: 'right',
    style: {
      right: `${Math.round(sw - anchorRightEdge)}px`,
      top: `${Math.round(top)}px`,
      maxWidth: `${Math.round(actualMaxW)}px`,
      maxHeight: `${Math.round(Math.max(110, safeBottom - minTop))}px`,
      '--rc-tail-top': `${Math.round(tailTop)}px`,
    },
  }
})

/** 正在拖的那一次：记下起点与房间尺寸，按位移换算比例。 */
/** @type {any} */
const portraitDrag = ref(null)

/** @param {PointerEvent} event */
function startPortraitDrag(event) {
  const target = char.value
  const scene = sceneEl.value
  if (!target?.portrait || !scene || event.button !== 0) return
  const rect = scene.getBoundingClientRect()
  if (!rect.width || !rect.height) return
  event.preventDefault()
  portraitDrag.value = {
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    x: target.portrait_x ?? PORTRAIT_X,
    y: target.portrait_y ?? PORTRAIT_Y,
    width: rect.width,
    height: rect.height,
  }
  window.addEventListener('pointermove', movePortrait)
  window.addEventListener('pointerup', endPortrait, { once: true })
  window.addEventListener('pointercancel', endPortrait, { once: true })
}

/** @param {PointerEvent} event */
function movePortrait(event) {
  const drag = portraitDrag.value
  const target = char.value
  if (!drag || !target || event.pointerId !== drag.pointerId) return
  const dx = (event.clientX - drag.startX) / drag.width
  // 屏幕向下 = 人往低处走，正好与 bottom 相反。
  const dy = (drag.startY - event.clientY) / drag.height
  target.portrait_x = clamp(drag.x + dx, PORTRAIT_X_MIN, PORTRAIT_X_MAX)
  target.portrait_y = clamp(drag.y + dy, PORTRAIT_Y, PORTRAIT_Y_MAX)
}

function endPortrait() {
  if (!portraitDrag.value) return
  portraitDrag.value = null
  window.removeEventListener('pointermove', movePortrait)
  window.removeEventListener('pointerup', endPortrait)
  window.removeEventListener('pointercancel', endPortrait)
  // 松手才落盘：拖动过程中不每帧写一次状态文件。
  scheduleSave()
}

/** 滚轮改大小：一次一格，边界与后端一致。 */
/** @param {WheelEvent} event */
function onPortraitWheel(event) {
  const target = char.value
  if (!target?.portrait) return
  const step = event.deltaY > 0 ? -0.04 : 0.04
  target.portrait_scale = clamp(
    (target.portrait_scale ?? PORTRAIT_SCALE) + step,
    PORTRAIT_SCALE_MIN,
    PORTRAIT_SCALE_MAX
  )
  scheduleSave()
}

function openSheet() {
  // 从名牌打开的是"改这个角色"，不是刚才那次新建。
  state.sheetNew = false
  state.personaError = ''
  sheetOpen.value = true
}

/** 打开右侧精简历史抽屉：默认直接显示对话列表。 */
function openHistory() {
  historyView.value = 'list'
  historyOpen.value = true
}

/** 收起历史抽屉：把画面完整还给人物与背景。 */
function closeHistory() {
  historyOpen.value = false
}

function focusInput() {
  dockRef.value?.focusInput()
}

// 播放条是全应用共用的：这里只把"正在放的是哪一句"认出来，别的不碰。
watch(
  () => [hostStore.player?.playing, hostStore.player?.url, state.speakingId],
  () => syncSpeaking()
)

/** @param {KeyboardEvent} event */
function onKeydown(event) {
  if (event.key !== 'Escape') return
  if (sheetOpen.value) {
    sheetOpen.value = false
    return
  }
  if (modelOpen.value) {
    modelOpen.value = false
    return
  }
  if (historyOpen.value) {
    if (historyView.value === 'messages') {
      historyView.value = 'list'
      return
    }
    historyOpen.value = false
    return
  }
  if (canDismissBubble.value) dismissBubble()
}

/** @type {ResizeObserver|null} */
let sceneObserver = null
/** @type {ResizeObserver|null} */
let bubbleObserver = null

function measureScene() {
  const el = sceneEl.value
  if (!el) return
  sceneSize.value = { w: el.clientWidth || 960, h: el.clientHeight || 640 }
  const plate = plateEl.value
  if (plate) {
    const sr = el.getBoundingClientRect()
    const pr = plate.getBoundingClientRect()
    plateBounds.value = {
      right: Math.max(0, pr.right - sr.left),
      bottom: Math.max(0, pr.bottom - sr.top),
    }
  }
}

watch(
  () => [plateEl.value, char.value?.name, char.value?.intro],
  () => void nextTick(measureScene),
  { flush: 'post' }
)

watch(
  () => figureEl.value,
  (img) => {
    if (!img) {
      portraitNatural.value = { w: 0, h: 0 }
      return
    }
    if (img.complete && img.naturalWidth) onPortraitLoad()
  },
  { flush: 'post' }
)

watch(
  () => bubbleEl.value,
  (el) => {
    bubbleObserver?.disconnect()
    bubbleObserver = null
    if (!el) return
    bubbleSize.value = { w: el.offsetWidth || 260, h: el.offsetHeight || 76 }
    if (typeof ResizeObserver !== 'undefined') {
      bubbleObserver = new ResizeObserver(() => {
        if (!bubbleEl.value) return
        bubbleSize.value = {
          w: bubbleEl.value.offsetWidth || 260,
          h: bubbleEl.value.offsetHeight || 76,
        }
      })
      bubbleObserver.observe(el)
    }
  },
  { flush: 'post' }
)

onMounted(() => {
  void nextTick(measureScene)
  if (typeof ResizeObserver !== 'undefined' && sceneEl.value) {
    sceneObserver = new ResizeObserver(measureScene)
    sceneObserver.observe(sceneEl.value)
  }
  document.addEventListener('fullscreenchange', syncFullscreen)
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('pointerdown', onDocPointer)
})

onBeforeUnmount(() => {
  sceneObserver?.disconnect()
  bubbleObserver?.disconnect()
  document.removeEventListener('fullscreenchange', syncFullscreen)
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointerdown', onDocPointer)
  // 音色栏的动作改由页内状态决定：离开这一页就交回插件的声明值。
  hostStore.railModeOverride = ''
  // 拖到一半离开页面：去掉监听，位置已经写在角色上，下次打开照旧。
  endPortrait()
  // 离开页面就收麦：没说完的冲出来发掉，不留后台采集。
  void listenStop()
})
</script>

<style scoped src="./Workspace.css"></style>
