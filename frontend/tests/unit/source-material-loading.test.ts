// 模块职责：前端自动化测试（frontend/tests/unit/source-material-loading.test.ts）。
//
// 直接验证完整来源材料门禁的加载契约（不经组件）：必需资源（普通来源 PDF、确认裁片、
// 去重原页、确认包配图与候选补图）必须全部下载并成功解码才允许 ok；任一类缺一项都不能把
// 「只读预览」当成「可以批准」。并发上限与 URL 归属按批准方案断言可观察行为。
//
// 实现说明：材料响应体统一用 Uint8Array 而不是 Blob —— MSW 会把 Blob 请求体序列化成
// 字符串 "[object Blob]"（13 字节），既丢 MIME 也丢大小，无法用来区分不同图片。

import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SourceComparisonDto } from '@/lib/api'
import { batchMaterialProblem } from '@/features/reviews/reviewMaterialGate'
import {
  clearSourceMaterialCache,
  sourceMaterialCacheGeneration,
} from '@/features/reviews/sourceMaterialCache'
import {
  FIGURE_IMAGE_PROBLEM,
  PAGE_IMAGE_PROBLEM,
  PART_IMAGE_PROBLEM,
  loadSourceMaterials,
  refreshSourceMaterials,
} from '@/features/reviews/sourceReview'
import { restoreImageDecode } from '../helpers/image-decode'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const BUNDLE = 'a'.repeat(64)
const CONTENT = 'b'.repeat(64)
const OTHER = 'c'.repeat(64)
const JOB = '3f1a6c2e-5b47-4c9d-9f0a-1c2d3e4f5a6b'
const PDF_URL = `${BASE}/question-candidates/candidate-1/source-materials/pdf`
const MISSING_PAGE = '有确认片段缺少对应原页，不能据此通过。'

/**
 * 每类材料响应固定一个字节数，既保留 MIME 类型，又让对象 URL 能反查回它来自哪一类
 * （Image.decode 只拿到 blob URL，拿不到原始请求地址）。
 */
const SIZE_PDF = 401
const SIZE_PART = (index: number) => 500 + index
const SIZE_PAGE = (page: number) => 600 + page
const SIZE_CANDIDATE_FIGURE = (index: number) => 700 + index
const SIZE_SOURCE_FIGURE = 800
const SIZE_CONFIRMED_FIGURE = 900

type ComparisonOverrides = Partial<SourceComparisonDto> & Record<string, unknown>

function part(overrides: Record<string, unknown> = {}) {
  return {
    part_id: 'stem-1',
    role: 'question',
    page_no: 2,
    rect: [10, 20, 400, 300],
    image_sha256: 'e'.repeat(64),
    image_path: '/api/v1/question-candidates/candidate-1/source-materials/parts/stem-1',
    page_preview_path: `/api/v1/imports/${JOB}/pages/2/preview`,
    ...overrides,
  }
}

function comparison(overrides: ComparisonOverrides = {}): SourceComparisonDto {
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
    parts: [part()],
    field_refs: { stem_markdown: ['stem-1'], answer: [], solution: [] },
    figure_assets: [],
    answer_state: 'source_absent',
    solution_state: 'not_selected',
    ...overrides,
  } as SourceComparisonDto
}

/** 组卷网来源：没有逐题 PDF 与原页，只有候选自己的逐题原图。 */
function zjwComparison(): SourceComparisonDto {
  return comparison({
    source_type: 'zjw_question',
    crop_pdf_path: null,
    crop_pdf_sha256: null,
    region_revision: null,
    bound_region_revision: null,
    parts: [part({ page_no: null, rect: null, page_preview_path: undefined })],
    answer_state: 'linked',
    solution_state: 'linked',
  })
}

const expected = { candidateId: 'candidate-1', bundleHash: BUNDLE, contentHash: CONTENT }

/** 造一段有确定字节数与 MIME 的二进制响应。 */
function bytes(size: number, type: string) {
  return new HttpResponse(new Uint8Array(size).fill(65), { headers: { 'Content-Type': type } })
}

describe('完整来源材料门禁', () => {
  const calls: string[] = []
  const created: string[] = []
  /** 对象 URL → 该材料的字节数，用来让 Image.decode 认出自己拿到的是哪一类材料。 */
  const sizeOf = new Map<string, number>()
  let comparisonData: SourceComparisonDto
  let inFlight = 0
  let maxInFlight = 0
  let decoding = 0
  let maxDecoding = 0
  let decodingSeenWhileDownloading = 0

  beforeEach(() => {
    clearSourceMaterialCache()
    calls.length = 0
    created.length = 0
    sizeOf.clear()
    inFlight = 0
    maxInFlight = 0
    decoding = 0
    maxDecoding = 0
    decodingSeenWhileDownloading = 0
    comparisonData = comparison()
    let serial = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
      const size = (blob as Blob).size
      const url = `blob:material-${size}-${serial++}`
      sizeOf.set(url, size)
      created.push(url)
      return url
    })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    // 每个材料请求都记录一次真实并发；加一点延迟，才能观察到上限而不是瞬间串完。
    const track = async (request: Request) => {
      calls.push(request.url)
      inFlight += 1
      maxInFlight = Math.max(maxInFlight, inFlight)
      await new Promise((resolve) => setTimeout(resolve, 2))
      inFlight -= 1
    }
    server.use(
      http.get(`${BASE}/question-candidates/:id/source-comparison`, ({ request }) => {
        calls.push(request.url)
        return HttpResponse.json(comparisonData)
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/pdf`, async ({ request }) => {
        await track(request)
        return bytes(SIZE_PDF, 'application/pdf')
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/parts/:partId`, async ({ request, params }) => {
        await track(request)
        const index = comparisonData.parts.findIndex((item) => item.part_id === params.partId)
        return bytes(SIZE_PART(Math.max(index, 0)), 'image/png')
      }),
      http.get(`${BASE}/imports/:jobId/pages/:page/preview`, async ({ request, params }) => {
        await track(request)
        return bytes(SIZE_PAGE(Number(params.page)), 'image/png')
      }),
      http.get(`${BASE}/question-candidates/:id/figures/:artifactId`, async ({ request }) => {
        await track(request)
        return bytes(SIZE_CANDIDATE_FIGURE(0), 'image/png')
      }),
      http.get(`${BASE}/question-candidates/:id/source-materials/figures/:figureId`, async ({ request }) => {
        await track(request)
        return bytes(SIZE_SOURCE_FIGURE, 'image/png')
      }),
      http.get(`${BASE}/imports/:jobId/question-source-bundles/:questionKey/figures/:figureId`, async ({ request }) => {
        await track(request)
        return bytes(SIZE_CONFIRMED_FIGURE, 'image/png')
      }),
    )
  })

  afterEach(() => {
    vi.restoreAllMocks()
    restoreImageDecode()
  })

  /**
   * 让当前环境的 Image.decode 可用，并在它被调用时记录解码并发。
   *
   * 参数:
   * failSize: 指定字节数的材料解码失败；缺省表示全部成功。
   *
   * 返回:
   * 无；afterEach 的 restoreImageDecode 负责还原。
   */
  function installDecode(failSize?: number) {
    Object.defineProperty(window.Image.prototype, 'decode', {
      configurable: true,
      writable: true,
      value: function decode(this: HTMLImageElement) {
        const src = this.src
        decoding += 1
        maxDecoding = Math.max(maxDecoding, decoding)
        if (inFlight > 0) decodingSeenWhileDownloading += 1
        return new Promise<void>((resolve, reject) => {
          setTimeout(() => {
            decoding -= 1
            if (failSize !== undefined && sizeOf.get(src) === failSize) reject(new Error('decode failed'))
            else resolve()
          }, 1)
        })
      },
    })
  }

  /** 跑一次完整加载，返回结果与本次创建的对象 URL（调用方负责释放）。 */
  async function load(issues: string[] = [], signal = new AbortController().signal) {
    const urls: string[] = []
    const result = await loadSourceMaterials(expected, issues, signal, urls)
    return { result, urls }
  }

  describe('必需材料全下全解码才算就绪', () => {
    it('普通来源的 PDF、裁片与去重原页全部下载并进入材料集合', async () => {
      installDecode()
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.pdfUrl).toBeTruthy()
      expect(result.bundle.partUrls['stem-1']).toBeTruthy()
      expect(result.bundle.pageUrls[2]).toBeTruthy()
      expect(calls).toContain(PDF_URL)
      expect(calls.filter((url) => url.endsWith(`/imports/${JOB}/pages/2/preview`))).toHaveLength(1)
      expect(result.bundle.issues).toEqual([])
    })

    it('多片段指向同一原页时只下载一次', async () => {
      installDecode()
      comparisonData = comparison({
        parts: [
          part(),
          part({ part_id: 'ans-1', role: 'answer', image_sha256: '1'.repeat(64) }),
        ],
      })
      const { result } = await load()
      expect(result.kind).toBe('ok')
      expect(calls.filter((url) => url.endsWith(`/imports/${JOB}/pages/2/preview`))).toHaveLength(1)
    })

    it('普通来源 PDF 缺席时不能就绪', async () => {
      installDecode()
      server.use(http.get(PDF_URL, () => new HttpResponse(null, { status: 404 })))
      const { result } = await load()
      expect(result.kind).toBe('failed')
    })

    it('原页下载失败不能就绪', async () => {
      installDecode()
      server.use(http.get(`${BASE}/imports/:jobId/pages/:page/preview`, () => new HttpResponse(null, { status: 500 })))
      const { result } = await load()
      expect(result.kind).toBe('failed')
    })

    it('原页图像解码失败计入 PAGE_IMAGE_PROBLEM', async () => {
      installDecode(SIZE_PAGE(2))
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.issues).toContain(PAGE_IMAGE_PROBLEM)
    })

    it('片段图像解码失败计入 PART_IMAGE_PROBLEM', async () => {
      installDecode(SIZE_PART(0))
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.issues).toContain(PART_IMAGE_PROBLEM)
    })

    it('候选补图解码失败计入 FIGURE_IMAGE_PROBLEM', async () => {
      installDecode(SIZE_CANDIDATE_FIGURE(0))
      comparisonData = comparison({
        figure_assets: [{ figure_id: null, source_part_id: null, artifact_id: 'artifact-1', sha256: null, path: '' }],
      })
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.issues).toContain(FIGURE_IMAGE_PROBLEM)
    })

    it('原页缺失时给出缺少原页的问题，而不是悄悄就绪', async () => {
      installDecode()
      comparisonData = comparison({ parts: [part({ page_preview_path: undefined })] })
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.issues).toContain(MISSING_PAGE)
    })

    it('环境没有 Image.decode 时既不判成功也不判失败，只留给 img onError 兜底', async () => {
      // 不安装 decode：jsdom 默认没有该方法，走既有 unsupported 语义。
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.issues).toEqual([])
    })

    it('组卷网来源不请求 PDF 与原页，也不产生缺页问题', async () => {
      installDecode()
      comparisonData = zjwComparison()
      const { result } = await load()
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.pdfUrl).toBeNull()
      expect(calls.some((url) => url.endsWith('/source-materials/pdf'))).toBe(false)
      expect(calls.some((url) => url.includes('/pages/'))).toBe(false)
      expect(result.bundle.issues).toEqual([])
    })
  })

  describe('并发上限与预览', () => {
    it('下载并发不超过 8，解码并发不超过 4，且解码不占用网络槽位', async () => {
      installDecode()
      comparisonData = comparison({
        parts: Array.from({ length: 12 }, (_, index) => part({
          part_id: `p${index}`,
          page_no: index + 2,
          image_sha256: String(index).repeat(64).slice(0, 64),
          page_preview_path: `/api/v1/imports/${JOB}/pages/${index + 2}/preview`,
        })),
      })
      const { result } = await load()
      expect(result.kind).toBe('ok')
      expect(maxInFlight).toBeLessThanOrEqual(8)
      expect(maxInFlight).toBeGreaterThan(1)
      expect(maxDecoding).toBeLessThanOrEqual(4)
      // 关键契约：图片取回后立刻进解码队列，网络槽已经释放，所以能观察到「下载中同时有解码」。
      expect(decodingSeenWhileDownloading).toBeGreaterThan(0)
    })

    it('首张片段解码成功时先给只读预览，但预览不等于就绪', async () => {
      installDecode(SIZE_PAGE(2))
      const previews: string[] = []
      const urls: string[] = []
      const result = await loadSourceMaterials(expected, [], new AbortController().signal, urls, null, false, (preview) => {
        previews.push(Object.keys(preview.partUrls)[0] ?? '')
      })
      expect(previews).toEqual(['stem-1'])
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      // 预览只说明首张裁片可显示；原页解码失败仍必须阻断批准。
      expect(result.bundle.issues).toContain(PAGE_IMAGE_PROBLEM)
    })

    it('慢 PDF 不阻塞其它材料下载与首张预览', async () => {
      installDecode()
      let releasePdf: (() => void) | undefined
      server.use(http.get(PDF_URL, async () => {
        await new Promise<void>((resolve) => { releasePdf = resolve })
        return bytes(SIZE_PDF, 'application/pdf')
      }))
      let previewed = false
      const pending = loadSourceMaterials(expected, [], new AbortController().signal, [], null, false, () => {
        previewed = true
      })
      await vi.waitFor(() => expect(calls).toContain(`${BASE}/imports/${JOB}/pages/2/preview`))
      await vi.waitFor(() => expect(previewed).toBe(true))
      releasePdf?.()
      const result = await pending
      expect(result.kind).toBe('ok')
      if (result.kind !== 'ok') return
      expect(result.bundle.pdfUrl).toBeTruthy()
    })
  })

  describe('取消、失效与 URL 归属', () => {
    it('取消后不发布结果，调用方拿到的 URL 覆盖全部已创建对象', async () => {
      installDecode()
      const controller = new AbortController()
      const urls: string[] = []
      const pending = loadSourceMaterials(expected, [], controller.signal, urls)
      controller.abort()
      await expect(pending).rejects.toBeTruthy()
      expect(created.every((url) => urls.includes(url))).toBe(true)
    })

    it('清除缓存 generation 后不把在途结果当成就绪', async () => {
      installDecode()
      let releasePdf: (() => void) | undefined
      server.use(http.get(PDF_URL, async () => {
        await new Promise<void>((resolve) => { releasePdf = resolve })
        return bytes(SIZE_PDF, 'application/pdf')
      }))
      const generation = sourceMaterialCacheGeneration()
      const pending = loadSourceMaterials(expected, [], new AbortController().signal, [])
      await vi.waitFor(() => expect(releasePdf).toBeDefined())
      clearSourceMaterialCache()
      expect(sourceMaterialCacheGeneration()).toBe(generation + 1)
      releasePdf?.()
      const result = await pending
      // 迟到的旧批次必须失败，不能回填成可批准。
      expect(result.kind).toBe('failed')
    })

    it('清除缓存不会让已经成功的结果永久失效：重新加载即可再次就绪', async () => {
      installDecode()
      const first = await load()
      expect(first.result.kind).toBe('ok')
      clearSourceMaterialCache()
      const second = await load()
      expect(second.result.kind).toBe('ok')
      if (second.result.kind !== 'ok') return
      expect(second.result.bundle.issues).toEqual([])
    })

    it('超大文件不进缓存，但本次加载仍然算成功', async () => {
      installDecode()
      let pdfHits = 0
      server.use(http.get(PDF_URL, () => {
        pdfHits += 1
        return new HttpResponse(new Uint8Array(49 * 1024 * 1024), { headers: { 'Content-Type': 'application/pdf' } })
      }))
      const first = await load()
      expect(first.result.kind).toBe('ok')
      if (first.result.kind !== 'ok') return
      expect(first.result.bundle.issues).toEqual([])
      expect(pdfHits).toBe(1)
      const second = await load()
      expect(second.result.kind).toBe('ok')
      if (second.result.kind !== 'ok') return
      // 未入缓存 → 第二次仍要下载；但不能因为没缓存就把本次已验证的材料误报未就绪。
      expect(second.result.bundle.issues).toEqual([])
      expect(pdfHits).toBe(2)
    })
  })

  describe('轻量刷新', () => {
    it('只有内容摘要变化时复用同一批对象 URL，并保留原有材料问题', async () => {
      installDecode()
      comparisonData = comparison({ parts: [part({ page_preview_path: undefined })] })
      const first = await load()
      expect(first.result.kind).toBe('ok')
      if (first.result.kind !== 'ok') return
      expect(first.result.bundle.issues).toContain(MISSING_PAGE)
      const createdAfterLoad = created.length
      const nextExpected = { ...expected, contentHash: OTHER }
      comparisonData = comparison({ content_hash: OTHER, parts: [part({ page_preview_path: undefined })] })
      const refresh = await refreshSourceMaterials(nextExpected, first.result.bundle, new AbortController().signal)
      expect(refresh.kind).toBe('ok')
      if (refresh.kind !== 'ok') return
      // 复用：不新建也不释放对象 URL，旧问题不能被洗掉。
      expect(refresh.bundle.partUrls).toBe(first.result.bundle.partUrls)
      expect(refresh.bundle.pageUrls).toBe(first.result.bundle.pageUrls)
      expect(refresh.bundle.issues).toContain(MISSING_PAGE)
      expect(created).toHaveLength(createdAfterLoad)
    })

    it('材料描述变化时要求整包重载', async () => {
      installDecode()
      const first = await load()
      expect(first.result.kind).toBe('ok')
      if (first.result.kind !== 'ok') return
      comparisonData = comparison({ content_hash: OTHER, region_revision: 9, bound_region_revision: 9 })
      const refresh = await refreshSourceMaterials({ ...expected, contentHash: OTHER }, first.result.bundle, new AbortController().signal)
      expect(refresh.kind).toBe('changed')
    })
  })

  describe('批量门禁与单题就绪一致', () => {
    const candidate = { figures: [], split_evidence: null }

    it('材料齐全时批量通过不再追加问题', async () => {
      installDecode()
      const created: string[] = []
      const problem = await batchMaterialProblem('candidate-1', { bundleHash: BUNDLE, contentHash: CONTENT }, [], new AbortController().signal, created, candidate)
      expect(problem).toBeNull()
    })

    it('原页解码失败时批量通过被同一句话拦截', async () => {
      installDecode(SIZE_PAGE(2))
      const created: string[] = []
      const problem = await batchMaterialProblem('candidate-1', { bundleHash: BUNDLE, contentHash: CONTENT }, [], new AbortController().signal, created, candidate)
      expect(problem).toBe(`有题目的确认材料没有就绪：${PAGE_IMAGE_PROBLEM} 不能批量通过，请逐题审核，不会自动提交。`)
    })

    it('批量加载在缓存失效后拒绝给出通过结论', async () => {
      installDecode()
      let releasePdf: (() => void) | undefined
      server.use(http.get(PDF_URL, async () => {
        await new Promise<void>((resolve) => { releasePdf = resolve })
        return bytes(SIZE_PDF, 'application/pdf')
      }))
      const created: string[] = []
      const pending = batchMaterialProblem('candidate-1', { bundleHash: BUNDLE, contentHash: CONTENT }, [], new AbortController().signal, created, candidate)
      await vi.waitFor(() => expect(releasePdf).toBeDefined())
      clearSourceMaterialCache()
      releasePdf?.()
      const problem = await pending
      // 只能给出「没有就绪」的结论，不能因为旧批次迟到而放行。
      expect(problem).not.toBeNull()
      expect(problem).toContain('不能批量通过，请逐题审核，不会自动提交。')
    })
  })
})
