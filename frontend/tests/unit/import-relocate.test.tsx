// 模块职责：前端自动化测试（frontend/tests/unit/import-relocate.test.tsx）。
/**
 * 模块职责：验证「重新定位（mode="relocate"）」按钮可见性与重定位弹窗预览/提交流程。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ImportActions } from '@/features/imports/ImportActions'
import { ReprocessDialog } from '@/features/imports/ReprocessDialog'
import type { ImportJobDto, ReprocessConfigDto } from '@/lib/api'

const mockGetReprocessConfig = vi.fn()
const mockReprocessImport = vi.fn()
const mockGetRecognitionOptions = vi.fn()

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    getReprocessConfig: (...args: unknown[]) => mockGetReprocessConfig(...args),
    reprocessImport: (...args: unknown[]) => mockReprocessImport(...args),
    getRecognitionOptions: (...args: unknown[]) => mockGetRecognitionOptions(...args),
  }
})

function makeJob(over: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: 'job-mineru-1',
    batch_id: 'batch-1',
    paper_id: 'paper-1',
    paper_title: '指数运算与指数函数',
    source: 'local_upload',
    pipeline_version: 'mineru-region-v1',
    status: 'failed',
    stage: 'locating_questions',
    progress: 0.3,
    error_code: 'REGION_LABELS_INVALID',
    created_at: '2026-12-06T00:00:00Z',
    started_at: '2026-12-06T00:00:01Z',
    finished_at: '2026-12-06T00:01:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: { mineru: { status: 'succeeded' } },
    ...over,
  }
}

const previewFixture: ReprocessConfigDto = {
  original: {
    schema: 'execution-config-v1',
    complete: true,
    source: 'recorded',
    warnings: [],
    values: [
      { key: 'pipeline_version', label: '流程版本', value: 'mineru-region-v1', source: 'recorded' },
      { key: 'recognition_strategy', label: '识别策略', value: 'rule-assembly-ai-review-v1', source: 'recorded' },
      { key: 'review_policy', label: '审核策略', value: 'ai-exception-review-v1', source: 'recorded' },
    ],
  },
  current: {
    schema: 'execution-config-v1',
    complete: true,
    source: 'recorded',
    warnings: [],
    values: [
      { key: 'pipeline_version', label: '流程版本', value: 'mineru-region-v1', source: 'recorded' },
      { key: 'recognition_strategy', label: '识别策略', value: 'rule-assembly-ai-review-v1', source: 'recorded' },
      { key: 'review_policy', label: '审核策略', value: 'ai-exception-review-v1', source: 'recorded' },
    ],
  },
  can_inherit: true,
  inherit_reason: null,
  current_error: null,
}

describe('重新定位（relocate）入口与弹窗', () => {
  beforeEach(() => {
    mockGetReprocessConfig.mockReset()
    mockReprocessImport.mockReset()
    mockGetRecognitionOptions.mockReset()
  })

  it('仅管理员对终态且 MinerU 已成功的 mineru-region-v1 任务展示「重新定位」按钮', () => {
    const onAction = vi.fn()
    const { rerender } = render(
      <ImportActions job={makeJob()} admin busyAction={null} onAction={onAction} />,
    )
    const button = screen.getByRole('button', { name: '重新定位' })
    expect(button).toBeVisible()
    fireEvent.click(button)
    expect(onAction).toHaveBeenCalledWith('relocate')

    // 非管理员不可见
    rerender(<ImportActions job={makeJob()} admin={false} busyAction={null} onAction={onAction} />)
    expect(screen.queryByRole('button', { name: '重新定位' })).not.toBeInTheDocument()

    // MinerU 尚未成功不可见
    rerender(
      <ImportActions
        job={makeJob({ stage_states: { mineru: { status: 'failed' } } })}
        admin
        busyAction={null}
        onAction={onAction}
      />,
    )
    expect(screen.queryByRole('button', { name: '重新定位' })).not.toBeInTheDocument()

    // 非 mineru-region-v1 流程不可见
    rerender(
      <ImportActions
        job={makeJob({ pipeline_version: 'zjw-question-llm-v1' })}
        admin
        busyAction={null}
        onAction={onAction}
      />,
    )
    expect(screen.queryByRole('button', { name: '重新定位' })).not.toBeInTheDocument()

    // result_deleted 不可见
    rerender(
      <ImportActions
        job={makeJob({ status: 'result_deleted' })}
        admin
        busyAction={null}
        onAction={onAction}
      />,
    )
    expect(screen.queryByRole('button', { name: '重新定位' })).not.toBeInTheDocument()
  })

  it('ReprocessDialog 在 relocate 模式下请求 relocate 预览并显式提交 mode=relocate', async () => {
    mockGetReprocessConfig.mockResolvedValue(previewFixture)
    const childJob = makeJob({ id: 'job-child-relocate', status: 'queued' })
    mockReprocessImport.mockResolvedValue(childJob)
    const onSubmitted = vi.fn()
    const onClose = vi.fn()

    render(
      <ReprocessDialog
        jobId="job-mineru-1"
        mode="relocate"
        parentPipeline="mineru-region-v1"
        parentSource="local_upload"
        onClose={onClose}
        onSubmitted={onSubmitted}
      />,
    )

    expect(screen.getByRole('heading', { name: '重新定位？' })).toBeVisible()
    expect(screen.getByText(/复用已核验的 MinerU 版面产物/)).toBeVisible()
    expect(screen.getByText(/可能产生费用/)).toBeVisible()
    expect(screen.getByText(/按门禁自动发布/)).toBeVisible()

    await waitFor(() => {
      expect(mockGetReprocessConfig).toHaveBeenCalledWith('job-mineru-1', {
        mode: 'relocate',
        pipeline_version: undefined,
      })
    })
    const confirm = screen.getByRole('button', { name: '确认重新定位' })
    await waitFor(() => expect(confirm).toBeEnabled())
    expect(screen.getByRole('radio', { name: /使用当前配置/ })).toBeChecked()
    fireEvent.click(screen.getByRole('radio', { name: '沿用原配置' }))

    fireEvent.click(confirm)
    await waitFor(() => {
      expect(mockReprocessImport).toHaveBeenCalledWith('job-mineru-1', {
        mode: 'relocate',
        configuration_mode: 'inherit',
      })
    })
    expect(onSubmitted).toHaveBeenCalledWith(childJob)
    expect(onClose).toHaveBeenCalled()
  })

  it('ReprocessDialog 对非 mineru-region-v1 父流程禁用 relocate 提交', async () => {
    mockGetReprocessConfig.mockResolvedValue(previewFixture)
    render(
      <ReprocessDialog
        jobId="job-legacy-1"
        mode="relocate"
        parentPipeline="legacy_markdown"
        parentSource="local_upload"
        onClose={vi.fn()}
        onSubmitted={vi.fn()}
      />,
    )
    expect(screen.getByText(/仅 MinerU 整卷定位流程支持复用版面重新定位/)).toBeVisible()
    await waitFor(() => expect(mockGetReprocessConfig).toHaveBeenCalled())
    expect(screen.getByRole('button', { name: '确认重新定位' })).toBeDisabled()
  })
})
