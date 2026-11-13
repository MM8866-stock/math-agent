// 模块职责：前端自动化测试（frontend/tests/unit/difficulty-reference-contracts.test.ts）。
/**
 * 模块职责：验收难度参考批次前端严格 DTO parser 与独立 API 合同。
 *
 * 本文件不连接后端、不启动服务：parser 用例只喂内存对象；API 用例 spy 现有
 * axios 实例，不改共享 client / handlers / setup。所有私有字段（metadata、来源、
 * 模型、源题 ID、owner、JWT）必须在 parser 层被拒绝，而不是仅在页面上隐藏。
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  createReferenceSet,
  getReferenceSet,
  listReferenceSets,
  referenceFigureUrl,
  saveReferenceLabel,
} from '@/lib/api/difficulty-reference'
import { api } from '@/lib/api/client'
import {
  parseBlindQuestion,
  parseCreateReferenceInput,
  parseLabelInput,
  parseLabelResult,
  parseReferenceList,
  parseReferenceResult,
  parseReferenceView,
} from '@/features/difficulty-reference/validation'

const UUID = (n: number) => `00000000-0000-0000-0000-${String(n).padStart(12, '0')}`
const OWNER = UUID(0xa1)
const SET_ID = UUID(0xc1)
const ENTRY_A = UUID(0xe1)
const ENTRY_B = UUID(0xe2)
const REQUEST_KEY = UUID(0xb1)
const HASH = 'a'.repeat(64)
const AXES = ['question_type', 'knowledge', 'figures', 'multipart', 'source', 'raw_score'] as const

function coverage(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    axis: 'question_type',
    candidate_strata_count: 1,
    covered_strata_count: 1,
    uncovered_strata_count: 0,
    unknown_candidate_count: 1,
    unknown_sample_count: 1,
    ...over,
  }
}

function coverageRows(overrides: Array<Record<string, unknown>> = []): Array<Record<string, unknown>> {
  return AXES.map((axis, index) => coverage({ axis, ...(overrides[index] ?? {}) }))
}

function summary(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: SET_ID,
    course_scope: 'hs_required',
    purpose: 'development',
    sampling_version: 'reference-v1',
    content_hash: HASH,
    requested_count: 20,
    available_count: 7,
    actual_count: 7,
    shortfall_count: 13,
    created_at: '2026-11-12T12:00:00Z',
    coverage: coverageRows(),
    ...over,
  }
}

function result(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    result_status: 'partial',
    requested_count: 20,
    available_count: 7,
    actual_count: 7,
    shortfall_count: 13,
    reference_set: summary(),
    ...over,
  }
}

function question(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    question_type: 'choice',
    course_scope: 'hs_required',
    stem_text: '已知 x=1，求 x+1。',
    options: [
      { label: 'A', text: '2' },
      { label: 'B', text: '3' },
    ],
    answer_text: 'A',
    solution_text: null,
    notes_text: null,
    formulas: ['x^2'],
    figures: [],
    ...over,
  }
}

function labelView(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: UUID(0xd1),
    version: 2,
    phase: 'blind',
    grade: 'hard',
    reason: '第二次已核对课程',
    contaminated: false,
    content_error: false,
    solution_conflict: false,
    exclusion_reasons: [],
    disposition: 'usable_development',
    created_at: '2026-11-12T12:01:00Z',
    ...over,
  }
}

function entry(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: ENTRY_A,
    position: 1,
    question: question(),
    latest_label: null,
    label_version: 0,
    ...over,
  }
}

function progress(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    total: 1,
    reviewed: 0,
    unreviewed: 1,
    usable_development: 0,
    review_required: 0,
    ...over,
  }
}

function view(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    reference_set: summary({ available_count: 1, actual_count: 1, shortfall_count: 19 }),
    progress: progress(),
    entries: [entry()],
    ...over,
  }
}

function labelResult(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    set_id: SET_ID,
    entry_id: ENTRY_A,
    content_hash: HASH,
    label: labelView(),
    progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 1, review_required: 0 },
    ...over,
  }
}

function labelInput(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    request_key: REQUEST_KEY,
    entry_id: ENTRY_A,
    content_hash: HASH,
    expected_version: 0,
    grade: 'uncertain',
    reason: '首次判断未定',
    contaminated: false,
    content_error: false,
    solution_conflict: false,
    ...over,
  }
}

function list(over: Record<string, unknown> = {}): Record<string, unknown> {
  return { items: [summary()], total: 1, page: 1, page_size: 20, ...over }
}

describe('parseCreateReferenceInput', () => {
  it('只接受 request_key 与两个显式课程口径', () => {
    for (const scope of ['hs_required', 'hs_required_plus_selective']) {
      expect(parseCreateReferenceInput({ request_key: REQUEST_KEY, course_scope: scope })).toEqual({
        request_key: REQUEST_KEY,
        course_scope: scope,
      })
    }
  })

  it('拒绝任意额外字段（owner、seed、正文、状态、目标量）', () => {
    for (const extra of [
      { owner_id: OWNER },
      { seed: 'b'.repeat(64) },
      { requested_count: 20 },
      { purpose: 'development' },
      { status: 'complete' },
      { stem_text: '泄漏题文' },
      { course: 'hs_required' },
    ]) {
      expect(parseCreateReferenceInput({ request_key: REQUEST_KEY, course_scope: 'hs_required', ...extra })).toBeNull()
    }
  })

  it('拒绝缺失/非法 UUID/非法课程口径/非对象', () => {
    expect(parseCreateReferenceInput({ request_key: REQUEST_KEY })).toBeNull()
    expect(parseCreateReferenceInput({ request_key: 'not-a-uuid', course_scope: 'hs_required' })).toBeNull()
    expect(parseCreateReferenceInput({ request_key: REQUEST_KEY, course_scope: 'hs_required_plus' })).toBeNull()
    expect(parseCreateReferenceInput(null)).toBeNull()
    expect(parseCreateReferenceInput([])).toBeNull()
    expect(parseCreateReferenceInput('create')).toBeNull()
  })
})

describe('parseLabelInput', () => {
  it('接受合法载荷并 trim 理由', () => {
    const parsed = parseLabelInput(labelInput({ reason: '  需要复核  ' }))
    expect(parsed).not.toBeNull()
    expect(parsed?.reason).toBe('需要复核')
    expect(parsed?.expected_version).toBe(0)
  })

  it('理由按 codepoint 计长：600 个 emoji 合法，601 拒绝；ASCII 同理', () => {
    expect(parseLabelInput(labelInput({ reason: '😀'.repeat(600) }))).not.toBeNull()
    expect(parseLabelInput(labelInput({ reason: '😀'.repeat(601) }))).toBeNull()
    expect(parseLabelInput(labelInput({ reason: 'x'.repeat(600) }))).not.toBeNull()
    expect(parseLabelInput(labelInput({ reason: ` ${'x'.repeat(600)} ` }))).not.toBeNull()
    expect(parseLabelInput(labelInput({ reason: 'x'.repeat(601) }))).toBeNull()
    expect(parseLabelInput(labelInput({ reason: ` ${'x'.repeat(601)} ` }))).toBeNull()
  })

  it('拒绝未知字段与客户端 phase/status/owner', () => {
    for (const extra of [
      { phase: 'blind' },
      { status: 'saved' },
      { owner_id: OWNER },
      { requested_count: 20 },
      { set_id: SET_ID },
      { source_title: '来源标题' },
      { metadata: { difficulty_score: 99 } },
    ]) {
      expect(parseLabelInput({ ...labelInput(), ...extra })).toBeNull()
    }
  })

  it('三个标志只接受严格布尔', () => {
    for (const name of ['contaminated', 'content_error', 'solution_conflict']) {
      for (const bad of [1, 0, 'true', 'false', null, undefined]) {
        expect(parseLabelInput({ ...labelInput(), [name]: bad })).toBeNull()
      }
    }
  })

  it('拒绝非法等级、版本、hash 与 ID', () => {
    expect(parseLabelInput(labelInput({ grade: 'medium ' }))).toBeNull()
    expect(parseLabelInput(labelInput({ grade: 'easy' }))).not.toBeNull()
    expect(parseLabelInput(labelInput({ expected_version: -1 }))).toBeNull()
    expect(parseLabelInput(labelInput({ expected_version: 1.5 }))).toBeNull()
    expect(parseLabelInput(labelInput({ expected_version: '1' }))).toBeNull()
    expect(parseLabelInput(labelInput({ content_hash: 'A'.repeat(64) }))).toBeNull()
    expect(parseLabelInput(labelInput({ content_hash: 'a'.repeat(63) }))).toBeNull()
    expect(parseLabelInput(labelInput({ content_hash: 'g'.repeat(64) }))).toBeNull()
    expect(parseLabelInput(labelInput({ entry_id: 'not-a-uuid' }))).toBeNull()
    expect(parseLabelInput(labelInput({ request_key: 'not-a-uuid' }))).toBeNull()
  })
})

describe('parseBlindQuestion', () => {
  it('接受 null 题干 + stem 图与纯图选项的空 text', () => {
    const value = {
      question_type: 'choice',
      course_scope: 'hs_required',
      stem_text: null,
      options: [
        { label: 'A', text: '' },
        { label: 'B', text: '' },
      ],
      answer_text: null,
      solution_text: null,
      notes_text: null,
      formulas: [],
      figures: [
        { artifact_id: UUID(0xf0), path: '题图 1', role: 'stem', option_label: null },
        { artifact_id: UUID(0xf1), path: '题图 2', role: 'stem', option_label: 'A' },
      ],
    }
    expect(parseBlindQuestion(value)).toEqual(value)
  })

  it('保留选项与图的显式 A–H 绑定，role 可为 null', () => {
    const value = question({
      options: [
        { label: 'A', text: '' },
        { label: null, text: '纯文字项' },
      ],
      figures: [
        { artifact_id: UUID(0xf0), path: '题图 1', role: null, option_label: null },
        { artifact_id: UUID(0xf1), path: '题图 2', role: 'solution', option_label: 'H' },
      ],
    })
    expect(parseBlindQuestion(value)).toEqual(value)
  })

  it('题目/选项/图任一层出现私有字段都拒绝', () => {
    for (const extra of [
      { metadata: { difficulty_score: 99 } },
      { source_title: 'LEAK_TITLE' },
      { source_url: 'https://invalid/LEAK_URL' },
      { difficulty_score: 99 },
      { model_snapshot: 'LEAK_MODEL' },
      { source_question_id: UUID(0x99) },
      { snapshot_id: UUID(0x98) },
      { owner_id: OWNER },
      { jwt: 'token' },
    ]) {
      expect(parseBlindQuestion({ ...question(), ...extra })).toBeNull()
    }
    expect(parseBlindQuestion({ ...question(), options: [{ label: 'A', text: '2', difficulty_score: 99 }] })).toBeNull()
    expect(parseBlindQuestion({
      ...question(),
      figures: [{ artifact_id: UUID(0xf0), path: '题图 1', role: 'stem', option_label: null, source_url: 'x' }],
    })).toBeNull()
  })

  it('拒绝非法题型、role、选项 label、artifact UUID 与非字符串公式', () => {
    expect(parseBlindQuestion(question({ question_type: 'single_choice' }))).toBeNull()
    expect(parseBlindQuestion(question({ figures: [{ artifact_id: UUID(0xf0), path: '题图 1', role: 'hint', option_label: null }] }))).toBeNull()
    expect(parseBlindQuestion(question({ options: [{ label: 'I', text: '2' }] }))).toBeNull()
    expect(parseBlindQuestion(question({ options: [{ label: 'A', text: 2 }] }))).toBeNull()
    expect(parseBlindQuestion(question({ figures: [{ artifact_id: 'not-a-uuid', path: '题图 1', role: 'stem', option_label: null }] }))).toBeNull()
    expect(parseBlindQuestion(question({ figures: [{ artifact_id: UUID(0xf0), path: 1, role: 'stem', option_label: null }] }))).toBeNull()
    expect(parseBlindQuestion(question({ formulas: [{ latex: 'x^2' }] }))).toBeNull()
    expect(parseBlindQuestion(question({ course_scope: 'university' }))).toBeNull()
    expect(parseBlindQuestion(null)).toBeNull()
  })
})

describe('parseReferenceResult', () => {
  it('接受 empty / partial / complete 三种一致结果', () => {
    expect(parseReferenceResult(result({
      result_status: 'empty',
      available_count: 0,
      actual_count: 0,
      shortfall_count: 20,
      reference_set: null,
    }))).not.toBeNull()
    expect(parseReferenceResult(result())).not.toBeNull()
    expect(parseReferenceResult(result({
      result_status: 'complete',
      available_count: 20,
      actual_count: 20,
      shortfall_count: 0,
      reference_set: summary({ available_count: 20, actual_count: 20, shortfall_count: 0 }),
    }))).not.toBeNull()
    expect(parseReferenceResult(result({
      result_status: 'complete',
      available_count: 25,
      actual_count: 20,
      shortfall_count: 0,
      reference_set: summary({ available_count: 25, actual_count: 20, shortfall_count: 0 }),
    }))).not.toBeNull()
  })

  it('拒绝状态、实际数与缺口矛盾', () => {
    expect(parseReferenceResult(result({ result_status: 'complete' }))).toBeNull()
    expect(parseReferenceResult(result({ actual_count: 6 }))).toBeNull()
    expect(parseReferenceResult(result({ shortfall_count: 12 }))).toBeNull()
    expect(parseReferenceResult(result({ available_count: 6, actual_count: 6, shortfall_count: 14 }))).toBeNull()
    expect(parseReferenceResult(result({
      result_status: 'empty',
      available_count: 0,
      actual_count: 0,
      shortfall_count: 20,
      reference_set: summary({ available_count: 0, actual_count: 1 }),
    }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: null }))).toBeNull()
    expect(parseReferenceResult(result({ requested_count: 19 }))).toBeNull()
  })

  it('拒绝负数、小数、超出 safe integer 的计数', () => {
    for (const bad of [-1, 1.5, Number.MAX_SAFE_INTEGER + 1, '7', null]) {
      expect(parseReferenceResult(result({ available_count: bad }))).toBeNull()
      expect(parseReferenceResult(result({ actual_count: bad }))).toBeNull()
    }
    expect(parseReferenceResult(result({ shortfall_count: -1 }))).toBeNull()
  })

  it('六轴必须完整、按固定顺序且不重复', () => {
    const swapped = coverageRows()
    const first = swapped[0]
    const second = swapped[1]
    swapped[0] = second
    swapped[1] = first
    expect(parseReferenceResult(result({ reference_set: summary({ coverage: swapped }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ coverage: coverageRows().slice(0, 5) }) }))).toBeNull()
    expect(parseReferenceResult(result({
      reference_set: summary({ coverage: [coverage({ axis: 'question_type' }), ...coverageRows().slice(0, 5)] }),
    }))).toBeNull()
  })

  it('覆盖层计数与未知数必须自洽且不超过题量', () => {
    expect(parseReferenceResult(result({
      reference_set: summary({ coverage: coverageRows([{ covered_strata_count: 0, uncovered_strata_count: 0 }]) }),
    }))).toBeNull()
    expect(parseReferenceResult(result({
      reference_set: summary({ coverage: coverageRows([{ unknown_sample_count: 8, unknown_candidate_count: 7 }]) }),
    }))).toBeNull()
    expect(parseReferenceResult(result({
      reference_set: summary({ coverage: coverageRows([{ unknown_candidate_count: 8 }]) }),
    }))).toBeNull()
  })

  it('外层计数必须与 reference_set 完全一致', () => {
    expect(parseReferenceResult(result({ reference_set: summary({ available_count: 8, actual_count: 7 }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ shortfall_count: 12 }) }))).toBeNull()
  })

  it('拒绝任意层私有字段与非法标量', () => {
    for (const extra of [
      { owner_id: OWNER },
      { seed: 'b'.repeat(64) },
      { source_title: 'LEAK_TITLE' },
      { model_snapshot: 'LEAK_MODEL' },
    ]) {
      expect(parseReferenceResult({ ...result(), ...extra })).toBeNull()
      expect(parseReferenceResult(result({ reference_set: summary(extra) }))).toBeNull()
    }
    expect(parseReferenceResult(result({ reference_set: summary({ coverage: [coverage({ owner_id: OWNER }), ...coverageRows().slice(1)] }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ id: 'not-a-uuid' }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ content_hash: 'A'.repeat(64) }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ purpose: 'calibration' }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ sampling_version: 'reference-v2' }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ created_at: 1 }) }))).toBeNull()
    expect(parseReferenceResult(result({ reference_set: summary({ coverage: 'six' }) }))).toBeNull()
  })
})

describe('parseReferenceView', () => {
  it('接受无标签与带最新标签的详情', () => {
    expect(parseReferenceView(view())).not.toBeNull()
    const labelled = view({
      entries: [entry({ latest_label: labelView({ version: 1, grade: 'hard' }), label_version: 1 })],
      progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 1, review_required: 0 },
    })
    expect(parseReferenceView(labelled)).not.toBeNull()
  })

  it('拒绝条目数与题量、进度总数矛盾', () => {
    expect(parseReferenceView(view({
      reference_set: summary({ available_count: 2, actual_count: 2, shortfall_count: 18 }),
    }))).toBeNull()
    expect(parseReferenceView(view({
      progress: { total: 2, reviewed: 0, unreviewed: 2, usable_development: 0, review_required: 0 },
    }))).toBeNull()
  })

  it('拒绝序号跳号、重复与重复 entry ID', () => {
    expect(parseReferenceView(view({ entries: [entry({ position: 2 })] }))).toBeNull()
    expect(parseReferenceView(view({
      reference_set: summary({ available_count: 2, actual_count: 2, shortfall_count: 18 }),
      progress: { total: 2, reviewed: 0, unreviewed: 2, usable_development: 0, review_required: 0 },
      entries: [entry(), entry({ id: ENTRY_B, position: 1 })],
    }))).toBeNull()
    expect(parseReferenceView(view({
      reference_set: summary({ available_count: 2, actual_count: 2, shortfall_count: 18 }),
      progress: { total: 2, reviewed: 0, unreviewed: 2, usable_development: 0, review_required: 0 },
      entries: [entry(), entry({ position: 2 })],
    }))).toBeNull()
  })

  it('拒绝课程口径不一致、游标与最新标签不一致、进度与标签不一致', () => {
    expect(parseReferenceView(view({ entries: [entry({ question: question({ course_scope: 'hs_required_plus_selective' }) })] }))).toBeNull()
    expect(parseReferenceView(view({ entries: [entry({ latest_label: labelView({ version: 2 }), label_version: 1 })] }))).toBeNull()
    expect(parseReferenceView(view({ entries: [entry({ latest_label: labelView({ version: 1 }), label_version: 1 })] }))).toBeNull()
    expect(parseReferenceView(view({
      entries: [entry({
        latest_label: labelView({ version: 1, grade: 'uncertain', exclusion_reasons: ['uncertain'], disposition: 'review_required' }),
        label_version: 1,
      })],
      progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 1, review_required: 0 },
    }))).toBeNull()
  })

  it('拒绝任意层私有字段', () => {
    expect(parseReferenceView({ ...view(), owner_id: OWNER })).toBeNull()
    expect(parseReferenceView(view({ entries: [entry({ snapshot_id: UUID(0x98) })] }))).toBeNull()
    expect(parseReferenceView(view({ entries: [entry({ source_question_id: UUID(0x99) })] }))).toBeNull()
    expect(parseReferenceView(view({ progress: { ...progress(), total: 1, reviewed: 0, unreviewed: 1, usable_development: 0, review_required: 0, owner_id: OWNER } }))).toBeNull()
  })
})

describe('parseLabelResult', () => {
  it('接受一致的标注回执', () => {
    expect(parseLabelResult(labelResult())).not.toBeNull()
    expect(parseLabelResult(labelResult({
      label: labelView({ grade: 'uncertain', exclusion_reasons: ['uncertain'], disposition: 'review_required' }),
      progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 0, review_required: 1 },
    }))).not.toBeNull()
    // 2 题批次只审完首题的合法回执：reviewed+unreviewed=total、usable+required=reviewed 均成立。
    expect(parseLabelResult(labelResult({
      progress: { total: 2, reviewed: 1, unreviewed: 1, usable_development: 1, review_required: 0 },
    }))).not.toBeNull()
  })

  it('拒绝版本 0、非 blind 阶段、非法等级与排除顺序', () => {
    expect(parseLabelResult(labelResult({ label: labelView({ version: 0 }) }))).toBeNull()
    expect(parseLabelResult(labelResult({ label: labelView({ phase: 'first' }) }))).toBeNull()
    expect(parseLabelResult(labelResult({ label: labelView({ grade: 'easy ' }) }))).toBeNull()
    expect(parseLabelResult(labelResult({
      label: labelView({ contaminated: true, exclusion_reasons: ['contaminated', 'uncertain'], disposition: 'review_required', grade: 'uncertain' }),
    }))).toBeNull()
    expect(parseLabelResult(labelResult({
      label: labelView({ contaminated: true, exclusion_reasons: ['contaminated'], disposition: 'usable_development' }),
    }))).toBeNull()
  })

  it('拒绝非严格布尔、进度矛盾与非法 hash/ID', () => {
    expect(parseLabelResult(labelResult({ label: labelView({ contaminated: 1 }) }))).toBeNull()
    expect(parseLabelResult(labelResult({ progress: { total: 2, reviewed: 1, unreviewed: 0, usable_development: 1, review_required: 0 } }))).toBeNull()
    expect(parseLabelResult(labelResult({ progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 0, review_required: 0 } }))).toBeNull()
    expect(parseLabelResult(labelResult({ content_hash: 'a'.repeat(63) }))).toBeNull()
    expect(parseLabelResult(labelResult({ set_id: 'not-a-uuid' }))).toBeNull()
  })

  it('拒绝回执里的私有字段', () => {
    for (const extra of [{ input_hash: HASH }, { request_key: REQUEST_KEY }, { result_json: {} }, { owner_id: OWNER }]) {
      expect(parseLabelResult(labelResult({ label: labelView(extra) }))).toBeNull()
      expect(parseLabelResult({ ...labelResult(), ...extra })).toBeNull()
    }
  })
})

describe('parseReferenceList', () => {
  it('接受分页列表并拒绝页大小越界', () => {
    expect(parseReferenceList(list())).not.toBeNull()
    expect(parseReferenceList(list({ page_size: 100, items: [summary()] }))).not.toBeNull()
    expect(parseReferenceList(list({ page: 0 }))).toBeNull()
    expect(parseReferenceList(list({ page_size: 0 }))).toBeNull()
    expect(parseReferenceList(list({ page_size: 101 }))).toBeNull()
    expect(parseReferenceList(list({ total: -1 }))).toBeNull()
  })

  it('拒绝条目数超过 page_size/total 或重复 ID', () => {
    expect(parseReferenceList(list({ items: [summary()], total: 0 }))).toBeNull()
    expect(parseReferenceList(list({
      items: [summary(), summary({ id: UUID(0xc2) })],
      total: 1,
    }))).toBeNull()
    expect(parseReferenceList(list({ items: [summary(), summary()], total: 2 }))).toBeNull()
  })

  it('拒绝任意层私有字段', () => {
    expect(parseReferenceList({ ...list(), owner_id: OWNER })).toBeNull()
    expect(parseReferenceList(list({ items: [summary({ seed: 'b'.repeat(64) })] }))).toBeNull()
  })
})

describe('reference API contract', () => {
  afterEach(() => vi.restoreAllMocks())

  const createBody = { request_key: REQUEST_KEY, course_scope: 'hs_required' as const }

  it('createReferenceSet 固定路径/body/signal，并绑定课程口径', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: result() })
    const controller = new AbortController()
    await expect(createReferenceSet(createBody, controller.signal)).resolves.toEqual(result())
    expect(post).toHaveBeenCalledWith('/difficulty-calibration/sets', createBody, { signal: controller.signal })
    expect(post).toHaveBeenCalledTimes(1)

    post.mockResolvedValueOnce({ data: result({ reference_set: summary({ course_scope: 'hs_required_plus_selective' }) }) })
    await expect(createReferenceSet(createBody)).rejects.toThrow('参考批次响应无效')
  })

  it('createReferenceSet 对非法响应失败且不自动重试', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { result_status: 'partial' } })
    await expect(createReferenceSet(createBody)).rejects.toThrow('参考批次响应无效')
    expect(post).toHaveBeenCalledTimes(1)

    post.mockReset()
    post.mockRejectedValue(new Error('network down'))
    await expect(createReferenceSet(createBody)).rejects.toThrow('network down')
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('listReferenceSets 固定 params/signal 并绑定页码', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: list({ page: 2, page_size: 20 }) })
    const controller = new AbortController()
    await expect(listReferenceSets(2, 20, controller.signal)).resolves.toEqual(list({ page: 2, page_size: 20 }))
    expect(get).toHaveBeenCalledWith('/difficulty-calibration/sets', {
      params: { page: 2, page_size: 20 },
      signal: controller.signal,
    })

    get.mockResolvedValueOnce({ data: list({ page: 1 }) })
    await expect(listReferenceSets(2, 20)).rejects.toThrow('参考列表响应无效')
    get.mockResolvedValueOnce({ data: list({ page_size: 10 }) })
    await expect(listReferenceSets(2, 20)).rejects.toThrow('参考列表响应无效')
  })

  it('getReferenceSet 固定路径/signal 并绑定 id；非法 id 不发请求', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: view() })
    const controller = new AbortController()
    await expect(getReferenceSet(SET_ID, controller.signal)).resolves.toEqual(view())
    expect(get).toHaveBeenCalledWith(`/difficulty-calibration/sets/${SET_ID}`, { signal: controller.signal })

    get.mockResolvedValueOnce({ data: view({ reference_set: summary({ id: UUID(0xc2) }) }) })
    await expect(getReferenceSet(SET_ID)).rejects.toThrow('参考详情响应无效')

    get.mockClear()
    await expect(getReferenceSet('not-a-uuid')).rejects.toThrow('参考批次ID无效')
    expect(get).not.toHaveBeenCalled()
  })

  it('saveReferenceLabel 固定路径/body/signal 并绑定 set/entry/hash/version+1', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: labelResult() })
    const body = {
      request_key: REQUEST_KEY,
      entry_id: ENTRY_A,
      content_hash: HASH,
      expected_version: 1,
      grade: 'hard' as const,
      reason: '第二次已核对课程',
      contaminated: false,
      content_error: false,
      solution_conflict: false,
    }
    const controller = new AbortController()
    await expect(saveReferenceLabel(SET_ID, body, controller.signal)).resolves.toEqual(labelResult())
    expect(post).toHaveBeenCalledWith(`/difficulty-calibration/sets/${SET_ID}/labels`, body, { signal: controller.signal })

    post.mockResolvedValueOnce({ data: labelResult({ label: labelView({ version: 3 }) }) })
    await expect(saveReferenceLabel(SET_ID, body)).rejects.toThrow('人工标注响应无效')
    post.mockResolvedValueOnce({ data: labelResult({ set_id: UUID(0xc2) }) })
    await expect(saveReferenceLabel(SET_ID, body)).rejects.toThrow('人工标注响应无效')
    post.mockResolvedValueOnce({ data: labelResult({ entry_id: ENTRY_B }) })
    await expect(saveReferenceLabel(SET_ID, body)).rejects.toThrow('人工标注响应无效')
    post.mockResolvedValueOnce({ data: labelResult({ content_hash: 'b'.repeat(64) }) })
    await expect(saveReferenceLabel(SET_ID, body)).rejects.toThrow('人工标注响应无效')
  })

  it('saveReferenceLabel 网络失败只发一次，不自动换键重试', async () => {
    const post = vi.spyOn(api, 'post').mockRejectedValue(new Error('timeout'))
    await expect(saveReferenceLabel(SET_ID, {
      request_key: REQUEST_KEY,
      entry_id: ENTRY_A,
      content_hash: HASH,
      expected_version: 0,
      grade: 'uncertain',
      reason: '首次判断未定',
      contaminated: false,
      content_error: false,
      solution_conflict: false,
    })).rejects.toThrow('timeout')
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('referenceFigureUrl 只拼固定路径并拒绝非法 UUID', () => {
    expect(referenceFigureUrl(SET_ID, ENTRY_A, UUID(0xf0)))
      .toBe(`/api/v1/difficulty-calibration/sets/${SET_ID}/entries/${ENTRY_A}/figures/${UUID(0xf0)}`)
    expect(() => referenceFigureUrl(SET_ID, 'not-a-uuid', UUID(0xf0))).toThrow('参考图片ID无效')
    expect(() => referenceFigureUrl(SET_ID, ENTRY_A, 'not-a-uuid')).toThrow('参考图片ID无效')
    expect(() => referenceFigureUrl('not-a-uuid', ENTRY_A, UUID(0xf0))).toThrow('参考批次ID无效')
  })
})
