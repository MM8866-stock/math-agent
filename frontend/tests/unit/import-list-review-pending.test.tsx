// 模块职责：前端自动化测试（frontend/tests/unit/import-list-review-pending.test.tsx）。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ImportList } from '@/features/imports/ImportList'
import type { ImportCompletion, ImportJobDto } from '@/lib/api/types'


function job(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job',
    batch_id: 'batch',
    paper_id: 'paper',
    paper_title: '空间向量及其运算（易）(学生版)',
    source: 'local_upload',
    status: 'succeeded',
    stage: 'routing',
    progress: 1,
    error_code: null,
    created_at: '2026-09-27T12:41:00Z',
    started_at: '2026-09-27T12:41:00Z',
    finished_at: '2026-09-27T12:59:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: {},
    pipeline_version: 'mineru-region-v1',
    ...overrides,
  }
}

function renderList(target: ImportJobDto, completion?: ImportCompletion) {
  render(
    <ImportList
      jobs={[target]}
      completion={completion}
      expandedId={target.id}
      selectedIds={new Set()}
      detail={target}
      detailLoading={false}
      detailError={null}
      admin
      busyAction={null}
      onToggleExpanded={() => {}}
      onToggleSelected={() => {}}
      onToggleAll={() => {}}
      onAction={() => {}}
    />,
  )
}


describe('导入中心的第二次审核提示', () => {
  it('待第二次审核的任务不再显示「已完成」，并给出审核入口', () => {
    renderList(job({ stage_states: { question_review: { status: 'pending', summary: '识别完成，待题目审核' } } }))
    expect(screen.getAllByText('待第二次审核').length).toBeGreaterThan(0)
    expect(screen.queryByText(/已完成/)).toBeNull()
    expect(screen.getByText(/识别完成，待题目审核：自动处理已结束，试卷要等题目审核定稿后才进入试卷库。/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '去审核' })).toHaveAttribute('href', '/reviews?paper=paper')
  })

  it('审核定稿后的任务显示已完成，且不再显示审核提示', () => {
    renderList(job({ stage_states: { question_review: { status: 'finalized' } } }))
    expect(screen.getByText('已完成')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '去审核' })).toBeNull()
  })

  it('在任务详情标出用户选择的原卷版本，旧任务不猜测', () => {
    renderList(job({ source_edition: 'student' }))
    expect(screen.getByText(/学生版无答案/)).toBeInTheDocument()
  })

  it('旧流程不显示第二次审核提示', () => {
    renderList(job({ pipeline_version: 'legacy_markdown', stage_states: {} }))
    expect(screen.queryByRole('link', { name: '去审核' })).toBeNull()
    expect(screen.queryByText('待第二次审核')).toBeNull()
  })

  it('逐题识别结束后不再显示逐题计数', () => {
    renderList(job({
      stage: 'routing',
      stage_states: {
        extracting_questions: { status: 'succeeded', finished_count: 56, question_count: 56 },
        question_review: { status: 'pending' },
      },
    }))
    expect(screen.queryByText(/56\/56/)).toBeNull()
    expect(screen.getByText('题目审核（人工）')).toBeInTheDocument()
  })

  it('逐题识别进行中显示计数', () => {
    renderList(job({
      status: 'running',
      stage: 'extracting_questions',
      progress: 0.4,
      stage_states: { extracting_questions: { status: 'running', finished_count: 12, question_count: 56 } },
    }))
    // 行与时间线都会显示，至少出现一次即可。
    expect(screen.getAllByText(/12\/56/).length).toBeGreaterThan(0)
  })

  it('已完成列表显示入库时间列与真实入库时间，未入库显示「未入库」', () => {
    const createdAt = '2026-09-27T01:00:00Z'
    const publishedAt = '2026-09-28T03:05:00Z'
    const format = (value: string) => new Intl.DateTimeFormat('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(value))

    const { rerender } = render(
      <ImportList
        jobs={[job({ created_at: createdAt, published_at: publishedAt, stage_states: { question_review: { status: 'finalized' } } })]}
        completion="completed"
        expandedId={null}
        selectedIds={new Set()}
        detail={null}
        detailLoading={false}
        detailError={null}
        admin
        busyAction={null}
        onToggleExpanded={() => {}}
        onToggleSelected={() => {}}
        onToggleAll={() => {}}
        onAction={() => {}}
      />,
    )
    expect(screen.getByRole('columnheader', { name: '入库时间' })).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '创建时间' })).toBeNull()
    expect(screen.getByText(format(publishedAt))).toBeInTheDocument()
    expect(screen.queryByText(format(createdAt))).toBeNull()

    rerender(
      <ImportList
        jobs={[job({ created_at: createdAt, published_at: null })]}
        completion="completed"
        expandedId={null}
        selectedIds={new Set()}
        detail={null}
        detailLoading={false}
        detailError={null}
        admin
        busyAction={null}
        onToggleExpanded={() => {}}
        onToggleSelected={() => {}}
        onToggleAll={() => {}}
        onAction={() => {}}
      />,
    )
    expect(screen.getByText('未入库')).toBeInTheDocument()

    rerender(
      <ImportList
        jobs={[job({ created_at: createdAt, published_at: publishedAt })]}
        completion="other"
        expandedId={null}
        selectedIds={new Set()}
        detail={null}
        detailLoading={false}
        detailError={null}
        admin
        busyAction={null}
        onToggleExpanded={() => {}}
        onToggleSelected={() => {}}
        onToggleAll={() => {}}
        onAction={() => {}}
      />,
    )
    expect(screen.getByRole('columnheader', { name: '创建时间' })).toBeInTheDocument()
    expect(screen.getByText(format(createdAt))).toBeInTheDocument()
  })
})
