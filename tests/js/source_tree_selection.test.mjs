// @ts-check
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { register } from 'node:module'
import path from 'node:path'
import { beforeEach, test } from 'node:test'

register(new URL('./_vite_loader.mjs', import.meta.url))

const ROOT = path.resolve(import.meta.dirname, '..', '..')
const WEB_SRC = path.join(ROOT, 'web', 'src')

/** @type {Map<string, string>} */
const storage = new Map()
/** @type {Array<{ url: string, init: any }>} */
const fetchCalls = []
/** @type {(url: string, init?: any) => Promise<Response>} */
let fetchImpl = async () => new Response('{}', { status: 200 })

Object.defineProperty(globalThis, 'document', {
  configurable: true,
  value: {
    documentElement: { dataset: {} },
    body: { appendChild: () => {} },
    createElement: () => ({
      addEventListener: () => {},
      removeEventListener: () => {},
      pause: () => {},
      load: () => {},
      play: async () => {},
      src: '',
      currentTime: 0,
      duration: 0,
      paused: true,
    }),
  },
})

const localStorageMock = {
  /** @param {string} k */
  getItem: (k) => (storage.has(k) ? storage.get(k) ?? null : null),
  /** @param {string} k @param {string} v */
  setItem: (k, v) => {
    storage.set(k, String(v))
  },
  /** @param {string} k */
  removeItem: (k) => {
    storage.delete(k)
  },
}

Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: localStorageMock,
})

Object.defineProperty(globalThis, 'window', {
  configurable: true,
  value: {
    localStorage: localStorageMock,
    location: { pathname: '/', search: '', assign: () => {} },
    matchMedia: () => ({ matches: false, addEventListener: () => {} }),
    requestAnimationFrame: (/** @type {() => void} */ cb) => {
      cb()
      return 1
    },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  },
})

Object.defineProperty(globalThis, 'fetch', {
  configurable: true,
  /** @param {string} url @param {any} init */
  value: (url, init) => {
    fetchCalls.push({ url, init })
    return fetchImpl(url, init)
  },
})

const { store } = await import('../../web/src/store/state')
const library = await import('../../web/src/store/library.js')

/** @param {unknown} data @param {number} [status] */
function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

beforeEach(() => {
  storage.clear()
  fetchCalls.length = 0
  store.view = 'library'
  store.selection = { kind: 'all' }
  store.filters = { q: '', gender: '', age: '', language: '', tag: '' }
  store.showHidden = true
  store.loading = false
  store.loadError = ''
  store.voices = [{ id: 'v0', name: '默认', shown_name: '默认', sample_count: 1 }]
  store.allVoices = store.voices
  store.tagCloud = [{ tag: '温柔', count: 1 }]
  store.tree = {
    roots: [],
    engines: [],
    total: 1,
    design: 0,
    vocab: { genders: [], ages: [], languages: [], tones: [], timbres: [] },
  }
})

test('select updates selection synchronously, keeps existing voices while loading, and drops stale tag-reset races', async () => {
  store.filters.tag = '活泼'

  /** @type {(res: Response) => void} */
  let resolveSlowVoices = () => {}
  /** @type {(res: Response) => void} */
  let resolveSlowTags = () => {}
  const slowVoices = new Promise((r) => {
    resolveSlowVoices = r
  })
  const slowTags = new Promise((r) => {
    resolveSlowTags = r
  })

  fetchImpl = async (url) => {
    if (url.includes('/api/v1/logs/client')) return jsonResponse({ ok: true })
    if (url.includes('category=%E6%97%81%E7%99%BD')) {
      if (url.includes('/api/v1/voices')) return slowVoices
      if (url.includes('/api/v1/tags')) return slowTags
    }
    if (url.includes('/api/v1/voices')) {
      return jsonResponse({ object: 'list', data: [{ id: 'v-fast', name: '快', shown_name: '快', sample_count: 1 }] })
    }
    if (url.includes('/api/v1/tags')) {
      return jsonResponse([{ tag: '活泼', count: 1 }])
    }
    return jsonResponse({})
  }

  // 先点平台子分类（慢请求），随后立刻切到本地音色（快请求）。
  const p1 = library.select({ kind: 'platform', name: 'breeze', category: '旁白' })
  assert.deepEqual(store.selection, { kind: 'platform', name: 'breeze', category: '旁白' })
  assert.equal(store.loading, true)
  // 切换目录期间保留已有列表，不清空不压暗。
  assert.equal(store.voices.length, 1)
  assert.equal(store.voices[0].id, 'v0')

  const p2 = library.select({ kind: 'local', root: 'D:/voices', category: '原神' })
  assert.deepEqual(store.selection, { kind: 'local', root: 'D:/voices', category: '原神' })
  await p2
  assert.equal(store.loading, false)
  assert.equal(store.voices[0].id, 'v-fast')
  assert.equal(store.filters.tag, '活泼')

  // 慢请求稍后返回且不包含「活泼」标签：不得抹掉新筛选标签、不得覆盖新列表。
  resolveSlowVoices(jsonResponse({ object: 'list', data: [{ id: 'v-slow', name: '慢', shown_name: '慢', sample_count: 0 }] }))
  resolveSlowTags(jsonResponse([{ tag: '沉稳', count: 1 }]))
  await p1

  assert.equal(store.filters.tag, '活泼')
  assert.equal(store.voices.length, 1)
  assert.equal(store.voices[0].id, 'v-fast')
  assert.equal(store.loading, false)
})

test('loadTree preserves nested local category selection matched by path', async () => {
  store.selection = { kind: 'local', root: 'D:/voices', category: '原神/璃月' }
  fetchImpl = async () =>
    jsonResponse({
      roots: [
        {
          path: 'D:/voices',
          exists: true,
          total: 2,
          children: [
            {
              name: '原神',
              path: '原神',
              count: 2,
              children: [{ name: '璃月', path: '原神/璃月', count: 2, children: [] }],
            },
          ],
        },
      ],
      engines: [],
      total: 2,
      design: 0,
      vocab: { genders: [], ages: [], languages: [], tones: [], timbres: [] },
    })

  await library.loadTree()
  assert.deepEqual(store.selection, { kind: 'local', root: 'D:/voices', category: '原神/璃月' })

  // 分类真正被移走时才回到全部音色。
  store.selection = { kind: 'local', root: 'D:/voices', category: '原神/稻妻' }
  await library.loadTree()
  assert.deepEqual(store.selection, { kind: 'all' })
})

test('SourceTree isActive does not double-highlight platform engine and child category', () => {
  const sourceTreeSrc = fs.readFileSync(path.join(WEB_SRC, 'components', 'SourceTree.vue'), 'utf8')
  const categoryNodeSrc = fs.readFileSync(path.join(WEB_SRC, 'components', 'CategoryNode.vue'), 'utf8')

  const matchSource = sourceTreeSrc.match(/function isActive\(node\)\s*\{([\s\S]*?)\n\}/)
  assert.ok(matchSource, 'SourceTree.vue should define isActive(node)')
  assert.ok(!matchSource[1].includes('!(node.category'), 'platform isActive must check current.category, not node.category')

  const matchCategory = categoryNodeSrc.match(/const isActive = computed\(\(\) => \{([\s\S]*?)\n\}\)/)
  assert.ok(matchCategory, 'CategoryNode.vue should define isActive computed')

  /** @param {any} current @param {any} node */
  const evalSourceActive = (current, node) => {
    const fn = new Function('store', 'node', matchSource[1])
    return fn({ selection: current }, node)
  }
  /** @param {any} current @param {{ kind: string, root: string, path: string }} props */
  const evalCategoryActive = (current, props) => {
    const fn = new Function('store', 'props', matchCategory[1])
    return fn({ selection: current }, { kind: props.kind, root: props.root, node: { path: props.path } })
  }

  // 1) 选中平台引擎本体：引擎行亮，子分类不亮。
  const selEngine = { kind: 'platform', name: 'breeze' }
  assert.equal(evalSourceActive(selEngine, { kind: 'platform', name: 'breeze' }), true)
  assert.equal(evalCategoryActive(selEngine, { kind: 'platform', root: 'breeze', path: '旁白' }), false)

  // 2) 选中平台子分类：仅子分类亮，父引擎行不亮（消除父子双亮）。
  const selSub = { kind: 'platform', name: 'breeze', category: '旁白' }
  assert.equal(evalSourceActive(selSub, { kind: 'platform', name: 'breeze' }), false)
  assert.equal(evalCategoryActive(selSub, { kind: 'platform', root: 'breeze', path: '旁白' }), true)
  assert.equal(evalCategoryActive(selSub, { kind: 'platform', root: 'breeze', path: '角色' }), false)

  // 3) 选中本地嵌套子目录：仅自身亮，父目录与扫描根均不亮。
  const selLocalSub = { kind: 'local', root: 'D:/voices', category: '原神/璃月' }
  assert.equal(evalSourceActive(selLocalSub, { kind: 'local', root: 'D:/voices' }), false)
  assert.equal(evalCategoryActive(selLocalSub, { kind: 'local', root: 'D:/voices', path: '原神' }), false)
  assert.equal(evalCategoryActive(selLocalSub, { kind: 'local', root: 'D:/voices', path: '原神/璃月' }), true)
})

test('VoiceGrid and tree CSS prevent dimming during directory switch and keep active contrast', () => {
  const voiceGrid = fs.readFileSync(path.join(WEB_SRC, 'components', 'VoiceGrid.vue'), 'utf8')
  const filterBar = fs.readFileSync(path.join(WEB_SRC, 'components', 'FilterBar.vue'), 'utf8')
  const styleCss = fs.readFileSync(path.join(WEB_SRC, 'style.css'), 'utf8')
  const themeCss = fs.readFileSync(path.join(WEB_SRC, 'settings', 'theme.css'), 'utf8')

  assert.equal(voiceGrid.includes('is-refreshing'), false)
  assert.equal(styleCss.includes('.is-refreshing'), false)
  assert.ok(filterBar.includes('class="result-busy"'))

  // engine-dir 与 orphan 行在选中态下不得被灰字规则覆盖。
  assert.ok(styleCss.includes('.tree-item.engine-dir:not(.active) .engine-label'))
  assert.ok(styleCss.includes('.tree-item.orphan:not(.active) .engine-label'))

  // theme.css 中 .tree-item.active 必须在 .tree-all 之后，确保「全部音色」选中态也使用强调色。
  const treeAllIdx = themeCss.indexOf('.sh-sidebar .source-tree .tree-item.tree-all')
  const treeActiveIdx = themeCss.indexOf('.sh-sidebar .source-tree .tree-item.active')
  assert.ok(treeAllIdx !== -1 && treeActiveIdx !== -1 && treeActiveIdx > treeAllIdx)
  assert.ok(themeCss.includes('.sh-sidebar .source-tree .tree-item.active .tree-icon'))
  assert.ok(themeCss.includes('.sh-sidebar .source-tree .tree-group-head.active > .tree-icon'))
})
