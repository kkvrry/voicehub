/**
 * 音频输出通道预热与保活。
 *
 * 解决首次播放（或静默一段时间后再播放）前 0.2~0.5 秒被吞音的问题：
 * Windows WASAPI、声卡省电驱动（Realtek/Intel SST）、USB DAC、HDMI 显示器音箱与
 * 蓝牙 A2DP 耳机在无音频流时会进入待机/静音，`<audio>` 刚开播时时钟已走动，但硬件
 * 唤醒与淡出静音需要 150~400ms，导致语音开头的字被截掉；第二次播放时通道已醒所以正常。
 *
 * 策略：
 * 1. 用一个独立 `AudioContext` 输出 25Hz、-76.5 dBFS（±5 LSB / 16-bit）的次可听正弦波：
 *    - 低于人耳 25Hz 听阈（+65 dB SPL）30 dB 以上，且远低于 Chrome 标签页喇叭图标阈值（-60 dBFS）；
 *    - 非零 PCM 样本可真正唤醒并保持 WASAPI / USB DAC / HDMI / 蓝牙链路活跃。
 * 2. 在页面交互（`pointerdown` / `keydown`）时提前唤醒通道：用户点到播放键前通道通常已预热完毕，
 *    起播零额外延迟；若通道仍处于冷启动状态，`ensureAudioSinkReady()` 只补齐剩余预热窗口。
 * 3. 空闲超过 45 秒或标签页切到后台且无播放时自动挂起，不长期占用电池或蓝牙链路。
 */

const KEEPALIVE_HZ = 25
const KEEPALIVE_GAIN = 0.00015
const DEFAULT_WARMUP_MS = 320
const DEFAULT_RESUME_TIMEOUT_MS = 120
const DEFAULT_IDLE_SUSPEND_MS = 45_000
const RAMP_SEC = 0.01

type AudioContextCtor = new () => AudioContext

type GlobalAudio = typeof globalThis & {
  AudioContext?: AudioContextCtor
  webkitAudioContext?: AudioContextCtor
}

export interface AudioSinkConfig {
  warmupMs?: number
  resumeTimeoutMs?: number
  idleSuspendMs?: number
}

let warmupMs = DEFAULT_WARMUP_MS
let resumeTimeoutMs = DEFAULT_RESUME_TIMEOUT_MS
let idleSuspendMs = DEFAULT_IDLE_SUSPEND_MS

let ctx: AudioContext | null = null
let gain: GainNode | null = null
let osc: OscillatorNode | null = null
let warmedAt = 0
let resumeJob: Promise<boolean> | null = null
let idleTimer: ReturnType<typeof setTimeout> | null = null
let suspendTimer: ReturnType<typeof setTimeout> | null = null
let activeCount = 0
let gesturesBound = false

function now(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function resolveAudioContextCtor(): AudioContextCtor | null {
  const scope = globalThis as GlobalAudio
  return scope.AudioContext || scope.webkitAudioContext || null
}

function clearTimers(): void {
  if (idleTimer !== null) {
    globalThis.clearTimeout(idleTimer)
    idleTimer = null
  }
  if (suspendTimer !== null) {
    globalThis.clearTimeout(suspendTimer)
    suspendTimer = null
  }
}

function ensureContext(): AudioContext | null {
  if (ctx) return ctx
  const Ctor = resolveAudioContextCtor()
  if (!Ctor) return null
  try {
    const context = new Ctor()
    const oscillator = context.createOscillator()
    const gainNode = context.createGain()
    oscillator.type = 'sine'
    oscillator.frequency.value = KEEPALIVE_HZ
    gainNode.gain.value = 0
    oscillator.connect(gainNode)
    gainNode.connect(context.destination)
    oscillator.start()
    context.addEventListener?.('statechange', () => {
      if (ctx !== context) return
      if (context.state !== 'running') warmedAt = 0
    })
    ctx = context
    osc = oscillator
    gain = gainNode
    return context
  } catch {
    return null
  }
}

function activateKeepAlive(context: AudioContext): void {
  if (suspendTimer !== null) {
    globalThis.clearTimeout(suspendTimer)
    suspendTimer = null
  }
  if (gain) {
    try {
      const t = context.currentTime
      gain.gain.cancelScheduledValues(t)
      gain.gain.setValueAtTime(gain.gain.value, t)
      gain.gain.linearRampToValueAtTime(KEEPALIVE_GAIN, t + RAMP_SEC)
    } catch {
      gain.gain.value = KEEPALIVE_GAIN
    }
  }
  if (!warmedAt) warmedAt = now()
}

function scheduleIdleSuspend(): void {
  if (idleTimer !== null) {
    globalThis.clearTimeout(idleTimer)
    idleTimer = null
  }
  if (activeCount > 0 || !ctx || ctx.state !== 'running') return
  idleTimer = globalThis.setTimeout(() => {
    idleTimer = null
    suspendAudioSink()
  }, idleSuspendMs)
}

/** 空闲或页面隐藏时挂起保活上下文，避免长期占用音频设备。 */
export function suspendAudioSink(): void {
  if (activeCount > 0 || !ctx || ctx.state !== 'running') return
  const context = ctx
  warmedAt = 0
  if (idleTimer !== null) {
    globalThis.clearTimeout(idleTimer)
    idleTimer = null
  }
  if (gain) {
    try {
      const t = context.currentTime
      gain.gain.cancelScheduledValues(t)
      gain.gain.setValueAtTime(gain.gain.value, t)
      gain.gain.linearRampToValueAtTime(0, t + RAMP_SEC)
    } catch {
      gain.gain.value = 0
    }
  }
  if (suspendTimer !== null) globalThis.clearTimeout(suspendTimer)
  suspendTimer = globalThis.setTimeout(() => {
    suspendTimer = null
    if (ctx !== context || activeCount > 0 || warmedAt > 0) return
    void context.suspend().catch(() => {})
  }, Math.ceil(RAMP_SEC * 1000) + 10)
}

/** 唤醒音频输出通道并刷新空闲计时。返回通道是否已处于 running。 */
export function wakeAudioSink(): Promise<boolean> {
  const context = ensureContext()
  if (!context) return Promise.resolve(false)

  if (context.state === 'running') {
    activateKeepAlive(context)
    scheduleIdleSuspend()
    return Promise.resolve(true)
  }

  if (resumeJob) return resumeJob

  const job = new Promise<boolean>((resolve) => {
    let settled = false
    const finish = (running: boolean): void => {
      if (settled) return
      settled = true
      if (resumeJob === job) resumeJob = null
      if (running && ctx === context && context.state === 'running') {
        activateKeepAlive(context)
        scheduleIdleSuspend()
        resolve(true)
        return
      }
      resolve(false)
    }

    const timer = globalThis.setTimeout(() => {
      finish(context.state === 'running')
    }, resumeTimeoutMs)

    try {
      Promise.resolve(context.resume()).then(
        () => {
          globalThis.clearTimeout(timer)
          finish(context.state === 'running')
        },
        () => {
          globalThis.clearTimeout(timer)
          finish(false)
        }
      )
    } catch {
      globalThis.clearTimeout(timer)
      finish(false)
    }
  })

  resumeJob = job
  return job
}

/** 音频通道是否已完成预热（可直接同步起播，无需等待）。 */
export function isAudioSinkWarm(): boolean {
  return Boolean(ctx && ctx.state === 'running' && warmedAt > 0 && now() - warmedAt >= warmupMs)
}

/** 确保音频输出通道已唤醒并度过硬件冷启动窗口；无 AudioContext 或受限时立即放行。 */
export async function ensureAudioSinkReady(): Promise<void> {
  if (isAudioSinkWarm()) {
    scheduleIdleSuspend()
    return
  }
  const running = await wakeAudioSink()
  if (!running || !warmedAt) return
  while (ctx && ctx.state === 'running' && warmedAt > 0) {
    const remaining = warmupMs - (now() - warmedAt)
    if (remaining <= 0) break
    await new Promise<void>((resolve) => {
      globalThis.setTimeout(resolve, Math.ceil(remaining))
    })
  }
  if (ctx && ctx.state === 'running') scheduleIdleSuspend()
}

/** 记录一条媒体播放进入/退出活跃态，防止长音频播放中途触发空闲挂起。 */
export function trackAudioElement(media: HTMLMediaElement | null | undefined): () => void {
  if (!media || typeof media.addEventListener !== 'function') return () => {}
  let active = false

  const enter = (): void => {
    if (active) return
    active = true
    activeCount += 1
    if (idleTimer !== null) {
      globalThis.clearTimeout(idleTimer)
      idleTimer = null
    }
    if (suspendTimer !== null) {
      globalThis.clearTimeout(suspendTimer)
      suspendTimer = null
    }
    void wakeAudioSink()
  }

  const leave = (): void => {
    if (!active) return
    active = false
    activeCount = Math.max(0, activeCount - 1)
    if (activeCount === 0) scheduleIdleSuspend()
  }

  media.addEventListener('play', enter)
  media.addEventListener('playing', enter)
  media.addEventListener('pause', leave)
  media.addEventListener('ended', leave)
  media.addEventListener('error', leave)

  return () => {
    media.removeEventListener('play', enter)
    media.removeEventListener('playing', enter)
    media.removeEventListener('pause', leave)
    media.removeEventListener('ended', leave)
    media.removeEventListener('error', leave)
    leave()
  }
}

/** 绑定全局用户手势提前唤醒（幂等）：鼠标按下或按键时即刻预热通道。 */
export function bindAudioSinkGestures(): void {
  if (gesturesBound) return
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return
  gesturesBound = true

  const onGesture = (): void => {
    if (isAudioSinkWarm()) {
      scheduleIdleSuspend()
      return
    }
    void wakeAudioSink()
  }

  window.addEventListener('pointerdown', onGesture, { capture: true, passive: true })
  window.addEventListener('keydown', onGesture, { capture: true, passive: true })

  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden' && activeCount === 0) {
        suspendAudioSink()
      }
    })
  }
}

/** 仅供单测使用：覆盖计时参数并重置内部状态。 */
export function resetAudioSinkForTest(config: AudioSinkConfig = {}): void {
  clearTimers()
  if (osc) {
    try {
      osc.stop()
      osc.disconnect()
    } catch {
      // ignore
    }
  }
  if (gain) {
    try {
      gain.disconnect()
    } catch {
      // ignore
    }
  }
  if (ctx) {
    try {
      void ctx.close?.()
    } catch {
      // ignore
    }
  }
  ctx = null
  gain = null
  osc = null
  warmedAt = 0
  resumeJob = null
  activeCount = 0
  warmupMs = config.warmupMs ?? DEFAULT_WARMUP_MS
  resumeTimeoutMs = config.resumeTimeoutMs ?? DEFAULT_RESUME_TIMEOUT_MS
  idleSuspendMs = config.idleSuspendMs ?? DEFAULT_IDLE_SUSPEND_MS
}

bindAudioSinkGestures()
