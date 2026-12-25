// @ts-check
// 词表分栏构造、微提示对齐、旧后端安全降级与同义词实时联想单测。
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  buildTaxonomyHints,
  buildTaxonomySections,
  resolveEmotionHints,
  resolveEmotionSynonyms,
  suggestEmotions,
  suggestFromLexicon,
  suggestTags,
} from '../../web/src/utils/lexiconSuggest.js'
import { toneOf } from '../../web/src/components/ui/tones.js'

const SAMPLE_TAXONOMY = {
  archetypes: [
    { name: '空灵', hint: '空旷飘逸带轻气', traits: ['空灵', '空旷', '清冷', '轻气声'] },
    { name: '稚嫩', hint: '清脆偏高显童真', traits: ['偏高', '清脆', '单薄'] },
    { name: '温润书卷', hint: '温和饱满带书卷', traits: ['中低', '饱满', '温润', '从容'] },
  ],
  timbre_axes: [
    { label: '音高声区', words: ['极低', '低沉', '偏高', '尖细'] },
    { label: '声带质感', words: ['纯净光滑', '磁性', '烟嗓', '沙哑'] },
    { label: '清晰瑕疵', words: ['清晰', '金属感', '含混'] },
  ],
  delivery_axes: [
    { label: '节奏起伏', words: ['舒缓', '从容', '轻快', '平淡'] },
    { label: '能量腔调', words: ['轻柔', '自然口语', '播音腔'] },
  ],
  hints: {
    空灵: '空旷飘逸带轻气',
    烟嗓: '低沉粗糙带焦感',
    金属感: '明显电子合成味',
  },
  synonyms: {
    烟酒嗓: ['低沉', '烟嗓'],
    娃娃音: ['稚嫩', '偏高'],
    电音: ['金属感'],
    AI味: ['金属感', '平淡'],
  },
}

const SAMPLE_EMOTION_GROUPS = [
  { label: '基础情绪', words: ['开心', '悲伤', '愤怒', '恐惧'] },
  { label: '复合情绪', words: ['害羞', '失望', '欣慰'] },
]

const SAMPLE_EMOTION_HINTS = {
  开心: '轻快上扬带笑意',
  悲伤: '低沉放慢略收弱',
  愤怒: '强硬紧绷重音重',
  害羞: '音量收轻气息弱',
}

const SAMPLE_EMOTION_SYNONYMS = {
  伤心: '悲伤',
  难过: '悲伤',
  气愤: '愤怒',
  害臊: '害羞',
}

test('buildTaxonomySections produces 感性 / 音色 / 语态 sections and keeps synonyms out of buttons', () => {
  const sections = buildTaxonomySections(SAMPLE_TAXONOMY, {
    tones: [['温和', '温和']],
    timbres: [['低沉', '低沉']],
  })
  assert.deepEqual(
    sections.map((s) => [s.key, s.label]),
    [
      ['archetypes', '感性'],
      ['timbre', '音色'],
      ['delivery', '语态'],
    ]
  )
  assert.equal(sections[0].groups[0].label, '感性原型')
  assert.deepEqual(
    sections[0].groups[0].options.map((pair) => pair[0]),
    ['空灵', '稚嫩', '温润书卷']
  )
  assert.equal(sections[1].groups.length, 3)
  assert.equal(sections[2].groups.length, 2)

  // 同义词绝不混入任何分栏按钮
  const allWords = sections.flatMap((s) => s.groups.flatMap((g) => g.options.map((p) => p[0])))
  assert.equal(allWords.includes('烟酒嗓'), false)
  assert.equal(allWords.includes('娃娃音'), false)
  assert.equal(allWords.includes('电音'), false)
})

test('buildTaxonomySections safely falls back to legacy vocab when taxonomy is absent or empty', () => {
  const legacy = buildTaxonomySections(undefined, {
    tones: [
      ['沉稳', '沉稳'],
      ['温柔', '温柔'],
    ],
    timbres: [['清亮', '清亮']],
  })
  assert.equal(legacy.length, 1)
  assert.equal(legacy[0].key, 'default')
  assert.deepEqual(
    legacy[0].groups.map((g) => g.label),
    ['语调', '音色']
  )
  assert.deepEqual(buildTaxonomySections(null, null), [])
})

test('buildTaxonomyHints merges axis hints and enriches archetypes with recommended traits', () => {
  const hints = buildTaxonomyHints(SAMPLE_TAXONOMY)
  assert.equal(hints['烟嗓'], '低沉粗糙带焦感')
  assert.equal(hints['金属感'], '明显电子合成味')
  // 感性原型悬停同时展示听感微提示与推荐声学特征，且不重复自身名称
  assert.equal(hints['空灵'], '空旷飘逸带轻气 · 倾向：空旷、清冷、轻气声')
  assert.equal(hints['稚嫩'], '清脆偏高显童真 · 倾向：偏高、清脆、单薄')
  assert.deepEqual(buildTaxonomyHints(undefined), {})
})

test('resolveEmotionHints and resolveEmotionSynonyms respect hidden and renamed customizations', () => {
  const hints = resolveEmotionHints(SAMPLE_EMOTION_HINTS, { 悲伤: '哀伤' })
  assert.equal(hints['悲伤'], '低沉放慢略收弱')
  assert.equal(hints['哀伤'], '低沉放慢略收弱')

  const syns = resolveEmotionSynonyms(SAMPLE_EMOTION_SYNONYMS, {
    hidden: ['愤怒'],
    renamed: { 悲伤: '哀伤' },
  })
  assert.equal(syns['伤心'], '哀伤')
  assert.equal(syns['害臊'], '害羞')
  assert.equal('气愤' in syns, false)
  assert.deepEqual(resolveEmotionSynonyms(undefined, undefined), {})
})

test('suggestTags matches multi-target synonyms, case-insensitive keys, and canonical prefixes across all sections', () => {
  const sections = buildTaxonomySections(SAMPLE_TAXONOMY)
  const hints = buildTaxonomyHints(SAMPLE_TAXONOMY)

  // 烟酒嗓 → 低沉、烟嗓
  const smoky = suggestTags('烟酒嗓', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.deepEqual(
    smoky.map((item) => [item.word, item.via, item.kind]),
    [
      ['低沉', '烟酒嗓', 'synonym'],
      ['烟嗓', '烟酒嗓', 'synonym'],
    ]
  )
  assert.equal(smoky[1].hint, '低沉粗糙带焦感')

  // 娃娃音 → 稚嫩、偏高
  const doll = suggestTags('娃娃音', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.deepEqual(
    doll.map((item) => item.word),
    ['稚嫩', '偏高']
  )

  // 电音 / ai味（大小写无关）→ 金属感
  const robo = suggestTags('电音', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.equal(robo[0].word, '金属感')
  const ai = suggestTags('ai味', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.deepEqual(
    ai.map((item) => item.word),
    ['金属感', '平淡']
  )

  // 规范词前缀直接命中（不局限于当前 tab）
  const prefix = suggestTags('温', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.equal(prefix[0].word, '温润书卷')
  assert.equal(prefix[0].via, '')
})

test('suggestEmotions maps natural-language synonyms to canonical emotions without duplicating words', () => {
  const sad = suggestEmotions('伤心', {
    groups: SAMPLE_EMOTION_GROUPS,
    synonyms: SAMPLE_EMOTION_SYNONYMS,
    hints: SAMPLE_EMOTION_HINTS,
  })
  assert.deepEqual(sad, [{ word: '悲伤', via: '伤心', kind: 'synonym', hint: '低沉放慢略收弱' }])

  const angry = suggestEmotions('气愤', {
    groups: SAMPLE_EMOTION_GROUPS,
    synonyms: SAMPLE_EMOTION_SYNONYMS,
    hints: SAMPLE_EMOTION_HINTS,
  })
  assert.equal(angry[0].word, '愤怒')
  assert.equal(angry[0].via, '气愤')

  const shy = suggestEmotions('害臊', {
    groups: SAMPLE_EMOTION_GROUPS,
    synonyms: SAMPLE_EMOTION_SYNONYMS,
    hints: SAMPLE_EMOTION_HINTS,
  })
  assert.equal(shy[0].word, '害羞')
  assert.equal(shy[0].hint, '音量收轻气息弱')

  // 空查询与纯空白返回空数组
  assert.deepEqual(suggestEmotions('   ', { groups: SAMPLE_EMOTION_GROUPS, synonyms: SAMPLE_EMOTION_SYNONYMS }), [])
})

test('suggestFromLexicon prioritizes exact canonical > exact synonym > prefix > contains and respects exclude', () => {
  const list = suggestFromLexicon('悲伤', {
    canonical: ['悲伤', '极度悲伤'],
    synonyms: { 悲伤过度: '悲伤' },
  })
  assert.equal(list[0].word, '悲伤')
  assert.equal(list[0].kind, 'exact')
  assert.equal(list[0].via, '')

  const excluded = suggestFromLexicon('烟酒嗓', {
    synonyms: SAMPLE_TAXONOMY.synonyms,
    exclude: ['低沉'],
  })
  assert.deepEqual(
    excluded.map((item) => item.word),
    ['烟嗓']
  )
})

test('tones.js provides consistent semantic tones for new archetypes, timbre/delivery axes, and emotions', () => {
  assert.equal(toneOf('空灵'), 'purple')
  assert.equal(toneOf('空灵稚嫩'), 'purple')
  assert.equal(toneOf('稚嫩'), 'green')
  assert.equal(toneOf('少年感'), 'green')
  assert.equal(toneOf('温润书卷'), 'teal')
  assert.equal(toneOf('清冷孤傲'), 'indigo')
  assert.equal(toneOf('甜美灵动'), 'pink')
  assert.equal(toneOf('害羞'), 'pink')
  assert.equal(toneOf('播音腔'), 'indigo')
  assert.equal(toneOf('气虚'), 'blue')
  assert.equal(toneOf('齿音重'), 'coral')
})
