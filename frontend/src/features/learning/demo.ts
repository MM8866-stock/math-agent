import type { Exam, Profile, Task } from '@/lib/api/learning'
import { localDate } from './analysis'

// 只在浏览器中构造只读示例。示例与 API 返回的学生列表和写入流程彼此独立。
export function exampleProfile(now = new Date()): Profile {
  function date(offset: number) {
    return localDate(new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset))
  }
  const subjects = ['数学', '语文', '英语', '物理', '化学']
  const full = [120, 120, 120, 100, 100]
  const averages = [91, 95, 94, 75, 79]
  const exam = (name: string, days: number, points: number[], rank: number, grade: number): Exam => ({
    name, id: name, version: 1, exam_date: date(days), category: '综合考试',
    class_rank: rank, grade_rank: grade, class_size: 45, grade_size: 450,
    scores: subjects.map((subject, i) => ({
      subject, score: points[i], full_score: full[i], class_average: averages[i],
      class_rank: rank + [-1, 3, -3, 2, -2][i],
      grade_rank: grade + [-6, 24, -20, 14, -13][i],
    })),
    paper_id: null, paper_title: null,
  })
  const task = (title: string, days: number, status: Task['status'], correct?: number, total?: number): Task => ({
    title, id: title, subject: '数学', status, due_date: date(days), version: 1,
    review_correct: correct ?? null, review_total: total ?? null,
  })
  return {
    student: {
      id: 'demo', name: '演示学生A', class_name: '初二二班', school: '演示中学',
      term: '第一学期', target_rate: 90, version: 1, access_enabled: false,
    },
    exams: [
      exam('期中考试', -5, [102, 102, 108, 86, 90], 9, 78),
      exam('第二次月考', -32, [96, 99, 103, 79, 82], 12, 110),
      exam('第一次月考', -60, [90, 98, 102, 76, 80], 15, 130),
    ],
    tasks: [
      task('整理一次函数图像错题，完成 3 道变式练习', -3, 'pending'),
      task('复习全等三角形的判定条件', -1, 'done'),
      task('复盘期中考试的几何证明题', 3, 'pending'),
      task('重做三角形全等练习', -6, 'verified', 4, 5),
      task('检查一次函数表达式的求法', -7, 'verified', 2, 2),
    ],
  }
}
