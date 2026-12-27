// 模块职责：上海高三六题段历次得分矩阵表、客观/解答分项结构对照与已稳定有效方法证据链。

'use client'

import type { EffectiveStrength, ExamMatrix } from '@/lib/api/learningGrading'

import styles from './ExamMatrixSection.module.css'

function fmt(val: number): string {
  return Number.isInteger(val) ? String(val) : val.toFixed(1)
}

function signed(val: number): string {
  return val > 0 ? `+${fmt(val)}` : fmt(val)
}

export interface ExamMatrixSectionProps {
  matrix: ExamMatrix
  effectiveStrengths?: EffectiveStrength[]
  onOpenPhoto?: (runId: string, title: string, page?: number | null) => void
}

export function ExamMatrixSection({
  matrix,
  effectiveStrengths = [],
  onOpenPhoto,
}: ExamMatrixSectionProps) {
  const { complete_exams: exams, reference_exams: refs, band_matrix: bands, delta_summary: delta } = matrix
  if (exams.length === 0 && refs.length === 0 && effectiveStrengths.length === 0) return null

  return (
    <div className={styles.wrapper}>
      {delta && (
        <div className={styles.deltaBar}>
          <span>
            对照 <strong>{delta.first_name}</strong> 与 <strong>{delta.latest_name}</strong>：
          </span>
          <span>总分 <strong>{signed(delta.total_delta)}</strong> 分</span>
          <span>客观题 <strong>{signed(delta.objective_delta)}</strong> 分</span>
          <span>解答题 <strong>{signed(delta.subjective_delta)}</strong> 分</span>
        </div>
      )}

      {exams.length > 0 && (
        <>
          <h4 className={styles.subTitle}>分项结构对照（客观题 / 解答题）</h4>
          <div className={styles.scroll}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>日期与试卷</th>
                  <th>填空</th>
                  <th>选择</th>
                  <th>客观合计</th>
                  <th>解答合计</th>
                  <th>总分</th>
                </tr>
              </thead>
              <tbody>
                {exams.map((exam) => (
                  <tr key={exam.run_id}>
                    <td>
                      {exam.exam_date.slice(5).replace('-', '.')} {exam.name}
                      {exam.date_estimated && <span className={styles.tagRef}>日期推定</span>}
                    </td>
                    <td>{fmt(exam.fill_score)}</td>
                    <td>{fmt(exam.choice_score)}</td>
                    <td><strong>{fmt(exam.objective_score)}</strong></td>
                    <td>{fmt(exam.subjective_score)}</td>
                    <td><strong>{fmt(exam.total_score)}</strong> / {fmt(exam.total_full)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {bands.length > 0 && (
        <>
          <h4 className={styles.subTitle}>上海高三 6 题段历次得分矩阵</h4>
          <div className={styles.scroll}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>题段（标准满分）</th>
                  {exams.map((exam) => (
                    <th key={exam.run_id}>{exam.name}</th>
                  ))}
                  <th>合计得分率</th>
                </tr>
              </thead>
              <tbody>
                {bands.map((row) => {
                  const rowClass = row.highlight === 'progress'
                    ? styles.rowProgress
                    : row.highlight === 'cliff'
                      ? styles.rowCliff
                      : undefined
                  const cellByRun = new Map(row.per_exam.map((cell) => [cell.run_id, cell]))
                  return (
                    <tr key={row.band} className={rowClass}>
                      <td>
                        {row.label}（{row.standard_full}分）
                        {row.highlight === 'progress' && <span className={styles.tagProgress}>进步明显</span>}
                        {row.highlight === 'cliff' && <span className={styles.tagCliff}>重点突破</span>}
                      </td>
                      {exams.map((exam) => {
                        const cell = cellByRun.get(exam.run_id)
                        return <td key={exam.run_id}>{cell ? fmt(cell.score) : '—'}</td>
                      })}
                      <td><strong>{fmt(row.aggregate_rate)}%</strong></td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </>
      )}

      {refs.length > 0 && (
        <p className={styles.refNote}>
          另有 {refs.length} 份局部批注或无总分参考卷（不计入主曲线与题段均值）：
          {refs.map((item) => `${item.name}${item.estimated_score !== null ? `（参考 ${fmt(item.estimated_score)} 分）` : ''}`).join('；')}
        </p>
      )}

      {effectiveStrengths.length > 0 && (
        <>
          <h4 className={styles.subTitle}>已稳定有效方法（建议减少重复训练）</h4>
          <div className={styles.strengthGrid}>
            {effectiveStrengths.map((item) => (
              <div key={item.id ?? `str:${item.name}`} className={styles.strengthCard}>
                <span className={styles.strengthName}>
                  {item.name} · {item.status === 'improving' ? '正在好转' : '已稳住'}
                </span>
                {item.evidence.length > 0 && (
                  <div className={styles.evList}>
                    {item.evidence.map((ev) => (
                      ev.has_photos && onOpenPhoto ? (
                        <button
                          key={`${ev.run_id}:${ev.page ?? 0}`}
                          type="button"
                          className={styles.evBtn}
                          onClick={() => onOpenPhoto(ev.run_id, ev.title, ev.page)}
                        >
                          {ev.date.slice(5)} {ev.title}{ev.page ? ` 第${ev.page}页` : ''}
                        </button>
                      ) : (
                        <span key={`${ev.run_id}:${ev.page ?? 0}`} className={styles.evText}>
                          {ev.date.slice(5)} {ev.title}
                        </span>
                      )
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
