// 模块职责：新建导入弹窗的"发布后知识点与难度建议"选择与冻结回归
// （frontend/tests/unit/new-import-metadata-scope.test.tsx）。
// 覆盖：默认关闭、两来源传递、不可用原因与禁用、PDF 批量提交冻结、选项缺失兜底。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'

import { NewImportDialog } from '@/features/imports/NewImportDialog'
import { mineruRegionOption, pdfUploadLimits, zjwQuestionOption } from '../msw/handlers'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const detailUrl = 'https://zujuan.xkw.com/gzsx/shijuan/123p1.html'

const AVAILABLE_METADATA = {
  available: true,
  reason: null,
  scopes: [
    { value: 'hs_required', label: '高中必修' },
    { value: 'hs_required_plus_selective', label: '高中必修＋选择性必修' },
  ],
  model_name: 'analyze-model',
  review_model_name: 'review-model',
}

const UNAVAILABLE_METADATA = {
  available: false,
  reason: '题目元数据分析功能未开启；仍可正常导入',
  scopes: [
    { value: 'hs_required', label: '高中必修' },
    { value: 'hs_required_plus_selective', label: '高中必修＋选择性必修' },
  ],
  model_name: null,
  review_model_name: null,
}

/** 组装完整 recognition-options 响应；metadata_analysis 是本次新增的可选顶层键。 */
function recognitionOptions(metadata: unknown) {
  return {
    pdf_upload_limits: pdfUploadLimits,
    layout: { available: true, reason: null, model_name: null, shared: false },
    modes: [],
    default_mode: null,
    mineru_region: mineruRegionOption,
    zjw_mineru_region: null,
    zjw_question: zjwQuestionOption,
    metadata_analysis: metadata,
  }
}

function serveMetadata(metadata: unknown) {
  server.use(
    http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json(recognitionOptions(metadata))),
  )
}

function pdfBodyField(body: string, name: string) {
  return body.match(new RegExp(`name="${name}"\r?\n\r?\n([^\r\n]+)`))?.[1]
}

function pdfFile(name = '试卷.pdf') {
  return new File(['%PDF-1.7'], name, { type: 'application/pdf' })
}

beforeEach(() => localStorage.clear())

describe('NewImportDialog metadata analysis scope', () => {
  it('keeps an English PDF batch in one grade without carrying over math analysis', async () => {
    serveMetadata(AVAILABLE_METADATA)
    const requests: string[] = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        requests.push(await request.text())
        return HttpResponse.json({
          job_id: `job-${requests.length}`, paper_id: `paper-${requests.length}`,
          batch_id: `batch-${requests.length}`, job_status: 'queued',
        })
      }),
    )
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(await screen.findByRole('radio', { name: '高中必修' }))
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.selectOptions(screen.getByRole('combobox', { name: /学科/ }), 'english')
    expect(screen.getByText('自动提取与图文核对，仅疑问需人工处理')).toBeVisible()
    expect(screen.getByText(/英语仅导入笔试题目，自动跳过听力和口语。题组缺少共享材料时，需人工核对/)).toBeVisible()
    expect(screen.queryByText(/人工确认后入库|不会自动通过|不会替代人工入库/)).not.toBeInTheDocument()
    await user.upload(screen.getByLabelText('选择 PDF 文件'), [pdfFile('A.pdf'), pdfFile('B.pdf')])
    const submit = screen.getByRole('button', { name: '开始导入' })
    expect(submit).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox', { name: /年级/ }), '高一')
    await user.click(submit)
    await waitFor(() => expect(requests).toHaveLength(2))
    for (const body of requests) {
      expect(pdfBodyField(body, 'subject')).toBe('english')
      expect(pdfBodyField(body, 'grade')).toBe('高一')
      expect(pdfBodyField(body, 'stage')).toBe('high_school')
      expect(pdfBodyField(body, 'region')).toBe('上海')
      expect(pdfBodyField(body, 'review_mode')).toBe('automatic')
      expect(pdfBodyField(body, 'metadata_course_scope')).toBeUndefined()
    }
  })

  it('requires grade on English ZJW submissions and drops an earlier math course scope', async () => {
    serveMetadata(AVAILABLE_METADATA)
    const posts: Array<Record<string, unknown>> = []
    server.use(http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
      posts.push(await request.json() as Record<string, unknown>)
      return HttpResponse.json({ batch_id: 'batch-en', status: 'pending' })
    }))
    const user = userEvent.setup()
    render(<NewImportDialog open />)
    await user.click(await screen.findByRole('radio', { name: '高中必修' }))
    await user.selectOptions(screen.getByRole('combobox', { name: /学科/ }), 'english')
    expect(screen.getByText('自动提取与图文核对，仅疑问需人工处理')).toBeVisible()
    expect(screen.getByText(/英语仅导入笔试题目，自动跳过听力和口语。题组缺少共享材料时，需人工核对/)).toBeVisible()
    expect(screen.queryByText(/人工确认后入库|不会自动通过|不会替代人工入库/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('组卷网链接'), 'https://zujuan.xkw.com/gzyy/shijuan/123p1.html')
    const submit = screen.getByRole('button', { name: '开始导入' })
    expect(submit).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox', { name: /年级/ }), '高三')
    await user.click(submit)
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toMatchObject({ subject: 'english', grade: '高三', review_mode: 'automatic' })
    expect(posts[0].metadata_course_scope ?? null).toBeNull()
  })

  it('requires grade on Shanghai Physics PDF and ZJW submissions and drops math course scope', async () => {
    serveMetadata(AVAILABLE_METADATA)
    const pdfRequests: string[] = []
    const zjwPosts: Array<Record<string, unknown>> = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        pdfRequests.push(await request.text())
        return HttpResponse.json({
          job_id: `job-phy-${pdfRequests.length}`,
          paper_id: `paper-phy-${pdfRequests.length}`,
          batch_id: `batch-phy-${pdfRequests.length}`,
          job_status: 'queued',
        })
      }),
      http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
        zjwPosts.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json({ batch_id: 'batch-phy-zjw', status: 'pending' })
      }),
    )
    const user = userEvent.setup()
    const { unmount } = render(<NewImportDialog open />)
    await user.click(await screen.findByRole('radio', { name: '高中必修' }))
    await user.selectOptions(screen.getByRole('combobox', { name: /学科/ }), 'physics')
    expect(screen.getByText(/缺少共享物理情境或必需电路、受力、实验图表时，需人工核对/)).toBeVisible()
    await user.type(screen.getByLabelText('组卷网链接'), 'https://zujuan.xkw.com/gzwl/shijuan/123p1.html')
    const zjwSubmit = screen.getByRole('button', { name: '开始导入' })
    expect(zjwSubmit).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox', { name: /年级/ }), '高二')
    await user.click(zjwSubmit)
    await waitFor(() => expect(zjwPosts).toHaveLength(1))
    expect(zjwPosts[0]).toMatchObject({ subject: 'physics', grade: '高二', review_mode: 'automatic' })
    expect(zjwPosts[0].metadata_course_scope ?? null).toBeNull()
    unmount()

    render(<NewImportDialog open initialSource="local_upload" />)
    await user.selectOptions(await screen.findByRole('combobox', { name: /学科/ }), 'physics')
    await user.upload(screen.getByLabelText('选择 PDF 文件'), pdfFile('物理期末.pdf'))
    const pdfSubmit = screen.getByRole('button', { name: '开始导入' })
    expect(pdfSubmit).toBeDisabled()
    await user.selectOptions(screen.getByRole('combobox', { name: /年级/ }), '高一')
    await user.click(pdfSubmit)
    await waitFor(() => expect(pdfRequests).toHaveLength(1))
    expect(pdfBodyField(pdfRequests[0], 'subject')).toBe('physics')
    expect(pdfBodyField(pdfRequests[0], 'grade')).toBe('高一')
    expect(pdfBodyField(pdfRequests[0], 'stage')).toBe('high_school')
    expect(pdfBodyField(pdfRequests[0], 'region')).toBe('上海')
    expect(pdfBodyField(pdfRequests[0], 'metadata_course_scope')).toBeUndefined()
  })

  it('defaults to no automatic analysis and omits the field from both submission sources', async () => {
    serveMetadata(AVAILABLE_METADATA)
    const pdfBodies: string[] = []
    const zjwBodies: Array<Record<string, unknown>> = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        pdfBodies.push(await request.text())
        return HttpResponse.json({ job_id: 'job-1', paper_id: 'paper-1', batch_id: 'batch-1', job_status: 'queued' })
      }),
      http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
        zjwBodies.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json({ batch_id: 'batch-2', status: 'pending' })
      }),
    )
    const user = userEvent.setup()
    const { unmount } = render(<NewImportDialog open />)

    await screen.findByRole('radio', { name: '高中必修' })
    expect(screen.getByRole('radio', { name: '不自动分析（默认）' })).toBeChecked()
    await user.type(screen.getByLabelText('组卷网链接'), detailUrl)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(zjwBodies).toHaveLength(1))
    // 合同：关闭时不得提交任何课程范围（JSON 显式 null 或省略键都可接受）。
    expect(zjwBodies[0].metadata_course_scope ?? null).toBeNull()
    unmount()

    render(<NewImportDialog open />)
    await screen.findByRole('radio', { name: '高中必修' })
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(screen.getByLabelText('选择 PDF 文件'), pdfFile())
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(pdfBodies).toHaveLength(1))
    expect(pdfBodyField(pdfBodies[0], 'metadata_course_scope')).toBeUndefined()
  })

  it('sends the selected scope on both the PDF form and the ZJW JSON submission', async () => {
    serveMetadata(AVAILABLE_METADATA)
    const pdfBodies: string[] = []
    const zjwBodies: Array<Record<string, unknown>> = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        pdfBodies.push(await request.text())
        return HttpResponse.json({ job_id: 'job-1', paper_id: 'paper-1', batch_id: 'batch-1', job_status: 'queued' })
      }),
      http.post(`${BASE}/imports/zjw-batches`, async ({ request }) => {
        zjwBodies.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json({ batch_id: 'batch-2', status: 'pending' })
      }),
    )
    const user = userEvent.setup()
    const { unmount } = render(<NewImportDialog open />)

    await user.click(await screen.findByRole('radio', { name: '高中必修' }))
    await user.type(screen.getByLabelText('组卷网链接'), detailUrl)
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(zjwBodies).toHaveLength(1))
    expect(zjwBodies[0].metadata_course_scope).toBe('hs_required')
    unmount()

    render(<NewImportDialog open />)
    await user.click(await screen.findByRole('radio', { name: '高中必修＋选择性必修' }))
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(screen.getByLabelText('选择 PDF 文件'), pdfFile())
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(pdfBodies).toHaveLength(1))
    expect(pdfBodyField(pdfBodies[0], 'metadata_course_scope')).toBe('hs_required_plus_selective')
    // 未选择时默认关闭；选中后不改变既有审核/识别字段。
    expect(pdfBodyField(pdfBodies[0], 'recognition_mode')).toBe('mineru')
    expect(pdfBodyField(pdfBodies[0], 'pipeline_version')).toBe('mineru-region-v1')
    expect(pdfBodyField(pdfBodies[0], 'review_mode')).toBe('automatic')
  })

  it('shows the reason and disables scope options when metadata analysis is unavailable, keeping plain import usable', async () => {
    serveMetadata(UNAVAILABLE_METADATA)
    const pdfBodies: string[] = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        pdfBodies.push(await request.text())
        return HttpResponse.json({ job_id: 'job-1', paper_id: 'paper-1', batch_id: 'batch-1', job_status: 'queued' })
      }),
    )
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByText('题目元数据分析功能未开启；仍可正常导入')).toBeVisible()
    expect(screen.getByRole('radio', { name: '高中必修' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '高中必修＋选择性必修' })).toBeDisabled()
    const off = screen.getByRole('radio', { name: '不自动分析（默认）' })
    expect(off).toBeChecked()
    expect(off).toBeEnabled()

    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(screen.getByLabelText('选择 PDF 文件'), pdfFile())
    const submit = screen.getByRole('button', { name: '开始导入' })
    expect(submit).toBeEnabled()
    await user.click(submit)
    await waitFor(() => expect(pdfBodies).toHaveLength(1))
    expect(pdfBodyField(pdfBodies[0], 'metadata_course_scope')).toBeUndefined()
  })

  it('freezes the scope for every file of a PDF batch and locks the choice while uploading', async () => {
    serveMetadata(AVAILABLE_METADATA)
    const pdfBodies: string[] = []
    server.use(
      http.post(`${BASE}/imports/file`, async ({ request }) => {
        pdfBodies.push(await request.text())
        return HttpResponse.json({
          job_id: `job-${pdfBodies.length}`,
          paper_id: `paper-${pdfBodies.length}`,
          batch_id: `batch-${pdfBodies.length}`,
          job_status: 'queued',
        })
      }),
    )
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    await user.click(await screen.findByRole('radio', { name: '高中必修' }))
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    await user.upload(screen.getByLabelText('选择 PDF 文件'), [pdfFile('一.pdf'), pdfFile('二.pdf')])
    await user.click(screen.getByRole('button', { name: '开始导入' }))
    await waitFor(() => expect(pdfBodies).toHaveLength(2))
    expect(pdfBodies.map((body) => pdfBodyField(body, 'metadata_course_scope')))
      .toEqual(['hs_required', 'hs_required'])
    // 提交后选择被冻结：仍显示所选范围且不可再改。
    await waitFor(() => expect(screen.getByRole('radio', { name: '高中必修' })).toBeChecked())
    expect(screen.getByRole('radio', { name: '高中必修' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '不自动分析（默认）' })).toBeDisabled()
  })

  it('renders a disabled, explained choice when the options payload omits metadata_analysis', async () => {
    // 既有夹具（frontend/tests/msw/handlers.ts）不含 metadata_analysis；不得因此放行或崩溃。
    const user = userEvent.setup()
    render(<NewImportDialog open />)

    expect(await screen.findByText('暂未取得可用的元数据分析配置；仍可选择不分析并正常导入。')).toBeVisible()
    expect(screen.getByRole('radio', { name: '高中必修' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '不自动分析（默认）' })).toBeChecked()
    await user.click(screen.getByRole('button', { name: 'PDF 文件' }))
    expect(screen.getByRole('button', { name: '开始导入' })).toBeDisabled()
  })
})
