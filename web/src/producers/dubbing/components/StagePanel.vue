<template>
  <section
    ref="stageEl"
    class="stage"
    :class="{ 'is-max': state.panelMax }"
    :style="state.panelMax ? null : { '--panel-h': `${panelH}px` }"
  >
    <div ref="previewEl" class="preview">
      <div
        ref="frameEl"
        class="frame"
        :class="{
          'is-audio': !isVideo,
          'is-playing': state.playing,
          'is-scrubbing': scrubbing,
        }"
      >
        <video
          v-if="isVideo"
          ref="mediaEl"
          class="media"
          :src="sourceUrl"
          preload="metadata"
          playsinline
          @click="toggle"
          @timeupdate="syncTime"
          @loadedmetadata="syncTime"
          @play="onPlay"
          @pause="onPause"
          @ended="onPause"
        ></video>
        <audio
          v-else
          ref="mediaEl"
          class="media is-hidden"
          :src="sourceUrl"
          preload="metadata"
          @timeupdate="syncTime"
          @loadedmetadata="syncTime"
          @play="onPlay"
          @pause="onPause"
          @ended="onPause"
        ></audio>

        <div v-if="!isVideo" class="audio-face" @click="toggle">
          <div class="audio-bars" aria-hidden="true">
            <i v-for="n in 48" :key="n" :style="{ height: `${barHeight(n)}%` }"></i>
          </div>
          <span class="audio-name">{{ project?.source_name }}</span>
        </div>

        <p v-if="sourceMissing" class="stage-warn" role="alert">
          源文件缺失，请在顶部重新指定路径。
        </p>

        <button
          v-if="!state.playing"
          class="frame-play"
          type="button"
          title="播放"
          aria-label="播放"
          @click="toggle"
        >
          <Play :size="22" :stroke-width="1.8" />
        </button>

        <div v-if="state.overlay !== 'off' && currentCue" class="frame-sub">
          <b v-if="state.overlay === 'role'">{{ roleName(currentCue) }}</b>
          <span>{{ currentCue.text }}</span>
        </div>

        <div class="player-bar" @click.stop>
          <div class="tp-bar-wrap">
            <div v-if="cutBarMarks.length" class="tp-cut-track" aria-hidden="true">
              <span
                v-for="mark in cutBarMarks"
                :key="`${mark.left}-${mark.width}`"
                class="tp-cut-mark"
                :style="{ left: `${mark.left}%`, width: `${mark.width}%` }"
              ></span>
            </div>
            <input
              class="tp-bar"
              type="range"
              min="0"
              :max="Math.max(0.1, duration)"
              step="0.01"
              :value="scrubValue"
              :style="{ '--p': `${progress}%` }"
              aria-label="播放进度"
              @pointerdown="scrubbing = true"
              @pointerup="scrubbing = false"
              @change="scrubbing = false"
              @input="onScrub"
            />
          </div>
          <div class="player-row">
            <button
              class="tp-play"
              type="button"
              :title="state.playing ? '暂停（Space）' : '播放（Space）'"
              :aria-label="state.playing ? '暂停' : '播放'"
              @click="toggle"
            >
              <Pause v-if="state.playing" :size="14" :stroke-width="1.8" />
              <Play v-else :size="14" :stroke-width="1.8" />
            </button>
            <span class="tp-time">{{ clockTime }}<span> / {{ durationLabel }}</span></span>
            <button
              type="button"
              class="tp-rate"
              :title="`当前 ${state.playbackRate}x 倍速，点击切换`"
              :aria-label="`切换播放倍速，当前 ${state.playbackRate}x`"
              @click="cycleRate"
            >
              {{ state.playbackRate }}x
            </button>
            <SegmentedControl
              class="tp-overlay"
              :model-value="state.overlay"
              :options="OVERLAYS"
              label="字幕叠加"
              @update:model-value="onOverlayChange"
            />
          </div>
        </div>
      </div>
    </div>

    <div
      class="split"
      role="separator"
      tabindex="0"
      aria-orientation="horizontal"
      aria-label="调整字幕区高度"
      title="拖动调整高度；双击恢复默认"
      @pointerdown="startDrag"
      @dblclick="resetHeight"
      @keydown.up.prevent="nudge(-24)"
      @keydown.down.prevent="nudge(24)"
    >
      <i></i>
    </div>

    <section class="panel">
      <div class="panel-bar">
        <SegmentedControl
          class="panel-modes"
          :model-value="state.view"
          :options="VIEWS"
          label="下区视图"
          @update:model-value="onViewChange"
        />
        <span class="bar-hint">{{ hint }}</span>
        <span class="bar-grow"></span>
        <button
          class="bar-toggle"
          type="button"
          :title="panelMaxTitle"
          :aria-label="panelMaxTitle"
          :aria-pressed="state.panelMax"
          @click="togglePanelMax"
        >
          <Minimize2 v-if="state.panelMax" :size="14" :stroke-width="1.8" />
          <Maximize2 v-else :size="14" :stroke-width="1.8" />
        </button>
      </div>

      <div class="panel-body">
        <TrackTimeline
          v-if="state.view === 'timeline'"
          @seek="seek"
          @select="onSelect"
        />
        <SubtitleTable v-else />
      </div>
    </section>
  </section>
</template>

<script setup>
// 中列：预览 + 下区。下区是**一块共用区域**，时间轴与字幕切换显示。
//
// 高度由分隔条决定并记住：字幕是这里唯一要反复改的东西，固定 316px 只能看四行，
// 滚一格就翻掉半屏。预览没有进度条时也分不清播放到哪，所以预览下面常驻一条走带。
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Maximize2, Minimize2, Pause, Play } from 'lucide-vue-next'
import SegmentedControl from '../../../components/ui/SegmentedControl.vue'
import { actions as hostActions, store as hostStore } from '../../../store'
import SubtitleTable from './SubtitleTable.vue'
import TrackTimeline from './TrackTimeline.vue'
import {
  cues,
  cuts,
  project,
  roleName,
  seekTo,
  setPanelHeight,
  setPlaybackRate,
  state,
  togglePanelMax,
} from '../store'
import { mediaUrl } from '../api'
import {
  ensureAudioSinkReady,
  isAudioSinkWarm,
  trackAudioElement,
  wakeAudioSink,
} from '../../../utils/audioSink'

const VIEWS = [
  { value: 'timeline', label: '时间轴' },
  { value: 'subtitle', label: '字幕' },
]

const OVERLAYS = [
  { value: 'off', label: '关' },
  { value: 'text', label: '字幕' },
  { value: 'role', label: '含角色' },
]

const RATES = [1, 1.25, 1.5, 2, 0.75]

const stageEl = ref(null)
const previewEl = ref(null)
const frameEl = ref(null)
const mediaEl = ref(null)
let untrackMedia = null
let stagePlaySeq = 0
let stagePendingStart = false
/** 下区高度（px）。0 = 还没量过；拖动与键盘调整都改它，松手写回 store。 */
const panelH = ref(0)
const scrubbing = ref(false)
const scrubValue = ref(0)

const isVideo = computed(() => project.value?.kind === 'video')
const sourceMissing = computed(() => state.detail?.source_ok === false)
const sourceUrl = computed(() => (project.value ? mediaUrl(project.value.id, 'source') : ''))
const duration = computed(() => (project.value?.duration_ms || 0) / 1000)

const durationLabel = computed(() => {
  const total = Math.round(duration.value)
  return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
})

const clockTime = computed(() => {
  const sec = Math.max(0, Number(state.playTime) || 0)
  const mins = Math.floor(sec / 60)
  const rem = (sec % 60).toFixed(1).padStart(4, '0')
  return `${String(mins).padStart(2, '0')}:${rem}`
})

const panelMaxTitle = computed(() => {
  if (state.panelMax) return '显示预览'
  return state.view === 'timeline' ? '时间轴占满整列' : '字幕占满整列'
})

const cutBarMarks = computed(() => {
  const durMs = Number(project.value?.duration_ms) || 0
  if (!durMs || !cuts.value.length) return []
  return cuts.value.map((cut) => ({
    left: Math.min(100, Math.max(0, (cut.start_ms / durMs) * 100)),
    width: Math.max(0.4, Math.min(100, ((cut.end_ms - cut.start_ms) / durMs) * 100)),
  }))
})

function onViewChange(val) {
  if (val === 'timeline' || val === 'subtitle') state.view = val
}

function onOverlayChange(val) {
  if (val === 'off' || val === 'text' || val === 'role') state.overlay = val
}

function cycleRate() {
  const idx = RATES.indexOf(state.playbackRate)
  setPlaybackRate(RATES[(idx + 1) % RATES.length])
}

const progress = computed(() => {
  if (!duration.value) return 0
  return Math.min(100, Math.max(0, (scrubValue.value / duration.value) * 100))
})

const currentCue = computed(() => {
  const time = state.playTime * 1000
  return cues.value.find((cue) => time >= cue.start_ms && time < cue.end_ms) || null
})

const hint = computed(() => {
  const stats = state.detail?.stats
  const pending = Object.keys(state.pending).length
  const picked = state.selectedIds.length
  if (state.view === 'subtitle') {
    if (!stats?.total) return '暂无段落'
    const base = `${stats.total} 段 · ${stats.ready}/${stats.dubbed} 已完成`
    // 写库一时失败的那几段：说清楚"还在这儿、在重试"，别让人以为改丢了。
    const more = []
    if (pending) more.push(`${pending} 未保存`)
    if (picked) more.push(`已选 ${picked}`)
    return more.length ? `${base} · ${more.join(' · ')}` : base
  }
  return cuts.value.length
    ? `${cues.value.length} 段 · 已裁 ${cuts.value.length} 处`
    : `${cues.value.length} 段`
})

function barHeight(n) {
  // 纯装饰，不表示真实波形：真波形要走服务端峰值，那属于下一版。
  const wave = Math.abs(Math.sin(n * 1.7) * Math.cos(n * 0.43))
  return 18 + Math.round(wave * 74)
}

// ---- 尺寸 ----------------------------------------------------------------

let observer = null

/** 预览框按可用高度与 16:9 取小：进度条已融合进画面底边，整块高度全部给播放器。 */
function fitFrame() {
  const box = previewEl.value
  const frame = frameEl.value
  if (!box || !frame) return
  const room = Math.max(120, box.clientHeight - 4)
  const width = Math.max(160, Math.min(box.clientWidth, (room * 16) / 9))
  frame.style.width = `${Math.round(width)}px`
  frame.style.height = `${Math.round((width * 9) / 16)}px`
}

/** 下区高度：拖过就用拖出来的值，没拖过按窗口比例给一个默认值。
 *
 *  `keep` 是窗口尺寸变化时的重新夹取：只把当前值限制进可用范围，不重算默认值——
 *  拖动的每一步都会改变预览高度，观察者若在这里重算一次默认值，那一下就被抹掉了。
 */
function layout(keep = false) {
  const stage = stageEl.value
  if (!stage) return
  const height = stage.clientHeight
  const bottom = Math.max(200, height - 180)
  const wanted = state.panelHeight || Math.round(Math.min(640, Math.max(300, height * 0.5)))
  const next = keep ? panelH.value || wanted : wanted
  panelH.value = Math.min(Math.max(200, next), bottom)
  fitFrame()
}

function nudge(step) {
  const bottom = Math.max(200, (stageEl.value?.clientHeight || 640) - 180)
  panelH.value = Math.min(bottom, Math.max(200, panelH.value + step))
  setPanelHeight(panelH.value)
}

function resetHeight() {
  setPanelHeight(0)
  panelH.value = 0
  layout()
}

function startDrag(event) {
  if (event.button !== 0) return
  const startY = event.clientY
  const startH = panelH.value
  const stage = stageEl.value
  const limit = Math.max(200, (stage?.clientHeight || 640) - 180)
  const move = (moveEvent) => {
    const next = Math.min(limit, Math.max(200, startH - (moveEvent.clientY - startY)))
    panelH.value = next
  }
  const stop = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', stop)
    document.body.classList.remove('is-row-resizing')
    setPanelHeight(panelH.value)
  }
  document.body.classList.add('is-row-resizing')
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', stop)
  event.preventDefault()
}

onMounted(() => {
  layout()
  observer = new ResizeObserver(() => layout(true))
  const stage = stageEl.value
  if (stage) observer.observe(stage)
  const preview = previewEl.value
  if (preview) observer.observe(preview)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  stopClock()
  pauseStageMedia()
  if (untrackMedia) {
    untrackMedia()
    untrackMedia = null
  }
})

// ---- 播放 ----------------------------------------------------------------

let raf = 0
/** 试听一段原声时的停点（秒）；0 = 没在试听，正常播放。 */
let auditionEnd = 0
/** 跳过裁剪区间后的目标毫秒与时间戳：防止关键帧对齐回弹触发重复跳转。 */
let lastJumpToMs = -1
let lastJumpPerf = 0

/**
 * 若播放头落在已裁剪区间 `[start_ms, end_ms)` 内，单遍扫描跳至末端。
 * @param {number} ms
 * @param {Array<{ start_ms: number, end_ms: number }>} cutList
 */
function skipCutMs(ms, cutList) {
  let next = ms
  for (const cut of cutList) {
    if (next >= cut.start_ms && next < cut.end_ms) {
      next = cut.end_ms
    }
  }
  return next
}

/**
 * 预览播放时跳过裁剪区间；到达片尾则暂停。
 * @param {HTMLMediaElement} media
 * @returns {'none' | 'jumped' | 'paused'}
 */
function applyCutSkip(media) {
  if (auditionEnd || media.paused || media.seeking || !cuts.value.length) return 'none'
  const nowMs = Math.round((media.currentTime || 0) * 1000)
  if (lastJumpToMs >= 0) {
    if (nowMs >= lastJumpToMs - 5 || performance.now() - lastJumpPerf >= 300) {
      lastJumpToMs = -1
    } else if (nowMs < lastJumpToMs) {
      return 'none'
    }
  }
  const jumpedMs = skipCutMs(nowMs, cuts.value)
  if (jumpedMs <= nowMs) return 'none'
  const mediaDurMs =
    Number.isFinite(media.duration) && media.duration > 0
      ? Math.round(media.duration * 1000)
      : Math.round(duration.value * 1000)
  if (mediaDurMs > 0 && jumpedMs >= mediaDurMs - 20) {
    lastJumpToMs = -1
    const endSec = mediaDurMs / 1000
    media.pause()
    media.currentTime = endSec
    state.playTime = endSec
    if (!scrubbing.value) scrubValue.value = endSec
    return 'paused'
  }
  lastJumpToMs = jumpedMs
  lastJumpPerf = performance.now()
  const targetSec = jumpedMs / 1000
  media.currentTime = targetSec
  state.playTime = targetSec
  if (!scrubbing.value) scrubValue.value = targetSec
  return 'jumped'
}

/** 播放时按帧推进播放头：`timeupdate` 只有 4 Hz，进度条看着是一格一格跳的。 */
function startClock() {
  stopClock()
  const step = () => {
    const media = mediaEl.value
    if (!media || media.paused) {
      raf = 0
      return
    }
    if (media.seeking) {
      raf = window.requestAnimationFrame(step)
      return
    }
    const skip = applyCutSkip(media)
    if (skip === 'paused') {
      raf = 0
      return
    }
    if (skip === 'jumped') {
      raf = window.requestAnimationFrame(step)
      return
    }
    state.playTime = media.currentTime || 0
    if (!scrubbing.value) scrubValue.value = state.playTime
    // 试听一段就停在这一段的结尾：不停的话它就顺着整片放下去了。
    if (auditionEnd && state.playTime >= auditionEnd - 0.02) {
      auditionEnd = 0
      media.pause()
      return
    }
    raf = window.requestAnimationFrame(step)
  }
  raf = window.requestAnimationFrame(step)
}

function stopClock() {
  if (raf) window.cancelAnimationFrame(raf)
  raf = 0
}

function onPlay() {
  // 预览出声时宿主播放条让位：两边各有一个 <audio>，同时响就是两个声音。
  if (hostStore.player.playing) hostActions.stop()
  if (mediaEl.value) mediaEl.value.playbackRate = state.playbackRate || 1
  state.playing = true
  startClock()
}

function onPause() {
  state.playing = false
  stopClock()
  syncTime()
}

function syncTime() {
  const media = mediaEl.value
  if (!media) return
  if (applyCutSkip(media) !== 'none') return
  const at = media.currentTime || 0
  state.playTime = at
  if (!scrubbing.value) scrubValue.value = at
}

function playStageMedia(media) {
  const seq = ++stagePlaySeq
  const go = () => {
    if (seq !== stagePlaySeq || mediaEl.value !== media) return
    stagePendingStart = false
    void media.play()
  }
  if (isAudioSinkWarm()) {
    void wakeAudioSink()
    go()
    return
  }
  stagePendingStart = true
  void ensureAudioSinkReady().then(go)
}

function pauseStageMedia() {
  stagePlaySeq += 1
  stagePendingStart = false
  mediaEl.value?.pause()
}

function toggle() {
  const media = mediaEl.value
  if (!media) return
  if (stagePendingStart) {
    pauseStageMedia()
    return
  }
  if (media.paused) {
    auditionEnd = 0
    lastJumpToMs = -1
    if (cuts.value.length) {
      const mediaDurMs =
        Number.isFinite(media.duration) && media.duration > 0
          ? Math.round(media.duration * 1000)
          : Math.round(duration.value * 1000)
      const curMs = Math.round((media.currentTime || 0) * 1000)
      let targetMs = skipCutMs(curMs, cuts.value)
      if (mediaDurMs > 0 && targetMs >= mediaDurMs - 20) {
        targetMs = skipCutMs(0, cuts.value)
      }
      if (targetMs !== curMs && (mediaDurMs <= 0 || targetMs < mediaDurMs - 20)) {
        const targetSec = targetMs / 1000
        lastJumpToMs = targetMs
        lastJumpPerf = performance.now()
        media.currentTime = targetSec
        state.playTime = targetSec
        scrubValue.value = targetSec
      }
    }
    playStageMedia(media)
  } else {
    pauseStageMedia()
  }
}

/** 拖动即跳：等松手才跳会让人以为没拖上。 */
function onScrub(event) {
  auditionEnd = 0
  lastJumpToMs = -1
  scrubValue.value = Number(event.target.value) || 0
  seekTo(scrubValue.value)
}

function seek(seconds) {
  auditionEnd = 0
  lastJumpToMs = -1
  seekTo(seconds)
}

watch(
  () => state.seek.n,
  () => {
    // 手动跳走就不再是"试听那一段"了：停点要清掉，否则放一半自己停住。
    auditionEnd = 0
    lastJumpToMs = -1
    const media = mediaEl.value
    if (media) media.currentTime = state.seek.at
    scrubValue.value = state.seek.at
  }
)

// 试听某一段：跳到开头、放到结尾。与逐段配音互斥（那边开始前会先叫停预览）。
watch(
  () => state.audition.n,
  () => {
    const media = mediaEl.value
    const { start, end } = state.audition
    if (!media || !end) {
      auditionEnd = 0
      return
    }
    auditionEnd = end
    media.currentTime = start
    scrubValue.value = start
    playStageMedia(media)
  }
)

// 逐段配音开始播放：原声先停，两个声音不能叠在一起。
watch(
  () => state.pause.n,
  () => {
    auditionEnd = 0
    pauseStageMedia()
  }
)

// 宿主播放条开始播（音色栏试听、连播队列）：预览停下。
watch(
  () => hostStore.player.playing,
  (playing) => {
    if (!playing) return
    auditionEnd = 0
    pauseStageMedia()
  }
)

watch(
  mediaEl,
  (media) => {
    if (untrackMedia) {
      untrackMedia()
      untrackMedia = null
    }
    if (media) untrackMedia = trackAudioElement(media)
  },
  { immediate: true }
)

watch(
  () => project.value?.id,
  () => {
    lastJumpToMs = -1
    state.playTime = 0
    state.playing = false
    scrubValue.value = 0
  }
)

watch(
  () => state.playToggle.n,
  () => {
    toggle()
  }
)

watch(
  () => state.playbackRate,
  (rate) => {
    if (mediaEl.value) mediaEl.value.playbackRate = rate || 1
  }
)

watch(
  () => state.panelMax,
  () => {
    // 预览收起来时下区拿全部高度；展开后按记着的像素还原。
    window.requestAnimationFrame(() => layout())
  }
)

function onSelect(cue) {
  state.selectedCue = cue ? cue.id : ''
}
</script>

<style scoped>
.stage {
  --panel-h: 320px;
  display: grid;
  grid-template-rows: minmax(150px, 1fr) 12px var(--panel-h);
  min-height: 0;
  gap: 0;
}

/* 三行显式定位：放大时前两行被 `display:none` 摘掉，自动排布会把面板塞进第 1 行。 */
.preview { grid-row: 1; }
.split { grid-row: 2; }
.panel { grid-row: 3; }

.stage.is-max {
  grid-template-rows: 0 0 minmax(0, 1fr);
}

.stage.is-max .preview,
.stage.is-max .split {
  display: none;
}

.preview {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 0;
  padding: 2px 0 0;
}

/* 源文件丢了是错误状态，不是一句提示：盖在画面上，别让人点播放才发现放不出来。 */
.stage-warn {
  position: absolute;
  left: 10px;
  right: 10px;
  bottom: 10px;
  z-index: 2;
  margin: 0;
  padding: 7px 10px;
  border: 1px solid var(--sh-warn);
  border-radius: var(--sh-r-xs);
  background: var(--sh-warn-soft);
  color: var(--sh-warn);
  font-size: 11px;
  line-height: 1.5;
  text-align: center;
}

.frame {
  position: relative;
  flex: none;
  box-sizing: border-box;
  max-width: 100%;
  border-radius: var(--sh-r-md);
  overflow: hidden;
  background: var(--sh-chip);
  border: 1px solid var(--sh-line);
}

.frame.is-audio { background: var(--sh-field); }

.media {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: var(--sh-media-bg);
  cursor: pointer;
}

.media.is-hidden { display: none; }

.audio-face {
  position: absolute;
  inset: 0 0 50px 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  cursor: pointer;
}

.audio-bars {
  display: flex;
  align-items: center;
  gap: 3px;
  height: 46%;
  width: 62%;
}

.audio-bars i {
  flex: 1;
  border-radius: 2px;
  background: var(--sh-accent);
  opacity: 0.35;
}

.audio-name {
  font-size: 11.5px;
  color: var(--sh-text-3);
  max-width: 70%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.frame.is-audio .frame-play {
  top: calc(50% - 24px);
}

.frame-play {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  display: grid;
  place-items: center;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  background: var(--sh-media-scrim);
  color: var(--sh-media-text);
  box-shadow: var(--sh-shadow-pop);
  border: 1px solid var(--sh-glass-border);
  backdrop-filter: blur(8px);
  opacity: 0.94;
  transition: transform var(--sh-t-fast) ease, opacity var(--sh-t-fast) ease, box-shadow var(--sh-t-fast) ease;
}

.frame-play :deep(svg) {
  margin-left: 2px;
}

.frame-play:hover {
  opacity: 1;
  transform: translate(-50%, -50%) scale(1.06);
}

.frame-play:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px var(--sh-accent-ring), var(--sh-shadow-pop);
}

.frame-sub {
  position: absolute;
  left: 50%;
  bottom: 58px;
  transform: translateX(-50%);
  max-width: 84%;
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 5px 12px;
  border-radius: 8px;
  background: var(--sh-media-scrim);
  color: var(--sh-media-text);
  font-size: 13px;
  line-height: 1.5;
  text-align: center;
  pointer-events: none;
}

.frame-sub b {
  flex: none;
  font-size: 10.5px;
  font-weight: 600;
  color: var(--sh-media-sub);
}

.frame-sub span { word-break: break-word; }

/* ---- 融合式播放控制栏 ---- */
.player-bar {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 3;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 16px 12px 8px;
  background: linear-gradient(to top, var(--sh-media-scrim) 0%, transparent 100%);
  color: var(--sh-media-text);
  transition: opacity var(--sh-t-fast) ease;
}

.frame.is-playing:not(.is-audio):not(:hover):not(:focus-within):not(.is-scrubbing) .player-bar {
  opacity: 0;
}

.frame.is-audio .player-bar {
  padding: 6px 12px 8px;
  background: var(--sh-panel);
  border-top: 1px solid var(--sh-line-soft);
  color: var(--sh-text);
}

.player-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.tp-play {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  flex: none;
  border-radius: 50%;
  background: var(--sh-accent);
  color: var(--sh-accent-contrast);
  transition: filter var(--sh-t-fast) ease, box-shadow var(--sh-t-fast) ease;
}

.tp-play:hover { filter: brightness(1.08); }

.tp-play:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}

.tp-time {
  flex: none;
  font-family: var(--sh-mono);
  font-size: 11px;
  color: var(--sh-media-text);
  font-variant-numeric: tabular-nums;
}

.tp-time span { color: var(--sh-media-sub); }

.frame.is-audio .tp-time { color: var(--sh-text-2); }
.frame.is-audio .tp-time span { color: var(--sh-text-4); }

.tp-rate {
  flex: none;
  height: 20px;
  padding: 0 6px;
  border-radius: var(--sh-r-2xs);
  border: 1px solid var(--sh-glass-border);
  background: var(--sh-mask);
  color: var(--sh-media-text);
  font-family: var(--sh-mono);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  transition: background var(--sh-t-fast) ease, color var(--sh-t-fast) ease;
}

.tp-rate:hover {
  background: var(--sh-accent);
  color: var(--sh-accent-contrast);
  border-color: var(--sh-accent);
}

.frame.is-audio .tp-rate {
  border-color: var(--sh-line);
  background: var(--sh-chip);
  color: var(--sh-text-2);
}

.frame.is-audio .tp-rate:hover {
  border-color: var(--sh-accent);
  color: var(--sh-accent);
  background: var(--sh-accent-soft);
}

.tp-bar-wrap {
  position: relative;
  display: flex;
  align-items: center;
  width: 100%;
  height: 12px;
}

.tp-cut-track {
  position: absolute;
  left: 0;
  right: 0;
  top: 50%;
  height: 5px;
  transform: translateY(-50%);
  pointer-events: none;
  z-index: 1;
}

.tp-cut-mark {
  position: absolute;
  top: 0;
  bottom: 0;
  border-radius: 2px;
  background: var(--sh-danger);
  opacity: 0.7;
}

.tp-bar {
  position: relative;
  z-index: 2;
  width: 100%;
  height: 12px;
  margin: 0;
  appearance: none;
  background: transparent;
  cursor: pointer;
}

.tp-bar::-webkit-slider-runnable-track {
  height: 3px;
  border-radius: 999px;
  background: linear-gradient(
    to right,
    var(--sh-accent) 0%,
    var(--sh-accent) var(--p, 0%),
    var(--sh-glass-border) var(--p, 0%),
    var(--sh-glass-border) 100%
  );
  transition: height var(--sh-t-fast) ease;
}

.frame.is-audio .tp-bar::-webkit-slider-runnable-track {
  background: linear-gradient(
    to right,
    var(--sh-accent) 0%,
    var(--sh-accent) var(--p, 0%),
    var(--sh-track) var(--p, 0%),
    var(--sh-track) 100%
  );
}

.tp-bar:hover::-webkit-slider-runnable-track {
  height: 5px;
}

.tp-bar::-webkit-slider-thumb {
  appearance: none;
  width: 11px;
  height: 11px;
  margin-top: -4px;
  border-radius: 50%;
  background: var(--sh-accent);
  border: 2px solid var(--sh-panel);
  box-shadow: var(--sh-shadow-1);
}

.tp-bar::-moz-range-track {
  height: 3px;
  border-radius: 999px;
  background: var(--sh-glass-border);
}

.frame.is-audio .tp-bar::-moz-range-track {
  background: var(--sh-track);
}

.tp-bar::-moz-range-progress {
  height: 3px;
  border-radius: 999px;
  background: var(--sh-accent);
}

.tp-bar::-moz-range-thumb {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--sh-accent);
  border: 2px solid var(--sh-panel);
}

.tp-bar:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
  border-radius: 4px;
}

.tp-overlay {
  margin-left: auto;
  flex: none;
}

.frame:not(.is-audio) .tp-overlay :deep(.sh-seg) {
  background: var(--sh-mask);
  border-color: var(--sh-glass-border);
}

.tp-overlay :deep(.sh-seg-btn) {
  height: 20px;
  padding: 0 7px;
  font-size: 10.5px;
}

.frame:not(.is-audio) .tp-overlay :deep(.sh-seg-btn:not([aria-checked='true'])) {
  color: var(--sh-media-sub);
}

/* ---- 分隔条 ---- */
.split {
  position: relative;
  display: grid;
  place-items: center;
  margin: 2px 0;
  border-radius: var(--sh-r-xs);
  cursor: row-resize;
  touch-action: none;
  transition: background var(--sh-t-fast) ease;
}

.split i {
  width: 48px;
  height: 4px;
  border-radius: 999px;
  background: var(--sh-line);
  transition: background var(--sh-t-fast) ease, width var(--sh-t-fast) ease;
}

.split:hover,
:global(body.is-row-resizing) .split {
  background: var(--sh-chip);
}

.split:hover i,
.split:focus-visible i,
:global(body.is-row-resizing) .split i {
  width: 72px;
  background: var(--sh-accent);
}

.split:focus-visible {
  outline: none;
}

.panel {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-md);
  background: var(--sh-panel);
  box-shadow: var(--sh-shadow-1);
  overflow: hidden;
}

.panel-bar {
  flex: none;
  height: 36px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 8px 0 8px;
  border-bottom: 1px solid var(--sh-line-soft);
}

.panel-modes :deep(.sh-seg-btn) {
  height: 22px;
  padding: 0 10px;
  font-size: 11.5px;
}

.bar-hint {
  font-size: 10.5px;
  color: var(--sh-text-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bar-grow { flex: 1; }

.bar-toggle {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 5px;
  color: var(--sh-text-3);
}

.bar-toggle:hover { background: var(--sh-chip); color: var(--sh-accent); }

.panel-body {
  flex: 1;
  min-height: 0;
  padding: 6px 10px 8px;
}
</style>
