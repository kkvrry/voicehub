import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { api } from '../api'
import type { VoiceCountResponse } from '../types/api'

interface EngineLike {
  key?: string
  ready?: boolean
  capabilities?: { voice_listing?: boolean; voice_paging?: boolean }
  pull?: {
    fields?: string[]
    paging?: boolean
    progress?: VoiceCountResponse['progress']
  }
}

/**
 * 引擎「音色」页按当前筛选条件轻量统计平台总音色数，并实时联动该筛选组合的已拉进度。
 *
 * 切换筛选下拉框时不落盘，仅防抖请求 `POST /api/v1/engines/{key}/voices/count`；
 * 用递增序号丢弃过期响应，避免快切筛选项时旧结果盖掉新结果。
 */
export function useVoicePullCount(
  engine: Ref<EngineLike | null>,
  activeSection: Ref<string>,
  values: Ref<Record<string, unknown>>,
  pullFields: Ref<string[]>
) {
  const loading = ref(false)
  const total = ref<number | null>(null)
  const note = ref('')
  const liveProgress = ref<VoiceCountResponse['progress'] | null>(null)

  let seq = 0
  let timer: ReturnType<typeof setTimeout> | null = null

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function reset() {
    clearTimer()
    seq += 1
    loading.value = false
    total.value = null
    note.value = ''
    liveProgress.value = null
  }

  const filterSignature = computed(() => {
    const fields = pullFields.value
    if (!fields.length) return ''
    return JSON.stringify(fields.map((name) => values.value[name] ?? ''))
  })

  async function queryNow() {
    const current = engine.value
    if (!current?.key || !current.capabilities?.voice_listing) {
      reset()
      return
    }
    if (activeSection.value !== 'voices') return

    const patch: Record<string, unknown> = {}
    for (const name of pullFields.value) {
      if (name === 'download_preview') continue
      patch[name] = values.value[name]
    }
    const mySeq = ++seq
    loading.value = true
    try {
      const res = await api.countEngineVoices(current.key, patch)
      if (mySeq !== seq) return
      total.value = typeof res.total === 'number' ? res.total : null
      note.value = res.note || ''
      liveProgress.value = res.progress ?? null
    } catch (error) {
      if (mySeq !== seq) return
      total.value = null
      note.value = error instanceof Error ? error.message : String(error)
    } finally {
      if (mySeq === seq) loading.value = false
    }
  }

  function schedule(delayMs = 350) {
    clearTimer()
    if (activeSection.value !== 'voices' || !engine.value?.capabilities?.voice_listing) return
    timer = setTimeout(() => {
      timer = null
      void queryNow()
    }, delayMs)
  }

  watch(
    () => [engine.value?.key, activeSection.value, Boolean(engine.value?.ready)] as const,
    ([key, section]) => {
      reset()
      if (key && section === 'voices' && engine.value?.capabilities?.voice_listing) {
        schedule(0)
      }
    },
    { immediate: true }
  )

  watch(filterSignature, () => {
    if (activeSection.value === 'voices' && engine.value?.capabilities?.voice_listing) {
      liveProgress.value = null
      schedule(350)
    }
  })

  onUnmounted(clearTimer)

  return {
    loading,
    total,
    note,
    liveProgress,
    refresh: () => queryNow(),
  }
}
