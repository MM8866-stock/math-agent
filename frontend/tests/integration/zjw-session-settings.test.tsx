import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import { ZjwSessionSettings } from '@/features/settings/ZjwSessionSettings'
import type { ZjwSessionDto } from '@/lib/api'
import { renderAsAdministrator, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const endpoint = 'http://localhost:3000/api/v1/settings/zjw-session'
const expired: ZjwSessionDto = {
  configured: true,
  owner_matches: true,
  status: 'expired',
  reason: '组卷网登录态已失效，请在本机重新登录。',
  checked_at: '2026-12-08T00:17:00Z',
  refreshed_at: null,
  cookie_updated_at: '2026-12-07T12:00:00Z',
  login_command: 'node scripts/zjw/login-cookie.mjs',
  auto_check_enabled: false,
  auto_renew_enabled: false,
  credentials_configured: true,
  renew_attempted_at: null,
  interactive_login_status: 'idle',
  interactive_login_reason: null,
  interactive_login_started_at: null,
  interactive_login_finished_at: null,
}

it('replaces terminal command prompts with GUI actions and updates status after a manual check', async () => {
  const user = userEvent.setup()
  const refreshed = '2026-12-08T03:18:00Z'
  let finishCheck!: () => void
  const flight = new Promise<void>((resolve) => { finishCheck = resolve })
  const check = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    await flight
    return HttpResponse.json({
      ...expired,
      status: 'valid',
      reason: null,
      checked_at: refreshed,
      refreshed_at: refreshed,
      cookie_updated_at: refreshed,
    })
  })
  server.use(http.get(endpoint, () => HttpResponse.json(expired)), http.post(`${endpoint}/check`, check))
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)

  expect(await screen.findByText('已失效')).toBeVisible()
  expect(screen.queryByRole('button', { name: /复制.*命令/ })).toBeNull()
  expect(screen.queryByText(/scripts\/zjw\//)).toBeNull()
  expect(screen.getByRole('button', { name: '打开网页登录' })).toBeEnabled()
  expect(screen.getByRole('button', { name: '更新本机账密' })).toBeEnabled()

  try {
    await user.click(screen.getByRole('button', { name: '立即检测' }))
    const checking = screen.getByRole('button', { name: '检测中…' })
    expect(checking).toBeDisabled()
    expect(screen.getByRole('button', { name: '打开网页登录' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '更新本机账密' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '尝试自动续登' })).toBeDisabled()
    await user.click(checking)
    expect(check).toHaveBeenCalledOnce()
  } finally {
    finishCheck()
  }
  expect(await screen.findByText('有效')).toBeVisible()
  expect(screen.getAllByText(new Date(refreshed).toLocaleString('zh-CN', { hour12: false }))).toHaveLength(3)
})

it('starts interactive web login, polls until valid convergence, and reports closed or timed-out windows', async () => {
  const user = userEvent.setup()
  const completedAt = '2026-12-08T05:00:00Z'
  let pollCount = 0
  let current: ZjwSessionDto = {
    ...expired,
    status: 'restricted',
    reason: '组卷网要求人工完成验证。',
  }

  const startLogin = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    pollCount = 0
    current = {
      ...current,
      interactive_login_status: 'running',
      interactive_login_reason: '已打开组卷网登录窗口，请在弹出的浏览器窗口中完成登录或人机验证，成功后将自动保存并关闭窗口。',
      interactive_login_started_at: '2026-12-08T04:59:00Z',
      interactive_login_finished_at: null,
    }
    return HttpResponse.json(current, { status: 202 })
  })

  server.use(
    http.get(endpoint, () => {
      if (current.interactive_login_status === 'running') {
        pollCount += 1
        if (pollCount >= 2) {
          current = {
            ...current,
            status: 'valid',
            reason: null,
            checked_at: completedAt,
            cookie_updated_at: completedAt,
            interactive_login_status: 'succeeded',
            interactive_login_reason: null,
            interactive_login_finished_at: completedAt,
          }
        }
      }
      return HttpResponse.json(current)
    }),
    http.post(`${endpoint}/login`, startLogin),
    http.get(`${endpoint}/login/frame`, () => new HttpResponse(null, {
      status: 204,
      headers: { 'X-Zjw-Login-Active': '1', 'X-Zjw-Frame-Seq': '0' },
    })),
  )

  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('访问受限')).toBeVisible()

  await user.click(screen.getByRole('button', { name: '打开网页登录' }))
  expect(startLogin).toHaveBeenCalledOnce()
  expect(await screen.findByRole('button', { name: '登录窗口已打开…' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '立即检测' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '尝试自动续登' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '更新本机账密' })).toBeDisabled()

  expect(await screen.findByText('组卷网网页登录成功，登录态已保存并更新为有效。')).toBeVisible()
  expect(screen.getByText('有效')).toBeVisible()
  expect(screen.getByRole('button', { name: '打开网页登录' })).toBeEnabled()

  // 验证窗口关闭与超时的清晰提示。
  server.use(
    http.post(`${endpoint}/login`, () => HttpResponse.json({
      ...expired,
      interactive_login_status: 'running',
      interactive_login_reason: '已打开组卷网登录窗口，请在弹出的浏览器窗口中完成登录或人机验证，成功后将自动保存并关闭窗口。',
    }, { status: 202 })),
    http.get(endpoint, () => HttpResponse.json({
      ...expired,
      interactive_login_status: 'cancelled',
      interactive_login_reason: '登录窗口已关闭，未完成组卷网登录。',
      interactive_login_finished_at: '2026-12-08T05:05:00Z',
    })),
    http.get(`${endpoint}/login/frame`, () => new HttpResponse(null, {
      status: 204,
      headers: { 'X-Zjw-Login-Active': '0', 'X-Zjw-Frame-Seq': '0' },
    })),
  )
  await user.click(screen.getByRole('button', { name: '打开网页登录' }))
  expect(await screen.findByText('登录窗口已关闭，未完成组卷网登录。')).toBeVisible()
  expect(screen.getByRole('button', { name: '打开网页登录' })).toBeEnabled()

  server.use(
    http.post(`${endpoint}/login`, () => HttpResponse.json({
      ...expired,
      interactive_login_status: 'running',
    }, { status: 202 })),
    http.get(endpoint, () => HttpResponse.json({
      ...expired,
      interactive_login_status: 'timeout',
      interactive_login_reason: '等待组卷网登录超时，登录窗口已自动关闭，请重新尝试。',
      interactive_login_finished_at: '2026-12-08T05:10:00Z',
    })),
    http.get(`${endpoint}/login/frame`, () => new HttpResponse(null, {
      status: 204,
      headers: { 'X-Zjw-Login-Active': '0', 'X-Zjw-Frame-Seq': '0' },
    })),
  )
  await user.click(screen.getByRole('button', { name: '打开网页登录' }))
  expect(await screen.findByText('等待组卷网登录超时，登录窗口已自动关闭，请重新尝试。')).toBeVisible()

  // 自动续登互斥冲突时给出清晰中文提示。
  server.use(
    http.post(`${endpoint}/login`, () => HttpResponse.json(
      {
        error: {
          code: 'RESOURCE_IN_USE',
          message: '组卷网登录态正在自动续登，请稍后再试。',
          details: { reason: 'zjw_renew_in_progress' },
        },
      },
      { status: 409 },
    )),
  )
  await user.click(screen.getByRole('button', { name: '打开网页登录' }))
  expect(await screen.findByText('打开网页登录失败。组卷网登录态正在自动续登，请稍后再试。')).toBeVisible()
})

it('manages local credentials via modal with password masking, state clearing, update, and confirmed clear', async () => {
  const user = userEvent.setup()
  let current: ZjwSessionDto = {
    ...expired,
    credentials_configured: false,
  }
  const savedPayloads: Array<{ username: string; password: string }> = []

  const putCredentials = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    const body = (await request.json()) as { username: string; password: string }
    savedPayloads.push(body)
    current = {
      ...current,
      credentials_configured: true,
    }
    return HttpResponse.json(current)
  })
  const deleteCredentials = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    current = {
      ...current,
      credentials_configured: false,
    }
    return HttpResponse.json(current)
  })

  server.use(
    http.get(endpoint, () => HttpResponse.json(current)),
    http.put(`${endpoint}/credentials`, putCredentials),
    http.delete(`${endpoint}/credentials`, deleteCredentials),
  )

  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('本机账密凭据：未配置')).toBeVisible()

  // 取消关闭后立即清空内存输入，不回显旧输入。
  await user.click(screen.getByRole('button', { name: '配置本机账密' }))
  const userInput = screen.getByLabelText('组卷网账号') as HTMLInputElement
  const passInput = screen.getByLabelText('组卷网密码') as HTMLInputElement
  expect(passInput.type).toBe('password')
  await user.type(userInput, 'draft-account')
  await user.type(passInput, 'draft-secret')
  await user.click(screen.getByRole('button', { name: '取消' }))
  expect(screen.queryByRole('dialog')).toBeNull()

  await user.click(screen.getByRole('button', { name: '配置本机账密' }))
  expect((screen.getByLabelText('组卷网账号') as HTMLInputElement).value).toBe('')
  expect((screen.getByLabelText('组卷网密码') as HTMLInputElement).value).toBe('')

  // 空白校拦截，不触发请求。
  await user.click(screen.getByRole('button', { name: '保存凭据' }))
  expect(await screen.findByText('请输入组卷网账号。')).toBeVisible()
  expect(putCredentials).not.toHaveBeenCalled()

  // 首次录入并提交。
  await user.type(screen.getByLabelText('组卷网账号'), ' teacher-01 ')
  await user.type(screen.getByLabelText('组卷网密码'), 'SuperSecret#1')
  await user.click(screen.getByRole('button', { name: '保存凭据' }))
  expect(putCredentials).toHaveBeenCalledOnce()
  expect(savedPayloads).toEqual([{ username: 'teacher-01', password: 'SuperSecret#1' }])
  expect(await screen.findByText('本机账密凭据：已配置')).toBeVisible()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText('teacher-01')).toBeNull()
  expect(screen.queryByText('SuperSecret#1')).toBeNull()

  // 更新按钮打开弹窗时不回显旧账号旧密码，且支持确认清除凭据。
  await user.click(screen.getByRole('button', { name: '更新本机账密' }))
  expect((screen.getByLabelText('组卷网账号') as HTMLInputElement).value).toBe('')
  expect((screen.getByLabelText('组卷网密码') as HTMLInputElement).value).toBe('')
  await user.click(screen.getByRole('button', { name: '清除已存凭据' }))
  expect(deleteCredentials).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认清除' }))
  expect(deleteCredentials).toHaveBeenCalledOnce()
  await waitFor(() => {
    expect(screen.getByText('本机账密凭据：未配置')).toBeVisible()
  })
  expect(screen.getByRole('button', { name: '配置本机账密' })).toBeVisible()
})

it('disables all interactive actions when unconfigured or when caller is not the owner', async () => {
  const unavailable: ZjwSessionDto = {
    ...expired,
    configured: false,
    owner_matches: false,
    status: 'unconfigured',
    reason: '请配置组卷网登录态。',
    checked_at: null,
    cookie_updated_at: null,
  }
  server.use(http.get(endpoint, () => HttpResponse.json(unavailable)))
  const card = renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('未配置')).toBeVisible()
  expect(screen.getByRole('button', { name: '打开网页登录' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '更新本机账密' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '立即检测' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '尝试自动续登' })).toBeDisabled()
  expect(screen.queryByRole('button', { name: /复制/ })).toBeNull()
  card.unmount()

  server.use(http.get(endpoint, () => HttpResponse.json({
    ...unavailable,
    configured: true,
    status: 'pending',
    reason: '当前管理员不是该登录态的归属用户。',
  })))
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('当前管理员不是该登录态的归属用户。')).toBeVisible()
  expect(screen.getByRole('button', { name: '打开网页登录' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '更新本机账密' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '立即检测' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '尝试自动续登' })).toBeDisabled()
})

it('triggers manual semi-auto renewal with mutual exclusion and renders readiness indicators', async () => {
  const user = userEvent.setup()
  const attempted = '2026-12-08T04:18:00Z'
  let finishRenew!: () => void
  const flight = new Promise<void>((resolve) => { finishRenew = resolve })
  const renew = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    await flight
    return HttpResponse.json({
      ...expired,
      status: 'valid',
      reason: null,
      checked_at: attempted,
      refreshed_at: attempted,
      cookie_updated_at: attempted,
      renew_attempted_at: attempted,
      auto_check_enabled: true,
      auto_renew_enabled: true,
      credentials_configured: true,
    })
  })
  server.use(http.get(endpoint, () => HttpResponse.json(expired)), http.post(`${endpoint}/renew`, renew))
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)

  expect(await screen.findByText('已失效')).toBeVisible()
  expect(screen.getByText('本机账密凭据：已配置')).toBeVisible()
  expect(screen.getByText('失效自动续登：未开启')).toBeVisible()

  try {
    await user.click(screen.getByRole('button', { name: '尝试自动续登' }))
    const renewingBtn = screen.getByRole('button', { name: '续登中…' })
    expect(renewingBtn).toBeDisabled()
    expect(screen.getByRole('button', { name: '立即检测' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '打开网页登录' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '更新本机账密' })).toBeDisabled()
    await user.click(renewingBtn)
    expect(renew).toHaveBeenCalledOnce()
  } finally {
    finishRenew()
  }

  expect(await screen.findByText('有效')).toBeVisible()
  expect(screen.getByText('失效自动续登：已开启')).toBeVisible()
  expect(screen.getByText('后台定时巡检：已开启')).toBeVisible()
  expect(screen.getAllByText(new Date(attempted).toLocaleString('zh-CN', { hour12: false }))).toHaveLength(4)
})

it('does not mount the card or load session status for a regular user', () => {
  const load = vi.fn()
  server.use(http.get(endpoint, () => {
    load()
    return HttpResponse.json(expired)
  }))
  renderWithAuth(<ZjwSessionSettings loginPollIntervalMs={20} />, testRegularUser)
  expect(screen.queryByRole('region', { name: '组卷网登录态' })).toBeNull()
  expect(load).not.toHaveBeenCalled()
})

it('retries transient polling failures, allows manual resync after stall, clears password on save failure, and uses extended renew timeout', async () => {
  const user = userEvent.setup()
  const runningState: ZjwSessionDto = {
    ...expired,
    interactive_login_status: 'running',
    interactive_login_reason: '已打开组卷网登录窗口。',
    interactive_login_started_at: '2026-12-12T03:10:00Z',
  }
  const succeededState: ZjwSessionDto = {
    ...expired,
    status: 'valid',
    reason: null,
    checked_at: '2026-12-12T03:12:00Z',
    cookie_updated_at: '2026-12-12T03:12:00Z',
    interactive_login_status: 'succeeded',
    interactive_login_reason: null,
    interactive_login_started_at: '2026-12-12T03:10:00Z',
    interactive_login_finished_at: '2026-12-12T03:12:01Z',
  }

  // P1-5a: 单次轮询瞬时失败后自动退避重试并清除错误、收敛到 valid。
  let pollAttempt = 0
  server.use(
    http.get(endpoint, () => {
      pollAttempt += 1
      if (pollAttempt === 1) return HttpResponse.json(expired)
      if (pollAttempt === 2) return new HttpResponse(null, { status: 500 })
      if (pollAttempt === 3) return HttpResponse.json(runningState)
      return HttpResponse.json(succeededState)
    }),
    http.post(`${endpoint}/login`, () => HttpResponse.json(runningState, { status: 202 })),
    http.get(`${endpoint}/login/frame`, () => new HttpResponse(null, {
      status: 204,
      headers: { 'X-Zjw-Login-Active': '1', 'X-Zjw-Frame-Seq': '0' },
    })),
  )
  const firstCard = renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={10} />)
  await user.click(await screen.findByRole('button', { name: '打开网页登录' }))
  expect(await screen.findByText('组卷网网页登录成功，登录态已保存并更新为有效。')).toBeVisible()
  expect(screen.queryByRole('alert')).toBeNull()
  firstCard.unmount()

  // P1-5b: 连续失败达到上限进入停滞态并提供「重新同步状态」手工恢复按钮。
  let stalledPolls = 0
  let recovered = false
  server.use(
    http.get(endpoint, () => {
      if (recovered) return HttpResponse.json(succeededState)
      stalledPolls += 1
      if (stalledPolls === 1) return HttpResponse.json(expired)
      return new HttpResponse(null, { status: 500 })
    }),
    http.post(`${endpoint}/login`, () => HttpResponse.json(runningState, { status: 202 })),
    http.get(`${endpoint}/login/frame`, () => new HttpResponse(null, {
      status: 204,
      headers: { 'X-Zjw-Login-Active': '1', 'X-Zjw-Frame-Seq': '0' },
    })),
    http.put(`${endpoint}/credentials`, () => new HttpResponse(null, { status: 500 })),
  )
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={5} />)
  await user.click(await screen.findByRole('button', { name: '打开网页登录' }))
  const resyncBtn = await screen.findByRole('button', { name: '重新同步状态' })
  expect(resyncBtn).toBeVisible()
  recovered = true
  await user.click(resyncBtn)
  expect(await screen.findByText('组卷网网页登录成功，登录态已保存并更新为有效。')).toBeVisible()
  expect(screen.queryByRole('button', { name: '重新同步状态' })).toBeNull()

  // P2-1: 保存凭据请求失败后也必须立即清空密码输入状态。
  await user.click(screen.getByRole('button', { name: '更新本机账密' }))
  await user.type(screen.getByLabelText('组卷网账号'), 'teacher-fail')
  await user.type(screen.getByLabelText('组卷网密码'), 'FailPass#123')
  await user.click(screen.getByRole('button', { name: '保存凭据' }))
  expect(await screen.findByText(/保存凭据失败/)).toBeVisible()
  expect((screen.getByLabelText('组卷网密码') as HTMLInputElement).value).toBe('')
  await user.click(screen.getByRole('button', { name: '取消' }))

  // P2-2: renewZjwSession 显式使用高于后端续登子进程上限的长超时配置。
  const { api } = await import('@/lib/api/client')
  const { renewZjwSession } = await import('@/lib/api/settings')
  const postSpy = vi.spyOn(api, 'post').mockResolvedValueOnce({ data: succeededState } as never)
  await renewZjwSession()
  expect(postSpy).toHaveBeenCalledWith('/settings/zjw-session/renew', undefined, { timeout: 75000 })
  postSpy.mockRestore()
})

it('renders embedded live login canvas, forwards pointer and key inputs, and cancels via DELETE', async () => {
  const user = userEvent.setup()
  const runningState: ZjwSessionDto = {
    ...expired,
    interactive_login_status: 'running',
    interactive_login_reason: '组卷网实时登录画面已就绪。',
    interactive_login_started_at: '2026-12-14T02:00:00Z',
  }
  const cancelledState: ZjwSessionDto = {
    ...expired,
    interactive_login_status: 'cancelled',
    interactive_login_reason: '登录窗口已关闭，未完成组卷网登录。',
    interactive_login_finished_at: '2026-12-14T02:01:00Z',
  }
  let current: ZjwSessionDto = expired
  let frameRequests = 0
  const receivedInputs: unknown[] = []
  let cancelCalled = 0

  const createObjSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:zjw-frame-1')
  const revokeObjSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})

  try {
    server.use(
      http.get(endpoint, () => HttpResponse.json(current)),
      http.post(`${endpoint}/login`, () => {
        current = runningState
        return HttpResponse.json(current, { status: 202 })
      }),
      http.get(`${endpoint}/login/frame`, ({ request }) => {
        frameRequests += 1
        const url = new URL(request.url)
        if (url.searchParams.get('since') === '0') {
          return new HttpResponse(new Uint8Array([0xff, 0xd8, 0xff, 0xe0]), {
            status: 200,
            headers: {
              'Content-Type': 'image/jpeg',
              'X-Zjw-Frame-Seq': '1',
              'X-Zjw-Login-Active': '1',
            },
          })
        }
        return new HttpResponse(null, {
          status: 204,
          headers: {
            'X-Zjw-Frame-Seq': '1',
            'X-Zjw-Login-Active': current.interactive_login_status === 'running' ? '1' : '0',
          },
        })
      }),
      http.post(`${endpoint}/login/input`, async ({ request }) => {
        expect(request.headers.get('X-CSRF-Request')).toBe('1')
        const body = (await request.json()) as { events: unknown[] }
        receivedInputs.push(...body.events)
        return HttpResponse.json({ accepted: true })
      }),
      http.delete(`${endpoint}/login`, ({ request }) => {
        expect(request.headers.get('X-CSRF-Request')).toBe('1')
        cancelCalled += 1
        current = cancelledState
        return HttpResponse.json(current)
      }),
    )

    renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={50} />)
    await user.click(await screen.findByRole('button', { name: '打开网页登录' }))

    const dialog = await screen.findByRole('dialog', { name: '组卷网网页登录' })
    expect(dialog).toBeVisible()
    const frameImg = await screen.findByAltText('组卷网实时登录画面')
    expect(frameImg).toHaveAttribute('src', 'blob:zjw-frame-1')
    expect(frameRequests).toBeGreaterThanOrEqual(1)

    const stage = screen.getByRole('application', { name: '组卷网实时登录画面' })
    fireEvent.pointerDown(stage, { clientX: 120, clientY: 220, button: 0, pointerId: 1 })
    fireEvent.pointerUp(stage, { clientX: 180, clientY: 220, button: 0, pointerId: 1 })
    fireEvent.keyDown(stage, { key: 'a' })
    fireEvent.keyDown(stage, { key: 'Enter' })
    await user.click(screen.getByRole('button', { name: '刷新登录页' }))

    await waitFor(() => {
      expect(receivedInputs).toEqual([
        { type: 'mouse_down', x: 120, y: 220, button: 'left' },
        { type: 'mouse_up', x: 180, y: 220, button: 'left' },
        { type: 'insert_text', text: 'a' },
        { type: 'key_press', key: 'Enter' },
        { type: 'reload' },
      ])
    })

    await user.click(screen.getByRole('button', { name: '取消并关闭' }))
    expect(cancelCalled).toBe(1)
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: '组卷网网页登录' })).toBeNull()
    })
    expect(await screen.findByText('登录窗口已关闭，未完成组卷网登录。')).toBeVisible()
    expect(revokeObjSpy).toHaveBeenCalledWith('blob:zjw-frame-1')
  } finally {
    createObjSpy.mockRestore()
    revokeObjSpy.mockRestore()
  }
})


it('renders estimated expiry, maintenance health, renewal result, and newest-first history with backend reasons', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-12-15T08:00:00Z'))
  try {
    const expiresAt = '2026-12-15T10:30:00Z'
    const session: ZjwSessionDto = {
      ...expired,
      status: 'valid',
      reason: null,
      checked_at: '2026-12-15T07:55:00Z',
      refreshed_at: '2026-12-15T07:30:00Z',
      auth_expires_at: expiresAt,
      maintenance: {
        health: 'healthy',
        last_background_at: '2026-12-15T07:30:00Z',
        next_scheduled_at: '2026-12-15T08:30:00Z',
        history: [
          {
            at: '2026-12-15T07:30:00Z',
            action: 'renew',
            source: 'scheduled',
            outcome: 'valid',
            reason: '后台自动续登成功，登录态已更新。',
          },
          {
            at: '2026-12-15T07:00:00Z',
            action: 'check',
            source: 'scheduled',
            outcome: 'skipped',
            reason: '当前有导入任务占用登录态，已按策略跳过巡检。',
          },
          {
            at: '2026-12-15T06:30:00Z',
            action: 'renew',
            source: 'manual',
            outcome: 'failed',
            reason: '自动续登失败，请手动检查登录态。',
          },
          {
            at: '2026-12-15T06:20:00Z',
            action: 'check',
            source: 'update',
            outcome: 'valid',
            reason: null,
          },
        ],
      },
    }
    server.use(http.get(endpoint, () => HttpResponse.json(session)))
    renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)

    expect(await screen.findByText('有效')).toBeVisible()
    expect(screen.getByText('预计到期')).toBeVisible()
    expect(screen.getByText(new Date(expiresAt).toLocaleString('zh-CN', { hour12: false }))).toBeVisible()
    expect(screen.getByText('剩余 2 小时 30 分钟')).toBeVisible()
    expect(screen.getByText('正常')).toBeVisible()
    expect(screen.getByText(/^上次执行：/)).toHaveTextContent(
      new Date('2026-12-15T07:30:00Z').toLocaleString('zh-CN', { hour12: false }),
    )
    expect(screen.getByText('下次计划执行')).toBeVisible()
    expect(screen.getByText(new Date('2026-12-15T08:30:00Z').toLocaleString('zh-CN', { hour12: false }))).toBeVisible()
    expect(screen.getByText('上次续登结果')).toBeVisible()
    expect(screen.getByText('续登成功')).toBeVisible()
    expect(screen.getAllByText('后台自动续登成功，登录态已更新。').length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText('暂无记录')).toBeNull()

    fireEvent.click(screen.getByText('维护记录（4）'))
    const details = screen.getByText('维护记录（4）').closest('details')!
    const records = within(details).getAllByRole('listitem')
    expect(records).toHaveLength(4)
    expect(records[0]).toHaveTextContent('来源：定时任务 · 续登：有效')
    expect(records[0]).toHaveTextContent('后台自动续登成功，登录态已更新。')
    expect(records[1]).toHaveTextContent('来源：定时任务 · 检测：已跳过')
    expect(records[1]).toHaveTextContent('当前有导入任务占用登录态，已按策略跳过巡检。')
    expect(records[2]).toHaveTextContent('来源：手动操作 · 续登：失败')
    expect(records[2]).toHaveTextContent('自动续登失败，请手动检查登录态。')
    expect(records[3]).toHaveTextContent('来源：凭证更新 · 检测：有效')
  } finally {
    vi.useRealTimers()
  }
})

it('turns a valid session pending when its estimated expiry passes without another session response', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-15T08:00:00Z'))
  try {
    const session: ZjwSessionDto = {
      ...expired,
      status: 'valid',
      reason: null,
      auth_expires_at: '2026-12-15T08:00:30Z',
      maintenance: {
        health: 'healthy',
        last_background_at: '2026-12-15T07:30:00Z',
        next_scheduled_at: '2026-12-15T09:00:00Z',
        history: [],
      },
    }
    let getCount = 0
    server.use(http.get(endpoint, () => {
      getCount += 1
      return HttpResponse.json(session)
    }))
    renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })

    expect(screen.getByText('有效')).toBeVisible()
    expect(screen.getByText('剩余不足 1 分钟')).toBeVisible()
    expect(getCount).toBe(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })

    expect(screen.getByText('待检测')).toBeVisible()
    expect(screen.getByText('已到预计到期时间，请重新检测登录态。')).toBeVisible()
    expect(screen.getByText('已到预计到期时间')).toBeVisible()
    expect(screen.queryByText('有效')).toBeNull()
    expect(getCount).toBe(1)
  } finally {
    vi.useRealTimers()
  }
})

it('reloads the session when the page becomes visible again, but skips refreshes while hidden', async () => {
  let hidden = false
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  try {
    let current: ZjwSessionDto = {
      ...expired,
      auth_expires_at: '2099-01-01T00:00:00Z',
    }
    let getCount = 0
    server.use(http.get(endpoint, () => {
      getCount += 1
      return HttpResponse.json(current)
    }))
    renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
    expect(await screen.findByText('已失效')).toBeVisible()
    expect(getCount).toBe(1)

    hidden = true
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(getCount).toBe(1)

    current = {
      ...expired,
      status: 'valid',
      reason: null,
      auth_expires_at: '2099-01-01T00:00:00Z',
    }
    hidden = false
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => {
      expect(getCount).toBe(2)
    })
    expect(await screen.findByText('有效')).toBeVisible()
  } finally {
    Reflect.deleteProperty(document, 'hidden')
  }
})

it('ignores an in-flight background refresh that resolves after a manual check has updated the session', async () => {
  const user = userEvent.setup()
  const initial: ZjwSessionDto = {
    ...expired,
    auth_expires_at: '2099-01-01T00:00:00Z',
    maintenance: {
      health: 'healthy',
      last_background_at: '2026-12-15T07:00:00Z',
      next_scheduled_at: '2026-12-15T08:00:00Z',
      history: [],
    },
  }
  const checked: ZjwSessionDto = {
    ...initial,
    status: 'valid',
    reason: null,
    checked_at: '2026-12-15T08:05:00Z',
    refreshed_at: '2026-12-15T08:05:00Z',
    cookie_updated_at: '2026-12-15T08:05:00Z',
    auth_expires_at: '2099-02-01T00:00:00Z',
    maintenance: {
      ...initial.maintenance!,
      last_background_at: '2026-12-15T08:05:00Z',
    },
  }
  const stale: ZjwSessionDto = {
    ...initial,
    checked_at: '2026-12-15T07:00:00Z',
  }
  let getCount = 0
  let resolveBackground!: () => void
  server.use(
    http.get(endpoint, async () => {
      getCount += 1
      if (getCount === 1) return HttpResponse.json(initial)
      await new Promise<void>((resolve) => { resolveBackground = resolve })
      return HttpResponse.json(stale)
    }),
    http.post(`${endpoint}/check`, () => HttpResponse.json(checked)),
  )
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('已失效')).toBeVisible()

  // 初始状态渲染后，等待刷新监听器完成注册并收到首个后台请求。
  await waitFor(() => {
    if (getCount === 1) fireEvent(window, new Event('focus'))
    expect(resolveBackground).toBeTypeOf('function')
  })
  expect(getCount).toBe(2)

  await user.click(screen.getByRole('button', { name: '立即检测' }))
  expect(await screen.findByText('有效')).toBeVisible()
  expect(screen.queryByText('已失效')).toBeNull()

  await act(async () => {
    resolveBackground()
    await new Promise((resolve) => setTimeout(resolve, 0))
  })

  expect(screen.getByText('有效')).toBeVisible()
  expect(screen.queryByText('已失效')).toBeNull()
  expect(screen.queryByText('已到预计到期时间')).toBeNull()
})

it('renders every maintenance health state and falls back safely when optional expiry fields are absent', async () => {
  const healthCases = [
    ['disabled', '未开启'],
    ['unknown', '暂无执行数据'],
    ['healthy', '正常'],
    ['overdue', '已逾期'],
    ['error', '执行异常'],
  ] as const
  for (const [health, label] of healthCases) {
    server.use(http.get(endpoint, () => HttpResponse.json({
      ...expired,
      status: 'valid',
      reason: null,
      auto_check_enabled: health !== 'disabled',
      auth_expires_at: '2026-12-15T10:30:00Z',
      maintenance: {
        health,
        last_background_at: '2026-12-15T07:30:00Z',
        next_scheduled_at: '2026-12-15T08:30:00Z',
        history: [],
      },
    })))
    const card = renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
    expect(await screen.findByText(label)).toBeVisible()
    if (health === 'overdue') {
      expect(screen.getByRole('alert')).toHaveTextContent('后台巡检已逾期，请检查本机后台服务。可点击「立即检测」确认登录态。')
    }
    if (health === 'disabled') {
      expect(screen.queryByText(new Date('2026-12-15T08:30:00Z').toLocaleString('zh-CN', { hour12: false }))).toBeNull()
    }
    card.unmount()
  }

  server.use(http.get(endpoint, () => HttpResponse.json({
    ...expired,
    status: 'valid',
    reason: null,
    auto_check_enabled: true,
    auth_expires_at: null,
    maintenance: null,
  })))
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('暂无执行数据')).toBeVisible()
  expect(screen.getByText('到期时间未知')).toBeVisible()
  expect(screen.getByText('暂无记录')).toBeVisible()
  expect(screen.getByText('维护记录（0）')).toBeVisible()
})

it('hides expiry and maintenance details for unconfigured sessions and non-owner administrators', async () => {
  const maintenance: NonNullable<ZjwSessionDto['maintenance']> = {
    health: 'overdue',
    last_background_at: '2026-12-15T07:30:00Z',
    next_scheduled_at: '2026-12-15T08:30:00Z',
    history: [
      {
        at: '2026-12-15T07:30:00Z',
        action: 'login',
        source: 'login',
        outcome: 'valid',
        reason: '后台自动续登成功，登录态已更新。',
      },
    ],
  }
  const base: ZjwSessionDto = {
    ...expired,
    status: 'valid',
    reason: null,
    auth_expires_at: '2026-12-15T10:30:00Z',
    maintenance,
  }

  server.use(http.get(endpoint, () => HttpResponse.json({
    ...base,
    configured: false,
    owner_matches: false,
    status: 'unconfigured',
  })))
  const first = renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('未配置')).toBeVisible()
  expect(screen.queryByText('预计到期')).toBeNull()
  expect(screen.queryByText('后台执行')).toBeNull()
  expect(screen.queryByText(/维护记录/)).toBeNull()
  expect(screen.queryByText('后台巡检已逾期，请检查本机后台服务。可点击「立即检测」确认登录态。')).toBeNull()
  expect(screen.queryByText('后台自动续登成功，登录态已更新。')).toBeNull()
  first.unmount()

  server.use(http.get(endpoint, () => HttpResponse.json({
    ...base,
    configured: true,
    owner_matches: false,
    status: 'pending',
    reason: '当前管理员不是该登录态的归属用户。',
  })))
  renderAsAdministrator(<ZjwSessionSettings loginPollIntervalMs={20} />)
  expect(await screen.findByText('当前管理员不是该登录态的归属用户。')).toBeVisible()
  expect(screen.queryByText('预计到期')).toBeNull()
  expect(screen.queryByText('后台执行')).toBeNull()
  expect(screen.queryByText(/维护记录/)).toBeNull()
  expect(screen.queryByText('后台巡检已逾期，请检查本机后台服务。可点击「立即检测」确认登录态。')).toBeNull()
  expect(screen.queryByText('后台自动续登成功，登录态已更新。')).toBeNull()
})
