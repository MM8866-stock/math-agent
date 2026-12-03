// 模块职责：前端自动化测试（frontend/tests/unit/recognition-comparison.test.tsx）。

import { fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { renderAsAdministrator as render, renderWithAuth, testAdministrator } from '../helpers/authenticated-component-fixture'

import {
  RecognitionComparison,
  MineruMarkdown,
  formatSeconds,
  splitMarkdownImages,
} from '@/features/imports/recognition-eval/RecognitionComparison'
import { server } from '../msw/server'


const BASE = 'http://localhost:3000/api/v1/imports/job-1/recognition-evaluation'

const summary = {
  question_count: 2,
  a_succeeded: 1,
  a_failed: 1,
  b_succeeded: 2,
  b_failed: 0,
  a_seconds_total: 3.5,
  b_seconds_total: 12,
  b_mineru_seconds_total: 8,
  b_llm_seconds_total: 4,
  shared_prep_seconds: 10,
  document_wait_seconds: 600,
  evaluated: 0,
  pending_evaluation: 2,
}

function question(overrides: Record<string, unknown> = {}) {
  return {
    question_key: 'q0001',
    source_order: 1,
    question_no: '1',
    parts: [{ part_id: 'stem', role: 'question', page_no: 1 }],
    images: [
      { part_id: 'stem', role: 'question', asset_key: 'part-stem', artifact_id: 'a1', url: `${BASE}/q0001/assets/part-stem` },
    ],
    a: {
      status: 'failed',
      seconds: 1.2,
      result: null,
      error: { code: 'QUESTION_EXTRACT_FAILED', message: '视觉模型请求失败' },
    },
    b: {
      status: 'succeeded',
      seconds: 4.5,
      mineru_seconds: 3,
      llm_seconds: 1.5,
      result: {
        stem_markdown: 'B 题干 $x=1$',
        options: [{ label: 'A', text: '选项一' }],
        answer: '',
        solution: '',
        formulas: [],
      },
      markdown: '![](/api/v1/imports/job-1/recognition-evaluation/q0001/assets/mineru-0)\n正文',
      markdown_images: [
        { asset_key: 'mineru-0', name: 'images/0.jpg', artifact_id: 'a2', url: `${BASE}/q0001/assets/mineru-0` },
      ],
      error: null,
    },
    evaluation: { verdict: 'pending', note: '' },
    ...overrides,
  }
}

const secondQuestion = question({
  question_key: 'q0002',
  question_no: '2',
  source_order: 2,
  a: { status: 'failed', seconds: null, result: null, error: { code: 'QUESTION_EXTRACT_FAILED', message: '本题失败' } },
})

function payload(overrides: Record<string, unknown> = {}) {
  return {
    job_id: 'job-1',
    paper_id: 'paper-1',
    paper_title: '对照样卷',
    status: 'succeeded',
    source: 'pdf',
    source_edition: 'annotated',
    shared_prep_seconds: 10,
    document_wait_seconds: 600,
    summary,
    questions: [question(), secondQuestion],
    ...overrides,
  }
}

function serve(body: Record<string, unknown>, putBody: Record<string, unknown> | null = null, calls: unknown[] = []) {
  server.use(
    http.get(BASE, () => HttpResponse.json(body)),
    http.put(`${BASE}/q0001/evaluation`, async ({ request }) => {
      const sent = await request.json()
      calls.push(sent)
      return HttpResponse.json(putBody ?? { ...question(), evaluation: sent })
    }),
  )
}


describe('formatSeconds / splitMarkdownImages', () => {
  it('未知耗时不造数', () => {
    expect(formatSeconds(null)).toBe('未测到')
    expect(formatSeconds(undefined)).toBe('未测到')
    expect(formatSeconds(Number.NaN)).toBe('未测到')
    expect(formatSeconds(4.25)).toBe('4.3 秒')
  })

  it('把 MinerU 图片引用切成图片块而不是路径文本', () => {
    expect(splitMarkdownImages('前![图](images/0.jpg)后')).toEqual([
      { kind: 'text', value: '前' },
      { kind: 'image', value: 'images/0.jpg' },
      { kind: 'text', value: '后' },
    ])
    expect(splitMarkdownImages('没有图片')).toEqual([{ kind: 'text', value: '没有图片' }])
  })
})


describe('MinerU image authorization boundary', () => {
  const images = [{ asset_key: 'mineru-0', url: 'https://untrusted.example/ignored' }]
  const canonical = '/api/v1/imports/job-1/recognition-evaluation/%E4%B8%AD%E6%96%87/assets/mineru-0'

  it('only renders registered same-question assets, including Unicode keys', () => {
    const view = renderWithAuth(<MineruMarkdown jobId="job-1" questionKey="中文" images={images}
      markdown={'![图](/api/v1/imports/job-1/recognition-evaluation/中文/assets/mineru-0)'} />, testAdministrator)
    expect(screen.getByRole('img')).toHaveAttribute('src', canonical)
    fireEvent.error(screen.getByRole('img'))
    expect(view.auth.checkResourceSession).toHaveBeenCalledOnce()
    expect(screen.getByRole('alert')).toHaveTextContent('图片资源不可用')
  })

  it.each([
    'https://untrusted.example/steal',
    '//untrusted.example/a',
    '/api/v1/imports/job-1/recognition-evaluation/other/assets/mineru-0',
    '/api/v1/imports/job-1/recognition-evaluation/中文/assets/unknown',
    '/api/v1/imports/job-1/recognition-evaluation/中文/assets/mineru-0?token=x',
    '/api/v1/imports/job-1/recognition-evaluation/中文%2fother/assets/mineru-0',
    '/api/v1/imports/job-1/recognition-evaluation/%ZZ/assets/mineru-0',
  ])('does not request unregistered or unsafe image %s', (reference) => {
    render(<MineruMarkdown jobId="job-1" questionKey="中文" images={images} markdown={`![图](${reference})`} />)
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('图片资源不可用')
  })
})

describe('RecognitionComparison', () => {
  it('显示题数、两路计数、耗时和逐题原图/A/B 结果', async () => {
    serve(payload())
    render(<RecognitionComparison jobId="job-1" />)

    expect(await screen.findByText('对照样卷')).toBeInTheDocument()
    expect(screen.getByText('A 成功 / 失败').nextElementSibling).toHaveTextContent('1 / 1')
    expect(screen.getByText('B 成功 / 失败').nextElementSibling).toHaveTextContent('2 / 0')
    expect(screen.getByText('共用准备耗时').nextElementSibling).toHaveTextContent('10.0 秒')
    expect(screen.getByText('文档总等待（含人工）').nextElementSibling).toHaveTextContent('600.0 秒')
    expect(screen.getByText('识别对照（仅评估，不进入题库）')).toBeInTheDocument()
    expect(screen.getAllByAltText('第 1 题 原图 1')[0]).toHaveAttribute('src', '/api/v1/imports/job-1/recognition-evaluation/q0001/assets/part-stem')
    expect(screen.getAllByText(/视觉模型请求失败/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/MinerU 3.0 秒/).length).toBeGreaterThan(0)
    expect(screen.getAllByAltText('MinerU 原始配图 1')[0]).toHaveAttribute(
      'src',
      '/api/v1/imports/job-1/recognition-evaluation/q0001/assets/mineru-0',
    )
    // 没测到的耗时留空，不造数。
    expect(screen.getAllByText(/未测到/).length).toBeGreaterThan(0)
  })

  it('保存评价后显示当前值，刷新仍读取服务端保存的评价', async () => {
    const calls: unknown[] = []
    serve(payload(), null, calls)
    const user = userEvent.setup()
    const view = render(<RecognitionComparison jobId="job-1" />)

    const select = (await screen.findAllByLabelText('第 1 题 评价'))[0]
    await user.selectOptions(select, 'b_better')
    await user.type(screen.getAllByLabelText('第 1 题 备注')[0], '下标错')
    await user.click(screen.getAllByRole('button', { name: '保存评价' })[0])

    expect(await screen.findAllByText('已保存当前评价。')).not.toHaveLength(0)
    expect(calls[0]).toEqual({ verdict: 'b_better', note: '下标错' })
    expect(select).toHaveValue('b_better')

    // 刷新后服务端返回已保存的评价。
    serve(payload({ questions: [question({ evaluation: { verdict: 'b_better', note: '下标错' } }), secondQuestion] }))
    view.unmount()
    render(<RecognitionComparison jobId="job-1" />)
    const reloaded = (await screen.findAllByLabelText('第 1 题 评价'))[0]
    await waitFor(() => expect(reloaded).toHaveValue('b_better'))
    expect(screen.getAllByLabelText('第 1 题 备注')[0]).toHaveValue('下标错')
  })

  it('加载失败时给出错误和重试入口', async () => {
    server.use(http.get(BASE, () => HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: '识别对照任务不存在' } }, { status: 404 })))
    render(<RecognitionComparison jobId="job-1" />)
    expect(await screen.findByRole('alert')).toHaveTextContent('识别对比结果加载失败')
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument()
  })
})
