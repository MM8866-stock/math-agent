// 模块职责：前端自动化测试（frontend/tests/unit/region-v2-api.test.ts）。

import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it } from 'vitest'

import { api, confirmImportRegions, getImportBundleFigure, getImportBundleImage, getImportBundlePdf, reopenImportRegions } from '@/lib/api'
import { server } from '../msw/server'
import { BUNDLE_HASH, EVIDENCE_HASH, WARNING_TOKEN, regionV2Detail } from '../fixtures/region-review-v2'

const BASE = 'http://localhost:3000/api/v1'
afterEach(() => { delete api.defaults.headers.common.Authorization })

describe('第一次审核的真实 API payload', () => {
  it('v2 确认携带修订、显式原页核对、具体警告理由与服务端 hash；旧请求不增加字段', async () => {
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/v2-job/regions/confirm`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json({ confirmed: true, dispatched: true, revision: 1 })
    }))
    await confirmImportRegions('v2-job', 1, [WARNING_TOKEN], {
      evidence_hash: EVIDENCE_HASH, page_reviewed: [1, 2],
      accepted_warning_reasons: { [WARNING_TOKEN]: '该块靠近页边但文字与图形均完整' }, bundle_hashes: { q1: BUNDLE_HASH },
    })
    await confirmImportRegions('v2-job', 1, ['q1:low_confidence'])
    expect(payloads).toEqual([
      { expected_revision: 1, accepted_warnings: [WARNING_TOKEN], evidence_hash: EVIDENCE_HASH, page_reviewed: [1, 2], accepted_warning_reasons: { [WARNING_TOKEN]: '该块靠近页边但文字与图形均完整' }, bundle_hashes: { q1: BUNDLE_HASH } },
      { expected_revision: 1, accepted_warnings: ['q1:low_confidence'] },
    ])
  })

  it('重开只提交 expected_revision，不提交识别或 MinerU 重跑字段', async () => {
    const payloads: unknown[] = []
    server.use(http.post(`${BASE}/imports/v2-job/regions/reopen`, async ({ request }) => {
      payloads.push(await request.json())
      return HttpResponse.json(regionV2Detail({ revision: 2 }))
    }))
    const next = await reopenImportRegions('v2-job', 1)
    expect(payloads).toEqual([{ expected_revision: 1 }])
    expect(next.revision).toBe(2)
    expect(next.confirmed_revision).toBeNull()
  })

  it('PDF、片段图与配图使用已认证 blob 请求和给定 hash，不猜摘要或 figure_id', async () => {
    api.defaults.headers.common.Authorization = 'Bearer unit-test'
    const requests: string[] = []
    server.use(http.get(`${BASE}/imports/v2-job/bundles/q1/*`, ({ request }) => {
      expect(request.headers.get('authorization')).toBe('Bearer unit-test')
      requests.push(new URL(request.url).pathname + new URL(request.url).search)
      return new HttpResponse('asset', { headers: { 'content-type': 'application/octet-stream' } })
    }))
    const controller = new AbortController()
    const blobs = await Promise.all([
      getImportBundlePdf('v2-job', 'q1', BUNDLE_HASH, 1, controller.signal),
      getImportBundleImage('v2-job', 'q1', 'part-1', BUNDLE_HASH, 1, controller.signal),
      getImportBundleFigure('v2-job', 'q1', 'figure-from-server', BUNDLE_HASH, undefined, controller.signal),
    ])
    expect(blobs.every((blob) => blob instanceof Blob)).toBe(true)
    expect(requests).toEqual(expect.arrayContaining([
      `/api/v1/imports/v2-job/bundles/q1/pdf?bundle_hash=${BUNDLE_HASH}&revision=1`,
      `/api/v1/imports/v2-job/bundles/q1/images/part-1?bundle_hash=${BUNDLE_HASH}&revision=1`,
      `/api/v1/imports/v2-job/bundles/q1/figures/figure-from-server?bundle_hash=${BUNDLE_HASH}`,
    ]))
  })
})
