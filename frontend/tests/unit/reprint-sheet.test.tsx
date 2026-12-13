import { describe, expect, it, vi } from 'vitest'
import { screen, within, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { renderAsAdministrator } from '../helpers/authenticated-component-fixture'
import { server } from '../msw/server'
import { readReprintSheet } from '@/features/reviews/reprintSheet'
import { ReprintReview } from '@/features/reviews/ReprintReview'
import type { ReviewContextDto, SourceComparisonDto } from '@/lib/api'

const job = '107ca3b8-d883-45a3-bfdc-5acbb5982cfe'
const candidate = '4478ea11-ec9b-4fd1-af13-9c9359933f74'
const paper = '2499189b-89ac-45ee-a930-e845e8ed1112'
const scope = { job_id: job, candidate_id: candidate, paper_id: paper, version: 2, status: 'approved',
  bundle_hash: 'a'.repeat(64), content_hash: 'b'.repeat(64), review_hash: 'c'.repeat(64) }
const pair = { figure_id: 'b', kept_figure_id: 'a', reason: '同一原图', visual_evidence: '相同标注，无新增线段' }
const sheet = { ...scope, pairs: [pair], confirmed: false }
const figures = ['a', 'b', 'c'].map((id) => ({ artifact_id: 'asset-' + id, path: id, role: 'stem' as const }))
const context: ReviewContextDto = {
  candidate: {
    id: candidate, question_no: '3', question_type: 'choice', stem_text: '如图', options_json: null, figures,
    answer_text: null, solution_text: null, formulas: null, content_fingerprint: 'e'.repeat(64),
    embedding_status: null, hard_gate_failed: false, duplicate_of_question_id: null, duplicate_evidence: null,
    version: 2, status: scope.status, bundle_hash: scope.bundle_hash, content_hash: scope.content_hash,
    split_evidence: { pipeline_version: 'mineru-region-v1', part_refs: [{ part_id: 'x', page_no: 1 }, { part_id: 'y', page_no: 5 }],
      figure_refs: figures.map((f) => ({ artifact_id: f.artifact_id, figure_id: f.path, source_part_id: f.path === 'a' ? 'x' : 'y' })) },
  },
  paper: { id: paper, paper_title: '跨页试卷', standard_file_id: null, source_url: null }, relation_id: null, formal_question: null,
  source: { page_range: null, markdown_span: null, block_ids: null },
}
const comparison: SourceComparisonDto = { ...scope, input_fingerprint: null, question_key: null, region_revision: 2, bound_region_revision: 2,
  crop_pdf_path: null, crop_pdf_sha256: null, parts: [], field_refs: {}, figure_assets: [], answer_state: null, solution_state: null }

describe('历史卷单题配图核对单', () => {
  it.each([
    { job_id: paper }, { paper_id: job }, { candidate_id: paper }, { version: 1 }, { status: 'review_required' },
    { bundle_hash: '0'.repeat(64) }, { content_hash: '0'.repeat(64) }, { review_hash: 'invalid' }, { confirmed: true },
    { restore_event_id: job }, { url: '/alternate' }, { pairs: [] }, { pairs: [pair, pair] },
    { pairs: [{ ...pair, reason: ' ' }] }, { pairs: [{ ...pair, visual_evidence: '' }] },
    { pairs: [{ ...pair, kept_figure_id: 'b' }] }, { pairs: [{ ...pair, figure_id: 'unknown' }] },
    { pairs: [pair, { ...pair, figure_id: 'a', kept_figure_id: 'c' }] },
  ])('拦截过期、混合或关系非法的单据 %#', (patch) => {
    expect(() => readReprintSheet(JSON.stringify({ ...sheet, ...patch }), context, comparison)).toThrow()
  })
  it('不对已关联正式题、来源修订或候选版本变化的题目提交', () => {
    const raw = JSON.stringify(sheet)
    expect(() => readReprintSheet(raw, { ...context, relation_id: paper }, comparison)).toThrow()
    expect(() => readReprintSheet(raw, context, { ...comparison, version: 3 })).toThrow()
    expect(() => readReprintSheet(raw, context, { ...comparison, region_revision: 3 })).toThrow()
  })
  it('恢复单只传审计事件，不把预览的当前全部图对当作还原指令', () => {
    const restore = { ...scope, restore_event_id: job, confirmed: false }
    const saved = { ...context, candidate: { ...context.candidate, figures: [figures[0], { ...figures[1], duplicate_of: figures[0].artifact_id }] } }
    const result = readReprintSheet(JSON.stringify(restore), saved, comparison)
    expect(result.sheet).toEqual(restore)
    expect(result.preview).toHaveLength(1)
  })
  it('图对先加载、逐对确认后才能向当前题提交；保留恢复单入口，不自动批准', async () => {
    const user = userEvent.setup()
    const onChanged = vi.fn()
    const posted = vi.fn()
    const base = 'http://localhost:3000/api/v1/question-candidates/' + candidate
    server.use(
      http.get(base + '/source-comparison', () => HttpResponse.json(comparison)),
      http.post(base + '/reprint-repairs', async ({ request }) => {
        posted(await request.json())
        return HttpResponse.json({ event_id: job, action: 'review.reprints_applied', replayed: false, excluded: 1,
          next_scope: { ...scope, status: 'review_required', version: 3 } })
      }),
    )
    renderAsAdministrator(<ReprintReview context={context} disabled={false} onChanged={onChanged} />)
    await user.click(screen.getByText('无法选择文件？粘贴核对单'))
    fireEvent.change(screen.getByLabelText('核对单 JSON'), { target: { value: JSON.stringify({ ...sheet, confirmed: true }) } })
    await user.click(screen.getByRole('button', { name: '预览单题核对单' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('不能预先确认')
    expect(screen.getByLabelText('核对单 JSON')).toHaveValue('')
    expect(posted).not.toHaveBeenCalled()
    await user.upload(screen.getByLabelText('单题核对单文件'), new File([JSON.stringify(sheet)], 'review.json', { type: 'application/json' }))
    const dialog = within(await screen.findByRole('dialog'))
    const apply = dialog.getByRole('button', { name: '确认排除并退回待审' })
    expect(apply).toBeDisabled()
    fireEvent.load(dialog.getByRole('img', { name: /拟排除.*第 5 页/ }))
    expect(dialog.getByRole('checkbox')).toBeDisabled()
    fireEvent.load(dialog.getByRole('img', { name: /保留图.*第 1 页/ }))
    await user.click(dialog.getByRole('checkbox'))
    expect(posted).not.toHaveBeenCalled()
    await user.click(apply)
    await waitFor(() => expect(posted).toHaveBeenCalledWith({ ...sheet, confirmed: true }))
    expect(await dialog.findByRole('button', { name: /下载本次恢复单/ })).toBeEnabled()
    await user.click(dialog.getByRole('button', { name: '查看结果' }))
    expect(onChanged).toHaveBeenCalledWith(expect.stringMatching(/未自动批准/))
  })
})
