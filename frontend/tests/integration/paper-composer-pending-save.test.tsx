// 模块职责：复现两个未决的保存 UI 问题——恢复网络失败仍放行表单、以及过期后无法重试原保存。

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ComposerPage } from '@/features/paper-composer/ComposerPage'
import { loadRecovery, storeRecovery } from '@/features/paper-composer/recovery'
import type { ComposerRecovery, GenerateInput } from '@/features/paper-composer/types'
import { server } from '../msw/server'
import {
  composerOptions,
  conditionsA,
  generationResultA,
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
const SAVE = `${GENERATE}/:id/save`

function setCount(name: string, value: string) {
  fireEvent.change(screen.getByRole('spinbutton', { name }), { target: { value } })
}

function setOnlyChoice(value: string) {
  setCount('选择题题量', value)
  setCount('填空题题量', '0')
  setCount('解答题题量', '0')
  setCount('证明题题量', '0')
}

function click(name: string) {
  fireEvent.click(screen.getByRole('button', { name }))
}

/** 恢复失败时页面不得出现可操作的表单：没有题量输入，也没有可点的生成按钮。 */
function expectNoUsableComposerForm() {
  expect(screen.queryByRole('spinbutton', { name: '选择题题量' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '自动生成' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存试卷' })).not.toBeInTheDocument()
}

beforeEach(() => {
  // 只伪造 Date：过期判断依赖真实时钟读数，但定时器不能挂起测试。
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

describe('ComposerPage pending save', () => {
  it('keeps the original pending save and only offers retry when recovery hits a network error', async () => {
    const record: ComposerRecovery = {
      version: 1,
      draft: conditionsA,
      generation: { request_key: requestKeyA, conditions: conditionsA },
      previewId: previewA.id,
      pendingSave: {
        paperId: previewA.id,
        body: { title: '测试保存卷', preview_hash: previewA.preview_hash },
      },
    }
    storeRecovery(sessionStorage, ownerA, record)

    const generations: GenerateInput[] = []
    let saveCalls = 0
    let previewReads = 0
    let paperReads = 0
    server.use(
      http.post(GENERATE, async ({ request }) => {
        generations.push((await request.json()) as GenerateInput)
        return HttpResponse.json(generationResultA)
      }),
      http.post(SAVE, () => {
        saveCalls += 1
        return HttpResponse.json(savedA)
      }),
      // 第一次恢复读卷遇到 503：响应丢失，不是 404，因此不得改读 preview。
      http.get(`${BASE}/composed-papers/${previewA.id}`, () => {
        paperReads += 1
        return paperReads === 1
          ? HttpResponse.json({ error: { code: 'SERVICE_UNAVAILABLE', message: '稍后重试' } }, { status: 503 })
          : HttpResponse.json(savedA)
      }),
      http.get(`${GENERATE}/${previewA.id}`, () => {
        previewReads += 1
        return HttpResponse.json(previewA)
      }),
    )

    render(<ComposerPage />)

    // 恢复失败只能给显式重试；表单不得看似可用，也不得自动重新组卷。
    expect(await screen.findByRole('button', { name: '重试恢复' })).toBeInTheDocument()
    expectNoUsableComposerForm()
    expect(generations).toHaveLength(0)
    expect(saveCalls).toBe(0)
    expect(previewReads).toBe(0)
    // 原记录（含待保存输入）必须原样保留，供用户重试。
    expect(loadRecovery(sessionStorage, ownerA)).toEqual(record)

    // 显式重试恢复：读卷得到已保存试卷，直接展示 saved 并清掉 pending。
    click('重试恢复')
    expect(await screen.findByRole('heading', { name: '已保存试卷' })).toBeInTheDocument()
    expect(screen.getByText('测试保存卷')).toBeInTheDocument()
    expect(loadRecovery(sessionStorage, ownerA)?.pendingSave).toBeNull()
    expect(generations).toHaveLength(0)
    expect(saveCalls).toBe(0)
    expect(previewReads).toBe(0)
  })

  it('retries the original save with the same paper, title and hash after the preview expires', async () => {
    const generations: GenerateInput[] = []
    const saves: Array<{ id: string | undefined; body: unknown }> = []
    server.use(
      http.post(GENERATE, async ({ request }) => {
        generations.push((await request.json()) as GenerateInput)
        return HttpResponse.json(generationResultA)
      }),
      http.post(SAVE, async ({ request, params }) => {
        saves.push({ id: params.id as string | undefined, body: await request.json() })
        return saves.length === 1
          ? HttpResponse.json({ error: { code: 'SERVICE_UNAVAILABLE', message: '稍后重试' } }, { status: 503 })
          : HttpResponse.json(savedA)
      }),
    )

    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })
    setOnlyChoice('1')
    click('自动生成')
    await screen.findByText('测试题：1+1等于多少？')

    fireEvent.change(screen.getByRole('textbox', { name: '试卷标题' }), {
      target: { value: '测试保存卷' },
    })
    click('保存试卷')
    expect(await screen.findByRole('button', { name: '重试保存' })).toBeInTheDocument()
    expect(saves).toHaveLength(1)
    expect(saves[0]).toEqual({
      id: previewA.id,
      body: { title: '测试保存卷', preview_hash: previewA.preview_hash },
    })

    // 响应丢失后用户隔了一段时间才重试：此时 preview 已过期，但重试必须仍提交原输入。
    vi.setSystemTime(new Date('2026-11-09T00:00:01Z'))
    click('重试保存')

    await waitFor(() => expect(saves).toHaveLength(2))
    expect(saves[1]).toEqual(saves[0])
    expect(await screen.findByRole('heading', { name: '已保存试卷' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重试保存' })).not.toBeInTheDocument()
    expect(generations).toHaveLength(1)
  })
})
