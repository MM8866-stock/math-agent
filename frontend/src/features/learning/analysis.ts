import type { Exam, Profile, Student } from '@/lib/api/learning'

// 按录入精度先转为整数再求百分比，避免 58 / 100 * 100 被判成未达到 58%。
export function scoreRate(score: number | null, full: number) {
  return score === null || full <= 0 ? null : Math.round(score * 100) * 100 / Math.round(full * 100)
}

// 输入至多两位小数。以百分之一分求和，避免 0.1 + 0.2 显示为长小数。
export function examTotal(exam: Exam) {
  let points = 0
  let possible = 0
  let missing = 0
  for (const item of exam.scores) {
    possible += Math.round(item.full_score * 100)
    if (item.score === null) missing++
    else points += Math.round(item.score * 100)
  }
  return {
    score: missing ? null : points / 100,
    full: possible / 100,
    rate: missing || !possible ? null : points * 100 / possible,
    missing,
  }
}

function sameSubjects(a: Exam, b: Exam) {
  return a.scores.length === b.scores.length &&
    a.scores.every(row => b.scores.some(other => other.subject === row.subject))
}

function newestFirst(a: Exam, b: Exam) {
  return b.exam_date.localeCompare(a.exam_date)
}

function hasScore(exam: Exam) {
  return exam.scores.some(row => row.score !== null)
}

// 一个考试类别内，单科只含实际开考的场次，总分只比较与最近一次科目相同的场次。
export function trend(exams: Exam[], subject: string, category: string) {
  const group = exams.filter(exam => exam.category === category).sort(newestFirst)
  const anchor = group.find(hasScore) ?? group[0]
  return group.flatMap(exam => {
    const item = exam.scores.find(row => row.subject === subject)
    if (subject && !item) return []
    if (!subject && !sameSubjects(exam, anchor)) return []
    const { score, full, rate } = item ? {
      score: item.score, full: item.full_score,
      rate: scoreRate(item.score, item.full_score),
    } : examTotal(exam)
    return [{
      exam, score, full, rate,
      classRank: item ? item.class_rank : exam.class_rank,
      gradeRank: item ? item.grade_rank : exam.grade_rank,
    }]
  }).reverse()
}

export function localDate(day = new Date()) {
  return [day.getFullYear(), day.getMonth() + 1, day.getDate()]
    .map(part => String(part).padStart(2, '0')).join('-')
}

export function summarize({ student, exams: records, tasks }: Profile, today = localDate()) {
  const exams = [...records].sort(newestFirst)
  const latest = exams.find(hasScore) ?? null
  const previous = latest && !examTotal(latest).missing
    ? exams.find(exam => exam.exam_date < latest.exam_date && exam.category === latest.category &&
        sameSubjects(exam, latest) && !examTotal(exam).missing) ?? null
    : null
  const subjects = [...new Set(exams.flatMap(exam => exam.scores.map(row => row.subject)))]
  const pending = tasks.filter(t => t.status === 'pending').sort((a, b) =>
    (a.due_date ?? '9999-12-31').localeCompare(b.due_date ?? '9999-12-31'))
  const overdue = pending.filter(t => t.due_date && t.due_date < today)
  const awaiting = tasks.filter(t => t.status === 'done')
  const verified = tasks.filter(t => t.status === 'verified')
  const reviewCorrect = verified.reduce((sum, t) => sum + (t.review_correct ?? 0), 0)
  const reviewTotal = verified.reduce((sum, t) => sum + (t.review_total ?? 0), 0)
  const focus: string[] = []
  const praise: string[] = []
  if (overdue.length) focus.push(`「${overdue[0].title}」已过截止日期 ${overdue[0].due_date}，请确认完成进度。`)
  if (latest) {
    const results = latest.scores.flatMap(row => {
      const rate = scoreRate(row.score, row.full_score)
      return rate === null ? [] : [{ subject: row.subject, rate }]
    }).sort((a, b) => a.rate - b.rate)
    const weakest = results[0]
    if (weakest.rate < student.target_rate) {
      const gap = student.target_rate - weakest.rate
      const margin = gap < 0.1 ? '不足 0.1' : gap.toFixed(1)
      focus.push(`${latest.name}中，${weakest.subject}得分率为 ${weakest.rate.toFixed(1)}%，距目标还差${margin} 个百分点。可先复盘这科的失分题。`)
    }
    const best = results[results.length - 1]
    if (best.rate >= student.target_rate) {
      praise.push(`${latest.name}中，${best.subject}得分率达到 ${best.rate.toFixed(1)}%，已达到 ${student.target_rate}% 的目标。`)
    }
    const latestRate = examTotal(latest).rate
    const previousRate = previous ? examTotal(previous).rate : null
    if (previous && previousRate !== null && latestRate !== null) {
      const change = latestRate - previousRate
      if (Math.abs(change) >= 0.05) {
        const direction = change > 0 ? '提高' : '下降'
        const detail = `与${previous.name}相比，${latest.name}总得分率${direction}了 ${Math.abs(change).toFixed(1)} 个百分点。`
        if (change > 0) praise.push(detail)
        else focus.push(detail)
      }
    }
    const missing = examTotal(latest).missing
    if (missing) focus.unshift(`${latest.name}还有 ${missing} 科缺考或未出分，暂不计算总分。`)
  }
  if (awaiting.length) focus.push(`有 ${awaiting.length} 项任务已完成，复查后可记录正确题数。`)
  if (reviewTotal && reviewCorrect === reviewTotal) praise.push(`已复查的 ${reviewTotal} 道题全部答对。`)
  return {
    exams, latest, previous, subjects, pending, overdue, awaiting, reviewCorrect, reviewTotal,
    verifiedCount: verified.length, focus, praise,
  }
}

/** 生成历史报告时，只引用本次及此前的考试，避免用后来的成绩评价当时的表现。 */
export function reportSummary(student: Student, selected: Exam, exams: Exam[]) {
  const history = exams.filter(exam => exam.id === selected.id || exam.exam_date < selected.exam_date)
  const summary = summarize({ student, exams: history, tasks: [] })
  if (!hasScore(selected)) {
    return {
      exams: [selected], previous: null, focus: ['本场考试尚无有效成绩，暂不评价得分和进退。'],
      praise: [],
    }
  }
  return summary
}
