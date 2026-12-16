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
    http.post(`${base}/questions/:id/metadata-decisions`, async ({ params, request }) => {
      confirmations.push({ id: String(params.id), body: await request.json() })
      return HttpResponse.json({})
    }),
  )
})

it('requires a scope and displays per-question acceptance and rejection without manual review controls', async () => {
  let body: unknown
  server.use(http.post(`${base}/question-metadata/batches`, async ({ request }) => {
    body = await request.json()
    return HttpResponse.json({
      items: [
        { question_id: 'q-1', result: 'accepted' },
        { question_id: 'q-2', result: 'rejected', message: '版本冲突' },
      ],
    }, { status: 202 })
  }))
  const user = userEvent.setup()
  render(<MetadataBatchActions questions={questions} disabled={false} />)
  expect(screen.getByText(/AI 生成的知识点、方法和难度自动入库，保留已有人工决定/)).toBeVisible()
  expect(screen.queryByRole('button', { name: '预览可确认结果' })).toBeNull()
  expect(screen.queryByLabelText('确认维度')).toBeNull()
  expect(screen.getByRole('button', { name: '分析所选题目' })).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('批量课程范围'), 'hs_required')
  await user.click(screen.getByRole('button', { name: '分析所选题目' }))
  expect(await screen.findByText('题目 1：已提交分析')).toBeVisible()
  expect(screen.getByText('题目 2：未提交：版本冲突')).toBeVisible()
  expect(body).toMatchObject({
    items: [
      { question_id: 'q-1', version: 3, course_scope: 'hs_required' },
      { question_id: 'q-2', version: 3, course_scope: 'hs_required' },
    ],
  })
  expect(confirmations).toHaveLength(0)
})

it('displays reused analysis tasks and preserves idempotency key across failed retries until scope or selection changes', async () => {
  const keys: string[] = []
  server.use(
    http.post(`${base}/question-metadata/batches`, async ({ request }) => {
      const payload = await request.json() as { idempotency_key: string }
      keys.push(payload.idempotency_key)
      if (keys.length === 1) {
        return HttpResponse.json({ error: { code: 'METADATA_BATCH_BUSY', message: '批处理繁忙' } }, { status: 503 })
      }
      return HttpResponse.json({
        items: [
          { question_id: 'q-1', result: 'reused' },
          { question_id: 'q-2', result: 'rejected', reason: 'locked' },
        ],
      }, { status: 202 })
    }),
  )
  const user = userEvent.setup()
  render(<MetadataBatchActions questions={questions} disabled={false} />)
  await user.selectOptions(screen.getByLabelText('批量课程范围'), 'hs_required_plus_selective')
  await user.click(screen.getByRole('button', { name: '分析所选题目' }))
  expect(await screen.findByRole('alert')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '分析所选题目' }))
  expect(await screen.findByText('题目 1：已复用分析任务')).toBeVisible()
  expect(screen.getByText('题目 2：未提交：locked')).toBeVisible()
  expect(keys).toHaveLength(2)
  expect(keys[0]).toBe(keys[1])
})

it('clears prior outcomes and scope when the selected questions change and enforces the 20-question limit', async () => {
  server.use(
    http.post(`${base}/question-metadata/batches`, () => HttpResponse.json({
      items: [{ question_id: 'q-1', result: 'accepted' }],
    }, { status: 202 })),
  )
  const user = userEvent.setup()
  const mounted = render(<MetadataBatchActions questions={[questions[0]]} disabled={false} />)
  await user.selectOptions(screen.getByLabelText('批量课程范围'), 'hs_required')
  await user.click(screen.getByRole('button', { name: '分析所选题目' }))
  expect(await screen.findByText('题目 1：已提交分析')).toBeVisible()

  mounted.rerender(<MetadataBatchActions questions={[questions[1]]} disabled={false} />)
  await waitFor(() => expect(screen.queryByText('题目 1：已提交分析')).toBeNull())
  expect(screen.getByLabelText('批量课程范围')).toHaveValue('')

  mounted.rerender(<MetadataBatchActions questions={Array.from({ length: 21 }, (_, i) => ({ ...questions[0], id: String(i) }))} disabled={false} />)
  expect(screen.getByText('最多选择 20 题。')).toBeVisible()
  expect(screen.getByLabelText('批量课程范围')).toBeDisabled()
  expect(screen.getByRole('button', { name: '分析所选题目' })).toBeDisabled()
})
