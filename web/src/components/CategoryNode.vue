<template>
  <!-- 左栏分类树的**一个节点**（递归组件）：一个节点 = 磁盘上一个真实的分组文件夹。
       点它按那条相对路径的前缀筛，子层跟着收进来。**只有目录才是节点**——直接放在
       扫描根那一层的音色不属于任何节点，点根那一行就能看到它们。

       层级靠两样东西说清：缩进 + 一道贯穿本行、末位收口的竖轨。竖轨由**每一行自己**
       画一段（见 theme.css 的 `.has-rail`），所以线的起止永远落在行的边界上。 -->
  <div class="tree-branch">
    <div
      class="tree-item sub tree-node has-rail"
      :class="{ active: isActive, 'is-empty': !node.count, 'is-last': isLast }"
      :style="{ '--indent': indent + 'px', '--rail-x': railX + 'px' }"
      @click="pick"
    >
      <!-- 分类也是文件夹：与扫描根同一枚图标，只是不填色——填色留给"来源行"。
           「设计音色」那一类例外：它不是平台分类，是多出来的一组，留自己的标记。 -->
      <span class="tree-icon">
        <span v-if="node.name === designDir" class="design-mark" aria-hidden="true">
          <SlidersHorizontal :size="12" :stroke-width="1.8" />
        </span>
        <Folder v-else :size="14" :stroke-width="1.8" class="tree-folder sub" aria-hidden="true" />
      </span>
      <span class="tree-name">{{ node.name }}</span>
      <button
        v-if="hasChildren"
        type="button"
        class="tree-caret"
        :class="{ 'is-open': !collapsed }"
        :aria-expanded="!collapsed"
        :aria-label="collapsed ? `展开 ${node.name}` : `收起 ${node.name}`"
        @click.stop="collapsed = !collapsed"
      >
        <ChevronRight :size="12" :stroke-width="1.8" />
      </button>
      <span class="count">{{ node.count }}</span>
    </div>
    <div
      v-if="hasChildren && !collapsed"
      class="tree-children"
      :style="{ '--rail-x': indent + iconHalf + 'px' }"
    >
      <CategoryNode
        v-for="(child, index) in children"
        :key="child.path"
        :node="child"
        :root="root"
        :depth="depth + 1"
        :kind="kind"
        :is-last="index === children.length - 1"
      />
    </div>
  </div>
</template>

<script setup>
// @ts-check
import { computed, ref } from 'vue'
import { ChevronRight, Folder, SlidersHorizontal } from 'lucide-vue-next'
import { store, actions } from '../store'
import { designDir } from './designDir'

const props = defineProps({
  /** 树节点：{ name, path, count, children }（后端 usecase.tree 组好）。 */
  node: { type: Object, required: true },
  /** 这个节点挂在哪个扫描根下（筛选时与 path 一起回传）。 */
  root: { type: String, default: '' },
  /** 第几层：来源行下的分类是 1，每往下一层多 18px 缩进。 */
  depth: { type: Number, default: 1 },
  /** 这一层挂在哪种来源下：本地扫描根（``local``）或某台引擎的平台音色（``platform``）。 */
  kind: { type: String, default: 'local' },
  /** 同层里的最后一个：竖轨到这里只画到中线，收口。 */
  isLast: { type: Boolean, default: false },
})

const isActive = computed(() => {
  const selection = store.selection
  if (selection.kind !== props.kind) return false
  const sameRoot =
    props.kind === 'platform'
      ? selection.name === props.root
      : (selection.root || '') === props.root
  return sameRoot && (selection.category || '') === props.node.path
})

const children = computed(() => props.node.children || [])
const hasChildren = computed(() => children.value.length > 0)
const collapsed = ref(false)
/** 行左内边距：每层多一级缩进（18px 一档 = 图标列宽，与 theme.css 的五列栅格对齐）。
 *  30px 是"来源行"那一档——本组件的 depth=1 挂在来源行的子项容器里。 */
const indent = computed(() => 30 + props.depth * 18)
/** 图标列的一半：子级竖轨正好落在父节点图标中心。 */
const iconHalf = 9
/** 本行的竖轨：落在**父行**图标中心，也就是本行图标列再往左一格。 */
const railX = computed(() => indent.value - iconHalf)

/** 点整行：选中这一类；有子级时顺带展开 / 收起（折角在右侧，去够它更费事）。 */
function pick() {
  if (hasChildren.value) collapsed.value = !collapsed.value
  if (props.kind === 'platform') {
    actions.select({ kind: 'platform', name: props.root, category: props.node.path })
    return
  }
  actions.select({ kind: 'local', root: props.root, category: props.node.path })
}
</script>
