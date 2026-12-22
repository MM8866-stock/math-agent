// 模块职责：前端业务功能模块（frontend/src/features/imports/ImportActions.tsx）。
/**
 * 模块职责：导入任务的可用操作按钮组，按任务状态与角色决定按钮集合。
 */

import type { ImportJobDto } from '@/lib/api'
import { isBatchRetryQueued } from '@/lib/view-models/imports'


/** 导入任务可执行的动作标识。 */
export type ImportAction = 'cancel' | 'retry' | 'retry-ai-review' | 'recover-crop' | 'reparse' | 'relocate' | 'resplit' | 'delete-result' | 'delete-import'

interface ImportActionsProps {
  job: ImportJobDto
  admin: boolean
  busyAction: ImportAction | null
  disabled?: boolean
  onAction: (action: ImportAction) => void
}

/** 判断单个导入任务是否具备可执行的重试入口（含普通任务与清单当前失败条目）。 */
export function canRetryImportJob(
  job: Pick<ImportJobDto, 'status' | 'retry_action' | 'retry_target' | 'batch_retry_queued'>,
): boolean {
  if (isBatchRetryQueued(job)) return false
  const retryAction = job.retry_action ?? (job.status === 'failed' ? 'job' : 'none')
  return retryAction === 'job' || (retryAction === 'batch_item' && Boolean(job.retry_target?.item_id))
}

/** 渲染导入任务的操作按钮：按任务状态与管理员身份过滤，并显示忙碌态文案。 */
export function ImportActions({
  job,
  admin,
  busyAction,
  disabled = false,
  onAction,
}: ImportActionsProps) {
  const batchRetryQueued = isBatchRetryQueued(job)
  const running = job.status === 'queued' || job.status === 'running' || job.status === 'awaiting_region_review'
  const terminal = !batchRetryQueued && (job.status === 'succeeded' || job.status === 'failed' || job.status === 'cancelled' || job.status === 'skipped_duplicate' || job.status === 'result_deleted')
  // 按状态组装可用按钮：运行中只给取消，失败给重试，管理员对终态任务才能重解析/切题/删除。
  const buttons: Array<{ action: ImportAction; label: string; danger?: boolean }> = []
  if (running) buttons.push({ action: 'cancel', label: '取消任务', danger: true })
  if (canRetryImportJob(job)) {
    buttons.push({ action: 'retry', label: '重试失败阶段' })
  }
  if (job.crop_recovery?.available && job.crop_recovery.expected_source_sha256) {
    buttons.push({ action: 'recover-crop', label: '人工接管裁剪（不调用模型）' })
  }
  const aiReviewStageFailed = job.stage_states?.ai_review?.status === 'failed'
  if (terminal && !aiReviewStageFailed && job.status !== 'cancelled' && job.status !== 'result_deleted' && (job.ai_review_retryable_count ?? 0) > 0) {
    buttons.push({ action: 'retry-ai-review', label: '重新审核失败题' })
  }
  if (admin && terminal) {
    buttons.push({ action: 'reparse', label: '重新解析' })
    const mineruState = job.stage_states?.mineru as { status?: string } | undefined
    if (
      job.pipeline_version === 'mineru-region-v1'
      && mineruState?.status === 'succeeded'
      && job.status !== 'result_deleted'
    ) {
      buttons.push({ action: 'relocate', label: '重新定位' })
    }
    buttons.push({ action: 'resplit', label: '重新切题' })
    if (job.status === 'succeeded') {
      buttons.push({ action: 'delete-result', label: '删除历史结果', danger: true })
    }
    buttons.push({ action: 'delete-import', label: '删除导入', danger: true })
  }

  return (
    <div className="flex flex-wrap gap-2">
      {buttons.map((button) => (
        <button
          key={button.action}
          type="button"
          disabled={disabled || busyAction !== null}
          onClick={() => onAction(button.action)}
          className={`rounded-lg border px-3 py-2 text-sm font-medium transition-[background-color,border-color,color,transform] duration-150 ease-out active:translate-y-px focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-950 disabled:cursor-not-allowed disabled:opacity-50 motion-reduce:transition-none ${
            button.danger
              ? 'border-red-200 text-red-700 hover:bg-red-50'
              : 'border-slate-300 text-slate-700 hover:bg-slate-50'
          }`}
        >
          {busyAction === button.action ? busyLabel(button.action) : button.label}
        </button>
      ))}
    </div>
  )
}

function busyLabel(action: ImportAction) {
  if (action === 'cancel') return '取消中'
  if (action === 'delete-import' || action === 'delete-result') return '删除中'
  return '提交中'
}
