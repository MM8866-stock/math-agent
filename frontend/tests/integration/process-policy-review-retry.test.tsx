// 模块职责：前端自动化测试（frontend/tests/integration/process-policy-review-retry.test.tsx）。
/**
 * 模块职责：验收 question_review 流程设置的失败重试间隔与尝试上限：
 * 标签明确含首次、范围 0..60 / 1..5、只提交被修改的字段，
 * 且不把这两个字段解锁到其他用途，也不改动超时等其他参数。
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ProcessPolicySettings } from '@/features/settings/ProcessPolicySettings'
import type { ProcessPolicyDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'

/** 审核用途的当前策略：参数与后端 QuestionReviewParameters 的公开形状一致。 */
const reviewPolicy = (over: Partial<ProcessPolicyDto> = {}): ProcessPolicyDto => ({
  purpose: 'question_review',
  version: 2,
  parameters: {
    temperature: 0,
    top_p: 1,
    timeout_seconds: 120,
    max_attempts: 5,
    max_input_chars: 64000,
    retry_delay_seconds: 10,
    pdf_thinking_level: 'minimal',
    zjw_thinking_level: 'off',
    response_format: 'json_object',
    prompt_version: 'question-ai-review-v1',
  },
  editable_fields: ['timeout_seconds', 'max_attempts', 'max_input_chars', 'retry_delay_seconds', 'pdf_thinking_level', 'zjw_thinking_level'],
  fixed_parameters: { response_format: 'json_object', prompt_version: 'question-ai-review-v1', temperature: 0, top_p: 1 },
  initialization_source: 'migration:ai-review',
  created_at: '2026-10-15T00:00:00Z',
  ...over,
})

/** 其他用途的策略：传输尝试上限仍是固定只读约束，没有失败重试间隔。 */
const layoutPolicy = (): ProcessPolicyDto => ({
  purpose: 'question_layout',
  version: 3,
  parameters: { max_input_chars: 200000, timeout_seconds: 600, max_output_tokens: 32768, temperature: 0 },
  editable_fields: ['max_input_chars', 'timeout_seconds', 'max_output_tokens'],
  fixed_parameters: { temperature: 0, response_format: 'json_object', max_attempts: 1 },
  initialization_source: 'migration:approved-layout',
  created_at: '2026-10-10T00:00:00Z',
})

/** PATCH 记录器：只记录用途与请求体，便于断言精确提交内容。 */
type PatchRecorder = (purpose: string | readonly string[], body: unknown) => void

function usePolicies(patch: PatchRecorder, current: ProcessPolicyDto = reviewPolicy()) {
  let saved = current
  server.use(
    http.get(`${BASE}/settings/process-policies/question_review`, () => HttpResponse.json(saved)),
    http.get(`${BASE}/settings/process-policies/question_layout`, () => HttpResponse.json(layoutPolicy())),
    http.patch(`${BASE}/settings/process-policies/:purpose`, async ({ request, params }) => {
      const body = await request.json() as { version: number; parameters: ProcessPolicyDto['parameters'] }
      patch(params.purpose as string, body)
      saved = { ...saved, version: saved.version + 1, parameters: { ...saved.parameters, ...body.parameters } }
      return HttpResponse.json(saved)
    }),
  )
}

async function renderReviewSettings() {
  const user = userEvent.setup()
  render(<ProcessPolicySettings purpose="question_review" title="审核" />)
  const card = within(screen.getByRole('region', { name: '审核流程设置' }))
  await card.findByLabelText('失败重试间隔（秒）')
  return { user, card }
}

describe('审核思考强度按来源设置', () => {
  it('展示两个档位并分别保存，保持另一档位和调用预算', async () => {
    const patch = vi.fn()
    usePolicies(patch)
    const { user, card } = await renderReviewSettings()
    const pdf = card.getByRole('combobox', { name: 'PDF 审核思考强度' })
    const zjw = card.getByRole('combobox', { name: '组卷网审核思考强度' })
    const save = card.getByRole('button', { name: '保存流程设置' })
    expect(pdf).toHaveValue('minimal')
    expect(zjw).toHaveValue('off')
    expect(card.queryByRole('combobox', { name: '思考强度' })).not.toBeInTheDocument()

    await user.selectOptions(pdf, 'low')
    await user.click(save)
    expect(await card.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(patch).toHaveBeenNthCalledWith(1, 'question_review', { version: 2, parameters: { pdf_thinking_level: 'low' } })
    expect(pdf).toHaveValue('low')
    expect(zjw).toHaveValue('off')

    await user.selectOptions(zjw, 'medium')
    await user.click(save)
    expect(await card.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(patch).toHaveBeenNthCalledWith(2, 'question_review', { version: 3, parameters: { zjw_thinking_level: 'medium' } })
    expect(patch).toHaveBeenCalledTimes(2)
    expect(pdf).toHaveValue('low')
    expect(zjw).toHaveValue('medium')
    expect(card.getByLabelText('单次调用超时（秒）')).toHaveValue(120)
  })
})

describe('审核用途的失败重试间隔与尝试上限', () => {
  it('展示服务端默认值、范围与含首次的标签，并保留超时与其他只读约束', async () => {
    usePolicies(vi.fn())
    const { card } = await renderReviewSettings()

    const delay = card.getByLabelText('失败重试间隔（秒）')
    expect(delay).toHaveValue(10)
    expect(delay).toHaveAttribute('min', '0')
    expect(delay).toHaveAttribute('max', '60')
    expect(delay).toHaveAttribute('step', '1')

    const attempts = card.getByLabelText('审核尝试上限（含首次）')
    expect(attempts).toHaveValue(5)
    expect(attempts).toHaveAttribute('min', '1')
    expect(attempts).toHaveAttribute('max', '5')
    expect(attempts).toHaveAttribute('step', '1')

    // 单次调用超时保持原标签与值，不被重试间隔替换。
    expect(card.getByLabelText('单次调用超时（秒）')).toHaveValue(120)
    // 固定字段不解锁成可编辑输入。
    expect(card.queryByLabelText('温度')).not.toBeInTheDocument()
    expect(card.queryByLabelText('Top P')).not.toBeInTheDocument()
    expect(card.queryByLabelText('结构化响应格式')).not.toBeInTheDocument()

    await userEvent.click(card.getByText('技术详情'))
    expect(card.getByText(/失败重试间隔只控制调用失败后的等待，不改变单次调用超时/)).toBeVisible()
    expect(card.getByText(/审核尝试上限包含首次调用，每题最多 5 次/)).toBeVisible()
  })

  it('只提交被修改的重试间隔，不改动超时、尝试上限与其他参数', async () => {
    const patch = vi.fn()
    usePolicies(patch)
    const { user, card } = await renderReviewSettings()

    fireEvent.change(card.getByLabelText('失败重试间隔（秒）'), { target: { value: '30' } })
    await user.click(card.getByRole('button', { name: '保存流程设置' }))

    await waitFor(() => expect(patch).toHaveBeenCalledOnce())
    expect(patch).toHaveBeenCalledWith('question_review', { version: 2, parameters: { retry_delay_seconds: 30 } })
    expect(await card.findByText(/已保存，仅影响新任务/)).toBeVisible()
  })

  it.each([
    ['失败重试间隔（秒）', 'retry_delay_seconds', 30, '0'],
    ['失败重试间隔（秒）', 'retry_delay_seconds', 30, '60'],
    ['审核尝试上限（含首次）', 'max_attempts', 3, '1'],
    ['审核尝试上限（含首次）', 'max_attempts', 3, '5'],
  ])('%s 接受边界值 %s', async (label, key, current, value) => {
    const patch = vi.fn()
    usePolicies(patch, reviewPolicy({ parameters: { ...reviewPolicy().parameters, [key]: current } }))
    const { user, card } = await renderReviewSettings()

    fireEvent.change(card.getByLabelText(label), { target: { value } })
    await user.click(card.getByRole('button', { name: '保存流程设置' }))

    await waitFor(() => expect(patch).toHaveBeenCalledOnce())
    expect(patch).toHaveBeenCalledWith('question_review', { version: 2, parameters: { [key]: Number(value) } })
  })

  it.each([
    ['失败重试间隔（秒）', '-1'],
    ['失败重试间隔（秒）', '61'],
    ['失败重试间隔（秒）', '10.5'],
    ['审核尝试上限（含首次）', '0'],
    ['审核尝试上限（含首次）', '6'],
    ['审核尝试上限（含首次）', '2.5'],
  ])('%s 拒绝越界或非整数 %s，且不发起请求', async (label, value) => {
    const patch = vi.fn()
    usePolicies(patch)
    const { user, card } = await renderReviewSettings()

    fireEvent.change(card.getByLabelText(label), { target: { value } })
    await user.click(card.getByRole('button', { name: '保存流程设置' }))

    expect(await card.findByRole('alert')).toHaveTextContent(`${label}的值无效，请检查范围。`)
    expect(patch).not.toHaveBeenCalled()
    // 草稿保留，管理员可原地改回合法值。
    expect(card.getByLabelText(label)).toHaveValue(Number(value))
  })
})

describe('其他用途不受审核重试字段影响', () => {
  it('定位用途没有失败重试间隔，尝试上限仍按通用只读约束展示', async () => {
    usePolicies(vi.fn())
    render(<ProcessPolicySettings purpose="question_layout" title="定位" />)
    const card = within(screen.getByRole('region', { name: '定位流程设置' }))
    expect(await card.findByLabelText('单次调用超时（秒）')).toHaveValue(600)

    expect(card.queryByLabelText('失败重试间隔（秒）')).not.toBeInTheDocument()
    expect(card.queryByLabelText('审核尝试上限（含首次）')).not.toBeInTheDocument()
    expect(card.queryByRole('combobox', { name: 'PDF 审核思考强度' })).not.toBeInTheDocument()
    expect(card.queryByRole('combobox', { name: '组卷网审核思考强度' })).not.toBeInTheDocument()
    await userEvent.click(card.getByText('技术详情'))
    // 固定字段仍只读，且沿用通用标签，不套用审核用途的「含首次」专用标签。
    expect(card.getByText('单次传输尝试上限（含首次）（max_attempts）')).toBeVisible()
    expect(card.queryByText('审核尝试上限（含首次）（max_attempts）')).not.toBeInTheDocument()
  })
})
