// 模块职责：复现恢复时把「未知 200 协议体」当成「不存在」并清记录的缺陷。

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ComposerPage } from '@/features/paper-composer/ComposerPage'
import { loadRecovery, storeRecovery } from '@/features/paper-composer/recovery'
import type { ComposerRecovery } from '@/features/paper-composer/types'
import { server } from '../msw/server'
import {
  composerOptions,
  conditionsA,
  identityA,
  ownerA,
  previewA,
  requestKeyA,
  savedA,
} from '../paper-composer-fixtures'

const BASE = 'http://localhost:3000/api/v1'
const GENERATE = `${BASE}/paper-composer/previews`
const IDENTITY = `${BASE}/paper-composer/identity`
const OPTIONS = `${BASE}/paper-composer/options`
const PAPER = `${BASE}/composed-papers/${previewA.id}`
const WRONG_PAPER_ID = '00000000-0000-0000-0000-0000000000ff'

const PENDING_RECORD: ComposerRecovery = {
  version: 1,
  draft: conditionsA,
  generation: { request_key: requestKeyA, conditions: conditionsA },
  previewId: previewA.id,
  pendingSave: {
    paperId: previewA.id,
    body: { title: '测试保存卷', preview_hash: previewA.preview_hash },
  },
}

function expectOnlyRetryPanel() {
  expect(screen.queryByRole('spinbutton', { name: '选择题题量' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '自动生成' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存试卷' })).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '已保存试卷' })).not.toBeInTheDocument()
  // 未知协议体不等于「不存在」，不得用清除记录的语气误导用户。
  expect(screen.queryByText(/不存在/)).not.toBeInTheDocument()
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-08T01:00:00Z'))
  sessionStorage.clear()
  window.history.replaceState(null, '', '/paper-composer')
  server.use(
    http.get(IDENTITY, () => HttpResponse.json(identityA)),
    http.get(OPTIONS, () => HttpResponse.json(composerOptions)),
  )
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ComposerPage protocol recovery', () => {
  it('keeps the record when the paper read returns an unknown 200 body instead of a saved paper', async () => {
    storeRecovery(sessionStorage, ownerA, PENDING_RECORD)

    let paperReads = 0
    let previewReads = 0
    let generations = 0
    let saves = 0
    server.use(
      http.post(GENERATE, () => {
        generations += 1
        return HttpResponse.json({ result_status: 'complete', counts: {}, preview: previewA })
      }),
      http.post(`${GENERATE}/:id/save`, () => {
        saves += 1
        return HttpResponse.json(savedA)
      }),
      // 保存其实已成功，但响应体缺 items：这是未知协议体，不是 404/401/403。
      http.get(PAPER, () => {
        paperReads += 1
        return paperReads === 1
          ? HttpResponse.json({ ...savedA, items: [] })
          : HttpResponse.json(savedA)
      }),
      http.get(`${GENERATE}/${previewA.id}`, () => {
        previewReads += 1
        return HttpResponse.json(previewA)
      }),
    )

    render(<ComposerPage />)

    // 首次未知 200：保留原记录与待保存输入，只允许显式重试恢复。
    expect(await screen.findByRole('button', { name: '重试恢复' })).toBeInTheDocument()
    expect(loadRecovery(sessionStorage, ownerA)).toEqual(PENDING_RECORD)
    expectOnlyRetryPanel()
    expect(generations).toBe(0)
    expect(saves).toBe(0)
    expect(previewReads).toBe(0)

    // 显式重试恢复：第二次读到合法 savedA，接受它并清掉 pendingSave，但不换生成 key、不发 POST。
    fireEvent.click(screen.getByRole('button', { name: '重试恢复' }))
    expect(await screen.findByRole('heading', { name: '已保存试卷' })).toBeInTheDocument()
    await waitFor(() => expect(paperReads).toBe(2))
    expect(loadRecovery(sessionStorage, ownerA)?.pendingSave).toBeNull()
    expect(loadRecovery(sessionStorage, ownerA)?.generation?.request_key).toBe(requestKeyA)
    expect(loadRecovery(sessionStorage, ownerA)?.previewId).toBe(savedA.id)
    expect(generations).toBe(0)
    expect(saves).toBe(0)
    expect(previewReads).toBe(0)
  })

  it('keeps the pending save when a saved body passes shape checks but has an incomplete snapshot', async () => {
    storeRecovery(sessionStorage, ownerA, PENDING_RECORD)

    let paperReads = 0
    let previewReads = 0
    let saves = 0
    const incomplete = { ...savedA, items: [{ ...savedA.items[0], snapshot: { question_type: 'choice' } }] }
    server.use(
      http.post(`${GENERATE}/:id/save`, () => {
        saves += 1
        return HttpResponse.json(savedA)
      }),
      http.get(PAPER, () => {
        paperReads += 1
        return paperReads === 1 ? HttpResponse.json(incomplete) : HttpResponse.json(savedA)
      }),
      http.get(`${GENERATE}/${previewA.id}`, () => {
        previewReads += 1
        return HttpResponse.json(previewA)
      }),
    )

    render(<ComposerPage />)

    // 结构合法但快照不完整：不得先清掉待保存的标题与签名，再以「快照异常」拒绝。
    expect(await screen.findByRole('status')).toHaveTextContent('原请求已保留')
    expect(loadRecovery(sessionStorage, ownerA)?.pendingSave?.body.title).toBe('测试保存卷')
    expect(loadRecovery(sessionStorage, ownerA)?.pendingSave?.body.preview_hash).toBe(previewA.preview_hash)
    expect(loadRecovery(sessionStorage, ownerA)).toEqual(PENDING_RECORD)
    expectOnlyRetryPanel()
    expect(saves).toBe(0)
    expect(previewReads).toBe(0)

    fireEvent.click(await screen.findByRole('button', { name: '重试恢复' }))
    expect(await screen.findByRole('heading', { name: '已保存试卷' })).toBeInTheDocument()
    await waitFor(() => expect(paperReads).toBe(2))
    expect(loadRecovery(sessionStorage, ownerA)?.pendingSave).toBeNull()
    expect(loadRecovery(sessionStorage, ownerA)?.generation?.request_key).toBe(requestKeyA)
    expect(saves).toBe(0)
  })
  it('keeps the record when a valid saved paper belongs to another id', async () => {
    storeRecovery(sessionStorage, ownerA, PENDING_RECORD)

    let previewReads = 0
    let saves = 0
    server.use(
      http.post(`${GENERATE}/:id/save`, () => {
        saves += 1
        return HttpResponse.json(savedA)
      }),
      http.get(PAPER, () => HttpResponse.json({ ...savedA, id: WRONG_PAPER_ID })),
      http.get(`${GENERATE}/${previewA.id}`, () => {
        previewReads += 1
        return HttpResponse.json(previewA)
      }),
    )

    render(<ComposerPage />)

    expect(await screen.findByRole('button', { name: '重试恢复' })).toBeInTheDocument()
    // 不接受错误卷，也不因此丢弃仍可重试的原记录。
    expect(loadRecovery(sessionStorage, ownerA)).toEqual(PENDING_RECORD)
    expectOnlyRetryPanel()
    expect(saves).toBe(0)
    expect(previewReads).toBe(0)
  })
})
