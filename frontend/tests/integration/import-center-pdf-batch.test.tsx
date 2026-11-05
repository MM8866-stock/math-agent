import { screen, waitFor, within } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))
const BASE = 'http://localhost:3000/api/v1'

async function openBatch(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '新建导入' }))
  const dialog = within(screen.getByRole('dialog', { name: '新建导入' }))
  await user.click(dialog.getByRole('button', { name: 'PDF 文件' }))
  await user.upload(dialog.getByLabelText('选择 PDF 文件'), ['one.pdf', 'two.pdf'].map((name) => new File(['%PDF-test'], name, { type: 'application/pdf' })))
  await waitFor(() => expect(dialog.getByRole('button', { name: '开始导入' })).toBeEnabled())
  return dialog
}
function response(id: number) {
  return { duplicate: false, job_id: `job-${id}`, batch_id: `batch-${id}`, paper_id: `paper-${id}`, paper_title: `paper-${id}`, job_status: 'queued', polling_url: `/jobs/${id}` }
}

describe('ImportCenter PDF batch refresh contract', () => {
  it('refreshes the PDF list once after the full batch instead of once per accepted file', async () => {
    const queries: string[] = []
    let posts = 0
    server.use(
      http.get(`${BASE}/imports`, ({ request }) => {
        queries.push(new URL(request.url).searchParams.get('source') ?? '')
        return HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })
      }),
      http.post(`${BASE}/imports/file`, () => HttpResponse.json(response(++posts))),
    )
    const user = userEvent.setup()
    render(<ImportCenter />)
    await waitFor(() => expect(queries).toEqual(['zjw']))
    const dialog = await openBatch(user)
    await user.click(dialog.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(queries).toEqual(['zjw', 'local_upload']))
    await waitFor(() => expect(dialog.getByRole('button', { name: '完成' })).toBeEnabled())
    expect(posts).toBe(2)
    expect(dialog.getAllByText(/已新建任务/)).toHaveLength(2)
  })

  it('surfaces a swallowed list-load failure and retries only the refresh, never accepted uploads', async () => {
    let failRefresh = false
    let posts = 0
    const sources: string[] = []
    server.use(
      http.get(`${BASE}/imports`, ({ request }) => {
        const source = new URL(request.url).searchParams.get('source') ?? ''
        sources.push(source)
        if (source === 'local_upload' && failRefresh) return HttpResponse.json({ error: { code: 'LIST_UNAVAILABLE', message: '列表暂不可用' } }, { status: 503 })
        return HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 })
      }),
      http.post(`${BASE}/imports/file`, () => HttpResponse.json(response(++posts))),
    )
    const user = userEvent.setup()
    render(<ImportCenter />)
    await waitFor(() => expect(sources).toEqual(['zjw']))
    const dialog = await openBatch(user)
    failRefresh = true
    await user.click(dialog.getByRole('button', { name: '开始导入' }))
    expect(await dialog.findByText(/列表刷新失败/)).toBeVisible()
    expect(posts).toBe(2)
    expect(dialog.getByRole('button', { name: /重试失败文件/ })).toBeDisabled()
    failRefresh = false
    await user.click(dialog.getByRole('button', { name: /刷新列表/ }))
    await waitFor(() => expect(sources).toEqual(['zjw', 'local_upload', 'local_upload']))
    await waitFor(() => expect(dialog.queryByText(/列表刷新失败/)).not.toBeInTheDocument())
    expect(posts).toBe(2)
  })
})
