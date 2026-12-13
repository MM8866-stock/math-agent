import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import { ZjwSessionSettings } from '@/features/settings/ZjwSessionSettings'
import type { ZjwSessionDto } from '@/lib/api'
import { renderAsAdministrator, renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'

const endpoint = 'http://localhost:3000/api/v1/settings/zjw-session'
const command = 'node scripts/zjw/login-cookie.mjs'
const credentialsCommand = 'node scripts/zjw/set-credentials.mjs'
const expired: ZjwSessionDto = {
  configured: true,
  owner_matches: true,
  status: 'expired',
  reason: '组卷网登录态已失效，请在本机重新登录。',
  checked_at: '2026-12-08T00:17:00Z',
  refreshed_at: null,
  cookie_updated_at: '2026-12-07T12:00:00Z',
  login_command: command,
  auto_check_enabled: false,
  auto_renew_enabled: false,
  credentials_configured: true,
  renew_attempted_at: null,
}

it('copies the renewal command and renders the latest result after one manual check', async () => {
  const user = userEvent.setup()
  const refreshed = '2026-12-08T03:18:00Z'
  let finishCheck!: () => void
  const flight = new Promise<void>((resolve) => { finishCheck = resolve })
  const check = vi.fn(async ({ request }: { request: Request }) => {
    expect(request.headers.get('X-CSRF-Request')).toBe('1')
    await flight
    return HttpResponse.json({
      ...expired, status: 'valid', reason: null,
      checked_at: refreshed, refreshed_at: refreshed, cookie_updated_at: refreshed,
    })
  })
  server.use(http.get(endpoint, () => HttpResponse.json(expired)), http.post(`${endpoint}/check`, check))
  renderAsAdministrator(<ZjwSessionSettings />)

  expect(await screen.findByText('已失效')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '复制登录命令' }))
  expect(await navigator.clipboard.readText()).toBe(command)
  expect(screen.getByText('命令已复制。')).toBeVisible()

  try {
    await user.click(screen.getByRole('button', { name: '立即检测' }))
    const checking = screen.getByRole('button', { name: '检测中…' })
    expect(checking).toBeDisabled()
    await user.click(checking)
    expect(check).toHaveBeenCalledOnce()
  } finally {
    finishCheck()
  }
  expect(await screen.findByText('有效')).toBeVisible()
  expect(screen.queryByRole('button', { name: '复制登录命令' })).toBeNull()
  expect(screen.getAllByText(new Date(refreshed).toLocaleString('zh-CN', { hour12: false }))).toHaveLength(3)
})

it('shows configuration guidance and requires the owner to check a configured session', async () => {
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
  const card = renderAsAdministrator(<ZjwSessionSettings />)
  expect(await screen.findByText('未配置')).toBeVisible()
  expect(screen.getByText('ZJW_COOKIE_FILE')).toBeVisible()
  expect(screen.getByText('ZJW_COOKIE_OWNER_ID')).toBeVisible()
  expect(screen.getByRole('button', { name: '立即检测' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '尝试自动续登' })).toBeDisabled()
  card.unmount()

  server.use(http.get(endpoint, () => HttpResponse.json({
    ...unavailable, configured: true, status: 'pending',
    reason: '当前管理员不是该登录态的归属用户。',
  })))
  renderAsAdministrator(<ZjwSessionSettings />)
  expect(await screen.findByText('当前管理员不是该登录态的归属用户。')).toBeVisible()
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
  renderAsAdministrator(<ZjwSessionSettings />)

  expect(await screen.findByText('已失效')).toBeVisible()
  expect(screen.getByText('本机账密凭据：已配置')).toBeVisible()
  expect(screen.getByText('失效自动续登：未开启')).toBeVisible()

  await user.click(screen.getByRole('button', { name: '复制凭据命令' }))
  expect(await navigator.clipboard.readText()).toBe(credentialsCommand)

  try {
    await user.click(screen.getByRole('button', { name: '尝试自动续登' }))
    const renewingBtn = screen.getByRole('button', { name: '续登中…' })
    expect(renewingBtn).toBeDisabled()
    expect(screen.getByRole('button', { name: '立即检测' })).toBeDisabled()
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
  renderWithAuth(<ZjwSessionSettings />, testRegularUser)
  expect(screen.queryByRole('region', { name: '组卷网登录态' })).toBeNull()
  expect(load).not.toHaveBeenCalled()
})
