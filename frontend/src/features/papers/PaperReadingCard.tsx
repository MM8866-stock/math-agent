import type { ReactNode } from 'react'
import { BookOpen, ChartNoAxesColumnIncreasing, ChevronDown } from 'lucide-react'
import { isMatrixV2Dimensions, isMatrixV2Scheme } from '@/lib/view-models/question-metadata'
import { QuestionContent } from '@/components/QuestionContent'
import type { ReaderData } from './PaperReaderTypes'
import styles from './PaperReadingCard.module.css'

function difficultyText(data: ReaderData) {
  if (isMatrixV2Scheme(data.difficultyScheme, data.difficulty)) {
    return isMatrixV2Dimensions(data.difficulty) && data.difficulty.every(dim => dim.level) ? data.difficultyLabel : null
  }
  return null
}

export function ReadingMetadata({ data, id, children }: { data: ReaderData; id: string; children?: ReactNode }) {
  const groups = [
    { label: '核心知识', items: data.knowledge.filter((item) => item.role === 'core'), tone: styles.core },
    { label: '辅助知识', items: data.knowledge.filter((item) => item.role === 'auxiliary'), tone: styles.secondary },
    { label: '其他知识', items: data.knowledge.filter((item) => !['core', 'auxiliary'].includes(item.role)), tone: styles.secondary },
    { label: '解题方法', items: data.methods, tone: styles.method },
  ]
  const matrix = isMatrixV2Scheme(data.difficultyScheme, data.difficulty) && isMatrixV2Dimensions(data.difficulty)
  const grade = difficultyText(data)
  return (
    <aside className={styles.stack} aria-label="知识与难度">
      <section id={`${id}-topics`} className={styles.asideCard}>
        <div className={styles.heading}><h2><BookOpen size={18} />知识点与方法</h2>{data.aiKnowledge && <span className={styles.core}>AI 生成</span>}</div>
        {groups.map(({ label, items, tone }) => items.length > 0 && (
          <div key={label} className={styles.group}>
            <h3>{label}</h3>
            <ul className={styles.chips}>
              {items.map(({ name }, i) => <li key={i}><div className={tone}><QuestionContent text={name} /></div></li>)}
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
          <h2><ChartNoAxesColumnIncreasing size={18} />三维难度</h2>
          {matrix && data.aiDifficulty && <span className={styles.core}>AI 生成</span>}
          {matrix && (grade == null ? <span className={styles.pending}>待定</span> : <strong className={styles.score}>{grade}</strong>)}
        </div>
        {!matrix && <p className={styles.hint}>{data.loading ? '正在加载难度…' : data.error ? '无法加载难度' : '暂无三维评估'}</p>}
        <div className={styles.metrics}>
          {matrix && data.difficulty.map((dim) => {
            const level = dim.level
            const count = Number(/^L([0-4])$/i.exec(level ?? '')?.[1] ?? 0)
            const row = <>
              <span>{dim.name}</span>
              <span className={styles.segments} aria-hidden="true">{[1, 2, 3, 4].map((i) => <i key={i} data-filled={i <= count} />)}</span>
              <strong className={level ? styles.level : styles.unknown}>{level ?? '待定'}</strong>
            </>
            return dim.note.trim() ? (
              <details className={styles.metric} key={dim.key}>
                <summary>{row}<ChevronDown size={15} /></summary>
                <div className={styles.metricDetail}><QuestionContent text={dim.note} /></div>
              </details>
            ) : <div className={styles.metricRow} key={dim.key}>{row}</div>
          })}
        </div>
        {children}
      </section>
    </aside>
  )
}
