'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { QuestionContent, QuestionFigures, QuestionOptions, inlineFigurePaths, questionFigures, type QuestionFigure } from '@/components/QuestionContent'
import { EnglishGroupView, EnglishReadingPassageBadge, canUseEnglishGroupLayout } from '@/components/EnglishGroupContent'
import { questionPresentation } from '@/components/QuestionPresentation'
import { resolveEnglishGroup } from '@/lib/english-group'
import { normalizeEnglishReadingPassage } from '@/lib/subjects'
import { ContentProvenance } from '@/components/ContentProvenance'
import { storedOptions } from '@/lib/question-options'
import { ReprintReview } from './ReprintReview'
import { AiReviewStatus } from './AiReviewStatus'
import { extractSourceLocateTarget, type AiReviewSourceLocateResult } from './aiReviewDisplayModel'
import { API_BASE_URL, getReviewContext, retryCandidateAiReview, type ReviewContextDto } from '@/lib/api'
import { regenerateCandidate, reparseCandidate, saveRejectionSuggestion, type PaperCandidateDto } from '@/lib/api/paper-reviews'
import { PaperReviewProblem, paperReviewError } from './paperReviewErrors'
import { candidateReviewLabel } from './paperReviewModel'
import { SourceBundleViewer } from './SourceBundleViewer'
import { SourceViewer } from './SourceViewer'
import { SingleQuestionReparseDialog } from './SingleQuestionReparseDialog'
import { completedReparseCandidateId } from './MineruReuseStatus'
import { figureSources, canReparseCandidate, evidenceProblems, reviewTokens, solutionFigureReviewPending } from './sourceReview'

interface Props {
  item: PaperCandidateDto
  history: boolean
  onClose: () => void
  onChanged: (message: string) => void
}

export function CandidateReviewRecord({ item, history, onClose, onChanged }: Props) {
  const [context, setContext] = useState<ReviewContextDto | null>(null)
  const [reason, setReason] = useState(item.rejection_reason || '')
  const [baseline, setBaseline] = useState(item.rejection_reason || '')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<'leave' | 'regenerate' | null>(null)
  const [reparseOpen, setReparseOpen] = useState<string | null>(null)
  const reparseOperation = useRef<{ key: string; id: string } | null>(null)
  const [retryingAiReview, setRetryingAiReview] = useState(false)
  const aiReviewRetryOperation = useRef<{ key: string; id: string } | null>(null)
  const sourceLocateRef = useRef<((partIds: string[]) => AiReviewSourceLocateResult) | null>(null)
  const alive = useRef(true)
  const sending = useRef(false)

  useEffect(() => {
    alive.current = true
    let current = true
    void getReviewContext(item.id).then((result) => {
      if (!current) return
      if (result.candidate.id !== item.id || result.paper.id !== item.paper_id) throw new PaperReviewProblem('题目身份发生变化，请返回试卷刷新。')
      setContext(result)
      const stored = result.candidate.rejection_reason ?? item.rejection_reason ?? ''
      setReason(stored)
      setBaseline(stored)
    }).catch((cause) => { if (current) setError(paperReviewError(cause)) })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false; alive.current = false }
  }, [item.id, item.paper_id, item.rejection_reason])

  const state = context?.candidate.regeneration_status ?? item.regeneration_status
  const rejected = (context?.candidate.status ?? item.status) === 'rejected'
  const editable = rejected && !history && state !== 'queued' && state !== 'running' && state !== 'completed'
  const dirty = editable && reason !== baseline
  const close = () => { if (!sending.current) { if (dirty) setConfirm('leave'); else onClose() } }

  const mutate = async (regenerate: boolean) => {
    if (sending.current || !editable || !context || !reason.trim() || reason.trim().length > 4000 || (regenerate && dirty)) return
    sending.current = true
    setBusy(true)
    setError(null)
    try {
      const candidate = context.candidate
      if (regenerate) {
        const tokens = reviewTokens(candidate)
        await regenerateCandidate(item.id, { version: candidate.version, reason: reason.trim(),
          ...(tokens.kind === 'confirmed' ? { bundle_hash: tokens.bundleHash, content_hash: tokens.contentHash } : {}) })
      } else {
        await saveRejectionSuggestion(item.id, { version: candidate.version, reason: reason.trim() })
      }
      if (alive.current) onChanged(regenerate ? '已安排单题重生成；新结果仍需人工复审。' : '修改建议已保存，尚未调用模型。可在本题拒绝记录中确认按建议重新生成。')
    } catch (cause) {
      if (alive.current) {
        setConfirm(null)
        setError(`操作未确认，不会自动重试。${paperReviewError(cause)} 请返回试卷刷新后核对。`)
      }
    } finally {
      sending.current = false
      if (alive.current) setBusy(false)
    }
  }

  const candidate = context?.candidate
  const reparseKey = candidate ? `${candidate.id}:${candidate.version}:${candidate.bundle_hash}:${candidate.content_hash}` : null
  const canVisualReparse = Boolean(!history && editable && candidate && canReparseCandidate(candidate) && reviewTokens(candidate).kind === 'confirmed')
  const canRetryAiReview = Boolean(!history && candidate?.can_retry_ai_review === true)

  const retryAiReview = async () => {
    if (sending.current || retryingAiReview || !candidate || !canRetryAiReview || dirty) return
    const opKey = `${candidate.id}:${candidate.version}:${candidate.content_hash ?? ''}`
    if (aiReviewRetryOperation.current?.key !== opKey) {
      aiReviewRetryOperation.current = { key: opKey, id: crypto.randomUUID() }
    }
    sending.current = true
    setRetryingAiReview(true)
    setBusy(true)
    setError(null)
    try {
      await retryCandidateAiReview(candidate.id, aiReviewRetryOperation.current.id)
      if (alive.current) {
        onChanged('已提交本题重新 AI 审核；后台完成后本卷审核状态将自动更新。')
      }
    } catch (cause) {
      if (alive.current) {
        setError(`重新 AI 审核未提交：${paperReviewError(cause)}`)
      }
    } finally {
      sending.current = false
      if (alive.current) {
        setRetryingAiReview(false)
        setBusy(false)
      }
    }
  }

  const reparse = async (configurationHash: string) => {
    if (sending.current || !editable || !candidate || !reparseKey || reparseOpen !== reparseKey || reparseOperation.current?.key !== reparseKey) {
      setReparseOpen(null)
      return
    }
    const tokens = reviewTokens(candidate)
    if (tokens.kind !== 'confirmed') return
    sending.current = true
    setBusy(true)
    setError(null)
    try {
      const updated = await reparseCandidate(item.id, {
        version: candidate.version,
        bundle_hash: tokens.bundleHash,
        content_hash: tokens.contentHash,
        operation_id: reparseOperation.current.id,
        configuration_hash: configurationHash,
        ...(reason.trim() ? { reason: reason.trim() } : {}),
      })
      if (!alive.current) return
      setReparseOpen(null)
      const childId = completedReparseCandidateId(updated.split_evidence)
      if (updated.regeneration_status === 'completed' && childId) {
        onChanged('单题视觉重解析已完成；请返回本卷打开新待审版本复核。')
      } else if (updated.regeneration_status === 'failed') {
        setContext((current) => current ? { ...current, candidate: updated } : current)
        setError(updated.regeneration_error || '单题视觉重解析失败，请刷新后核对。')
      } else {
        onChanged('仅本题已排队视觉重解析一次；完成后仍需人工复审。')
      }
    } finally {
      sending.current = false
      if (alive.current) setBusy(false)
    }
  }

  const options = storedOptions(candidate?.options_json)
  const hasOptionLabels = options.some((option) => option.label !== null)
  const sources = figureSources(candidate?.split_evidence)
  const sourceInfo = (figure: QuestionFigure) => {
    const page = sources.get(figure.artifactId)?.page
    return page ? <p className="text-xs text-slate-500">来源：第 {page} 页</p> : null
  }
  const resolveFigureUrl = (figure: QuestionFigure) => `${API_BASE_URL}/question-candidates/${item.id}/figures/${figure.artifactId}`
  const handleLocateSource = ({ imageIds }: { imageIds: string[] }): AiReviewSourceLocateResult => {
    if (sourceLocateRef.current) {
      return sourceLocateRef.current(extractSourceLocateTarget(imageIds, candidate))
    }
    if (loading) return { ok: false, message: '原图对照区正在加载，请稍后再试。' }
    return { ok: false, message: '当前记录缺少可对照的原图入口。' }
  }
  const layout = questionPresentation(candidate ?? { stem_text: item.stem_text }, { resolveUrl: resolveFigureUrl, renderFigureInfo: sourceInfo })
  const readingPassage = candidate
    ? normalizeEnglishReadingPassage(candidate.english_question_kind, candidate.english_reading_passage)
    : null
  const resolvedEnglishGroup = candidate
    ? resolveEnglishGroup({
        kind: candidate.english_question_kind,
        group: candidate.english_group,
        stemText: candidate.stem_text,
      })
    : null
  const englishGroup = candidate && canUseEnglishGroupLayout(resolvedEnglishGroup, candidate.stem_text, layout.canRenderRange)
    ? resolvedEnglishGroup
    : null
  const inlinePaths = englishGroup ? inlineFigurePaths(candidate?.stem_text) : new Set<string>()
  const stemFigureGrid = (
    <QuestionFigures value={layout.remaining.filter((figure) => !inlinePaths.has(figure.path))} role="stem" label="题干配图" renderFigureInfo={sourceInfo} resolveUrl={resolveFigureUrl} />
  )
  return <main className="mx-auto w-full max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8">
    <header>
      <button type="button" disabled={busy} onClick={close} className="text-sm font-medium text-indigo-700 disabled:opacity-50">← 返回本卷</button>
      <h1 className="mt-2 text-2xl font-bold">第 {item.question_no || item.source_order} 题 · {history ? '历史记录' : candidateReviewLabel(item)}</h1>
      <p className="mt-2 text-sm text-slate-500">{item.paper_title} · 旧候选记录不直接批准，重生成的新版本须再次审核。</p>
    </header>
    {error ? <p role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">{error}</p> : null}
    {candidate?.status === 'approved' && context?.formal_question ? <p role="status" className="rounded-xl bg-indigo-50 p-4 text-sm text-indigo-900">
      本题已登记为正式题，审核页只读。如需修改，请<Link href={`/questions/${context.formal_question.id}`} className="font-semibold underline">到题库中修改</Link>。
    </p> : null}
    {context && !history ? <ReprintReview context={context} disabled={busy || dirty || loading} onChanged={onChanged} /> : null}
    {loading ? <p role="status">正在加载题目记录…</p> : null}
    <div className="grid gap-5 xl:grid-cols-2">
      <section aria-label="候选题记录" className="space-y-4 rounded-2xl border border-slate-200 bg-white p-5">
        {englishGroup ? (
          <EnglishGroupView
            resolved={englishGroup}
            readingPassage={readingPassage}
            density="compact"
            renderPassage={(className, renderText) => layout.renderRange('stem_text', englishGroup.passageStart, englishGroup.passageEnd, className, renderText)}
            passageFigures={stemFigureGrid}
            inlineFigures={{ figures: questionFigures(candidate?.figures), resolveUrl: resolveFigureUrl }}
          />
        ) : (
          <>
            {readingPassage ? (
              <div className="flex items-center gap-1.5 text-xs font-medium text-slate-600">
                <span>阅读理解</span>
                <EnglishReadingPassageBadge passage={readingPassage} compact />
              </div>
            ) : null}
            {layout.render('stem_text', item.stem_text || '暂无题干', 'text-sm leading-7')}
          </>
        )}
        {hasOptionLabels ? (
          <QuestionOptions value={options} figures={candidate?.figures} resolveUrl={resolveFigureUrl} imageClassName="max-h-56 w-full object-contain" />
        ) : options.length ? (
          <ul aria-label="题目选项" className="space-y-2 text-sm">
            {options.map((option, index) => <li key={index}><QuestionContent text={option.text || '选项内容缺失'} /></li>)}
          </ul>
        ) : null}
        {!englishGroup ? stemFigureGrid : null}
        <QuestionFigures value={candidate?.figures} role="unclassified" label="未分类配图" renderFigureInfo={sourceInfo} resolveUrl={resolveFigureUrl} />
        <AiReviewStatus
          review={candidate?.ai_review}
          solutionFiguresPending={!history && solutionFigureReviewPending(candidate)}
          candidate={candidate}
          onLocateSource={handleLocateSource}
          onRetryAiReview={canRetryAiReview ? () => { void retryAiReview() } : undefined}
          retryingAiReview={retryingAiReview}
          retryAiReviewDisabled={busy || loading || dirty}
        />
        {candidate?.answer_text ? <div><h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">答案<ContentProvenance provenance={candidate.content_provenance?.answer} /></h2>{layout.render('answer_text', '', 'mt-2 text-sm')}</div> : null}
        {candidate?.analysis_text?.trim() ? <div><h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">分析<ContentProvenance provenance={candidate.content_provenance?.analysis} /></h2>{layout.render('analysis_text', '', 'mt-2 text-sm')}</div> : null}
        {candidate?.solution_text ? <div><h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">解析<ContentProvenance provenance={candidate.content_provenance?.solution} /></h2>{layout.render('solution_text', '', 'mt-2 text-sm')}</div> : null}
        {candidate?.key_point_text?.trim() ? <div><h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">点睛<ContentProvenance provenance={candidate.content_provenance?.key_point} /></h2>{layout.render('key_point_text', '', 'mt-2 text-sm')}</div> : null}
        {candidate ? (
          <QuestionFigures value={layout.remaining} role="solution" label="解析配图" renderFigureInfo={sourceInfo} resolveUrl={resolveFigureUrl} />
        ) : null}
        {candidate?.notes_text?.trim() ? <div><h2 className="text-sm font-semibold">备注</h2>{layout.render('notes_text', '', 'mt-2 text-sm')}</div> : null}
        {rejected || item.rejection_reason ? <div className="space-y-3 rounded-xl bg-rose-50 p-4">
          <label className="grid gap-2 text-sm font-semibold text-rose-900">修改建议
            <textarea value={reason} maxLength={4000} readOnly={!editable} disabled={busy || loading} onChange={(event) => setReason(event.target.value)} rows={4} className="rounded-lg border border-rose-200 bg-white p-3 font-normal text-slate-900" />
          </label>
          <p className="text-xs text-rose-800">{history ? '历史建议仅供追溯，不能修改或重复生成。' : state === 'queued' || state === 'running' ? '本轮重生成已启动，建议已冻结。返回试卷可刷新进度。' : '建议会与原题材料一起送入识别模型；保存建议不会立即运行模型。'}</p>
          {(candidate?.regeneration_error || item.regeneration_error) ? <p className="text-sm text-red-800">失败原因：{candidate?.regeneration_error || item.regeneration_error}</p> : null}
          {editable ? <div className="flex flex-wrap gap-2">
            <button type="button" disabled={busy || loading || !context || !reason.trim() || !dirty} onClick={() => void mutate(false)} className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">保存修改建议</button>
            <button type="button" disabled={busy || loading || !context || dirty || !reason.trim()} onClick={() => setConfirm('regenerate')} className="rounded-lg border border-rose-300 bg-white px-3 py-2 text-sm disabled:opacity-50">{state === 'failed' ? '重试单题重生成' : '按建议重新生成本题'}</button>
          </div> : null}
        </div> : null}
      </section>
      {context && candidate?.bundle_hash && candidate.content_hash && !history ? <SourceBundleViewer
        candidateId={candidate.id}
        bundleHash={candidate.bundle_hash}
        contentHash={candidate.content_hash}
        problems={evidenceProblems(candidate.split_evidence)}
        figures={candidate.figures}
        evidence={candidate.split_evidence}
        reopenDisabled
        onReparse={canVisualReparse ? () => {
          if (!reparseKey) return
          if (reparseOperation.current?.key !== reparseKey) {
            reparseOperation.current = { key: reparseKey, id: crypto.randomUUID() }
          }
          setReparseOpen(reparseKey)
        } : undefined}
        reparseDisabled={busy || loading || dirty}
        regenerationStatus={state}
        regenerationError={candidate.regeneration_error ?? item.regeneration_error}
        locateRef={sourceLocateRef}
      />
        : context ? <SourceViewer context={context} markdown={context.presentation?.markdown ?? null} locateRef={sourceLocateRef} /> : null}
    </div>
    {candidate && reparseOpen && reparseOpen === reparseKey ? <SingleQuestionReparseDialog key={reparseKey} candidateId={candidate.id} isZjw={candidate.split_evidence?.source_type === 'zjw_question'} busy={busy} onCancel={() => { if (!busy) setReparseOpen(null) }} onConfirm={reparse} /> : null}
    <ConfirmDialog open={confirm === 'leave'} title="放弃未保存的建议？" description="当前建议尚未保存，返回后将丢弃本次编辑。" confirmLabel="放弃并返回" onCancel={() => setConfirm(null)} onConfirm={onClose} />
    <ConfirmDialog open={confirm === 'regenerate'} title={state === 'failed' ? '重试这道拒绝题？' : '按建议重新生成本题？'} description="确认后将按已保存的建议调用模型，仅处理这道题，不影响其他已通过题。生成结果需要再次审核。" confirmLabel={state === 'failed' ? '确认重试' : '确认重新生成'} busy={busy} onCancel={() => setConfirm(null)} onConfirm={() => mutate(true)} />
  </main>
}
