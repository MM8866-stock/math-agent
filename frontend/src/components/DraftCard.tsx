'use client'

import React from 'react'
import type { DraftSummary } from '@/lib/api'

interface DraftCardProps {
  draft: DraftSummary
  isSelected: boolean
  isChecked: boolean
  onSelect: (draftId: string) => void
  onToggleCheck: (draftId: string) => void
}

export default function DraftCard({
  draft,
  isSelected,
  isChecked,
  onSelect,
  onToggleCheck,
}: DraftCardProps) {
  const confidence = draft.confidence ?? 1
  const confPercent = ((draft.confidence ?? 0) * 100).toFixed(0)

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
      className={`p-3 border rounded cursor-pointer transition-colors ${
        isSelected ? 'border-blue-500 bg-blue-50' : 'hover:bg-gray-50'
      }`}
    >
      <div className="flex items-center gap-2">
        <input
          type="checkbox"
          data-testid="draft-checkbox"
          checked={isChecked}
          onChange={() => onToggleCheck(draft.draft_id)}
          onClick={(e) => e.stopPropagation()}
        />
        <span className="font-medium text-sm">#{draft.question_no || '?'}</span>
        <span
          data-testid="confidence-badge"
          className={`text-xs px-1.5 py-0.5 rounded ${badgeClass}`}
        >
          {confPercent}%
        </span>
        <span className="text-xs text-gray-500">
          {draft.question_type || 'unknown'}
        </span>
        <span className="rounded bg-sky-50 px-1.5 py-0.5 text-xs text-sky-700">
          内容 {draft.content_status || 'pending'}
        </span>
        <span className="rounded bg-violet-50 px-1.5 py-0.5 text-xs text-violet-700">
          元数据 {draft.metadata_status || draft.classification_status || 'pending'}
        </span>
        <span
          data-testid="review-status"
          className="text-xs text-gray-400 ml-auto"
        >
          {draft.review_status}
        </span>
      </div>
      <p className="text-sm text-gray-600 mt-1 line-clamp-2">
        {draft.stem_text?.slice(0, 100) || '(无题干)'}
      </p>
      <p className="mt-1 text-xs text-gray-500">
        {draft.knowledge_points?.[0]?.name || '未分类'} · {draft.difficulty_label || '-'}
        {draft.difficulty_score != null ? ` · ${draft.difficulty_score}分` : ''}
      </p>
    </div>
  )
}
