<template>
  <!-- 一条日志。单独成组件，父级每次收到新行时，没变的行不会跟着重渲染——
       平板上的主线程扛不住每来一行就把上千行的单元格重新摊一遍。 -->
  <div class="ln" :class="line.level" @contextmenu="$emit('menu', $event)">
    <!-- 只显示到秒；完整时间在 title 里，要贴给别人用「导出」那一份。 -->
    <span class="at" :title="line.at">{{ logClock(line.at) }}</span>
    <span class="lv">{{ levelText(line.level) }}</span>
    <span class="src" :title="line.source || 'unknown'">{{ line.source || 'unknown' }}</span>
    <span class="msg">
      <template v-if="needleText">
        <template v-for="(part, index) in highlightParts(line.message)" :key="index">
          <mark v-if="part.hit" class="log-hit">{{ part.text }}</mark>
          <template v-else>{{ part.text }}</template>
        </template>
      </template>
      <template v-else>{{ line.message }}</template>
    </span>
  </div>
</template>

<script setup>
// @ts-check
defineEmits(['menu'])
const props = defineProps({
  line: { type: Object, required: true },
  needleText: { type: String, default: '' },
  needleLower: { type: String, default: '' },
})

/** 级别在行内只占两个汉字，与勾选框同一套词。 */
const LEVEL_LABEL = { debug: '调试', info: '信息', warning: '警告', error: '错误' }

/** @param {string} iso */
function logClock(iso) {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return '--:--:--'
  const pad = (/** @type {number} */ n) => String(n).padStart(2, '0')
  return `${pad(at.getHours())}:${pad(at.getMinutes())}:${pad(at.getSeconds())}`
}

/** @param {any} level */
function levelText(level) {
  return /** @type {Record<string, string>} */ (LEVEL_LABEL)[level] || level || ''
}

/**
 * 把正文按搜索词切成命中段与普通段；没有搜索词时整段原样返回。
 * @param {any} message
 * @returns {{ text: string, hit: boolean }[]}
 */
function highlightParts(message) {
  const value = String(message || '')
  const need = props.needleLower
  if (!need) return [{ text: value, hit: false }]
  const parts = []
  let from = 0
  while (from < value.length) {
    const at = value.toLowerCase().indexOf(need, from)
    if (at < 0) break
    if (at > from) parts.push({ text: value.slice(from, at), hit: false })
    const end = at + props.needleText.length
    parts.push({ text: value.slice(at, end), hit: true })
    from = end
  }
  if (from < value.length) parts.push({ text: value.slice(from), hit: false })
  return parts
}
</script>
