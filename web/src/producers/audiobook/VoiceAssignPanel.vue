<template>
  <!-- 音色弹窗的「分配」栏：整张分配表 + 应用按钮。外壳（遮罩、标题、栏目切换）在
       VoiceToolsDialog 里；这里只负责表格本身。 -->
  <div class="voice-panel">
    <div class="auto-body">
      <div class="plan-bar">
        <div class="plan-bar-main">
          <span class="auto-section-label">分配表</span>
          <span class="auto-note">
            {{ countText }}
            <template v-if="defaultText"> · {{ defaultText }}</template>
          </span>
        </div>
        <div class="plan-bar-actions">
          <button type="button" class="sh-btn is-sm is-ghost" :disabled="busy" @click="resetPlan">
            还原
          </button>
          <button
            v-if="!chapterScope"
            type="button"
            class="sh-btn is-sm is-ghost"
            title="先选范围：只补缺音色的角色；都有了就整表重挑"
            :disabled="busy || !options.engines.length"
            @click="openScope('ai')"
          >
            <Loader2 v-if="matching === 'all'" class="spin" :size="13" :stroke-width="1.8" />
            <Sparkles v-else :size="13" :stroke-width="1.8" />
            AI 匹配
          </button>
          <button
            type="button"
            class="sh-btn is-sm is-ghost"
            title="先选范围：随机补缺音色的行；都有了就整表重挑"
            :disabled="busy || !options.engines.length"
            @click="openScope('random')"
          >
            <Loader2 v-if="matching === 'random'" class="spin" :size="13" :stroke-width="1.8" />
            <Shuffle v-else :size="13" :stroke-width="1.8" />
            随机分配
          </button>
        </div>
      </div>

      <div v-if="error" class="plan-error">
              <TriangleAlert :size="14" :stroke-width="1.8" />
              <span>{{ error }}</span>
            </div>

      <div v-if="roleList.length" class="plan-wrap">
        <table class="plan-table">
          <thead>
            <tr>
              <th class="col-role">{{ chapterScope ? '章节' : '角色' }}</th>
              <th class="col-engine">引擎</th>
              <th class="col-mode">生成方式</th>
              <th class="col-voice">音色</th>
              <th class="col-sample">样例</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="role in roleList" :key="roleKey(role)">
              <tr :class="{ 'is-changed': isChanged(roleKey(role)) }">
                <td class="col-role">
                  <div class="role-main">
                    <span class="role-name" :title="role.name">{{ role.name }}</span>
                    <span v-if="isChanged(roleKey(role))" class="sh-chip is-accent">待应用</span>
                  </div>
                  <div class="role-meta">
                    <span>{{ role.rows }} 行</span>
                    <span
                      v-if="reasonOf(roleKey(role)) !== '—'"
                      class="role-reason"
                      :title="reasonOf(roleKey(role))"
                    >
                      · {{ reasonOf(roleKey(role)) }}
                    </span>
                  </div>
                  <!-- AI 匹配时按它挑的音色：性别、年龄、音色词，留在角色栏里
                       方便对照这颗音色为什么合适；手动指定后也继续显示。 -->
                  <div
                    v-if="!chapterScope && profileOf(roleKey(role))"
                    class="role-profile"
                    :title="profileOf(roleKey(role))"
                  >
                    {{ profileOf(roleKey(role)) }}
                  </div>
                  <div
                    v-if="!chapterScope && noteOf(roleKey(role))"
                    class="role-note"
                    :title="noteOf(roleKey(role))"
                  >
                    {{ noteOf(roleKey(role)) }}
                  </div>
                </td>
                <td class="col-engine">
                  <EngineSelect
                    :value="planOf(roleKey(role)).engine"
                    :options="engineOptions"
                    :disabled="busy"
                    :wheel="false"
                    :label="`${role.name} 的引擎`"
                    @change="setEngine(roleKey(role), $event)"
                  />
                </td>
                <td class="col-mode">
                  <EngineSelect
                    :value="planOf(roleKey(role)).mode"
                    :options="modeOptionsFor(roleKey(role))"
                    :disabled="busy || !options.engines.length"
                    :wheel="false"
                    :label="`${role.name} 的生成方式`"
                    @change="setMode(roleKey(role), $event)"
                  />
                </td>
                <td class="col-voice">
                  <!-- 音色设计没有音色可选：这一格本身就是描述输入框，
                       与左边的「生成方式」同行对应，不再另开一行。
                       框里没写字也能点星星——描述由 AI 现写，用户只需改。 -->
                  <div
                    v-if="planOf(roleKey(role)).mode === 'design'"
                    class="voice-field"
                    :class="{ 'is-disabled': busy }"
                  >
                    <input
                      v-model="planOf(roleKey(role)).design_prompt"
                      type="text"
                      class="voice-design"
                      :disabled="busy"
                      placeholder="描述声线、年龄感与说话方式，或点星星让 AI 写"
                      :aria-label="`${role.name} 的音色描述`"
                      :title="planOf(roleKey(role)).design_prompt"
                      @input="touch(roleKey(role))"
                    />
                    <div
                      v-if="!chapterScope && !isNarrator(roleKey(role))"
                      class="voice-field-acts"
                    >
                      <button
                        type="button"
                        class="field-act"
                        :class="{ 'is-busy': matching === roleKey(role) }"
                        :disabled="busy"
                        title="AI 匹配"
                        :aria-label="`让 AI 写 ${role.name} 的音色描述`"
                        @click="matchOne(roleKey(role))"
                      >
                        <Loader2
                          v-if="matching === roleKey(role)"
                          class="spin"
                          :size="13"
                          :stroke-width="2"
                        />
                        <Sparkles v-else :size="13" :stroke-width="1.9" />
                      </button>
                    </div>
                  </div>
                  <VoiceCombo
                    v-else
                    :value="planOf(roleKey(role)).voice_id"
                    :options="voiceOptionsFor(roleKey(role))"
                    :disabled="busy || !planOf(roleKey(role)).engine"
                    :label="`${role.name} 的音色`"
                    placeholder="输入音色名或标签"
                    @change="setVoice(roleKey(role), $event)"
                  >
                    <template #suffix>
                      <button
                        type="button"
                        class="field-act"
                        :disabled="!playable(roleKey(role))"
                        :title="planOf(roleKey(role)).sample_file ? '试听这一行选中的样例' : '试听这条音色（主样例）'"
                        aria-label="试听音色"
                        @click="play(roleKey(role))"
                      >
                        <Play :size="11" :stroke-width="2.2" fill="currentColor" />
                      </button>
                      <button
                        v-if="!chapterScope && !isNarrator(roleKey(role))"
                        type="button"
                        class="field-act"
                        :class="{ 'is-busy': matching === roleKey(role) }"
                        :disabled="busy"
                        title="AI 匹配"
                        :aria-label="`让 AI 匹配 ${role.name} 的音色`"
                        @click="matchOne(roleKey(role))"
                      >
                        <Loader2
                          v-if="matching === roleKey(role)"
                          class="spin"
                          :size="13"
                          :stroke-width="2"
                        />
                        <Sparkles v-else :size="13" :stroke-width="1.9" />
                      </button>
                    </template>
                  </VoiceCombo>
                </td>
                <td class="col-sample">
                  <span v-if="planOf(roleKey(role)).mode === 'design'" class="sample-none">—</span>
                  <EngineSelect
                    v-else
                    :value="planOf(roleKey(role)).sample_file"
                    :options="sampleOptionsFor(roleKey(role))"
                    :disabled="busy || !planOf(roleKey(role)).voice_id"
                    :wheel="false"
                    :label="`${role.name} 用哪条样例`"
                    @open="ensureSamples(roleKey(role))"
                    @change="setSample(roleKey(role), $event)"
                  />
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <p v-else class="auto-empty">
        {{ chapterScope ? '还没有可分配的章节。' : '还没有可分配的角色，先完成对白分析。' }}
      </p>

      <ul v-if="warnings.length" class="auto-warnings">
        <li v-for="(warning, index) in warnings" :key="index">{{ warning }}</li>
      </ul>
    </div>

    <footer class="auto-foot">
      <span class="auto-foot-state">{{ footState }}</span>
      <button type="button" class="sh-btn is-ghost" :disabled="applying" @click="close">
        取消
      </button>
      <button
        type="button"
        class="sh-btn is-primary"
        :disabled="applying || !options.engines.length || !changedRows.length"
        @click="apply"
      >
        {{ applying ? '应用中……' : `应用 ${changedRows.length} 项` }}
      </button>
    </footer>

    <VoiceScopeDialog
      :open="scopeOpen"
      :task="scopeTask"
      :buckets="options.scope.buckets"
      :total="options.scope.total"
      :selection="scopeState"
      :busy="busy"
      :hint="scopeHint"
      @close="scopeOpen = false"
      @confirm="runWithScope"
    />
  </div>
</template>

<script setup>
// @ts-check
import { computed, reactive, ref, watch } from 'vue'
import { Loader2, Play, Shuffle, Sparkles, TriangleAlert } from 'lucide-vue-next'
import { actions, say, store } from '../../store'
import { api } from '../../api'
import {
  assignChapterVoices,
  assignVoices,
  randomAssign,
  runAssist,
  scopeState,
  scopeTokens,
} from './store'
import { PLACEHOLDER_SPEAKERS } from './assign'
import EngineSelect from '../../components/EngineSelect.vue'
import VoiceCombo from './VoiceCombo.vue'
import VoiceScopeDialog from './VoiceScopeDialog.vue'
import { voiceOptions } from './api'

const props = defineProps({
  open: { type: Boolean, default: false },
  /** 分配表的行；有对白时一行一个角色（含旁白），没识别出对白时一行一章。 */
  roles: { type: Array, default: () => [] },
  /** 按章分配：表头写「章节」，一行一章，不参与 AI 匹配。 */
  chapterScope: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'applied'])

const roleList = computed(() => /** @type {any[]} */ (props.roles))

/**
 * 行的身份：角色用名字，章用章 id（章名可以重）。
 *
 * @param {any} role
 */
const roleKey = (role) => role.key || role.name


/** @type {Record<string, string>} */
const MODE_LABELS = { preset: '平台预置', clone: '音色克隆', design: '音色设计' }
/** 旁白不是书里的角色：它占一行、能手动指定，但不交给 AI 匹配。 */
const NARRATOR = '旁白'
/**
 * @param {any} name
 */
const isNarrator = (name) => name === NARRATOR
const applying = ref(false)
/** 正在匹配的角色名，或 ``'all'``；'' = 空闲。 */
const matching = ref('')
const error = ref('')
const warnings = ref([])
const options = reactive(/** @type {any} */ ({
  engines: [],
  voices: [],
  default_engine: '',
  default_mode: '',
  default_label: '',
  /** 可选范围：按目录切出来的块与全库条数，来自 ``voice-options.scope``。 */
  scope: /** @type {any} */ ({ buckets: [], total: 0 }),
}))
/** 范围弹窗：点「AI 匹配」或「随机分配」都先问一次范围。 */
const scopeOpen = ref(false)
/** 这一轮要跑的动作，决定按钮文案。 */
const scopeTask = ref('ai')
/** 每行的编辑状态；``source`` 说明音色从哪来，``touched`` 记录用户是否动过这一行。 */
const plan = ref(/** @type {Record<string, any>} */ ({}))

const busy = computed(() => Boolean(matching.value) || applying.value)
const assignedCount = computed(
  () => roleList.value.filter((role) => currentOf(roleKey(role))?.voice_id).length
)
const countText = computed(() =>
  props.chapterScope
    ? `${roleList.value.length} 章 · ${assignedCount.value} 章已有音色`
    : `${roleList.value.length} 个角色 · ${assignedCount.value} 个已有音色`
)
const defaultText = computed(() => {
  if (!options.default_label) return ''
  // 默认可用的引擎都挑不到时后端退回就绪的那台：标一句「未启动」，
  // 免得用户以为生成失败的毛病在别处。
  const idle = (options.engines || []).some(
    (/** @type {any} */ item) => item.key === options.default_engine && !item.available
  )
  const label = idle ? `${options.default_label}（未启动）` : options.default_label
  const mode = MODE_LABELS[options.default_mode]
  return mode ? `默认 ${label} · ${mode}` : `默认 ${label}`
})
const engineOptions = computed(() =>
  (options.engines || []).map(/** @param {any} item */ (item) => ({
    key: item.key,
    label: item.kind === 'local' ? `${item.label} · 本地` : item.label,
    // 此刻能不能合成：绿点由这一项画，前端不另推。
    available: Boolean(item.available),
  }))
)
/** 顶部两个批量入口只补还没音色的行：已有音色的、手动挑过的都不动。
 *  要重挑某一行就点那一行的星星；旁白与占位说话人不是书里的角色，都不参与。 */
const aiRows = computed(() =>
  roleList.value.filter(
    (role) =>
      !isNarrator(roleKey(role)) &&
      !PLACEHOLDER_SPEAKERS.has(roleKey(role)) &&
      !isResolved(roleKey(role))
  )
)
/** 批量的目标行：先补缺音色的；一行都不缺就是整张表，重挑全部。 */
const bulkRows = computed(() => {
  if (aiRows.value.length) return aiRows.value
  return roleList.value.filter(
    (role) => !isNarrator(roleKey(role)) && !PLACEHOLDER_SPEAKERS.has(roleKey(role))
  )
})
/** 整表重挑时说清楚会覆盖：确认就是执行，不再另弹一次。 */
const scopeHint = computed(() => {
  if (aiRows.value.length) return ''
  const size = bulkRows.value.length
  if (!size) return ''
  return props.chapterScope
    ? `都已指定音色：确认后按所选范围重挑这 ${size} 章。`
    : `都已指定音色：确认后按所选范围重挑这 ${size} 个角色。`
})
const changedRows = computed(() =>
  roleList.value.filter(
    (role) => isResolved(roleKey(role)) && isChanged(roleKey(role))
  )
)
const footState = computed(() => {
  if (matching.value === 'all') return 'AI 正在匹配……'
  if (matching.value === 'random') return '正在随机分配……'
  if (matching.value) return `AI 正在匹配「${matching.value}」……`
  if (!options.engines.length) return '没有可用引擎：先在设置里配置一台。'
  if (!changedRows.value.length) return ''
  return `将应用 ${changedRows.value.length} 项`
})

/* 弹窗改成两栏合一后，这一栏是「打开时新建」的：创建那一刻 open 已经是 true，
   不会再有 false → true 的变化。所以必须 immediate，否则分配表停在空状态，
   引擎 / 方式 / 音色全没值，看起来像全部不可选。 */
watch(
  () => props.open,
  (open) => {
    if (!open) return
    error.value = ''
    warnings.value = []
    matching.value = ''
    resetPlan()
    void loadOptions().then(() => {
      if (props.open && untouched()) resetPlan()
    })
  },
  { immediate: true }
)

watch(
  () => roleList.value.map((role) => roleKey(role)).join('|'),
  () => {
    if (props.open && untouched()) resetPlan()
  }
)

/**
 * @param {any} name
 */
function planOf(name) {
  return (
    plan.value[name] || {
      engine: '',
      mode: '',
      voice_id: '',
      design_prompt: '',
      /** 固定样例的文件名；空 = 按情绪匹配。 */
      sample_file: '',
      reason: '',
      /** AI 这次写了一句与库里不同的描述：音色没变也要点「应用」才存得下来。 */
      reason_dirty: false,
      /** AI 按它挑的音色：性别 · 年龄 · 音色词，显示在角色栏。 */
      profile: '',
      /** 画像里那句身份与说话方式，比词表更像人话。 */
      note: '',
      source: 'current',
      touched: false,
    }
  )
}

/**
 * @param {any} name
 */
function currentOf(name) {
  return roleList.value.find((role) => roleKey(role) === name)?.current || null
}

function untouched() {
  return Object.values(plan.value).every(
    (choice) =>
      choice.source !== 'manual' &&
      choice.source !== 'ai' &&
      choice.source !== 'random' &&
      !choice.touched
  )
}

/**
 * @param {any} engineKey
 */
function defaultModeOf(engineKey) {
  const found = options.engines.find(/** @param {any} item */ (item) => item.key === engineKey)
  return found?.default_mode || 'clone'
}

/**
 * 当前音色是哪种方式来路：设计 / 本地克隆 / 平台预置（换到别家当参考音频时按克隆算）。
 *
 * @param {any} voice
 * @param {any} engineKey
 */
function modeOfVoice(voice, engineKey) {
  if (!voice) return ''
  if (voice.design) return 'design'
  if (voice.local) return 'clone'
  if (voice.source && voice.source === engineKey) return 'preset'
  return 'clone'
}

/**
 * @param {any} name
 */
function designPromptOf(name) {
  const voiceId = currentOf(name)?.voice_id
  if (!voiceId) return ''
  return options.voices.find(/** @param {any} voice */ (voice) => voice.id === voiceId)?.design_prompt || ''
}

/** 把整张表铺回「当前分配」：打开弹窗、点「还原」都走这里。 */
function resetPlan() {
  plan.value = Object.fromEntries(
    roleList.value.map((role) => {
      const current = role.current || null
      // 指定过就照库里读回：这一行可能已经出过音频，引擎与音色不能跟着在线状态变。
      // 只有从没指定过的行才用默认引擎；默认本身也只挑此刻可用的那台。
      const engine = current?.engine || options.default_engine
      const voice = options.voices.find(/** @param {any} item */ (item) => item.id === current?.voice_id)
      const mode = modeOfVoice(voice, engine) || defaultModeOf(engine)
      // 库里存着上次 AI 写下的角色描述（画像 note）：打开就摆回角色栏。
      const savedReason = String(current?.reason || '').trim()
      return [
        roleKey(role),
        {
          engine,
          mode,
          voice_id: mode === 'design' ? '' : current?.voice_id || '',
          design_prompt: mode === 'design' ? designPromptOf(roleKey(role)) : '',
          // 复刻「当前分配」：原来钉住某条样例的，这里也填回去。
          sample_file:
            mode !== 'design' && current?.sample_mode === 'fixed'
              ? current.sample_file || ''
              : '',
          reason: savedReason,
          reason_dirty: false,
          profile: '',
          note: '',
          // saved = 从库里读回来的依据，仍然算「没动过」，AI 再匹配时可以整体刷新。
          source: savedReason ? 'saved' : 'current',
          touched: false,
        },
      ]
    })
  )
  error.value = ''
  warnings.value = []
}

async function loadOptions() {
  try {
    const payload = await voiceOptions(store.producer.key)
    options.engines = payload.engines || []
    options.voices = payload.voices || []
    options.default_engine = payload.default_engine || ''
    options.default_mode = payload.default_mode || ''
    options.default_label =
      options.engines.find(/** @param {any} item */ (item) => item.key === options.default_engine)?.label || ''
    options.scope = payload.scope || { buckets: [], total: 0 }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

/**
 * @param {any} engineKey
 */
function modesOf(engineKey) {
  const found = options.engines.find(/** @param {any} item */ (item) => item.key === engineKey)
  return found?.modes?.length ? found.modes : []
}

/**
 * @param {any} name
 */
function modeOptionsFor(name) {
  return modesOf(planOf(name).engine).map(
    /** @param {string} mode */
    (mode) => ({
      key: mode,
      label: MODE_LABELS[mode] || mode,
    })
  )
}

/**
 * 这台引擎 + 这个方式下真正能选的音色（不含「当前值兜底」）。
 *
 * @param {any} name
 */
function voiceCandidates(name) {
  const choice = planOf(name)
  if (choice.mode === 'design') return []
  return (options.voices || []).filter(/** @param {any} voice */ (voice) => {
    if (!voice.engines?.includes(choice.engine)) return false
    if (choice.mode === 'preset') {
      return !voice.local && voice.source === choice.engine && !voice.design
    }
    if (choice.mode === 'clone') return voice.samples > 0 && !voice.design
    return true
  })
}

/**
 * 下拉里的一项：候选之外，当前值即使不匹配筛选也留着，方便看和换回去。
 * ``keywords`` 把标签、语言这些不进标签行的字段也给搜索：音色名只记得一半时，
 * 打「温柔 女」也能找到相近的候选。
 *
 * @param {any} name
 */
function voiceOptionsFor(name) {
  const choice = planOf(name)
  const usable = voiceCandidates(name)
  const current = currentOf(name)
  if (current?.voice_id && !usable.some(/** @param {any} voice */ (voice) => voice.id === current.voice_id)) {
    usable.unshift({
      id: current.voice_id,
      name: current.voice_name || current.voice_id,
      gender: '',
      age: '',
      samples: 0,
      engines: [choice.engine],
    })
  }
  return usable.map(/** @param {any} voice */ (voice) => {
    const bits = [voice.gender, voice.age].filter(Boolean).join('·')
    const tail = voice.design ? ' · 设计' : bits ? ` · ${bits}` : ''
    const keywords = [
      voice.name,
      voice.gender,
      voice.age,
      voice.language,
      voice.design ? '设计' : '',
      ...(voice.tags || []),
    ]
      .filter(Boolean)
      .join(' ')
    return { key: voice.id, label: `${voice.name}${tail}`, keywords }
  })
}

/** 样例：默认「按情绪匹配」，展开这一格时才去拉这条音色的样例行。 */
const DEFAULT_SAMPLE = { key: '', label: '按情绪匹配' }
const sampleCache = reactive(new Map())
const samplePending = reactive(new Set())

/**
 * 样例名与音色详情同一套说法：去序号扩展名，后面跟情绪 / 主样例。
 *
 * @param {any} item
 */
function sampleLabel(item) {
  const name = String(item.file || '').replace(/\.[^.]+$/, '').replace(/^\d+[_-]?/, '')
  const bits = [item.emotion, item.is_main ? '主样例' : ''].filter(Boolean)
  return bits.length ? `${name} · ${bits.join(' · ')}` : name
}

/**
 * @param {any} name
 */
function sampleOptionsFor(name) {
  const choice = planOf(name)
  if (choice.mode === 'design' || !choice.voice_id) return [DEFAULT_SAMPLE]
  const rows = sampleCache.get(choice.voice_id) || []
  return [DEFAULT_SAMPLE, ...rows.map(/** @param {any} item */ (item) => ({ key: item.file, label: sampleLabel(item) }))]
}

/**
 * @param {any} name
 */
async function ensureSamples(name) {
  const voiceId = planOf(name).voice_id
  if (!voiceId || sampleCache.has(voiceId) || samplePending.has(voiceId)) return
  samplePending.add(voiceId)
  try {
    const detail = await api.voice(voiceId)
    sampleCache.set(voiceId, detail.samples || [])
  } catch {
    // 扫不到样例不影响分配：合成时会退回主样例。
    sampleCache.set(voiceId, [])
  } finally {
    samplePending.delete(voiceId)
  }
}

/**
 * @param {any} name
 * @param {File} file
 */
function setSample(name, file) {
  const choice = plan.value[name]
  if (!choice) return
  choice.sample_file = file || ''
  touched(choice)
}

/**
 * 角色栏里的描述：AI 写下的那句一直显示，换引擎、换音色、换样例都不清。
 *
 * @param {any} name
 */
function reasonOf(name) {
  const choice = planOf(name)
  if (choice.reason) return choice.reason
  if (!isResolved(name)) return '—'
  if (choice.source === 'ai') return 'AI 匹配'
  if (choice.source === 'random') return '随机分配'
  if (choice.mode === 'design') {
    // 原样填回的设计音色不算改过，只有动过描述才说「用户设置」。
    return choice.design_prompt.trim() === designPromptOf(name) && !choice.touched
      ? '—'
      : '用户设置'
  }
  if (choice.source === 'manual' || choice.touched) return '用户设置'
  return '—'
}

/**
 * 角色栏里的声音画像：AI 按它挑的音色（没有就整行不占位）。
 *
 * @param {any} name
 */
function profileOf(name) {
  return planOf(name).profile || ''
}

/**
 * 画像里那句「身份 + 年龄感 + 说话方式」：比词表更能说明这是谁。
 *
 * @param {any} name
 */
function noteOf(name) {
  return planOf(name).note || ''
}

/**
 * @param {any} name
 */
function isResolved(name) {
  const choice = planOf(name)
  if (choice.mode === 'design') return Boolean(choice.design_prompt.trim())
  return Boolean(choice.voice_id)
}

/**
 * @param {any} name
 */
function isChanged(name) {
  const choice = planOf(name)
  const current = currentOf(name)
  // AI 这次写下了新描述：即使音色没动，也得有一次「应用」把它存下来。
  if (choice.reason_dirty) return true
  if (choice.mode === 'design') {
    const prompt = choice.design_prompt.trim()
    if (!prompt) return false
    return prompt !== designPromptOf(name)
  }
  if (!choice.voice_id) return false
  const currentSample = current?.sample_mode === 'fixed' ? current.sample_file || '' : ''
  return (
    choice.voice_id !== (current?.voice_id || '') ||
    (choice.engine || '') !== (current?.engine || '') ||
    (choice.sample_file || '') !== currentSample
  )
}

/**
 * 用户动过这一行：只记「改过」，AI 写下的描述留着不动。
 *
 * @param {any} choice
 */
function touched(choice) {
  choice.touched = true
  if (choice.source === 'ai' || choice.source === 'random' || choice.source === 'saved') {
    choice.source = 'current'
  }
}

/**
 * @param {any} name
 */
function touch(name) {
  const choice = plan.value[name]
  if (choice) touched(choice)
}

/**
 * @param {any} name
 * @param {any} engineKey
 */
function setEngine(name, engineKey) {
  const choice = plan.value[name]
  if (!choice) return
  choice.engine = engineKey
  const modes = modesOf(engineKey)
  if (!modes.includes(choice.mode)) {
    choice.mode = modes.includes(defaultModeOf(engineKey))
      ? defaultModeOf(engineKey)
      : modes[0] || ''
  }
  if (choice.voice_id && !voiceCandidates(name).some(/** @param {any} voice */ (voice) => voice.id === choice.voice_id)) {
    choice.voice_id = ''
    choice.sample_file = ''
  }
  touched(choice)
}

/**
 * @param {any} name
 * @param {any} modeKey
 */
function setMode(name, modeKey) {
  const choice = plan.value[name]
  if (!choice) return
  choice.mode = modeKey
  if (modeKey === 'design') {
    choice.voice_id = ''
    choice.sample_file = ''
  } else if (choice.voice_id) {
    const still = voiceCandidates(name).some(/** @param {any} voice */ (voice) => voice.id === choice.voice_id)
    if (!still) {
      choice.voice_id = ''
      choice.sample_file = ''
    }
  }
  touched(choice)
}

/**
 * @param {any} name
 * @param {any} voiceId
 */
function setVoice(name, voiceId) {
  const choice = plan.value[name]
  if (!choice) return
  // 换了音色，原来钉住的样例属于上一条，留着会指向不存在的文件。
  if (voiceId !== choice.voice_id) choice.sample_file = ''
  choice.voice_id = voiceId
  choice.touched = true
  if (voiceId) {
    // 只改「这条是用户挑的」：描述属于角色，换音色不作废。
    choice.source = 'manual'
  } else if (choice.source === 'manual') {
    choice.source = 'current'
  }
}

/**
 * @param {any} name
 */
function choiceOf(name) {
  const choice = planOf(name)
  const design = choice.mode === 'design' ? choice.design_prompt.trim() : ''
  // 输入框里预填的是库里上次那段描述：用户没动过就不算定稿，交给模型
  // 在这次分配里直接写一句——否则旧描述会一直挡住新提示词。
  const own = design && design !== designPromptOf(name) ? design : ''
  return { engine: choice.engine, mode: choice.mode, design_prompt: own }
}

/**
 * @param {any} err
 */
function errorText(err) {
  return err instanceof Error ? err.message : String(err)
}

/**
 * @param {any} name
 */
async function matchOne(name) {
  if (busy.value || isNarrator(name)) return
  matching.value = name
  error.value = ''
  try {
    const payload = await runAssist('voice_assign', {
      speakers: [name],
      choices: { [name]: choiceOf(name) },
      // 单行重挑不弹范围：沿用上次确认的那一份。
      scope: scopeTokens(),
    })
    mergeProposal(payload.preview, [name])
  } catch (err) {
    error.value = errorText(err)
  } finally {
    matching.value = ''
  }
}

/** 打开范围弹窗：两个批量入口都要先定「从哪些音色里挑」。
 *  都已指定时照样打开，由弹窗里的说明让用户确认整表重挑。 */
/** @param {string} task */
function openScope(task) {
  if (busy.value) return
  if (!bulkRows.value.length) {
    say(props.chapterScope ? '这本书还没有章节。' : '这本书没有可分配的角色。', {
      kind: 'warn',
    })
    return
  }
  scopeTask.value = task
  scopeOpen.value = true
}

/** @param {any} selection */
async function runWithScope(selection) {
  scopeState.all = Boolean(selection.all)
  scopeState.items = selection.items || []
  scopeOpen.value = false
  const scope = scopeTokens()
  if (scopeTask.value === 'random') await randomAll(scope)
  else await matchAll(scope)
}

/** @param {any} scope */
async function matchAll(scope) {
  if (busy.value) return
  const names = bulkRows.value.map((role) => roleKey(role))
  if (!names.length) return
  matching.value = 'all'
  error.value = ''
  try {
    const payload = await runAssist('voice_assign', {
      speakers: names,
      choices: Object.fromEntries(names.map(/** @param {any} name */ (name) => [name, choiceOf(name)])),
      scope,
    })
    mergeProposal(payload.preview, names)
  } catch (err) {
    error.value = errorText(err)
  } finally {
    matching.value = ''
  }
}

/** @param {any} scope */
async function randomAll(scope) {
  if (busy.value) return
  const names = bulkRows.value.map((role) => roleKey(role))
  if (!names.length) return
  matching.value = 'random'
  error.value = ''
  try {
    const payload = await randomAssign({
      // 按章分配表一行一章，内容按章给；按角色时仍按角色名。
      ...(props.chapterScope ? { chapters: names } : { speakers: names }),
      choices: Object.fromEntries(names.map(/** @param {any} name */ (name) => [name, choiceOf(name)])),
      scope,
    })
    mergeProposal(payload.preview, names, 'random')
  } catch (err) {
    error.value = errorText(err)
  } finally {
    matching.value = ''
  }
}

/**
 * 把一次提案落回表格：没给建议的行保留用户已填的内容，只写一句原因。
 * 行按角色来的带 ``speaker``，按章来的带 ``chapter_id``——两种表都按同一个键归位。
 *
 * @param {any} preview
 * @param {any} names
 * @param {string} source
 */
function mergeProposal(preview, names, source = 'ai') {
  const rows = preview?.assignments || []
  const missed = preview?.unmatched || []
  const keyOf = /** @param {any} item */ (item) => String(item.chapter_id || item.speaker || '')
  const bySpeaker = Object.fromEntries(rows.map(/** @param {any} item */ (item) => [keyOf(item), item]))
  for (const name of names) {
    const choice = plan.value[name]
    if (!choice) continue
    const row = bySpeaker[name]
    if (!row) {
      const miss = missed.find(/** @param {any} item */ (item) => keyOf(item) === name)
      // 没给建议不擦掉已经写着的描述：只在还没有描述时落一句说明。
      const blank = source === 'random' ? '没有可用的音色' : 'AI 没有给出建议'
      choice.reason = choice.reason || (miss?.reason ? `未匹配：${miss.reason}` : blank)
      if (choice.source !== 'manual') choice.source = source
      continue
    }
    choice.engine = row.engine || choice.engine
    if (source === 'ai') {
      // 描述与画像只有模型给得出：随机分配不写这些，也不把「随机分配」当描述落库。
      choice.reason = row.reason || choice.reason
      choice.profile = String(row.profile || '')
      choice.note = String(row.note || '')
      // 与库里那句不同才算有新描述要存；音色没变时靠它让「应用」可点。
      // 落库的是画像 note（角色说明），重开弹框只带得回这一句。
      const description = choice.note || row.reason || ''
      choice.reason_dirty =
        Boolean(description) && description !== (currentOf(name)?.reason || '')
    }
    if (row.mode === 'design') {
      choice.mode = 'design'
      choice.design_prompt = row.design_prompt || choice.design_prompt
      choice.voice_id = ''
      // 描述是这次 AI 写的（或沿用了用户原先填的），算这一次的建议；
      // 用户之后手改描述时 touch() 会把它打回「用户设置」。
      choice.touched = false
      choice.source = source
    } else {
      choice.voice_id = row.voice_id || ''
      choice.mode = row.mode || choice.mode
      choice.touched = false
      choice.source = source
    }
  }
  warnings.value = preview?.warnings || []
}

/**
 * @param {any} name
 */
function playable(name) {
  const voiceId = planOf(name).voice_id
  if (!voiceId) return false
  return (options.voices.find(/** @param {any} voice */ (voice) => voice.id === voiceId)?.samples || 0) > 0
}

//: 试听地址按音色记一份，用来让同一颗按钮在播放/停止之间切换。
const playUrls = new Map()

/**
 * @param {any} name
 */
async function play(name) {
  const choice = planOf(name)
  const voiceId = choice.voice_id
  if (!voiceId || !playable(name)) return
  const label = voiceOptionsFor(name).find(/** @param {any} item */ (item) => item.key === voiceId)?.label || voiceId
  try {
    const detail = await api.voice(voiceId)
    const samples = detail.samples || []
    // 这一行钉了哪条样例就播哪条；没钉（按情绪匹配）才播主样例。
    const pinned = choice.sample_file
      ? samples.find(/** @param {any} sample */ (sample) => sample.file === choice.sample_file)
      : null
    const target = pinned || samples.find(/** @param {any} sample */ (sample) => sample.is_main) || samples[0]
    if (!target?.audio_url) {
      say('这条音色没有可试听的样例。', { kind: 'warn' })
      return
    }
    // 播的就是这一段才切「停止」：换了样例会去播新的，不会误停上一段。
    if (playUrls.get(voiceId) === target.audio_url && store.player.url === target.audio_url) {
      actions.togglePlay()
      return
    }
    playUrls.set(voiceId, target.audio_url)
    actions.play({
      url: target.audio_url,
      label,
      sub: target.file,
      voice: detail,
    })
  } catch (err) {
    say(errorText(err), { kind: 'error' })
  }
}

async function apply() {
  const rows = changedRows.value.map((role) => {
    const choice = planOf(roleKey(role))
    if (props.chapterScope) {
      const design = choice.mode === 'design'
      return {
        chapter_id: role.chapter_id,
        engine: choice.engine,
        voice_id: design ? '' : choice.voice_id,
        mode: choice.mode,
        design_prompt: design ? choice.design_prompt.trim() : '',
        // 钉住某条样例就是 fixed；否则沿用按情绪匹配。
        sample_mode: !design && choice.sample_file ? 'fixed' : 'emotion',
        sample_file: design ? '' : choice.sample_file || '',
      }
    }
    // 角色描述优先存画像 note：它写给用户看，重开弹框也靠它认识这个角色。
    const reason = choice.note || choice.reason || ''
    if (choice.mode === 'design') {
      return {
        speaker: role.name,
        engine: choice.engine,
        voice_id: '',
        mode: 'design',
        design_prompt: choice.design_prompt.trim(),
        reason,
      }
    }
    return {
      speaker: role.name,
      engine: choice.engine,
      voice_id: choice.voice_id,
      mode: choice.mode,
      // 钉住某条样例就是 fixed；否则沿用按情绪匹配。
      sample_mode: choice.sample_file ? 'fixed' : 'emotion',
      sample_file: choice.sample_file || '',
      reason,
    }
  })
  if (!rows.length) return
  applying.value = true
  error.value = ''
  try {
    const payload = props.chapterScope
      ? await assignChapterVoices(rows)
      : await assignVoices(rows, true)
    if (payload) {
      emit('applied', payload)
      emit('close')
    }
  } finally {
    applying.value = false
  }
}

function close() {
  emit('close')
}
</script>

<style scoped src="./VoiceAssignPanel.css"></style>
