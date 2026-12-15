import { cleanup, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ZjwImportConcurrencySettings } from '@/features/settings/ZjwImportConcurrencySettings'
import type { ZjwImportConcurrencyDto, ZjwImportConcurrencyUpdateDto } from '@/lib/api'
import {
  renderAsAdministrator,
  renderWithAuth,
  testRegularUser,
} from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const ENDPOINT = 'http://localhost:3000/api/v1/settings/zjw-import-concurrency'

const INITIAL_STATUS: ZjwImportConcurrencyDto = {
  max_concurrency: 3,
  min_concurrency: 1,
  max_allowed_concurrency: 4,
  default_concurrency: 3,
  active_running_count: 2,
  active_queued_count: 5,
  updated_at: null,
}

afterEach(() => {
  cleanup()
})

describe('组卷网整卷导入并发设置卡片', () => {
  it('支持管理员切换 2/默认 3/4 并实时回显，提交携带 CSRF 请求头', async () => {
    const user = userEvent.setup()
    let current = { ...INITIAL_STATUS }
    const submittedPayloads: ZjwImportConcurrencyUpdateDto[] = []

    const putSpy = vi.fn(async ({ request }: { request: Request }) => {
      expect(request.headers.get('X-CSRF-Request')).toBe('1')
      const body = (await request.json()) as ZjwImportConcurrencyUpdateDto
      submittedPayloads.push(body)
      current = {
        ...current,
        max_concurrency: body.max_concurrency,
        updated_at: '2026-12-15T15:10:00Z',
      }
      return HttpResponse.json(current)
    })

    server.use(
      http.get(ENDPOINT, () => HttpResponse.json(current)),
      http.put(ENDPOINT, putSpy),
    )

    renderAsAdministrator(<ZjwImportConcurrencySettings />)

    expect(await screen.findByText('组卷网整卷导入并发')).toBeVisible()
    expect(screen.getByText('当前上限 3 份')).toBeVisible()
    expect(screen.getByText('3 份')).toBeVisible()
    expect(screen.getByText('2 份')).toBeVisible()
    expect(screen.getByText('5 份')).toBeVisible()

    const saveButton = screen.getByRole('button', { name: '保存并发设置' })
    const restoreButton = screen.getByRole('button', { name: '恢复默认（3）' })
    expect(saveButton).toBeDisabled()
    expect(restoreButton).toBeDisabled()

    await user.click(screen.getByRole('button', { name: /2\s*低风险稳健/ }))
    expect(saveButton).toBeEnabled()
    await user.click(saveButton)

    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1))
    expect(submittedPayloads[0]).toEqual({ max_concurrency: 2 })
    expect(await screen.findByText('当前上限 2 份')).toBeVisible()
    expect(
      screen.getByText('已将组卷网整卷导入并发上限调低为 2 份，运行中任务不受影响。'),
    ).toBeVisible()
    expect(restoreButton).toBeEnabled()

    await user.click(restoreButton)
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(2))
    expect(submittedPayloads[1]).toEqual({ max_concurrency: 3 })
    expect(await screen.findByText('当前上限 3 份')).toBeVisible()
    expect(
      screen.getByText('已恢复默认并发上限（3 份），无需重启服务。'),
    ).toBeVisible()
    expect(restoreButton).toBeDisabled()

    await user.click(screen.getByRole('button', { name: /4\s*高吞吐提速/ }))
    await user.click(saveButton)
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(3))
    expect(submittedPayloads[2]).toEqual({ max_concurrency: 4 })
    expect(await screen.findByText('当前上限 4 份')).toBeVisible()
    expect(
      screen.getByText('已保存组卷网整卷导入并发上限为 4 份，并即时唤醒排队任务补位。'),
    ).toBeVisible()
  })

  it('非管理员不渲染组卷网整卷导入并发卡片', () => {
    renderWithAuth(<ZjwImportConcurrencySettings />, testRegularUser)
    expect(screen.queryByText('组卷网整卷导入并发')).not.toBeInTheDocument()
  })
})
