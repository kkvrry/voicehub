<template>
  <aside class="sider source-tree">
    <div class="sider-brand">
      <span class="logo">♪</span>
      <span>VoiceHub</span>
    </div>
    <div class="sider-body">
      <!-- 换页面的事都收进左侧导航了（音色库 / 生成 / 引擎 / 日志 / 设置）；
           这一列只回答"我有哪些音色"。 -->
      <div
        class="tree-item tree-all"
        :class="{ active: isActive({ kind: 'all' }) }"
        @click="pick({ kind: 'all' })"
      >
        <span class="tree-icon" aria-hidden="true">
          <Layers :size="15" :stroke-width="1.8" />
        </span>
        <span class="tree-name">全部音色</span>
        <!-- 重扫就在"全部音色"后面：它管的就是这一整份列表，放到脚注里反而离得远。
             只留图标，文字说明交给 title / aria-label。 -->
        <button
          type="button"
          class="tree-rescan"
          :class="{ 'is-spinning': rescanning }"
          title="重扫全部根目录"
          aria-label="重扫全部根目录"
          @click.stop="rescan"
        >
          <RefreshCw :size="12" :stroke-width="1.8" />
        </button>
        <!-- 库里一共有多少条（含各引擎清单），不是各扫描根相加——后者漏掉平台音色。 -->
        <span class="count">{{ totalCount }}</span>
      </div>

      <!-- 三类来源各占一组：平台给的、磁盘上扫到的、按描述现场设计的。
           分组头整条可点（展开 / 收起），计数跟着顶栏筛选走。 -->
      <section class="tree-group">
        <button
          type="button"
          class="tree-group-head"
          :class="{ 'is-empty': !platformCount }"
          :aria-expanded="!isCollapsed('platform')"
          @click="toggleRoot('platform')"
        >
          <span class="tree-icon" aria-hidden="true">
            <Cloud :size="15" :stroke-width="1.8" />
          </span>
          <span class="tree-group-label">平台音色</span>
          <span
            class="tree-caret"
            :class="{ 'is-open': !isCollapsed('platform') }"
            aria-hidden="true"
          >
            <ChevronRight :size="12" :stroke-width="1.8" />
          </span>
          <span class="count">{{ platformCount }}</span>
        </button>

        <!-- 一台引擎自己的那一层音色（云端清单）。**这是音色来源，不是引擎管理入口**：
             本地还没配扫描目录时，这里是唯一能点开的"文件夹"。
             引擎面板的入口只在「引擎」页，不在这条清单里。

             拉回来的音色按平台分类归档（见 app.domain.placement），所以这一行与本地
             扫描根一样能展开子目录：分类节点点了就只看那一类。 -->
        <div v-if="!isCollapsed('platform')" class="tree-children is-group" style="--rail-x: 21px">
          <div v-for="engine in levelRows" :key="'level-' + engine.source" class="tree-branch">
            <div
              class="tree-item engine-voices has-rail"
              :class="{
                active: isActive({ kind: 'platform', name: engine.source }),
                'is-empty': !engine.total,
                'is-last': engine.source === platformLastKey,
              }"
              :title="levelTitle(engine)"
              @click="
                pickRow(
                  { kind: 'platform', name: engine.source },
                  engineNodes(engine).length ? 'platform:' + engine.source : ''
                )
              "
            >
              <span class="tree-icon">
                <img v-if="engine.icon_url" class="engine-icon" :src="engine.icon_url" alt="" />
                <span v-else class="engine-icon placeholder">◻</span>
              </span>
              <!-- 这一行不再摆形态徽标：图标与它右边的分类子树已经说明它是平台音色，
                   列宽让给引擎名（从前 BreezeTTS Cloud 被挤成「Bree…」就是徽标占的位置）。
                   完整形态在 title 与引擎面板里。 -->
              <span class="tree-name engine-label">{{ engine.label }}</span>
              <button
                v-if="engineNodes(engine).length"
                type="button"
                class="tree-caret"
                :class="{ 'is-open': !isCollapsed('platform:' + engine.source) }"
                :aria-expanded="!isCollapsed('platform:' + engine.source)"
                :aria-label="
                  isCollapsed('platform:' + engine.source)
                    ? `展开 ${engine.label}`
                    : `收起 ${engine.label}`
                "
                @click.stop="toggleRoot('platform:' + engine.source)"
              >
                <ChevronRight :size="12" :stroke-width="1.8" />
              </button>
              <span class="count">{{ engine.total }}</span>
            </div>
            <div
              v-if="engineNodes(engine).length && !isCollapsed('platform:' + engine.source)"
              class="tree-children"
              style="--rail-x: 39px"
            >
              <CategoryNode
                v-for="(node, index) in engineNodes(engine)"
                :key="engine.source + '/' + node.path"
                :node="node"
                :root="engine.source"
                :depth="1"
                kind="platform"
                :is-last="index === engineNodes(engine).length - 1"
              />
            </div>
          </div>

          <!-- 停用的引擎：不再参与生成，但库里可能留着它的音色。不出现的话那些音色
               会凭空消失，所以照旧列出来，点一下 = 只看它们。 -->
          <div
            v-for="engine in disabledRows"
            :key="'off-' + engine.source"
            class="tree-item orphan has-rail"
            :class="{
              active: isActive({ kind: 'platform', name: engine.source }),
              'is-empty': !engine.total,
              'is-last': engine.source === platformLastKey,
            }"
            :title="`已停用：${engine.total} 条音色仍在库里。点一下只看这些音色。`"
            @click="showLeftovers(engine)"
          >
            <span class="tree-icon">
              <img v-if="engine.icon_url" class="engine-icon" :src="engine.icon_url" alt="" />
              <span v-else class="engine-icon placeholder">◻</span>
            </span>
            <span class="tree-name engine-label">{{ engine.label }}</span>
            <span class="badge platform">已停用</span>
            <span class="count">{{ engine.total }}</span>
          </div>

          <!-- 插件已经不在了的来源（音色还留在库里）：没有配置、没有清单、没有面板，
               不混在音色里，点一下 = 只看它们留下的音色。只有存在时才渲染。 -->
          <div
            v-for="engine in orphanRows"
            :key="engine.source"
            class="tree-item orphan has-rail"
            :class="{
              active: isActive({ kind: 'platform', name: engine.source }),
              'is-empty': !engine.total,
              'is-last': engine.source === platformLastKey,
            }"
            :title="engine.kind_note"
            @click="showLeftovers(engine)"
          >
            <span class="tree-icon"><span class="engine-icon placeholder">◻</span></span>
            <span class="tree-name engine-label">{{ engine.label }}</span>
            <span class="badge platform">{{ engine.kind_label }}</span>
            <span class="count">{{ engine.total }}</span>
          </div>
        </div>
      </section>

      <!-- 只有用户的扫描根。引擎的"音色保存目录"不在这里——它属于那台引擎，
           在引擎面板的「音色」分区里说。左栏这一列说的只是"我有哪些音色"。 -->
      <section class="tree-group">
        <button
          type="button"
          class="tree-group-head"
          :class="{ 'is-empty': !localCount }"
          :aria-expanded="!isCollapsed('local')"
          @click="toggleRoot('local')"
        >
          <span class="tree-icon" aria-hidden="true">
            <HardDrive :size="15" :stroke-width="1.8" />
          </span>
          <span class="tree-group-label">本地音色</span>
          <span
            class="tree-caret"
            :class="{ 'is-open': !isCollapsed('local') }"
            aria-hidden="true"
          >
            <ChevronRight :size="12" :stroke-width="1.8" />
          </span>
          <span class="count">{{ localCount }}</span>
        </button>
        <div v-if="!isCollapsed('local')" class="tree-children is-group" style="--rail-x: 21px">
          <div v-for="root in store.tree.roots" :key="root.path" class="tree-branch">
            <div
              class="tree-item tree-node tree-root has-rail"
              :class="{
                active: isActive({ kind: 'local', root: root.path }),
                missing: !root.exists,
                'engine-dir': Boolean(root.engine),
                'is-empty': !root.total,
                'is-last': root.path === localLastKey,
              }"
              :title="rootTitle(root)"
              @click="
                pickRow(
                  { kind: 'local', root: root.path },
                  root.children && root.children.length ? root.path : ''
                )
              "
            >
              <!-- 引擎指定的音色保存目录：图标、名字、形态徽标全照那台引擎来——
                   只写文件夹名的话，它看起来就像一个普通目录。 -->
              <template v-if="root.engine">
                <span class="tree-icon">
                  <img
                    v-if="engineIcon(root.engine.key)"
                    class="engine-icon"
                    :src="engineIcon(root.engine.key)"
                    alt=""
                  />
                  <span v-else class="engine-icon placeholder">◻</span>
                </span>
                <span class="tree-name engine-label">{{ root.engine.label }}</span>
                <span v-if="root.engine.kind_label" class="badge platform">
                  {{ root.engine.kind_label }}
                </span>
              </template>
              <template v-else>
                <span class="tree-icon">
                  <Folder :size="15" :stroke-width="1.8" class="tree-folder" aria-hidden="true" />
                </span>
                <span class="tree-name">{{ rootName(root.path) }}</span>
              </template>
              <!-- 有子目录才给折角；没有的留同宽空位，名字才对得齐。 -->
              <button
                v-if="root.children && root.children.length"
                type="button"
                class="tree-caret"
                :class="{ 'is-open': !isCollapsed(root.path) }"
                :aria-expanded="!isCollapsed(root.path)"
                :aria-label="
                  isCollapsed(root.path) ? `展开 ${rootName(root.path)}` : `收起 ${rootName(root.path)}`
                "
                @click.stop="toggleRoot(root.path)"
              >
                <ChevronRight :size="12" :stroke-width="1.8" />
              </button>
              <span class="count">{{ root.total }}</span>
            </div>
            <div
              v-if="root.children && root.children.length && !isCollapsed(root.path)"
              class="tree-children"
              style="--rail-x: 39px"
            >
              <CategoryNode
                v-for="(node, index) in root.children"
                :key="root.path + '/' + node.path"
                :node="node"
                :root="root.path"
                :depth="1"
                :is-last="index === root.children.length - 1"
              />
            </div>
          </div>
          <div v-if="!store.tree.roots.length" class="tree-item tree-hint" @click="openAppSettings()">
            <span class="tree-icon" aria-hidden="true" />
            <span class="tree-name">尚未配置扫描目录，点击添加</span>
          </div>
        </div>
      </section>

      <!-- 设计音色：一条**跨引擎**的来源，所以既不挂在某台引擎下面，也不是扫描根。
           这一组本身就是来源：分组头点一下 = 只看设计音色（顺带展开 / 收起），
           下面按平台展开：设计出来的是哪台生成的，点它只看那一台的那些。 -->
      <section v-if="designCount !== null" class="tree-group">
        <button
          type="button"
          class="tree-group-head"
          :class="{ active: isDesignHead, 'is-empty': !designCount }"
          :aria-expanded="!isCollapsed('design')"
          title="设计音色：按一句描述现场生成；下面按平台分组，点平台只看那一台的"
          @click="pickDesignHead"
        >
          <span class="tree-icon" aria-hidden="true">
            <SlidersHorizontal :size="15" :stroke-width="1.8" />
          </span>
          <span class="tree-group-label">设计音色</span>
          <span
            class="tree-caret"
            :class="{ 'is-open': !isCollapsed('design') }"
            aria-hidden="true"
          >
            <ChevronRight :size="12" :stroke-width="1.8" />
          </span>
          <span class="count">{{ designCount }}</span>
        </button>
        <div v-if="!isCollapsed('design')" class="tree-children is-group" style="--rail-x: 21px">
          <div v-for="row in designPlatforms" :key="'design-' + row.source" class="tree-branch">
            <div
              class="tree-item sub tree-node has-rail"
              :class="{
                active: isDesignPlatform(row),
                'is-empty': !row.count,
                'is-last': row.source === designLastKey,
              }"
              @click="pickDesignPlatform(row)"
            >
              <span class="tree-icon">
                <img
                  v-if="engineIcon(row.source)"
                  class="engine-icon"
                  :src="engineIcon(row.source)"
                  alt=""
                />
                <span v-else class="engine-icon placeholder">◻</span>
              </span>
              <span class="tree-name">{{ row.label }}</span>
              <span class="count">{{ row.count }}</span>
            </div>
          </div>
        </div>
      </section>
    </div>
  </aside>
</template>

<script setup>
// @ts-check
import { computed, reactive, ref } from 'vue'
import {
  ChevronRight,
  Cloud,
  Folder,
  HardDrive,
  Layers,
  RefreshCw,
  SlidersHorizontal,
} from 'lucide-vue-next'
import { store, actions } from '../store'
import CategoryNode from './CategoryNode.vue'

/** 哪些分组 / 来源被收起来了：只影响「看哪些音色」这一列，不动选择本身。 */
const collapsedRoots = reactive(new Set())

/**
 * @param {any} path
 */
function isCollapsed(path) {
  return collapsedRoots.has(path)
}

/**
 * @param {any} path
 */
function toggleRoot(path) {
  if (collapsedRoots.has(path)) collapsedRoots.delete(path)
  else collapsedRoots.add(path)
}

const totalCount = computed(
  () =>
    // 后端给的"库里一共多少条"；老后端没这个字段时退回累加各扫描根。
    store.tree.total ?? store.tree.roots.reduce((sum, root) => sum + root.total, 0)
)

/** 设计音色那一组：老后端没有这个字段时整组不出现（不摆一行点开是空的）。
 *  0 条照样出现——它是一组固定的来源，不是"扫出来的东西"；空着也是在说
 *  "这里能放设计音色"。 */
const designCount = computed(() =>
  typeof store.tree.design === 'number' ? store.tree.design : null
)

/**
 * 引擎那一行的分类子树：拉回来的音色按平台分类归档，节点与本地扫描根同一套形状。
 * 老后端不下发这一项，就当作没有分类层（那一行不带折角）。
 * @param {any} engine
 * @returns {any[]}
 */
function engineNodes(engine) {
  return Array.isArray(engine.children) ? engine.children : []
}

/** 「设计音色」下面的平台分组（后端按 source 聚合，名字也由后端给）。 */
const designPlatforms = computed(() => store.tree.design_platforms || [])

/** 三组各自多少条：分组头上的那个数，是这一组在当前筛选下还剩多少。 */
const platformCount = computed(() =>
  store.tree.engines.reduce((sum, row) => sum + (row.total || 0), 0)
)
const localCount = computed(() =>
  store.tree.roots.reduce((sum, root) => sum + (root.total || 0), 0)
)

/**
 * @param {any} row
 * @returns {boolean}
 */
function isDesignPlatform(row) {
  const selection = store.selection
  return selection.kind === 'design' && selection.name === row.source
}

/** 设计音色这一组的头本身就是来源：只在"整组"被选中时亮（选了下面某台平台则不亮）。 */
const isDesignHead = computed(
  () => store.selection.kind === 'design' && !store.selection.name
)

/**
 * @param {any} row
 */
function pickDesignPlatform(row) {
  actions.select({ kind: 'design', name: row.source })
}

/** 设计音色分组头：展开 / 收起，同时只看这一组。 */
function pickDesignHead() {
  toggleRoot('design')
  return actions.select({ kind: 'design' })
}

/**
 * @param {string} key
 */
function engineIcon(key) {
  // 停用的引擎不在 `store.engines` 里，图标要从适配清单取——否则那一行只剩一个方框。
  return actions.engineIconOf(key)
}

/**
 * 悬停时说什么。引擎指定的保存目录要先说清它属于哪台引擎——它的文件夹名常常
 * 与引擎同名，光摆路径会像用户自己加的扫描根。
 *
 * @param {any} root
 */
function rootTitle(root) {
  if (!root.exists) return `目录不存在：${root.path}`
  if (root.engine) return `${root.engine.label} 的音色保存目录：${root.path}`
  return root.path
}

/** 已启用的引擎：它们自带的音色清单是这一列的"文件夹"。 */
const engineRows = computed(() => store.tree.engines.filter(/** @param {any} row */ (row) => row.enabled))
/** 有清单能力的那几台才有这一层（判据是 `can_list`，不是通道）。
 *  本地音色不走这里——它们由下面的扫描根列。 */
const levelRows = computed(() => engineRows.value.filter((engine) => engine.can_list))
/**
 * 「全部音色」里这一层悬停时说什么：这层是什么、有几条、以及它是引擎给的。
 *
 * @param {any} engine
 */
function levelTitle(engine) {
  return `${engine.label} 的全部音色：${engine.total} 条（引擎自带清单）`
}

/** 插件已经没了的来源：点一下只是筛音色。判据是后端给的 `orphan`。 */
const orphanRows = computed(() => store.tree.engines.filter(/** @param {any} row */ (row) => row.orphan))
/** 用户停用了、但库里还有它的音色：同样只是筛音色。`orphan` 先排掉——它也没启用。 */
const disabledRows = computed(() =>
  store.tree.engines.filter(/** @param {any} row */ (row) => !row.enabled && !row.orphan)
)

/** 每组里排在最后的那一行：竖轨到它这里只画到中线，收口。
 *  停用 / 插件已撤的行也占位，所以不能只看启用那几台。 */
const platformLastKey = computed(() => {
  const tail = [...disabledRows.value, ...orphanRows.value]
  if (tail.length) return tail[tail.length - 1].source
  const rows = levelRows.value
  return rows.length ? rows[rows.length - 1].source : ''
})
const localLastKey = computed(() => {
  const roots = store.tree.roots
  return roots.length ? roots[roots.length - 1].path : ''
})
const designLastKey = computed(() => {
  const rows = designPlatforms.value
  return rows.length ? rows[rows.length - 1].source : ''
})

/**
 * 选中标记在哪一页都摆：这一列的选择**就是**右侧（生成页是那一列音色卡）
 * 当前筛的是哪一组，换页并不改变这件事。
 *
 * @param {any} node
 */
function isActive(node) {
  const current = store.selection
  if (node.kind !== current.kind) return false
  if (node.kind === 'local') {
    return (
      (node.root || '') === (current.root || '') &&
      (node.category || '') === (current.category || '')
    )
  }
  // 平台那一行：没选分类时只有它自己亮着；选了某一类时那一类亮，它不亮。
  if (node.kind === 'platform') {
    return node.name === current.name && !(current.category || '')
  }
  return true
}

/**
 * @param {any} path
 */
function rootName(path) {
  const parts = path.replace(/[\\/]+$/, '').split(/[\\/]/)
  return parts[parts.length - 1] || path
}

/**
 * @param {any} node
 */
async function pick(node) {
  await actions.select(node)
}

/**
 * 点整行：选中这一组；有子级时顺带展开 / 收起——折角在右侧，去够它反而更费事。
 * 折角本身仍然只折叠（`@click.stop`），两种手势各管一件事。
 *
 * @param {any} node
 * @param {string} [key] 折叠键；没有子级就不传。
 */
function pickRow(node, key) {
  if (key) toggleRoot(key)
  return actions.select(node)
}

/** 打开「设置」。实现在 store 里（一个产地）。 */
function openAppSettings() {
  actions.openSettings()
}

/**
 * 已卸载的来源：唯一有意义的动作是看它留下的音色。
 *
 * @param {any} engine
 */
async function showLeftovers(engine) {
  await actions.select({ kind: 'platform', name: engine.source })
}

/** 重扫期间图标转起来：目录多的时候要几秒，不给反馈会以为没点上。 */
const rescanning = ref(false)

async function rescan() {
  if (rescanning.value) return
  rescanning.value = true
  try {
    await actions.rescan()
  } finally {
    rescanning.value = false
  }
}
</script>
