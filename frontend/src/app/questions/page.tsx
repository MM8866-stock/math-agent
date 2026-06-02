'use client'

import React, { useState, useCallback } from 'react'
import Link from 'next/link'
import LatexRenderer from '@/components/LatexRenderer'
import { searchQuestions, type QuestionSummary } from '@/lib/api'

export default function QuestionsPage() {
  const [query, setQuery] = useState('')
  const [subject, setSubject] = useState('')
  const [questionType, setQuestionType] = useState('')
  const [results, setResults] = useState<QuestionSummary[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)

  const doSearch = useCallback(async () => {
    setLoading(true)
    try {
      const res = await searchQuestions({
        q: query || undefined,
        subject: subject || undefined,
        question_type: questionType || undefined,
        page,
        page_size: 20,
      })
      setResults(res.items)
      setTotal(res.total)
    } catch (err) {
      console.error('Search failed:', err)
    } finally {
      setLoading(false)
    }
  }, [query, subject, questionType, page])

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    setPage(1)
    doSearch()
  }

  return (
    <div className="max-w-5xl mx-auto p-8">
      <h1 className="text-3xl font-bold mb-8">题库检索</h1>

      {/* Search form */}
      <form onSubmit={handleSubmit} className="flex gap-3 mb-8">
        <input
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索关键词..."
          className="flex-1 border rounded-lg px-4 py-2"
        />
        <select
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
          className="border rounded-lg px-3 py-2"
        >
          <option value="">全部学科</option>
          <option value="math">数学</option>
          <option value="physics">物理</option>
          <option value="chemistry">化学</option>
        </select>
        <select
          value={questionType}
          onChange={(e) => setQuestionType(e.target.value)}
          className="border rounded-lg px-3 py-2"
        >
          <option value="">全部题型</option>
          <option value="choice">选择题</option>
          <option value="fill_blank">填空题</option>
          <option value="subjective">解答题</option>
          <option value="proof">证明题</option>
        </select>
        <button
          type="submit"
          className="bg-blue-600 text-white px-6 py-2 rounded-lg hover:bg-blue-700"
        >
          搜索
        </button>
      </form>

      {/* Results */}
      <div className="text-sm text-gray-500 mb-4">
        {loading ? '搜索中...' : `共 ${total} 条结果`}
      </div>

      <div className="space-y-4">
        {results.map((q) => (
          <div
            key={q.question_id}
            className="border rounded-lg p-4 hover:shadow-sm transition-shadow"
          >
            <div className="flex items-center gap-2 mb-2">
              <span className="text-xs px-2 py-0.5 bg-blue-100 text-blue-800 rounded">
                {q.question_type}
              </span>
              <span className="text-xs text-gray-500">{q.subject}</span>
              {q.stage && <span className="text-xs text-gray-400">{q.stage}</span>}
              {q.grade && <span className="text-xs text-gray-400">{q.grade}</span>}
            </div>
            <div className="mb-2">
              {q.stem_highlight ? (
                <span dangerouslySetInnerHTML={{ __html: q.stem_highlight }} />
              ) : (
                <LatexRenderer text={q.stem_text} />
              )}
            </div>
            {q.answer_text && (
              <div className="text-sm text-gray-600">
                <span className="font-medium">答案: </span>
                <LatexRenderer text={q.answer_text} />
              </div>
            )}
            <div className="text-xs text-gray-400 mt-2">
              创建: {new Date(q.created_at).toLocaleDateString()}
            </div>
          </div>
        ))}
      </div>

      {/* Pagination */}
      {total > 20 && (
        <div className="flex justify-center gap-2 mt-8">
          <button
            onClick={() => { setPage((p) => Math.max(1, p - 1)); doSearch() }}
            disabled={page <= 1}
            className="px-3 py-1 border rounded disabled:opacity-50"
          >
            上一页
          </button>
          <span className="px-3 py-1">第 {page} 页</span>
          <button
            onClick={() => { setPage((p) => p + 1); doSearch() }}
            disabled={page * 20 >= total}
            className="px-3 py-1 border rounded disabled:opacity-50"
          >
            下一页
          </button>
        </div>
      )}

      {/* Navigation */}
      <div className="mt-8 text-center">
        <Link href="/" className="text-blue-600 hover:underline text-sm">← 返回上传页</Link>
      </div>
    </div>
  )
}
