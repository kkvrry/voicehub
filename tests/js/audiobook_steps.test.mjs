// @ts-check
// 步骤卡只按后端给的字段摆位置：这里钉渲染结果，不钉判据。
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { autoButtonLabel, defaultDialogueChoice, stepCard } from '../../web/src/producers/audiobook/steps.js'

test('running step reads 进行中 and keeps the backend detail', () => {
  const card = stepCard(
    {
      key: 'audio',
      state: 'partial',
      text: '部分完成',
      detail: '320/1200 行已生成 · 12 行失败',
      running: true,
      runnable: true,
    },
    { label: 'TTS 生成' }
  )
  assert.equal(card.label, 'TTS 生成')
  assert.equal(card.status, '进行中')
  assert.equal(card.detail, '320/1200 行已生成 · 12 行失败')
  assert.equal(card.blocked, false)
})

test('a blocked step shows the backend reason instead of the detail', () => {
  const card = stepCard({
    key: 'audio',
    state: 'partial',
    text: '部分完成',
    detail: '320/1200 行已生成',
    runnable: false,
    reason: '3 行没有分配音色：先在「音色管理」里指定。',
  })
  assert.equal(card.blocked, true)
  assert.equal(card.tooltip, '3 行没有分配音色：先在「音色管理」里指定。')
})

test('an outdated merge step keeps the backend wording', () => {
  const card = stepCard({
    key: 'merge',
    state: 'outdated',
    text: '可重新合并',
    detail: '已合并 8/12 章 · 2 章需重做',
    runnable: true,
  })
  assert.equal(card.status, '可重新合并')
  assert.equal(card.detail, '已合并 8/12 章 · 2 章需重做')
  assert.equal(card.tooltip, '已合并 8/12 章 · 2 章需重做')
})

test('a step without detail falls back to its note', () => {
  const card = stepCard({
    key: 'chapters',
    label: '分章',
    state: 'todo',
    text: '未开始',
    note: '按选定模式把原文切成章节，可先预览。',
    runnable: true,
  })
  assert.equal(card.label, '分章')
  assert.equal(card.detail, '按选定模式把原文切成章节，可先预览。')
})

test('autoButtonLabel reflects idle, resumable, and running states', () => {
  assert.equal(
    autoButtonLabel({
      autoRunning: false,
      detail: {
        steps: [
          { key: 'chapters', state: 'todo' },
          { key: 'sentences', state: 'blocked' },
        ],
      },
    }),
    '执行'
  )
  assert.equal(
    autoButtonLabel({
      autoRunning: false,
      detail: {
        steps: [
          { key: 'chapters', state: 'done' },
          { key: 'sentences', state: 'todo' },
        ],
      },
    }),
    '继续'
  )
  assert.equal(
    autoButtonLabel({
      autoRunning: false,
      detail: {
        steps: [{ key: 'chapters', state: 'todo' }],
        auto_job: { id: 'j1', state: 'interrupted' },
      },
    }),
    '继续'
  )
  assert.equal(
    autoButtonLabel({
      autoRunning: true,
      detail: { steps: [{ key: 'chapters', state: 'done' }] },
    }),
    '停止'
  )
})

test('defaultDialogueChoice follows prior project state when policy is unconfirmed', () => {
  assert.equal(
    defaultDialogueChoice({
      policy: { dialogue: null },
      needs: { dialogue: false },
    }),
    'no'
  )
  assert.equal(
    defaultDialogueChoice({
      policy: { dialogue: null },
      needs: { dialogue: true },
    }),
    'yes'
  )
  assert.equal(
    defaultDialogueChoice({
      policy: { dialogue: false },
      needs: { dialogue: true },
    }),
    'no'
  )
  assert.equal(
    defaultDialogueChoice({
      policy: { dialogue: true },
      needs: { dialogue: false },
    }),
    'yes'
  )
})
