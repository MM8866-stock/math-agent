'use client'

import React, { useState, useEffect, useCallback, Suspense } from 'react'
import Link from 'next/link'
import { useSearchParams } from 'next/navigation'
import type { AxiosError } from 'axios'
import LatexRenderer from '@/components/LatexRenderer'
import DraftCard from '@/components/DraftCard'
import {
  listDrafts,
  getDraftDetail,
  patchDraft,
  publishDraft,
  batchPublishDrafts,
  deleteDraft,
  type DraftSummary,
  type DraftDetail,
} from '@/lib/api'

type ApiErrorResponse = {
  error?: {
    message?: string
  }
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

export default function ReviewPage() {
  return (
    <Suspense fallback={<div className="p-8 text-center text-gray-400">加载中...</div>}>
      <ReviewContent />
    </Suspense>
  )
}

function ReviewContent() {
  const searchParams = useSearchParams()
  const fileId = searchParams.get('file_id') || ''
  const isValidFileId = !fileId || UUID_PATTERN.test(fileId)

  const [drafts, setDrafts] = useState<DraftSummary[]>([])
  const [total, setTotal] = useState(0)
  const [selectedDraft, setSelectedDraft] = useState<DraftDetail | null>(null)
  const [editing, setEditing] = useState(false)
  const [editStem, setEditStem] = useState('')
  const [editAnswer, setEditAnswer] = useState('')
  const [editSolution, setEditSolution] = useState('')
  const [saving, setSaving] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [subject, setSubject] = useState('math')

  // Load drafts
  const loadDrafts = useCallback(async () => {
    if (!fileId || !isValidFileId) return
    try {
      const res = await listDrafts(fileId, { page_size: 100 })
      // Sort by confidence ascending (low confidence first)
      const sorted = [...res.items].sort(
        (a, b) => (a.confidence ?? 1) - (b.confidence ?? 1),
      )
      setDrafts(sorted)
      setTotal(res.total)
    } catch (err) {
      console.error('Failed to load drafts:', err)
    }
  }, [fileId, isValidFileId])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadDrafts()
    }, 0)

    return () => window.clearTimeout(timer)
  }, [loadDrafts])

  // Select a draft
  const handleSelect = async (draftId: string) => {
    try {
      const detail = await getDraftDetail(draftId)
      setSelectedDraft(detail)
      setEditStem(detail.stem_text || '')
      setEditAnswer(detail.answer_text || '')
      setEditSolution(detail.solution_text || '')
      setEditing(false)
    } catch (err) {
      console.error('Failed to load draft detail:', err)
    }
  }

  // Save draft edits
  const handleSave = async () => {
    if (!selectedDraft) return
    setSaving(true)
    try {
      const result = await patchDraft(selectedDraft.draft_id, {
        version: selectedDraft.version,
        stem_text: editStem,
        answer_text: editAnswer,
        solution_text: editSolution,
      })
      setSelectedDraft({ ...selectedDraft, version: result.version, review_status: result.review_status })
      setEditing(false)
      loadDrafts()
    } catch (err) {
      const error = err as AxiosError<ApiErrorResponse>
      alert('保存失败: ' + (error.response?.data?.error?.message || error.message))
    } finally {
      setSaving(false)
    }
  }

  // Publish single draft
  const handlePublish = async () => {
    if (!selectedDraft) return
    try {
      await publishDraft(selectedDraft.draft_id, { subject })
      alert('发布成功!')
      setSelectedDraft(null)
      loadDrafts()
    } catch (err) {
      const error = err as AxiosError<ApiErrorResponse>
      alert('发布失败: ' + (error.response?.data?.error?.message || error.message))
    }
  }

  // Batch publish
  const handleBatchPublish = async () => {
    const ids = Array.from(selected)
    if (ids.length === 0) return
    try {
      const result = await batchPublishDrafts(ids, { subject })
      alert(
        `批量发布完成: 成功 ${result.summary.success_count}, 失败 ${result.summary.failed_count}`,
      )
      setSelected(new Set())
      loadDrafts()
    } catch (err) {
      const error = err as AxiosError<ApiErrorResponse>
      alert('批量发布失败: ' + (error.response?.data?.error?.message || error.message))
    }
  }

  // Delete draft
  const handleDelete = async (draftId: string) => {
    if (!confirm('确定删除此草稿?')) return
    try {
      await deleteDraft(draftId)
      if (selectedDraft?.draft_id === draftId) setSelectedDraft(null)
      loadDrafts()
    } catch {
      alert('删除失败')
    }
  }

  // Toggle selection
  const toggleSelect = (draftId: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(draftId)) next.delete(draftId)
      else next.add(draftId)
      return next
    })
  }

  const selectAll = () => {
    if (selected.size === drafts.length) {
      setSelected(new Set())
    } else {
      setSelected(new Set(drafts.map((d) => d.draft_id)))
    }
  }

  if (!fileId) {
    return (
      <div className="p-8 text-center">
        <p className="text-gray-500">请从上传页上传文件后，通过链接进入审核页</p>
        <Link href="/" className="text-blue-600 hover:underline">← 返回上传页</Link>
      </div>
    )
  }

  return (
    <div className="flex h-screen">
      {/* Left: Page Preview placeholder */}
      <div className="w-1/3 border-r bg-gray-50 p-4 overflow-auto">
        <h2 className="text-lg font-semibold mb-4">页面预览</h2>
        <div className="text-sm text-gray-400 text-center mt-20">
          页面图预览（bbox 高亮联动）<br />
          需要后端提供页面图 URL
        </div>
      </div>

      {/* Right: Draft list + detail */}
      <div className="flex-1 flex flex-col overflow-hidden">
        {/* Toolbar */}
        <div className="border-b p-4 flex items-center gap-4">
          <h2 className="text-lg font-semibold">
            草稿审核 <span className="text-sm text-gray-500">({total} 题)</span>
          </h2>
          <label className="text-sm">
            学科:
            <select
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              className="ml-1 border rounded px-2 py-1"
            >
              <option value="math">数学</option>
              <option value="physics">物理</option>
              <option value="chemistry">化学</option>
            </select>
          </label>
          <button
            onClick={selectAll}
            className="text-sm text-blue-600 hover:underline"
          >
            {selected.size === drafts.length ? '取消全选' : '全选'}
          </button>
          {selected.size > 0 && (
            <button
              onClick={handleBatchPublish}
              className="bg-green-600 text-white px-3 py-1 rounded text-sm hover:bg-green-700"
            >
              批量发布 ({selected.size})
            </button>
          )}
          <Link href="/" className="ml-auto text-sm text-blue-600 hover:underline">
            ← 返回上传页
          </Link>
        </div>

        <div className="flex flex-1 overflow-hidden">
          {/* Draft list */}
          <div className="w-1/2 overflow-auto p-4 space-y-2">
            {!isValidFileId ? (
              <div className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                当前审核链接的 file_id 无效，请从上传完成后的“审核”按钮进入。
              </div>
            ) : (
              drafts.map((draft) => (
                <DraftCard
                  key={draft.draft_id}
                  draft={draft}
                  isSelected={selectedDraft?.draft_id === draft.draft_id}
                  isChecked={selected.has(draft.draft_id)}
                  onSelect={handleSelect}
                  onToggleCheck={toggleSelect}
                />
              ))
            )}
          </div>

          {/* Draft detail */}
          <div className="w-1/2 overflow-auto p-4 border-l">
            {selectedDraft ? (
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <h3 className="text-lg font-semibold">
                    题目 #{selectedDraft.question_no || '?'}
                  </h3>
                  <div className="flex gap-2">
                    {editing ? (
                      <>
                        <button
                          onClick={handleSave}
                          disabled={saving}
                          className="bg-blue-600 text-white px-3 py-1 rounded text-sm"
                        >
                          {saving ? '保存中...' : '保存'}
                        </button>
                        <button
                          onClick={() => setEditing(false)}
                          className="text-sm text-gray-500"
                        >
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        onClick={() => setEditing(true)}
                        className="text-sm text-blue-600 hover:underline"
                      >
                        编辑
                      </button>
                    )}
                  </div>
                </div>

                {/* Stem */}
                <div>
                  <label className="text-sm font-medium text-gray-600">题干</label>
                  {editing ? (
                    <textarea
                      value={editStem}
                      onChange={(e) => setEditStem(e.target.value)}
                      className="w-full border rounded p-2 mt-1 font-mono text-sm"
                      rows={6}
                    />
                  ) : (
                    <div className="mt-1 p-2 border rounded bg-white">
                      <LatexRenderer text={selectedDraft.stem_text || ''} />
                    </div>
                  )}
                </div>

                {/* Options */}
                {selectedDraft.options_json && (
                  <div>
                    <label className="text-sm font-medium text-gray-600">选项</label>
                    <div className="mt-1 space-y-1">
                      {Object.entries(selectedDraft.options_json).map(([key, value]) => (
                        <div key={key} className="flex gap-2">
                          <span className="font-medium">{key}.</span>
                          <LatexRenderer text={value} />
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Answer */}
                <div>
                  <label className="text-sm font-medium text-gray-600">答案</label>
                  {editing ? (
                    <textarea
                      value={editAnswer}
                      onChange={(e) => setEditAnswer(e.target.value)}
                      className="w-full border rounded p-2 mt-1 font-mono text-sm"
                      rows={2}
                    />
                  ) : (
                    <div className="mt-1 p-2 border rounded bg-white">
                      <LatexRenderer text={selectedDraft.answer_text || '(无)'} />
                    </div>
                  )}
                </div>

                {/* Solution */}
                <div>
                  <label className="text-sm font-medium text-gray-600">解析</label>
                  {editing ? (
                    <textarea
                      value={editSolution}
                      onChange={(e) => setEditSolution(e.target.value)}
                      className="w-full border rounded p-2 mt-1 font-mono text-sm"
                      rows={4}
                    />
                  ) : (
                    <div className="mt-1 p-2 border rounded bg-white">
                      <LatexRenderer text={selectedDraft.solution_text || '(无)'} />
                    </div>
                  )}
                </div>

                {/* Binding info */}
                <div className="text-sm text-gray-500">
                  <span>绑定: {selectedDraft.binding_status || '-'}</span>
                  {selectedDraft.binding_score != null && (
                    <span className="ml-2">
                      分数: {(selectedDraft.binding_score * 100).toFixed(0)}%
                    </span>
                  )}
                </div>

                {/* LLM suggestions */}
                {selectedDraft.llm_suggestions && Object.keys(selectedDraft.llm_suggestions).length > 0 && (
                  <div className="p-2 bg-yellow-50 border rounded text-sm">
                    <p className="font-medium text-yellow-800">LLM 建议:</p>
                    <pre className="text-xs mt-1">{JSON.stringify(selectedDraft.llm_suggestions, null, 2)}</pre>
                  </div>
                )}

                {/* Actions */}
                <div className="flex gap-2 pt-4 border-t">
                  <button
                    onClick={handlePublish}
                    className="bg-green-600 text-white px-4 py-2 rounded hover:bg-green-700"
                  >
                    确认入库
                  </button>
                  <button
                    onClick={() => handleDelete(selectedDraft.draft_id)}
                    className="bg-red-100 text-red-600 px-4 py-2 rounded hover:bg-red-200"
                  >
                    删除
                  </button>
                </div>
              </div>
            ) : (
              <div className="text-center text-gray-400 mt-20">
                点击左侧草稿查看详细内容
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
