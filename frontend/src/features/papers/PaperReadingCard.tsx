import Link from 'next/link'
import { useId, useRef, useState } from 'react'
import { BookOpen, ChartNoAxesColumnIncreasing, ChevronDown, Copy, FileText, RefreshCw, Sparkles, X } from 'lucide-react'
import { toast } from 'sonner'

import { isMatrixV2Dimensions, isMatrixV2Scheme } from '@/lib/view-models/question-metadata'
import { solutionEntry } from '@/lib/view-models/solution-entry'
import { FigureImage, QuestionContent, QuestionFigures, QuestionOptions, optionEntries, questionFigures } from '@/components/QuestionContent'
import { API_BASE_URL, type QuestionFigureDto } from '@/lib/api'
import { isOptionLabel } from '@/lib/question-options'
import { questionTypeLabel } from '@/lib/view-models/questions'
import type { ReaderData, ReaderRow } from './PaperReaderTypes'
import styles from './PaperReadingCard.module.css'

type Props = {
  row: ReaderRow
  data: ReaderData
  paperTitle: string
  detailHref: string
  onGenerate: (kind: 'solution' | 'metadata') => void
}
type Mode = 'ai' | 'original' | 'compare'

function difficultyText(data: ReaderData) {
  if (isMatrixV2Scheme(data.difficultyScheme, data.difficulty)) {
    return isMatrixV2Dimensions(data.difficulty) && data.difficulty.every(dim => dim.level) ? data.difficultyLabel : null
  }
  return data.difficulty.some(dim => dim.score == null || !dim.level) ? null : data.score
}

function splitFigures(data: ReaderData) {
  // 与 QuestionOptions 使用相同的标签解析规则。仅显示唯一匹配的绑定，绝不按位置猜图。
  const labels = optionEntries(data.options_json).map(([label]) => label)
  const unbound: QuestionFigureDto[] = []
  const figures = data.figures.filter((figure) => {
    if (figure.duplicate_of) return false
    const label = figure.option_label
    if (label == null) return true
    if (figure.role === 'stem' && isOptionLabel(label) && labels.filter((key) => key === label).length === 1) return true
    unbound.push({ ...figure, role: null })
    return false
  })
  const stemFigures = figures.filter((figure) => figure.role === 'stem')
  const unclassified = questionFigures(figures).some((figure) => !figure.role)

  return { figures, stemFigures, unbound, unclassified }
}

export function PaperReadingCard({ row, data, paperTitle, detailHref, onGenerate }: Props) {
  const id = useId()
  const [selection, setSelection] = useState<Mode>()
  const [zoom, setZoom] = useState<{ src: string; alt: string }>()
  const dialog = useRef<HTMLDialogElement>(null)
  const { figures, stemFigures, unbound, unclassified } = splitFigures(data)
  const resolveUrl = ({ artifactId }: { artifactId: string }) =>
    `${API_BASE_URL}/questions/${encodeURIComponent(row.question_id)}/figures/${encodeURIComponent(artifactId)}`
  const catalogGap = data.review_owner === '目录缺项'
  const pending = !catalogGap && Boolean(data.review_owner || data.review_reasons.length)
  const hasAI = Boolean(data.aiSolution?.trim() || data.answer.trim() || data.steps.length || data.correction)
  const sources = ([
    ['answer', '答案'], ['analysis', '思路'], ['solution', '解析'], ['key_point', '要点'],
  ] as const).flatMap(([key, label]) => {
    const text = data[`${key}_text`]
    const source = data.provenance?.[key]?.source
    if (!text?.trim() || source === 'ai_generated') return []
    const origin = source === 'original' ? '原卷' : source === 'human' ? '人工编辑' : '来源未标注'
    return [{ title: `${label} · ${origin}`, text, source }]
  })
  const hasOriginal = Boolean(sources.length || data.originalImage || figures.some((figure) => figure.role === 'solution'))
  const sourceTab = sources.some(({ source }) => source !== 'original') ? '题库解析' : '原卷解析'
  const mode = selection ?? (!hasAI && hasOriginal ? 'original' : 'ai')
  const primary = data.knowledge.find((item) => item.role === 'core')
  const generate = hasAI ? '重新生成' : '生成'

  async function copy() {
    const options = optionEntries(data.options_json).map(([key, text]) => `${key}. ${text}`)
    try {
      await navigator.clipboard.writeText([row.stem_text, ...options].join('\n'))
      toast.success((figures.length || unbound.length) ? '已复制题目文字，未包含配图' : '已复制题目')
    } catch {
      toast.error('复制失败，请手动选择题目文字复制')
    }
  }

  function jump(step: number) {
    if (mode === 'original') setSelection('ai')
    requestAnimationFrame(() => {
      const target = document.getElementById(`${id}-step-${step}`)
      target?.focus({ preventScroll: true })
      target?.scrollIntoView?.({ block: 'center' })
    })
  }

  return (
    <div className={styles.layout}>
      <div className={styles.stack} onLoadCapture={(event) => {
        const image = event.target
        if (image instanceof HTMLImageElement) {
          image.tabIndex = 0
          image.setAttribute('role', 'button')
          image.setAttribute('aria-label', `放大${image.alt}`)
        }
      }} onKeyDown={(event) => {
        if (event.target instanceof HTMLImageElement && ['Enter', ' '].includes(event.key)) {
          event.preventDefault()
          event.target.click()
        }
      }} onClickCapture={(event) => {
        const image = event.target
        if (image instanceof HTMLImageElement) {
          setZoom({ src: image.src, alt: image.alt })
          dialog.current?.showModal()
        }
      }}>
        <section className={styles.question} aria-label="题目">
          <div className={styles.heading}>
            <h2>{row.question_no ? `第 ${row.question_no} 题` : `卷内顺序 ${row.source_order}`}</h2>
            <span className={styles.type}>{questionTypeLabel(row.question_type)}</span>
            {pending && <span className={styles.pending}>待核对</span>}
            {data.correction && <span className={styles.core}>解析已修订</span>}
            <button type="button" className={styles.copy} disabled={data.loading} onClick={copy}><Copy size={15} />复制题目</button>
          </div>
          <div className={styles.source}><FileText size={14} /><span>{paperTitle}</span><Link href={detailHref}>查看详情</Link></div>
          <QuestionContent text={row.stem_text} className={styles.stem} />
          <QuestionFigures value={stemFigures} role="stem" label="题干配图" imageLabel="题干配图" resolveUrl={resolveUrl} />
          <QuestionOptions value={data.options_json} figures={stemFigures} resolveUrl={resolveUrl} />
          {unbound.length > 0 && (
            <div className={styles.alert}>
              <strong>选项归属待确认</strong>
              <QuestionFigures value={unbound} role="unclassified" label="待确认选项配图" imageLabel="待确认选项配图" resolveUrl={resolveUrl}
                renderFigureInfo={({ optionLabel }) => optionLabel && <small>原标注：选项 {optionLabel}</small>} />
            </div>
          )}
          {unclassified && (
            <div className={styles.alert}>
              以下配图归属待确认，请对照原卷。
              <QuestionFigures value={figures} role="unclassified" label="未分类配图" imageLabel="未分类配图" resolveUrl={resolveUrl} />
            </div>
          )}
          {data.loading && <p role="status">正在加载选项、配图与解析…</p>}
          {data.error && <p role="alert" className={styles.alert}>{data.error}</p>}
          {(data.review_owner || data.review_reasons.length > 0) && (
            <div className={catalogGap ? styles.info : styles.alert}>
              <strong>{data.review_owner}</strong>
              {data.review_reasons.map((text, i) => <QuestionContent key={i} text={text} />)}
              {catalogGap && <p>仅知识点映射待补，不属于原题问题。</p>}
            </div>
          )}
          <nav className={styles.quick} aria-label="本题快捷跳转">
            <a href={`#${id}-topics`} className={styles.core}>{primary ? <QuestionContent text={primary.name} /> : '知识点与方法'}</a>
            <a href={`#${id}-difficulty`}>难度 {difficultyText(data) ?? '待定'}<ChevronDown size={16} /></a>
          </nav>
        </section>
        <section aria-label="解答与解析">
          <div className={styles.tabs}>
            <button type="button" aria-pressed={mode === 'ai'} onClick={() => setSelection('ai')}><Sparkles size={17} />AI 解答</button>
            <button type="button" aria-pressed={mode === 'original'} onClick={() => setSelection('original')}>
              <BookOpen size={17} />{sourceTab}{!data.originalLoading && !hasOriginal && !data.loading && !data.originalError && !data.error && <small>未收录</small>}
            </button>
            {hasAI && hasOriginal && <button type="button" aria-pressed={mode === 'compare'} onClick={() => setSelection('compare')}>对照</button>}
            <button type="button" disabled={data.loading} className={styles.generate} aria-label={`${generate}解答`} onClick={() => onGenerate('solution')}>
              <RefreshCw size={14} /><span>{generate}<span className={styles.long}>解答</span></span>
            </button>
          </div>
          <div className={mode === 'compare' ? styles.compare : styles.body}>
            {mode !== 'original' && (hasAI ? <Explanation pilot={data} id={id} pending={pending} /> : (
              <p>{data.loading ? '正在加载解答…' : data.error ? '无法加载 AI 解答' : '暂无 AI 解答'}</p>
            ))}
            {mode !== 'ai' && <section aria-label={sourceTab}>
              {data.originalLoading && <p role="status">正在加载原卷解析图…</p>}
              {!hasOriginal && !data.originalLoading && !data.originalError && <p>{data.loading ? '正在加载原卷解析…' : data.error ? '无法加载原卷解析' : '未收录原卷答案与解析'}</p>}
              {sources.map(({ title, text }) => <Note key={title} title={title} text={text} />)}
              <QuestionFigures value={figures} role="solution" label="解析配图" imageLabel="解析配图" resolveUrl={resolveUrl} />
              {data.originalImage && <FigureImage src={data.originalImage} alt="原卷解析原图" className="mt-4 w-full" />}
              {data.originalError && <p role="alert" className={styles.alert}>{data.originalError}</p>}
            </section>}
          </div>
        </section>

      </div>
      <Evidence data={data} id={id} jump={row.pilot_solution && !data.formalDifficulty ? jump : undefined} onGenerate={onGenerate} />
      <dialog ref={dialog} aria-label="查看大图" className={styles.dialog} onClose={() => setZoom(undefined)}>
        <button type="button" onClick={() => dialog.current?.close()}><X size={18} />关闭</button>
        {zoom && <FigureImage {...zoom} className="w-full" />}
      </dialog>
    </div>
  )
}

function Note({ title, text }: { title: string; text?: string | null }) {
  return text?.trim() ? <div className={styles.note}><h3>{title}</h3><QuestionContent text={text} /></div> : null
}
function Explanation({ pilot, id, pending }: { pilot: ReaderData; id: string; pending: boolean }) {
  const { correction, entry, steps, verification, pitfall } = pilot
  return (
    <div>
      {correction && (
        <section className={styles.revised} aria-label="修订解析">
          <h3>修订解析</h3>
          <QuestionContent text={correction.title} className="mt-2 font-semibold" />
          <Note title="原解析的问题" text={correction.problem} />
          <Note title="修正方法" text={correction.fix} />
          <QuestionContent text={correction.explanation} className="mt-4" />
          <Note title="修订复算" text={correction.verification} />
        </section>
      )}
      <section aria-label="AI 解答">
        <Note title={pending ? "参考答案 · 待核对" : "参考答案"} text={pilot.answer} />
        <Note title="思路点睛" text={solutionEntry(entry, steps)} />
        {steps.length > 0 && <h3 className="mt-4 text-sm font-semibold">解题步骤</h3>}
        {steps.length ? (
          <ol className={styles.steps}>
            {steps.map((text, i) => (
              <li key={i} tabIndex={-1} id={`${id}-step-${i + 1}`}>
                <span>{i + 1}</span>
                <QuestionContent text={text} />
              </li>
            ))}
          </ol>
        ) : !pilot.aiSolution && <p className={styles.hint}>暂无完整推导，不能据此确认答案。</p>}
        <Note title="验算" text={verification} />
        <Note title="易错点" text={pitfall} />
        <Note title="历史 AI 解答" text={pilot.aiSolution} />
      </section>
    </div>
  )
}

function Evidence({ data, id, jump, onGenerate }: { data: ReaderData; id: string; jump?: (step: number) => void; onGenerate: Props['onGenerate'] }) {
  const groups = [
    { label: '核心知识', items: data.knowledge.filter((item) => item.role === 'core'), tone: styles.core },
    { label: '辅助知识', items: data.knowledge.filter((item) => item.role === 'auxiliary'), tone: styles.secondary },
    { label: '其他知识', items: data.knowledge.filter((item) => !['core', 'auxiliary'].includes(item.role)), tone: styles.secondary },
    { label: '解题方法', items: data.methods, tone: styles.method },
  ]
  const matrix = isMatrixV2Scheme(data.difficultyScheme, data.difficulty)
  const grade = difficultyText(data)
  const unknown = data.difficulty.filter(dim => !dim.level || (!matrix && dim.score == null)).length
  const hasMetadata = Boolean(data.knowledge.length || data.methods.length || data.difficulty.length || data.courseScope)
  return (
    <aside className={styles.stack} aria-label="知识与难度">
      <section id={`${id}-topics`} className={styles.asideCard}>
        <h2><BookOpen size={18} />知识点与方法</h2>
        {groups.map(({ label, items, tone }) => items.length > 0 && (
          <div key={label} className={styles.group}>
            <h3>{label}</h3>
            <ul className={styles.chips}>
              {items.map(({ name, note }, i) => <li key={i}>
                {note.trim() ? <details><summary className={tone}><QuestionContent text={name} /></summary><QuestionContent text={note} className={styles.hint} /></details>
                  : <div className={tone}><QuestionContent text={name} /></div>}
              </li>)}
            </ul>
          </div>
        ))}
        {!data.knowledge.length && !data.methods.length && <p className={styles.hint}>{data.loading ? '正在加载知识点与方法…' : data.error ? '无法加载知识点与方法' : '暂无知识点与方法'}</p>}
        <details className={styles.scope}>
          <summary>课程范围<ChevronDown size={15} /></summary>
          <p className={styles.hint}>{data.courseScope || '暂无课程范围标注'}</p>
        </details>
      </section>
      <section id={`${id}-difficulty`} className={styles.asideCard}>
        <div className={styles.heading}>
          <h2><ChartNoAxesColumnIncreasing size={18} />{matrix ? '三维难度' : data.difficulty.length ? '旧版八维难度' : '难度'}</h2>
          {grade == null ? <span className={styles.pending}>待定</span> : <strong className={styles.score}>{grade}{!matrix && ' / 100'}</strong>}
        </div>
        <p className={styles.hint}>{data.difficulty.length
          ? matrix ? grade == null ? '维度尚未确定，暂不定级' : '按思维与运算查表，再按知识广度调整等级。尚未用作答数据校准。'
            : unknown ? `${unknown} 个维度待核对，暂不计算总分` : data.score == null ? '暂无可用总分' : '估计难度分，不代表实际得分率'
          : data.loading ? '正在加载难度…' : data.error ? '无法加载难度' : '暂无难度标注'}</p>
        <div className={styles.metrics}>
          {data.difficulty.map((dim) => {
            const step = Number(/^step:(\d+)$/.exec(dim.evidence_ref)?.[1])
            const level = matrix || dim.score != null ? dim.level : null
            const count = Number(/^L([0-4])$/i.exec(level ?? '')?.[1] ?? 0)
            const canJump = jump && step > 0 && step <= data.steps.length
            return (
              <details className={styles.metric} key={dim.key}>
                <summary>
                  <span>{dim.name}</span>
                  <span className={styles.segments} aria-hidden="true">{[1, 2, 3, 4].map((i) => <i key={i} data-filled={i <= count} />)}</span>
                  <strong className={level ? styles.level : styles.unknown}>{level ?? '待定'}</strong>
                  <ChevronDown size={15} />
                </summary>
                <div className={styles.metricDetail}>
                  {!matrix && dim.score != null && dim.max_score > 0 && <p>{dim.score} / {dim.max_score}</p>}
                  {canJump ? <a href={`#${id}-step-${step}`} onClick={(e) => { e.preventDefault(); jump?.(step) }}>查看步骤 {step} ↗</a>
                    : dim.evidence_ref && <div>依据：{dim.evidence_ref}</div>}
                  {dim.note.trim() && <QuestionContent text={dim.note} />}
                  {dim.score == null && !dim.note.trim() && !dim.evidence_ref && <p>暂无可用依据。</p>}
                </div>
              </details>
            )
          })}
        </div>
        <button type="button" className={styles.generate} disabled={data.loading} onClick={() => onGenerate('metadata')}><RefreshCw size={14} />{hasMetadata ? '重新生成' : '生成'}难度与知识点</button>
      </section>
    </aside>
  )
}
