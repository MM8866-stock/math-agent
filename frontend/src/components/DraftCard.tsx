'use client'

import React from 'react'
import type { DraftSummary } from '@/lib/api'
import LatexRenderer from '@/components/LatexRenderer'
import {
  getContentStatusTone,
  getMetadataStatusTone,
  getStatusLabel,
} from '@/lib/status-labels'

interface DraftCardProps {
  draft: DraftSummary
  isSelected: boolean
  isChecked: boolean
  onSelect: (draftId: string) => void
  onToggleCheck: (draftId: string) => void
}

/**
 * 渲染审核列表中的题目草稿卡片。
 *
 * 参数:
 * draft: 草稿摘要。
 * isSelected: 是否为当前详情面板选中的草稿。
 * isChecked: 是否被批量操作勾选。
 * onSelect: 选中草稿回调。
 * onToggleCheck: 切换批量勾选回调。
 *
 * 返回:
 * 展示题号、置信度、状态、题干和分类摘要的卡片。
 */
export default function DraftCard({
  draft,
  isSelected,
  isChecked,
  onSelect,
  onToggleCheck,
}: DraftCardProps) {
  const confidence = draft.confidence ?? 1
  const confPercent = ((draft.confidence ?? 0) * 100).toFixed(0)

  // 置信度颜色用于审核优先级提示：红色优先看，绿色可快速扫过。
  const badgeClass =
    confidence >= 0.85
      ? 'bg-green-100 text-green-800'
      : confidence >= 0.65
        ? 'bg-yellow-100 text-yellow-800'
        : 'bg-red-100 text-red-800'

  return (
    <div
      data-testid={`draft-card-${draft.draft_id}`}
      onClick={() => onSelect(draft.draft_id)}
      className={`p-3 rounded-xl cursor-pointer transition-all duration-200 ease-in-out border ${
        isSelected
          ? 'border-[var(--color-gemini-blue)] bg-blue-50/60 shadow-sm ring-1 ring-[var(--color-gemini-blue)]'
          : 'border-slate-100 bg-white shadow-sm hover:shadow-md hover:border-slate-200 hover:-translate-y-0.5'
      }`}
    >
      <div className="flex items-center gap-2 overflow-hidden">
        <input
          type="checkbox"
          data-testid="draft-checkbox"
          checked={isChecked}
          onChange={() => onToggleCheck(draft.draft_id)}
          onClick={(e) => e.stopPropagation()}
        />
        <span className="shrink-0 font-medium text-sm">#{draft.question_no || '?'}</span>
        <span
          data-testid="confidence-badge"
          className={`shrink-0 text-xs px-1.5 py-0.5 rounded ${badgeClass}`}
        >
          {confPercent}%
        </span>
        <span className="shrink-0 text-xs text-gray-500">
          {getStatusLabel('questionType', draft.question_type || 'unknown')}
        </span>
        <span className={`shrink-0 rounded px-1.5 py-0.5 text-xs ${getContentStatusTone(draft.content_status)}`}>
          内容 {getStatusLabel('content', draft.content_status)}
        </span>
        <span className={`shrink-0 rounded px-1.5 py-0.5 text-xs ${getMetadataStatusTone(draft.metadata_status || draft.classification_status)}`}>
          {/* 元数据状态优先看人工确认状态；老数据缺 metadata_status 时兼容分类状态。 */}
          元数据 {getStatusLabel('metadata', draft.metadata_status || draft.classification_status)}
        </span>
        <span
          data-testid="review-status"
          className="shrink-0 text-xs text-gray-400 ml-auto"
        >
          {getStatusLabel('review', draft.review_status)}
        </span>
      </div>
      <div className="mt-2 line-clamp-2 text-sm leading-6 text-gray-700">
        <LatexRenderer text={draft.stem_text || '(无题干)'} fileId={draft.file_id} />
      </div>
      <p className="mt-1 text-xs text-gray-500">
        {/* 卡片底部给审核员一个快速判断：主知识点、难度标签和难度分是否已经补齐。 */}
        {draft.knowledge_points?.[0]?.name || '未分类'} · {draft.difficulty_label || '-'}
        {draft.difficulty_score != null ? ` · ${draft.difficulty_score}分` : ''}
      </p>
    </div>
  )
}
