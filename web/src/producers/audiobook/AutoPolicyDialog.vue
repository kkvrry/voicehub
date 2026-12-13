<template>
  <Teleport :to="overlayTarget">
    <Transition name="vh-modal">
      <div v-if="open" class="vh-root" @click.self="emit('close')">
        <div
          ref="panelEl"
          class="vh-modal auto-policy-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="vh-auto-policy-title"
        >
          <header class="auto-policy-head">
            <div class="auto-policy-title-main">
              <h2 id="vh-auto-policy-title" class="auto-policy-title">执行方针</h2>
              <p class="auto-policy-note">
                确认本书方针后串行补全至合并完成；已完成行与成品自动跳过。
              </p>
            </div>
            <button
              type="button"
              class="sh-btn is-icon"
              title="关闭"
              aria-label="关闭"
              @click="emit('close')"
            >
              <X :size="16" :stroke-width="1.8" />
            </button>
          </header>

          <div class="auto-policy-body">
            <div v-if="loading" class="auto-policy-loading">
              <Loader2 :size="16" :stroke-width="1.8" class="spin" />
              <span>正在加载方针与预检结果…</span>
            </div>

            <template v-else>
              <!-- 1. 核心分支：这本书有没有对白 -->
              <section class="auto-block" role="group" aria-labelledby="auto-dialogue-label">
                <span id="auto-dialogue-label" class="auto-block-title">这本书是否区分对白</span>
                <p v-if="isSubtitle" class="auto-hint">
                  字幕项目保留原时间轴，跳过分章与拆句；下方仅决定是否执行对白分析与角色配音。
                </p>
                <SegmentedControl
                  v-model="dialogueChoice"
                  :options="dialogueOptions"
                  label="这本书是否区分对白"
                  block
                />
                <p class="auto-hint">
                  {{
                    dialogueChoice === 'yes'
                      ? '有对白：识别说话人，需要确认旁白与各角色音色。'
                      : '全篇旁白：跳过对白分析，只需确认一颗旁白音色。'
                  }}
                </p>
              </section>

              <!-- 2. 旁白音色 -->
              <section class="auto-block" role="group" aria-labelledby="auto-narrator-label">
                <div class="auto-block-head">
                  <span id="auto-narrator-label" class="auto-block-title">旁白音色</span>
                  <span class="auto-badge">{{ narratorBadge }}</span>
                </div>
                <SegmentedControl
                  v-model="form.narrator.strategy"
                  :options="narratorStrategyOptions"
                  label="旁白策略"
                  block
                />

                <div v-if="form.narrator.strategy === 'voice'" class="auto-sub-grid">
                  <label class="auto-field">
                    <span>引擎</span>
                    <select v-model="form.narrator.engine" class="sh-field">
                      <option value="">选择引擎</option>
                      <option v-for="eng in engineChoices" :key="eng.key" :value="eng.key">
                        {{ eng.label }}
                      </option>
                    </select>
                  </label>
                  <label class="auto-field">
                    <span>音色</span>
                    <select v-model="form.narrator.voice_id" class="sh-field">
                      <option value="">选择音色</option>
                      <option
                        v-for="voice in filteredNarratorVoices"
                        :key="voice.id"
                        :value="voice.id"
                      >
                        {{ voice.name }}
                      </option>
                    </select>
                  </label>
                </div>

                <label
                  v-if="hasNarratorVoice && ['voice', 'random'].includes(form.narrator.strategy)"
                  class="auto-check"
                >
                  <input v-model="form.narrator.overwrite" type="checkbox" />
                  <span>覆盖已有旁白音色（会作废旁白旧音频）</span>
                </label>
              </section>

              <!-- 3. 角色分配（仅区分对白时） -->
              <section
                v-if="dialogueChoice === 'yes'"
                class="auto-block"
                role="group"
                aria-labelledby="auto-roles-label"
              >
                <div class="auto-block-head">
                  <span id="auto-roles-label" class="auto-block-title">角色音色</span>
                  <span class="auto-badge">{{ rolesBadge }}</span>
                </div>
                <SegmentedControl
                  v-model="form.roles.strategy"
                  :options="roleStrategyOptions"
                  label="角色分配策略"
                  block
                />
                <p class="auto-hint">
                  只补空缺角色；AI 分配直接落库，提案依据记入执行快照事后可查。
                </p>
                <label
                  v-if="['random', 'ai'].includes(form.roles.strategy)"
                  class="auto-check"
                >
                  <input v-model="form.roles.overwrite" type="checkbox" />
                  <span>覆盖已指定角色的音色（会作废对应角色音频）</span>
                </label>
              </section>

              <!-- 4. 预检与合并 -->
              <section class="auto-block" role="group" aria-labelledby="auto-qc-label">
                <span id="auto-qc-label" class="auto-block-title">预检与合并</span>
                <SegmentedControl
                  v-model="form.qc.strategy"
                  :options="qcStrategyOptions"
                  label="预检策略"
                  block
                />
                <label class="auto-check">
                  <input v-model="form.merge.force" type="checkbox" />
                  <span>强制重新合并章节成品（不动逐行音频）</span>
                </label>
              </section>

              <!-- 5. 预检摘要与破坏性放行 -->
              <section class="auto-plan-box" aria-label="预检结果">
                <div class="auto-plan-head">
                  <span class="auto-block-title">预检摘要</span>
                  <span
                    class="auto-ready-pill"
                    :class="plan?.ready ? 'is-ok' : 'is-warn'"
                  >
                    {{ saving ? '刷新预检…' : plan?.ready ? '可执行' : '待处理' }}
                  </span>
                </div>

                <div v-if="plan" class="auto-plan-metrics">
                  <span>需确认音色 {{ plan.needs?.voices_required ?? 0 }} 颗</span>
                  <span>当前缺失 {{ plan.needs?.voices_missing?.length ?? 0 }} 颗</span>
                  <span>待生成 {{ plan.estimate?.rows_pending ?? 0 }} 行</span>
                  <span>待合并 {{ plan.estimate?.chapters_pending_merge ?? 0 }} 章</span>
                </div>

                <div v-if="plan?.destructive?.length" class="auto-destructive-box">
                  <div class="auto-warn-title">
                    <TriangleAlert :size="14" :stroke-width="1.8" />
                    <span>存在会重建产物的动作</span>
                  </div>
                  <ul class="auto-list">
                    <li v-for="(item, idx) in plan.destructive" :key="idx">
                      {{ item.reason }}
                    </li>
                  </ul>
                  <label class="auto-check">
                    <input v-model="form.allow_destructive" type="checkbox" />
                    <span>我已了解影响，放行上述重建操作</span>
                  </label>
                </div>

                <ul v-if="plan?.reasons?.length" class="auto-reasons">
                  <li v-for="(reason, idx) in plan.reasons" :key="idx">{{ reason }}</li>
                </ul>
                <p v-else-if="plan?.ready" class="auto-ok-note">
                  预检通过；将按步骤契约串行补全所有剩余环节。
                </p>
              </section>
            </template>
          </div>

          <footer class="auto-policy-foot">
            <button type="button" class="sh-btn is-ghost" @click="emit('close')">取消</button>
            <button
              type="button"
              class="sh-btn is-soft"
              :disabled="loading || saving || starting"
              @click="handleSaveOnly"
            >
              仅保存方针
            </button>
            <button
              type="button"
              class="sh-btn is-primary"
              :disabled="loading || saving || starting || !plan?.ready"
              @click="handleRun"
            >
              <Play :size="14" :stroke-width="1.8" />
              <span>{{ starting ? '正在启动…' : startLabel }}</span>
            </button>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Loader2, Play, TriangleAlert, X } from 'lucide-vue-next'
import SegmentedControl from '../../components/ui/SegmentedControl.vue'
import { overlayTarget } from '../../composables/overlayTarget'
import { useModalA11y } from '../../composables/modalA11y'
import { say, store } from '../../store'
import * as api from './api'
import { defaultDialogueChoice } from './steps'
import { loadAutoPlan, previewAutoPlan, runAuto, savePolicy, state } from './store'

interface VoiceChoice {
  id: string
  name: string
  engines?: string[]
}

interface EngineChoice {
  key: string
  label: string
}

const props = defineProps<{
  open: boolean
  startLabel: string
}>()

const emit = defineEmits<{
  close: []
  started: []
}>()

const panelEl = ref<HTMLElement | null>(null)
useModalA11y({ open: () => props.open, panel: panelEl, onClose: () => emit('close') })

const loading = ref(false)
const saving = ref(false)
const starting = ref(false)
const syncing = ref(false)

const engineChoices = ref<EngineChoice[]>([])
const voiceChoices = ref<VoiceChoice[]>([])

const dialogueChoice = ref<'yes' | 'no'>('yes')
const form = ref({
  narrator: {
    strategy: 'keep',
    engine: '',
    voice_id: '',
    voice_name: '',
    overwrite: false,
  },
  roles: {
    strategy: 'keep',
    overwrite: false,
  },
  qc: {
    strategy: 'off',
  },
  merge: {
    force: false,
  },
  allow_destructive: false,
})

const plan = computed(() => state.autoPlan)
const isSubtitle = computed(() => state.detail?.kind === 'subtitle')
const chapterVoiceStats = computed(() => {
  const chapters = Array.isArray(state.detail?.chapters) ? state.detail.chapters : []
  const chapterVoices = state.detail?.chapter_voices || {}
  const assigned = chapters.filter((ch: any) => Boolean(chapterVoices[ch.id]?.voice_id)).length
  return { total: chapters.length, assigned }
})
const hasNarratorVoice = computed(() => {
  if (state.detail?.voices?.['旁白']?.voice_id) return true
  if (dialogueChoice.value === 'no' && chapterVoiceStats.value.total > 0) {
    return chapterVoiceStats.value.assigned === chapterVoiceStats.value.total
  }
  return false
})

const dialogueOptions = [
  { label: '有对白（分角色）', value: 'yes' },
  { label: '全篇旁白', value: 'no' },
]

const narratorStrategyOptions = [
  { label: '保留已有', value: 'keep' },
  { label: '指定音色', value: 'voice' },
  { label: '随机', value: 'random' },
  { label: '手动', value: 'manual' },
]

const roleStrategyOptions = [
  { label: '保留已有', value: 'keep' },
  { label: '随机', value: 'random' },
  { label: 'AI 匹配', value: 'ai' },
  { label: '手动', value: 'manual' },
]

const qcStrategyOptions = [
  { label: '关闭', value: 'off' },
  { label: '运行不阻断', value: 'on' },
  { label: '疑似阻断合并', value: 'block' },
]

const filteredNarratorVoices = computed(() => {
  const eng = form.value.narrator.engine
  if (!eng) return voiceChoices.value
  return voiceChoices.value.filter(
    (v) => !Array.isArray(v.engines) || v.engines.includes(eng)
  )
})

const narratorBadge = computed(() => {
  const existing = state.detail?.voices?.['旁白']
  if (existing?.voice_id) return `当前：${existing.voice_name || existing.voice_id}`
  if (dialogueChoice.value === 'no' && chapterVoiceStats.value.assigned > 0) {
    const { assigned, total } = chapterVoiceStats.value
    return assigned === total ? `按章已指定（${total} 章）` : `按章已指定 ${assigned}/${total} 章`
  }
  return '未指定'
})

const rolesBadge = computed(() => {
  const speakers = Array.isArray(state.detail?.speakers) ? state.detail.speakers : []
  const missing = speakers.filter((item: any) => !item?.voice_id).length
  if (!speakers.length) return '拆句分析后生成'
  return missing ? `共 ${speakers.length} 个 · 缺 ${missing} 个` : `共 ${speakers.length} 个 · 已齐`
})

function hydrateFromPlan(planData: any) {
  const p = planData?.policy
  if (!p) return
  syncing.value = true
  try {
    dialogueChoice.value = defaultDialogueChoice(planData)
    form.value = {
      narrator: {
        strategy: String(p.narrator?.strategy || 'keep'),
        engine: String(p.narrator?.engine || ''),
        voice_id: String(p.narrator?.voice_id || ''),
        voice_name: String(p.narrator?.voice_name || ''),
        overwrite: Boolean(p.narrator?.overwrite),
      },
      roles: {
        strategy: String(p.roles?.strategy || 'keep'),
        overwrite: Boolean(p.roles?.overwrite),
      },
      qc: {
        strategy: String(p.qc?.strategy || 'off'),
      },
      merge: {
        force: Boolean(p.merge?.force),
      },
      allow_destructive: Boolean(p.allow_destructive),
    }
  } finally {
    syncing.value = false
  }
}

function buildPayload() {
  const selectedVoice = voiceChoices.value.find((v) => v.id === form.value.narrator.voice_id)
  return {
    version: 1,
    dialogue: dialogueChoice.value === 'yes',
    narrator: {
      strategy: form.value.narrator.strategy,
      engine: form.value.narrator.engine,
      voice_id: form.value.narrator.voice_id,
      voice_name: selectedVoice?.name || form.value.narrator.voice_name,
      overwrite: form.value.narrator.overwrite,
    },
    roles: {
      strategy: form.value.roles.strategy,
      overwrite: form.value.roles.overwrite,
    },
    qc: {
      strategy: form.value.qc.strategy,
    },
    merge: {
      force: form.value.merge.force,
    },
    allow_destructive: form.value.allow_destructive,
  }
}

async function refreshPreview() {
  if (syncing.value || loading.value || !props.open) return
  saving.value = true
  try {
    await previewAutoPlan(buildPayload())
  } catch (error) {
    say(error instanceof Error ? error.message : String(error), { kind: 'error' })
  } finally {
    saving.value = false
  }
}

let previewTimer = 0
function schedulePreview() {
  if (syncing.value || loading.value || !props.open) return
  if (previewTimer) window.clearTimeout(previewTimer)
  previewTimer = window.setTimeout(() => {
    void refreshPreview()
  }, 180)
}

watch([dialogueChoice, form], schedulePreview, { deep: true })

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) {
      if (previewTimer) {
        window.clearTimeout(previewTimer)
        previewTimer = 0
      }
      return
    }
    loading.value = true
    try {
      const [planRes, optRes] = await Promise.all([
        loadAutoPlan(),
        api.voiceOptions(store.producer.key).catch(() => null),
      ])
      if (optRes) {
        engineChoices.value = Array.isArray(optRes.engines) ? optRes.engines : []
        voiceChoices.value = Array.isArray(optRes.voices) ? optRes.voices : []
      }
      if (planRes) {
        hydrateFromPlan(planRes)
        // 方针未确认时仅做只读预检预览，不提前落库，取消弹窗不污染后续前序步骤。
        if (!planRes.policy_confirmed) {
          await previewAutoPlan(buildPayload()).catch(() => null)
        }
      }
    } finally {
      loading.value = false
    }
  }
)

async function handleSaveOnly() {
  if (previewTimer) {
    window.clearTimeout(previewTimer)
    previewTimer = 0
  }
  saving.value = true
  try {
    await savePolicy(buildPayload())
    say('执行方针已保存。', { kind: 'success' })
    emit('close')
  } catch (error) {
    say(error instanceof Error ? error.message : String(error), { kind: 'error' })
  } finally {
    saving.value = false
  }
}

async function handleRun() {
  if (previewTimer) {
    window.clearTimeout(previewTimer)
    previewTimer = 0
  }
  starting.value = true
  try {
    const latest = await savePolicy(buildPayload())
    if (!latest?.ready) return
    const job = await runAuto()
    if (job) {
      emit('started')
      emit('close')
    }
  } catch (error) {
    say(error instanceof Error ? error.message : String(error), { kind: 'error' })
  } finally {
    starting.value = false
  }
}
</script>

<style scoped>
.auto-policy-card {
  width: min(560px, calc(100vw - 32px));
  max-height: min(86vh, 760px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.auto-policy-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--sh-line-soft);
}
.auto-policy-title {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--sh-text);
}
.auto-policy-note {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--sh-text-3);
}
.auto-policy-body {
  padding: 14px 18px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.auto-policy-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 28px 0;
  font-size: 12.5px;
  color: var(--sh-text-3);
}
.auto-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.auto-block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.auto-block-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--sh-text);
}
.auto-badge {
  font-size: 11.5px;
  color: var(--sh-text-3);
}
.auto-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--sh-text-3);
}
.auto-sub-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.auto-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11.5px;
  color: var(--sh-text-2);
}
.auto-check {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--sh-text-2);
  cursor: pointer;
}
.auto-plan-box {
  padding: 12px;
  border-radius: var(--sh-r-md);
  border: 1px solid var(--sh-line);
  background: var(--sh-glass-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.auto-plan-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.auto-ready-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}
.auto-ready-pill.is-ok {
  color: var(--sh-ok);
  background: var(--sh-ok-soft);
}
.auto-ready-pill.is-warn {
  color: var(--sh-warn);
  background: var(--sh-warn-soft);
}
.auto-plan-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  font-size: 11.5px;
  color: var(--sh-text-2);
}
.auto-destructive-box {
  padding: 10px;
  border-radius: var(--sh-r-xs);
  border: 1px solid var(--sh-warn);
  background: var(--sh-warn-soft);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.auto-warn-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--sh-warn);
}
.auto-list,
.auto-reasons {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--sh-text-2);
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.auto-reasons {
  color: var(--sh-danger);
}
.auto-ok-note {
  margin: 0;
  font-size: 12px;
  color: var(--sh-ok);
}
.auto-policy-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 18px;
  border-top: 1px solid var(--sh-line-soft);
}
.spin {
  animation: auto-spin 1s linear infinite;
}
@keyframes auto-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
