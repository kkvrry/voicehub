<template>
  <!-- 角色设置：从名牌那儿就地铺开，盖住名牌与画面左半，不换页。 -->
  <button
    v-if="open"
    type="button"
    class="rc-scrim"
    tabindex="-1"
    aria-label="收起角色设置"
    @click="close"
  />
  <Transition name="rc-sheet">
    <aside v-if="open && char" class="rc-sheet" role="dialog" aria-modal="true" aria-label="角色设置">
      <header class="rc-sheet-head">
        <h2>{{ state.sheetNew ? '新建角色' : '角色设置' }}</h2>
        <span class="rc-save" :class="{ 'is-busy': state.saving }">
          {{ state.saving ? '保存中…' : '已保存' }}
        </span>
        <button
          type="button"
          class="rc-sheet-close"
          title="收起"
          aria-label="收起角色设置"
          @click="close"
        >
          <X :size="15" :stroke-width="1.8" />
        </button>
      </header>

      <div class="rc-sheet-body">
        <label class="rc-field">
          <span>名字</span>
          <input
            v-model="nameModel"
            class="sh-field"
            maxlength="24"
            autocomplete="off"
          />
        </label>

        <label class="rc-field">
          <span>介绍</span>
          <textarea
            v-model="introModel"
            class="sh-field rc-intro-in"
            rows="2"
            maxlength="160"
            placeholder="一句话：她是谁、此刻在哪儿。用音色卡创建时自动填入音色描述。"
          />
        </label>

        <div class="rc-field">
          <div class="rc-field-head">
            <span>人设</span>
            <button
              type="button"
              class="rc-ai"
              :disabled="state.personaBusy || !char.name.trim()"
              :title="
                char.name.trim()
                  ? '按名字和介绍让对话模型写一段人设'
                  : '先给角色起个名字'
              "
              @click="onPersona"
            >
              <Loader2 v-if="state.personaBusy" class="rc-spin" :size="11" />
              <Sparkles v-else :size="11" :stroke-width="1.8" />
              {{ state.personaBusy ? '写人设中…' : 'AI 生成' }}
            </button>
          </div>
          <textarea
            v-model="personaModel"
            class="sh-field rc-persona-in"
            rows="4"
            maxlength="1200"
            placeholder="告诉模型她怎么说话、和你的关系……"
          />
          <p v-if="state.personaError" class="rc-note is-warn">{{ state.personaError }}</p>
        </div>

        <section class="rc-sheet-sec">
          <h3>声音</h3>
          <div class="rc-voice">
            <span class="rc-voice-avatar" :style="avatarStyle">{{ voiceInitial }}</span>
            <div class="rc-voice-main">
              <strong>{{ voiceLabel(char) }}</strong>
            </div>
            <button
              v-if="previewUrl"
              type="button"
              class="rc-voice-play"
              :class="{ 'is-on': voicePlaying }"
              :title="voicePlaying ? '停止试听' : '试听这条音色'"
              aria-label="试听这条音色"
              @click="previewVoice"
            >
              <Square v-if="voicePlaying" :size="9" fill="currentColor" />
              <Play v-else :size="11" fill="currentColor" />
            </button>
            <button
              v-if="char.voice_id"
              type="button"
              class="rc-voice-clear"
              title="清除音色"
              aria-label="清除音色"
              @click="clearVoice"
            >
              <X :size="12" :stroke-width="1.8" />
            </button>
          </div>

          <div class="rc-field rc-voice-picker">
            <span>选择音色</span>
            <VoicePicker
              v-model="pickedVoiceId"
              :voices="voices"
              placeholder="输入名称、标签或音色 ID 检索…"
            />
          </div>

          <div v-if="char.voice_id" class="rc-field is-flat">
            <span>合成引擎</span>
            <!-- 收成一行：只显示现在用的那台；展开才列候选，绿点 = 此刻真能用。 -->
            <div class="rc-engine-row">
              <i
                class="rc-engine-dot"
                :class="{ 'is-ok': currentEngineReady }"
                aria-hidden="true"
              />
              <select
                :value="char.voice_engine || 'auto'"
                class="sh-field"
                aria-label="合成引擎"
                @change="onEngineChange"
              >
                <option value="auto">
                  自动{{ autoEngine ? ` · ${engineLabel(autoEngine)}` : '（没有可用的本地引擎）' }}
                </option>
                <option v-if="pinnedEngineLabel" :value="char.voice_engine" disabled>
                  {{ pinnedEngineLabel }}（不可用）
                </option>
                <option
                  v-for="item in engineOptions"
                  :key="item.key"
                  :value="item.key"
                  :disabled="!item.available"
                >
                  {{ item.label }}{{ item.kind === 'cloud' ? '（按量计费）' : '' }}{{ item.available ? '' : '（不可用）' }}
                </option>
              </select>
            </div>
            <p
              v-if="!autoEngine && !engineOptions.some((item) => item.available)"
              class="rc-note is-warn"
            >
              没有可用的引擎：本地引擎要在「引擎」页启起来并有实例在跑；云端引擎要配好密钥。
            </p>
          </div>

          <template v-if="char.voice_id && voiceIsLocal">
            <div class="rc-field-head rc-sample-head">
              <span>样例</span>
              <span v-if="state.voiceSamplesBusy" class="rc-sample-count">读取中…</span>
              <span v-else class="rc-sample-count">{{ samples.length }} 条</span>
            </div>
            <SegmentedControl
              v-model="sampleMode"
              label="样例策略"
              :options="sampleModes"
              block
            />
            <!-- 样例多了也不把纸拉长：收进下拉，一行只显示钉住的那条。 -->
            <label v-if="sampleMode === 'fixed' && samples.length" class="rc-field is-flat rc-sample-pick">
              <select
                class="sh-field"
                :value="char.voice_sample_file"
                aria-label="用哪一条样例"
                @change="onSampleChange"
              >
                <option v-for="item in samples" :key="item.file" :value="item.file">
                  {{ sampleName(item) }}<template v-if="sampleMeta(item)"> · {{ sampleMeta(item) }}</template>
                </option>
              </select>
            </label>
            <p
              v-else-if="sampleMode === 'fixed' && !state.voiceSamplesBusy"
              class="rc-note"
            >
              这个音色没有样例可选：合成时会退回主样例。
            </p>
          </template>
        </section>

        <section class="rc-sheet-sec">
          <div class="rc-sec-head">
            <h3>立绘</h3>
            <button
              v-if="portraitOf(char)"
              type="button"
              class="rc-mini-btn"
              title="回到默认站位与大小"
              @click="resetPortraitTransform"
            >
              <RotateCcw :size="12" :stroke-width="1.8" aria-hidden="true" />
              复位
            </button>
          </div>
          <div class="rc-art-grid">
            <button
              type="button"
              class="rc-art is-none"
              :class="{ 'is-active': !portraitOf(char) }"
              :aria-pressed="!portraitOf(char)"
              title="不站人，只留房间"
              @click="setPortrait('')"
            >
              不站人
            </button>
            <button
              v-for="item in PORTRAITS"
              :key="item.key"
              type="button"
              class="rc-art"
              :class="{ 'is-active': char.portrait === `builtin:${item.key}` }"
              :aria-pressed="char.portrait === `builtin:${item.key}`"
              :title="`${item.label}（会顺手换上配好的房间）`"
              @click="setPortrait(item.key)"
            >
              <img :src="item.image" :alt="item.label" loading="lazy" />
              <span>{{ item.label }}</span>
            </button>
          </div>
          <p class="rc-note">
            画面上直接拖动立绘换位置，滚轮改大小；位置与大小跟着这个角色保存。
          </p>
        </section>

        <section class="rc-sheet-sec">
          <div class="rc-sec-head">
            <h3>背景</h3>
            <label
              class="sh-btn is-ghost is-sm rc-upload"
              :class="{ 'is-busy': state.backgroundBusy }"
              :title="hasCustomBackground ? '换一张自己的图' : '用自己的图替换这间房'"
            >
              <ImageUp :size="13" :stroke-width="1.8" />
              {{ state.backgroundBusy ? '上传中…' : '自定义背景' }}
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp"
                :disabled="state.backgroundBusy"
                @change="onBackgroundFile"
              />
            </label>
          </div>
          <div class="rc-bg-picks">
            <button
              v-for="item in BACKGROUNDS"
              :key="item.key"
              type="button"
              class="rc-bg-pick"
              :class="{ 'is-active': backgroundKey === item.key }"
              :style="{ backgroundImage: `url(${item.image})` }"
              :aria-pressed="backgroundKey === item.key"
              :title="item.label"
              @click="setBackground(`builtin:${item.key}`)"
            >
              <span>{{ item.label }}</span>
            </button>
          </div>
          <p v-if="hasCustomBackground" class="rc-note">现在用的是你上传的那张</p>
        </section>
      </div>

      <footer class="rc-sheet-foot">
        <span class="rc-save"><b />{{ state.saving ? '保存中…' : '已保存' }}</span>
        <button
          type="button"
          class="rc-sheet-del"
          :disabled="characters.length <= 1 || Boolean(state.busy)"
          :title="
            characters.length <= 1
              ? '至少留一个角色'
              : state.busy
                ? '等这一轮对话结束再删'
                : '删除角色与它的全部对话'
          "
          @click="onDeleteCharacter"
        >
          <Trash2 :size="13" :stroke-width="1.8" />
          删除角色
        </button>
      </footer>
    </aside>
  </Transition>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'
import { ImageUp, Loader2, Play, RotateCcw, Sparkles, Square, Trash2, X } from 'lucide-vue-next'
import SegmentedControl from '../../../components/ui/SegmentedControl.vue'
import VoicePicker from '../../../components/VoicePicker.vue'
import { actions as hostActions, say, store as hostStore } from '../../../store'
import {
  assignVoiceToActive,
  BACKGROUNDS,
  backgroundOf,
  engineChoices,
  engineLabel,
  generatePersona,
  isLocalVoice,
  loadVoiceSamples,
  patchActive,
  PORTRAITS,
  portraitOf,
  removeCharacter,
  resetPortraitTransform,
  resolveAutoEngine,
  resolveEngine,
  setBackground,
  setPortrait,
  state,
  uploadBackground,
  voiceLabel,
} from '../store'
import type { Character, EngineChoice, VoiceItem, VoiceSample } from '../types'

const props = defineProps<{
  char: Character | null
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const characters = computed(() => (state.data?.characters || []) as Character[])
const voices = computed(() => (hostStore.allVoices || []) as VoiceItem[])

const nameModel = computed({
  get: () => props.char?.name ?? '',
  set: (value: string) => patchActive({ name: value }),
})

const introModel = computed({
  get: () => props.char?.intro ?? '',
  set: (value: string) => patchActive({ intro: value }),
})

const personaModel = computed({
  get: () => props.char?.persona ?? '',
  set: (value: string) => patchActive({ persona: value }),
})

const hasCustomBackground = computed(() => String(props.char?.background || '').startsWith('custom:'))
/** 当前选中的是哪张内置图：用了自己上传的图时两张都不亮。 */
const backgroundKey = computed(() =>
  hasCustomBackground.value ? '' : backgroundOf(props.char).key
)

const voiceInitial = computed(() => (props.char?.voice_name || '声').slice(0, 1))

const avatarStyle = computed(() => {
  const cover = props.char?.voice_cover || ''
  if (cover) {
    return {
      backgroundImage: `url("${cover}")`,
      backgroundSize: 'cover',
      backgroundPosition: 'center',
    }
  }
  return {}
})

function close() {
  emit('update:open', false)
}

/** 文件名 → 样例名：去掉序号与扩展名（与音色详情、指定弹窗同一套说法）。 */
function sampleName(item: VoiceSample): string {
  return String(item?.file || '')
    .replace(/\.[^.]+$/, '')
    .replace(/^\d+[_-]?/, '')
}

/** 样例副行：情绪 / 主样例 / 时长。 */
function sampleMeta(item: VoiceSample): string {
  const bits: string[] = []
  if (item?.emotion) bits.push(item.emotion)
  if (item?.is_main) bits.push('主样例')
  if (Number(item?.duration) > 0) bits.push(`${Number(item.duration).toFixed(1)}s`)
  return bits.join(' · ')
}

/** 角色设置里引擎候选：含云端，带上"此刻有没有绿点"；自动档另按本地判据挑。 */
const engineOptions = computed(() => engineChoices(props.char) as EngineChoice[])
/** 自动档此刻落在哪台可用引擎；空 = 一台能跑的都没有。 */
const autoEngine = computed(() => resolveAutoEngine(props.char))
/** 这一句实际会发给哪台（钉住的不可用时也会回落到自动）。 */
const currentEngine = computed(() => resolveEngine(props.char))
/** 当前这条链路是不是真有绿点：下拉左边那一点就说明这件事。 */
const currentEngineReady = computed(() =>
  engineOptions.value.some((item) => item.key === currentEngine.value && item.available)
)
/** 钉住了一台已经不在候选里的引擎（停用 / 没装）：显式列出来，别让下拉空着。 */
const pinnedEngineLabel = computed(() => {
  const key = String(props.char?.voice_engine || '')
  if (!key || key === 'auto') return ''
  return engineOptions.value.some((item) => item.key === key) ? '' : engineLabel(key)
})

function onEngineChange(event: Event) {
  patchActive({ voice_engine: (event.target as HTMLSelectElement).value || 'auto' })
}

/** 本地音色才有「固定样例 / 按情绪匹配」这一层。 */
const voiceIsLocal = computed(() => isLocalVoice(props.char))
const samples = computed(() =>
  (Array.isArray(state.voiceSamples) ? state.voiceSamples : []) as VoiceSample[]
)
const sampleModes = [
  { value: 'emotion', label: '按情绪匹配' },
  { value: 'fixed', label: '固定样例' },
]
const sampleMode = computed<string | number>({
  get: () => props.char?.voice_sample_mode || 'emotion',
  set: (value) => {
    void applySampleMode(String(value))
  },
})

/**
 * 切样例策略。
 *
 * 「固定」必须**立刻钉住一条**：服务端认这个不变量（fixed 却没有文件就退回
 * emotion），要是先只改档位，保存回来后档位又被拨回去，看着就像"固定样例选不了"。
 * 所以先取样例，再挑主样例（没有就第一条）一起写进去。
 */
async function applySampleMode(value: string) {
  const target = props.char
  if (!target) return
  if (value !== 'fixed') {
    patchActive({ voice_sample_mode: 'emotion', voice_sample_file: '' })
    return
  }
  // 打开设置时已经取过这一份就用它，别为一次点击再等一趟网络。
  const cached = state.voiceSamplesFor === target.voice_id && samples.value.length
  const list = cached ? samples.value : ((await loadVoiceSamples(true)) as VoiceSample[])
  if (props.char?.id !== target.id) return
  const pinned = String(target.voice_sample_file || '')
  const pick =
    list.find((item) => item.file === pinned) ||
    list.find((item) => item.is_main) ||
    list[0] ||
    null
  if (!pick) {
    say('这个音色没有样例可选，仍然按情绪匹配。', { kind: 'warn' })
    patchActive({ voice_sample_mode: 'emotion', voice_sample_file: '' })
    return
  }
  patchActive({ voice_sample_mode: 'fixed', voice_sample_file: String(pick.file) })
}

/** 试听地址：固定样例就用钉住的那条，否则用主样例（与指定弹窗同一口径）。 */
const previewUrl = computed(() => {
  const target = props.char
  if (!target?.voice_id) return ''
  if (target.voice_sample_mode === 'fixed' && target.voice_sample_file) {
    const hit = samples.value.find((item) => item.file === target.voice_sample_file)
    if (hit?.audio_url) return hit.audio_url
  }
  return (
    samples.value.find((item) => item.is_main)?.audio_url ||
    samples.value[0]?.audio_url ||
    ''
  )
})
const voicePlaying = computed(
  () => Boolean(previewUrl.value) && hostStore.player?.url === previewUrl.value && hostStore.player.playing
)

function previewVoice() {
  if (!previewUrl.value) return
  if (hostStore.player?.url === previewUrl.value) {
    hostActions.togglePlay()
    return
  }
  const sub = props.char?.voice_sample_mode === 'fixed' ? '固定样例' : '主样例'
  hostActions.play({ url: previewUrl.value, label: props.char?.voice_name || '', sub })
}

function pickSample(item: { file: string }) {
  if (!item?.file) return
  patchActive({ voice_sample_mode: 'fixed', voice_sample_file: String(item.file) })
}

/** 固定样例的下拉：选一条就钉住它（档位同时回到 fixed）。 */
function onSampleChange(event: Event) {
  pickSample({ file: (event.target as HTMLSelectElement).value })
}

function onPersona() {
  void generatePersona(props.char)
}

/** 角色设置里的音色检索选择：支持输入关键词搜索音色库，或直接输入音色 ID。 */
const pickedVoiceId = computed({
  get: () => props.char?.voice_id || '',
  set: (id: string) => {
    void onPickVoice(id)
  },
})

async function onPickVoice(id: string) {
  const target = props.char
  if (!target) return
  const clean = String(id || '').trim()
  if (!clean) {
    clearVoice()
    return
  }
  const hit = voices.value.find((item) => item.id === clean)
  if (hit) {
    await assignVoiceToActive(hit)
    await loadVoiceSamples(true)
    return
  }
  patchActive({
    voice_id: clean,
    voice_name: clean,
    voice_engine: 'auto',
    voice_engines: [],
    voice_cover: '',
    voice_local: false,
    voice_sample_mode: 'emotion',
    voice_sample_file: '',
  })
  await loadVoiceSamples(true)
}

function clearVoice() {
  if (!props.char) return
  patchActive({
    voice_id: '',
    voice_name: '',
    voice_engine: '',
    voice_engines: [],
    voice_cover: '',
    voice_local: false,
    voice_sample_mode: 'emotion',
    voice_sample_file: '',
  })
  state.voiceSamples = []
  state.voiceSamplesFor = ''
}

function onDeleteCharacter() {
  if (!props.char) return
  if (characters.value.length <= 1 || state.busy) return
  if (!window.confirm(`确认删除「${props.char.name}」？`)) return
  removeCharacter(props.char.id)
  close()
}

function onBackgroundFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) void uploadBackground(file)
  input.value = ''
}

/** 打开角色设置时顺带确保全量音色清单就位，并重取一次样例。 */
watch(
  () => [props.open, props.char?.voice_id] as const,
  ([isOpen, id]) => {
    if (!isOpen) return
    if (!hostStore.allVoices?.length) void hostActions.loadAllVoices()
    if (id) void loadVoiceSamples(true)
  },
  { immediate: true }
)

/** 纸收起来以后，下一次从名牌打开时标题回到「角色设置」。 */
watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) state.sheetNew = false
  }
)
</script>

<style scoped>
/* ---- 角色设置（从名牌处铺开） -------------------------------------- */

.rc-scrim {
  position: absolute;
  inset: 0;
  z-index: 6;
  border: 0;
  background: color-mix(in srgb, var(--sh-media-bg) 34%, transparent);
  cursor: default;
}

.rc-sheet {
  position: absolute;
  top: 22px;
  left: 22px;
  z-index: 7;
  display: flex;
  width: min(372px, calc(100% - 44px));
  max-height: calc(100% - 44px);
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-lg);
  background: var(--sh-panel);
  box-shadow: var(--sh-shadow-2);
}

.rc-sheet-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 9px;
  padding: 14px 12px 10px 18px;
}

.rc-sheet-head h2 {
  margin: 0;
  color: var(--sh-text);
  font-size: 12.5px;
  font-weight: 600;
}

.rc-save {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  color: var(--sh-text-4);
  font-size: 11px;
}

.rc-save b {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--sh-ok);
}

.rc-save.is-busy b {
  background: var(--sh-warn);
}

.rc-sheet-close {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: var(--sh-r-xs);
  background: none;
  color: var(--sh-text-4);
  cursor: pointer;
}

.rc-sheet-close:hover {
  background: var(--sh-chip);
  color: var(--sh-text);
}

.rc-sheet-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 2px 18px 6px;
  scrollbar-width: thin;
}

.rc-field {
  display: block;
  margin-bottom: var(--sh-gap-3);
}

.rc-field.is-flat {
  margin-bottom: 0;
}

.rc-field > span {
  display: block;
  margin-bottom: 5px;
  color: var(--sh-text-3);
  font-size: 11.5px;
}

/* 字段标题行：左边是字段名，右边挂一颗小动作（人设的 AI 生成、样例条数）。 */
.rc-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 5px;
}

.rc-field-head > span {
  color: var(--sh-text-3);
  font-size: 11.5px;
}

.rc-ai {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
  height: 21px;
  padding: 0 8px;
  border: 1px solid var(--sh-line);
  border-radius: 999px;
  background: var(--sh-field);
  color: var(--sh-text-3);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
  transition: border-color var(--sh-t-fast) var(--sh-ease), color var(--sh-t-fast) var(--sh-ease);
}

.rc-ai:hover:not(:disabled) {
  border-color: var(--sh-accent-ring);
  color: var(--sh-accent);
}

.rc-ai:disabled {
  cursor: default;
  opacity: 0.55;
}

/* 试听 / 清除音色 */
.rc-voice-play,
.rc-voice-clear {
  display: grid;
  flex: none;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid var(--sh-line);
  border-radius: 50%;
  background: var(--sh-field);
  color: var(--sh-text-3);
  cursor: pointer;
  transition: border-color var(--sh-t-fast) var(--sh-ease), color var(--sh-t-fast) var(--sh-ease);
}

.rc-voice-play:hover,
.rc-voice-play.is-on {
  border-color: var(--sh-accent);
  color: var(--sh-accent);
}

.rc-voice-clear:hover {
  border-color: color-mix(in srgb, var(--sh-danger) 40%, transparent);
  color: var(--sh-danger);
}

.rc-voice-picker {
  position: relative;
  z-index: 4;
}

.rc-voice-picker :deep(.vpick-input) {
  width: 100%;
  height: 36px;
  box-sizing: border-box;
  padding: 0 32px 0 11px;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-sm);
  background: var(--sh-field);
  color: var(--sh-text);
  font: inherit;
  font-size: 12.8px;
  transition: border-color var(--sh-t) var(--sh-ease), background var(--sh-t) var(--sh-ease),
    box-shadow var(--sh-t) var(--sh-ease);
}

.rc-voice-picker :deep(.vpick-input::placeholder) {
  color: var(--sh-text-4);
}

.rc-voice-picker :deep(.vpick-input:hover) {
  border-color: color-mix(in srgb, var(--sh-accent) 34%, var(--sh-line));
}

.rc-voice-picker :deep(.vpick-input:focus) {
  outline: none;
  border-color: var(--sh-accent);
  background: var(--sh-field-focus);
  box-shadow: 0 0 0 3px var(--sh-accent-ring);
}

.rc-voice-picker :deep(.combo-caret) {
  right: 4px;
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: var(--sh-r-xs);
  color: var(--sh-text-4);
  font-size: 11px;
}

.rc-voice-picker :deep(.combo-caret:hover) {
  background: var(--sh-chip);
  color: var(--sh-text);
}

.rc-voice-picker :deep(.vpick-menu) {
  padding: 6px;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-md);
  background: var(--sh-panel);
  box-shadow: var(--sh-shadow-2);
}

.rc-voice-picker :deep(.vpick-row) {
  padding: 7px 9px;
  border-radius: var(--sh-r-2xs);
  color: var(--sh-text-2);
  font-size: 12.5px;
}

.rc-voice-picker :deep(.vpick-row:hover),
.rc-voice-picker :deep(.vpick-row.hot) {
  background: var(--sh-chip);
  color: var(--sh-text);
}

.rc-voice-picker :deep(.vpick-row.on) {
  background: var(--sh-accent-soft);
  color: var(--sh-accent);
}

.rc-voice-picker :deep(.vpick-src),
.rc-voice-picker :deep(.vpick-note) {
  color: var(--sh-text-4);
}

.rc-voice-picker :deep(.vpick-foot) {
  border-top-color: var(--sh-line-soft);
}

/* 样例：只占一行下拉，样例再多也不把这张纸拉长。 */
.rc-sample-head {
  margin-top: 10px;
}

.rc-sample-count {
  color: var(--sh-text-4);
  font-size: 10.5px;
}

.rc-sample-pick {
  margin-top: 8px;
}

.rc-intro-in {
  min-height: 46px;
  resize: vertical;
  line-height: 1.65;
}

.rc-persona-in {
  min-height: 82px;
  resize: vertical;
  line-height: 1.65;
}

.rc-sheet-sec {
  padding: 12px 0;
  border-top: 1px solid var(--sh-line-soft);
}

.rc-sheet-sec h3 {
  margin: 0 0 9px;
  color: var(--sh-text-3);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.06em;
}

.rc-voice {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: var(--sh-gap-3);
}

.rc-voice-avatar {
  display: grid;
  flex: none;
  place-items: center;
  width: 38px;
  height: 38px;
  overflow: hidden;
  border: 1px solid var(--sh-line);
  border-radius: 50%;
  background: var(--sh-accent-soft);
  color: var(--sh-accent);
  font-size: 15px;
  font-weight: 600;
}

.rc-voice-main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
}

.rc-voice-main strong {
  overflow: hidden;
  color: var(--sh-text);
  font-size: 12.5px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 分区标题行：标题在左，动作（复位 / 自定义背景）在右。 */
.rc-sec-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 9px;
}

.rc-sec-head h3 {
  margin: 0;
}

.rc-mini-btn {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--sh-line);
  border-radius: 999px;
  background: var(--sh-field);
  color: var(--sh-text-3);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
  transition: border-color var(--sh-t-fast) var(--sh-ease), color var(--sh-t-fast) var(--sh-ease);
}

.rc-mini-btn:hover {
  border-color: var(--sh-accent-ring);
  color: var(--sh-accent);
}

/* 合成引擎：只占一行——下拉左边一颗绿点表示"现在这条真有实例在跑"。 */
.rc-engine-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rc-engine-row .sh-field {
  min-width: 0;
  flex: 1;
}

.rc-engine-dot {
  width: 6px;
  height: 6px;
  flex: none;
  border-radius: 50%;
  background: var(--sh-line);
}

.rc-engine-dot.is-ok {
  background: var(--sh-ok);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--sh-ok) 20%, transparent);
}

/* 四张内置图：点一下就换，选中那张描一道强调色。 */
.rc-bg-picks {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin: 8px 0;
}

.rc-bg-pick {
  position: relative;
  height: 62px;
  overflow: hidden;
  padding: 0;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-sm);
  background-color: var(--sh-media-bg);
  background-position: center;
  background-size: cover;
  color: var(--sh-media-text);
  cursor: pointer;
  transition: border-color var(--sh-t) var(--sh-ease), box-shadow var(--sh-t) var(--sh-ease);
}

.rc-bg-pick span {
  position: absolute;
  inset: auto 0 0;
  padding: 14px 8px 5px;
  background: linear-gradient(180deg, transparent, color-mix(in srgb, var(--sh-media-bg) 68%, transparent));
  font-size: 11px;
  text-align: left;
}

.rc-bg-pick:hover {
  border-color: var(--sh-accent-ring);
}

.rc-bg-pick.is-active {
  border-color: var(--sh-accent);
  box-shadow: inset 0 0 0 1px var(--sh-accent);
}

/* 立绘：十一张加「不站人」按宽度自动分行，宽的时候一行六个、两行收工。
   窄档不写死列数——格子最小 72px，排不下就换行，别把名字挤成一条缝。 */
.rc-art-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(72px, 1fr));
  gap: 6px;
  margin-bottom: 8px;
}

.rc-art {
  position: relative;
  height: 76px;
  overflow: hidden;
  padding: 0;
  border: 1px solid var(--sh-line);
  border-radius: var(--sh-r-sm);
  background: color-mix(in srgb, var(--sh-media-bg) 90%, var(--sh-text) 10%);
  cursor: pointer;
  transition: border-color var(--sh-t) var(--sh-ease), box-shadow var(--sh-t) var(--sh-ease);
}

.rc-art img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: top center;
}

.rc-art span {
  position: absolute;
  inset: auto 0 0;
  padding: 12px 3px 3px;
  background: linear-gradient(180deg, transparent, color-mix(in srgb, var(--sh-media-bg) 74%, transparent));
  color: var(--sh-media-text);
  font-size: 10px;
  line-height: 1.2;
  text-align: center;
}

.rc-art:hover {
  border-color: var(--sh-accent-ring);
}

.rc-art.is-active {
  border-color: var(--sh-accent);
  box-shadow: inset 0 0 0 1px var(--sh-accent);
}

.rc-art.is-none {
  display: grid;
  place-items: center;
  padding: 0 6px;
  color: var(--sh-text-3);
  font: inherit;
  font-size: 11px;
  line-height: 1.4;
  text-align: center;
}

.rc-upload {
  position: relative;
  overflow: hidden;
  cursor: pointer;
}

.rc-upload input {
  position: absolute;
  inset: 0;
  width: 100%;
  opacity: 0;
  cursor: pointer;
}

.rc-upload:focus-within {
  outline: 2px solid var(--sh-accent-ring);
  outline-offset: 2px;
}

.rc-upload.is-busy {
  cursor: progress;
  opacity: 0.7;
}

.rc-note {
  margin: 6px 0 0;
  color: var(--sh-text-4);
  font-size: 11.5px;
  line-height: 1.55;
}

.rc-note.is-warn {
  color: var(--sh-warn);
}

.rc-sheet-foot {
  display: flex;
  flex: none;
  align-items: center;
  gap: 10px;
  padding: 10px 14px 12px 18px;
  border-top: 1px solid var(--sh-line-soft);
}

.rc-sheet-del {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 26px;
  margin-left: auto;
  padding: 0 9px;
  border: 1px solid transparent;
  border-radius: var(--sh-r-xs);
  background: none;
  color: var(--sh-text-3);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}

.rc-sheet-del:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--sh-danger) 36%, transparent);
  background: var(--sh-danger-soft);
  color: var(--sh-danger);
}

.rc-sheet-del:disabled {
  cursor: default;
  opacity: 0.45;
}

.rc-sheet-enter-active,
.rc-sheet-leave-active {
  transition: opacity 0.18s var(--sh-ease), transform 0.22s var(--sh-ease);
}

.rc-sheet-enter-from,
.rc-sheet-leave-to {
  opacity: 0;
  transform: translateY(8px) scale(0.99);
}

.rc-spin {
  animation: rc-spin 0.9s linear infinite;
}

@keyframes rc-spin {
  to {
    transform: rotate(360deg);
  }
}

@container room (max-width: 640px) {
  .rc-sheet {
    top: 10px;
    left: 10px;
    width: calc(100% - 20px);
    max-height: calc(100% - 20px);
  }
}

@media (max-width: 760px) {
  .rc-sheet {
    top: 8px;
    left: 8px;
    width: calc(100% - 16px);
    max-height: calc(100% - 16px);
  }
}
</style>
