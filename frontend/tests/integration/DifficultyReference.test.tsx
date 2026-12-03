// 模块职责：参考批次页面与分次盲审的真实 HTTP 交互（MSW 局部覆盖，不依赖来源题 handler）。

import type { ReactElement } from 'react'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it, vi } from 'vitest'

import { ReferencePage } from '@/features/difficulty-reference/ReferencePage'
import { ReferenceReview } from '@/features/difficulty-reference/ReferenceReview'
import { decodePending, encodePending, recoveryKey } from '@/features/difficulty-reference/recovery'
import type {
  BlindEntryView,
  CoverageAxis,
  LabelInput,
  LabelView,
  ReferenceSummary,
  ReferenceView,
} from '@/features/difficulty-reference/types'
import { parseLabelInput } from '@/features/difficulty-reference/validation'
import { renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const SETS = `${BASE}/difficulty-calibration/sets`
const OWNER = '00000000-0000-0000-0000-0000000000a1'
const OTHER_OWNER = '00000000-0000-0000-0000-0000000000a2'
// Emulate the root layout; the live composer identity and its rechecks remain MSW-controlled.
const render = (ui: ReactElement) => renderWithAuth(ui, { ...testRegularUser, id: OWNER })
const SET_ID = '00000000-0000-0000-0000-0000000000c1'
const OTHER_SET = '00000000-0000-0000-0000-0000000000c2'
const ENTRY_ID = '00000000-0000-0000-0000-0000000000e1'
const CONTENT_HASH = 'a'.repeat(64)
const CREATED_AT = '2026-11-14T00:00:00Z'
const AXES: CoverageAxis[] = ['question_type', 'knowledge', 'figures', 'multipart', 'source', 'raw_score']

const STEM_1 = '第 1 题：独立题干'
const STEM_2 = '第 2 题：独立题干'

function summary(overrides: Partial<ReferenceSummary> = {}): ReferenceSummary {
  return {
    id: SET_ID,
    course_scope: 'hs_required',
    purpose: 'development',
    sampling_version: 'reference-v1',
    content_hash: CONTENT_HASH,
    created_at: CREATED_AT,
    requested_count: 20,
    available_count: 7,
    actual_count: 7,
    shortfall_count: 13,
    coverage: AXES.map((axis) => ({
      axis,
      candidate_strata_count: 2,
      covered_strata_count: 1,
      uncovered_strata_count: 1,
      unknown_candidate_count: 0,
      unknown_sample_count: 0,
    })),
    ...overrides,
  }
}

function partialResult() {
  return {
    requested_count: 20,
    available_count: 7,
    actual_count: 7,
    shortfall_count: 13,
    result_status: 'partial' as const,
    reference_set: summary(),
  }
}

function label(version: number, overrides: Partial<LabelView> = {}): LabelView {
  return {
    id: `00000000-0000-0000-0000-0000000001${String(version).padStart(2, '0')}`,
    version,
    phase: 'blind',
    grade: 'hard',
    reason: '第二次已核对课程',
    contaminated: false,
    content_error: false,
    solution_conflict: false,
    exclusion_reasons: [],
    disposition: 'usable_development',
    created_at: CREATED_AT,
    ...overrides,
  }
}

function entry(position: number, overrides: Partial<BlindEntryView> = {}): BlindEntryView {
  return {
    id: position === 1 ? ENTRY_ID : `00000000-0000-0000-0000-${String(position).padStart(12, '0')}`,
    position,
    label_version: 0,
    latest_label: null,
    question: {
      question_type: 'choice',
      course_scope: 'hs_required',
      stem_text: `第 ${position} 题：独立题干`,
      options: [
        { label: 'A', text: '' },
        { label: 'B', text: '选项 B 的普通文本' },
      ],
      answer_text: 'x=1',
      solution_text: '代入验证。',
      notes_text: null,
      formulas: [],
      figures: [
        {
          artifact_id: `00000000-0000-0000-0000-000000000f${String(position).padStart(2, '0')}`,
          path: '题图 1',
          role: 'stem',
          option_label: null,
        },
        {
          artifact_id: `00000000-0000-0000-0000-000000000e${String(position).padStart(2, '0')}`,
          path: '题图 2',
          role: 'stem',
          option_label: 'A',
        },
      ],
    },
    ...overrides,
  }
}

function detail(entries: BlindEntryView[] = [entry(1)]): ReferenceView {
  const reviewed = entries.filter(
    (item): item is BlindEntryView & { latest_label: LabelView } => item.latest_label !== null,
  )
  return {
    reference_set: summary({
      actual_count: entries.length,
      available_count: entries.length,
      shortfall_count: 20 - entries.length,
    }),
    progress: {
      total: entries.length,
      reviewed: reviewed.length,
      unreviewed: entries.length - reviewed.length,
      usable_development: reviewed.filter((item) => item.latest_label.disposition === 'usable_development').length,
      review_required: reviewed.filter((item) => item.latest_label.disposition === 'review_required').length,
    },
    entries,
  }
}

const firstLabelBody = {
  request_key: '00000000-0000-0000-0000-0000000000b1',
  entry_id: ENTRY_ID,
  content_hash: CONTENT_HASH,
  expected_version: 0,
  grade: 'uncertain' as const,
  reason: '首次判断未定',
  contaminated: false,
  content_error: false,
  solution_conflict: false,
}

beforeEach(() => {
  window.sessionStorage.clear()
  window.history.replaceState({}, '', '/')
  server.use(
    http.get(`${BASE}/paper-composer/identity`, () => HttpResponse.json({ user_id: OWNER, role: 'user' })),
    http.get(SETS, () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })),
    http.get(`${SETS}/${SET_ID}`, () => HttpResponse.json(detail())),
  )
})

async function chooseCourseAndCreate() {
  const create = await screen.findByRole('button', { name: '建立约20题参考批次' })
  fireEvent.click(screen.getByRole('radio', { name: '仅必修' }))
  await waitFor(() => expect(create).toBeEnabled())
  fireEvent.click(create)
  return create
}

it('两个课程初始未选，empty 不建批，双击只发一次创建', async () => {
  const bodies: unknown[] = []
  server.use(
    http.post(SETS, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({
        requested_count: 20,
        available_count: 0,
        actual_count: 0,
        shortfall_count: 20,
        result_status: 'empty',
        reference_set: null,
      })
    }),
  )

  render(<ReferencePage />)
  const create = await screen.findByRole('button', { name: '建立约20题参考批次' })
  expect(screen.getAllByRole('radio')).toHaveLength(2)
  for (const radio of screen.getAllByRole('radio')) expect(radio).not.toBeChecked()
  expect(create).toBeDisabled()

  fireEvent.click(screen.getByRole('radio', { name: '仅必修' }))
  await waitFor(() => expect(create).toBeEnabled())
  fireEvent.click(create)
  fireEvent.click(create)

  await waitFor(() => expect(bodies).toHaveLength(1))
  expect(bodies[0]).toMatchObject({ course_scope: 'hs_required' })
  expect(screen.queryByRole('link', { name: /开始本人盲审/ })).not.toBeInTheDocument()
})

it('创建响应丢失后刷新用同一请求恢复，核对才重发且键与载荷不变', async () => {
  const bodies: unknown[] = []
  let posts = 0
  server.use(
    http.post(SETS, async ({ request }) => {
      posts += 1
      bodies.push(await request.json())
      if (posts === 1) return HttpResponse.error()
      return HttpResponse.json(partialResult())
    }),
  )

  const first = render(<ReferencePage />)
  await chooseCourseAndCreate()
  await screen.findByRole('button', { name: '核对上次提交' })
  expect(posts).toBe(1)

  first.unmount()
  render(<ReferencePage />)
  await screen.findByRole('button', { name: '核对上次提交' })
  expect(posts).toBe(1)

  fireEvent.click(screen.getByRole('button', { name: '核对上次提交' }))
  expect(await screen.findByText('实际 7 / 目标 20，缺口 13')).toBeInTheDocument()
  expect(bodies).toHaveLength(2)
  expect(bodies[1]).toEqual(bodies[0])
  expect(await screen.findByRole('link', { name: /开始本人盲审/ })).toHaveAttribute(
    'href',
    `/difficulty-calibration/${SET_ID}`,
  )
})

it('详情新版本优先于待提交旧版本，核对只按原载荷发送且不改当前表单', async () => {
  const current = label(2)
  const bodies: unknown[] = []
  server.use(
    http.get(`${SETS}/${SET_ID}`, () =>
      HttpResponse.json(detail([entry(1, { latest_label: current, label_version: 2 })])),
    ),
    http.post(`${SETS}/${SET_ID}/labels`, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({
        set_id: SET_ID,
        entry_id: ENTRY_ID,
        content_hash: CONTENT_HASH,
        label: label(1, {
          grade: 'uncertain',
          reason: '首次判断未定',
          exclusion_reasons: ['uncertain'],
          disposition: 'review_required',
        }),
        progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 0, review_required: 1 },
      })
    }),
  )
  window.sessionStorage.setItem(
    recoveryKey(OWNER),
    encodePending({ owner_id: OWNER, kind: 'label', set_id: SET_ID, body: firstLabelBody }),
  )

  render(<ReferenceReview setId={SET_ID} />)
  expect(await screen.findByText('当前修订 2')).toBeInTheDocument()
  expect(screen.getByRole('radio', { name: '困难' })).toBeChecked()
  expect(screen.getByDisplayValue('第二次已核对课程')).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: '核对上次提交' }))
  await waitFor(() =>
    expect(screen.queryByRole('button', { name: '核对上次提交' })).not.toBeInTheDocument(),
  )
  expect(bodies).toHaveLength(1)
  expect(bodies[0]).toEqual(firstLabelBody)
  expect(screen.getByText('当前修订 2')).toBeInTheDocument()
  expect(screen.getByDisplayValue('第二次已核对课程')).toBeInTheDocument()
})

it('保存遇到 409 保留草稿与待提交键，不自动重发', async () => {
  const bodies: Array<Record<string, unknown>> = []
  server.use(
    http.get(`${SETS}/${SET_ID}`, () =>
      HttpResponse.json(detail([entry(1, { latest_label: label(2), label_version: 2 })])),
    ),
    http.post(`${SETS}/${SET_ID}/labels`, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>)
      return HttpResponse.json(
        { detail: { code: 'VERSION_CONFLICT', message: '标注版本已变化' } },
        { status: 409 },
      )
    }),
  )

  render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText(STEM_1)
  const reason = screen.getByRole('textbox', { name: /理由/ })
  fireEvent.change(reason, { target: { value: '保持草稿的理由' } })
  fireEvent.click(screen.getByRole('radio', { name: '困难' }))
  fireEvent.click(screen.getByRole('button', { name: '保存本题标注' }))

  expect(await screen.findByText(/标注版本已变化/)).toBeInTheDocument()
  await waitFor(() => expect(bodies).toHaveLength(1))
  expect(bodies[0]).toMatchObject({ expected_version: 2, reason: '保持草稿的理由', grade: 'hard' })
  expect(screen.getByDisplayValue('保持草稿的理由')).toBeInTheDocument()
  // 未解决 pending 前不得换 key 新发；恢复合同要求继续持有原 key。
  const pending = decodePending(window.sessionStorage.getItem(recoveryKey(OWNER)) ?? '', OWNER)
  expect(pending?.kind).toBe('label')
  expect(pending?.kind === 'label' ? pending.body : null).toEqual(bodies[0])
  expect(bodies).toHaveLength(1)
})

it('身份切换期间清空旧题文，且不把旧 owner 待办写给新身份', async () => {
  const writes: string[] = []
  let releaseIdentity: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    releaseIdentity = resolve
  })
  let identityStarted = false
  window.sessionStorage.setItem(
    recoveryKey(OWNER),
    encodePending({ owner_id: OWNER, kind: 'label', set_id: SET_ID, body: firstLabelBody }),
  )

  const view = render(<ReferenceReview setId={SET_ID} />)
  expect(await screen.findByText(STEM_1)).toBeInTheDocument()

  server.use(
    http.get(`${BASE}/paper-composer/identity`, async () => {
      identityStarted = true
      await gate
      return HttpResponse.json({ user_id: OTHER_OWNER, role: 'user' })
    }),
    http.get(`${SETS}/${OTHER_SET}`, () =>
      HttpResponse.json(
        { detail: { code: 'RESOURCE_NOT_FOUND', message: '资源不存在' } },
        { status: 404 },
      ),
    ),
    http.post(`${SETS}/${SET_ID}/labels`, () => {
      writes.push('label')
      return HttpResponse.json({}, { status: 500 })
    }),
    http.post(SETS, () => {
      writes.push('create')
      return HttpResponse.json({}, { status: 500 })
    }),
  )

  try {
    view.rerender(<ReferenceReview setId={OTHER_SET} />)
    await waitFor(() => expect(identityStarted).toBe(true))
    await waitFor(() => expect(screen.queryByText(STEM_1)).not.toBeInTheDocument())
    expect(screen.queryByRole('button', { name: '核对上次提交' })).not.toBeInTheDocument()

    releaseIdentity()
    expect(await screen.findByText(/不存在/)).toBeInTheDocument()
    expect(writes).toHaveLength(0)
  } finally {
    releaseIdentity()
  }
})

it('本地存储不可用时仍以内存保留待核对请求，并提示不能跨刷新恢复', async () => {
  const bodies: unknown[] = []
  server.use(
    http.post(SETS, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.error()
    }),
  )
  const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new Error('storage disabled')
  })

  try {
    render(<ReferencePage />)
    await chooseCourseAndCreate()
    expect(await screen.findByRole('button', { name: '核对上次提交' })).toBeInTheDocument()
    expect(bodies).toHaveLength(1)
    expect(await screen.findByText(/不能跨刷新/)).toBeInTheDocument()
  } finally {
    setItem.mockRestore()
  }
})

it('七题批次只显示当前题，切题后旧题文消失且无来源按钮或私字段', async () => {
  const entries = Array.from({ length: 7 }, (_, index) => entry(index + 1))
  server.use(http.get(`${SETS}/${SET_ID}`, () => HttpResponse.json(detail(entries))))

  render(<ReferenceReview setId={SET_ID} />)
  expect(await screen.findByText(STEM_1)).toBeInTheDocument()
  for (let position = 2; position <= 7; position += 1) {
    expect(screen.queryByText(`第 ${position} 题：独立题干`)).not.toBeInTheDocument()
  }
  expect(screen.getByAltText('选项 A 配图')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /来源|原题|查看原题/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/difficulty_score|source_question_id|LEAK_/)).not.toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: /下一题|后一题/ }))
  expect(await screen.findByText(STEM_2)).toBeInTheDocument()
  expect(screen.queryByText(STEM_1)).not.toBeInTheDocument()
})


it('409 后显式读取当前修订，取消保留原键，二次确认才用新键与当前版本提交', async () => {
  const bodies: LabelInput[] = []
  let current = detail([entry(1, { label_version: 2, latest_label: label(2) })])
  const refreshed = detail([entry(1, { label_version: 3, latest_label: label(3) })])
  server.use(
    http.get(`${SETS}/${SET_ID}`, () => HttpResponse.json(current)),
    http.post(`${SETS}/${SET_ID}/labels`, async ({ request }) => {
      const body = parseLabelInput(await request.json())
      if (!body) throw new Error('组件发送非法标注载荷')
      bodies.push(body)
      if (bodies.length === 1) {
        return HttpResponse.json(
          { error: { code: 'VERSION_CONFLICT', message: '标注版本已变化' } },
          { status: 409 },
        )
      }
      return HttpResponse.json({
        set_id: SET_ID,
        entry_id: ENTRY_ID,
        content_hash: CONTENT_HASH,
        label: label(4),
        progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 1, review_required: 0 },
      })
    }),
  )
  sessionStorage.setItem(
    recoveryKey(OWNER),
    encodePending({ owner_id: OWNER, kind: 'label', set_id: SET_ID, body: firstLabelBody }),
  )

  render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText('当前修订 2')
  fireEvent.click(screen.getByRole('button', { name: '核对上次提交' }))
  await screen.findByText(/标注版本已变化/)
  expect(bodies).toHaveLength(1)

  current = refreshed
  fireEvent.click(screen.getByRole('button', { name: '读取当前修订（保留草稿）' }))
  await screen.findByText('当前修订 3')
  fireEvent.click(screen.getByRole('button', { name: '按当前修订准备新请求' }))
  await screen.findByRole('button', { name: '确认用新键提交当前草稿' })
  fireEvent.click(screen.getByRole('button', { name: '取消，保留原请求' }))
  expect(screen.queryByRole('button', { name: '确认用新键提交当前草稿' })).not.toBeInTheDocument()
  expect(decodePending(sessionStorage.getItem(recoveryKey(OWNER)) ?? '', OWNER)).toMatchObject({
    kind: 'label',
    body: { request_key: firstLabelBody.request_key },
  })
  expect(bodies).toHaveLength(1)

  fireEvent.click(screen.getByRole('button', { name: '按当前修订准备新请求' }))
  fireEvent.click(await screen.findByRole('button', { name: '确认用新键提交当前草稿' }))
  await screen.findByText(/已保存修订 4/)
  expect(bodies).toHaveLength(2)
  expect(bodies[1]).toMatchObject({
    entry_id: ENTRY_ID,
    content_hash: CONTENT_HASH,
    expected_version: 3,
    grade: 'hard',
    reason: '第二次已核对课程',
  })
  expect(bodies[1].request_key).not.toBe(firstLabelBody.request_key)
  expect(decodePending(sessionStorage.getItem(recoveryKey(OWNER)) ?? '', OWNER)).toBeNull()
})

it('保存成功后应用回执并刷新，重挂载不再发送', async () => {
  const bodies: LabelInput[] = []
  let current = detail([entry(1, { label_version: 2, latest_label: label(2) })])
  server.use(
    http.get(`${SETS}/${SET_ID}`, () => HttpResponse.json(current)),
    http.post(`${SETS}/${SET_ID}/labels`, async ({ request }) => {
      const body = parseLabelInput(await request.json())
      if (!body) throw new Error('组件发送非法标注载荷')
      bodies.push(body)
      const nextLabel = label(3)
      current = detail([entry(1, { label_version: 3, latest_label: nextLabel })])
      return HttpResponse.json({
        set_id: SET_ID,
        entry_id: ENTRY_ID,
        content_hash: CONTENT_HASH,
        label: nextLabel,
        progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 1, review_required: 0 },
      })
    }),
  )

  const first = render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText('当前修订 2')
  fireEvent.click(screen.getByRole('button', { name: '保存本题标注' }))
  await screen.findByText(/已保存修订 3/)
  expect(bodies).toHaveLength(1)
  expect(bodies[0]).toMatchObject({ expected_version: 2, grade: 'hard', reason: '第二次已核对课程' })
  first.unmount()

  render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText('当前修订 3')
  await waitFor(() => expect(bodies).toHaveLength(1))
})

it('标注响应丢失后同键恢复；GET 新版本优先，旧回执不倒灌编辑草稿', async () => {
  const bodies: LabelInput[] = []
  server.use(
    http.get(`${SETS}/${SET_ID}`, () =>
      HttpResponse.json(detail([entry(1, { label_version: 3, latest_label: label(3) })])),
    ),
    http.post(`${SETS}/${SET_ID}/labels`, async ({ request }) => {
      const body = parseLabelInput(await request.json())
      if (!body) throw new Error('组件发送非法标注载荷')
      bodies.push(body)
      if (bodies.length === 1) return HttpResponse.error()
      return HttpResponse.json({
        set_id: SET_ID,
        entry_id: ENTRY_ID,
        content_hash: CONTENT_HASH,
        label: label(1, {
          grade: 'uncertain',
          reason: '首次判断未定',
          exclusion_reasons: ['uncertain'],
          disposition: 'review_required',
        }),
        progress: { total: 1, reviewed: 1, unreviewed: 0, usable_development: 0, review_required: 1 },
      })
    }),
  )
  sessionStorage.setItem(
    recoveryKey(OWNER),
    encodePending({ owner_id: OWNER, kind: 'label', set_id: SET_ID, body: firstLabelBody }),
  )

  render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText('当前修订 3')
  fireEvent.click(screen.getByRole('button', { name: '核对上次提交' }))
  await screen.findByText(/操作结果尚未确认/)
  expect(bodies).toHaveLength(1)
  expect(decodePending(sessionStorage.getItem(recoveryKey(OWNER)) ?? '', OWNER)).toMatchObject({
    body: { request_key: firstLabelBody.request_key },
  })

  fireEvent.change(screen.getByRole('textbox', { name: /理由/ }), { target: { value: '我的新草稿' } })
  fireEvent.click(screen.getByRole('button', { name: '核对上次提交' }))
  await screen.findByText(/原请求已核对，当前修订较新/)
  expect(bodies).toHaveLength(2)
  expect(bodies[1]).toEqual(bodies[0])
  expect(screen.getByText('当前修订 3')).toBeInTheDocument()
  expect(screen.getByRole('textbox', { name: /理由/ })).toHaveValue('我的新草稿')
  expect(decodePending(sessionStorage.getItem(recoveryKey(OWNER)) ?? '', OWNER)).toBeNull()
})

it('focus 身份复核成功时保留草稿与正文，不重复提交', async () => {
  let posts = 0
  server.use(
    http.get(`${SETS}/${SET_ID}`, () =>
      HttpResponse.json(detail([entry(1, { label_version: 2, latest_label: label(2) })])),
    ),
    http.post(`${SETS}/${SET_ID}/labels`, () => {
      posts += 1
      return HttpResponse.json({}, { status: 500 })
    }),
  )
  render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText('当前修订 2')
  fireEvent.change(screen.getByRole('textbox', { name: /理由/ }), { target: { value: 'focus 前草稿' } })

  fireEvent.focus(window)
  await waitFor(() => expect(screen.getByRole('textbox', { name: /理由/ })).toHaveValue('focus 前草稿'))
  expect(screen.getByText('第 1 题：独立题干')).toBeInTheDocument()
  expect(screen.queryByText(/登录身份已变化/)).not.toBeInTheDocument()
  expect(posts).toBe(0)
})

it('focus 身份复核失败时清除旧正文与待办，不发写请求', async () => {
  let calls = 0
  server.use(
    http.get(`${SETS}/${SET_ID}`, () =>
      HttpResponse.json(detail([entry(1, { label_version: 2, latest_label: label(2) })])),
    ),
    http.get(`${BASE}/paper-composer/identity`, () => {
      calls += 1
      return calls <= 2
        ? HttpResponse.json({ user_id: OWNER, role: 'user' })
        : HttpResponse.json({ error: { code: 'UNAUTHORIZED', message: '未登录' } }, { status: 401 })
    }),
  )
  sessionStorage.setItem(
    recoveryKey(OWNER),
    encodePending({ owner_id: OWNER, kind: 'label', set_id: SET_ID, body: firstLabelBody }),
  )
  render(<ReferenceReview setId={SET_ID} />)
  await screen.findByText('当前修订 2')
  expect(screen.getByRole('button', { name: '核对上次提交' })).toBeInTheDocument()

  fireEvent.focus(window)
  await screen.findByText(/登录身份已变化/)
  expect(screen.queryByText('第 1 题：独立题干')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '核对上次提交' })).not.toBeInTheDocument()
})

it('损坏的恢复记录不发送请求，明确放弃后才能重新创建', async () => {
  const bodies: unknown[] = []
  server.use(
    http.post(SETS, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json(partialResult())
    }),
  )
  sessionStorage.setItem(
    recoveryKey(OWNER),
    JSON.stringify({ owner_id: OWNER, kind: 'create', body: { request_key: 'bad' } }),
  )

  render(<ReferencePage />)
  await screen.findByText(/存储中的待办已损坏或格式不符/)
  expect(bodies).toHaveLength(0)
  expect(screen.getByRole('button', { name: '建立约20题参考批次' })).toBeDisabled()

  fireEvent.click(screen.getByRole('button', { name: '放弃跟踪上次提交' }))
  fireEvent.click(screen.getByRole('button', { name: '确认放弃跟踪' }))
  fireEvent.click(screen.getByRole('radio', { name: '仅必修' }))
  const create = screen.getByRole('button', { name: '建立约20题参考批次' })
  await waitFor(() => expect(create).toBeEnabled())
  fireEvent.click(create)
  await waitFor(() => expect(bodies).toHaveLength(1))
})

it('存储读取失败仍显示恢复边界并可创建一次', async () => {
  const bodies: unknown[] = []
  server.use(
    http.post(SETS, async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json(partialResult())
    }),
  )
  const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
    throw new DOMException('blocked', 'SecurityError')
  })
  try {
    render(<ReferencePage />)
    await screen.findByText(/不能跨刷新恢复/)
    fireEvent.click(screen.getByRole('radio', { name: '仅必修' }))
    fireEvent.click(screen.getByRole('button', { name: '建立约20题参考批次' }))
    await waitFor(() => expect(bodies).toHaveLength(1))
    await screen.findByText('实际 7 / 目标 20，缺口 13')
  } finally {
    getItem.mockRestore()
  }
})
