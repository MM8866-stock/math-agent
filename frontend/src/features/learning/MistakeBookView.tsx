// 模块职责：教师端全口径错题本（多维筛选、三态消错销账与一键生成 A4 纯题干重做巩固卷打印视图）。

'use client'

import { ArrowLeft, CheckCircle2, Image as ImageIcon, Printer, Sparkles, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'

import { QuestionFigures } from '@/components/QuestionContent'
import { API_BASE_URL } from '@/lib/api/client'
import { saveTask } from '@/lib/api/learning'
import {
  listStudentMistakes,
  setMistakeMasteryStatus,
  storedPages,
  type MasteryStatus,
  type MistakeItem,
} from '@/lib/api/learningGrading'

import { localDate } from './analysis'
import { ERROR_CAUSES, ERROR_CAUSE_LABEL, GradingMathText, gradingErrorMessage } from './GradingTypes'
import styles from './MistakeBookView.module.css'

export interface MistakeBookFilterPreset {
  pitfall?: string
  topicId?: string
}

export interface MistakeBookViewProps {
  studentId: string
  studentName: string
  initialFilter?: MistakeBookFilterPreset
  onBack: () => void
}

const SOURCE_LABEL: Record<MistakeItem['source_kind'], string> = {
  exam: '正式考试',
  test: '阶段测试',
  homework: '日常作业',
}

const STATUS_LABEL: Record<MistakeItem['status'], string> = {
  correct: '全对',
  partial: '部分对',
  incorrect: '错',
  blank: '未作答',
  uncertain: '待复核',
}

const MASTERY_OPTIONS: readonly [MasteryStatus, string][] = [
  ['todo', '待重做'],
  ['corrected', '已订正·待复验'],
  ['mastered', '已攻克'],
]

function mistakeKey(item: MistakeItem): string {
  return `${item.work_id}:${item.index}`
}

function resolveStemFigureUrl(questionId: string, artifactId: string): string {
  return `${API_BASE_URL}/questions/${encodeURIComponent(questionId)}/figures/${encodeURIComponent(artifactId)}`
}

function renderMistakeFigures(item: MistakeItem) {
  if (!item.question_id || !item.stem_figures || item.stem_figures.length === 0) return null
  const figures = item.stem_figures.map((fig) => ({
    artifact_id: fig.artifact_id,
    path: fig.path,
    role: fig.role ?? 'stem',
  }))
  const qid = item.question_id
  return (
    <QuestionFigures
      value={figures}
      role="stem"
      label="题干配图"
      resolveUrl={(fig) => resolveStemFigureUrl(qid, fig.artifactId)}
    />
  )
}

function causeKeyOf(item: MistakeItem): string {
  return item.status === 'blank' ? 'blank' : (item.error_cause ?? 'none')
}

export function MistakeBookView({
  studentId,
  studentName,
  initialFilter,
  onBack,
}: MistakeBookViewProps) {
  const [state, setState] = useState<{ items?: MistakeItem[]; error?: string }>({})
  const [sourceFilter, setSourceFilter] = useState<'all' | 'exam' | 'work'>('all')
  const [chapterFilter, setChapterFilter] = useState('')
  const [causeFilter, setCauseFilter] = useState('')
  const [pitfallFilter, setPitfallFilter] = useState(initialFilter?.pitfall ?? '')
  const [topicFilter, setTopicFilter] = useState(initialFilter?.topicId ?? '')
  const [masteryFilter, setMasteryFilter] = useState<'all' | MasteryStatus>('todo')
  const [stubbornOnly, setStubbornOnly] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [printMode, setPrintMode] = useState(false)
  const [includeAnswers, setIncludeAnswers] = useState(true)
  const [savingKey, setSavingKey] = useState<string | null>(null)
  const [creatingRedoTask, setCreatingRedoTask] = useState(false)
  const [redoTaskCreated, setRedoTaskCreated] = useState(false)
  const [viewer, setViewer] = useState<{ workId: string; title: string; page: number; pages?: string[]; loading: boolean; error?: string } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    listStudentMistakes(studentId, controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) setState({ items })
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setState({ error: gradingErrorMessage(error, '加载错题本失败，请稍后重试。') })
        }
      })
    return () => controller.abort()
  }, [studentId])

  const items = useMemo(() => state.items ?? [], [state.items])

  const chapters = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of items) {
      for (const ch of item.chapters) map.set(ch.id, ch.name)
    }
    return Array.from(map.entries())
  }, [items])

  const pitfalls = useMemo(() => {
    const set = new Set<string>()
    for (const item of items) {
      for (const p of item.pitfalls) set.add(p)
    }
    return Array.from(set).sort()
  }, [items])

  const activeTopicName = useMemo(() => {
    if (!topicFilter) return null
    for (const item of items) {
      const found = item.topics.find((t) => t.id === topicFilter)
      if (found) return found.name
    }
    return topicFilter.replace(/^name:/, '')
  }, [items, topicFilter])

  const filtered = useMemo(() => items.filter((item) => {
    if (sourceFilter === 'exam' && item.source_kind !== 'exam') return false
    if (sourceFilter === 'work' && item.source_kind === 'exam') return false
    if (chapterFilter && !item.chapters.some((ch) => ch.id === chapterFilter)) return false
    if (causeFilter && causeKeyOf(item) !== causeFilter) return false
    if (pitfallFilter && !item.pitfalls.includes(pitfallFilter)) return false
    if (topicFilter && !item.topics.some((t) => t.id === topicFilter)) return false
    if (masteryFilter !== 'all' && item.mastery_status !== masteryFilter) return false
    if (stubbornOnly && !item.stubborn) return false
    return true
  }), [items, sourceFilter, chapterFilter, causeFilter, pitfallFilter, topicFilter, masteryFilter, stubbornOnly])

  const selectedItems = useMemo(
    () => items.filter((item) => selectedKeys.includes(mistakeKey(item))),
    [items, selectedKeys],
  )

  const stats = useMemo(() => ({
    total: items.length,
    todo: items.filter((i) => i.mastery_status === 'todo').length,
    corrected: items.filter((i) => i.mastery_status === 'corrected').length,
    mastered: items.filter((i) => i.mastery_status === 'mastered').length,
  }), [items])

  function toggleSelect(item: MistakeItem) {
    const key = mistakeKey(item)
    setSelectedKeys((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]))
  }

  function smartPickTopSix() {
    const candidates = items
      .filter((item) => item.mastery_status !== 'mastered')
      .sort((a, b) => Number(b.stubborn) - Number(a.stubborn) || b.days_open - a.days_open)
      .slice(0, 6)
    setSelectedKeys(candidates.map(mistakeKey))
    if (candidates.length === 0) toast.info('当前没有未攻克的错题')
    else toast.success(`已自动勾选 ${candidates.length} 道优先重做错题`)
  }

  async function updateMastery(item: MistakeItem, nextStatus: MasteryStatus) {
    const key = mistakeKey(item)
    if (item.mastery_status === nextStatus || savingKey === key) return
    const prevStatus = item.mastery_status
    setSavingKey(key)
    setState((prev) => ({
      ...prev,
      items: prev.items?.map((row) =>
        mistakeKey(row) === key
          ? {
              ...row,
              mastery_status: nextStatus,
              corrected: nextStatus !== 'todo',
              stubborn: nextStatus === 'mastered' ? false : row.stubborn,
            }
          : row,
      ),
    }))
    try {
      await setMistakeMasteryStatus(studentId, item.work_id, item.index, nextStatus)
      toast.success(nextStatus === 'mastered' ? '已复验销账为「已攻克」' : nextStatus === 'corrected' ? '已标为「已订正·待复验」' : '已重开为「待重做」')
    } catch (error) {
      setState((prev) => ({
        ...prev,
        items: prev.items?.map((row) =>
          mistakeKey(row) === key
            ? { ...row, mastery_status: prevStatus, corrected: prevStatus !== 'todo' }
            : row,
        ),
      }))
      toast.error(gradingErrorMessage(error, '更新消错状态失败，请重试'))
    } finally {
      setSavingKey(null)
    }
  }

  async function openOriginalPhoto(item: MistakeItem) {
    const startPage = item.page ?? 1
    setViewer({
      workId: item.work_id,
      title: item.work_title || SOURCE_LABEL[item.source_kind],
      page: startPage,
      loading: true,
    })
    try {
      const controller = new AbortController()
      const pages = await storedPages(studentId, item.work_id, controller.signal)
      const clampedPage = Math.min(Math.max(1, startPage), Math.max(1, pages.length))
      setViewer({
        workId: item.work_id,
        title: item.work_title || SOURCE_LABEL[item.source_kind],
        page: clampedPage,
        pages,
        loading: false,
      })
    } catch (error) {
      setViewer({
        workId: item.work_id,
        title: item.work_title || SOURCE_LABEL[item.source_kind],
        page: startPage,
        loading: false,
        error: gradingErrorMessage(error, '原卷照片加载失败，请重试。'),
      })
    }
  }

  async function handleCreateRedoTask() {
    if (selectedItems.length === 0 || creatingRedoTask || redoTaskCreated) return
    setCreatingRedoTask(true)
    try {
      const due = new Date()
      due.setDate(due.getDate() + 7)
      await saveTask(studentId, {
        title: `${studentName} · 错题重做巩固卷（${selectedItems.length}题）`.slice(0, 300),
        subject: '数学',
        due_date: localDate(due),
        status: 'pending',
        review_correct: null,
        review_total: null,
        source_mistakes: selectedItems.map((item) => ({
          work_id: item.work_id,
          index: item.index,
          number: item.number,
        })),
      })
      setRedoTaskCreated(true)
      toast.success(`已创建并绑定 ${selectedItems.length} 道原错题的重做任务，学生交回后可自动复验销账`)
    } catch (error) {
      toast.error(gradingErrorMessage(error, '创建重做任务失败，请重试'))
    } finally {
      setCreatingRedoTask(false)
    }
  }

  if (printMode) {
    const estimatedMinutes = Math.max(15, selectedItems.length * 5)
    return (
      <div className={styles.stack}>
        <div className={`${styles.card} ${styles.noPrint}`}>
          <div className={styles.toolbar}>
            <button type="button" className={styles.secondaryBtn} onClick={() => setPrintMode(false)}>
              <ArrowLeft size={14} aria-hidden />
              返回错题本
            </button>
            <div className={styles.actions}>
              <label className={styles.checkboxLabel}>
                <input
                  type="checkbox"
                  checked={includeAnswers}
                  onChange={(e) => setIncludeAnswers(e.target.checked)}
                />
                附带自查解析页
              </label>
              <button
                type="button"
                className={styles.secondaryBtn}
                disabled={creatingRedoTask || redoTaskCreated || selectedItems.length === 0}
                onClick={() => void handleCreateRedoTask()}
              >
                {redoTaskCreated
                  ? '已绑定重做任务'
                  : creatingRedoTask
                    ? '正在创建任务…'
                    : `同步建重做跟进任务（绑定这 ${selectedItems.length} 题）`}
              </button>
              <button type="button" className={styles.primaryBtn} onClick={() => window.print()}>
                <Printer size={14} aria-hidden />
                打印 / 另存为 PDF
              </button>
            </div>
          </div>
        </div>

        <article className={styles.paperSheet} aria-label={`${studentName}错题重做巩固卷`}>
          <header className={styles.paperHeader}>
            <h2 className={styles.paperTitle}>{studentName} · 错题重做巩固卷</h2>
            <p className={styles.paperMeta}>
              日期：{localDate()} · 题量：{selectedItems.length} 题 · 建议限时：{estimatedMinutes} 分钟 · 独立完成，不翻看原答卷
            </p>
          </header>

          {selectedItems.map((item, idx) => (
            <section key={mistakeKey(item)} className={styles.paperQuestion}>
              <div className={styles.paperQuestionHead}>
                {idx + 1}. 【来源：{item.work_title || SOURCE_LABEL[item.source_kind]} 第 {item.number} 题】
              </div>
              <div className={styles.paperStem}>
                <GradingMathText text={item.stem} emptyText="（原题题干为空，请对照原卷）" />
              </div>
              {renderMistakeFigures(item)}
              {(!item.question_id || !(item.stem_figures?.length)) && item.photos && (
                <p className={styles.photoHint}>提示：本题来自学生手拍原卷，含图形时请对照原卷第 {item.page ?? 1} 页（可能含学生原笔迹）。</p>
              )}
              <div className={styles.workSpace} aria-hidden="true" />
            </section>
          ))}

          {includeAnswers && (
            <section className={styles.answerSection}>
              <header className={styles.paperHeader}>
                <h3 className={styles.paperTitle}>参考答案与避坑提示（独立完成后对照）</h3>
              </header>
              {selectedItems.map((item, idx) => (
                <div key={`ans:${mistakeKey(item)}`} className={styles.answerItem}>
                  <p>
                    <strong>第 {idx + 1} 题</strong>
                    {item.error_cause ? ` · 原错因：${ERROR_CAUSE_LABEL[item.error_cause]}` : ''}
                    {item.pitfalls.length > 0 ? ` · 易错点：${item.pitfalls.join('、')}` : ''}
                  </p>
                  <div>
                    <strong>参考答案：</strong>
                    <GradingMathText text={item.reference} emptyText="暂无参考答案" />
                  </div>
                  {item.advice && (
                    <div>
                      <strong>改进建议：</strong>
                      <GradingMathText text={item.advice} emptyText="" />
                    </div>
                  )}
                </div>
              ))}
            </section>
          )}
        </article>
      </div>
    )
  }

  return (
    <div className={styles.stack}>
      <section className={`${styles.card} ${styles.noPrint}`}>
        <div className={styles.toolbar}>
          <div>
            <h2 className={styles.title}>错题本与 A4 重做巩固卷</h2>
          </div>
          <div className={styles.actions}>
            <button type="button" className={styles.secondaryBtn} onClick={smartPickTopSix} disabled={items.length === 0}>
              <Sparkles size={14} aria-hidden />
              智能选中前 6 道顽固错题
            </button>
            {selectedKeys.length > 0 && (
              <button type="button" className={styles.ghostBtn} onClick={() => setSelectedKeys([])}>
                清空勾选
              </button>
            )}
            <button
              type="button"
              className={styles.primaryBtn}
              disabled={selectedItems.length === 0}
              onClick={() => setPrintMode(true)}
            >
              <Printer size={14} aria-hidden />
              预览 / 打印重做卷（已选 {selectedItems.length} 题）
            </button>
          </div>
        </div>

        {selectedItems.length > 8 && (
          <p className={styles.warnBanner}>
            当前已勾选 {selectedItems.length} 题。建议单次纸笔重做控制在 6–8 题（约 30 分钟），更容易真正消化。
          </p>
        )}

        <div className={styles.filters} role="group" aria-label="错题筛选条件">
          <select className={styles.select} aria-label="来源" value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value as 'all' | 'exam' | 'work')}>
            <option value="all">全部来源</option>
            <option value="exam">仅正式考试</option>
            <option value="work">仅日常作业/测试</option>
          </select>

          <select className={styles.select} aria-label="章节" value={chapterFilter}
            onChange={(e) => setChapterFilter(e.target.value)}>
            <option value="">全部章节</option>
            {chapters.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select>

          <select className={styles.select} aria-label="错因" value={causeFilter}
            onChange={(e) => setCauseFilter(e.target.value)}>
            <option value="">全部错因</option>
            {ERROR_CAUSES.map((cause) => <option key={cause} value={cause}>{ERROR_CAUSE_LABEL[cause]}</option>)}
            <option value="blank">未作答</option>
            <option value="none">未分类</option>
          </select>

          <select className={styles.select} aria-label="易错点" value={pitfallFilter}
            onChange={(e) => setPitfallFilter(e.target.value)}>
            <option value="">全部易错点</option>
            {pitfalls.map((p) => <option key={p} value={p}>{p}</option>)}
          </select>

          <select className={styles.select} aria-label="消错状态" value={masteryFilter}
            onChange={(e) => setMasteryFilter(e.target.value as 'all' | MasteryStatus)}>
            <option value="todo">待重做</option>
            <option value="corrected">已订正·待复验</option>
            <option value="mastered">已攻克</option>
            <option value="all">全部状态</option>
          </select>

          <label className={styles.checkboxLabel}>
            <input type="checkbox" checked={stubbornOnly} onChange={(e) => setStubbornOnly(e.target.checked)} />
            仅看顽固错题
          </label>
        </div>

        <div className={styles.summaryRow}>
          <span>
            当前匹配 <strong>{filtered.length}</strong> 题 · 全库错题 {stats.total} 题（待重做 {stats.todo} · 待复验 {stats.corrected} · 已攻克 {stats.mastered}）
          </span>
          <div className={styles.chips}>
            {activeTopicName && (
              <button type="button" className={styles.activeFilterChip} onClick={() => setTopicFilter('')}>
                知识点：{activeTopicName} <X size={12} aria-hidden />
              </button>
            )}
            <button type="button" className={styles.ghostBtn} onClick={onBack}>返回总览</button>
          </div>
        </div>
      </section>

      {state.error ? (
        <section className={styles.card}><p role="alert" className={styles.warnBanner}>{state.error}</p></section>
      ) : !state.items ? (
        <section className={styles.card}><p role="status" className={styles.emptyNotice}>正在加载错题本…</p></section>
      ) : filtered.length === 0 ? (
        <section className={styles.card}>
          <p className={styles.emptyNotice}>
            {items.length === 0 ? '暂无错题记录。发布学生作业或确认正式考试批改后，错题会自动汇入此处。' : '当前筛选条件下没有错题。'}
          </p>
        </section>
      ) : (
        <div className={styles.mistakeList}>
          {filtered.map((item) => {
            const key = mistakeKey(item)
            const checked = selectedKeys.includes(key)
            const cardTone = item.mastery_status === 'mastered'
              ? styles.mistakeCardMastered
              : item.mastery_status === 'corrected'
                ? styles.mistakeCardCorrected
                : ''
            return (
              <article key={key} className={`${styles.mistakeCard} ${cardTone}`}>
                <div className={styles.cardHead}>
                  <div className={styles.cardTitleGroup}>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleSelect(item)}
                      aria-label={`勾选第 ${item.number} 题加入重做卷`}
                    />
                    <span className={styles.sourceTag}>{SOURCE_LABEL[item.source_kind]}</span>
                    <span>{item.work_date} · {item.work_title || SOURCE_LABEL[item.source_kind]} · 第 {item.number} 题</span>
                    {(item.fail_count ?? 0) > 0 && (
                      <span className={styles.repeatFailTag}>二刷仍错 ×{item.fail_count}</span>
                    )}
                    {item.stubborn && <span className={styles.stubbornTag}>顽固 · 已暴露 {item.days_open} 天</span>}
                  </div>
                  <div className={styles.chips}>
                    <span className={`${styles.chip} ${item.status === 'partial' ? styles.chipWarn : styles.chipBad}`}>
                      {STATUS_LABEL[item.status]}
                      {item.score !== null && item.full_score !== null ? ` ${item.score}/${item.full_score} 分` : ''}
                    </span>
                    {item.error_cause && (
                      <span className={`${styles.chip} ${styles.chipBad}`}>
                        错因：{ERROR_CAUSE_LABEL[item.error_cause]}
                      </span>
                    )}
                    {item.pitfalls.map((p) => (
                      <span key={p} className={`${styles.chip} ${styles.chipWarn}`}>易错：{p}</span>
                    ))}
                    {item.topics.map((t) => (
                      <span key={t.id} className={styles.chip}>{t.name}</span>
                    ))}
                  </div>
                </div>

                <div className={styles.stemBlock}>
                  <GradingMathText text={item.stem} emptyText="（未提取到题干）" />
                  {renderMistakeFigures(item)}
                </div>

                <div className={styles.detailGrid}>
                  <div>
                    <span className={styles.detailLabel}>学生原答</span>
                    <GradingMathText text={item.answer} emptyText="（未作答）" />
                  </div>
                  <div>
                    <span className={styles.detailLabel}>参考答案</span>
                    <GradingMathText text={item.reference} emptyText="暂无参考答案" />
                  </div>
                  <div>
                    <span className={styles.detailLabel}>问题与改进</span>
                    <GradingMathText text={[item.diagnosis, item.advice].filter(Boolean).join(' ')} emptyText="暂无诊断" />
                  </div>
                </div>

                <div className={styles.cardFooter}>
                  <div style={{ display: 'inline-flex', flexWrap: 'wrap', alignItems: 'center', gap: 10 }}>
                    <span style={{ fontSize: 12, color: '#7b889b', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                      {item.mastery_status === 'mastered' && <CheckCircle2 size={14} color="#1e8e63" aria-hidden />}
                      {item.mastery_status === 'mastered' ? '已由老师复验销账' : item.mastery_status === 'corrected' ? '已订正，待重做卷或新题复验' : '尚未订正消化'}
                    </span>
                    {item.photos && (
                      <button
                        type="button"
                        className={styles.ghostBtn}
                        onClick={() => void openOriginalPhoto(item)}
                      >
                        <ImageIcon size={13} aria-hidden />
                        对照原卷第 {item.page ?? 1} 页
                      </button>
                    )}
                  </div>
                  <div className={styles.statusSegment} role="group" aria-label={`第 ${item.number} 题消错状态`}>
                    {MASTERY_OPTIONS.map(([value, label]) => {
                      const active = item.mastery_status === value
                      const activeClass = value === 'mastered'
                        ? styles.statusBtnMastered
                        : value === 'corrected'
                          ? styles.statusBtnCorrected
                          : styles.statusBtnTodo
                      return (
                        <button
                          key={value}
                          type="button"
                          aria-pressed={active}
                          disabled={savingKey === key}
                          onClick={() => void updateMastery(item, value)}
                          className={`${styles.statusBtn} ${active ? activeClass : ''}`}
                        >
                          {label}
                        </button>
                      )
                    })}
                  </div>
                </div>
              </article>
            )
          })}
        </div>
      )}

      {viewer && (
        <div className={styles.viewerOverlay} role="dialog" aria-modal="true" aria-label="原卷照片对照">
          <div className={styles.viewerPanel}>
            <div className={styles.viewerBar}>
              <strong>{viewer.title} · 第 {viewer.page} 页</strong>
              <div className={styles.actions}>
                {viewer.pages && viewer.pages.length > 1 && (
                  <>
                    <button
                      type="button"
                      className={styles.ghostBtn}
                      disabled={viewer.page <= 1}
                      onClick={() => setViewer((prev) => (prev ? { ...prev, page: prev.page - 1 } : null))}
                    >
                      上一页
                    </button>
                    <button
                      type="button"
                      className={styles.ghostBtn}
                      disabled={viewer.page >= viewer.pages.length}
                      onClick={() => setViewer((prev) => (prev ? { ...prev, page: prev.page + 1 } : null))}
                    >
                      下一页
                    </button>
                  </>
                )}
                <button type="button" className={styles.secondaryBtn} onClick={() => setViewer(null)}>
                  关闭
                </button>
              </div>
            </div>
            <div className={styles.viewerBody}>
              {viewer.loading ? (
                <p role="status" className={styles.emptyNotice}>正在加载原卷照片…</p>
              ) : viewer.error ? (
                <p role="alert" className={styles.warnBanner}>{viewer.error}</p>
              ) : viewer.pages && viewer.pages[viewer.page - 1] ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={viewer.pages[viewer.page - 1]}
                  alt={`${viewer.title} 第 ${viewer.page} 页原卷`}
                  className={styles.viewerImage}
                />
              ) : (
                <p className={styles.emptyNotice}>未找到对应页原卷照片。</p>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
