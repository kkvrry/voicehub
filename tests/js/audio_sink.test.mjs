// @ts-check
import assert from 'node:assert/strict'
import { register } from 'node:module'
import { afterEach, beforeEach, test } from 'node:test'

register(new URL('./_vite_loader.mjs', import.meta.url))

/** @type {Array<FakeAudioContext>} */
const createdContexts = []
/** @type {'ok' | 'reject' | 'hang'} */
let resumeMode = 'ok'
/** @type {'suspended' | 'running'} */
let initialState = 'suspended'

class FakeAudioContext {
  constructor() {
    /** @type {'suspended' | 'running' | 'closed'} */
    this.state = initialState
    this.currentTime = 0
    this.destination = { kind: 'destination' }
    this.resumeCalls = 0
    this.suspendCalls = 0
    this.closed = false
    /** @type {Map<string, Set<() => void>>} */
    this._listeners = new Map()
    this.osc = {
      type: 'sine',
      frequency: { value: 0 },
      started: false,
      stopped: false,
      connected: null,
      /** @param {any} node */
      connect(node) {
        this.connected = node
      },
      start() {
        this.started = true
      },
      stop() {
        this.stopped = true
      },
      disconnect() {},
    }
    this.gainNode = {
      gain: {
        value: 0,
        cancelScheduledValues() {},
        /** @param {number} v */
        setValueAtTime(v) {
          this.value = v
        },
        /** @param {number} v */
        linearRampToValueAtTime(v) {
          this.value = v
        },
      },
      connected: null,
      /** @param {any} node */
      connect(node) {
        this.connected = node
      },
      disconnect() {},
    }
    createdContexts.push(this)
  }

  createOscillator() {
    return this.osc
  }

  createGain() {
    return this.gainNode
  }

  /** @param {string} type @param {() => void} fn */
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, new Set())
    this._listeners.get(type)?.add(fn)
  }

  /** @param {string} type */
  _emit(type) {
    for (const fn of this._listeners.get(type) || []) fn()
  }

  resume() {
    this.resumeCalls += 1
    if (resumeMode === 'reject') return Promise.reject(new Error('blocked'))
    if (resumeMode === 'hang') return new Promise(() => {})
    this.state = 'running'
    this._emit('statechange')
    return Promise.resolve()
  }

  suspend() {
    this.suspendCalls += 1
    this.state = 'suspended'
    this._emit('statechange')
    return Promise.resolve()
  }

  close() {
    this.closed = true
    this.state = 'closed'
    return Promise.resolve()
  }
}

class FakeAudioElement {
  constructor() {
    this.id = ''
    this.preload = ''
    this.controls = false
    this._src = ''
    this.paused = true
    this.currentTime = 0
    this.duration = NaN
    this.playCalls = 0
    this.pauseCalls = 0
    /** @type {string[]} */
    this.srcHistory = []
    /** @type {Map<string, Set<() => void>>} */
    this._listeners = new Map()
  }

  get src() {
    return this._src
  }

  set src(val) {
    this._src = String(val || '')
    this.srcHistory.push(this._src)
    this.currentTime = 0
    this.duration = 4.0
  }

  play() {
    this.playCalls += 1
    this.paused = false
    this.emit('play')
    return Promise.resolve()
  }

  pause() {
    this.pauseCalls += 1
    const wasPlaying = !this.paused
    this.paused = true
    if (wasPlaying) this.emit('pause')
  }

  /** @param {string} type @param {() => void} fn */
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, new Set())
    this._listeners.get(type)?.add(fn)
  }

  /** @param {string} type @param {() => void} fn */
  removeEventListener(type, fn) {
    this._listeners.get(type)?.delete(fn)
  }

  /** @param {string} type */
  emit(type) {
    for (const fn of [...(this._listeners.get(type) || [])]) fn()
  }
}

/** @type {FakeAudioElement[]} */
const createdAudioEls = []

/** @type {Map<string, Set<() => void>>} */
const windowListeners = new Map()
/** @type {Map<string, Set<() => void>>} */
const documentListeners = new Map()

Object.defineProperty(globalThis, 'window', {
  configurable: true,
  value: {
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
    /** @param {string} type @param {() => void} fn */
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, new Set())
      windowListeners.get(type)?.add(fn)
    },
  },
})

Object.defineProperty(globalThis, 'document', {
  configurable: true,
  value: {
    visibilityState: 'visible',
    body: {
      appendChild() {},
    },
    /** @param {string} tag */
    createElement(tag) {
      if (tag === 'audio') {
        const el = new FakeAudioElement()
        createdAudioEls.push(el)
        return el
      }
      return { content: {} }
    },
    /** @param {string} type @param {() => void} fn */
    addEventListener(type, fn) {
      if (!documentListeners.has(type)) documentListeners.set(type, new Set())
      documentListeners.get(type)?.add(fn)
    },
  },
})

Object.defineProperty(globalThis, 'AudioContext', {
  configurable: true,
  value: FakeAudioContext,
})

const audioSink = await import('../../web/src/utils/audioSink.ts')
const playback = await import('../../web/src/store/playback.js')
const { store } = await import('../../web/src/store/state.ts')

const wait = (/** @type {number} */ ms) => new Promise((resolve) => setTimeout(resolve, ms))

beforeEach(() => {
  createdContexts.length = 0
  resumeMode = 'ok'
  initialState = 'suspended'
  Object.defineProperty(globalThis, 'AudioContext', {
    configurable: true,
    value: FakeAudioContext,
  })
  audioSink.resetAudioSinkForTest({
    warmupMs: 60,
    resumeTimeoutMs: 50,
    idleSuspendMs: 120,
  })
  playback.stop()
  const el = /** @type {any} */ (playback.el)
  el.playCalls = 0
  el.pauseCalls = 0
  el.srcHistory.length = 0
  el._src = ''
  el.paused = true
})

afterEach(() => {
  playback.stop()
  audioSink.resetAudioSinkForTest()
})

test('audioSink: cold start waits warmup window, subsequent call is immediate', async () => {
  assert.equal(audioSink.isAudioSinkWarm(), false)
  const t0 = performance.now()
  await audioSink.ensureAudioSinkReady()
  const elapsed = performance.now() - t0
  assert.ok(elapsed >= 45, `expected warmup wait >= 45ms, got ${elapsed.toFixed(1)}ms`)
  assert.equal(audioSink.isAudioSinkWarm(), true)
  assert.equal(createdContexts.length, 1)
  assert.equal(createdContexts[0].osc.started, true)
  assert.equal(createdContexts[0].osc.frequency.value, 25)
  assert.ok(createdContexts[0].gainNode.gain.value > 0 && createdContexts[0].gainNode.gain.value < 0.0005)

  const t1 = performance.now()
  await audioSink.ensureAudioSinkReady()
  const elapsedWarm = performance.now() - t1
  assert.ok(elapsedWarm < 25, `expected warm fast-path < 25ms, got ${elapsedWarm.toFixed(1)}ms`)
})

test('audioSink: early wake reduces cold-start wait to zero after warmup window', async () => {
  const ok = await audioSink.wakeAudioSink()
  assert.equal(ok, true)
  await wait(70)
  assert.equal(audioSink.isAudioSinkWarm(), true)

  const t0 = performance.now()
  await audioSink.ensureAudioSinkReady()
  assert.ok(performance.now() - t0 < 20)
})

test('audioSink: active media element blocks idle suspend until pause/ended', async () => {
  const fake = new FakeAudioElement()
  const untrack = audioSink.trackAudioElement(/** @type {any} */ (fake))
  await audioSink.ensureAudioSinkReady()
  const ctx = createdContexts[0]

  fake.emit('play')
  await wait(160)
  assert.equal(ctx.state, 'running', 'must stay running while audio is actively playing')
  assert.equal(ctx.suspendCalls, 0)

  fake.emit('ended')
  await wait(190)
  assert.equal(ctx.state, 'suspended', 'must auto-suspend after idle timeout once playback stops')
  assert.equal(audioSink.isAudioSinkWarm(), false)
  untrack()
})

test('audioSink: missing or hung AudioContext never blocks playback', async () => {
  Object.defineProperty(globalThis, 'AudioContext', {
    configurable: true,
    value: undefined,
  })
  audioSink.resetAudioSinkForTest({ warmupMs: 60, resumeTimeoutMs: 40 })
  const t0 = performance.now()
  await audioSink.ensureAudioSinkReady()
  assert.ok(performance.now() - t0 < 25)

  Object.defineProperty(globalThis, 'AudioContext', {
    configurable: true,
    value: FakeAudioContext,
  })
  resumeMode = 'hang'
  audioSink.resetAudioSinkForTest({ warmupMs: 60, resumeTimeoutMs: 40 })
  const t1 = performance.now()
  await audioSink.ensureAudioSinkReady()
  const hungElapsed = performance.now() - t1
  assert.ok(hungElapsed >= 30 && hungElapsed < 150, `expected bounded timeout, got ${hungElapsed.toFixed(1)}ms`)
})

test('playback: cold play waits for warmup; warm play starts synchronously; pause cancels pending play', async () => {
  const el = /** @type {any} */ (playback.el)
  assert.equal(el.preload, 'auto')

  // 1) Cold start: does not invoke el.play() synchronously, waits for warmup.
  playback.play({ url: '/api/v1/audio/v1/a.wav', label: 'A' })
  assert.equal(store.player.playing, true)
  assert.equal(el.playCalls, 0)
  assert.equal(playback.liveFraction(), 0)

  await wait(85)
  assert.equal(el.playCalls, 1)
  assert.equal(el.src, '/api/v1/audio/v1/a.wav')
  assert.equal(audioSink.isAudioSinkWarm(), true)

  // 2) Warm start: switches track and calls el.play() synchronously.
  playback.play({ url: '/api/v1/audio/v1/b.wav', label: 'B' })
  assert.equal(el.playCalls, 2)
  assert.equal(el.src, '/api/v1/audio/v1/b.wav')

  // 3) Cancel during cold warmup: pause before warmup finishes must NOT start playback.
  playback.stop()
  audioSink.resetAudioSinkForTest({ warmupMs: 80, resumeTimeoutMs: 40, idleSuspendMs: 200 })
  el.playCalls = 0
  playback.play({ url: '/api/v1/audio/v1/c.wav', label: 'C' })
  assert.equal(store.player.playing, true)
  assert.equal(el.playCalls, 0)
  playback.togglePlay()
  assert.equal(store.player.playing, false)

  await wait(110)
  assert.equal(el.playCalls, 0, 'cancelled cold play must not start after warmup finishes')
})
