// 模块职责：前端业务功能模块（frontend/src/features/questions/SimilarQuestions.tsx）。
/**
 * 模块职责：题目详情页的相似题检索区块。
 */

'use client'

import Link from 'next/link'
import { useState } from 'react'

import type { SimilarQuestionDto } from '@/lib/api'
import { getSimilarQuestions } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toQuestionView } from '@/lib/view-models/questions'


/** 渲染相似题区块：点击后按当前向量版本检索前 10 道相似题。 */
export function SimilarQuestions({ questionId }: { questionId: string }) {
  const [items, setItems] = useState<SimilarQuestionDto[] | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const search = async () => {
    setLoading(true)
    setError(null)
    try {
      setItems((await getSimilarQuestions(questionId, 10)).items)
    } catch (searchError) {
      setError(toErrorView(searchError).message)
    } finally {
      setLoading(false)
    }
  }

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">相似题</h2>
          <p className="mt-1 text-xs text-slate-500">按当前向量版本检索前 10 道相似题。</p>
        </div>
        <button type="button" disabled={loading} onClick={() => void search()} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">
          {loading ? '查找中' : '查找相似题'}
        </button>
      </div>
      {error ? <p role="alert" className="mt-4 text-sm text-red-700">{error}</p> : null}
      {items?.length === 0 ? <p className="mt-4 text-sm text-slate-500">没有可用的相似题结果。</p> : null}
      {items?.length ? (
        <ul className="mt-4 space-y-3">
          {items.map((item) => {
            const view = toQuestionView(item)
            return (
              <li key={item.id} className="rounded-lg border border-slate-200 p-3">
                <div className="flex items-center justify-between gap-3 text-xs text-slate-500">
                  <span>相似度 {Math.round(item.similarity * 100)}%</span>
                  <span>{item.structural_match ? '结构一致' : '结构有差异'}</span>
                </div>
                <Link href={`/questions/${item.id}`} className="mt-2 block text-sm font-medium text-slate-900 hover:underline">
                  {view.stemPreview}
                </Link>
              </li>
            )
          })}
        </ul>
      ) : null}
    </section>
  )
}
