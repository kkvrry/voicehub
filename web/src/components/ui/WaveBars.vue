<template>
  <!-- 一条音频的"体积"：上下对称的一片。形状**从音频本身算**，不是随机数：
       拿不到就整块不画，宁可少一块信息，也不摆一排与这段声音无关的竖条。
       `progress` > 0 时再叠一层：底层压暗、已播那一截全亮——播放条走到哪儿，
       这一片就亮到哪儿；点某一格定位也算这里（定位由用的人接 click）。 -->
  <span v-if="peaks.length" class="vwave" :class="{ 'is-part': progress > 0 }" aria-hidden="true">
    <svg
      v-for="layer in layers"
      :key="layer"
      :class="layer === 'on' ? 'vwave-on' : ''"
      :viewBox="`0 0 ${peaks.length - 1} 100`"
      preserveAspectRatio="none"
      :style="layer === 'on' ? { clipPath: `inset(0 ${100 - played}% 0 0)` } : undefined"
    >
      <path class="vwave-fill" :d="area" />
      <path class="vwave-edge" :d="edge" />
    </svg>
  </span>
</template>

<script setup lang="ts">
/** 波形：统一复用 composables/waveform 的解码与有界 LRU 缓存，按行内点数重采样。
 *
 *  为什么画成一片而不是一排竖条：64px 里塞几十根 1px 的条，每根都被压到亚像素，
 *  形状就糊成一把梳子；SVG 面积图不受分辨率限制，宽窄都能画出真实轮廓。
 *
 *  解码时顺手把时长交出去：调用方要一直显示"这条多长"，再单独探一次元数据
 *  就多一趟请求；`decodeAudioData` 的 AudioBuffer 本来就知道。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { loadWaveform, resample } from '../../composables/waveform'

/** 点数：一句 1~2 秒的话分到 96 格，约 15ms 一格，音节之间的起落正好落在格子里。
 *  行内波形现在是一条整宽的条（原来只有 96px），格子得跟着密一点，否则一段话
 *  只剩十来个折点。 */
const POINTS = 96

const props = withDefaults(
  defineProps<{
    url?: string
    /** 已播比例（0–1）：0 = 只画形状，不叠亮层。 */
    progress?: number
  }>(),
  {
    url: '',
    progress: 0,
  }
)

const emit = defineEmits<{
  duration: [value: number]
}>()

/** 两层：底层是整条形状，叠的那层只留已播的一截（靠 clip-path 截）。 */
const played = computed(() => Math.min(Math.max(props.progress, 0), 1) * 100)
const layers = computed(() => (played.value > 0 ? ['base', 'on'] : ['base']))

const peaks = ref<number[]>([])
let loadSeq = 0

/** 上半片的点；下半片是它的镜像。中点 50，最多探到 ±46（留 4 给描边）。 */
const top = computed(() =>
  peaks.value.map((peak, index) => `${index},${(50 - peak * 46).toFixed(1)}`)
)
const bottom = computed(() =>
  [...peaks.value]
    .reverse()
    .map((peak, index) => `${peaks.value.length - 1 - index},${(50 + peak * 46).toFixed(1)}`)
)
const area = computed(() =>
  peaks.value.length ? `M${[...top.value, ...bottom.value].join('L')}Z` : ''
)
const edge = computed(() => (peaks.value.length ? `M${top.value.join('L')}` : ''))

async function load(url: string) {
  const seq = ++loadSeq
  emit('duration', 0)
  if (!url) {
    peaks.value = []
    return
  }
  const result = await loadWaveform(url)
  if (seq !== loadSeq || props.url !== url) return
  peaks.value = resample(result.peaks, POINTS)
  if (result.duration) emit('duration', result.duration)
}

onMounted(() => void load(props.url))
watch(() => props.url, (url) => void load(url))
</script>
