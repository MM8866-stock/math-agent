import { QuestionContent } from '@/components/QuestionContent'
import { solutionEntry } from '@/lib/view-models/solution-entry'
import type { ReaderData } from './PaperReaderTypes'
import styles from './PaperReadingCard.module.css'

export function Note({ title, text }: { title: string; text?: string | null }) {
  return text?.trim() ? <section aria-label={title} className={styles.note}><h3>{title}</h3><QuestionContent text={text} /></section> : null
}
interface SolutionContent {
  answer: string
  entry?: string | null
  steps: string[]
  verification?: string | null
  pitfall?: string | null
  aiSolution?: string
  correction?: ReaderData['correction']
}

/** 预览与卷内正式解答使用同一组字段、顺序和公式排版。 */
export function Explanation({ pilot, id, pending }: { pilot: SolutionContent; id: string; pending: boolean }) {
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
      <section aria-label="AI 解答" className={styles.solution}>
        <Note title={pending ? "参考答案 · 待核对" : "参考答案"} text={pilot.answer} />
        <Note title="思路点睛" text={solutionEntry(entry, steps)} />
        {steps.length > 0 && <h3 className="mt-4 text-sm font-semibold">解题步骤</h3>}
        {steps.length ? (
          <ol aria-label="解题步骤" className={styles.steps}>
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
