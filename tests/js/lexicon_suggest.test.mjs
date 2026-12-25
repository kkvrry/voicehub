// @ts-check
// 词表分栏构造、微提示对齐、旧后端安全降级与同义词实时联想单测。
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  buildInstructionGroups,
  buildTaxonomyHints,
  buildTaxonomySections,
  detectTextLanguage,
  isInstructionActive,
  resolveEmotionHints,
  resolveEmotionSynonyms,
  resolveInstructionText,
  suggestEmotions,
  suggestFromLexicon,
  suggestTags,
  toggleInstructionPreset,
} from '../../web/src/utils/lexiconSuggest.js'
import { toneOf } from '../../web/src/components/ui/tones.js'

const SAMPLE_TAXONOMY = {
  archetypes: [
    // 清逸幼态
    { name: '稚嫩童真', group: '清逸幼态', hint: '清脆偏高显童真', traits: ['偏高', '清脆', '单薄', '儿童'] },
    { name: '元气少年', group: '清逸幼态', hint: '清亮阳光有朝气', traits: ['偏高', '明亮', '阳光', '少年'] },
    { name: '清甜灵动', group: '清逸幼态', hint: '甜润清脆显灵动', traits: ['偏高', '甜美', '清脆', '轻快'] },
    { name: '空灵仙韵', group: '清逸幼态', hint: '空旷飘逸带轻气', traits: ['空旷', '清冷', '轻气声', '舒缓'] },
    // 温润亲和
    { name: '温柔治愈', group: '温润亲和', hint: '温润柔和极安抚', traits: ['适中', '圆润', '温润', '温柔'] },
    { name: '邻家日常', group: '温润亲和', hint: '亲切自然生活感', traits: ['适中', '自然口语', '轻快'] },
    { name: '温润书卷', group: '温润亲和', hint: '温和饱满带书卷', traits: ['中低', '饱满', '温润', '从容'] },
    { name: '慈祥和蔼', group: '温润亲和', hint: '宽厚温暖长辈感', traits: ['中低', '圆润', '慈祥', '老年'] },
    // 叙事专业
    { name: '播音正气', group: '叙事专业', hint: '字正腔圆新闻感', traits: ['中低', '饱满', '清晰', '播音腔'] },
    { name: '松弛讲述', group: '叙事专业', hint: '从容带感像聊天', traits: ['适中', '自然口语', '从容', '说书腔'] },
    { name: '知性干练', group: '叙事专业', hint: '清晰利落显专业', traits: ['适中', '清晰', '干练', '知性'] },
    { name: '端庄大气', group: '叙事专业', hint: '饱满从容显正气', traits: ['中低', '饱满', '沉稳', '威严'] },
    // 气场威仪
    { name: '威严霸压', group: '气场威仪', hint: '厚重压迫强气场', traits: ['极低', '浑厚', '威严', '凌厉'] },
    { name: '磁性苏感', group: '气场威仪', hint: '低频颗粒带魅力', traits: ['低沉', '磁性', '沉稳'] },
    { name: '清雅贵气', group: '气场威仪', hint: '清亮克制显矜贵', traits: ['清亮', '清晰', '沉稳', '高冷'] },
    { name: '凛冽飒爽', group: '气场威仪', hint: '利落带锋显英气', traits: ['清脆', '干脆', '凌厉'] },
    { name: '清冷孤傲', group: '气场威仪', hint: '清冷实声少起伏', traits: ['清冷', '实声', '高冷', '冷峻'] },
    // 粗粝烟火
    { name: '市井烟火', group: '粗粝烟火', hint: '低沉微沙接地气', traits: ['低沉', '微沙', '自然口语', '中年'] },
    { name: '憨直爽朗', group: '粗粝烟火', hint: '洪亮实声显直爽', traits: ['洪亮', '实声', '憨厚'] },
    { name: '沧桑老练', group: '粗粝烟火', hint: '低哑厚重阅历深', traits: ['低沉', '沙哑', '深沉', '老年'] },
    { name: '顽劣搞怪', group: '粗粝烟火', hint: '跳脱戏谑带顽皮', traits: ['轻快', '俏皮', '戏谑', '油滑'] },
    // 偏锋张力
    { name: '慵懒颓废', group: '偏锋张力', hint: '拖拍松弛微倦怠', traits: ['中低', '气声', '慵懒'] },
    { name: '魅惑撩人', group: '偏锋张力', hint: '磁性轻气带勾意', traits: ['中低', '磁性', '轻气声', '轻柔'] },
    { name: '阴鸷城府', group: '偏锋张力', hint: '压低紧绷藏算计', traits: ['低沉', '暗沉', '压喉', '阴郁'] },
    { name: '破碎病娇', group: '偏锋张力', hint: '轻颤脆弱带偏执', traits: ['单薄', '颤抖', '气虚', '轻柔'] },
  ],
  timbre_axes: [
    { label: '音高声区', words: ['极低', '低沉', '中低', '适中', '偏高', '尖细'] },
    { label: '共鸣厚薄', words: ['浑厚', '饱满', '圆润', '轻盈', '单薄', '扁平', '发闷', '空旷'] },
    { label: '明暗温度', words: ['暗沉', '温润', '甜美', '明亮', '清亮', '清脆', '高亢', '清冷'] },
    { label: '声带质感', words: ['纯净', '磁性', '微沙', '沙哑', '烟嗓', '干涩', '粗糙', '颤抖'] },
    { label: '气流鼻化', words: ['实声', '轻气声', '气声', '气虚', '鼻音', '压喉', '发紧'] },
    { label: '清晰瑕疵', words: ['清晰', '软糯', '含混', '大舌', '齿音重', '金属感', '闷糊'] },
  ],
  delivery_axes: [
    { label: '节奏起伏', words: ['舒缓', '从容', '轻快', '干脆', '急躁', '顿挫', '平淡', '木讷', '戏剧化', '絮叨', '慵懒'] },
    { label: '能量腔调', words: ['轻柔', '柔和', '紧绷', '炸裂', '洪亮', '自然口语', '朗读腔', '播音腔', '说书腔'] },
    { label: '亲和灵动', words: ['温柔', '阳光', '憨厚', '软萌', '慈祥', '活泼', '俏皮', '戏谑', '轻浮', '油滑'] },
    { label: '稳重专业', words: ['沉稳', '冷静', '干练', '严谨', '知性', '严肃', '威严', '深沉'] },
    { label: '疏离冷硬', words: ['拘谨', '高冷', '冷峻', '凌厉', '倨傲', '刻薄', '阴郁'] },
  ],
  hints: {
    空灵仙韵: '空旷飘逸带轻气',
    烟嗓: '低沉粗糙带焦感',
    金属感: '明显电子合成味',
    纯净: '声带闭合极干净',
    轻盈: '轻快通透无滞重',
    说书腔: '顿挫鲜明有画面',
    油滑: '圆滑俏皮带调侃',
  },
  synonyms: {
    烟酒嗓: ['低沉', '烟嗓'],
    娃娃音: ['稚嫩童真', '偏高'],
    电音: ['金属感'],
    AI味: ['金属感', '平淡'],
    霸总: ['威严霸压', '低沉', '高冷'],
  },
}

const SAMPLE_EMOTION_GROUPS = [
  { label: '正向愉悦', words: ['开心', '兴奋', '欣慰', '得意', '释然'] },
  { label: '柔情恳切', words: ['温柔', '感动', '害羞', '撒娇', '恳求'] },
  { label: '伤感低落', words: ['悲伤', '崩溃', '委屈', '失望', '失落', '愧疚', '无奈'] },
  { label: '强硬对抗', words: ['愤怒', '烦躁', '嫉妒', '轻蔑', '嘲讽', '厌恶'] },
  { label: '紧张惊疑', words: ['恐惧', '焦急', '忐忑', '担忧', '疑惑', '惊讶'] },
  { label: '平稳克制', words: ['平静', '严肃', '坚定', '冷漠', '厌倦'] },
]

const SAMPLE_EMOTION_HINTS = {
  开心: '轻快上扬带笑意',
  悲伤: '低沉放慢略收弱',
  愤怒: '强硬紧绷重音重',
  害羞: '音量收轻气息弱',
  感动: '微带鼻音温润起伏',
  失落: '尾音下坠收轻发虚',
}

const SAMPLE_EMOTION_SYNONYMS = {
  伤心: '悲伤',
  难过: '悲伤',
  气愤: '愤怒',
  害臊: '害羞',
  动容: '感动',
  怅然: '失落',
}

test('buildTaxonomySections produces 6-group 25 archetypes, 6 timbre axes, and 5 delivery axes without synonyms', () => {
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
  assert.deepEqual(
    sections[0].groups.map((g) => g.label),
    ['清逸幼态', '温润亲和', '叙事专业', '气场威仪', '粗粝烟火', '偏锋张力']
  )
  const archetypeWords = sections[0].groups.flatMap((g) => g.options.map((p) => p[0]))
  assert.equal(archetypeWords.length, 25)
  assert.ok(archetypeWords.includes('威严霸压'))
  assert.equal(sections[1].groups.length, 6)
  assert.equal(sections[2].groups.length, 5)

  // 同义词绝不混入任何分栏按钮
  const allWords = sections.flatMap((s) => s.groups.flatMap((g) => g.options.map((p) => p[0])))
  assert.equal(allWords.includes('烟酒嗓'), false)
  assert.equal(allWords.includes('娃娃音'), false)
  assert.equal(allWords.includes('电音'), false)
  assert.equal(allWords.includes('霸总'), false)
})

test('buildTaxonomySections keeps ungrouped fallback when item.group is omitted', () => {
  const ungrouped = buildTaxonomySections({
    archetypes: [
      { name: '空灵仙韵', hint: '空旷飘逸带轻气', traits: ['空旷'] },
      { name: '稚嫩童真', hint: '清脆偏高显童真', traits: ['偏高'] },
    ],
  })
  assert.equal(ungrouped[0].groups[0].label, '感性原型')
  assert.deepEqual(
    ungrouped[0].groups[0].options.map((p) => p[0]),
    ['空灵仙韵', '稚嫩童真']
  )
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
  assert.equal(hints['空灵仙韵'], '空旷飘逸带轻气 · 倾向：空旷、清冷、轻气声、舒缓')
  assert.equal(hints['威严霸压'], '厚重压迫强气场 · 倾向：极低、浑厚、威严、凌厉')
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

  // 娃娃音 → 稚嫩童真、偏高
  const doll = suggestTags('娃娃音', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.deepEqual(
    doll.map((item) => item.word),
    ['稚嫩童真', '偏高']
  )

  // 霸总 → 威严霸压、低沉、高冷
  const boss = suggestTags('霸总', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.deepEqual(
    boss.map((item) => item.word),
    ['威严霸压', '低沉', '高冷']
  )

  // 电音 / ai味（大小写无关）→ 金属感
  const robo = suggestTags('电音', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.equal(robo[0].word, '金属感')
  const ai = suggestTags('ai味', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.deepEqual(
    ai.map((item) => item.word),
    ['金属感', '平淡']
  )

  // 规范词前缀直接命中（不局限于当前 tab：同时命中感性与音色/语态轴中的「温柔治愈」「温润书卷」「温润」「温柔」）
  const prefix = suggestTags('温', { sections, synonyms: SAMPLE_TAXONOMY.synonyms, hints })
  assert.equal(prefix[0].word, '温柔治愈')
  assert.equal(prefix[0].via, '')
  assert.ok(prefix.some((item) => item.word === '温润书卷'))
  assert.ok(prefix.some((item) => item.word === '温柔'))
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

test('tones.js provides consistent semantic tones for 34 emotions, 25 archetypes, and new timbre/delivery axes', () => {
  // 34 规范情绪 + 旧词「中性」全部有精确语义色板映射
  const expectedEmotions = {
    // 正向愉悦
    开心: 'amber',
    兴奋: 'amber',
    欣慰: 'amber',
    得意: 'amber',
    释然: 'teal',
    // 柔情恳切
    温柔: 'teal',
    感动: 'pink',
    害羞: 'pink',
    撒娇: 'pink',
    恳求: 'blue',
    // 伤感低落
    悲伤: 'blue',
    崩溃: 'coral',
    委屈: 'blue',
    失望: 'blue',
    失落: 'blue',
    愧疚: 'blue',
    无奈: 'indigo',
    // 强硬对抗
    愤怒: 'coral',
    烦躁: 'coral',
    嫉妒: 'coral',
    轻蔑: 'coral',
    嘲讽: 'coral',
    厌恶: 'coral',
    // 紧张惊疑
    恐惧: 'purple',
    焦急: 'purple',
    忐忑: 'purple',
    担忧: 'blue',
    疑惑: 'indigo',
    惊讶: 'purple',
    // 平稳克制
    平静: 'teal',
    严肃: 'indigo',
    坚定: 'indigo',
    冷漠: 'indigo',
    厌倦: 'indigo',
    // 旧词兼容
    中性: 'teal',
  }
  const emotions34 = SAMPLE_EMOTION_GROUPS.flatMap((g) => g.words)
  assert.equal(emotions34.length, 34)
  for (const word of emotions34) {
    assert.ok(Object.hasOwn(expectedEmotions, word), `missing expected tone entry for ${word}`)
  }
  for (const [word, expected] of Object.entries(expectedEmotions)) {
    assert.equal(toneOf(word), expected, `emotion ${word} expected ${expected}`)
  }

  // 25 个 4 字感性原型（含「威严霸压」）
  const expectedArchetypes = {
    稚嫩童真: 'green',
    元气少年: 'green',
    清甜灵动: 'pink',
    空灵仙韵: 'purple',
    温柔治愈: 'teal',
    邻家日常: 'teal',
    温润书卷: 'teal',
    慈祥和蔼: 'amber',
    播音正气: 'indigo',
    松弛讲述: 'green',
    知性干练: 'indigo',
    端庄大气: 'indigo',
    威严霸压: 'indigo',
    磁性苏感: 'teal',
    清雅贵气: 'indigo',
    凛冽飒爽: 'coral',
    清冷孤傲: 'indigo',
    市井烟火: 'amber',
    憨直爽朗: 'amber',
    沧桑老练: 'indigo',
    顽劣搞怪: 'amber',
    慵懒颓废: 'purple',
    魅惑撩人: 'purple',
    阴鸷城府: 'purple',
    破碎病娇: 'purple',
  }
  assert.equal(Object.keys(expectedArchetypes).length, 25)
  for (const [name, expected] of Object.entries(expectedArchetypes)) {
    assert.equal(toneOf(name), expected, `archetype ${name} expected ${expected}`)
  }

  // 新音色/语态词
  assert.equal(toneOf('轻盈'), 'green')
  assert.equal(toneOf('纯净'), 'teal')
  assert.equal(toneOf('说书腔'), 'amber')
  assert.equal(toneOf('油滑'), 'amber')
  assert.equal(toneOf('播音腔'), 'indigo')
  assert.equal(toneOf('气虚'), 'blue')
  assert.equal(toneOf('齿音重'), 'coral')
})

test('detectTextLanguage classifies Chinese, English, mixed, and non-letter text', () => {
  assert.equal(detectTextLanguage('今晚的月色真温柔。'), 'zh')
  assert.equal(detectTextLanguage('Hello world, this is a test.'), 'en')
  // 中英混排：拉丁字母数 > CJK 汉字数判为 en，相等或更少判为 zh
  assert.equal(detectTextLanguage('你好 hello world'), 'en')
  assert.equal(detectTextLanguage('这是一段带有 AI 词的中文正文'), 'zh')
  assert.equal(detectTextLanguage('你a'), 'zh')
  // 空串、纯空白、数字或标点返回空串
  assert.equal(detectTextLanguage(''), '')
  assert.equal(detectTextLanguage('   123456 !?.,  '), '')
  assert.equal(detectTextLanguage(null), '')
  assert.equal(detectTextLanguage(undefined), '')
})

test('resolveInstructionText picks zh/en variant by target text and degrades safely without text_en', () => {
  const bilingual = {
    label: '低声耳语',
    text: '极低音量贴耳说话，气息比例明显增加，语速缓慢柔和。',
    text_en: 'Speak in a soft close whisper, high breathiness, slow and gentle pace.',
    group: '轻柔亲近',
  }
  const legacyOnly = {
    label: '自定义指令',
    text: '语速偏慢，尾音轻收。',
  }

  assert.equal(resolveInstructionText(bilingual, '请小声告诉我。'), bilingual.text)
  assert.equal(resolveInstructionText(bilingual, 'Tell me quietly in secret.'), bilingual.text_en)
  // 无正文或纯数字时默认用中文 text
  assert.equal(resolveInstructionText(bilingual, ''), bilingual.text)
  assert.equal(resolveInstructionText(bilingual, '2026'), bilingual.text)
  // 无 text_en 或 text_en 为空串时（旧后端 / 自定义条目），英文正文安全回落 item.text
  assert.equal(resolveInstructionText(legacyOnly, 'Hello world'), legacyOnly.text)
  assert.equal(
    resolveInstructionText({ label: '空白英文', text: '中文指令', text_en: '   ' }, 'Hello world'),
    '中文指令'
  )
})

test('isInstructionActive and toggleInstructionPreset match both zh and en variants and clear on second click', () => {
  const item = {
    label: '压抑怒火',
    text: '压低音量，语速放慢，重音咬得紧且短促，不提高嗓门。',
    text_en: 'Speak in a lowered voice, slower pace, tight and clipped stress on key words, without shouting.',
  }

  assert.equal(isInstructionActive('', item), false)
  assert.equal(isInstructionActive(item.text, item), true)
  assert.equal(isInstructionActive(item.text_en, item), true)
  assert.equal(isInstructionActive('其他自由手写指令', item), false)

  // 中文正文：未激活点击填入中文，再点一次清空
  assert.equal(toggleInstructionPreset('', item, '你最好解释清楚。'), item.text)
  assert.equal(toggleInstructionPreset(item.text, item, '你最好解释清楚。'), '')
  // 英文正文：未激活点击填入英文，再点一次清空；即使正文切语言仍识别为激活并清空
  assert.equal(toggleInstructionPreset('', item, 'You better explain this now.'), item.text_en)
  assert.equal(toggleInstructionPreset(item.text_en, item, 'You better explain this now.'), '')
  assert.equal(toggleInstructionPreset(item.text, item, 'You better explain this now.'), '')
  assert.equal(toggleInstructionPreset(item.text_en, item, '你最好解释清楚。'), '')
})

test('buildInstructionGroups preserves scene groups, drops empty groups, and falls back to flat list for legacy backends', () => {
  const grouped = buildInstructionGroups({
    groups: [
      {
        label: '旁白叙述',
        items: [
          {
            label: '自然口语',
            text: '像面对面聊天一样自然放松。',
            text_en: 'Speak naturally as in a casual conversation.',
            group: '旁白叙述',
          },
        ],
      },
      { label: '空分组', items: [] },
      {
        label: '自定义',
        items: [{ label: '我的语气', text: '略带戏谑，停顿利落。' }],
      },
    ],
    effective: [{ label: '自然口语', text: '像面对面聊天一样自然放松。' }],
  })
  assert.equal(grouped.length, 2)
  assert.deepEqual(
    grouped.map((g) => g.label),
    ['旁白叙述', '自定义']
  )
  assert.equal(grouped[0].items[0].text_en, 'Speak naturally as in a casual conversation.')
  assert.equal('text_en' in grouped[1].items[0], false)

  // 旧后端无 groups 时安全降级为单组平铺（label 为空串）
  const legacy = buildInstructionGroups({
    effective: [
      { label: '朗读', text: '像有声书旁白那样念。' },
      { label: '耳语', text: '压低音量贴耳说话。' },
    ],
  })
  assert.equal(legacy.length, 1)
  assert.equal(legacy[0].label, '')
  assert.deepEqual(
    legacy[0].items.map((item) => item.label),
    ['朗读', '耳语']
  )

  // 全隐藏或未加载时返回空数组
  assert.deepEqual(buildInstructionGroups({ groups: [], effective: [] }), [])
  assert.deepEqual(buildInstructionGroups(null), [])
  assert.deepEqual(buildInstructionGroups(undefined), [])
})
