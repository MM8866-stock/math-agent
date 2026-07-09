import { AlertTriangle, ChevronDown, ChevronRight, ExternalLink } from 'lucide-react'
import { useState } from 'react'

import type { ZjwFailedQuestionInfo } from '@/lib/api'

const ZJW_DRAFT_FAILURE_MESSAGES: Record<string, string> = {
  ZJW_DRAFT_EMPTY_SLICE: '切题内容为空，题目可能定位到了空白或图片区域',
  ZJW_DRAFT_INVALID_SPAN: '题目定位信息异常（缺失或坐标越界）',
  ZJW_DRAFT_BUILD_FAILED: '生成草稿失败',
  ZJW_DRAFT_FAILED: '生成草稿失败',
}

export function getZjwDraftFailureMessage(errorCode?: string | null) {
  if (!errorCode) return '生成草稿失败'
  return ZJW_DRAFT_FAILURE_MESSAGES[errorCode] || '生成草稿失败'
}

function questionLabel(question: ZjwFailedQuestionInfo) {
  const label = question.question_no || question.source_order
  return label ? `第 ${label} 题` : '未编号题'
}

/**
 * 渲染当前组卷网来源试卷的失败题横幅。
 *
 * 参数:
 * failedQuestions: 后端卷详情返回的失败题清单。
 * questionCount: 当前卷切中题数。
 * draftCount: 成功生成草稿数。
 *
 * 返回:
 * 无失败题时返回 null；有失败题时展示可收起的明细表。
 */
export function ZjwFailedQuestionsBanner({
  failedQuestions,
  questionCount,
  draftCount,
}: {
  failedQuestions: ZjwFailedQuestionInfo[]
  questionCount?: number | null
  draftCount?: number | null
}) {
  const [collapsed, setCollapsed] = useState(false)
  const failedCount = failedQuestions.length

  if (failedCount === 0) return null

  return (
    <section
      data-testid="zjw-failed-questions-banner"
      className="overflow-hidden rounded-lg border border-amber-200 bg-amber-50 text-sm text-slate-800"
    >
      <button
        type="button"
        onClick={() => setCollapsed((value) => !value)}
        className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left"
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700" />
          <span className="font-medium text-amber-900">本卷有 {failedCount} 道题未能生成草稿</span>
          {questionCount != null && draftCount != null && (
            <span className="text-xs text-slate-600">
              共切中 {questionCount} 道，成功 {draftCount} 道
            </span>
          )}
        </span>
        <span className="inline-flex shrink-0 items-center gap-1 rounded bg-white/70 px-2 py-1 text-xs text-amber-800 ring-1 ring-amber-200">
          {collapsed ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          {collapsed ? '展开' : '收起'}
        </span>
      </button>

      {!collapsed && (
        <div className="border-t border-amber-200 bg-white/60">
          <div className="grid grid-cols-[88px_1fr_96px] gap-3 border-b border-amber-100 px-4 py-2 text-xs font-medium text-slate-500">
            <span>题号</span>
            <span>失败原因</span>
            <span className="text-right">操作</span>
          </div>
          <div className="divide-y divide-amber-100">
            {failedQuestions.map((question) => (
              <div
                key={question.source_question_id}
                className="grid grid-cols-[88px_1fr_96px] gap-3 px-4 py-3"
              >
                <span className="font-medium text-slate-900">{questionLabel(question)}</span>
                <div className="min-w-0">
                  <p>{getZjwDraftFailureMessage(question.error_code)}</p>
                  {question.error_message && (
                    <details className="mt-1 text-xs text-slate-500">
                      <summary className="cursor-pointer select-none">原始信息</summary>
                      <code className="mt-1 block break-words rounded bg-slate-100 px-2 py-1">
                        {question.error_message}
                      </code>
                    </details>
                  )}
                </div>
                <div className="text-right">
                  {question.source_url ? (
                    <a
                      href={question.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded bg-white px-2 py-1 text-xs text-blue-700 ring-1 ring-blue-200 hover:bg-blue-50"
                    >
                      查看来源
                      <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                  ) : (
                    <button
                      type="button"
                      disabled
                      title="该题暂无可跳转的来源链接"
                      className="inline-flex cursor-not-allowed items-center gap-1 rounded bg-slate-100 px-2 py-1 text-xs text-slate-400 ring-1 ring-slate-200"
                    >
                      查看来源
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  )
}
