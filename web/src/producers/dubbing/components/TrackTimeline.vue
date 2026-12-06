<template>
  <div ref="rootEl" class="tl" tabindex="0">
    <!-- 剪映 / NLE 三段式单行顶栏：左编辑 · 中上下文摘要 · 右缩放 -->
    <div class="tl-bar" role="toolbar" aria-label="时间轴工具栏">
      <div class="tl-edit-tools">
        <button
          type="button"
          class="sh-btn is-sm is-ghost"
          :disabled="!undoInfo.count || busy"
          :title="undoInfo.count ? `撤销：${undoInfo.label}（Ctrl+Z）` : '没有可撤销的操作'"
          aria-label="撤销"
          @click="onUndo"
        >
          <Undo2 :size="12" :stroke-width="1.8" />
          撤销
        </button>

        <span class="tl-sep" aria-hidden="true"></span>

        <div class="tl-group" role="group" aria-label="剪辑操作">
          <button
            type="button"
            class="sh-btn is-sm is-ghost"
            :disabled="!canSplit || busy"
            :title="splitTitle"
            aria-label="分割"
            @click="onSplit"
          >
            <Scissors :size="12" :stroke-width="1.8" />
            分割
          </button>
          <button
            type="button"
            class="sh-btn is-sm is-ghost"
            :disabled="!canMerge || busy"
            :title="mergeTitle"
            aria-label="合并"
            @click="onMerge"
          >
            <Merge :size="12" :stroke-width="1.8" />
            合并
          </button>
          <button
            type="button"
            class="sh-btn is-sm is-ghost is-danger"
            :disabled="!canDelete || busy"
            :title="deleteTitle"
            aria-label="删除"
            @click="onDelete"
          >
            <Trash2 :size="12" :stroke-width="1.8" />
            删除
          </button>
        </div>

        <span class="tl-sep" aria-hidden="true"></span>

        <div class="tl-group" role="group" aria-label="标记裁剪区间">
          <button
            type="button"
            class="sh-btn is-sm is-ghost"
            :class="{ 'is-marked': state.cutInMs !== null }"
            :disabled="!durationMs || busy"
            title="在当前播放头标记入点（I）"
            aria-label="标记入点"
            @click="onSetIn"
          >
            <ArrowRightFromLine :size="12" :stroke-width="1.8" />
            入点
          </button>
          <button
            type="button"
            class="sh-btn is-sm is-ghost"
            :class="{ 'is-marked': state.cutOutMs !== null }"
            :disabled="!durationMs || busy"
            title="在当前播放头标记出点（O）"
            aria-label="标记出点"
            @click="onSetOut"
          >
            <ArrowLeftFromLine :size="12" :stroke-width="1.8" />
            出点
          </button>
        </div>

        <div v-if="hasInOut" class="tl-inout" title="已标记区间">
          <span>{{ state.cutInMs !== null ? tc(state.cutInMs) : '--:--.-' }}–{{ state.cutOutMs !== null ? tc(state.cutOutMs) : '--:--.-' }}</span>
          <button
            type="button"
            class="tl-inout-apply"
            :disabled="!canApplyCut || busy"
            :title="applyCutTitle"
            aria-label="删去选中区间"
            @click="onApplyCut"
          >
            删去
          </button>
          <button
            type="button"
            class="tl-inout-clear"
            title="清除入出点"
            aria-label="清除入出点"
            @click="clearInOut"
          >
            <X :size="12" :stroke-width="1.8" />
          </button>
        </div>

        <button
          v-if="cuts.length"
          ref="cutsBtnEl"
          type="button"
          class="sh-btn is-sm is-soft tl-cuts-pill"
          :aria-expanded="cutsPopoverOpen"
          title="查看或还原已裁剪区间"
          @click="cutsPopoverOpen = !cutsPopoverOpen"
        >
          已裁 {{ cuts.length }} 处 · 净 {{ tcShort(keptDurationMs) }}
        </button>
      </div>

      <div class="tl-status">
        <span v-if="liveDragSummary" class="tl-drag-tip">{{ liveDragSummary }}</span>
        <div v-else-if="selectedCue" class="tl-sel">
          <span class="tl-sel-idx">#{{ selectedCue.ordinal }}</span>
          <span class="tl-sel-role">{{ roleName(selectedCue) }}</span>
          <span class="tl-sel-mode" :class="`is-${selectedBadge.tone}`">{{ selectedBadge.text }}</span>
          <span class="tl-sel-tc">
            {{ tc(selectedCue.start_ms) }}–{{ tc(selectedCue.end_ms) }}
          </span>
          <span class="tl-sel-text" :title="selectedCue.text">{{ selectedCue.text || '（无文本）' }}</span>
        </div>
        <div v-else-if="selectedMainSeg" class="tl-sel">
          <span class="tl-sel-role">{{ mainTrackName }}</span>
          <span class="tl-sel-tc">
            {{ tc(selectedMainSeg.start_ms) }}–{{ tc(selectedMainSeg.end_ms) }}
          </span>
          <span class="tl-sel-text">按 Delete 删去这段，或按 Ctrl+B 在播放头切开</span>
        </div>
        <span v-else class="tl-empty-tip">
          Space 播放 · 拖动边缘修剪 · Ctrl+B 分割 · 拖拽或按 I/O 删片
        </span>
      </div>

      <div class="tl-group tl-zoom" role="group" aria-label="时间轴缩放">
        <button
          type="button"
          class="sh-btn is-sm is-ghost is-icon"
          :disabled="zoom <= 1"
          title="缩小时间轴（Ctrl+滚轮）"
          aria-label="缩小时间轴"
          @click="stepZoom(-1)"
        >
          <ZoomOut :size="12" :stroke-width="1.8" />
        </button>
        <input
          type="range"
          class="tl-zoom-slider"
          min="1"
          max="16"
          step="0.25"
          :value="zoom"
          aria-label="时间轴缩放比例"
          title="拖动缩放时间轴（Ctrl+滚轮）"
          @input="onZoomSlider"
        />
        <button
          type="button"
          class="sh-btn is-sm is-ghost is-icon"
          :disabled="zoom >= 16"
          title="放大时间轴（Ctrl+滚轮）"
          aria-label="放大时间轴"
          @click="stepZoom(1)"
        >
          <ZoomIn :size="12" :stroke-width="1.8" />
        </button>
        <button
          type="button"
          class="sh-btn is-sm is-ghost tl-zoom-fit"
          :disabled="zoom <= 1 && scrollLeft <= 0"
          title="适配全片到当前视口（100%）"
          aria-label="适配全片"
          @click="fitZoom"
        >
          <Scan :size="12" :stroke-width="1.8" />
          {{ Math.round(zoom * 100) }}%
        </button>
      </div>
    </div>

    <div class="tl-body">
      <div class="tl-grid">
        <div class="tl-heads" aria-label="轨道头">
          <div class="tl-corner"></div>
          <div class="tl-heads-list">
            <div v-if="isVideo" class="tl-head is-v1" :class="{ 'is-active': activeLane === 'v1' }">
              <span class="tl-head-code">V1</span>
              <span class="tl-head-name">视频</span>
            </div>
            <div class="tl-head is-t1" :class="{ 'is-active': activeLane === 't1' }">
              <span class="tl-head-code">T1</span>
              <span class="tl-head-name">字幕</span>
            </div>
            <div class="tl-head is-a1" :class="{ 'is-active': activeLane === 'a1' }">
              <span class="tl-head-code">A1</span>
              <span class="tl-head-name">配音</span>
              <button
                type="button"
                class="tl-mute"
                :class="{ 'is-muted': dubMuted }"
                :disabled="busy"
                :aria-pressed="dubMuted"
                :title="dubMuted ? '取消静音 A1 配音' : '静音 A1 配音'"
                :aria-label="dubMuted ? '取消静音 A1 配音' : '静音 A1 配音'"
                @click="toggleMute('dub_gain', dubMuted)"
              >
                M
              </button>
            </div>
            <div class="tl-head is-a2" :class="{ 'is-active': activeLane === 'a2' }">
              <span class="tl-head-code">A2</span>
              <span class="tl-head-name">原声</span>
              <button
                type="button"
                class="tl-mute"
                :class="{ 'is-muted': originalMuted }"
                :disabled="busy"
                :aria-pressed="originalMuted"
                :title="originalMuted ? '取消静音 A2 原声' : '静音 A2 原声'"
                :aria-label="originalMuted ? '取消静音 A2 原声' : '静音 A2 原声'"
                @click="toggleMute('original_gain', originalMuted)"
              >
                M
              </button>
            </div>
            <div class="tl-head is-a3">
              <span class="tl-head-code">A3</span>
              <span class="tl-head-name">伴奏</span>
              <button
                type="button"
                class="tl-mute"
                :class="{ 'is-muted': accompanimentMuted }"
                :disabled="busy"
                :aria-pressed="accompanimentMuted"
                :title="accompanimentMuted ? '取消静音 A3 伴奏' : '静音 A3 伴奏'"
                :aria-label="accompanimentMuted ? '取消静音 A3 伴奏' : '静音 A3 伴奏'"
                @click="toggleMute('accompaniment_gain', accompanimentMuted)"
              >
                M
              </button>
            </div>
          </div>
        </div>

        <div
          ref="scrollEl"
          class="tl-scroll"
          @scroll="onScroll"
          @wheel="onWheel"
        >
          <div class="tl-content" :style="{ width: `${trackWidthPx}px` }">
            <div
              class="tl-ruler"
              @pointerdown="onScrubStart"
              @pointermove="onScrubMove"
              @pointerup="onScrubEnd"
              @pointercancel="onScrubEnd"
              @lostpointercapture="onScrubEnd"
            >
              <span
                v-for="tick in minorTicks"
                :key="`m-${tick.at}`"
                class="tl-tick-minor"
                :style="{ left: `${tick.px}px` }"
              ></span>
              <span
                v-for="tick in majorTicks"
                :key="`M-${tick.at}`"
                class="tl-tick"
                :style="{ left: `${tick.px}px` }"
              >
                <i></i>
                <b>{{ tick.label }}</b>
              </span>

              <span
                v-if="state.cutInMs !== null"
                class="tl-marker is-in"
                :style="{ left: `${msToPx(state.cutInMs)}px` }"
                title="裁剪入点（I）"
              >I</span>
              <span
                v-if="state.cutOutMs !== null"
                class="tl-marker is-out"
                :style="{ left: `${msToPx(state.cutOutMs)}px` }"
                title="裁剪出点（O）"
              >O</span>
            </div>

            <div class="tl-lanes">
              <!-- V1 视频主轨（视频项目可切分、框选删片、拖首尾修剪） -->
              <div
                v-if="isVideo"
                class="tl-track is-v1 is-main-track"
                @pointerdown="onMainTrackPointerDown($event, 'v1')"
                @pointermove="onMainTrackPointerMove"
                @pointerup="onMainTrackPointerUp"
                @pointercancel="onMainTrackPointerCancel"
              >
                <template v-if="sourceOk">
                  <div
                    v-for="seg in renderedMainSegments"
                    :key="`v1-seg-${seg.start_ms}-${seg.end_ms}`"
                    class="tl-clip is-video is-segment"
                    :class="{ 'is-selected': isMainSegSelected(seg) }"
                    :style="{ left: `${seg.left}px`, width: `${seg.width}px` }"
                  >
                    <span v-if="seg.width >= 38" class="tl-note">{{ videoLabel }}</span>
                  </div>

                  <!-- 片头 / 片尾拖拽修剪手柄 -->
                  <div
                    v-if="durationMs"
                    class="tl-trim-handle is-left"
                    :style="{ left: `${msToPx(effectiveHeadMs)}px` }"
                    title="向右拖动裁掉片头"
                    role="slider"
                    aria-label="裁掉片头手柄"
                    @pointerdown.stop="onMainEdgeDown($event, 'head')"
                    @pointermove.stop="onMainEdgeMove"
                    @pointerup.stop="onMainEdgeUp"
                    @pointercancel.stop="onMainEdgeCancel"
                  ></div>
                  <div
                    v-if="durationMs"
                    class="tl-trim-handle is-right"
                    :style="{ left: `${msToPx(effectiveTailMs)}px` }"
                    title="向左拖动裁掉片尾"
                    role="slider"
                    aria-label="裁掉片尾手柄"
                    @pointerdown.stop="onMainEdgeDown($event, 'tail')"
                    @pointermove.stop="onMainEdgeMove"
                    @pointerup.stop="onMainEdgeUp"
                    @pointercancel.stop="onMainEdgeCancel"
                  ></div>
                </template>
                <span v-else class="tl-note is-empty">源文件缺失</span>

                <button
                  v-for="(cut, idx) in renderedCuts"
                  :key="`v1-cut-${cut.start_ms}-${cut.end_ms}`"
                  type="button"
                  class="tl-cut"
                  :style="{ left: `${cut.left}px`, width: `${cut.width}px` }"
                  :title="`已裁去 ${tc(cut.start_ms)}–${tc(cut.end_ms)} · 点击恢复`"
                  :aria-label="`恢复裁剪区间 ${tc(cut.start_ms)} 至 ${tc(cut.end_ms)}`"
                  @pointerdown.stop
                  @click.stop="onRestoreCut(idx)"
                >
                  <span v-if="cut.width >= 44" class="tl-cut-label">已裁去</span>
                </button>

                <div
                  v-if="pendingRange"
                  class="tl-pending-cut"
                  :style="{ left: `${pendingRange.left}px`, width: `${pendingRange.width}px` }"
                  aria-hidden="true"
                ></div>
              </div>

              <!-- T1 字幕轨（支持边缘拖拽修剪 + 右键菜单） -->
              <div
                class="tl-track is-t1"
                :style="{ cursor: cueCursorFor('t1') }"
                @pointerdown="onCueTrackPointerDown($event, 't1')"
                @pointermove="onCueTrackPointerMove($event, 't1')"
                @pointerup="onCueTrackPointerUp"
                @pointercancel="onCueTrackPointerCancel"
                @pointerleave="onCueTrackLeave('t1')"
                @contextmenu.prevent="onCueContextMenu($event, 't1')"
              >
                <canvas
                  ref="t1CanvasEl"
                  class="tl-canvas"
                  :style="{ width: `${viewportW}px` }"
                ></canvas>
                <span v-if="!cues.length" class="tl-note is-empty">未转录</span>
              </div>

              <!-- A1 配音轨（支持边缘拖拽修剪 + 右键菜单） -->
              <div
                class="tl-track is-a1"
                :style="{ cursor: cueCursorFor('a1') }"
                @pointerdown="onCueTrackPointerDown($event, 'a1')"
                @pointermove="onCueTrackPointerMove($event, 'a1')"
                @pointerup="onCueTrackPointerUp"
                @pointercancel="onCueTrackPointerCancel"
                @pointerleave="onCueTrackLeave('a1')"
                @contextmenu.prevent="onCueContextMenu($event, 'a1')"
              >
                <canvas
                  ref="a1CanvasEl"
                  class="tl-canvas"
                  :style="{ width: `${viewportW}px` }"
                ></canvas>
                <span v-if="!dubCues.length" class="tl-note is-empty">暂无配音段</span>
              </div>

              <!-- A2 原声轨（纯音频项目作为主素材轨，拥有与 V1 一致的切分、拖选与首尾修剪） -->
              <div
                class="tl-track is-a2"
                :class="{ 'is-main-track': !isVideo }"
                @pointerdown="isVideo ? onTrackSeek($event, 'a2') : onMainTrackPointerDown($event, 'a2')"
                @pointermove="!isVideo && onMainTrackPointerMove($event)"
                @pointerup="!isVideo && onMainTrackPointerUp($event)"
                @pointercancel="!isVideo && onMainTrackPointerCancel()"
              >
                <template v-if="originalUrl">
                  <template v-if="!isVideo">
                    <div
                      v-for="seg in renderedMainSegments"
                      :key="`a2-seg-${seg.start_ms}-${seg.end_ms}`"
                      class="tl-clip is-orig is-segment"
                      :class="{ mute: originalMuted, 'is-selected': isMainSegSelected(seg) }"
                      :style="{ left: `${seg.left}px`, width: `${seg.width}px` }"
                    >
                      <span v-if="seg.width >= 38" class="tl-note">
                        {{ originalMuted ? '静音' : a2ClipLabel }}
                      </span>
                    </div>

                    <div
                      v-if="durationMs"
                      class="tl-trim-handle is-left"
                      :style="{ left: `${msToPx(effectiveHeadMs)}px` }"
                      title="向右拖动裁掉开头"
                      role="slider"
                      aria-label="裁掉开头手柄"
                      @pointerdown.stop="onMainEdgeDown($event, 'head')"
                      @pointermove.stop="onMainEdgeMove"
                      @pointerup.stop="onMainEdgeUp"
                      @pointercancel.stop="onMainEdgeCancel"
                    ></div>
                    <div
                      v-if="durationMs"
                      class="tl-trim-handle is-right"
                      :style="{ left: `${msToPx(effectiveTailMs)}px` }"
                      title="向左拖动裁掉结尾"
                      role="slider"
                      aria-label="裁掉结尾手柄"
                      @pointerdown.stop="onMainEdgeDown($event, 'tail')"
                      @pointermove.stop="onMainEdgeMove"
                      @pointerup.stop="onMainEdgeUp"
                      @pointercancel.stop="onMainEdgeCancel"
                    ></div>
                  </template>
                  <div v-else class="tl-clip is-orig" :class="{ mute: originalMuted }">
                    <span class="tl-note">{{ originalMuted ? '静音' : a2ClipLabel }}</span>
                  </div>
                </template>
                <canvas
                  v-if="originalUrl"
                  ref="a2CanvasEl"
                  class="tl-canvas is-pass"
                  :style="{ width: `${viewportW}px` }"
                ></canvas>
                <span v-else class="tl-note is-empty">未抽音轨</span>

                <template v-if="!isVideo">
                  <button
                    v-for="(cut, idx) in renderedCuts"
                    :key="`a2-cut-${cut.start_ms}-${cut.end_ms}`"
                    type="button"
                    class="tl-cut"
                    :style="{ left: `${cut.left}px`, width: `${cut.width}px` }"
                    :title="`已裁去 ${tc(cut.start_ms)}–${tc(cut.end_ms)} · 点击恢复`"
                    :aria-label="`恢复裁剪区间 ${tc(cut.start_ms)} 至 ${tc(cut.end_ms)}`"
                    @pointerdown.stop
                    @click.stop="onRestoreCut(idx)"
                  >
                    <span v-if="cut.width >= 44" class="tl-cut-label">已裁去</span>
                  </button>

                  <div
                    v-if="pendingRange"
                    class="tl-pending-cut"
                    :style="{ left: `${pendingRange.left}px`, width: `${pendingRange.width}px` }"
                    aria-hidden="true"
                  ></div>
                </template>
              </div>

              <!-- A3 伴奏轨 -->
              <div class="tl-track is-a3" @pointerdown="onTrackSeek($event, 'a3')">
                <div v-if="stemReady" class="tl-clip is-bed" :class="{ mute: accompanimentMuted }">
                  <span class="tl-note">{{ accompanimentMuted ? '静音' : '伴奏全程' }}</span>
                </div>
              </div>

              <!-- 全局裁剪与选区纵向引导带 -->
              <div class="tl-lane-guides" aria-hidden="true">
                <span
                  v-for="cut in renderedCuts"
                  :key="`guide-${cut.start_ms}-${cut.end_ms}`"
                  class="tl-cut-guide"
                  :style="{ left: `${cut.left}px`, width: `${cut.width}px` }"
                ></span>
                <span
                  v-if="pendingRange"
                  class="tl-pending-guide"
                  :style="{ left: `${pendingRange.left}px`, width: `${pendingRange.width}px` }"
                ></span>
                <span
                  v-if="mainEdgePreview"
                  class="tl-pending-guide"
                  :style="{ left: `${mainEdgePreview.left}px`, width: `${mainEdgePreview.width}px` }"
                ></span>
              </div>
            </div>

            <div
              class="tl-playhead"
              :style="{ transform: `translateX(${playheadPx}px)` }"
            >
              <div
                class="tl-playhead-head"
                role="slider"
                tabindex="-1"
                aria-label="播放头位置"
                :aria-valuemin="0"
                :aria-valuemax="Math.round(durationSec)"
                :aria-valuenow="Math.round(state.playTime)"
                title="拖动播放头"
                @pointerdown="onScrubStart"
                @pointermove="onScrubMove"
                @pointerup="onScrubEnd"
                @pointercancel="onScrubEnd"
                @lostpointercapture="onScrubEnd"
              ></div>
              <div class="tl-playhead-line" aria-hidden="true"></div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 已裁剪区间管理弹层（点击「已裁 N 处」展开，不占主工具栏空间） -->
    <Popover
      :open="cutsPopoverOpen && cuts.length > 0"
      :anchor="cutsBtnEl || undefined"
      :width="300"
      label="已裁剪区间"
      @close="cutsPopoverOpen = false"
    >
      <div class="cuts-pop">
        <div class="cuts-pop-head">
          <span>已裁去 {{ cuts.length }} 处 · 净时长 {{ tcShort(keptDurationMs) }}</span>
          <button
            type="button"
            class="sh-btn is-sm is-ghost is-danger"
            :disabled="busy"
            @click="onClearCuts"
          >
            <RotateCcw :size="12" :stroke-width="1.8" />
            全部还原
          </button>
        </div>
        <ul class="cuts-pop-list">
          <li v-for="(cut, idx) in cuts" :key="`pop-${cut.start_ms}-${cut.end_ms}`" class="cuts-pop-row">
            <button
              type="button"
              class="cuts-pop-jump"
              title="跳转到该裁剪点"
              @click="jumpToMs(cut.start_ms)"
            >
              <span class="cuts-pop-idx">#{{ idx + 1 }}</span>
              <span class="cuts-pop-tc">{{ tc(cut.start_ms) }}–{{ tc(cut.end_ms) }}</span>
              <span class="cuts-pop-dur">−{{ ((cut.end_ms - cut.start_ms) / 1000).toFixed(1) }}s</span>
            </button>
            <button
              type="button"
              class="sh-btn is-sm is-ghost"
              :disabled="busy"
              title="恢复这段内容"
              @click="onRestoreCut(idx)"
            >
              恢复
            </button>
          </li>
        </ul>
      </div>
    </Popover>
  </div>
</template>

<script setup lang="ts">
// 剪映 / NLE 逻辑多轨时间轴：
// - 三段式单行工具栏：撤销 | 分割 合并 删除 | 入点 出点 (+上下文删片/已裁汇总) | 摘要 | 缩放。
// - V1（视频）或 A2（纯音频）作为主素材轨，支持：首尾拖拽修剪、播放头切开 + 选中删去、横向拖选区间删去。
// - T1 / A1 段落轨支持：悬停边缘高亮、直接拖动左右边修剪时间码（带吸附）、右键复用段落菜单。
// - Canvas 主题色缓存 + rAF 合批重绘，长片高倍率缩放保持 60fps。
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  ArrowLeftFromLine,
  ArrowRightFromLine,
  Merge,
  RotateCcw,
  Scan,
  Scissors,
  Trash2,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-vue-next'
import Popover from '../../../components/ui/Popover.vue'
import { openObjectMenu } from '../../../composables/contextMenu'
import { avatarColor } from '../../../composables/avatarColor'
import { mediaUrl } from '../api'
import {
  addCut,
  auditionCue,
  clearCuts,
  cueEffectiveStatus,
  cues,
  cuts,
  mergeCue,
  normalizeCuts,
  patchCue,
  project,
  removeCue,
  removeCutAt,
  roleName,
  roleOf,
  roles,
  saveCuts,
  saveTrackGain,
  splitCueAtPlayhead,
  state,
  synthOne,
  undoInfo,
  undoLast,
  working,
} from '../store'
import type { DubbingCue, DubbingCut } from '../types'

interface TickMark {
  at: number
  px: number
  label: string
}

interface MainSegment {
  start_ms: number
  end_ms: number
}

interface CueDragState {
  cue: DubbingCue
  lane: 't1' | 'a1'
  edge: 'start' | 'end'
  origStart: number
  origEnd: number
  minMs: number
  maxMs: number
  currentMs: number
  pointerId: number
  target: HTMLElement
}

interface MainEdgeDragState {
  edge: 'head' | 'tail'
  origMs: number
  currentMs: number
  pointerId: number
  target: HTMLElement
}

interface MainRangeDragState {
  lane: 'v1' | 'a2'
  anchorMs: number
  currentMs: number
  startClientX: number
  moved: boolean
  pointerId: number
  target: HTMLElement
}

const ZOOM_STEPS = [1, 1.5, 2, 3, 4, 6, 8, 12, 16]
const TICK_STEPS = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600]
const EDGE_HIT_PX = 7
const MIN_CUE_MS = 100
const SNAP_PX = 6

const emit = defineEmits<{
  (event: 'seek', seconds: number): void
  (event: 'select', cue: DubbingCue | null): void
}>()

const rootEl = ref<HTMLElement | null>(null)
const scrollEl = ref<HTMLElement | null>(null)
const cutsBtnEl = ref<HTMLElement | null>(null)
const t1CanvasEl = ref<HTMLCanvasElement | null>(null)
const a1CanvasEl = ref<HTMLCanvasElement | null>(null)
const a2CanvasEl = ref<HTMLCanvasElement | null>(null)

const viewportW = ref(0)
const scrollLeft = ref(0)
const isScrubbing = ref(false)
const cutsPopoverOpen = ref(false)
const activeLane = ref<'v1' | 't1' | 'a1' | 'a2' | 'a3'>('t1')

/** 主素材轨（视频为 V1，纯音频为 A2）的本地切分点（毫秒）与当前选中的保留片段。 */
const mainSplits = ref<number[]>([])
const selectedMainSeg = ref<MainSegment | null>(null)

/** 段落悬停与边缘拖拽态 */
const hoveredCue = reactive<{ lane: 't1' | 'a1' | ''; id: string; edge: 'start' | 'end' | '' }>({
  lane: '',
  id: '',
  edge: '',
})
const cueDrag = ref<CueDragState | null>(null)
const mainEdgeDrag = ref<MainEdgeDragState | null>(null)
let mainRangeDrag: MainRangeDragState | null = null

let scrubTarget: HTMLElement | null = null
let scrubPointerId: number | null = null
let lastScrubEmitted = -1
let drawRaf = 0

/** 缓存主题色：避免每次滚动重绘重复触发 getComputedStyle。 */
const themeColors = {
  accent: '',
  danger: '',
  warn: '',
  text2: '',
  text4: '',
  mask: '',
  maskStrong: '',
  mono: 'monospace',
}

function refreshThemeColors() {
  const el = rootEl.value || document.documentElement
  if (!el) return
  const s = getComputedStyle(el)
  themeColors.accent = s.getPropertyValue('--sh-accent').trim() || s.color
  themeColors.danger = s.getPropertyValue('--sh-danger').trim() || s.color
  themeColors.warn = s.getPropertyValue('--sh-warn').trim() || s.color
  themeColors.text2 = s.getPropertyValue('--sh-text-2').trim() || s.color
  themeColors.text4 = s.getPropertyValue('--sh-text-4').trim() || s.color
  themeColors.mask = s.getPropertyValue('--sh-mask').trim() || s.color
  themeColors.maskStrong = s.getPropertyValue('--sh-mask-strong').trim() || s.color
  themeColors.mono = s.getPropertyValue('--sh-mono').trim() || 'monospace'
}

const isVideo = computed(() => project.value?.kind === 'video')
const mainLane = computed<'v1' | 'a2'>(() => (isVideo.value ? 'v1' : 'a2'))
const mainTrackName = computed(() => (isVideo.value ? '视频原片' : '源音频'))
const sourceOk = computed(() => state.detail?.source_ok !== false)
const durationMs = computed(() => Math.max(0, Number(project.value?.duration_ms) || 0))
const durationSec = computed(() => durationMs.value / 1000)
const zoom = computed(() => Math.min(16, Math.max(1, Number(state.timelineZoom) || 1)))
const trackWidthPx = computed(() =>
  viewportW.value > 0 ? Math.max(viewportW.value, Math.round(viewportW.value * zoom.value)) : 0
)

const originalUrl = computed(() => (project.value ? mediaUrl(project.value.id, 'original') : ''))
const stemReady = computed(() => Boolean(state.detail?.separation?.ready))
const dubMuted = computed(() => Number(project.value?.options?.dub_gain ?? 0) <= -60)
const originalMuted = computed(() => Number(project.value?.options?.original_gain ?? 0) <= -60)
const accompanimentMuted = computed(
  () => Number(project.value?.options?.accompaniment_gain ?? 0) <= -60
)

const videoLabel = computed(() => project.value?.source_name || '视频画面')
const projectLabel = computed(() =>
  project.value?.kind === 'video' ? '视频音轨' : project.value?.source_name || '源音频'
)
const a2ClipLabel = computed(() => (stemReady.value ? '原声人声' : projectLabel.value))

const busy = computed(() => working.value)
const selectedCue = computed<DubbingCue | null>(
  () => cues.value.find((cue) => cue.id === state.selectedCue) || null
)

function isDubCue(cue: DubbingCue): boolean {
  const role = roleOf(cue)
  if (role) return role.mode === 'tts' || role.mode === 'rvc'
  return Boolean(cue.dub)
}

const dubCues = computed(() => cues.value.filter(isDubCue))

type BadgeTone = 'ready' | 'stale' | 'pending' | 'failed' | 'plain'

function cueBadge(cue: DubbingCue): { text: string; tone: BadgeTone } {
  const st = cueEffectiveStatus(cue)
  if (st === 'keep') return { text: '原声', tone: 'plain' }
  const label = roleOf(cue)?.mode === 'rvc' ? '变声' : '配音'
  if (st === 'ready') return { text: `${label} · 已生成`, tone: 'ready' }
  if (st === 'stale') return { text: `${label} · 待重配`, tone: 'stale' }
  if (st === 'failed') return { text: `${label} · 失败`, tone: 'failed' }
  if (st === 'unsaved') return { text: `${label} · 未保存`, tone: 'stale' }
  return { text: `${label} · 待生成`, tone: 'pending' }
}

const selectedBadge = computed<{ text: string; tone: BadgeTone }>(() =>
  selectedCue.value ? cueBadge(selectedCue.value) : { text: '', tone: 'plain' }
)

const playheadMs = computed(() => Math.round((Number(state.playTime) || 0) * 1000))
const playheadPx = computed(() => msToPx(playheadMs.value))

/** 计算片头、片尾已裁边界及所有保留片段（扣除 cuts 并按 mainSplits 切开）。 */
const headCutMs = computed(() => {
  const first = cuts.value[0]
  return first && first.start_ms === 0 ? first.end_ms : 0
})

const tailCutMs = computed(() => {
  const last = cuts.value[cuts.value.length - 1]
  return last && durationMs.value > 0 && last.end_ms >= durationMs.value
    ? last.start_ms
    : durationMs.value
})

const effectiveHeadMs = computed(() =>
  mainEdgeDrag.value?.edge === 'head' ? mainEdgeDrag.value.currentMs : headCutMs.value
)

const effectiveTailMs = computed(() =>
  mainEdgeDrag.value?.edge === 'tail' ? mainEdgeDrag.value.currentMs : tailCutMs.value
)

const keptDurationMs = computed(() => {
  const cutTotal = cuts.value.reduce((sum, item) => sum + (item.end_ms - item.start_ms), 0)
  return Math.max(0, durationMs.value - cutTotal)
})

const keptBaseSegments = computed<MainSegment[]>(() => {
  const total = durationMs.value
  if (!total) return []
  const list: MainSegment[] = []
  let cursor = 0
  for (const cut of cuts.value) {
    if (cut.start_ms > cursor) list.push({ start_ms: cursor, end_ms: cut.start_ms })
    cursor = Math.max(cursor, cut.end_ms)
  }
  if (cursor < total) list.push({ start_ms: cursor, end_ms: total })
  return list
})

const mainSegments = computed<MainSegment[]>(() => {
  const out: MainSegment[] = []
  const splits = [...mainSplits.value].sort((a, b) => a - b)
  for (const base of keptBaseSegments.value) {
    let cursor = base.start_ms
    for (const sp of splits) {
      if (sp > cursor + 80 && sp < base.end_ms - 80) {
        out.push({ start_ms: cursor, end_ms: sp })
        cursor = sp
      }
    }
    if (base.end_ms > cursor) out.push({ start_ms: cursor, end_ms: base.end_ms })
  }
  return out
})

const renderedMainSegments = computed(() =>
  mainSegments.value.map((seg) => {
    const left = msToPx(seg.start_ms)
    const right = msToPx(seg.end_ms)
    return { ...seg, left, width: Math.max(2, right - left) }
  })
)

function isMainSegSelected(seg: MainSegment): boolean {
  const sel = selectedMainSeg.value
  return Boolean(sel && sel.start_ms === seg.start_ms && sel.end_ms === seg.end_ms)
}

/** 播放头所在的主素材保留段 */
const mainSegAtPlayhead = computed<MainSegment | null>(() => {
  const ms = playheadMs.value
  return mainSegments.value.find((seg) => ms > seg.start_ms + 80 && ms < seg.end_ms - 80) || null
})

/** 播放头是否落在某个可分割的段落内部 */
const splittableCue = computed<DubbingCue | null>(() => {
  const ms = playheadMs.value
  if (selectedCue.value) {
    const c = selectedCue.value
    if (ms > c.start_ms + 40 && ms < c.end_ms - 40) return c
    return null
  }
  if (activeLane.value === 't1' || activeLane.value === 'a1') {
    const pool = activeLane.value === 'a1' ? dubCues.value : cues.value
    return pool.find((c) => ms > c.start_ms + 40 && ms < c.end_ms - 40) || null
  }
  return null
})

const canSplitMain = computed(
  () =>
    !selectedCue.value &&
    (activeLane.value === mainLane.value || Boolean(selectedMainSeg.value)) &&
    Boolean(mainSegAtPlayhead.value)
)

const canSplit = computed(() => Boolean(splittableCue.value) || canSplitMain.value)

const splitTitle = computed(() => {
  if (splittableCue.value) return `在播放头处分割 #${splittableCue.value.ordinal}（Ctrl+B）`
  if (canSplitMain.value) return `在播放头处切开${mainTrackName.value}（Ctrl+B）`
  if (selectedCue.value) return '将播放头移至选中段落内部即可分割（Ctrl+B）'
  return '选中段落或主素材轨，并将播放头移至内部即可分割（Ctrl+B）'
})

const selectedCueIndex = computed(() =>
  selectedCue.value ? cues.value.findIndex((c) => c.id === selectedCue.value?.id) : -1
)

const canMerge = computed(
  () => selectedCueIndex.value >= 0 && selectedCueIndex.value + 1 < cues.value.length
)

const mergeTitle = computed(() =>
  canMerge.value ? '与下一段合并（Ctrl+J）' : '选中非末尾段落即可与下一段合并（Ctrl+J）'
)

const hasInOut = computed(() => state.cutInMs !== null || state.cutOutMs !== null)

const canApplyCut = computed(() => {
  if (state.cutInMs === null || state.cutOutMs === null) return false
  return state.cutInMs < state.cutOutMs
})

const applyCutTitle = computed(() => {
  if (state.cutInMs === null || state.cutOutMs === null) return '请先标记入点（I）与出点（O）'
  if (state.cutInMs >= state.cutOutMs) return '入点必须早于出点'
  return `非破坏性删去 ${tc(state.cutInMs)}–${tc(state.cutOutMs)}`
})

const canDelete = computed(
  () => Boolean(selectedCue.value) || Boolean(selectedMainSeg.value) || canApplyCut.value
)

const deleteTitle = computed(() => {
  if (selectedCue.value) return `删除选中段落 #${selectedCue.value.ordinal}（Delete）`
  if (selectedMainSeg.value) {
    return `删去选中片段 ${tc(selectedMainSeg.value.start_ms)}–${tc(selectedMainSeg.value.end_ms)}（Delete）`
  }
  if (canApplyCut.value) return `删去标记区间（Delete）`
  return '选中段落、片段或标记区间后按 Delete 删除'
})

const liveDragSummary = computed(() => {
  if (cueDrag.value) {
    const d = cueDrag.value
    const s = d.edge === 'start' ? d.currentMs : d.origStart
    const e = d.edge === 'end' ? d.currentMs : d.origEnd
    return `调整 #${d.cue.ordinal}：${tc(s)}–${tc(e)}（${((e - s) / 1000).toFixed(1)}s）`
  }
  if (mainEdgeDrag.value) {
    const d = mainEdgeDrag.value
    return d.edge === 'head'
      ? `片头裁至 ${tc(d.currentMs)}`
      : `片尾裁至 ${tc(d.currentMs)}（裁去结尾 ${((durationMs.value - d.currentMs) / 1000).toFixed(1)}s）`
  }
  return ''
})

function msToPx(ms: number): number {
  if (!durationMs.value || !trackWidthPx.value) return 0
  const clamped = Math.min(durationMs.value, Math.max(0, ms))
  return (clamped / durationMs.value) * trackWidthPx.value
}

const renderedCuts = computed(() =>
  cuts.value.map((cut) => {
    const left = msToPx(cut.start_ms)
    const right = msToPx(cut.end_ms)
    return {
      ...cut,
      left,
      width: Math.max(4, right - left),
    }
  })
)

const pendingRange = computed(() => {
  if (state.cutInMs === null || state.cutOutMs === null || state.cutInMs >= state.cutOutMs) {
    return null
  }
  const left = msToPx(state.cutInMs)
  const right = msToPx(state.cutOutMs)
  return { left, width: Math.max(2, right - left) }
})

const mainEdgePreview = computed(() => {
  const d = mainEdgeDrag.value
  if (!d) return null
  if (d.edge === 'head' && d.currentMs > 0) {
    return { left: 0, width: msToPx(d.currentMs) }
  }
  if (d.edge === 'tail' && d.currentMs < durationMs.value) {
    const left = msToPx(d.currentMs)
    return { left, width: Math.max(2, trackWidthPx.value - left) }
  }
  return null
})

const majorStep = computed(() => {
  const total = durationSec.value
  const w = trackWidthPx.value
  if (!total || !w) return 10
  const pxPerSec = w / total
  return TICK_STEPS.find((step) => step * pxPerSec >= 76) || 3600
})

const visibleSecRange = computed(() => {
  const total = durationSec.value
  const w = trackWidthPx.value
  const vw = viewportW.value
  if (!total || !w || !vw) return { start: 0, end: 0 }
  const start = Math.max(0, (scrollLeft.value / w) * total)
  const end = Math.min(total, ((scrollLeft.value + vw) / w) * total)
  return { start, end }
})

const majorTicks = computed<TickMark[]>(() => {
  const total = durationSec.value
  const w = trackWidthPx.value
  if (!total || !w) return []
  const step = majorStep.value
  const { start, end } = visibleSecRange.value
  const firstIndex = Math.max(0, Math.floor((start - step) / step))
  const lastIndex = Math.min(Math.floor(total / step), Math.ceil((end + step) / step))
  const list: TickMark[] = []
  for (let i = firstIndex; i <= lastIndex; i += 1) {
    const at = Number((i * step).toFixed(3))
    if (at > total + 0.001) break
    list.push({
      at,
      px: (at / total) * w,
      label: formatTick(at, step, total),
    })
  }
  return list
})

const minorTicks = computed<Array<{ at: number; px: number }>>(() => {
  const total = durationSec.value
  const w = trackWidthPx.value
  if (!total || !w) return []
  const step = majorStep.value
  const subStep = step / 4
  if (subStep * (w / total) < 10) return []
  const { start, end } = visibleSecRange.value
  const firstIndex = Math.max(0, Math.floor((start - step) / subStep))
  const lastIndex = Math.min(Math.floor(total / subStep), Math.ceil((end + step) / subStep))
  const list: Array<{ at: number; px: number }> = []
  for (let i = firstIndex; i <= lastIndex; i += 1) {
    if (i % 4 === 0) continue
    const at = Number((i * subStep).toFixed(3))
    if (at > total) break
    list.push({ at, px: (at / total) * w })
  }
  return list
})

function formatTick(seconds: number, step: number, total: number): string {
  if (step < 1) {
    const m = Math.floor(seconds / 60)
    const s = (seconds % 60).toFixed(1).padStart(4, '0')
    return `${String(m).padStart(2, '0')}:${s}`
  }
  const sec = Math.round(seconds)
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  const s = sec % 60
  if (total >= 3600) {
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

function tc(ms: number): string {
  const s = Math.max(0, Number(ms) || 0) / 1000
  const m = Math.floor(s / 60)
  const r = (s % 60).toFixed(1).padStart(4, '0')
  return `${String(m).padStart(2, '0')}:${r}`
}

function tcShort(ms: number): string {
  const sec = Math.max(0, Math.round((Number(ms) || 0) / 1000))
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

// ---- 工具栏编辑动作 -------------------------------------------------------

async function onSplit() {
  if (busy.value) return
  if (splittableCue.value) {
    await splitCueAtPlayhead(splittableCue.value)
    return
  }
  if (canSplitMain.value && mainSegAtPlayhead.value) {
    const at = playheadMs.value
    if (!mainSplits.value.some((p) => Math.abs(p - at) < 80)) {
      mainSplits.value = [...mainSplits.value, at].sort((a, b) => a - b)
      // 切开后自动选中后半段，方便连续切分或直接删去。
      const after = mainSegments.value.find((seg) => seg.start_ms === at) || null
      selectedMainSeg.value = after
    }
  }
}

async function onMerge() {
  if (!canMerge.value || !selectedCue.value || busy.value) return
  await mergeCue(selectedCue.value)
}

async function onDelete() {
  if (busy.value) return
  if (selectedCue.value) {
    await removeCue(selectedCue.value)
    return
  }
  if (selectedMainSeg.value) {
    const seg = selectedMainSeg.value
    const ok = await addCut(seg.start_ms, seg.end_ms)
    if (ok) {
      mainSplits.value = mainSplits.value.filter((p) => p < seg.start_ms || p > seg.end_ms)
      selectedMainSeg.value = null
    }
    return
  }
  if (canApplyCut.value) {
    await onApplyCut()
  }
}

async function onUndo() {
  if (busy.value || !undoInfo.value.count) return
  await undoLast()
}

function onSetIn() {
  if (!durationMs.value || busy.value) return
  state.cutInMs = Math.min(durationMs.value, Math.max(0, playheadMs.value))
}

function onSetOut() {
  if (!durationMs.value || busy.value) return
  state.cutOutMs = Math.min(durationMs.value, Math.max(0, playheadMs.value))
}

function clearInOut() {
  state.cutInMs = null
  state.cutOutMs = null
}

async function onApplyCut() {
  if (!canApplyCut.value || busy.value) return
  const ok = await addCut(Number(state.cutInMs), Number(state.cutOutMs))
  if (ok) {
    clearInOut()
    selectedMainSeg.value = null
  }
}

async function onRestoreCut(index: number) {
  if (busy.value) return
  await removeCutAt(index)
  if (!cuts.value.length) cutsPopoverOpen.value = false
}

async function onClearCuts() {
  if (!cuts.value.length || busy.value) return
  await clearCuts()
  cutsPopoverOpen.value = false
}

function jumpToMs(ms: number) {
  emit('seek', ms / 1000)
  cutsPopoverOpen.value = false
}

async function toggleMute(
  key: 'dub_gain' | 'original_gain' | 'accompaniment_gain',
  currentlyMuted: boolean
) {
  if (busy.value) return
  await saveTrackGain(key, currentlyMuted ? 0 : -60)
}

// 接收 Workspace 统一快捷键分发的指令
watch(
  () => state.timelineCmd.n,
  () => {
    const kind = state.timelineCmd.kind
    if (!kind || state.view !== 'timeline') return
    if (kind === 'split') void onSplit()
    else if (kind === 'merge') void onMerge()
    else if (kind === 'delete') void onDelete()
    else if (kind === 'set-in') onSetIn()
    else if (kind === 'set-out') onSetOut()
  }
)

// ---- 缩放与滚动 -----------------------------------------------------------

async function setZoomAnchored(nextZoom: number, anchorRatio: number, viewportOffsetPx: number) {
  const clamped = Math.min(16, Math.max(1, Number(nextZoom.toFixed(3))))
  state.timelineZoom = clamped
  await nextTick()
  const scroller = scrollEl.value
  if (!scroller) return
  const newW = trackWidthPx.value
  const targetLeft = Math.max(0, Math.round(anchorRatio * newW - viewportOffsetPx))
  scroller.scrollLeft = targetLeft
  scrollLeft.value = scroller.scrollLeft
  scheduleDraw()
}

function stepZoom(direction: -1 | 1) {
  const cur = zoom.value
  let next = cur
  if (direction > 0) {
    next = ZOOM_STEPS.find((s) => s > cur + 0.01) ?? 16
  } else {
    next = [...ZOOM_STEPS].reverse().find((s) => s < cur - 0.01) ?? 1
  }
  if (next === cur) return
  zoomAroundPlayhead(next)
}

function onZoomSlider(event: Event) {
  const val = Number((event.target as HTMLInputElement).value) || 1
  zoomAroundPlayhead(val)
}

function zoomAroundPlayhead(next: number) {
  const vw = viewportW.value || 1
  const w = trackWidthPx.value || vw
  const ph = playheadPx.value
  const phInView = ph >= scrollLeft.value && ph <= scrollLeft.value + vw
  const anchorPx = phInView ? ph : scrollLeft.value + vw / 2
  const anchorRatio = w > 0 ? anchorPx / w : 0
  const viewportOffsetPx = anchorPx - scrollLeft.value
  void setZoomAnchored(next, anchorRatio, viewportOffsetPx)
}

function fitZoom() {
  void setZoomAnchored(1, 0, 0)
}

function onWheel(event: WheelEvent) {
  if (!event.ctrlKey && !event.metaKey) return
  event.preventDefault()
  const scroller = scrollEl.value
  if (!scroller) return
  const rect = scroller.getBoundingClientRect()
  const cursorX = Math.min(rect.width, Math.max(0, event.clientX - rect.left))
  const oldW = trackWidthPx.value || rect.width || 1
  const ratio = (cursorX + scroller.scrollLeft) / oldW
  const factor = event.deltaY < 0 ? 1.25 : 1 / 1.25
  void setZoomAnchored(zoom.value * factor, ratio, cursorX)
}

function onScroll() {
  const scroller = scrollEl.value
  if (!scroller) return
  scrollLeft.value = scroller.scrollLeft
  scheduleDraw()
}

// ---- 坐标与播放头拖动 -----------------------------------------------------

function clientXToContentPx(clientX: number): number | null {
  const scroller = scrollEl.value
  if (!scroller || !trackWidthPx.value) return null
  const rect = scroller.getBoundingClientRect()
  return Math.min(trackWidthPx.value, Math.max(0, clientX - rect.left + scroller.scrollLeft))
}

function clientXToSeconds(clientX: number): number | null {
  const px = clientXToContentPx(clientX)
  if (px === null || !durationSec.value || !trackWidthPx.value) return null
  return (px / trackWidthPx.value) * durationSec.value
}

function clientXToMs(clientX: number): number | null {
  const sec = clientXToSeconds(clientX)
  return sec === null ? null : Math.round(sec * 1000)
}

function seekFromClientX(clientX: number): number | null {
  const seconds = clientXToSeconds(clientX)
  if (seconds === null) return null
  if (Math.abs(seconds - lastScrubEmitted) >= 0.001 || !isScrubbing.value) {
    lastScrubEmitted = seconds
    emit('seek', seconds)
  }
  return seconds
}

function onScrubStart(event: PointerEvent) {
  if (event.button !== 0) return
  const target = event.currentTarget
  if (!(target instanceof HTMLElement)) return
  event.preventDefault()
  event.stopPropagation()
  rootEl.value?.focus({ preventScroll: true })
  try {
    target.setPointerCapture(event.pointerId)
    scrubTarget = target
    scrubPointerId = event.pointerId
  } catch {
    scrubTarget = null
    scrubPointerId = null
  }
  isScrubbing.value = true
  lastScrubEmitted = -1
  seekFromClientX(event.clientX)
}

function onScrubMove(event: PointerEvent) {
  if (!isScrubbing.value) return
  seekFromClientX(event.clientX)
}

function releaseScrubCapture() {
  if (scrubTarget && scrubPointerId !== null) {
    try {
      if (scrubTarget.hasPointerCapture(scrubPointerId)) {
        scrubTarget.releasePointerCapture(scrubPointerId)
      }
    } catch {
      // Ignore already released pointer capture
    }
  }
  scrubTarget = null
  scrubPointerId = null
  isScrubbing.value = false
}

function onScrubEnd() {
  releaseScrubCapture()
}

function onTrackSeek(event: PointerEvent, lane: 'a2' | 'a3') {
  if (event.button !== 0) return
  rootEl.value?.focus({ preventScroll: true })
  activeLane.value = lane
  const seconds = clientXToSeconds(event.clientX)
  if (seconds !== null) emit('seek', seconds)
}

// ---- 主素材轨交互：点选片段 / 横向拖选区间 / 首尾手柄修剪 ------------------

function onMainTrackPointerDown(event: PointerEvent, lane: 'v1' | 'a2') {
  if (event.button !== 0 || busy.value) return
  const target = event.currentTarget
  if (!(target instanceof HTMLElement)) return
  const ms = clientXToMs(event.clientX)
  if (ms === null) return
  rootEl.value?.focus({ preventScroll: true })
  activeLane.value = lane
  emit('select', null)
  try {
    target.setPointerCapture(event.pointerId)
  } catch {
    // ignore
  }
  mainRangeDrag = {
    lane,
    anchorMs: ms,
    currentMs: ms,
    startClientX: event.clientX,
    moved: false,
    pointerId: event.pointerId,
    target,
  }
}

function onMainTrackPointerMove(event: PointerEvent) {
  if (!mainRangeDrag) return
  const ms = clientXToMs(event.clientX)
  if (ms === null) return
  if (!mainRangeDrag.moved && Math.abs(event.clientX - mainRangeDrag.startClientX) >= 6) {
    mainRangeDrag.moved = true
    selectedMainSeg.value = null
  }
  if (mainRangeDrag.moved) {
    mainRangeDrag.currentMs = ms
    state.cutInMs = Math.min(mainRangeDrag.anchorMs, ms)
    state.cutOutMs = Math.max(mainRangeDrag.anchorMs, ms)
  }
}

function onMainTrackPointerUp(event: PointerEvent) {
  if (!mainRangeDrag) return
  const drag = mainRangeDrag
  releaseMainRangeCapture()
  if (drag.moved) {
    if (state.cutInMs !== null && state.cutOutMs !== null && state.cutOutMs - state.cutInMs < 80) {
      clearInOut()
    }
    return
  }
  const ms = clientXToMs(event.clientX)
  if (ms === null) return
  emit('seek', ms / 1000)
  const hit = mainSegments.value.find((seg) => ms >= seg.start_ms && ms <= seg.end_ms) || null
  selectedMainSeg.value = hit
}

function onMainTrackPointerCancel() {
  if (!mainRangeDrag) return
  if (mainRangeDrag.moved) clearInOut()
  releaseMainRangeCapture()
}

function releaseMainRangeCapture() {
  if (mainRangeDrag) {
    try {
      if (mainRangeDrag.target.hasPointerCapture(mainRangeDrag.pointerId)) {
        mainRangeDrag.target.releasePointerCapture(mainRangeDrag.pointerId)
      }
    } catch {
      // ignore
    }
    mainRangeDrag = null
  }
}

function onMainEdgeDown(event: PointerEvent, edge: 'head' | 'tail') {
  if (event.button !== 0 || busy.value || !durationMs.value) return
  const target = event.currentTarget
  if (!(target instanceof HTMLElement)) return
  event.preventDefault()
  rootEl.value?.focus({ preventScroll: true })
  activeLane.value = mainLane.value
  emit('select', null)
  selectedMainSeg.value = null
  try {
    target.setPointerCapture(event.pointerId)
  } catch {
    // ignore
  }
  const origMs = edge === 'head' ? headCutMs.value : tailCutMs.value
  mainEdgeDrag.value = {
    edge,
    origMs,
    currentMs: origMs,
    pointerId: event.pointerId,
    target,
  }
}

function onMainEdgeMove(event: PointerEvent) {
  const drag = mainEdgeDrag.value
  if (!drag) return
  let ms = clientXToMs(event.clientX)
  if (ms === null) return
  // 吸附到播放头
  if (Math.abs(msToPx(ms) - playheadPx.value) <= SNAP_PX) {
    ms = playheadMs.value
  }
  if (drag.edge === 'head') {
    const maxHead = Math.max(0, tailCutMs.value - 100)
    drag.currentMs = Math.min(maxHead, Math.max(0, ms))
  } else {
    const minTail = Math.min(durationMs.value, headCutMs.value + 100)
    drag.currentMs = Math.min(durationMs.value, Math.max(minTail, ms))
  }
}

async function onMainEdgeUp() {
  const drag = mainEdgeDrag.value
  if (!drag) return
  releaseMainEdgeCapture()
  if (Math.abs(drag.currentMs - drag.origMs) < 20) return
  const next: DubbingCut[] = []
  if (drag.edge === 'head') {
    // 去掉旧的片头裁剪（start_ms === 0），保留中间与片尾裁剪，再按新片头写入。
    for (const c of cuts.value) {
      if (c.start_ms === 0) continue
      next.push(c)
    }
    if (drag.currentMs > 0) next.push({ start_ms: 0, end_ms: drag.currentMs })
  } else {
    for (const c of cuts.value) {
      if (c.end_ms >= durationMs.value) continue
      next.push(c)
    }
    if (drag.currentMs < durationMs.value) {
      next.push({ start_ms: drag.currentMs, end_ms: durationMs.value })
    }
  }
  const cleaned = normalizeCuts(next, durationMs.value)
  await saveCuts(cleaned)
}

function onMainEdgeCancel() {
  releaseMainEdgeCapture()
}

function releaseMainEdgeCapture() {
  const drag = mainEdgeDrag.value
  if (drag) {
    try {
      if (drag.target.hasPointerCapture(drag.pointerId)) {
        drag.target.releasePointerCapture(drag.pointerId)
      }
    } catch {
      // ignore
    }
    mainEdgeDrag.value = null
  }
}

// ---- T1 / A1 段落轨交互：悬停、直接拖拽左右边缘修剪、右键菜单 --------------

function hitTestCue(
  clientX: number,
  lane: 't1' | 'a1'
): { cue: DubbingCue; edge: 'start' | 'end' | '' } | null {
  const px = clientXToContentPx(clientX)
  if (px === null) return null
  const pool = lane === 'a1' ? dubCues.value : cues.value
  for (const cue of pool) {
    const x1 = msToPx(cue.start_ms)
    const x2 = msToPx(cue.end_ms)
    const w = x2 - x1
    if (px >= x1 - 2 && px <= x2 + 2) {
      if (w >= 16) {
        if (Math.abs(px - x1) <= EDGE_HIT_PX) return { cue, edge: 'start' }
        if (Math.abs(px - x2) <= EDGE_HIT_PX) return { cue, edge: 'end' }
      }
      return { cue, edge: '' }
    }
  }
  return null
}

function cueCursorFor(lane: 't1' | 'a1'): string {
  if (cueDrag.value?.lane === lane) return 'ew-resize'
  if (hoveredCue.lane === lane) {
    if (hoveredCue.edge) return 'ew-resize'
    if (hoveredCue.id) return 'pointer'
  }
  return 'default'
}

function onCueTrackPointerMove(event: PointerEvent, lane: 't1' | 'a1') {
  if (cueDrag.value) {
    if (cueDrag.value.lane !== lane) return
    const ms = clientXToMs(event.clientX)
    if (ms === null) return
    let target = Math.min(cueDrag.value.maxMs, Math.max(cueDrag.value.minMs, ms))
    // 吸附到播放头或相邻段落边界
    const snapTargets = [playheadMs.value, cueDrag.value.minMs, cueDrag.value.maxMs]
    for (const candidate of snapTargets) {
      if (
        candidate >= cueDrag.value.minMs &&
        candidate <= cueDrag.value.maxMs &&
        Math.abs(msToPx(target) - msToPx(candidate)) <= SNAP_PX
      ) {
        target = candidate
        break
      }
    }
    cueDrag.value.currentMs = target
    scheduleDraw()
    return
  }
  const hit = hitTestCue(event.clientX, lane)
  const nextId = hit?.cue.id || ''
  const nextEdge = hit?.edge || ''
  if (hoveredCue.lane !== lane || hoveredCue.id !== nextId || hoveredCue.edge !== nextEdge) {
    hoveredCue.lane = lane
    hoveredCue.id = nextId
    hoveredCue.edge = nextEdge
    scheduleDraw()
  }
}

function onCueTrackLeave(lane: 't1' | 'a1') {
  if (cueDrag.value) return
  if (hoveredCue.lane === lane) {
    hoveredCue.lane = ''
    hoveredCue.id = ''
    hoveredCue.edge = ''
    scheduleDraw()
  }
}

function onCueTrackPointerDown(event: PointerEvent, lane: 't1' | 'a1') {
  if (event.button !== 0) return
  const target = event.currentTarget
  if (!(target instanceof HTMLElement)) return
  rootEl.value?.focus({ preventScroll: true })
  activeLane.value = lane
  selectedMainSeg.value = null
  const hit = hitTestCue(event.clientX, lane)
  if (hit && hit.edge && !busy.value) {
    event.preventDefault()
    emit('select', hit.cue)
    const idx = cues.value.findIndex((c) => c.id === hit.cue.id)
    const prevEnd = idx > 0 ? cues.value[idx - 1].end_ms : 0
    const nextStart =
      idx >= 0 && idx + 1 < cues.value.length ? cues.value[idx + 1].start_ms : durationMs.value
    const minMs =
      hit.edge === 'start'
        ? Math.max(0, prevEnd)
        : Math.min(nextStart, hit.cue.start_ms + MIN_CUE_MS)
    const maxMs =
      hit.edge === 'start'
        ? Math.max(prevEnd, hit.cue.end_ms - MIN_CUE_MS)
        : Math.min(durationMs.value || hit.cue.end_ms, nextStart)
    try {
      target.setPointerCapture(event.pointerId)
    } catch {
      // ignore
    }
    cueDrag.value = {
      cue: hit.cue,
      lane,
      edge: hit.edge,
      origStart: hit.cue.start_ms,
      origEnd: hit.cue.end_ms,
      minMs,
      maxMs,
      currentMs: hit.edge === 'start' ? hit.cue.start_ms : hit.cue.end_ms,
      pointerId: event.pointerId,
      target,
    }
    scheduleDraw()
    return
  }
  const seconds = clientXToSeconds(event.clientX)
  if (seconds !== null) emit('seek', seconds)
  emit('select', hit?.cue || null)
}

async function onCueTrackPointerUp() {
  const drag = cueDrag.value
  if (!drag) return
  releaseCueDragCapture()
  const orig = drag.edge === 'start' ? drag.origStart : drag.origEnd
  if (Math.abs(drag.currentMs - orig) < 10) {
    scheduleDraw()
    return
  }
  const patch =
    drag.edge === 'start' ? { start_ms: drag.currentMs } : { end_ms: drag.currentMs }
  await patchCue(drag.cue, patch)
  scheduleDraw()
}

function onCueTrackPointerCancel() {
  if (!cueDrag.value) return
  releaseCueDragCapture()
  scheduleDraw()
}

function releaseCueDragCapture() {
  const drag = cueDrag.value
  if (drag) {
    try {
      if (drag.target.hasPointerCapture(drag.pointerId)) {
        drag.target.releasePointerCapture(drag.pointerId)
      }
    } catch {
      // ignore
    }
    cueDrag.value = null
  }
}

function onCueContextMenu(event: MouseEvent, lane: 't1' | 'a1') {
  const hit = hitTestCue(event.clientX, lane)
  if (!hit) return
  const cue = hit.cue
  activeLane.value = lane
  selectedMainSeg.value = null
  emit('select', cue)
  const role = roleOf(cue)
  const paths = state.detail?.paths || {}
  const dubPlayable = Boolean(isDubCue(cue) && cue.audio && cue.audio_ok !== false)
  const playable = dubPlayable || Boolean(paths.source || paths.original)
  const canSynth = Boolean(
    isDubCue(cue) &&
      role?.engine &&
      role?.voice_id &&
      (role?.mode === 'rvc' || String(cue.text || '').trim())
  )
  openObjectMenu(
    'dubbing.cue',
    {
      hasAudio: playable,
      canSynth,
      synthReason: isDubCue(cue) ? '角色还没有音色' : '这一段保留原声',
      play: () => auditionCue(cue),
      synth: () => synthOne(cue.id),
      split: () => splitCueAtPlayhead(cue),
      merge: () => mergeCue(cue),
      remove: () => removeCue(cue),
    },
    { event }
  )
}

// ---- Canvas 绘制（主题色缓存 + rAF 节流） ---------------------------------

function effectiveCueSpan(cue: DubbingCue): { start: number; end: number } {
  const drag = cueDrag.value
  if (drag && drag.cue.id === cue.id) {
    return {
      start: drag.edge === 'start' ? drag.currentMs : drag.origStart,
      end: drag.edge === 'end' ? drag.currentMs : drag.origEnd,
    }
  }
  return { start: cue.start_ms, end: cue.end_ms }
}

function prepareCanvas(canvas: HTMLCanvasElement | null) {
  if (!canvas) return null
  const vw = viewportW.value
  const h = canvas.parentElement?.clientHeight || 0
  if (!vw || !h) return null
  const dpr = Math.min(2, window.devicePixelRatio || 1)
  const targetW = Math.round(vw * dpr)
  const targetH = Math.round(h * dpr)
  if (canvas.width !== targetW) canvas.width = targetW
  if (canvas.height !== targetH) canvas.height = targetH
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, vw, h)
  return { ctx, vw, h }
}

function drawEdgeHandles(
  ctx: CanvasRenderingContext2D,
  x1: number,
  cw: number,
  top: number,
  band: number,
  highlightEdge: 'start' | 'end' | ''
) {
  if (cw < 16) return
  ctx.globalAlpha = 0.95
  ctx.fillStyle = themeColors.accent
  const barH = Math.max(8, band - 6)
  const barY = top + (band - barH) / 2
  ctx.fillRect(x1 + 1, barY, highlightEdge === 'start' ? 3 : 2, barH)
  ctx.fillRect(x1 + cw - (highlightEdge === 'end' ? 4 : 3), barY, highlightEdge === 'end' ? 3 : 2, barH)
}

function drawT1() {
  const ready = prepareCanvas(t1CanvasEl.value)
  if (!ready) return
  const { ctx, vw, h } = ready
  const sl = scrollLeft.value
  const band = Math.max(10, h - 8)
  const top = (h - band) / 2
  const activeId = state.selectedCue
  ctx.font = `9.5px ${themeColors.mono}`
  ctx.textBaseline = 'middle'

  for (const cue of cues.value) {
    const span = effectiveCueSpan(cue)
    const x1 = msToPx(span.start) - sl
    const x2 = msToPx(span.end) - sl
    const cw = Math.max(2, x2 - x1 - 0.8)
    if (x1 + cw < 0 || x1 > vw) continue
    const isSel = cue.id === activeId
    const isHov = hoveredCue.lane === 't1' && hoveredCue.id === cue.id
    const role = roleOf(cue)
    const roleFill = role ? avatarColor(role.name) : themeColors.accent
    const dubbed = isDubCue(cue)
    ctx.fillStyle = dubbed ? roleFill : themeColors.text4
    ctx.globalAlpha = isSel ? 0.5 : isHov ? 0.4 : dubbed ? 0.28 : 0.14
    ctx.fillRect(x1, top, cw, band)
    ctx.globalAlpha = 0.95
    ctx.fillStyle = roleFill
    ctx.fillRect(x1, top, Math.min(2.5, cw), band)
    if (cw >= 24) {
      ctx.globalAlpha = 1
      ctx.fillStyle = isSel ? themeColors.accent : themeColors.text2
      ctx.fillText(`#${cue.ordinal}`, x1 + 6, top + band / 2 + 0.5)
    }
    if (isSel || isHov) {
      ctx.globalAlpha = isSel ? 1 : 0.65
      ctx.strokeStyle = themeColors.accent
      ctx.lineWidth = isSel ? 1.5 : 1
      ctx.strokeRect(x1 + 0.5, top + 0.5, Math.max(1, cw - 1), band - 1)
      drawEdgeHandles(
        ctx,
        x1,
        cw,
        top,
        band,
        cueDrag.value?.cue.id === cue.id
          ? cueDrag.value.edge
          : isHov
            ? hoveredCue.edge
            : ''
      )
    }
  }
  ctx.globalAlpha = 1
}

function drawA1() {
  const ready = prepareCanvas(a1CanvasEl.value)
  if (!ready) return
  const { ctx, vw, h } = ready
  const sl = scrollLeft.value
  const band = Math.max(12, h - 8)
  const top = (h - band) / 2
  const activeId = state.selectedCue
  const muteScale = dubMuted.value ? 0.35 : 1

  for (const cue of dubCues.value) {
    const span = effectiveCueSpan(cue)
    const x1 = msToPx(span.start) - sl
    const x2 = msToPx(span.end) - sl
    const cw = Math.max(2, x2 - x1 - 0.8)
    if (x1 + cw < 0 || x1 > vw) continue
    const role = roleOf(cue)
    const isSel = cue.id === activeId
    const isHov = hoveredCue.lane === 'a1' && hoveredCue.id === cue.id
    const fill = role ? avatarColor(role.name) : themeColors.accent
    const st = cueEffectiveStatus(cue)
    const failed = st === 'failed'
    const stale = st === 'stale' || st === 'unsaved'
    const done = st === 'ready'

    // 已生成 = 实心；待重配 = 警示色斜边虚线；待生成/缺文件 = 淡底虚线；失败 = 危险色。
    ctx.fillStyle = failed ? themeColors.danger : stale ? themeColors.warn : fill
    ctx.globalAlpha = (failed ? 0.55 : done ? 0.85 : stale ? 0.42 : 0.22) * muteScale
    ctx.fillRect(x1, top, cw, band)
    if (!done && !failed) {
      ctx.globalAlpha = 0.85 * muteScale
      ctx.strokeStyle = stale ? themeColors.warn : fill
      ctx.lineWidth = 1
      ctx.setLineDash(stale ? [4, 2] : [3, 2])
      ctx.strokeRect(x1 + 0.5, top + 0.5, Math.max(1, cw - 1), band - 1)
      ctx.setLineDash([])
    }
    if (isSel || isHov) {
      ctx.globalAlpha = isSel ? 1 : 0.65
      ctx.strokeStyle = themeColors.accent
      ctx.lineWidth = isSel ? 1.5 : 1
      ctx.strokeRect(x1 + 0.5, top + 0.5, Math.max(1, cw - 1), band - 1)
      drawEdgeHandles(
        ctx,
        x1,
        cw,
        top,
        band,
        cueDrag.value?.cue.id === cue.id
          ? cueDrag.value.edge
          : isHov
            ? hoveredCue.edge
            : ''
      )
    }
  }
  ctx.globalAlpha = 1
}

function drawA2Ducking() {
  const ready = prepareCanvas(a2CanvasEl.value)
  if (!ready) return
  const { ctx, vw, h } = ready
  const sl = scrollLeft.value
  const band = Math.max(10, h - 6)
  const top = (h - band) / 2

  for (const cue of dubCues.value) {
    const span = effectiveCueSpan(cue)
    const x1 = msToPx(span.start) - sl
    const x2 = msToPx(span.end) - sl
    const cw = Math.max(2, x2 - x1)
    if (x1 + cw < 0 || x1 > vw) continue
    ctx.fillStyle = themeColors.mask
    ctx.globalAlpha = 0.68
    ctx.fillRect(x1, top, cw, band)
    ctx.save()
    ctx.beginPath()
    ctx.rect(x1, top, cw, band)
    ctx.clip()
    ctx.globalAlpha = 0.9
    ctx.strokeStyle = themeColors.maskStrong
    ctx.lineWidth = 1.2
    ctx.beginPath()
    for (let x = x1 - band; x < x1 + cw + band; x += 5) {
      ctx.moveTo(x, top + band)
      ctx.lineTo(x + band, top)
    }
    ctx.stroke()
    ctx.restore()
  }
  ctx.globalAlpha = 1
}

function drawAll() {
  drawRaf = 0
  const scroller = scrollEl.value
  if (scroller) {
    viewportW.value = scroller.clientWidth
    scrollLeft.value = scroller.scrollLeft
  }
  drawT1()
  drawA1()
  drawA2Ducking()
}

function scheduleDraw() {
  if (drawRaf) return
  drawRaf = window.requestAnimationFrame(drawAll)
}

let resizeObserver: ResizeObserver | null = null
let themeObserver: MutationObserver | null = null

onMounted(() => {
  refreshThemeColors()
  drawAll()
  resizeObserver = new ResizeObserver(scheduleDraw)
  if (scrollEl.value) resizeObserver.observe(scrollEl.value)
  themeObserver = new MutationObserver(() => {
    refreshThemeColors()
    scheduleDraw()
  })
  themeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme', 'data-look', 'class'],
  })
})

onBeforeUnmount(() => {
  if (drawRaf) window.cancelAnimationFrame(drawRaf)
  resizeObserver?.disconnect()
  themeObserver?.disconnect()
  releaseScrubCapture()
  releaseCueDragCapture()
  releaseMainEdgeCapture()
  releaseMainRangeCapture()
})

watch(
  () => project.value?.id,
  () => {
    if (scrollEl.value) scrollEl.value.scrollLeft = 0
    scrollLeft.value = 0
    mainSplits.value = []
    selectedMainSeg.value = null
    cutsPopoverOpen.value = false
  }
)

watch(
  () => state.selectedCue,
  (id) => {
    if (id) selectedMainSeg.value = null
  }
)

watch(
  [
    cues,
    roles,
    cuts,
    () => project.value?.id,
    () => project.value?.duration_ms,
    () => state.selectedCue,
    () => state.timelineZoom,
    () => Object.keys(state.pending).length,
    dubMuted,
    originalMuted,
    originalUrl,
  ],
  () => {
    void nextTick().then(scheduleDraw)
  },
  { deep: false }
)

// 缩放状态下正常播放时跟随翻页，让播放头保持在可见视口内。
watch(
  () => state.playTime,
  () => {
    if (isScrubbing.value || !state.playing || zoom.value <= 1) return
    const scroller = scrollEl.value
    const vw = viewportW.value
    if (!scroller || !vw) return
    const ph = playheadPx.value
    if (ph < scroller.scrollLeft || ph > scroller.scrollLeft + vw - 12) {
      scroller.scrollLeft = Math.max(0, Math.round(ph - vw * 0.2))
      scrollLeft.value = scroller.scrollLeft
      scheduleDraw()
    }
  }
)
</script>

<style scoped>
.tl {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-height: 0;
  height: 100%;
  outline: none;
}

.tl-bar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 30px;
  padding: 2px 4px 6px;
  border-bottom: 1px solid var(--sh-line-soft);
  overflow-x: auto;
  scrollbar-width: none;
}

.tl-bar::-webkit-scrollbar {
  display: none;
}

.tl-edit-tools {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.tl-group {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.tl-sep {
  flex: none;
  width: 1px;
  height: 14px;
  margin: 0 2px;
  background: var(--sh-line);
}

.tl-bar .sh-btn {
  height: 22px;
  padding: 0 6px;
  font-size: 10.5px;
  white-space: nowrap;
}

.tl-bar .sh-btn.is-icon {
  width: 22px;
  padding: 0;
}

.tl-bar .sh-btn.is-marked {
  background: var(--sh-warn-soft);
  color: var(--sh-warn);
}

.tl-inout {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 4px 0 6px;
  border-radius: var(--sh-r-2xs);
  border: 1px solid var(--sh-warn);
  background: var(--sh-warn-soft);
  color: var(--sh-warn);
  font-family: var(--sh-mono);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}

.tl-inout-apply {
  height: 16px;
  padding: 0 6px;
  border-radius: 3px;
  background: var(--sh-warn);
  color: var(--sh-accent-contrast);
  font-family: inherit;
  font-size: 10px;
  font-weight: 600;
}

.tl-inout-apply:disabled {
  opacity: 0.45;
  cursor: default;
}

.tl-inout-clear {
  display: inline-grid;
  place-items: center;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  color: var(--sh-warn);
}

.tl-inout-clear:hover {
  background: var(--sh-hover);
}

.tl-cuts-pill {
  font-family: var(--sh-mono);
  font-variant-numeric: tabular-nums;
}

.tl-status {
  flex: 1 1 120px;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0 4px;
}

.tl-drag-tip {
  font-family: var(--sh-mono);
  font-size: 10.5px;
  font-weight: 600;
  color: var(--sh-accent);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.tl-sel {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 100%;
  font-size: 11px;
}

.tl-sel-idx {
  flex: none;
  font-family: var(--sh-mono);
  font-size: 10.5px;
  font-weight: 600;
  color: var(--sh-accent);
}

.tl-sel-role {
  flex: none;
  padding: 0 5px;
  border-radius: var(--sh-r-2xs);
  background: var(--sh-chip);
  color: var(--sh-text-2);
  font-size: 10px;
}

.tl-sel-mode {
  flex: none;
  color: var(--sh-text-4);
  font-size: 10px;
}

.tl-sel-mode.is-ready {
  color: var(--sh-ok);
}

.tl-sel-mode.is-stale {
  color: var(--sh-warn);
}

.tl-sel-mode.is-failed {
  color: var(--sh-danger);
}

.tl-sel-tc {
  flex: none;
  font-family: var(--sh-mono);
  font-size: 10px;
  color: var(--sh-text-4);
  font-variant-numeric: tabular-nums;
}

.tl-sel-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--sh-text-2);
}

.tl-empty-tip {
  min-width: 0;
  font-size: 10.5px;
  color: var(--sh-text-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tl-zoom {
  flex: none;
  margin-left: auto;
}

.tl-zoom-slider {
  width: 64px;
  height: 14px;
  margin: 0 2px;
  accent-color: var(--sh-accent);
  cursor: pointer;
}

.tl-zoom-fit {
  font-family: var(--sh-mono);
  font-variant-numeric: tabular-nums;
}

.tl-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}

.tl-grid {
  display: grid;
  grid-template-columns: 84px minmax(0, 1fr);
  align-items: start;
}

.tl-heads {
  flex: none;
  border-right: 1px solid var(--sh-line-soft);
}

.tl-corner {
  height: 20px;
}

.tl-heads-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 4px;
}

.tl-head {
  display: flex;
  align-items: center;
  gap: 3px;
  padding: 0 5px 0 4px;
  border-radius: var(--sh-r-2xs) 0 0 var(--sh-r-2xs);
  transition: background var(--sh-t-fast) ease;
}

.tl-head.is-active {
  background: var(--sh-accent-soft);
}

.tl-head.is-active .tl-head-code {
  color: var(--sh-accent);
}

.tl-head.is-v1 { height: 24px; }
.tl-head.is-t1 { height: 26px; }
.tl-head.is-a1 { height: 32px; }
.tl-head.is-a2 { height: 28px; }
.tl-head.is-a3 { height: 24px; }

.tl-head-code {
  flex: none;
  font-family: var(--sh-mono);
  font-size: 10px;
  font-weight: 600;
  color: var(--sh-text-4);
}

.tl-head-name {
  flex: 1;
  min-width: 0;
  font-size: 10.5px;
  color: var(--sh-text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tl-mute {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 16px;
  height: 16px;
  border-radius: var(--sh-r-2xs);
  border: 1px solid var(--sh-line);
  background: var(--sh-chip);
  color: var(--sh-text-3);
  font-family: var(--sh-mono);
  font-size: 9px;
  font-weight: 700;
  transition: background var(--sh-t-fast) ease, color var(--sh-t-fast) ease,
    border-color var(--sh-t-fast) ease;
}

.tl-mute:hover:not(:disabled) {
  border-color: var(--sh-accent);
  color: var(--sh-accent);
}

.tl-mute.is-muted {
  border-color: var(--sh-danger);
  background: var(--sh-danger-soft);
  color: var(--sh-danger);
}

.tl-mute:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}

.tl-scroll {
  min-width: 0;
  margin-left: 6px;
  overflow-x: auto;
  overflow-y: hidden;
}

.tl-content {
  position: relative;
  min-width: 100%;
}

.tl-ruler {
  position: relative;
  height: 20px;
  border-bottom: 1px solid var(--sh-line-soft);
  cursor: ew-resize;
  user-select: none;
  touch-action: none;
}

.tl-tick-minor {
  position: absolute;
  bottom: 0;
  width: 1px;
  height: 4px;
  background: var(--sh-line);
  pointer-events: none;
}

.tl-tick {
  position: absolute;
  top: 0;
  bottom: 0;
  pointer-events: none;
}

.tl-tick i {
  position: absolute;
  left: 0;
  bottom: 0;
  width: 1px;
  height: 7px;
  background: var(--sh-text-4);
}

.tl-tick b {
  position: absolute;
  top: 0;
  left: 3px;
  font-family: var(--sh-mono);
  font-size: 9.5px;
  font-weight: 500;
  color: var(--sh-text-4);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.tl-marker {
  position: absolute;
  top: 1px;
  transform: translateX(-50%);
  padding: 0 3px;
  border-radius: 3px;
  background: var(--sh-warn-soft);
  color: var(--sh-warn);
  font-family: var(--sh-mono);
  font-size: 9.5px;
  font-weight: 700;
  line-height: 14px;
  pointer-events: none;
}

.tl-lanes {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 4px;
}

.tl-track {
  position: relative;
  width: 100%;
  border-radius: var(--sh-r-2xs);
  background: var(--sh-chip);
  overflow: clip;
  cursor: pointer;
  user-select: none;
}

.tl-track.is-v1 { height: 24px; }
.tl-track.is-t1 { height: 26px; }
.tl-track.is-a1 { height: 32px; }
.tl-track.is-a2 { height: 28px; }
.tl-track.is-a3 { height: 24px; }

.tl-track.is-main-track {
  touch-action: none;
}

.tl-canvas {
  position: sticky;
  left: 0;
  top: 0;
  display: block;
  height: 100%;
}

.tl-canvas.is-pass {
  pointer-events: none;
}

.tl-clip {
  position: absolute;
  inset: 3px 0;
  display: flex;
  align-items: center;
  padding: 0 8px;
  border-radius: 5px;
  background: var(--sh-accent-soft);
  border: 1px solid var(--sh-accent-ring);
  color: var(--sh-accent);
  font-size: 10.5px;
  pointer-events: none;
  box-sizing: border-box;
}

.tl-clip.is-segment {
  inset: 2px auto 2px auto;
  border-radius: 4px;
}

.tl-clip.is-segment.is-selected {
  border-color: var(--sh-accent);
  box-shadow: inset 0 0 0 1px var(--sh-accent);
}

.tl-clip.is-video {
  background: var(--sh-field);
  border-color: var(--sh-line);
  color: var(--sh-text-2);
}

.tl-clip.is-orig {
  background: var(--sh-accent-soft);
  border-color: var(--sh-accent-ring);
  color: var(--sh-accent);
}

.tl-clip.is-bed {
  background: var(--sh-ok-soft);
  border-color: var(--sh-line);
  color: var(--sh-ok);
}

.tl-clip.mute {
  background: var(--sh-chip);
  border: 1px dashed var(--sh-line);
  color: var(--sh-text-4);
}

/* 片头 / 片尾拖拽修剪手柄 */
.tl-trim-handle {
  position: absolute;
  top: 1px;
  bottom: 1px;
  z-index: 3;
  width: 7px;
  border-radius: 3px;
  background: var(--sh-accent);
  cursor: ew-resize;
  opacity: 0.72;
  transition: opacity var(--sh-t-fast) ease, width var(--sh-t-fast) ease;
  touch-action: none;
}

.tl-trim-handle.is-left {
  transform: translateX(0);
}

.tl-trim-handle.is-right {
  transform: translateX(-100%);
}

.tl-trim-handle::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 50%;
  width: 1.5px;
  height: 8px;
  border-radius: 1px;
  background: var(--sh-accent-contrast);
  transform: translate(-50%, -50%);
}

.tl-trim-handle:hover,
.tl-trim-handle:focus-visible {
  opacity: 1;
  width: 9px;
  outline: none;
}

.tl-cut {
  position: absolute;
  top: 2px;
  bottom: 2px;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0 4px;
  border-radius: 4px;
  border: 1px solid var(--sh-danger);
  background: repeating-linear-gradient(
    -45deg,
    var(--sh-danger-soft),
    var(--sh-danger-soft) 5px,
    transparent 5px,
    transparent 10px
  );
  color: var(--sh-danger);
  font-size: 9.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background var(--sh-t-fast) ease;
}

.tl-cut:hover {
  background: var(--sh-danger-soft);
}

.tl-cut:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--sh-accent-ring);
}

.tl-cut-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tl-pending-cut {
  position: absolute;
  top: 2px;
  bottom: 2px;
  z-index: 1;
  border-radius: 4px;
  border: 1px dashed var(--sh-warn);
  background: var(--sh-warn-soft);
  pointer-events: none;
}

.tl-lane-guides {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

.tl-cut-guide {
  position: absolute;
  top: 0;
  bottom: 0;
  background: var(--sh-danger-soft);
  border-inline: 1px dashed var(--sh-danger);
  opacity: 0.25;
}

.tl-pending-guide {
  position: absolute;
  top: 0;
  bottom: 0;
  background: var(--sh-warn-soft);
  border-inline: 1px dashed var(--sh-warn);
  opacity: 0.42;
}

.tl-note {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tl-note.is-empty {
  position: absolute;
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  padding: 0 8px;
  color: var(--sh-text-4);
  font-size: 10.5px;
  pointer-events: none;
}

.tl-playhead {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  z-index: 4;
  width: 1px;
  pointer-events: none;
  will-change: transform;
}

.tl-playhead-head {
  position: absolute;
  top: 0;
  left: -6px;
  width: 13px;
  height: 14px;
  border-radius: 3px 3px 6px 6px;
  background: var(--sh-accent);
  box-shadow: var(--sh-shadow-1);
  pointer-events: auto;
  cursor: ew-resize;
  touch-action: none;
}

.tl-playhead-line {
  position: absolute;
  top: 14px;
  bottom: 0;
  left: 0;
  width: 1.5px;
  background: var(--sh-accent);
}

/* ---- 已裁剪区间弹层 ---- */
.cuts-pop {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cuts-pop-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--sh-line-soft);
  font-size: 11px;
  font-weight: 600;
  color: var(--sh-text-2);
}

.cuts-pop-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 220px;
  overflow-y: auto;
}

.cuts-pop-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 3px 4px;
  border-radius: var(--sh-r-2xs);
}

.cuts-pop-row:hover {
  background: var(--sh-hover);
}

.cuts-pop-jump {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  text-align: left;
  font-family: var(--sh-mono);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--sh-text-2);
}

.cuts-pop-idx {
  color: var(--sh-danger);
  font-weight: 600;
}

.cuts-pop-dur {
  margin-left: auto;
  color: var(--sh-text-4);
  font-size: 10px;
}
</style>
