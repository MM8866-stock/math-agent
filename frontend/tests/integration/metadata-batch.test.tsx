import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, expect, it } from 'vitest'
import { MetadataBatchActions } from '@/features/questions/MetadataBatchActions'
import type { QuestionDto } from '@/lib/api'
import { server } from '../msw/server'

const base = 'http://localhost:3000/api/v1'
const questions = [1, 2].map((number) => ({ id: `q-${number}`, question_number: number, version: 3 }) as QuestionDto)
let confirmations: Array<{ id: string; body: unknown }>
beforeEach(() => {
  confirmations = []
  server.use(
    http.get(`${base}/questions/:id/metadata`, ({ params }) => {
      const state = { review_status: 'suggested', applicability: 'current', stale: false, current_assessment: { id: `a-${params.id}` } }
      return HttpResponse.json({ version: 7, latest_run: { id: 'run', status: 'succeeded' }, dimensions: { knowledge: state, difficulty: state } })
    }),
    http.get(`${base}/questions/:id/metadata-runs/:run`, ({ params }) => HttpResponse.json({ status: 'succeeded', assessment: { assessment_id: `a-${params.id}`, calibration_status: 'uncalibrated', difficulty_final_score: 25, knowledge_entries: [{ stable_id: 'hs.set' }] } })),
    http.post(`${base}/questions/:id/metadata-decisions`, async ({ params, request }) => {
      confirmations.push({ id: String(params.id), body: await request.json() })
      return HttpResponse.json({})
    }),
  )
})
it('requires a scope and displays per-question acceptance and rejection', async () => {
  let body: unknown
  server.use(http.post(`${base}/question-metadata/batches`, async ({ request }) => {
    body = await request.json()
    return HttpResponse.json({ items: [{ question_id: 'q-1', result: 'accepted' }, { question_id: 'q-2', result: 'rejected', message: '版本冲突' }] }, { status: 202 })
  }))
  const user = userEvent.setup()
  render(<MetadataBatchActions questions={questions} disabled={false} />)
  expect(screen.getByRole('button', { name: '分析所选题目' })).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('批量课程范围'), 'hs_required')
  await user.click(screen.getByRole('button', { name: '分析所选题目' }))
  expect(await screen.findByText('题目 1：已提交分析')).toBeVisible()
  expect(screen.getByText('题目 2：未提交：版本冲突')).toBeVisible()
  expect(body).toMatchObject({ items: [{ question_id: 'q-1', version: 3, course_scope: 'hs_required' }, { question_id: 'q-2', version: 3, course_scope: 'hs_required' }] })
  expect(confirmations).toHaveLength(0)
})
it('only confirms explicitly checked results using the preview version and hides legacy 8D options and scores', async () => {
  server.use(
    http.get(`${base}/questions/:id/metadata-runs/:run`, ({ params }) => HttpResponse.json({
      status: 'succeeded',
      assessment: {
        assessment_id: `a-${params.id}`,
        calibration_status: 'uncalibrated',
        difficulty_final_score: 25,
        knowledge_entries: [{ stable_id: 'hs.set' }],
        difficulty_dimensions: [{ key: 'logic', name: '逻辑推理', level: 'L2', uncertain: false, score: '2', max_score: '5' }],
      },
    })),
  )
  const user = userEvent.setup()
  render(<MetadataBatchActions questions={questions} disabled={false} />)
  await user.click(screen.getByRole('button', { name: '预览可确认结果' }))
  const checkbox = await screen.findByLabelText('确认题目 1')
  expect(checkbox).not.toBeChecked()
  expect(screen.queryByText(/25/)).toBeNull()
  expect(screen.queryByText(/逻辑推理/)).toBeNull()
  expect(screen.queryByRole('option', { name: '难度' })).toBeNull()
  expect(screen.getByRole('button', { name: '确认已勾选的知识点' })).toBeDisabled()
  await user.click(checkbox)
  await user.click(screen.getByRole('button', { name: '确认已勾选的知识点' }))
  await screen.findByText('题目 1：知识点已人工确认')
  expect(confirmations).toHaveLength(1)
  expect(confirmations[0]).toMatchObject({ id: 'q-1', body: { question_version: 7, decisions: [{ dimension: 'knowledge', assessment_id: 'a-q-1', action: 'confirm' }] } })
})
it('renders matrix_v2 label and three dimensions without score and allows confirming difficulty', async () => {
  server.use(
    http.get(`${base}/questions/:id/metadata-runs/:run`, ({ params }) => HttpResponse.json({
      status: 'succeeded',
      assessment: {
        assessment_id: `a-${params.id}`,
        calibration_status: 'uncalibrated',
        difficulty_scheme: 'matrix_v2',
        difficulty_total_score: null,
        difficulty_final_score: null,
        difficulty_label: '较难',
        knowledge_entries: [{ stable_id: 'hs.set' }],
        difficulty_dimensions: [
          { key: 'knowledge', name: '知识综合度', level: 'L2', uncertain: false, score: null, max_score: null },
          { key: 'computation', name: '运算复杂度', level: 'L1', uncertain: false, score: null, max_score: null },
          { key: 'thinking', name: '思维转化度', level: 'L3', uncertain: false, score: null, max_score: null },
        ],
      },
    })),
  )
  const user = userEvent.setup()
  render(<MetadataBatchActions questions={[questions[0]]} disabled={false} />)
  await user.click(screen.getByRole('button', { name: '预览可确认结果' }))
  expect(await screen.findByText(/较难/)).toBeVisible()
  expect(screen.getByText(/知识综合度 L2 \/ 运算复杂度 L1 \/ 思维转化度 L3/)).toBeVisible()
  await user.selectOptions(screen.getByLabelText('确认维度'), 'difficulty')
  await user.click(screen.getByLabelText('确认题目 1'))
  await user.click(screen.getByRole('button', { name: '确认已勾选的难度' }))
  await screen.findByText('题目 1：难度已人工确认')
  expect(confirmations).toHaveLength(1)
  expect(confirmations[0]).toMatchObject({ id: 'q-1', body: { question_version: 7, decisions: [{ dimension: 'difficulty', assessment_id: 'a-q-1', action: 'confirm' }] } })
})
it('excludes stale results and reports a conflict without retrying', async () => {
  server.use(
    http.get(`${base}/questions/q-2/metadata`, () => HttpResponse.json({ version: 7, latest_run: { id: 'run', status: 'succeeded' }, dimensions: { knowledge: { stale: true }, difficulty: { stale: true } } })),
    http.post(`${base}/questions/q-1/metadata-decisions`, () => {
      confirmations.push({ id: 'q-1', body: null })
      return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: '题目版本冲突' } }, { status: 409 })
    }),
  )
  const user = userEvent.setup()
  render(<MetadataBatchActions questions={questions} disabled={false} />)
  await user.click(screen.getByRole('button', { name: '预览可确认结果' }))
  await user.click(await screen.findByLabelText('确认题目 1'))
  expect(screen.queryByLabelText('确认题目 2')).toBeNull()
  await user.click(screen.getByRole('button', { name: '确认已勾选的知识点' }))
  expect(await screen.findByText(/未确认：.*请刷新后重新复核/)).toBeVisible()
  expect(confirmations).toHaveLength(1)
})
it('clears prior preview when the selected questions change and enforces the limit', async () => {
  const user = userEvent.setup()
  const mounted = render(<MetadataBatchActions questions={questions} disabled={false} />)
  await user.click(screen.getByRole('button', { name: '预览可确认结果' }))
  await user.click(await screen.findByLabelText('确认题目 1'))
  mounted.rerender(<MetadataBatchActions questions={[questions[1]]} disabled={false} />)
  await waitFor(() => expect(screen.queryByLabelText('确认题目 1')).toBeNull())
  mounted.rerender(<MetadataBatchActions questions={Array.from({ length: 21 }, (_, i) => ({ ...questions[0], id: String(i) }))} disabled={false} />)
  expect(screen.getByText('最多选择 20 题。')).toBeVisible()
  expect(screen.getByRole('button', { name: '预览可确认结果' })).toBeDisabled()
})
