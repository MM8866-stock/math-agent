/** 试卷详情的只读试评层。仅展示当前试卷接口返回的试评，不另按题号或题目 ID 关联。 */
import { useId, useRef, useState, type ReactNode } from 'react'
import { ChevronDown, ChevronLeft, ChevronRight } from 'lucide-react'

import { QuestionContent, QuestionFigures, QuestionOptions, optionEntries, questionFigures } from '@/components/QuestionContent'
import { API_BASE_URL, type PaperQuestionDto, type QuestionFigureDto } from '@/lib/api'
import { isOptionLabel } from '@/lib/question-options'
import styles from './PaperPilot.module.css'

type Topic = { name: string; note: string }
type Dimension = {
  key: string
  name: string
  level: string | null
  score: number | null
  max_score: number
  note: string
  evidence_ref: string
}

export interface PaperPilotSolution {
  n: number
  batch: string
  version: number
  answer: string
  entry: string
  steps: string[]
  verification: string
  pitfall: string
  recheck: string
  knowledge: (Topic & { role: string })[]
  methods: Topic[]
  difficulty: Dimension[]
  score: number | null
  correction: { title: string; problem: string; fix: string; explanation: string; verification: string } | null
  review_owner: string | null
  review_reasons: string[]
  options_json: unknown
  answer_text: string | null
  solution_text: string | null
  figures: QuestionFigureDto[]
}

type PaperRow = PaperQuestionDto & { pilot_solution?: PaperPilotSolution | null }

function occurrence(row: PaperRow) {
  return `${row.question_id}:${row.source_order}`
}

function position(row: PaperRow) {
  return row.question_no ? `原卷题号 ${row.question_no}` : `卷内顺序 ${row.source_order}`
}

/** 按本卷出现位置而非正式题 ID 导航。同一正式题可以对应不同题号、原解和链接。 */
export function PaperPilotList({ items, children }: {
  items: PaperRow[]
  children: (row: PaperRow) => ReactNode
}) {
  const [selected, setSelected] = useState('')
  const nav = useRef<HTMLElement>(null)
  const pilots = items.filter((row) => row.pilot_solution)
  const index = pilots.findIndex((row) => occurrence(row) === selected)
  const focused = index >= 0
  const rows = focused ? [pilots[index]] : items
  const move = (value: string) => {
    setSelected(value)
    nav.current?.scrollIntoView?.({ block: 'start' })
  }
  const navigation = focused && pilots.length > 1 ? (
    <div className={styles.pager}>
      <button type="button" aria-label="上一道试评题" disabled={index === 0} onClick={() => move(occurrence(pilots[index - 1]))}>
        <ChevronLeft size={16} />上一题
      </button>
      <span aria-live="polite">{index + 1} / {pilots.length}</span>
      <button type="button" aria-label="下一道试评题" disabled={index === pilots.length - 1} onClick={() => move(occurrence(pilots[index + 1]))}>
        下一题<ChevronRight size={16} />
      </button>
    </div>
  ) : null

  return (
    <>
      {pilots.length > 0 && (
        <nav ref={nav} aria-label="试评题导航" className={styles.toolbar}>
          <div className={styles.controls}>
            <button type="button" aria-pressed={focused} className={styles.mode}
              onClick={() => move(focused ? '' : occurrence(pilots[0]))}>
              {focused ? '返回全部题目' : `只看试评 · ${pilots.length} 题`}
            </button>
            <select aria-label="跳到试评题号" value={focused ? selected : ''} onChange={(event) => move(event.target.value)}>
              <option value="">全部题目</option>
              {pilots.map((row) => (
                <option key={occurrence(row)} value={occurrence(row)}>
                  {[position(row), row.pilot_solution?.review_owner, row.pilot_solution?.correction && '解析已修订'].filter(Boolean).join(' · ')}
                </option>
              ))}
            </select>
          </div>
          {navigation ?? <span className={styles.hint}>试评仅供参考，不替代正式题解</span>}
        </nav>
      )}
      <ol className="space-y-3">
        {rows.map((row) => (
          <li key={occurrence(row)} className={row.pilot_solution ? styles.card : 'rounded-lg border border-slate-200 p-4'}>
            {children(row)}
            {row.pilot_solution && (
              <PilotCard key={focused ? 'focused' : 'list'} questionId={row.question_id} pilot={row.pilot_solution} focused={focused} />
            )}
          </li>
        ))}
      </ol>
    </>
  )
}

function PilotCard({ questionId, pilot, focused }: {
  questionId: string
  pilot: PaperPilotSolution
  focused: boolean
}) {
  const [open, setOpen] = useState(focused)
  const id = useId()
  const { review_owner: owner, correction, review_reasons: reasons } = pilot
  // 与 QuestionOptions 使用相同的标签解析规则。仅显示唯一匹配的绑定，绝不按位置猜图。
  const labels = optionEntries(pilot.options_json).map(([label]) => label)
  const unbound: QuestionFigureDto[] = []
  const figures = pilot.figures.filter((figure) => {
    if (figure.duplicate_of) return false
    const label = figure.option_label
    if (label == null) return true
    if (figure.role === 'stem' && isOptionLabel(label) && labels.filter((key) => key === label).length === 1) return true
    unbound.push({ ...figure, role: null })
    return false
  })
  const stemFigures = figures.filter((figure) => figure.role === 'stem')
  const unclassified = questionFigures(figures).some((figure) => !figure.role)
  const resolveUrl = ({ artifactId }: { artifactId: string }) =>
    `${API_BASE_URL}/questions/${encodeURIComponent(questionId)}/figures/${encodeURIComponent(artifactId)}`
  const catalogGap = owner === '目录缺项'

  return (
    <div className={styles.pilot}>
      <QuestionFigures value={stemFigures} role="stem" label="题干配图" imageLabel="题干配图" resolveUrl={resolveUrl} />
      <QuestionOptions value={pilot.options_json} figures={stemFigures} resolveUrl={resolveUrl} />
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
      <div className={styles.banner}>
        <div className={styles.badges}>
          <strong>试评 · 未定稿</strong>
          {correction && <span>解析已修订</span>}
          {owner && <span className={catalogGap ? styles.info : styles.warn}>{owner}</span>}
          <small>{pilot.batch} · 批内序号 {pilot.n} · v{pilot.version}</small>
        </div>
        {reasons.length > 0 && (
          <div className={catalogGap ? styles.notice : styles.alert}>
            {reasons.map((text, i) => <QuestionContent key={i} text={text} />)}
            {catalogGap && <p>仅知识点映射待补，不属于原题问题。</p>}
          </div>
        )}
        <div className={styles.answer}>
          <div>
            <h3>{owner && !catalogGap ? '试评答案 · 原题待核' : '试评答案'}</h3>
            <QuestionContent text={pilot.answer.trim() || '材料不足，暂不能确定答案。'} />
          </div>
          <div className={styles.score}>
            <small>未校准估计分</small>
            {pilot.score == null ? <strong>待核分</strong> : <strong>{pilot.score}<small> / 100</small></strong>}
          </div>
        </div>
        <button type="button" className={styles.expand} aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          {open ? '收起试评详情' : correction ? '查看修订解析与八维依据' : '查看分步解析与八维依据'}
          <ChevronDown aria-hidden size={17} />
        </button>
      </div>
      <div id={id} hidden={!open}>
        {open && (
          <div className={styles.columns}>
            <div className={styles.stack}>
              <PilotExplanation pilot={pilot} id={id} />
              <Original pilot={pilot} figures={figures} resolveUrl={resolveUrl} />
            </div>
            <Evidence pilot={pilot} id={id} />
          </div>
        )}
      </div>
    </div>
  )
}

function Note({ title, text }: { title: string; text: string }) {
  return text.trim() ? <div className={styles.note}><h4>{title}</h4><QuestionContent text={text} /></div> : null
}

function PilotExplanation({ pilot, id }: { pilot: PaperPilotSolution; id: string }) {
  const { correction, entry, steps, verification, pitfall, recheck } = pilot
  return (
    <>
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
      <section className={styles.panel} aria-label="独立解答与验算">
        <h3>独立解答与验算</h3>
        <Note title="切入点" text={entry} />
        {steps.length ? (
          <ol className={styles.steps}>
            {steps.map((text, i) => (
              <li key={i} id={`${id}-step-${i + 1}`}>
                <span>{String(i + 1).padStart(2, '0')}</span>
                <QuestionContent text={text} />
              </li>
            ))}
          </ol>
        ) : <p className={styles.hint}>暂无完整推导，不能据此确认答案。</p>}
        <Note title="验算" text={verification} />
        <Note title="易错点" text={pitfall} />
        {correction ? (
          <details className="mt-4 text-sm">
            <summary className="cursor-pointer font-medium text-teal-800">二次复核记录 · 解析问题已修正</summary>
            <Note title="历史记录，仅供对照" text={recheck} />
          </details>
        ) : <Note title="二次复核" text={recheck} />}
      </section>
    </>
  )
}

function Original({ pilot, figures, resolveUrl }: {
  pilot: PaperPilotSolution
  figures: QuestionFigureDto[]
  resolveUrl: (figure: { artifactId: string }) => string
}) {
  const { answer_text: answer, solution_text: solution } = pilot
  const images = questionFigures(figures).some((figure) => figure.role === 'solution')
  if (!answer?.trim() && !solution?.trim() && !images) {
    return <p className={styles.hint}>未附可核对的题库原答案与解析。独立验算不代表与原解一致。</p>
  }
  return (
    <details className={styles.original}>
      <summary>题库原答案与解析（仅供对照）</summary>
      {answer?.trim() ? <Note title="原答案" text={answer} /> : <p className={styles.hint}>未附原答案</p>}
      {solution?.trim() ? <Note title="原解析" text={solution} /> : <p className={styles.hint}>未附原解析文字</p>}
      <QuestionFigures value={figures} role="solution" label="解析配图" imageLabel="解析配图" resolveUrl={resolveUrl} />
    </details>
  )
}

const roles: Record<string, string> = { core: '核心', auxiliary: '辅助', tool: '工具' }

function Evidence({ pilot, id }: { pilot: PaperPilotSolution; id: string }) {
  const topics = [...pilot.knowledge, ...pilot.methods.map((item) => ({ ...item, role: '方法' }))]
  return (
    <aside className={styles.stack} aria-label="试评依据">
      <section className={styles.panel}>
        <h3>八维难度</h3>
        <p className={styles.hint}>{pilot.score == null ? '证据不足，未知项不计零分，不给出总分。' : '未校准估计分，不代表实际得分率。'}</p>
        {pilot.difficulty.map((dim) => {
          const step = Number(/^step:(\d+)$/.exec(dim.evidence_ref)?.[1])
          return (
            <div className={styles.metric} key={dim.key}>
              <div className={styles.metricHead}>
                <strong>{dim.name}</strong>
                {dim.score != null && dim.max_score > 0 ? <meter aria-label={dim.name} min={0} max={dim.max_score} value={dim.score} /> : <span />}
                <span>{dim.level ?? '待定'}</span>
                <span>{dim.score ?? '—'} / {dim.max_score}</span>
              </div>
              {step > 0 && step <= pilot.steps.length
                ? <a href={`#${id}-step-${step}`}>步骤 {step} ↗</a>
                : dim.evidence_ref && <small>{dim.evidence_ref}</small>}
              <QuestionContent text={dim.note} />
            </div>
          )
        })}
      </section>
      <section className={styles.panel}>
        <h3>知识点与方法</h3>
        {topics.length ? topics.map((item, i) => (
          <div className={styles.topic} key={i}>
            <span>{roles[item.role] ?? item.role}</span>
            <div><QuestionContent text={item.name} className="font-semibold" /><QuestionContent text={item.note} className={styles.hint} /></div>
          </div>
        )) : <p className={styles.hint}>暂无可用标注</p>}
      </section>
    </aside>
  )
}
