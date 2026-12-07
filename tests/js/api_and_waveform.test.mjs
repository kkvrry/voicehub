// @ts-check
import assert from 'node:assert/strict'
import { register } from 'node:module'
import { beforeEach, test } from 'node:test'

register(new URL('./_vite_loader.mjs', import.meta.url))

/** @type {string[]} */
const assignedLocations = []
/** @type {Array<{ href: string, download: string, clicked: boolean }>} */
const createdLinks = []
/** @type {string[]} */
const createdBlobUrls = []
/** @type {string[]} */
const revokedBlobUrls = []
/** @type {Array<{ url: string, init: any }>} */
const fetchCalls = []
/** @type {(url: string, init?: any) => Promise<Response>} */
let fetchImpl = async () => new Response('{}', { status: 200 })

Object.defineProperty(globalThis, 'window', {
  configurable: true,
  value: {
    location: {
      pathname: '/audiobook',
      search: '?book=demo',
      /** @param {string} url */
      assign: (url) => {
        assignedLocations.push(url)
      },
    },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    OfflineAudioContext: class FakeOfflineAudioContext {
      /** @param {ArrayBuffer} raw */
      async decodeAudioData(raw) {
        const len = Math.max(256, raw.byteLength || 256)
        const channel = new Float32Array(len)
        for (let i = 0; i < len; i += 1) {
          channel[i] = Math.sin((i / len) * Math.PI * 8) * 0.5
        }
        return {
          duration: 2.5,
          getChannelData: () => channel,
        }
      }
    },
  },
})

Object.defineProperty(globalThis, 'document', {
  configurable: true,
  value: {
    /** @param {string} tag */
    createElement: (tag) => {
      assert.equal(tag, 'a')
      const link = {
        href: '',
        download: '',
        clicked: false,
        click() {
          this.clicked = true
        },
      }
      createdLinks.push(link)
      return link
    },
  },
})

const origCreateObjectURL = URL.createObjectURL
const origRevokeObjectURL = URL.revokeObjectURL
let blobSeq = 0

URL.createObjectURL = () => {
  const url = `blob:voicehub-test-${++blobSeq}`
  createdBlobUrls.push(url)
  return url
}

URL.revokeObjectURL = (url) => {
  revokedBlobUrls.push(url)
}

Object.defineProperty(globalThis, 'fetch', {
  configurable: true,
  /** @param {string} url @param {any} init */
  value: (url, init) => {
    fetchCalls.push({ url, init })
    return fetchImpl(url, init)
  },
})

const hostApi = await import('../../web/src/api')
const realtimeChatApi = await import('../../web/src/producers/realtime_chat/api.js')
const waveform = await import('../../web/src/composables/waveform.js')

beforeEach(() => {
  assignedLocations.length = 0
  createdLinks.length = 0
  createdBlobUrls.length = 0
  revokedBlobUrls.length = 0
  fetchCalls.length = 0
  waveform.clearWaveformCache()
})

test('downloadBlob downloads file and defers URL.revokeObjectURL to avoid release race', async () => {
  fetchImpl = async () =>
    new Response(new Uint8Array([1, 2, 3, 4]), {
      status: 200,
      headers: { 'content-type': 'application/zip' },
    })

  const blob = await hostApi.downloadBlob('/api/v1/producers/audiobook/projects/p1/export', '三体.zip', {
    revokeDelayMs: 25,
  })

  assert.equal(blob.size, 4)
  assert.equal(fetchCalls.length, 1)
  assert.ok(fetchCalls[0].init?.signal instanceof AbortSignal)
  assert.equal(createdLinks.length, 1)
  assert.equal(createdLinks[0].download, '三体.zip')
  assert.equal(createdLinks[0].href, createdBlobUrls[0])
  assert.equal(createdLinks[0].clicked, true)
  // 触发点击后不得同步 revoke，避免浏览器异步接管下载前失效。
  assert.deepEqual(revokedBlobUrls, [])

  await new Promise((resolve) => setTimeout(resolve, 60))
  assert.deepEqual(revokedBlobUrls, [createdBlobUrls[0]])
})

test('downloadBlob redirects to login on 401 without triggering browser download', async () => {
  fetchImpl = async () => new Response('{"error":{"message":"unauthorized"}}', { status: 401 })

  await assert.rejects(
    () => hostApi.downloadBlob('/api/v1/producers/audiobook/projects/p1/export/m4b', 'demo.m4b'),
    /登录已失效/
  )

  assert.deepEqual(assignedLocations, ['/login?next=%2Faudiobook%3Fbook%3Ddemo'])
  assert.equal(createdBlobUrls.length, 0)
  assert.equal(createdLinks.length, 0)
})

test('downloadBlob extracts backend error.message and status on non-OK response', async () => {
  fetchImpl = async () =>
    new Response(JSON.stringify({ error: { message: '章节尚未合并完成' } }), {
      status: 409,
      headers: { 'content-type': 'application/json' },
    })

  await assert.rejects(
    () => hostApi.downloadBlob('/api/v1/producers/audiobook/projects/p1/export', 'demo.zip'),
    (error) => {
      assert.ok(error instanceof Error)
      assert.equal(error.message, '章节尚未合并完成')
      assert.equal(/** @type {any} */ (error).status, 409)
      return true
    }
  )
  assert.equal(createdLinks.length, 0)
})

test('downloadBlob maps TimeoutError to friendly timeout message', async () => {
  fetchImpl = async () => {
    const err = new Error('timed out')
    err.name = 'TimeoutError'
    throw err
  }

  await assert.rejects(
    () => hostApi.downloadBlob('/api/v1/export', 'demo.zip', { timeout: 5000 }),
    /下载超时.*5 秒/
  )
})

test('realtime_chat synthesizeAudio redirects via toLogin() on 401', async () => {
  fetchImpl = async () => new Response('{}', { status: 401 })

  await assert.rejects(
    () => realtimeChatApi.synthesizeAudio({ text: '你好', voice_id: 'v1' }),
    /登录已失效/
  )

  assert.deepEqual(assignedLocations, ['/login?next=%2Faudiobook%3Fbook%3Ddemo'])
})

test('listRequest unwraps list envelope and handles direct arrays', async () => {
  fetchImpl = async () =>
    new Response(JSON.stringify({ object: 'list', data: [{ id: 'v1' }, { id: 'v2' }] }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })
  const wrapped = await hostApi.listRequest('/api/v1/voices')
  assert.deepEqual(wrapped, [{ id: 'v1' }, { id: 'v2' }])

  fetchImpl = async () =>
    new Response(JSON.stringify([{ id: 'v3' }]), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })
  const plain = await hostApi.listRequest('/api/v1/voices')
  assert.deepEqual(plain, [{ id: 'v3' }])
})

test('waveform cache enforces LRU bound, promotes hits, and supports invalidation', async () => {
  fetchImpl = async () => new Response(new Uint8Array(512), { status: 200 })

  const limit = waveform.MAX_CACHE_ENTRIES
  assert.ok(limit > 0)

  // 填满到上限
  for (let i = 0; i < limit; i += 1) {
    const res = await waveform.loadWaveform(`/audio/${i}.wav`)
    assert.equal(res.peaks.length, waveform.POINTS)
    assert.equal(res.duration, 2.5)
  }
  assert.equal(waveform.waveformCacheSize(), limit)
  assert.equal(fetchCalls.length, limit)

  // 命中 /audio/0.wav：不重新请求，并将其提升为最近使用
  const hit = await waveform.loadWaveform('/audio/0.wav')
  assert.equal(hit.peaks.length, waveform.POINTS)
  assert.equal(fetchCalls.length, limit)

  // 再写入一条新 URL：应淘汰最久未用的 /audio/1.wav，而不是刚命中的 /audio/0.wav
  await waveform.loadWaveform('/audio/overflow.wav')
  assert.equal(waveform.waveformCacheSize(), limit)
  assert.equal(fetchCalls.length, limit + 1)

  // /audio/0.wav 仍在缓存中（无新增 fetch）
  await waveform.loadWaveform('/audio/0.wav')
  assert.equal(fetchCalls.length, limit + 1)

  // /audio/1.wav 已被淘汰，重新加载会触发新 fetch
  await waveform.loadWaveform('/audio/1.wav')
  assert.equal(fetchCalls.length, limit + 2)
  assert.equal(waveform.waveformCacheSize(), limit)

  // invalidateWaveform 会摘除指定 URL 缓存
  waveform.invalidateWaveform('/audio/0.wav')
  assert.equal(waveform.waveformCacheSize(), limit - 1)
  await waveform.loadWaveform('/audio/0.wav')
  assert.equal(fetchCalls.length, limit + 3)

  // resample 满足 WaveBars 的 96 点降采样契约
  const downsampled = waveform.resample(hit.peaks, 96)
  assert.equal(downsampled.length, 96)
})

test('restore URL helpers after suite finishes cleanly', () => {
  URL.createObjectURL = origCreateObjectURL
  URL.revokeObjectURL = origRevokeObjectURL
  assert.equal(typeof URL.createObjectURL, 'function')
})
