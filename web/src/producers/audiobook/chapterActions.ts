// 章节右键菜单的四个生产动作：状态判据、动作分发与本章一键任务接入。
import { say, store } from '../../store'
import * as api from './api'
import { mergeChapter, runStep, state, trackJob } from './store'

export interface ChapterSummary {
  id: string
  rows?: number
  done?: number
  failed?: number
  stale?: number
  unlabeled?: number
  merge_state?: string
}

export interface ChapterMenuFlags {
  analyzeDisabled: boolean
  analyzeReason: string
  synthesizeDisabled: boolean
  synthesizeReason: string
  mergeDisabled: boolean
  mergeReason: string
  autoDisabled: boolean
  autoReason: string
}

const ACTIVE_STATES = new Set(['running', 'cancelling'])

/** 当前是否有生产任务在跑（含本章一键父任务与书级一键）。 */
export function chapterTaskBusy(): boolean {
  const job = state.job
  const jobBusy = Boolean(
    job &&
      ACTIVE_STATES.has(job.state) &&
      (job.exclusive !== 0 || job.kind === 'chapter_auto')
  )
  return Boolean(
    state.busy ||
      (state.autoJob && ACTIVE_STATES.has(state.autoJob.state)) ||
      jobBusy
  )
}

/** 菜单禁用原因统一口径：优先说「任务进行中」，其次说本章缺什么或为什么不用做。 */
export function chapterMenuFlags(
  chapter: ChapterSummary | null | undefined,
  busy = chapterTaskBusy()
): ChapterMenuFlags {
  const rows = Number(chapter?.rows || 0)
  const done = Number(chapter?.done || 0)
  const failed = Number(chapter?.failed || 0)
  const stale = Number(chapter?.stale || 0)
  const unlabeled = Number(chapter?.unlabeled || 0)

  const taskReason = busy ? '任务进行中' : ''
  const noRowsReason = '本章还没有行：先拆句'

  const analyzeWhy = rows <= 0 ? noRowsReason : unlabeled <= 0 ? '本章没有待标注的对白' : ''
  const synthWhy =
    rows <= 0
      ? noRowsReason
      : done >= rows && failed === 0 && stale === 0
        ? '本章语音都已是最新'
        : ''
  const mergeWhy = rows <= 0 ? noRowsReason : done < rows ? `本章还有 ${rows - done} 行未生成音频` : ''
  const autoWhy =
    rows <= 0
      ? noRowsReason
      : unlabeled === 0 &&
          failed === 0 &&
          stale === 0 &&
          done >= rows &&
          chapter?.merge_state === 'done'
        ? '本章成品已是最新'
        : ''

  return {
    analyzeDisabled: Boolean(taskReason || analyzeWhy),
    analyzeReason: taskReason || analyzeWhy,
    synthesizeDisabled: Boolean(taskReason || synthWhy),
    synthesizeReason: taskReason || synthWhy,
    mergeDisabled: Boolean(taskReason || mergeWhy),
    mergeReason: taskReason || mergeWhy,
    autoDisabled: Boolean(taskReason || autoWhy),
    autoReason: taskReason || autoWhy,
  }
}

/** 分析本章对白（只补未标注，不覆盖人工改过的角色）。 */
export async function runChapterAnalysis(chapter: ChapterSummary): Promise<void> {
  await runStep('analysis', { chapterId: chapter.id })
}

/** 合成本章语音（只补未生成 / 过期 / 失败的行；缺音色时后端报错提示）。 */
export async function runChapterSynthesis(chapter: ChapterSummary): Promise<void> {
  await runStep('audio', { chapterId: chapter.id })
}

/** 合并本章成品（复用现有合并进度与结果提示，不切换当前查看章）。 */
export async function runChapterMerge(chapter: ChapterSummary): Promise<void> {
  await mergeChapter(chapter.id)
}

/** 一键生成本章成品：分析未标注 → 合成 → 合并，卡住或停下后再次点击自动续跑。 */
export async function runChapterAuto(chapter: ChapterSummary): Promise<void> {
  const detail = state.detail
  const producerKey = store.producer.key
  if (!detail || chapterTaskBusy()) return
  try {
    const job = await api.chapterAuto(producerKey, detail.id, chapter.id)
    trackJob(job)
  } catch (error) {
    say(String(error instanceof Error ? error.message : error), { kind: 'error' })
  }
}
