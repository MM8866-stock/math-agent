// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportList.tsx）。
/**
 * 模块职责：导入任务列表，含批量勾选、展开详情与行内操作。
 */

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useRef, useState } from 'react'

import { TaskUsageDrawer } from '@/features/settings/TaskUsageDrawer'

import type { ImportCompletion, ImportJobDto } from '@/lib/api'
import { importStatusView, isAiExceptionReview, isBatchRetryQueued, RULE_ASSEMBLY_STRATEGY, questionReviewLabel, questionReviewPending, retainedRetryProgressLabel, stageFailureMessage, toImportView } from '@/lib/view-models/imports'
import type { StatusTone } from '@/lib/view-models/status'
import { canRetryImportJob, ImportActions, type ImportAction } from './ImportActions'
import { ImportPipelineStepper } from './ImportPipelineStepper'
import { JobTimeline } from './JobTimeline'
import { ImportExecutionConfig } from './ExecutionConfig'


interface ImportListProps {
  jobs: ImportJobDto[]
  completion?: ImportCompletion
  expandedId: string | null
  selectedIds: ReadonlySet<string>
  detail: ImportJobDto | null
  detailLoading: boolean
  detailError: string | null
  admin: boolean
  busyAction: ImportAction | null
  disabled?: boolean
  onToggleExpanded: (jobId: string) => void
  onToggleSelected: (jobId: string) => void
  onToggleAll: () => void
  onAction: (action: ImportAction, jobId: string) => void
}

/** 渲染导入任务表格：批量选择、展开详情与按行的操作按钮。 */
export function ImportList({
  jobs,
  completion = 'other',
  expandedId,
  selectedIds,
  detail,
  detailLoading,
  detailError,
  admin,
  busyAction,
  disabled = false,
  onToggleExpanded,
  onToggleSelected,
  onToggleAll,
  onAction,
}: ImportListProps) {
  const selectAllRef = useRef<HTMLInputElement>(null)
  const [usageTask, setUsageTask] = useState<{ id: string; title: string } | null>(null)
  const usageTrigger = useRef<HTMLElement | null>(null)
  const openUsage = (job: ImportJobDto, trigger: HTMLElement) => {
    usageTrigger.current = trigger
    setUsageTask({ id: job.id, title: job.paper_title })
  }
  const closeUsage = useCallback(() => {
    setUsageTask(null)
    if (usageTrigger.current?.isConnected) usageTrigger.current.focus()
  }, [])
  const allSelected = jobs.length > 0 && jobs.every((job) => selectedIds.has(job.id))
  const partiallySelected = !allSelected && jobs.some((job) => selectedIds.has(job.id))

  // 全选复选框用 indeterminate 表达「部分选中」，只能通过 ref 设置。
  useEffect(() => {
    if (selectAllRef.current) selectAllRef.current.indeterminate = partiallySelected
  }, [partiallySelected])

  return (
    <>
    <section aria-label="导入任务列表" className="card-elevated overflow-x-auto rounded-xl border border-slate-200/80 bg-white">
      <table className="min-w-[760px] w-full border-collapse text-left text-sm">
        <thead className="border-b border-slate-200/80 bg-slate-50/70 text-xs font-semibold text-slate-500">
          <tr>
            <th scope="col" className="w-12 px-4 py-3.5">
              <input
                ref={selectAllRef}
                type="checkbox"
                aria-label={allSelected ? '取消选择当前页试卷' : '选择当前页全部试卷'}
                checked={allSelected}
                disabled={disabled || jobs.length === 0}
                onChange={onToggleAll}
                className="size-4 rounded border-slate-300 text-indigo-600 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed"
              />
            </th>
            <th scope="col" className="min-w-64 px-4 py-3.5">试卷标题</th>
            <th scope="col" className="whitespace-nowrap px-4 py-3.5">来源</th>
            <th scope="col" className="whitespace-nowrap px-4 py-3.5">状态</th>
            <th scope="col" className="whitespace-nowrap px-4 py-3.5">当前阶段</th>
            <th scope="col" className="whitespace-nowrap px-4 py-3.5">进度</th>
            <th scope="col" className="hidden whitespace-nowrap px-4 py-3.5 md:table-cell">{completion === 'completed' ? '入库时间' : '创建时间'}</th>
            <th scope="col" className="whitespace-nowrap px-4 py-3.5 text-right">下一步</th>
          </tr>
        </thead>
        <tbody>
          {jobs.length === 0 ? (
            <tr>
              <td colSpan={8} className="px-4 py-10 text-center text-sm text-slate-500">
                <p role="status">本页暂无记录</p>
              </td>
            </tr>
          ) : jobs.map((job) => {
            const expanded = expandedId === job.id
            const detailId = `import-detail-${job.id}`
            const rowDetail = detail?.id === job.id ? detail : null
            // 详情刷新后优先以更新后的 detail 渲染当前行，避免表格行与展开详情出现状态割裂。
            const rowJob = rowDetail ?? job
            const view = toImportView(rowJob)
            // 新版双门禁自动跑完是 succeeded，但试卷要等人审，状态列不能只写「已完成」。
            const status = importStatusView(rowJob)

            return (
              <ImportRow
                key={rowJob.id}
                job={rowJob}
                title={view.title}
                sourceLabel={view.sourceLabel}
                stageLabel={view.stageLabel}
                progressLabel={view.progressLabel}
                stageDetail={view.stageDetail}
                statusLabel={status.label}
                statusTone={status.tone}
                timeLabel={completion === 'completed' ? formatPublishedAt(rowJob) : formatDateTime(rowJob.created_at)}
                selected={selectedIds.has(job.id)}
                expanded={expanded}
                detailId={detailId}
                detail={rowDetail}
                detailLoading={detailLoading}
                detailError={detailError}
                admin={admin}
                busyAction={busyAction}
                disabled={disabled}
                onToggleExpanded={onToggleExpanded}
                onToggleSelected={onToggleSelected}
                onAction={onAction}
                onViewUsage={openUsage}
              />
            )
          })}
        </tbody>
      </table>
    </section>
    {admin && usageTask ? <TaskUsageDrawer key={usageTask.id} taskId={usageTask.id} taskTitle={usageTask.title} onClose={closeUsage} /> : null}
    </>
  )
}

interface ImportRowProps {
  job: ImportJobDto
  title: string
  sourceLabel: string
  statusLabel: string
  statusTone: StatusTone
  stageLabel: string
  progressLabel: string
  stageDetail: string
  timeLabel: string
  selected: boolean
  expanded: boolean
  detailId: string
  detail: ImportJobDto | null
  detailLoading: boolean
  detailError: string | null
  admin: boolean
  busyAction: ImportAction | null
  disabled: boolean
  onViewUsage: (job: ImportJobDto, trigger: HTMLElement) => void
  onToggleExpanded: (jobId: string) => void
  onToggleSelected: (jobId: string) => void
  onAction: (action: ImportAction, jobId: string) => void
}

function ImportRow({
  job,
  title,
  sourceLabel,
  statusLabel,
  statusTone,
  stageLabel,
  progressLabel,
  stageDetail,
  timeLabel,
  selected,
  expanded,
  detailId,
  detail,
  detailLoading,
  detailError,
  admin,
  busyAction,
  disabled,
  onToggleExpanded,
  onToggleSelected,
  onAction,
  onViewUsage,
}: ImportRowProps) {
  const toggleExpanded = () => {
    if (!disabled) onToggleExpanded(job.id)
  }
  const detailRetryQueued = Boolean(detail && isBatchRetryQueued(detail))
  const detailRetainedProgress = detail && detailRetryQueued ? retainedRetryProgressLabel(detail) : null

  return (
    <>
      <tr
        onClick={toggleExpanded}
        className={`border-b border-slate-100 align-top transition-colors duration-150 ease-out motion-reduce:transition-none ${
          expanded ? 'bg-indigo-50/30 shadow-[inset_3px_0_0_0_rgb(99_102_241)]' : 'hover:bg-slate-50/80'
        } ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
      >
        <td className="px-4 py-4">
          <input
            type="checkbox"
            aria-label={`选择试卷 ${title}`}
            checked={selected}
            disabled={disabled}
            onClick={(event) => event.stopPropagation()}
            onKeyDown={(event) => event.stopPropagation()}
            onChange={() => onToggleSelected(job.id)}
            className="size-4 rounded border-slate-300 text-slate-950 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950 disabled:cursor-not-allowed"
          />
        </td>
        <td className="min-w-64 px-4 py-4">
          <button
            type="button"
            disabled={disabled}
            aria-label={expanded ? `收起试卷 ${title} 的任务详情` : `展开试卷 ${title} 的任务详情`}
            aria-expanded={expanded}
            aria-controls={detailId}
            onClick={(event) => {
              event.stopPropagation()
              toggleExpanded()
            }}
            onKeyDown={(event) => event.stopPropagation()}
            className="block w-full break-words text-left font-medium text-slate-950 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950 disabled:cursor-not-allowed"
          >
            {title}
          </button>
          {admin ? (
            <button
              type="button"
              disabled={disabled}
              aria-label={`查看 ${title} 的消耗明细`}
              onClick={(event) => { event.stopPropagation(); onViewUsage(job, event.currentTarget) }}
              onKeyDown={(event) => event.stopPropagation()}
              className="mt-1 inline-flex rounded text-xs font-medium text-indigo-700 underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:opacity-50"
            >
              消耗明细
            </button>
          ) : null}
          {job.recognition_evaluation ? (
            <span className="mt-1.5 inline-flex rounded-md bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-600">仅识别评估</span>
          ) : null}
        </td>
        <td className="whitespace-nowrap px-4 py-4 text-slate-600">{sourceLabel}</td>
        <td className="whitespace-nowrap px-4 py-4">
          <span className={`inline-flex rounded-full px-2.5 py-1 text-xs font-medium ${statusToneClass(statusTone)}`}>
            {statusLabel}
          </span>
        </td>
        <td className="whitespace-nowrap px-4 py-4 text-slate-600">{stageLabel}{stageDetail ? ` · ${stageDetail}` : ''}</td>
        <td className="whitespace-nowrap px-4 py-4 text-slate-600">{progressLabel}</td>
        <td className="hidden whitespace-nowrap px-4 py-4 text-slate-500 md:table-cell">{timeLabel}</td>
        <td className="whitespace-nowrap px-4 py-4 text-right" onClick={(event) => event.stopPropagation()}>
          <RowQuickAction
            job={job}
            expanded={expanded}
            disabled={disabled}
            onToggleExpanded={toggleExpanded}
            onRetry={() => onAction('retry', job.id)}
          />
        </td>
      </tr>
      {expanded ? (
        <tr className="border-b border-slate-200 bg-white">
          <td colSpan={8} className="p-4 sm:p-5">
            {detail ? (
              <section id={detailId} aria-label="任务详情" className="space-y-5 rounded-xl border border-slate-200 bg-white p-4 sm:p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-xs font-medium text-slate-500">任务详情</p>
                    <h2 className="mt-1 break-words text-xl font-semibold text-slate-950">{detail.paper_title}</h2>
                    <p className="mt-1 text-sm text-slate-500">
                      {importStatusView(detail).label} · {toImportView(detail).progressLabel}
                      {detail.recognition_evaluation ? ' · 双路识别评估' : detail.recognition_mode === 'vision_llm' ? ' · 视觉 LLM' : detail.recognition_mode === 'mineru_llm' ? ' · MinerU + LLM' : detail.recognition_mode === 'mineru' ? ' · MinerU 规则组装' : ''}
                      {detail.source_edition === 'student' ? ' · 学生版无答案' : detail.source_edition === 'annotated' ? ' · 解析版有答案' : ''}
                      {!detail.recognition_evaluation && (isAiExceptionReview(detail) ? detail.recognition_strategy === RULE_ASSEMBLY_STRATEGY ? ' · 规则字段组装＋AI 图文审核' : ' · 主识别＋AI 异常审核' : detail.review_mode === 'automatic' ? ' · 规则自动审核' : detail.review_mode === 'manual' ? ' · 人工审核' : '')}
                    </p>
                    {!detail.workflow && isAiExceptionReview(detail) && detail.recognition_strategy === RULE_ASSEMBLY_STRATEGY ? <p className="mt-2 text-sm text-slate-600">MinerU 整卷提取 → 定位裁剪 → 规则字段组装 → AI 仅图文核对；不解题、不判断数学正确性、不生成答案或解析，原图没有时可正常留空。</p> : null}
                    {detail.recognition_evaluation ? (
                      <p className="mt-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-700">
                        仅用于识别对比，不生成候选题或正式试卷。进度表示已处理题数，不代表两路全部成功。
                        <Link href={`/imports/recognition-comparison?job=${detail.id}`} className="ml-1 font-medium text-indigo-700 underline">
                          查看识别对比
                        </Link>
                      </p>
                    ) : null}
                    {detail.status === 'awaiting_region_review' || (detail.pipeline_version === 'mineru-region-v1' && (detail.status === 'succeeded' || ['awaiting_region_review', 'extracting_questions', 'embedding', 'deduplicating', 'routing'].includes(detail.stage ?? ''))) ? (
                      <Link
                        href={`/imports/crop-review?job=${detail.id}`}
                        className={
                          detail.status === 'awaiting_region_review'
                            ? 'mt-2.5 inline-flex items-center rounded-lg bg-indigo-600 px-3.5 py-1.5 text-sm font-medium text-white shadow-xs transition-colors hover:bg-indigo-700'
                            : 'mt-2 inline-flex text-sm font-medium text-blue-700 underline'
                        }
                      >
                        {detail.workflow?.phase === 'manual_content_required' || detail.workflow?.phase === 'question_review' ? '查看已确认裁片 / 重开' : detail.status === 'awaiting_region_review' ? '打开裁剪校对' : '查看裁剪清单 / 重开'}
                      </Link>
                    ) : null}
                    {questionReviewPending(detail) ? (
                      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-sm text-amber-900">
                        <p className="min-w-0 flex-1">
                          {questionReviewLabel(detail)}：{detail.workflow?.phase === 'manual_content_required' ? '确认裁片不代表文字已识别；请对照原图补录正文与题型，再逐题人工审核。不会自动调用模型或批准。' : detail.workflow?.phase === 'question_review' ? '人工补录不等于审核通过；仍须逐题审核及整卷定稿。' : isAiExceptionReview(detail) ? '正常题目已自动通过，仅疑问待人工处理；试卷仍须审核定稿后进入试卷库。' : '自动处理已结束，试卷要等题目审核定稿后才进入试卷库。'}
                        </p>
                        <Link
                          href={`/reviews?paper=${detail.paper_id}`}
                          className="shrink-0 rounded-lg bg-amber-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-amber-800"
                        >
                          {detail.workflow?.phase === 'manual_content_required' ? '打开待补录题目' : '去审核'}
                        </Link>
                      </div>
                    ) : null}
                  </div>
                  <ImportActions
                    job={detail}
                    admin={admin}
                    busyAction={busyAction}
                    disabled={disabled}
                    onAction={(action) => onAction(action, detail.id)}
                  />
                </div>
                <ImportPipelineStepper job={detail} />
                <div className="space-y-2">
                  <h3 className="text-xs font-semibold text-slate-500">各阶段明细</h3>
                  <JobTimeline job={detail} />
                </div>
                <ImportExecutionConfig key={detail.id} jobId={detail.id} />
                {detailRetryQueued ? (
                  <div className="rounded-lg border border-blue-200 bg-blue-50 p-4 text-sm text-blue-800">
                    已重新加入批次重试队列，正等待批次依次启动，将在启动后从原失败阶段继续处理。
                    {detailRetainedProgress ? `（${detailRetainedProgress}，轮到名额后仅补做剩余题目）` : ''}
                  </div>
                ) : detail.error_code ? (
                  <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
                    {stageFailureMessage(detail) || '当前阶段处理失败，请查看审计记录或重试失败阶段。'}
                  </div>
                ) : null}
              </section>
            ) : (
              <section
                id={detailId}
                aria-live="polite"
                className={`flex min-h-40 items-center justify-center rounded-xl border p-5 text-sm ${
                  detailError
                    ? 'border-red-200 bg-red-50 text-red-700'
                    : 'border-dashed border-slate-300 bg-white text-slate-500'
                }`}
              >
                {detailLoading ? '正在加载任务详情' : detailError ? `任务详情加载失败：${detailError}` : '暂无任务详情'}
              </section>
            )}
          </td>
        </tr>
      ) : null}
    </>
  )
}

function RowQuickAction({
  job,
  expanded,
  disabled,
  onToggleExpanded,
  onRetry,
}: {
  job: ImportJobDto
  expanded: boolean
  disabled: boolean
  onToggleExpanded: () => void
  onRetry: () => void
}) {
  if (job.status === 'awaiting_region_review') {
    return (
      <Link
        href={`/imports/crop-review?job=${job.id}`}
        onKeyDown={(event) => event.stopPropagation()}
        className="inline-flex items-center rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-2xs transition-colors hover:bg-indigo-700"
      >
        去裁剪
      </Link>
    )
  }
  if (questionReviewPending(job) && job.paper_id) {
    return (
      <Link
        href={`/reviews?paper=${job.paper_id}`}
        onKeyDown={(event) => event.stopPropagation()}
        className="inline-flex items-center rounded-lg bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-2xs transition-colors hover:bg-amber-700"
      >
        {job.workflow?.phase === 'manual_content_required' ? '去补录' : '审核题目'}
      </Link>
    )
  }
  if (job.recognition_evaluation) {
    return (
      <Link
        href={`/imports/recognition-comparison?job=${job.id}`}
        onKeyDown={(event) => event.stopPropagation()}
        className="inline-flex items-center rounded-lg border border-indigo-200 bg-indigo-50/70 px-2.5 py-1.5 text-xs font-medium text-indigo-700 transition-colors hover:bg-indigo-100"
      >
        看对比
      </Link>
    )
  }
  if (job.status === 'succeeded' && job.paper_id) {
    return (
      <Link
        href={`/papers/${job.paper_id}`}
        onKeyDown={(event) => event.stopPropagation()}
        className="inline-flex items-center rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50"
      >
        查看试卷
      </Link>
    )
  }
  const isFailed = job.status === 'failed' && !isBatchRetryQueued(job)
  const detailButton = (
    <button
      type="button"
      disabled={disabled}
      onClick={onToggleExpanded}
      onKeyDown={(event) => event.stopPropagation()}
      className={`inline-flex items-center rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors disabled:opacity-50 ${
        isFailed
          ? 'border-rose-200 bg-rose-50/70 text-rose-700 hover:bg-rose-100'
          : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
      }`}
    >
      {expanded ? '收起详情' : isFailed ? '排查失败' : '查看详情'}
    </button>
  )
  if (!canRetryImportJob(job)) {
    return detailButton
  }
  return (
    <div className="inline-flex items-center justify-end gap-1.5">
      <button
        type="button"
        disabled={disabled}
        onClick={onRetry}
        onKeyDown={(event) => event.stopPropagation()}
        className="inline-flex items-center rounded-lg bg-rose-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-2xs transition-colors hover:bg-rose-700 disabled:opacity-50"
      >
        重试
      </button>
      {detailButton}
    </div>
  )
}

function statusToneClass(tone: StatusTone) {
  const classes: Record<StatusTone, string> = {
    neutral: 'bg-slate-100 text-slate-700 border border-slate-200/80',
    info: 'bg-blue-50 text-blue-700 border border-blue-200/60',
    success: 'bg-emerald-50 text-emerald-700 border border-emerald-200/60',
    warning: 'bg-amber-50 text-amber-800 border border-amber-200/60',
    danger: 'bg-rose-50 text-rose-700 border border-rose-200/60',
  }
  return classes[tone]
}

function formatPublishedAt(job: ImportJobDto): string {
  if (job.published_at !== undefined) {
    return job.published_at ? formatDateTime(job.published_at) : '未入库'
  }
  if (job.recognition_evaluation || questionReviewPending(job)) return '未入库'
  return job.finished_at ? formatDateTime(job.finished_at) : '未入库'
}

function formatDateTime(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date)
}
