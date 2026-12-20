// 模块职责：组卷页面契约测试（表单、生成/保存竞态、恢复、我的组卷）。

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ComposerPage } from '@/features/paper-composer/ComposerPage'
import { loadRecovery, storeRecovery } from '@/features/paper-composer/recovery'
import type { ComposerConditions, GenerateInput } from '@/features/paper-composer/types'
import { server } from '../msw/server'
import {
  composerOptions,
  composerOptionsEstimated,
  conditionsA,
  conditionsB,
  conditionsEstimatedMedium,
  emptyResult,
  generationResultA,
  generationResultEstimatedMedium,
  identityA,
  ownerA,
  partialResult,
  previewA,
  requestKeyA,
  savedA,
} from '../paper-composer-fixtures'

const BASE = 'http://localhost:3000/api/v1'
const GENERATE = `${BASE}/paper-composer/previews`
const IDENTITY = `${BASE}/paper-composer/identity`
const OPTIONS = `${BASE}/paper-composer/options`
const LIST = `${BASE}/composed-papers`

function setCount(name: string, value: string) {
  const input = screen.getByRole('spinbutton', { name })
  fireEvent.change(input, { target: { value } })
}

function click(name: string) {
  fireEvent.click(screen.getByRole('button', { name }))
}

function setOnlyChoice(value: string) {
  setCount('选择题题量', value)
  setCount('填空题题量', '0')
  setCount('解答题题量', '0')
  setCount('证明题题量', '0')
}

function trackGenerations() {
  const bodies: GenerateInput[] = []
  server.use(
    http.post(GENERATE, async ({ request }) => {
      bodies.push((await request.json()) as GenerateInput)
      return HttpResponse.json(generationResultA)
    }),
  )
  return bodies
}

function baseHandlers() {
  server.use(
    http.get(IDENTITY, () => HttpResponse.json(identityA)),
    http.get(OPTIONS, () => HttpResponse.json(composerOptions)),
  )
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-08T01:00:00Z'))
  sessionStorage.clear()
  window.history.replaceState(null, '', '/paper-composer')
  baseHandlers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ComposerPage form', () => {
  it('only generates English for the chosen grade and keeps open answers out of the student print area', async () => {
    const submissions: GenerateInput[] = []
    const englishConditions = { ...conditionsA, subject: 'english', grade: '高二' }
    const item = previewA.items[0]
    const englishItem = {
      ...item,
      snapshot: { ...item.snapshot, subject: 'english', stem_text: 'Choose the best title.', answer_text: 'Unique answer key' },
    }
    server.use(
      http.get(OPTIONS, ({ request }) => {
        if (new URL(request.url).searchParams.get('subject') !== 'english') return HttpResponse.json(composerOptions)
        return HttpResponse.json({
          ...composerOptions, subject: 'english', question_types: ['choice', 'fill_blank', 'subjective'], taxonomies: [],
        })
      }),
      http.post(GENERATE, async ({ request }) => {
        submissions.push(await request.json() as GenerateInput)
        return HttpResponse.json({
          ...generationResultA, preview: { ...previewA, conditions: englishConditions, items: [englishItem] },
        })
      }),
    )
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '证明题题量' })
    click('英语')
    const grade = await screen.findByRole('combobox', { name: '上海高中年级' })
    expect(screen.queryByRole('spinbutton', { name: '证明题题量' })).toBeNull()
    expect(screen.queryByRole('radio', { name: '指定知识点' })).toBeNull()
    click('自动生成')
    expect(submissions).toHaveLength(0)
    fireEvent.change(grade, { target: { value: '高二' } })
    setCount('选择题题量', '1')
    setCount('填空题题量', '0')
    setCount('综合题（含整组语篇）题量', '0')
    click('自动生成')
    expect(await screen.findByText('Choose the best title.')).toBeVisible()
    expect(submissions.map(({ conditions }) => conditions)).toEqual([englishConditions])
    expect(screen.queryByText('Unique answer key')).toBeNull()
    click('答案与解析')
    expect(screen.getByText('Unique answer key').closest('[data-paper-print-hide]')).not.toBeNull()
    expect(screen.getByText('Choose the best title.').closest('[data-paper-print-hide]')).toBeNull()
  })

  it('switches to Shanghai Physics, composes by grade and physics question types, and hides answers on print', async () => {
    const submissions: GenerateInput[] = []
    const physicsConditions = { ...conditionsA, subject: 'physics', grade: '高一' }
    const item = previewA.items[0]
    const physicsItem = {
      ...item,
      snapshot: {
        ...item.snapshot,
        subject: 'physics',
        stem_text: '如图所示，质量为 2.00 kg 的物块静止在斜面上。',
        answer_text: 'AC',
      },
    }
    server.use(
      http.get(OPTIONS, ({ request }) => {
        if (new URL(request.url).searchParams.get('subject') !== 'physics') return HttpResponse.json(composerOptions)
        return HttpResponse.json({
          ...composerOptions, subject: 'physics', question_types: ['choice', 'fill_blank', 'subjective'], taxonomies: [],
        })
      }),
      http.post(GENERATE, async ({ request }) => {
        submissions.push(await request.json() as GenerateInput)
        return HttpResponse.json({
          ...generationResultA, preview: { ...previewA, conditions: physicsConditions, items: [physicsItem] },
        })
      }),
    )
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '证明题题量' })
    click('物理')
    const grade = await screen.findByRole('combobox', { name: '上海高中年级' })
    expect(screen.queryByRole('spinbutton', { name: '证明题题量' })).toBeNull()
    expect(screen.getByRole('spinbutton', { name: '实验与计算综合题题量' })).toBeVisible()
    click('自动生成')
    expect(submissions).toHaveLength(0)
    fireEvent.change(grade, { target: { value: '高一' } })
    setCount('选择题题量', '1')
    setCount('填空题题量', '0')
    setCount('实验与计算综合题题量', '0')
    click('自动生成')
    expect(await screen.findByText('如图所示，质量为 2.00 kg 的物块静止在斜面上。')).toBeVisible()
    expect(submissions.map(({ conditions }) => conditions)).toEqual([physicsConditions])
    expect(screen.queryByText('AC')).toBeNull()
    click('答案与解析')
    expect(screen.getByText('AC').closest('[data-paper-print-hide]')).not.toBeNull()
  })

  it('starts with the documented defaults and no question or save action', async () => {
    render(<ComposerPage />)

    expect(await screen.findByRole('spinbutton', { name: '选择题题量' })).toHaveValue(5)
    expect(screen.getByRole('spinbutton', { name: '填空题题量' })).toHaveValue(5)
    expect(screen.getByRole('spinbutton', { name: '解答题题量' })).toHaveValue(2)
    expect(screen.getByRole('spinbutton', { name: '证明题题量' })).toHaveValue(0)
    expect(screen.getByRole('radio', { name: '全部知识点' })).toBeChecked()
    const difficulty = screen.getByRole('combobox', { name: '难度' })
    expect(difficulty).toHaveValue('any')
    expect(within(difficulty).getByRole('option', { name: '难度不限' })).toBeInTheDocument()
    expect(screen.getByText('当前服务仅支持难度不限。')).toBeInTheDocument()
    expect(screen.queryByText('测试题：1+1等于多少？')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '保存试卷' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '自动生成' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '我的组卷' })).toBeInTheDocument()
  })

  it('refuses empty, decimal, zero-total and over-total counts without posting', async () => {
    const bodies = trackGenerations()
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setCount('选择题题量', '')
    click('自动生成')

    setCount('选择题题量', '1.5')
    click('自动生成')

    setCount('选择题题量', '0')
    setCount('填空题题量', '0')
    setCount('解答题题量', '0')
    setCount('证明题题量', '0')
    click('自动生成')

    setCount('选择题题量', '200')
    setCount('填空题题量', '200')
    setCount('解答题题量', '200')
    click('自动生成')

    await waitFor(() => expect(bodies).toHaveLength(0))
  })

  it('requires a taxonomy and at least one knowledge point in selected mode', async () => {
    const bodies = trackGenerations()
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    fireEvent.click(screen.getByRole('radio', { name: '指定知识点' }))
    click('自动生成')
    await waitFor(() => expect(bodies).toHaveLength(0))

    fireEvent.change(screen.getByRole('combobox', { name: '知识目录' }), {
      target: { value: composerOptions.taxonomies[0].taxonomy.version_id },
    })
    click('自动生成')
    await waitFor(() => expect(bodies).toHaveLength(0))
  })

  it('shows the real question, count table and save action only after a successful response', async () => {
    const bodies = trackGenerations()
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('1')
    click('自动生成')

    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
    const table = screen.getByRole('table')
    for (const header of ['题型', '需求', '可用', '实际', '缺口']) {
      expect(screen.getByRole('columnheader', { name: header })).toBeInTheDocument()
    }
    expect(table).toHaveTextContent('选择题')
    expect(screen.getByRole('button', { name: '保存试卷' })).toBeInTheDocument()
    expect(bodies).toHaveLength(1)
    expect(bodies[0].request_key).toBeTruthy()
  })

  it('keeps A counts and blocks saving after the draft changes to B', async () => {
    trackGenerations()
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('1')
    click('自动生成')
    await screen.findByText('测试题：1+1等于多少？')

    setCount('选择题题量', '2')
    expect(await screen.findByText('条件已更改')).toBeInTheDocument()
    expect(screen.getByRole('table')).toHaveTextContent('1')

    const save = screen.queryByRole('button', { name: '保存试卷' })
    if (save) expect(save).toBeDisabled()
  })

  it('does not send a second POST when generate is clicked twice in flight', async () => {
    let resolveResponse: (value: Response) => void = () => {}
    const bodies: GenerateInput[] = []
    server.use(
      http.post(GENERATE, async ({ request }) => {
        bodies.push((await request.json()) as GenerateInput)
        return new Promise<Response>((resolve) => {
          resolveResponse = resolve
        })
      }),
    )
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('1')
    const generate = screen.getByRole('button', { name: '自动生成' })
    fireEvent.click(generate)
    fireEvent.click(generate)

    await waitFor(() => expect(bodies).toHaveLength(1))
    resolveResponse(HttpResponse.json(generationResultA) as unknown as Response)
    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
  })

  it('shows the partial warning and still allows saving by actual count', async () => {
    server.use(http.post(GENERATE, () => HttpResponse.json(partialResult)))
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('2')
    click('自动生成')

    expect(await screen.findByText('题量不足')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '保存试卷' })).toBeInTheDocument()
  })

  it('shows an empty result with per-kind shortfall and no question or save action', async () => {
    server.use(http.post(GENERATE, () => HttpResponse.json(emptyResult)))
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('1')
    click('自动生成')

    expect(await screen.findByText('没有匹配题目')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '保存试卷' })).not.toBeInTheDocument()
    expect(screen.queryByText('测试题：1+1等于多少？')).not.toBeInTheDocument()
    expect(screen.getByRole('table')).toHaveTextContent('缺口')
  })

  it('retries generation with the same request_key and conditions after a 503', async () => {
    const bodies: GenerateInput[] = []
    server.use(
      http.post(GENERATE, async ({ request }) => {
        bodies.push((await request.json()) as GenerateInput)
        return bodies.length === 1
          ? HttpResponse.json({ error: { code: 'SERVICE_UNAVAILABLE', message: '稍后重试' } }, { status: 503 })
          : HttpResponse.json(generationResultA)
      }),
    )
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('1')
    click('自动生成')
    await screen.findByRole('button', { name: '重试生成' })

    click('重试生成')
    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
    expect(bodies).toHaveLength(2)
    expect(bodies[1].request_key).toBe(bodies[0].request_key)
    expect(bodies[1].conditions).toEqual(bodies[0].conditions)
  })

  it('restores the original A conditions when retrying after the draft changed to B', async () => {
    const bodies: GenerateInput[] = []
    server.use(
      http.post(GENERATE, async ({ request }) => {
        bodies.push((await request.json()) as GenerateInput)
        return bodies.length === 1
          ? HttpResponse.json({ error: { code: 'SERVICE_UNAVAILABLE', message: '稍后重试' } }, { status: 503 })
          : HttpResponse.json(generationResultA)
      }),
    )
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    setOnlyChoice('1')
    click('自动生成')
    await screen.findByRole('button', { name: '重试生成' })

    setCount('选择题题量', '2')
    click('重试生成')

    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
    expect(bodies).toHaveLength(2)
    expect(bodies[1].request_key).toBe(bodies[0].request_key)
    expect(bodies[1].conditions).toEqual(bodies[0].conditions)
    expect(bodies[1].conditions.counts.choice).toBe(1)
    expect(screen.getByRole('spinbutton', { name: '选择题题量' })).toHaveValue(1)
  })

  it('saves with the trimmed title and keeps the original body on retry after a 503', async () => {
    trackGenerations()
    const saves: unknown[] = []
    server.use(
      http.post(`${GENERATE}/:id/save`, async ({ request }) => {
        saves.push(await request.json())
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
      target: { value: '  测试保存卷  ' },
    })
    click('保存试卷')
    await screen.findByRole('button', { name: '重试保存' })

    click('重试保存')
    await waitFor(() => expect(saves).toHaveLength(2))
    expect(saves[0]).toEqual({ title: '测试保存卷', preview_hash: previewA.preview_hash })
    expect(saves[1]).toEqual(saves[0])
  })

  it('lists the owner saved papers with page 1 and page_size 20', async () => {
    const requests: URLSearchParams[] = []
    server.use(
      http.get(LIST, ({ request }) => {
        requests.push(new URL(request.url).searchParams)
        return HttpResponse.json({ items: [savedA], total: 1, page: 1, page_size: 20 })
      }),
    )
    render(<ComposerPage />)
    await screen.findByRole('spinbutton', { name: '选择题题量' })

    click('我的组卷')
    const link = await screen.findByRole('link', { name: /测试保存卷/ })
    expect(link).toHaveAttribute('href', `/paper-composer/${savedA.id}`)
    expect(requests[0].get('page')).toBe('1')
    expect(requests[0].get('page_size')).toBe('20')
    expect(screen.getByText(/实际/)).toBeInTheDocument()
    expect(screen.getByText(/缺口/)).toBeInTheDocument()
  })
})

describe('ComposerPage estimated difficulty', () => {
  it('offers the four difficulties in contract order and sends the selected estimate', async () => {
    const bodies: GenerateInput[] = []
    server.use(
      http.get(OPTIONS, () => HttpResponse.json(composerOptionsEstimated)),
      http.post(GENERATE, async ({ request }) => {
        bodies.push((await request.json()) as GenerateInput)
        return HttpResponse.json(generationResultEstimatedMedium)
      }),
    )
    render(<ComposerPage />)

    const difficulty = await screen.findByRole('combobox', { name: '难度' })
    expect(difficulty).toHaveValue('any')
    expect(within(difficulty).getAllByRole('option').map((option) => (option as HTMLOptionElement).value)).toEqual([
      'any',
      'estimated_easy',
      'estimated_medium',
      'estimated_hard',
    ])
    expect(within(difficulty).getByRole('group', { name: '估计难度·未校准' })).toBeInTheDocument()

    fireEvent.change(difficulty, { target: { value: 'estimated_medium' } })
    expect(difficulty).toHaveValue('estimated_medium')
    setOnlyChoice('1')
    click('自动生成')

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0].conditions.difficulty).toBe('estimated_medium')
    expect(await screen.findByText('难度条件：估计中等 · 历史组卷条件，未校准')).toBeInTheDocument()
  })

  it('keeps an unavailable estimated draft and refuses a new generation on a legacy any-only server', async () => {
    const bodies = trackGenerations()
    storeRecovery(sessionStorage, ownerA, {
      version: 1 as const,
      draft: conditionsEstimatedMedium,
      generation: null,
      previewId: null,
      pendingSave: null,
    })
    render(<ComposerPage />)

    const difficulty = await screen.findByRole('combobox', { name: '难度' })
    expect(difficulty).toHaveValue('estimated_medium')
    expect(within(difficulty).getByRole('option', { name: '估计中等（当前服务不可用）' })).toBeInTheDocument()
    expect(screen.getByText('当前服务仅支持难度不限。')).toBeInTheDocument()
    expect(screen.getByText(/已保留原难度条件/)).toBeInTheDocument()

    click('自动生成')

    expect(await screen.findByText(/当前服务不提供所选估计难度/)).toBeInTheDocument()
    expect(bodies).toHaveLength(0)
  })

  it('retries a pending estimated request with its original body even when options are any-only', async () => {
    const bodies: GenerateInput[] = []
    const generation: GenerateInput = { request_key: requestKeyA, conditions: conditionsEstimatedMedium }
    storeRecovery(sessionStorage, ownerA, {
      version: 1 as const,
      draft: conditionsEstimatedMedium,
      generation,
      previewId: null,
      pendingSave: null,
    })
    server.use(
      http.post(GENERATE, async ({ request }) => {
        bodies.push((await request.json()) as GenerateInput)
        return HttpResponse.json(generationResultEstimatedMedium)
      }),
    )
    render(<ComposerPage />)

    fireEvent.click(await screen.findByRole('button', { name: '重试生成' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toEqual(generation)
    expect(await screen.findByText('难度条件：估计中等 · 历史组卷条件，未校准')).toBeInTheDocument()
  })
})

describe('ComposerPage recovery', () => {
  it('restores an unsaved preview by identity owner without posting', async () => {
    const bodies = trackGenerations()
    const record = {
      version: 1 as const,
      draft: conditionsA,
      generation: { request_key: requestKeyA, conditions: conditionsA },
      previewId: previewA.id,
      pendingSave: null,
    }
    storeRecovery(sessionStorage, ownerA, record)
    server.use(
      http.get(`${BASE}/composed-papers/${previewA.id}`, () =>
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '不存在' } }, { status: 404 }),
      ),
      http.get(`${GENERATE}/${previewA.id}`, () => HttpResponse.json(previewA)),
    )

    render(<ComposerPage />)

    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: '选择题题量' })).toHaveValue(1)
    expect(bodies).toHaveLength(0)
    expect(loadRecovery(sessionStorage, ownerA)?.previewId).toBe(previewA.id)
  })

  it('shows the frozen A preview with draft B and blocks saving without posting', async () => {
    const bodies = trackGenerations()
    storeRecovery(sessionStorage, ownerA, {
      version: 1 as const,
      draft: conditionsB,
      generation: { request_key: requestKeyA, conditions: conditionsA },
      previewId: previewA.id,
      pendingSave: null,
    })
    server.use(
      http.get(`${BASE}/composed-papers/${previewA.id}`, () =>
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '不存在' } }, { status: 404 }),
      ),
      http.get(`${GENERATE}/${previewA.id}`, () => HttpResponse.json(previewA)),
    )

    render(<ComposerPage />)

    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: '选择题题量' })).toHaveValue(2)
    const row = screen.getByRole('row', { name: /选择题/ })
    expect(row).toHaveTextContent('1')
    expect(row).not.toHaveTextContent('2')
    expect(await screen.findByText('条件已更改')).toBeInTheDocument()
    const save = screen.queryByRole('button', { name: '保存试卷' })
    if (save) expect(save).toBeDisabled()
    expect(bodies).toHaveLength(0)
  })

  it('shows no private paper and posts no generation when identity is 401', async () => {
    const bodies = trackGenerations()
    server.use(
      http.get(IDENTITY, () =>
        HttpResponse.json({ error: { code: 'UNAUTHENTICATED', message: '未登录' } }, { status: 401 }),
      ),
    )

    render(<ComposerPage />)

    expect(await screen.findByText(/登录|失败/)).toBeInTheDocument()
    expect(screen.queryByText('测试题：1+1等于多少？')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '保存试卷' })).not.toBeInTheDocument()
    expect(bodies).toHaveLength(0)
  })

  it('restores a saved paper and clears pendingSave without resending it', async () => {
    const record = {
      version: 1 as const,
      draft: conditionsA,
      generation: { request_key: requestKeyA, conditions: conditionsA },
      previewId: previewA.id,
      pendingSave: { paperId: previewA.id, body: { title: '测试保存卷', preview_hash: previewA.preview_hash } },
    }
    storeRecovery(sessionStorage, ownerA, record)
    let saveCalls = 0
    server.use(
      http.get(`${BASE}/composed-papers/${previewA.id}`, () => HttpResponse.json(savedA)),
      http.post(`${GENERATE}/:id/save`, () => {
        saveCalls += 1
        return HttpResponse.json(savedA)
      }),
    )

    render(<ComposerPage />)

    expect(await screen.findByText('测试题：1+1等于多少？')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '保存试卷' })).not.toBeInTheDocument()
    expect(saveCalls).toBe(0)
    expect(loadRecovery(sessionStorage, ownerA)?.pendingSave).toBeNull()
  })
})

// 防止条件夹具在编译期被误判为未使用。
const _conditions: ComposerConditions = conditionsA
void _conditions
