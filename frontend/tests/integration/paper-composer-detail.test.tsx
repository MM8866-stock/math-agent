// 模块职责：组卷详情（仅 saved）与快照题渲染契约（字段投影、配图 URL、来源、错误隔离）。

import type { ReactElement } from 'react'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PaperDetail } from '@/features/paper-composer/PaperDetail'
import { SnapshotQuestion } from '@/features/paper-composer/SnapshotQuestion'
import type { PaperItemView, PaperView } from '@/features/paper-composer/types'
import { renderWithAuth, testRegularUser } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'
import { previewRich, savedRich } from '../paper-composer-fixtures'

const BASE = 'http://localhost:3000/api/v1'
const STEM_TEXT = '测试题：1+1等于多少？'
const render = (ui: ReactElement) => renderWithAuth(ui, testRegularUser)

const oneCounts = {
  choice: { requested: 1, available: 1, actual: 1, shortfall: 0 },
  fill_blank: { requested: 0, available: 0, actual: 0, shortfall: 0 },
  subjective: { requested: 0, available: 0, actual: 0, shortfall: 0 },
  proof: { requested: 0, available: 0, actual: 0, shortfall: 0 },
}

const oneConditions = {
  ...savedRich.conditions,
  counts: { choice: 1, fill_blank: 0, subjective: 0, proof: 0 },
}

function savedWithItem(overrides: Partial<PaperItemView['snapshot']>): PaperView & { title: string } {
  return {
    ...savedRich,
    conditions: oneConditions,
    counts: oneCounts,
    items: [
      {
        ...savedRich.items[0],
        snapshot: { ...savedRich.items[0].snapshot, ...overrides },
      },
    ],
  }
}

function serveSaved(paper: PaperView) {
  server.use(http.get(`${BASE}/composed-papers/${paper.id}`, () => HttpResponse.json(paper)))
}

function mockPendingImage(image: HTMLElement, pending: Promise<void>, width = 120) {
  Object.defineProperties(image, {
    decode: { value: () => pending },
    naturalWidth: { value: width },
  })
}

beforeEach(() => {
  window.history.replaceState(null, '', `/paper-composer/${savedRich.id}`)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('PaperDetail (saved papers only)', () => {
  it('renders the snapshot stem, options and an expandable answer/solution', async () => {
    serveSaved(savedRich)
    render(<PaperDetail paperId={savedRich.id} />)

    expect(await screen.findByText(STEM_TEXT)).toBeInTheDocument()
    expect(screen.getByText('选项甲')).toBeInTheDocument()
    expect(screen.getByText('选项乙')).toBeInTheDocument()
    expect(screen.getByText('第二题：2+2等于多少？')).toBeInTheDocument()

    expect(screen.queryByText('按整数加法计算。')).not.toBeInTheDocument()
    fireEvent.click(screen.getAllByText('答案与解析')[0])
    expect(await screen.findByText('按整数加法计算。')).toBeInTheDocument()
  })

  it('renders the frozen estimated difficulty stored on the saved paper', async () => {
    const savedEstimated: PaperView & { title: string } = {
      ...savedRich,
      conditions: { ...savedRich.conditions, difficulty: 'estimated_hard' },
    }
    serveSaved(savedEstimated)
    render(<PaperDetail paperId={savedEstimated.id} />)

    expect(await screen.findByText('难度条件：估计较难 · 历史组卷条件，未校准')).toBeInTheDocument()
  })

  it('shows explicit empty answer/solution placeholders instead of inventing content', async () => {
    serveSaved(savedWithItem({ answer_text: null, solution_text: null }))
    render(<PaperDetail paperId={savedRich.id} />)

    await screen.findByText(STEM_TEXT)
    fireEvent.click(screen.getByText('答案与解析'))
    expect(await screen.findByText('暂无答案')).toBeInTheDocument()
    expect(screen.getByText('暂无解析')).toBeInTheDocument()
  })

  it('links to the source only when source_available and marks deleted sources', async () => {
    serveSaved(savedRich)
    render(<PaperDetail paperId={savedRich.id} />)

    await screen.findByText(STEM_TEXT)
    const link = screen.getByRole('link', { name: /来源/ })
    expect(link).toHaveAttribute('href', `/questions/${savedRich.items[0].source_question_id}`)
    expect(screen.getByText('历史来源已删除')).toBeInTheDocument()
  })

  it('serves saved figure bytes from the composed-papers namespace', async () => {
    serveSaved(savedRich)
    render(<PaperDetail paperId={savedRich.id} />)
    await screen.findByText(STEM_TEXT)

    const item = savedRich.items[0]
    const stemFigure = screen.getByRole('img', { name: /题图 1/ })
    expect(stemFigure.getAttribute('src')).toBe(
      `/api/v1/composed-papers/${savedRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f1`,
    )
  })

  it('prints once the stem and option figures are ready without waiting for an open solution figure', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => {})
    serveSaved(savedWithItem({}))
    render(<PaperDetail paperId={savedRich.id} />)

    const printButton = await screen.findByRole('button', { name: '打印试卷' })
    fireEvent.click(screen.getByRole('button', { name: '答案与解析' }))
    const stem = Promise.withResolvers<void>()
    const option = Promise.withResolvers<void>()
    mockPendingImage(screen.getByRole('img', { name: '题图 1' }), stem.promise)
    mockPendingImage(screen.getByRole('img', { name: '选项 A 配图' }), option.promise)
    mockPendingImage(screen.getByRole('img', { name: '选项 B 配图' }), Promise.resolve())
    mockPendingImage(screen.getByRole('img', { name: '题图 4' }), Promise.withResolvers<void>().promise, 0)

    fireEvent.click(printButton)
    expect(screen.getByRole('button', { name: '正在准备打印…' })).toBeDisabled()
    expect(print).not.toHaveBeenCalled()

    await act(async () => stem.resolve())
    expect(print).not.toHaveBeenCalled()
    await act(async () => option.resolve())

    expect(print).toHaveBeenCalledOnce()
    expect(screen.getByRole('button', { name: '打印试卷' })).toBeEnabled()
    expect(screen.getByText('按整数加法计算。')).toBeVisible()
  })

  it('reports a broken student figure without opening an incomplete printout', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => {})
    serveSaved(savedWithItem({}))
    render(<PaperDetail paperId={savedRich.id} />)

    const printButton = await screen.findByRole('button', { name: '打印试卷' })
    fireEvent.error(screen.getByRole('img', { name: '题图 1' }))
    fireEvent.click(printButton)

    expect(await screen.findByText(/题图或字体未能准备完毕/)).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('button', { name: '打印试卷' })).toBeEnabled()
    expect(print).not.toHaveBeenCalled()
  })

  it('abandons preparation on navigation without leaving the original paper unable to print', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => {})
    const otherPaper = {
      ...savedWithItem({ stem_text: '另一份保存卷的题目', figures: [] }),
      id: '00000000-0000-0000-0000-000000000050',
      title: '另一份保存卷',
    }
    serveSaved(savedRich)
    serveSaved(otherPaper)
    const { rerender } = render(<PaperDetail paperId={savedRich.id} />)

    const printButton = await screen.findByRole('button', { name: '打印试卷' })
    const pending = Promise.withResolvers<void>()
    for (const image of screen.getAllByRole('img')) mockPendingImage(image, pending.promise)
    fireEvent.click(printButton)
    rerender(<PaperDetail paperId={otherPaper.id} />)
    await screen.findByRole('heading', { name: otherPaper.title })

    await act(async () => pending.resolve())
    expect(print).not.toHaveBeenCalled()

    rerender(<PaperDetail paperId={savedRich.id} />)
    await screen.findByRole('heading', { name: savedRich.title })
    expect(screen.getByRole('button', { name: '打印试卷' })).toBeEnabled()
  })

  it('does not render a stale paper after 503 and recovers on retry', async () => {
    let calls = 0
    server.use(
      http.get(`${BASE}/composed-papers/${savedRich.id}`, () => {
        calls += 1
        return calls === 1
          ? HttpResponse.json({ error: { code: 'SERVICE_UNAVAILABLE', message: '稍后重试' } }, { status: 503 })
          : HttpResponse.json(savedRich)
      }),
    )
    render(<PaperDetail paperId={savedRich.id} />)

    expect(await screen.findByText(/加载失败|稍后重试/)).toBeInTheDocument()
    expect(screen.queryByText(STEM_TEXT)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /重试/ }))
    expect(await screen.findByText(STEM_TEXT)).toBeInTheDocument()
  })

  it('ignores a late response from the previous paper id', async () => {
    let resolveA: (value: Response) => void = () => {}
    const pendingA = new Promise<Response>((resolve) => {
      resolveA = resolve
    })
    const second: PaperView & { title: string } = {
      ...savedRich,
      id: '00000000-0000-0000-0000-000000000050',
      title: '第二卷',
      conditions: oneConditions,
      counts: oneCounts,
      items: [
        {
          ...savedRich.items[0],
          snapshot: {
            ...savedRich.items[0].snapshot,
            stem_text: '第二卷的题面',
            figures: [],
          },
        },
      ],
    }
    server.use(
      http.get(`${BASE}/composed-papers/:id`, ({ params }) => (
        params.id === savedRich.id ? pendingA : HttpResponse.json(second)
      )),
    )
    const { rerender } = render(<PaperDetail paperId={savedRich.id} />)
    rerender(<PaperDetail paperId={second.id} />)

    expect(await screen.findByText('第二卷的题面')).toBeInTheDocument()
    resolveA(HttpResponse.json(savedRich) as unknown as Response)
    await waitFor(() => expect(screen.queryByText(STEM_TEXT)).not.toBeInTheDocument())
  })
})

describe('SnapshotQuestion (preview namespace)', () => {
  const item = previewRich.items[0]

  it.each([
    ['Map of the bay', true],
    ['Where is the pier?', false],
  ] as const)('keeps the English figure anchored once at “%s”', (quote, canSplit) => {
    const passage = 'Map of the bay'
    const stem = 'Where is the pier?'
    const options = ['East', 'West', 'North', 'South'].map((text, i) => ({ label: 'ABCD'[i], text }))
    const figure = { artifact_id: '00000000-0000-0000-0000-0000000000f1', role: 'stem', path: 'map.png', option_label: null }
    const snapshot = {
      ...item.snapshot, subject: 'english', question_type: 'subjective', english_question_kind: 'reading_comprehension',
      stem_text: passage + '\n56. ' + stem + '\nA. East B. West C. North D. South', options_json: null,
      english_group: { passage, items: [{ number: '56', stem, options }] }, figures: [figure], english_reading_passage: 'C',
      content_provenance: { presentation: {
        schema: 'pdf-links-v1', sections: [],
        anchors: [{ field: 'stem_text', mode: 'place', label: null, quote, artifact_id: figure.artifact_id }],
      } },
    }
    render(<SnapshotQuestion paperId={previewRich.id} item={{ ...item, snapshot }} state="preview" subject="english" />)
    expect(screen.getAllByRole('img')).toHaveLength(1)
    expect(screen.getByRole('article')).toHaveTextContent(/Map of the bay.*Where is the pier.*South/)
    const printed = screen.getByRole('article').cloneNode(true) as HTMLElement
    printed.querySelectorAll('[data-paper-print-hide]').forEach(el => el.remove())
    expect(printed.textContent?.match(/C篇/g)).toHaveLength(1)
    if (canSplit) {
      expect(within(screen.getByRole('region', { name: '阅读原文' })).getByRole('img')).toBeVisible()
    } else {
      expect(screen.queryByRole('region', { name: '阅读原文' })).toBeNull()
    }
  })

  it('keeps English cloze blank numbers and each choice set together in the printable question', () => {
    const passage = 'We ___41___ to the _____42_____ every Sunday.'
    const items = [['go', 'start', 'take', 'walk'], ['park', 'farm', 'river', 'beach']].map((words, index) => ({
      number: String(41 + index), stem: '',
      options: words.map((text, n) => ({ label: 'ABCD'[n], text })),
    }))
    const snapshot = {
      ...item.snapshot, subject: 'english', question_type: 'subjective', english_question_kind: 'cloze',
      stem_text: passage + '\n41.A. go  B. start  C. take  D. walk\n42.A. park  B. farm  C. river  D. beach',
      options_json: null, figures: [], english_group: { passage, items },
    }
    render(<SnapshotQuestion paperId={previewRich.id} item={{ ...item, snapshot }} state="preview" subject="english" />)
    const student = document.querySelector('[data-student-question-content]')!.cloneNode(true) as HTMLElement
    student.querySelectorAll('[data-paper-print-hide]').forEach(el => el.remove())
    expect(student).toHaveTextContent(/完形原文.*41.*42.*分空选项.*41.*go.*walk.*42.*park.*beach/)
    expect(student.textContent?.match(/every Sunday/g)).toHaveLength(1)
    expect(student.textContent?.match(/41/g)).toHaveLength(2)
    expect(student.textContent?.match(/42/g)).toHaveLength(2)
    expect(Array.from(student.querySelectorAll('[data-cloze-blank]'), el => el.textContent)).toEqual(['41', '42'])
    expect(student.querySelector('[aria-label="第 41 空选项"]')).toHaveTextContent(/go.*start.*take.*walk/)
    expect(student.querySelector('[aria-label="第 42 空选项"]')).toHaveTextContent(/park.*farm.*river.*beach/)
  })

  it('keeps the full text of English snapshots without a verified split', () => {
    const snapshot = {
      ...item.snapshot, subject: 'english', question_type: 'subjective', english_question_kind: 'reading_comprehension',
      stem_text: 'Old passage.\n56. Incomplete item?\nA. First option', figures: [], options_json: null,
    }
    render(<SnapshotQuestion paperId={previewRich.id} item={{ ...item, snapshot }} state="saved" subject="english" />)
    expect(screen.getByRole('article')).toHaveTextContent(/Old passage.*Incomplete item.*First option/)
    expect(screen.getByRole('article')).not.toHaveTextContent(/[ABC]篇/)
    expect(screen.queryByText('阅读原文')).toBeNull()
  })

  it('shows the written English kind frozen with a selected question', () => {
    const snapshot = {
      ...item.snapshot, subject: 'english', question_type: 'subjective', english_question_kind: 'reading_comprehension',
    }
    render(<SnapshotQuestion paperId={previewRich.id} item={{ ...item, snapshot }} state="preview" subject="english" />)
    expect(screen.getByText('阅读理解')).toBeVisible()
    expect(screen.queryByText('综合题（含整组语篇）')).not.toBeInTheDocument()
  })

  it('keeps option figures inside the option list and uses the private preview namespace', () => {
    render(<SnapshotQuestion paperId={previewRich.id} item={item} state="preview" />)

    const options = screen.getByRole('list', { name: '题目选项' })
    expect(within(options).getByText('选项甲')).toBeInTheDocument()
    const optionImages = within(options).getAllByRole('img')
    expect(optionImages.map((img) => img.getAttribute('src'))).toEqual([
      `/api/v1/paper-composer/previews/${previewRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f2`,
      `/api/v1/paper-composer/previews/${previewRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f3`,
    ])
    expect(screen.getByRole('img', { name: /题图 1/ }).getAttribute('src')).toBe(
      `/api/v1/paper-composer/previews/${previewRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f1`,
    )
  })

  it('keeps pure-image A/B options only in the option list, never in the stem area', () => {
    render(<SnapshotQuestion paperId={previewRich.id} item={item} state="preview" />)

    const options = screen.getByRole('list', { name: '题目选项' })
    const optionImages = within(options).getAllByRole('img')
    expect(optionImages).toHaveLength(2)
    expect(optionImages.map((img) => img.getAttribute('src'))).toEqual([
      `/api/v1/paper-composer/previews/${previewRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f2`,
      `/api/v1/paper-composer/previews/${previewRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f3`,
    ])
    const stemImage = screen.getByRole('img', { name: /题图 1/ })
    expect(options.contains(stemImage)).toBe(false)
    const optionASrc = `/api/v1/paper-composer/previews/${previewRich.id}/items/${item.id}/figures/00000000-0000-0000-0000-0000000000f2`
    expect(screen.getAllByRole('img').filter((img) => img.getAttribute('src') === optionASrc)).toHaveLength(1)
  })

  it('reports illegal options_json instead of silently dropping an option', () => {
    for (const optionsJson of [
      { options: [{ label: 'A', text: '选项甲' }, { label: 'A', text: '重复标签' }] },
      { options: [{ label: 'Z', text: '非法标签' }] },
    ]) {
      const badItem: PaperItemView = {
        ...item,
        snapshot: { ...item.snapshot, options_json: optionsJson },
      }
      const { unmount } = render(<SnapshotQuestion paperId={previewRich.id} item={badItem} state="preview" />)
      expect(screen.getByRole('alert')).toHaveTextContent('快照格式异常')
      expect(screen.queryByText('重复标签')).not.toBeInTheDocument()
      expect(screen.queryByText('非法标签')).not.toBeInTheDocument()
      unmount()
    }
  })

  it('reports image load failures instead of showing a broken image as complete', () => {
    const { auth } = render(<SnapshotQuestion paperId={previewRich.id} item={item} state="preview" />)

    fireEvent.error(screen.getByRole('img', { name: /题图 1/ }))
    expect(screen.queryByRole('img', { name: /题图 1/ })).not.toBeInTheDocument()
    expect(screen.getByText(/题图加载失败/)).toHaveAttribute('role', 'alert')
    expect(screen.getByText('图片不可用。')).toHaveAttribute('role', 'alert')
    expect(auth.checkResourceSession).toHaveBeenCalledOnce()
    fireEvent.click(screen.getByRole('button', { name: /重试加载题图 1/ }))
    expect(screen.getByText(/题图加载失败/)).toBeVisible()
    fireEvent.load(screen.getByRole('img', { name: /题图 1/ }))
    expect(screen.queryByText(/题图加载失败/)).not.toBeInTheDocument()
  })

  it('rejects a projection with duplicate or wrongly bound figures', () => {
    const badItem: PaperItemView = {
      ...item,
      snapshot: {
        ...item.snapshot,
        figures: [
          {
            artifact_id: '00000000-0000-0000-0000-0000000000f1',
            path: '题图 1',
            role: 'stem',
            option_label: null,
          },
          {
            artifact_id: '00000000-0000-0000-0000-0000000000f1',
            path: '题图 2',
            role: null,
            option_label: 'A',
          },
        ],
      },
    }
    render(<SnapshotQuestion paperId={previewRich.id} item={badItem} state="preview" />)

    expect(screen.getByRole('alert')).toHaveTextContent('快照格式异常')
  })

  it('rejects an illegal role or option label instead of guessing a partition', () => {
    for (const figures of [
      [{ artifact_id: '00000000-0000-0000-0000-0000000000f1', path: '题图 1', role: 'other', option_label: null }],
      [{ artifact_id: '00000000-0000-0000-0000-0000000000f1', path: '题图 1', role: null, option_label: 'Z' }],
    ]) {
      const badItem: PaperItemView = {
        ...item,
        snapshot: { ...item.snapshot, figures },
      }
      const { unmount } = render(<SnapshotQuestion paperId={previewRich.id} item={badItem} state="preview" />)
      expect(screen.getByRole('alert')).toHaveTextContent('快照格式异常')
      unmount()
    }
  })
})
