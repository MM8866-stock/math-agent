// 模块职责：真实条件式组卷入口，支持高中数学与上海高中英语切换，展示冻结预览、严格草稿、学生版打印和本人保存卷，不内置演示题。

'use client'

import { StudentPrintButton } from '@/components/StudentPrintButton'
import Link from 'next/link'
import { useRef, useState, type ReactElement } from 'react'
import { toast } from 'sonner'

import { saveTask } from '@/lib/api/learning'
import { replaceQueryParams } from '@/lib/browser-url'

import { ComposerForm } from './ComposerForm'
import { CountTable, paperDate, totalActual, totalShortfall } from './CountTable'
import { difficultyConditionText } from './difficulty'
import styles from './PaperDetail.module.css'
import { SavedPaperList } from './SavedPaperList'
import { SnapshotQuestion } from './SnapshotQuestion'
import { conditionsFromKey } from './state'
import { composerSubjectTitle, conditionsSubject, isShanghaiComposerSubject, paperScopeBadge } from './subject'
import { usePaperComposer } from './usePaperComposer'

const primaryTabButton = 'rounded-lg bg-slate-950 px-4 py-2.5 text-sm font-medium text-white shadow-xs hover:bg-slate-800 focus-visible:outline-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-40'
const secondaryButton = 'rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-40'

export function ComposerPage(): ReactElement {
  const composer = usePaperComposer()
  const questionsRef = useRef<HTMLElement>(null)
  const [section, setSectionState] = useState<'compose' | 'saved'>(() =>
    typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('tab') === 'saved' ? 'saved' : 'compose',
  )
  const [taskSyncState, setTaskSyncState] = useState<'idle' | 'saving' | 'done'>('idle')
  const setSection = (next: 'compose' | 'saved') => {
    setSectionState(next)
    replaceQueryParams({ tab: next === 'saved' ? next : undefined })
  }
  const { state, subject, options, optionsLoading, optionsError, ownerId, ready, prefillTarget } = composer
  const paper = state.preview

  async function syncFollowUpTask() {
    if (!prefillTarget || !paper || taskSyncState === 'saving' || taskSyncState === 'done') return
    setTaskSyncState('saving')
    try {
      const due = new Date()
      due.setDate(due.getDate() + 7)
      const dueDate = [due.getFullYear(), due.getMonth() + 1, due.getDate()]
        .map((part) => String(part).padStart(2, '0')).join('-')
      await saveTask(prefillTarget.studentId, {
        title: (paper.title || composer.title.trim() || prefillTarget.prefillTitle || '薄弱知识点靶向巩固练习').slice(0, 300),
        subject: '数学',
        due_date: dueDate,
        status: 'pending',
        review_correct: null,
        review_total: null,
        ...(paper.state === 'saved' ? { composed_paper_id: paper.id } : {}),
      })
      setTaskSyncState('done')
      toast.success(`已为「${prefillTarget.studentName}」创建 7 天后到期的跟进任务`)
    } catch {
      setTaskSyncState('idle')
      toast.error('创建学情跟进任务失败，请稍后重试')
    }
  }
  const conditionsChanged = paper !== null && state.previewConditionKey !== state.draftConditionKey
  const busy = state.generation !== null || state.save !== null
  const resultConditions = paper?.conditions ?? conditionsFromKey(state.resultConditionKey)
  const resultSubject = resultConditions ? conditionsSubject(resultConditions) : subject
  const previewPrintTitle = composer.title.trim()
    || `${composerSubjectTitle(resultSubject)}练习卷（预览）`

  return (
    <main className="mx-auto min-w-0 max-w-7xl space-y-6 p-4 sm:p-6 lg:p-8">
      <header data-paper-print-hide className="flex min-w-0 flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">智能组卷</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">
            {isShanghaiComposerSubject(subject) && section === 'compose'
              ? `按${composerSubjectTitle(subject)}年级与题型题量从真实题库自动成卷。试卷仅创建者可见，保存后的题目和配图不随原题删改。`
              : '按知识点、估计难度与题型题量从真实题库自动成卷。试卷仅创建者可见，保存后的题目和配图不随原题删改。'}
          </p>
        </div>
        <nav aria-label="组卷视图" className="flex shrink-0 flex-wrap gap-2">
          <button type="button" aria-pressed={section === 'compose'} onClick={() => setSection('compose')} className={section === 'compose' ? primaryTabButton : secondaryButton}>新建组卷</button>
          <button type="button" aria-pressed={section === 'saved'} onClick={() => setSection('saved')} className={section === 'saved' ? primaryTabButton : secondaryButton}>我的组卷</button>
        </nav>
      </header>

      {!ready || ownerId === null ? (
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
        <div className="min-w-0 space-y-5">
          {prefillTarget !== null ? (
            <div
              data-paper-print-hide
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-indigo-200 bg-indigo-50/80 px-4 py-3 text-sm text-indigo-950"
            >
              <div className="min-w-0">
                <p className="font-semibold">
                  靶向组卷模式：为「{prefillTarget.studentName}」准备巩固小练
                  {prefillTarget.topicCount > 0 ? `（已预选 ${prefillTarget.topicCount} 个薄弱知识点）` : ''}
                </p>
                <p className="mt-0.5 text-xs text-indigo-800/80">
                  生成预览或保存试卷后，可一键同步到该生的学情跟进任务中，方便下周课前复查验收。
                </p>
                {subject === 'math' ? (
                  <label className="mt-1.5 inline-flex items-center gap-1.5 text-xs font-medium text-indigo-900">
                    <input
                      type="checkbox"
                      checked={state.draft.exclude_student_id === prefillTarget.studentId}
                      disabled={composer.draftLocked || busy}
                      onChange={(event) => {
                        composer.changeDraft({
                          ...state.draft,
                          exclude_student_id: event.target.checked ? prefillTarget.studentId : null,
                        })
                      }}
                    />
                    自动排除「{prefillTarget.studentName}」近半年已做旧题
                  </label>
                ) : null}
              </div>
              <div className="flex shrink-0 flex-wrap items-center gap-2">
                {paper !== null ? (
                  <button
                    type="button"
                    disabled={taskSyncState !== 'idle'}
                    onClick={() => void syncFollowUpTask()}
                    className="rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-indigo-400"
                  >
                    {taskSyncState === 'done'
                      ? '已同步至学情任务'
                      : taskSyncState === 'saving'
                        ? '正在创建任务…'
                        : `同步创建「${prefillTarget.studentName}」学情跟进任务`}
                  </button>
                ) : null}
                <Link
                  href="/learning"
                  className="rounded-lg border border-indigo-300 bg-white px-3 py-2 text-xs font-medium text-indigo-800 hover:bg-indigo-50"
                >
                  返回学情分析
                </Link>
              </div>
            </div>
          ) : null}
          <div
            data-paper-print-hide
            role="group"
            aria-label="组卷学科模式"
            className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-sm"
          >
            <div className="min-w-0">
              <p className="text-sm font-semibold text-slate-900">组卷学科</p>
              <p className="text-xs text-slate-500">
                {isShanghaiComposerSubject(subject)
                  ? `当前模式：${composerSubjectTitle(subject)}（高一 / 高二 / 高三）`
                  : '当前模式：高中数学'}
              </p>
            </div>
            <div className="flex shrink-0 flex-wrap gap-2">
              <button
                type="button"
                aria-pressed={subject === 'math'}
                disabled={composer.subjectSwitchDisabled}
                onClick={() => composer.switchSubject('math')}
                className={subject === 'math' ? primaryTabButton : secondaryButton}
              >
                数学
              </button>
              <button
                type="button"
                aria-pressed={subject === 'english'}
                disabled={composer.subjectSwitchDisabled}
                onClick={() => composer.switchSubject('english')}
                className={subject === 'english' ? primaryTabButton : secondaryButton}
              >
                英语
              </button>
              <button
                type="button"
                aria-pressed={subject === 'physics'}
                disabled={composer.subjectSwitchDisabled}
                onClick={() => composer.switchSubject('physics')}
                className={subject === 'physics' ? primaryTabButton : secondaryButton}
              >
                物理
              </button>
            </div>
          </div>

          <div className="grid min-w-0 items-start gap-6 xl:grid-cols-[360px_minmax(0,1fr)]">
            {optionsLoading ? (
              <section data-paper-print-hide className="min-w-0 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
                <p role="status" className="text-sm text-slate-500">
                  {`正在加载${composerSubjectTitle(subject)}组卷条件…`}
                </p>
              </section>
            ) : optionsError !== null || options === null || options.subject !== subject ? (
              <section data-paper-print-hide className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
                <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{optionsError ?? '组卷条件未就绪，请重试加载。'}</p>
                <button type="button" onClick={composer.retryOptions} disabled={busy} className={secondaryButton}>重试加载条件</button>
              </section>
            ) : (
              <ComposerForm
                draft={state.draft}
                options={options}
                disabled={composer.draftLocked}
                canGenerate={composer.canGenerate}
                generating={state.generation !== null}
                onChange={composer.changeDraft}
                onGenerate={composer.generate}
              />
            )}
            <div className={`min-w-0 space-y-5 ${paper !== null ? styles.studentPaper : ''}`}>
              {composer.notice !== null ? (
                <div data-paper-print-hide className="space-y-3 rounded-lg border border-amber-200 bg-amber-50 p-4">
                  <p role="status" className="text-sm text-amber-900">{composer.notice}</p>
                  {composer.notice.includes('恢复') || composer.notice.includes('响应格式异常') ? <button type="button" onClick={composer.reload} disabled={busy} className={secondaryButton}>重试恢复</button> : null}
                </div>
              ) : null}
              {state.error !== null ? <p data-paper-print-hide role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">{state.error}</p> : null}
              {composer.retryGenerationInput !== null ? (
                <div data-paper-print-hide className="space-y-2 rounded-xl border border-slate-200 bg-white p-4">
                  <p className="text-sm text-slate-600">重试将恢复上次请求的条件，并使用原请求标识，不重新抽取另一份试卷。</p>
                  <button type="button" onClick={composer.retryGeneration} disabled={busy || composer.draftLocked} className={secondaryButton}>重试生成</button>
                </div>
              ) : null}

              {state.counts !== null ? (
                <section
                  data-paper-print-hide={paper === null ? '' : undefined}
                  aria-label="冻结组卷结果"
                  className={`min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6 ${paper !== null ? styles.paperHeader : ''}`}
                >
                  <div data-paper-print-hide className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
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
                    </div>
                    {paper !== null ? <StudentPrintButton key={paper.id} contentRef={questionsRef} label="打印试卷" /> : null}
                  </div>
                  {paper?.state === 'preview' ? (
                    <div className={styles.printOnlyTitle}>
                      <p className={styles.printHeading}>{previewPrintTitle}</p>
                    </div>
                  ) : null}
                  {conditionsChanged ? (
                    <div data-paper-print-hide className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                      <strong>条件已更改</strong><p className="mt-1">下方仍为原条件的题目与计数；请重新生成后再保存。</p>
                    </div>
                  ) : null}
                  {isShanghaiComposerSubject(resultSubject) && resultConditions !== null && paper?.state !== 'saved' ? (
                    <p className={`text-sm text-slate-600 ${paper !== null ? styles.paperMeta : ''}`}>{paperScopeBadge(resultConditions)}</p>
                  ) : resultSubject === 'math' && paper !== null ? (
                    <p data-paper-print-hide className="text-sm text-slate-600">难度条件：{difficultyConditionText(paper.conditions.difficulty)}</p>
                  ) : null}
                  <div data-paper-print-hide>
                    <CountTable counts={state.counts} subject={resultSubject} />
                  </div>
                  {paper !== null ? <p data-paper-print-hide className="text-sm text-slate-600">实际 {totalActual(paper.counts)} 题 · 缺口 {totalShortfall(paper.counts)} 题</p> : null}
                  {paper?.state === 'preview' ? (
                    <div data-paper-print-hide className="space-y-3 border-t border-slate-100 pt-4">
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
                    <div className={`space-y-2 border-t border-slate-100 pt-4 ${styles.savedPaperSummary}`}>
                      <p className={`break-words font-semibold text-slate-900 ${styles.printHeading}`}>{paper.title}</p>
                      {isShanghaiComposerSubject(resultSubject) ? <p className={`text-sm text-slate-600 ${styles.paperMeta}`}>{paperScopeBadge(paper.conditions)}</p> : null}
                      <p data-paper-print-hide className="text-xs text-slate-500">保存于 {paperDate(paper.saved_at)} · 仅创建者可见</p>
                      <Link data-paper-print-hide href={`/paper-composer/${encodeURIComponent(paper.id)}`} className="inline-block text-sm font-medium text-indigo-700 underline underline-offset-4">打开保存卷详情</Link>
                    </div>
                  ) : null}
                </section>
              ) : (
                <section data-paper-print-hide className="rounded-xl border border-dashed border-slate-300 bg-white/70 px-6 py-12 text-center">
                  <h2 className="font-semibold text-slate-700">设置条件后自动生成</h2>
                  <p className="mt-2 text-sm text-slate-500">此处只展示真实成功返回的题目，不填充示例试卷。</p>
                </section>
              )}
              {paper !== null ? (
                <section ref={questionsRef} aria-label="组卷题目" className={`min-w-0 space-y-4 ${styles.paperQuestions}`}>
                  {paper.items.map((item) => (
                    <SnapshotQuestion
                      key={`${paper.id}:${item.id}:${paper.state}`}
                      paperId={paper.id}
                      item={item}
                      state={paper.state}
                      subject={resultSubject}
                    />
                  ))}
                </section>
              ) : null}
            </div>
          </div>
        </div>
      )}
    </main>
  )
}
