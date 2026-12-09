// 模块职责：前端自动化测试（frontend/tests/unit/source-bundle-viewer.test.tsx）。

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { SourceBundleViewer } from '@/features/reviews/SourceBundleViewer'
import { clearSourceMaterialCache } from '@/features/reviews/sourceMaterialCache'
import type { SourceReadiness } from '@/features/reviews/SourceBundleViewer'
import { installFailedImageDecode, restoreImageDecode } from '../helpers/image-decode'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const OTHER = 'c'.repeat(64)
/** 退回裁剪的任务 id 必须是规范 UUID，后端才认这条受控预览路径。 */
const JOB = '3f1a6c2e-5b47-4c9d-9f0a-1c2d3e4f5a6b'

/** 把默认片段的原页路径换成规范 UUID 任务，让退回裁剪入口能出现。 */
function partsWithJob(jobId = JOB) {
  return comparison().parts.map((part) => ({
    ...part,
    page_preview_path: `/api/v1/imports/${jobId}/pages/${part.page_no}/preview`,
  }))
}

function comparison(overrides: Record<string, unknown> = {}) {
  return {
    candidate_id: 'candidate-1',
    version: 3,
    question_key: 'q0001',
    bundle_hash: BUNDLE,
    content_hash: CONTENT,
    input_fingerprint: 'f'.repeat(64),
    region_revision: 4,
    bound_region_revision: 4,
    crop_pdf_path: '/api/v1/question-candidates/candidate-1/source-materials/pdf',
    crop_pdf_sha256: 'd'.repeat(64),
    parts: [
      {
        part_id: 'stem-1',
        role: 'question',
        page_no: 2,
        rect: [10, 20, 400, 300],
        image_sha256: 'e'.repeat(64),
        image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/stem-1',
        page_preview_path: '/api/v1/imports/job-1/pages/2/preview',
      },
      {
        part_id: 'ans-1',
        role: 'answer',
        page_no: 6,
        rect: [10, 40, 500, 120],
        image_sha256: '1'.repeat(64),
        image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/ans-1',
        page_preview_path: '/api/v1/imports/job-1/pages/6/preview',
      },
    ],
    field_refs: { stem_markdown: ['stem-1'], answer: ['ans-1'], solution: [] },
    figure_assets: [],
    answer_state: 'source_absent',
    solution_state: 'not_selected',
    ...overrides,
  }
}

describe('确认材料对照', () => {
  const calls: string[] = []
  const revoked: string[] = []

  beforeEach(() => {
    clearSourceMaterialCache()
    calls.length = 0
    revoked.length = 0
    if (typeof URL.createObjectURL !== 'function') URL.createObjectURL = () => ''
    if (typeof URL.revokeObjectURL !== 'function') URL.revokeObjectURL = () => {}
    let serial = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:source-${serial++}`)
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => {
      revoked.push(String(url))
    })
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ request }) => {
        calls.push(request.url)
        return HttpResponse.json(comparison())
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['pdf'], { type: 'application/pdf' }))
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['png'], { type: 'image/png' }))
      }),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['page'], { type: 'image/png' }))
      }),
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['figure'], { type: 'image/png' }))
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/figures/:figureId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['source-figure'], { type: 'image/png' }))
      }),
    )
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('按确认顺序展示片段与逐题 PDF，不再露出材料哈希与字段映射，且不叠加 API 前缀', async () => {
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /题面/ })).not.toHaveTextContent('stem-1')
    expect(screen.getByRole('button', { name: /答案/ })).toHaveTextContent('第 6 页')
    expect(screen.getByText('答案：原卷没有')).toBeInTheDocument()
    expect(screen.getByText('解析：未纳入')).toBeInTheDocument()
    // 材料哈希、片段 id、字段映射与修订号不再出现在界面上。
    expect(screen.queryByText(`材料：${BUNDLE}`, { exact: false })).not.toBeInTheDocument()
    expect(screen.queryByText('题干：stem-1')).not.toBeInTheDocument()
    expect(screen.queryByText('答案：ans-1')).not.toBeInTheDocument()
    expect(screen.queryByText(/材料修订/)).not.toBeInTheDocument()
    expect(screen.queryByText('材料详情')).not.toBeInTheDocument()
    // 原页不再作为对照内容展示，但仍按受控路径加载并参与就绪校验。
    expect(screen.queryByRole('img', { name: '第 2 页原页' })).not.toBeInTheDocument()
    expect(screen.getByText('逐题材料 PDF')).toBeInTheDocument()
    expect(calls.some((url) => url.includes('/api/v1/api/v1'))).toBe(false)
    expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/source-comparison'))).toBe(true)
    expect(calls.some((url) => url.endsWith('/imports/job-1/pages/2/preview'))).toBe(true)
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()
  })

  it('已选入状态显示已取得来源，不误报未知', async () => {
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({
      answer_state: 'selected', solution_state: 'selected',
    }))))
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} />)
    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeVisible()
    expect(screen.getByText('答案：已取得来源')).toBeVisible()
    expect(screen.getByText('解析：已取得来源')).toBeVisible()
    expect(screen.queryByText(/未知（selected）/)).not.toBeInTheDocument()
  })

  it('组卷网逐题原图不依赖PDF和原页，合并图可供答案解析共同引用', async () => {
    const data = comparison({
      source_type: 'zjw_question', crop_pdf_path: null, crop_pdf_sha256: null,
      region_revision: null, bound_region_revision: null,
      parts: comparison().parts.map((part, index) => ({
        ...part, page_no: null, rect: null, page_preview_path: undefined,
        role: index === 1 ? 'answer_solution' : 'question',
      })),
      field_refs: { stem_markdown: ['stem-1'], answer: ['ans-1'], solution: ['ans-1'] },
      answer_state: 'linked', solution_state: 'linked',
      figure_assets: [{ figure_id: 'f0001', source_part_id: 'stem-1', artifact_id: 'artifact-1',
        sha256: '7'.repeat(64), path: '/api/v1/question-candidates/candidate-1/source-materials/figures/f0001' }],
    })
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(data)))
    const readiness: SourceReadiness[] = []
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT}
      onReadiness={(value) => readiness.push(value)} onReopenCrop={vi.fn()} />)
    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeVisible()
    // 组卷网题没有答案片段可切换：合并图要能直接切过去。
    expect(screen.getByRole('button', { name: /答案解析合并原图/ })).toBeVisible()
    // 配图资产不再逐张罗列在对照栏，但仍按受控路径加载并核对。
    expect(screen.queryByRole('img', { name: 'f0001' })).not.toBeInTheDocument()
    expect(screen.queryByText(/来源片段/)).not.toBeInTheDocument()
    expect(screen.queryByText('配图资产')).not.toBeInTheDocument()
    // 没有 PDF 时不留空详情栏。
    expect(screen.queryByText('逐题材料 PDF')).not.toBeInTheDocument()
    expect(document.querySelector('details')).toBeNull()
    expect(screen.queryByText(/对应原页/)).not.toBeInTheDocument()
    expect(screen.queryByText(/材料修订/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    expect(calls.filter((url) => /\/pdf$|\/preview$/.test(url))).toEqual([])
    expect(calls.filter((url) => url.endsWith('/parts/ans-1'))).toHaveLength(1)
    expect(calls.filter((url) => url.endsWith('/source-materials/figures/f0001'))).toHaveLength(1)
    expect(calls.some((url) => url.endsWith('/figures/artifact-1'))).toBe(false)
    await userEvent.setup().click(screen.getByRole('button', { name: /答案解析合并原图/ }))
    expect(screen.getByRole('img', { name: '原题 · 答案解析合并原图' })).toBeVisible()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
  })

  it.each([
    '/api/v1/question-candidates/other-candidate/source-materials/figures/f0001',
    '/api/v1/question-candidates/candidate-1/source-materials/figures/other-figure',
  ])('来源配图路径与候选或配图不符时拒绝加载：%s', async (path) => {
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({
      source_type: 'zjw_question', crop_pdf_path: null, crop_pdf_sha256: null,
      parts: comparison().parts.map((part) => ({ ...part, page_no: null, rect: null, page_preview_path: undefined })),
      figure_assets: [{ figure_id: 'f0001', source_part_id: 'stem-1', artifact_id: 'artifact-1', sha256: '7'.repeat(64), path }],
    }))))
    const readiness: SourceReadiness[] = []
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT}
      onReadiness={(value) => readiness.push(value)} />)
    expect(await screen.findByText('配图 f0001 的路径无法核对，不能据此通过。')).toBeVisible()
    expect(calls.some((url) => url.includes('/figures/'))).toBe(false)
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
  })

  it('未标记为组卷网来源时仍要求PDF，不能因空路径绕过旧材料加载', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({ crop_pdf_path: null }))),
      http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, ({ request }) => {
        calls.push(request.url)
        return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND' } }, { status: 404 })
      }),
    )
    const readiness: SourceReadiness[] = []
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT}
      onReadiness={(value) => readiness.push(value)} />)
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
    expect(screen.getByText('确认材料没有加载完成，不能据此通过。')).toBeVisible()
    // 普通来源仍会尝试逐题 PDF；拿不到就不就绪，而不是当作辅助资源忽略。
    expect(calls.some((url) => url.endsWith('/source-materials/pdf'))).toBe(true)
  })

  it('片段图像失败时给出重试，并且不能通过', async () => {
    const user = userEvent.setup()
    const readiness: SourceReadiness[] = []
    let parts = 0
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, () => {
        parts += 1
        if (parts === 1) return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
        return new HttpResponse(new Blob(['png'], { type: 'image/png' }))
      }),
    )
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByText('确认材料没有加载完成，不能据此通过。')).toBeInTheDocument()
    expect(screen.queryByRole('img', { name: /模拟试卷/ })).not.toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))

    await user.click(screen.getByRole('button', { name: '重试加载确认材料' }))
    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
  })

  it('材料摘要不一致时不展示成已核对原件', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({ bundle_hash: OTHER }))),
    )
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByText('确认材料与当前题目不一致，不能据此通过。')).toBeInTheDocument()
    expect(screen.queryByTitle('逐题材料 PDF')).not.toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
  })

  it('配图缺失和错归属会明确标出，并阻止通过', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({
        figure_assets: [
          { figure_id: 'f1', source_part_id: 'missing-part', artifact_id: null, sha256: null, path: null },
        ],
      }))),
    )
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        problems={['figure_asset_missing']}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByText('配图缺失，需要处理后再通过。')).toBeInTheDocument()
    expect(screen.getByText('配图 f1 的归属片段不在已确认材料中。')).toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
  })

  it('切换题目时取消旧地址并释放对象 URL', async () => {
    const view = render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} />)
    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    const created = revoked.length
    view.rerender(<SourceBundleViewer candidateId="candidate-2" bundleHash={OTHER} contentHash={CONTENT} />)
    await waitFor(() => expect(revoked.length).toBeGreaterThan(created))
    expect(revoked).toContain('blob:source-0')
  })

  it('原确认包配图和候选补图都按各自的受控路径加载', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({
        figure_assets: [
          {
            figure_id: 'f1',
            source_part_id: 'stem-1',
            artifact_id: null,
            sha256: '7'.repeat(64),
            path: '/api/v1/imports/job-1/question-source-bundles/q0001/figures/f1',
          },
          {
            figure_id: 'f2',
            source_part_id: 'stem-1',
            artifact_id: 'artifact-2',
            sha256: '8'.repeat(64),
            path: '/api/v1/question-candidates/candidate-1/figures/artifact-2',
          },
        ],
      }))),
      http.get(`${BASE}/imports/:jobId/question-source-bundles/:questionKey/figures/:figureId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['bundle-figure'], { type: 'image/png' }))
      }),
    )
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
    expect(calls.some((url) => url.endsWith('/imports/job-1/question-source-bundles/q0001/figures/f1'))).toBe(true)
    expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/figures/artifact-2'))).toBe(true)
    // 配图不再逐张显示在对照栏，但仍按受控路径加载并参与就绪校验。
    expect(screen.queryByRole('img', { name: 'f1' })).not.toBeInTheDocument()
    expect(screen.queryByRole('img', { name: 'f2' })).not.toBeInTheDocument()
    expect(screen.queryByText('这张配图还没有可核对的图像。')).not.toBeInTheDocument()
  })

  it('原确认包配图加载失败时不能 ready', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({
        figure_assets: [
          {
            figure_id: 'f1',
            source_part_id: 'stem-1',
            artifact_id: null,
            sha256: '7'.repeat(64),
            path: '/api/v1/imports/job-1/question-source-bundles/q0001/figures/f1',
          },
        ],
      }))),
      http.get(`${BASE}/imports/:jobId/question-source-bundles/:questionKey/figures/:figureId`, () => (
        HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
      )),
    )
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByText('配图 f1 的图像没有加载，不能据此通过。')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
  })

  it('图片解码失败会撤销 ready，重新加载后恢复', async () => {
    const user = userEvent.setup()
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReadiness={(value) => readiness.push(value)}
      />,
    )
    const part = await screen.findByRole('img', { name: '原题 · 题面' })
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))

    fireEvent.error(part)

    expect(await screen.findByText('有片段图像没有解码成功，不能据此通过。')).toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))

    await user.click(screen.getByRole('button', { name: '重新加载确认材料' }))
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
  })

  it('候选补图按候选 figures 加载并参与就绪校验，不依赖确认包', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['figure'], { type: 'image/png' }))
      }),
    )
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        figures={[{ artifact_id: 'artifact-9', path: '/api/v1/question-candidates/candidate-1/figures/artifact-9' }]}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    expect(screen.getByText('逐题材料 PDF')).toBeInTheDocument()
    expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/figures/artifact-9'))).toBe(true)
    expect(screen.queryByText('这张配图还没有可核对的图像。')).not.toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
  })

  it('候选补图加载失败时不能 ready', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, ({ request }) => {
        calls.push(request.url)
        return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing' } }, { status: 404 })
      }),
    )
    const readiness: SourceReadiness[] = []
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        figures={[{ artifact_id: 'artifact-9', path: '/api/v1/question-candidates/candidate-1/figures/artifact-9' }]}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    expect(await screen.findByText('配图 artifact-9 的图像没有加载，不能据此通过。')).toBeInTheDocument()
    expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/figures/artifact-9'))).toBe(true)
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
  })

  it('候选补图解不出图像时不能 ready', async () => {
    server.use(
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, ({ request }) => {
        calls.push(request.url)
        return new HttpResponse(new Blob(['figure'], { type: 'image/png' }))
      }),
    )
    installFailedImageDecode()
    try {
      const readiness: SourceReadiness[] = []
      render(
        <SourceBundleViewer
          candidateId="candidate-1"
          bundleHash={BUNDLE}
          contentHash={CONTENT}
          figures={[{ artifact_id: 'artifact-9', path: '/api/v1/question-candidates/candidate-1/figures/artifact-9' }]}
          onReadiness={(value) => readiness.push(value)}
        />,
      )

      expect((await screen.findAllByText('有配图图像没有解码成功，不能据此通过。')).length).toBeGreaterThan(0)
      expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/figures/artifact-9'))).toBe(true)
      await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
    } finally {
      restoreImageDecode()
    }
  })

  it('保存只换内容摘要时复用材料对象 URL：重取对照但不重下材料、不释放', async () => {
    const readiness: SourceReadiness[] = []
    const view = render(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )
    const part = await screen.findByRole('img', { name: '原题 · 题面' })
    const src = part.getAttribute('src')
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
    const materialCalls = () => calls.filter((url) => url.includes('/source-materials/') || /\/pages\/\d+\/preview$/.test(url))
    const materialsBefore = materialCalls().length
    const comparisonsBefore = calls.filter((url) => url.endsWith('/source-comparison')).length

    // 保存正文后内容摘要变化，材料片段不变：服务端对照带新摘要。
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ request }) => {
      calls.push(request.url)
      return HttpResponse.json(comparison({ content_hash: OTHER }))
    }))
    view.rerender(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={OTHER} onReadiness={(value) => readiness.push(value)} />,
    )

    // 等待新摘要与新就绪同时到达：先满足摘要再断言 ready 会撞上中间态的 ready:false。
    await waitFor(() => {
      expect(readiness.at(-1)?.contentHash).toBe(OTHER)
      expect(readiness.at(-1)?.ready).toBe(true)
    })
    expect(materialCalls().length).toBe(materialsBefore)
    expect(calls.filter((url) => url.endsWith('/source-comparison')).length).toBe(comparisonsBefore + 1)
    expect(revoked).toEqual([])
    expect(screen.getByRole('img', { name: '原题 · 题面' })).toBe(part)
    expect(part).toHaveAttribute('src', src)
  })

  it('内容摘要变化且材料描述也变时整包重载并释放旧对象 URL', async () => {
    const readiness: SourceReadiness[] = []
    const view = render(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )
    await screen.findByRole('img', { name: '原题 · 题面' })
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))

    // 保存后内容摘要变化，同时材料包多了一段：必须整包重载，不能拿旧片段冒充新摘要。
    const extended = comparison({
      content_hash: OTHER,
      parts: [...comparison().parts, {
        part_id: 'extra-1',
        role: 'solution',
        page_no: 4,
        rect: [10, 10, 200, 100],
        image_sha256: '2'.repeat(64),
        image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/extra-1',
        page_preview_path: '/api/v1/imports/job-1/pages/4/preview',
      }],
    })
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(extended)))
    view.rerender(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={OTHER} onReadiness={(value) => readiness.push(value)} />,
    )

    await waitFor(() => expect(calls.some((url) => url.endsWith('/parts/extra-1'))).toBe(true))
    expect(revoked.length).toBeGreaterThan(0)
    await waitFor(() => {
      expect(readiness.at(-1)?.contentHash).toBe(OTHER)
      expect(readiness.at(-1)?.ready).toBe(true)
    })
  })

  it('内容摘要变化但对照没跟上时撤销 ready，不拿旧材料冒充新摘要', async () => {
    const readiness: SourceReadiness[] = []
    const view = render(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )
    await screen.findByRole('img', { name: '原题 · 题面' })
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))

    // 服务端对照仍停在旧摘要：刷新核对不过，不能沿用旧的 ready。
    view.rerender(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={OTHER} onReadiness={(value) => readiness.push(value)} />,
    )

    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
    expect(await screen.findByText('确认材料与当前题目不一致，不能据此通过。')).toBeInTheDocument()
  })

  it('候选补图变化时重新获取并加载新配图', async () => {
    const readiness: SourceReadiness[] = []
    const view = render(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )
    await screen.findByRole('img', { name: '原题 · 题面' })
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))

    // 内容摘要不变，但候选补图多了一张：必须重新获取并加载新图。
    view.rerender(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        figures={[{ artifact_id: 'artifact-9', path: '/api/v1/question-candidates/candidate-1/figures/artifact-9' }]}
        onReadiness={(value) => readiness.push(value)}
      />,
    )

    await waitFor(() => expect(calls.some((url) => url.endsWith('/question-candidates/candidate-1/figures/artifact-9'))).toBe(true))
    expect(screen.queryByRole('img', { name: '配图' })).not.toBeInTheDocument()
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
  })

  it('切题后旧题在途加载的结果不覆盖新题材料', async () => {
    const readiness: SourceReadiness[] = []
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, async ({ params }) => {
        if (params.id === 'candidate-1') await delay(150)
        return HttpResponse.json(params.id === 'candidate-2'
          ? comparison({ candidate_id: 'candidate-2', version: 9 })
          : comparison({ candidate_id: String(params.id) }))
      }),
    )
    const view = render(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )
    // candidate-1 的加载还没回来就切到 candidate-2。
    view.rerender(
      <SourceBundleViewer candidateId="candidate-2" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )

    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
    await delay(200)
    expect(readiness.at(-1)?.ready).toBe(true)
    expect(readiness.at(-1)?.version).toBe(9)
    expect(calls.some((url) => url.includes('/candidate-2/source-materials/parts/'))).toBe(true)
  })

  it.each([
    { label: 'PDF sha 变化', overrides: { crop_pdf_sha256: 'e'.repeat(64) } },
    { label: 'PDF 路径变化', overrides: { crop_pdf_path: '/api/v1/question-candidates/candidate-1/source-materials/pdf?rev=2' } },
  ])('同材料包仅 PDF 描述变化（$label）时整包重载并释放旧 PDF URL', async ({ overrides }) => {
    const readiness: SourceReadiness[] = []
    const view = render(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={(value) => readiness.push(value)} />,
    )
    await screen.findByRole('img', { name: '原题 · 题面' })
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(true))
    const pdfCallsBefore = calls.filter((url) => url.endsWith('/source-materials/pdf')).length

    // 内容摘要变化、材料片段不变，但 PDF 描述变了：不能沿用旧 PDF，必须整包重载。
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(comparison({ content_hash: OTHER, ...overrides }))))
    view.rerender(
      <SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={OTHER} onReadiness={(value) => readiness.push(value)} />,
    )

    await waitFor(() => {
      expect(readiness.at(-1)?.contentHash).toBe(OTHER)
      expect(readiness.at(-1)?.ready).toBe(true)
    })
    expect(revoked.length).toBeGreaterThan(0)
    // PDF 描述变化 → 签名变化 → 整包重载，重下 PDF。
    expect(calls.filter((url) => url.endsWith('/source-materials/pdf')).length).toBe(pdfCallsBefore + 1)
  })

  it('重解析与退回裁剪在同一排，两个按钮都可点，且不出现常态说明卡片', async () => {
    // 用显式闸门卡住对照响应：退回入口只能在材料加载完之后出现。
    // 谁把它的等待写成同步 getByRole，就会在这里稳定失败，而不是偶尔绿。
    let release!: () => void
    const gate = new Promise<void>((resolve) => { release = resolve })
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, async () => {
      await gate
      return HttpResponse.json(comparison({ job_id: JOB, parts: partsWithJob() }))
    }))
    const onReparse = vi.fn()
    const onReopenCrop = vi.fn()
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status: 'whole_reused', reason: '整卷复用' } }}
        onReparse={onReparse}
        onReopenCrop={onReopenCrop}
      />,
    )

    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    // 重解析入口不依赖确认材料，此刻就该在；退回入口依赖材料，此刻还不该在。
    expect(screen.queryByRole('button', { name: '退回裁剪修改' })).not.toBeInTheDocument()
    release()
    const reopen = await screen.findByRole('button', { name: '退回裁剪修改' })
    // 同一排：两个按钮共用一个容器，容器里没有别的文字说明。
    const row = reparse.parentElement
    expect(row).toBe(reopen.parentElement)
    expect(row).toHaveTextContent(/^重解析本题退回裁剪修改$/)
    expect(reparse).toBeEnabled()
    expect(reopen).toBeEnabled()

    await userEvent.setup().click(reparse)
    await userEvent.setup().click(reopen)
    expect(onReparse).toHaveBeenCalledTimes(1)
    expect(onReopenCrop).toHaveBeenCalledWith(JOB)

    // 常态说明卡片、材料哈希与技术串都不再出现。
    expect(screen.queryByLabelText('题目识别来源')).not.toBeInTheDocument()
    expect(screen.queryByText(/识别来源：/)).not.toBeInTheDocument()
    expect(screen.queryByText(/结构化完成不是正确性证明/)).not.toBeInTheDocument()
    expect(screen.queryByText(/裁框漏内容请退回裁剪/)).not.toBeInTheDocument()
    expect(screen.queryByText(`材料：${BUNDLE}`, { exact: false })).not.toBeInTheDocument()
    expect(screen.queryByText('stem-1')).not.toBeInTheDocument()
    expect(screen.queryByText('字段对应片段')).not.toBeInTheDocument()
    expect(screen.queryByText('配图资产')).not.toBeInTheDocument()
  })

  it.each(['queued', 'running'])('重解析排队或执行中（%s）按钮禁用并显示重解析中…', async (status) => {
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status: 'whole_reused' } }}
        onReparse={vi.fn()}
        regenerationStatus={status}
      />,
    )

    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    expect(reparse).toBeDisabled()
    expect(reparse).toHaveAttribute('aria-busy', 'true')
    expect(reparse).toHaveTextContent('重解析中…')
  })

  it.each(['needs_recrop', 'needs_reparse'])('reuse 状态为 %s 时重解析按钮按原规则禁用', async (status) => {
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status } }}
        onReparse={vi.fn()}
      />,
    )

    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    if (status === 'needs_recrop') {
      expect(reparse).toBeDisabled()
    } else {
      expect(reparse).toBeEnabled()
    }
    expect(reparse).toHaveAttribute('aria-busy', 'false')
  })

  it('外部禁用重解析时按钮不可点，退回裁剪的禁用独立生效', async () => {
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(
      comparison({ job_id: JOB, parts: partsWithJob() }),
    )))
    const onReparse = vi.fn()
    const onReopenCrop = vi.fn()
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status: 'whole_reused' } }}
        onReparse={onReparse}
        reparseDisabled
        onReopenCrop={onReopenCrop}
        reopenDisabled
      />,
    )

    const reparse = await screen.findByRole('button', { name: '重解析本题' })
    const reopen = await screen.findByRole('button', { name: '退回裁剪修改' })
    expect(reparse).toBeDisabled()
    expect(reopen).toBeDisabled()
    await userEvent.setup().click(reparse)
    await userEvent.setup().click(reopen)
    expect(onReparse).not.toHaveBeenCalled()
    expect(onReopenCrop).not.toHaveBeenCalled()
  })

  it('没有 reuse 证据或没有重解析入口时不渲染这个按钮，退回裁剪照常', async () => {
    server.use(http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(
      comparison({ job_id: JOB, parts: partsWithJob() }),
    )))
    const onReopenCrop = vi.fn()
    const view = render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        onReopenCrop={onReopenCrop}
      />,
    )
    expect(await screen.findByRole('button', { name: '退回裁剪修改' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '重解析本题' })).not.toBeInTheDocument()

    view.rerender(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status: 'whole_reused' } }}
        onReopenCrop={onReopenCrop}
      />,
    )
    expect(screen.queryByRole('button', { name: '重解析本题' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '退回裁剪修改' })).toBeEnabled()
  })

  it('重解析失败的原因独立成 alert 显示在按钮排下面', async () => {
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status: 'reparse_failed', reason: '模型超时' } }}
        onReparse={vi.fn()}
        regenerationError="模型超时"
      />,
    )

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('重解析失败：模型超时')
    // 错误提示不改变按钮的可用性，只把原因说清。
    expect(screen.getByRole('button', { name: '重解析本题' })).toBeEnabled()
    expect(screen.queryByText(/不会自动循环重试/)).not.toBeInTheDocument()
    // 位置：错误提示在按钮排下面，不挤进按钮排，也不替代按钮。
    const row = screen.getByRole('button', { name: '重解析本题' }).parentElement
    expect(row).not.toContainElement(alert)
    expect(row?.compareDocumentPosition(alert) ?? 0).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('没有重解析失败原因时不渲染失败提示', async () => {
    render(
      <SourceBundleViewer
        candidateId="candidate-1"
        bundleHash={BUNDLE}
        contentHash={CONTENT}
        evidence={{ reuse: { status: 'whole_reused' } }}
        onReparse={vi.fn()}
      />,
    )

    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    expect(screen.queryByText(/重解析失败：/)).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('逐题 PDF 下载失败时撤销就绪，普通来源不能靠裁片绕过', async () => {
    const readiness: SourceReadiness[] = []
    server.use(http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, ({ request }) => {
      calls.push(request.url)
      return HttpResponse.json({ error: { code: 'RESOURCE_NOT_FOUND', message: 'missing pdf' } }, { status: 404 })
    }))
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT}
      onReadiness={(value) => readiness.push(value)} />)
    await waitFor(() => expect(readiness.at(-1)?.ready).toBe(false))
    expect(screen.getByText('确认材料没有加载完成，不能据此通过。')).toBeVisible()
    // PDF 是普通来源的必需材料，不是可选附件。
    expect(calls.some((url) => url.endsWith('/source-materials/pdf'))).toBe(true)
  })

  it('逐题材料 PDF 默认折叠，展开后才显示内容', async () => {
    const user = userEvent.setup()
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} />)

    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeInTheDocument()
    const summary = screen.getByText('逐题材料 PDF')
    const details = summary.closest('details')
    expect(details).not.toHaveAttribute('open')
    expect(screen.queryByTitle('逐题材料 PDF')).not.toBeInTheDocument()
    // PDF 是必需材料：完整加载时就已下载，折叠只是不渲染 iframe。
    expect(calls.filter((url) => url.endsWith('/source-materials/pdf'))).toHaveLength(1)

    await user.click(summary)
    expect(details).toHaveAttribute('open')
    expect(await screen.findByTitle('逐题材料 PDF')).toHaveAttribute('src', expect.stringContaining('blob:source-'))
    // 展开不触发第二次下载。
    expect(calls.filter((url) => url.endsWith('/source-materials/pdf'))).toHaveLength(1)
  })

  it('原题图占满对照栏宽度，不再并排展示对应原页', async () => {
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} />)

    const part = await screen.findByRole('img', { name: '原题 · 题面' })
    expect(part).toHaveClass('block', 'h-auto', 'w-full')
    expect(screen.queryByText(/对应原页/)).not.toBeInTheDocument()
    expect(screen.queryByRole('img', { name: /第 \d+ 页原页/ })).not.toBeInTheDocument()
    // 原页不再并排，但受控路径仍要加载，否则就绪校验形同虚设。
    expect(calls.some((url) => url.endsWith('/imports/job-1/pages/2/preview'))).toBe(true)
  })
})

it('学生版单片段只显示原题，未采集不等于原卷没有答案', async () => {
  if (typeof URL.createObjectURL !== 'function') URL.createObjectURL = () => ''
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:student')
  const data = comparison({ source_type: 'zjw_question', crop_pdf_path: null, crop_pdf_sha256: null,
    parts: [{ ...comparison().parts[0], page_no: null, rect: null, page_preview_path: undefined }],
    field_refs: { stem_markdown: ['stem-1'], answer: [], solution: [] },
    answer_state: 'not_selected', solution_state: 'not_selected' })
  server.use(
    http.get(`${BASE}/question-candidates/:id/source-comparison`, () => HttpResponse.json(data)),
    http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, () => new HttpResponse(new Blob(['png']))),
  )
  try {
    const ready = vi.fn()
    render(<SourceBundleViewer candidateId="candidate-1" bundleHash={BUNDLE} contentHash={CONTENT} onReadiness={ready} />)
    expect(await screen.findByRole('img', { name: '原题 · 题面' })).toBeVisible()
    expect(screen.getByText('答案：本次未采集')).toBeVisible()
    expect(screen.queryByRole('group', { name: '已确认片段' })).not.toBeInTheDocument()
    // 组卷网来源没有 PDF：不留空的详情栏，对照栏只留原题图。
    expect(screen.queryByText('逐题材料 PDF')).not.toBeInTheDocument()
    expect(document.querySelector('details')).toBeNull()
    expect(screen.queryByText('材料详情')).not.toBeInTheDocument()
    await waitFor(() => expect(ready).toHaveBeenLastCalledWith(expect.objectContaining({ ready: true })))
  } finally { create.mockRestore() }
})
