import { cleanup, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AiConcurrencySettings } from '@/features/settings/AiConcurrencySettings'
import type { AiConcurrencyDto, AiConcurrencyUpdateDto } from '@/lib/api'
import {
  renderAsAdministrator,
  renderWithAuth,
  testRegularUser,
} from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const ENDPOINT = 'http://localhost:3000/api/v1/settings/ai-concurrency'

const INITIAL_STATUS: AiConcurrencyDto = {
  recognition_concurrency: 10,
  review_concurrency: 10,
  recognition_max: 12,
  review_max: 16,
}

afterEach(() => {
  cleanup()
})

describe('AI 主识别与审核并发设置卡片', () => {
  it('管理员只提交变动字段并携带 CSRF 请求头，先改识别再改审核', async () => {
    const user = userEvent.setup()
    let current: AiConcurrencyDto = { ...INITIAL_STATUS }
    const submitted: AiConcurrencyUpdateDto[] = []

    const putSpy = vi.fn(async ({ request }: { request: Request }) => {
      expect(request.headers.get('X-CSRF-Request')).toBe('1')
      const body = (await request.json()) as AiConcurrencyUpdateDto
      submitted.push(body)
      current = { ...current, ...body }
      return HttpResponse.json(current)
    })

    server.use(
      http.get(ENDPOINT, () => HttpResponse.json(current)),
      http.put(ENDPOINT, putSpy),
    )

    renderAsAdministrator(<AiConcurrencySettings />)

    expect(await screen.findByText('AI 主识别与审核并发')).toBeVisible()
    expect(
      screen.getByText('当前生效：组卷网主识别 10 并发，导入 AI 审核 10 并发。'),
    ).toBeVisible()
    const recognitionInput = screen.getByLabelText('组卷网主识别并发')
    const reviewInput = screen.getByLabelText('导入 AI 审核并发')
    expect(recognitionInput).toHaveValue(10)
    expect(reviewInput).toHaveValue(10)
    const saveButton = screen.getByRole('button', { name: '保存并发设置' })
    expect(saveButton).toBeDisabled()

    await user.clear(recognitionInput)
    await user.type(recognitionInput, '4')
    expect(saveButton).toBeEnabled()
    await user.click(saveButton)
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1))
    expect(submitted[0]).toEqual({ recognition_concurrency: 4 })
    expect(
      await screen.findByText('当前生效：组卷网主识别 4 并发，导入 AI 审核 10 并发。'),
    ).toBeVisible()
    expect(
      screen.getByText(
        '已保存。新的并发数对之后启动的 AI 主识别与审核阶段生效，正在运行的阶段不受影响。',
      ),
    ).toBeVisible()

    await user.clear(reviewInput)
    await user.type(reviewInput, '16')
    await user.click(saveButton)
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(2))
    expect(submitted[1]).toEqual({ review_concurrency: 16 })
    expect(
      await screen.findByText('当前生效：组卷网主识别 4 并发，导入 AI 审核 16 并发。'),
    ).toBeVisible()
  })

  it('两个字段同时变动时一次提交两个字段', async () => {
    const user = userEvent.setup()
    let current: AiConcurrencyDto = { ...INITIAL_STATUS }
    const submitted: AiConcurrencyUpdateDto[] = []

    server.use(
      http.get(ENDPOINT, () => HttpResponse.json(current)),
      http.put(ENDPOINT, async ({ request }) => {
        const body = (await request.json()) as AiConcurrencyUpdateDto
        submitted.push(body)
        current = { ...current, ...body }
        return HttpResponse.json(current)
      }),
    )

    renderAsAdministrator(<AiConcurrencySettings />)
    const recognitionInput = await screen.findByLabelText('组卷网主识别并发')
    const reviewInput = screen.getByLabelText('导入 AI 审核并发')
    await user.clear(recognitionInput)
    await user.type(recognitionInput, '3')
    await user.clear(reviewInput)
    await user.type(reviewInput, '2')
    await user.click(screen.getByRole('button', { name: '保存并发设置' }))

    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0]).toEqual({ recognition_concurrency: 3, review_concurrency: 2 })
    expect(
      await screen.findByText('当前生效：组卷网主识别 3 并发，导入 AI 审核 2 并发。'),
    ).toBeVisible()
  })

  it('一个字段超界时即使另一字段有效也不允许保存', async () => {
    const user = userEvent.setup()
    const putSpy = vi.fn(() => HttpResponse.json(INITIAL_STATUS))
    server.use(
      http.get(ENDPOINT, () => HttpResponse.json(INITIAL_STATUS)),
      http.put(ENDPOINT, putSpy),
    )

    renderAsAdministrator(<AiConcurrencySettings />)
    const recognitionInput = await screen.findByLabelText('组卷网主识别并发')
    const reviewInput = screen.getByLabelText('导入 AI 审核并发')
    await user.clear(recognitionInput)
    await user.type(recognitionInput, '13')
    await user.clear(reviewInput)
    await user.type(reviewInput, '5')

    expect(screen.getByText('请输入 1–12 的整数。')).toBeVisible()
    expect(screen.getByRole('button', { name: '保存并发设置' })).toBeDisabled()
    expect(putSpy).not.toHaveBeenCalled()
    expect(
      screen.getByText('当前生效：组卷网主识别 10 并发，导入 AI 审核 10 并发。'),
    ).toBeVisible()
  })

  it('非管理员不渲染 AI 并发设置卡片', () => {
    renderWithAuth(<AiConcurrencySettings />, testRegularUser)
    expect(screen.queryByText('AI 主识别与审核并发')).not.toBeInTheDocument()
  })

  it('读取失败时展示错误且不渲染表单', async () => {
    server.use(
      http.get(ENDPOINT, () => HttpResponse.json({ detail: '配置读取失败' }, { status: 500 })),
    )

    renderAsAdministrator(<AiConcurrencySettings />)

    expect(await screen.findByRole('alert')).toHaveTextContent('读取 AI 并发配置失败')
    expect(screen.queryByLabelText('组卷网主识别并发')).not.toBeInTheDocument()
  })

  it('保存失败时展示错误并保留已填内容', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(ENDPOINT, () => HttpResponse.json(INITIAL_STATUS)),
      http.put(ENDPOINT, () => HttpResponse.json({ detail: '写入失败' }, { status: 500 })),
    )

    renderAsAdministrator(<AiConcurrencySettings />)
    const recognitionInput = await screen.findByLabelText('组卷网主识别并发')
    await user.clear(recognitionInput)
    await user.type(recognitionInput, '4')
    await user.click(screen.getByRole('button', { name: '保存并发设置' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('更新 AI 并发配置失败')
    expect(recognitionInput).toHaveValue(4)
    expect(screen.getByRole('button', { name: '保存并发设置' })).toBeEnabled()
  })
})
