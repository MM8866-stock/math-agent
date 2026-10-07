// 模块职责：前端业务功能模块（frontend/src/features/papers/ProcessingHistory.tsx）。
/**
 * 模块职责：试卷的处理历史列表，含删除历史结果的入口。
 */

import type { ProcessingHistoryDto } from '@/lib/api'
import { toStatusView } from '@/lib/view-models/status'


interface ProcessingHistoryProps {
  items: ProcessingHistoryDto[]
  deletingId: string | null
  canDelete: boolean
  onDelete: (item: ProcessingHistoryDto) => void
}

/** 渲染处理历史；无记录时给空状态，只有非当前结果才允许删除。 */
export function ProcessingHistory({ items, deletingId, canDelete, onDelete }: ProcessingHistoryProps) {
  if (items.length === 0) {
    return <p className="rounded-lg bg-slate-50 px-4 py-8 text-center text-sm text-slate-500">暂无处理记录</p>
  }

  return (
    <ol className="space-y-3">
      {items.map((item) => (
        <li key={item.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 p-4">
          <div>
            <p className="font-medium text-slate-900">{toStatusView(item.status).label}</p>
            <p className="mt-1 text-xs text-slate-500">
              {item.is_current_result ? '当前结果' : '历史结果'} · {Math.round(item.progress * 100)}%
            </p>
          </div>
          {!item.is_current_result && canDelete ? (
            <button
              type="button"
              disabled={deletingId !== null}
              onClick={() => onDelete(item)}
              className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
            >
              {deletingId === item.id ? '删除中' : '删除结果'}
            </button>
          ) : null}
        </li>
      ))}
    </ol>
  )
}
