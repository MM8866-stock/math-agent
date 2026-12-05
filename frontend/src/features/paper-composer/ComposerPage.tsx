// 模块职责：真实条件式组卷入口，展示冻结预览、严格草稿和本人保存卷，不内置演示题。

'use client'

import Link from 'next/link'
import { useState, type ReactElement } from 'react'

import { ComposerForm } from './ComposerForm'
import { CountTable, paperDate, totalActual, totalShortfall } from './CountTable'
import { difficultyConditionText } from './difficulty'
import { SavedPaperList } from './SavedPaperList'
import { SnapshotQuestion } from './SnapshotQuestion'
import { usePaperComposer } from './usePaperComposer'

const primaryTabButton = 'rounded-lg bg-slate-950 px-4 py-2.5 text-sm font-medium text-white shadow-xs hover:bg-slate-800 focus-visible:outline-2 focus-visible:outline-indigo-600'
const secondaryButton = 'rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-40'

export function ComposerPage(): ReactElement {
  const composer = usePaperComposer()
  const [section, setSectionState] = useState<'compose' | 'saved'>(() =>
    typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('tab') === 'saved' ? 'saved' : 'compose',
  )
  const setSection = (next: 'compose' | 'saved') => {
    setSectionState(next)
    if (typeof window === 'undefined') return
    try {
      const url = new URL(window.location.href)
      if (next === 'saved') url.searchParams.set('tab', 'saved')
      else url.searchParams.delete('tab')
      window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
    } catch {
      // 忽略受限历史 API 环境
    }
  }
  const { state, options, ownerId, ready } = composer
  const paper = state.preview
  const conditionsChanged = paper !== null && state.previewConditionKey !== state.draftConditionKey
  const busy = state.generation !== null || state.save !== null

  return (
    <main className="mx-auto min-w-0 max-w-7xl space-y-6 p-4 sm:p-6 lg:p-8">
      <header className="flex min-w-0 flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">智能组卷</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">按知识点、估计难度与题型题量从真实题库自动成卷。试卷仅创建者可见，保存后的题目和配图不随原题删改。</p>
        </div>
        <nav aria-label="组卷视图" className="flex shrink-0 flex-wrap gap-2">
          <button type="button" aria-pressed={section === 'compose'} onClick={() => setSection('compose')} className={section === 'compose' ? primaryTabButton : secondaryButton}>新建组卷</button>
          <button type="button" aria-pressed={section === 'saved'} onClick={() => setSection('saved')} className={section === 'saved' ? primaryTabButton : secondaryButton}>我的组卷</button>
        </nav>
      </header>

      {!ready || options === null || ownerId === null ? (
        <section className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-6">
          {composer.bootstrapError !== null ? (
            <>
              <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{composer.bootstrapError}</p>
              <button type="button" onClick={composer.reload} className={secondaryButton}>重试加载</button>
            </>
          ) : composer.notice !== null ? (
            <>
              <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{composer.notice}</p>
              <button type="button" onClick={composer.reload} className={secondaryButton}>重试恢复</button>
            </>
          ) : <p role="status" className="text-sm text-slate-500">正在确认登录身份并加载组卷条件…</p>}
        </section>
      ) : section === 'saved' ? (
        <SavedPaperList key={ownerId} ownerId={ownerId} onAccessError={composer.accessLost} />
      ) : (
        <div className="grid min-w-0 items-start gap-6 xl:grid-cols-[360px_minmax(0,1fr)]">
          <ComposerForm draft={state.draft} options={options} disabled={composer.draftLocked} canGenerate={composer.canGenerate} generating={state.generation !== null} onChange={composer.changeDraft} onGenerate={composer.generate} />
          <div className="min-w-0 space-y-5">
            {composer.notice !== null ? (
              <div className="space-y-3 rounded-lg border border-amber-200 bg-amber-50 p-4">
                <p role="status" className="text-sm text-amber-900">{composer.notice}</p>
                {composer.notice.includes('恢复') || composer.notice.includes('响应格式异常') ? <button type="button" onClick={composer.reload} disabled={busy} className={secondaryButton}>重试恢复</button> : null}
              </div>
            ) : null}
            {state.error !== null ? <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">{state.error}</p> : null}
            {composer.retryGenerationInput !== null ? (
              <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
                <p className="text-sm text-slate-600">重试将恢复上次请求的条件，并使用原请求标识，不重新抽取另一份试卷。</p>
                <button type="button" onClick={composer.retryGeneration} disabled={busy || composer.draftLocked} className={secondaryButton}>重试生成</button>
              </div>
            ) : null}

            {state.counts !== null ? (
              <section aria-label="冻结组卷结果" className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6">
                {state.resultStatus === 'empty' ? (
                  <div className="space-y-2">
                    <h2 className="text-lg font-semibold text-slate-900">没有匹配题目</h2>
                    <p className="text-sm text-slate-600">未创建空试卷。请明确调整条件后再生成，系统不会自动放宽范围。</p>
                  </div>
                ) : state.resultStatus === 'partial' ? (
                  <div className="space-y-2 rounded-lg bg-amber-50 p-4">
                    <h2 className="font-semibold text-amber-900">题量不足</h2>
                    <p className="text-sm text-amber-800">按实际匹配数量成卷，未放宽条件；可保存下方试卷，缺口逐型列明。</p>
                  </div>
                ) : <h2 className="text-lg font-semibold text-slate-900">{paper?.state === 'saved' ? '已保存试卷' : '组卷预览'}</h2>}
                {conditionsChanged ? (
                  <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                    <strong>条件已更改</strong><p className="mt-1">下方仍为原条件的题目与计数；请重新生成后再保存。</p>
                  </div>
                ) : null}
                {paper !== null ? <p className="text-sm text-slate-600">难度条件：{difficultyConditionText(paper.conditions.difficulty)}</p> : null}
                <CountTable counts={state.counts} />
                {paper !== null ? <p className="text-sm text-slate-600">实际 {totalActual(paper.counts)} 题 · 缺口 {totalShortfall(paper.counts)} 题</p> : null}
                {paper?.state === 'preview' ? (
                  <div className="space-y-3 border-t border-slate-100 pt-4">
                    <p className="text-xs text-slate-500">预览有效期至 {paperDate(paper.expires_at)}，保存后不再受预览期限限制。</p>
                    <label className="block text-sm font-medium text-slate-700">
                      试卷标题
                      <input type="text" maxLength={120} value={composer.title} disabled={composer.draftLocked || busy} onChange={(event) => composer.editTitle(event.target.value)} className="mt-2 w-full min-w-0 rounded-lg border border-slate-300 px-3 py-2.5 text-slate-900 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-100" placeholder="请输入保存后的试卷标题" />
                    </label>
                    <div className="flex flex-wrap gap-2">
                      <button type="button" onClick={composer.save} disabled={!composer.canSave || composer.draftLocked} className="rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:bg-slate-300">{state.save !== null ? '正在保存…' : '保存试卷'}</button>
                      {composer.retrySaveInput !== null ? <button type="button" onClick={composer.retrySave} disabled={busy} className={secondaryButton}>重试保存</button> : null}
                    </div>
                    {composer.retrySaveInput !== null ? <p className="text-xs text-slate-500">将使用原标题、原预览签名和同一试卷重试；确认前不修改条件或标题。</p> : null}
                  </div>
                ) : paper?.state === 'saved' ? (
                  <div className="space-y-2 border-t border-slate-100 pt-4">
                    <p className="break-words font-semibold text-slate-900">{paper.title}</p>
                    <p className="text-xs text-slate-500">保存于 {paperDate(paper.saved_at)} · 仅创建者可见</p>
                    <Link href={`/paper-composer/${encodeURIComponent(paper.id)}`} className="inline-block text-sm font-medium text-indigo-700 underline underline-offset-4">打开保存卷详情</Link>
                  </div>
                ) : null}
              </section>
            ) : (
              <section className="rounded-xl border border-dashed border-slate-300 bg-white/70 px-6 py-12 text-center">
                <h2 className="font-semibold text-slate-700">设置条件后自动生成</h2>
                <p className="mt-2 text-sm text-slate-500">此处只展示真实成功返回的题目，不填充示例试卷。</p>
              </section>
            )}
            {paper !== null ? (
              <section aria-label="组卷题目" className="min-w-0 space-y-4">
                {paper.items.map((item) => <SnapshotQuestion key={`${paper.id}:${item.id}:${paper.state}`} paperId={paper.id} item={item} state={paper.state} />)}
              </section>
            ) : null}
          </div>
        </div>
      )}
    </main>
  )
}
