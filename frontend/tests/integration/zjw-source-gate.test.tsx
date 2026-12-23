// 模块职责：前端自动化测试（frontend/tests/integration/zjw-source-gate.test.tsx）。

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportCenter } from '@/features/imports/ImportCenter'
import { ZjwSourceGate } from '@/features/imports/ZjwSourceGate'
import { getZjwSourceGate, type ZjwSourceGateDto } from '@/lib/api/zjw-source-gate'
import { renderAsAdministrator } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

vi.mock('@/lib/hooks/usePolling', () => ({ usePolling: vi.fn() }))

const BASE = 'http://localhost:3000/api/v1'
const GATE_URL = `${BASE}/imports/zjw-source-gate`

const openGate: ZjwSourceGateDto = {
  paused: false, reason: null, retry_after_seconds: 0, revision: 'rev-open',
}
const manualGate: ZjwSourceGateDto = {
  paused: true, reason: 'manual', retry_after_seconds: 0, revision: 'rev-manual',
}
const restrictedGate: ZjwSourceGateDto = {
  paused: true, reason: 'restricted', retry_after_seconds: 0, revision: 'rev-restricted',
}

describe('ZjwSourceGate', () => {
  it('普通用户只看到组卷网状态与说明，没有确认、暂停或恢复入口', async () => {
    let writes = 0
    server.use(
      http.get(GATE_URL, () => HttpResponse.json({ ...restrictedGate, retry_after_seconds: 30 })),
      http.post(`${GATE_URL}/:action`, () => {
        writes += 1
        return HttpResponse.json(manualGate)
      }),
    )
    render(<ZjwSourceGate isAdmin={false} />)

    expect(await screen.findByText('来源受限，已自动暂停')).toBeVisible()
    expect(screen.getByRole('region', { name: '组卷网全局采集' })).toBeVisible()
    expect(screen.getByRole('heading', { name: '组卷网全局采集' })).toBeVisible()
    expect(screen.getByText(/^还需等待 \d+ 秒，不会自动恢复$/)).toBeVisible()
    expect(screen.getByText('恢复后，等待中的任务按原计划继续。不会重试失败条目，也不会恢复单独暂停的批次。')).toBeVisible()
    expect(screen.getByText('如需暂停或恢复采集，请联系管理员。')).toBeVisible()
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByRole('button', { name: /暂停采集|恢复采集/ })).toBeNull()
    expect(screen.queryByRole('button', { name: '立即检测登录状态' })).toBeNull()
    expect(writes).toBe(0)
  })

  it('管理员暂停后状态变为已手动暂停，再用新 revision 恢复为已开启', async () => {
    let current = openGate
    const writes: Array<{ action: string; body: unknown }> = []
    server.use(
      http.get(GATE_URL, () => HttpResponse.json(current)),
      http.post(`${GATE_URL}/:action`, async ({ request, params }) => {
        const body = (await request.json()) as { revision: string }
        writes.push({ action: String(params.action), body })
        if (body.revision !== current.revision) {
          return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'stale' } }, { status: 409 })
        }
        current = params.action === 'pause'
          ? { ...manualGate, revision: 'rev-manual-next' }
          : openGate
        return HttpResponse.json(current)
      }),
    )
    const user = userEvent.setup()
    render(<ZjwSourceGate isAdmin />)

    expect(await screen.findByText('已开启')).toBeVisible()
    expect(screen.getByText('暂停后，所有批次都将停止采集新的试卷页和列表页，已开始处理的试卷会继续完成。')).toBeVisible()
    expect(screen.queryByRole('checkbox')).toBeNull()
    const pauseButton = screen.getByRole('button', { name: '暂停采集' })
    expect(pauseButton).toBeEnabled()
    await user.click(pauseButton)

    expect(await screen.findByText('已手动暂停')).toBeVisible()
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.getByText('恢复后，等待中的任务按原计划继续。不会重试失败条目，也不会恢复单独暂停的批次。')).toBeVisible()
    const resumeButton = screen.getByRole('button', { name: '恢复采集' })
    await waitFor(() => expect(resumeButton).toBeEnabled())
    await user.click(resumeButton)

    expect(await screen.findByText('已开启')).toBeVisible()
    expect(writes).toEqual([
      { action: 'pause', body: { revision: 'rev-open' } },
      { action: 'resume', body: { revision: 'rev-manual-next' } },
    ])
  })

  it('受限自动暂停需勾选确认后才能恢复，取消勾选会重新禁用恢复', async () => {
    const writes: Array<{ action: string; body: unknown }> = []
    server.use(
      http.get(GATE_URL, () => HttpResponse.json(restrictedGate)),
      http.post(`${GATE_URL}/:action`, async ({ request, params }) => {
        writes.push({ action: String(params.action), body: await request.json() })
        return HttpResponse.json(openGate)
      }),
    )
    const user = userEvent.setup()
    render(<ZjwSourceGate isAdmin />)

    expect(await screen.findByText('来源受限，已自动暂停')).toBeVisible()
    const checkbox = screen.getByRole('checkbox', { name: '已确认组卷网可正常访问' })
    const resumeButton = screen.getByRole('button', { name: '恢复采集' })
    expect(checkbox).not.toBeChecked()
    expect(resumeButton).toBeDisabled()

    await user.click(checkbox)
    expect(checkbox).toBeChecked()
    expect(resumeButton).toBeEnabled()
    await user.click(checkbox)
    expect(resumeButton).toBeDisabled()
    expect(writes).toHaveLength(0)

    await user.click(checkbox)
    await user.click(screen.getByRole('button', { name: '恢复采集' }))
    expect(await screen.findByText('已开启')).toBeVisible()
    expect(writes).toEqual([{ action: 'resume', body: { revision: 'rev-restricted' } }])
  })

  it('受限暂停等待期间只倒计时，不自动恢复；倒计时结束后仍需确认才能恢复', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-15T08:00:00Z'))
    try {
      let current: ZjwSourceGateDto = { ...restrictedGate, retry_after_seconds: 60 }
      let writes = 0
      server.use(
        http.get(GATE_URL, () => HttpResponse.json(current)),
        http.post(`${GATE_URL}/:action`, async ({ request }) => {
          writes += 1
          const body = (await request.json()) as { revision: string }
          expect(body.revision).toBe('rev-restricted')
          current = openGate
          return HttpResponse.json(current)
        }),
      )
      render(<ZjwSourceGate isAdmin />)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })

      expect(screen.getByText('来源受限，已自动暂停')).toBeVisible()
      expect(screen.getByText('还需等待 60 秒，不会自动恢复')).toBeVisible()
      expect(screen.getByRole('checkbox', { name: '已确认组卷网可正常访问' })).toBeDisabled()
      expect(screen.getByRole('button', { name: '恢复采集' })).toBeDisabled()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(59_000)
      })
      expect(screen.getByText('还需等待 1 秒，不会自动恢复')).toBeVisible()
      expect(writes).toBe(0)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1_000)
      })
      expect(screen.queryByText(/还需等待/)).toBeNull()
      expect(screen.getByText('来源受限，已自动暂停')).toBeVisible()
      expect(screen.getByRole('button', { name: '恢复采集' })).toBeDisabled()
      expect(writes).toBe(0)

      fireEvent.click(screen.getByRole('checkbox', { name: '已确认组卷网可正常访问' }))
      expect(screen.getByRole('button', { name: '恢复采集' })).toBeEnabled()
      fireEvent.click(screen.getByRole('button', { name: '恢复采集' }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
      expect(writes).toBe(1)
      expect(screen.getByText('已开启')).toBeVisible()
    } finally {
      vi.useRealTimers()
    }
  })

  it('409 冲突时提示刷新并读取最新状态，后续操作使用新 revision', async () => {
    let current: ZjwSourceGateDto = openGate
    let reads = 0
    const writes: Array<{ action: string; body: unknown }> = []
    server.use(
      http.get(GATE_URL, () => {
        reads += 1
        return HttpResponse.json(current)
      }),
      http.post(`${GATE_URL}/:action`, async ({ request, params }) => {
        const body = (await request.json()) as { revision: string }
        writes.push({ action: String(params.action), body })
        if (body.revision !== current.revision) {
          return HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: 'stale revision' } }, { status: 409 })
        }
        current = params.action === 'resume' ? openGate : { ...manualGate, revision: 'rev-manual-next' }
        return HttpResponse.json(current)
      }),
    )
    const user = userEvent.setup()
    render(<ZjwSourceGate isAdmin />)
    expect(await screen.findByText('已开启')).toBeVisible()
    expect(reads).toBe(1)

    current = { ...manualGate, revision: 'rev-manual-next' }
    await user.click(screen.getByRole('button', { name: '暂停采集' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('采集状态已变化或仍需等待，请核对最新状态后再操作。')
    expect(await screen.findByText('已手动暂停')).toBeVisible()
    expect(reads).toBe(2)
    expect(writes).toEqual([{ action: 'pause', body: { revision: 'rev-open' } }])
    await waitFor(() => expect(screen.getByRole('button', { name: '恢复采集' })).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '恢复采集' }))

    expect(await screen.findByText('已开启')).toBeVisible()
    expect(writes[1]).toEqual({ action: 'resume', body: { revision: 'rev-manual-next' } })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('写入失败提示结果未确认，并自动刷新回真实状态', async () => {
    let reads = 0
    server.use(
      http.get(GATE_URL, () => {
        reads += 1
        return HttpResponse.json(manualGate)
      }),
      http.post(`${GATE_URL}/:action`, () =>
        HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'gate write failed' } }, { status: 500 }),
      ),
    )
    const user = userEvent.setup()
    render(<ZjwSourceGate isAdmin />)
    expect(await screen.findByText('已手动暂停')).toBeVisible()

    await user.click(screen.getByRole('button', { name: '恢复采集' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('未能确认操作结果。操作失败，请稍后重试。')
    await waitFor(() => expect(reads).toBe(2))
    expect(screen.getByText('已手动暂停')).toBeVisible()
    await waitFor(() => expect(screen.getByRole('button', { name: '恢复采集' })).toBeEnabled())
  })

  it('读取失败显示状态未知与错误，点击重试读取后恢复操作入口', async () => {
    let reads = 0
    server.use(http.get(GATE_URL, () => {
      reads += 1
      if (reads === 1) {
        return HttpResponse.json({ error: { code: 'INTERNAL_ERROR', message: 'gate read failed' } }, { status: 500 })
      }
      return HttpResponse.json(openGate)
    }))
    const user = userEvent.setup()
    render(<ZjwSourceGate isAdmin />)

    expect(await screen.findByText('状态未知')).toBeVisible()
    expect(screen.getByRole('alert')).toHaveTextContent('读取采集状态失败。操作失败，请稍后重试。')
    expect(screen.queryByRole('button', { name: '暂停采集' })).toBeNull()
    expect(screen.queryByRole('checkbox')).toBeNull()

    await user.click(screen.getByRole('button', { name: '重试读取' }))
    expect(await screen.findByText('已开启')).toBeVisible()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByRole('button', { name: '暂停采集' })).toBeEnabled()
    expect(reads).toBe(2)
  })

  it('立即检测登录状态会实际巡检、显示结果并读回采集开关', async () => {
    let checks = 0
    let current: ZjwSourceGateDto = openGate
    server.use(
      http.get(GATE_URL, () => HttpResponse.json(current)),
      http.post(`${BASE}/settings/zjw-session/check`, () => {
        checks += 1
        current = restrictedGate
        return HttpResponse.json({
          configured: true, owner_matches: true, status: 'restricted', reason: '组卷网限制了访问频率。',
          checked_at: null, refreshed_at: null, cookie_updated_at: null, login_command: '',
          auto_check_enabled: true, auto_renew_enabled: true, credentials_configured: true, renew_attempted_at: null,
        })
      }),
    )
    const user = userEvent.setup()
    render(<ZjwSourceGate isAdmin />)
    expect(await screen.findByText('已开启')).toBeVisible()
    expect(screen.queryByRole('button', { name: '刷新状态' })).toBeNull()

    await user.click(screen.getByRole('button', { name: '立即检测登录状态' }))
    expect(await screen.findByText('组卷网登录状态：受限。组卷网限制了访问频率。')).toBeVisible()
    expect(await screen.findByText('来源受限，已自动暂停')).toBeVisible()
    expect(checks).toBe(1)
  })
})

describe('getZjwSourceGate', () => {
  it('拒绝不符合契约的采集状态响应', async () => {
    const invalid = [
      { paused: true, reason: null, retry_after_seconds: 0, revision: 'r1' },
      { paused: false, reason: 'manual', retry_after_seconds: 0, revision: 'r2' },
      { paused: true, reason: 'restricted', retry_after_seconds: -1, revision: 'r3' },
      { paused: false, reason: null, retry_after_seconds: 0, revision: '' },
    ]
    for (const payload of invalid) {
      server.use(http.get(GATE_URL, () => HttpResponse.json(payload)))
      await expect(getZjwSourceGate()).rejects.toThrow('组卷网采集状态格式异常')
    }
  })
})

describe('ImportCenter 的组卷网全局采集入口', () => {
  beforeEach(() => {
    server.use(http.get(`${BASE}/imports`, () =>
      HttpResponse.json({ items: [], total: 0, page: 1, page_size: 20 }),
    ))
  })

  it('组卷网来源渲染全局采集控制，PDF 导入来源不渲染且不读取状态', async () => {
    let gateReads = 0
    server.use(http.get(GATE_URL, () => {
      gateReads += 1
      return HttpResponse.json(openGate)
    }))

    const first = renderAsAdministrator(<ImportCenter />)
    expect(await screen.findByRole('region', { name: '组卷网全局采集' })).toBeVisible()
    expect(await screen.findByText('已开启')).toBeVisible()
    expect(gateReads).toBe(1)
    first.unmount()

    window.history.replaceState(null, '', '/imports?source=local_upload')
    renderAsAdministrator(<ImportCenter />)
    expect(await screen.findByText('暂无PDF 导入的其他任务')).toBeVisible()
    expect(screen.queryByRole('region', { name: '组卷网全局采集' })).toBeNull()
    expect(screen.queryByRole('button', { name: /暂停采集|恢复采集/ })).toBeNull()
    expect(gateReads).toBe(1)
  })
})
