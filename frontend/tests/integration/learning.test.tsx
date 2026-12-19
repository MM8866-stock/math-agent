import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'

import { LearningPage } from '@/features/learning/LearningPage'
import { exampleProfile } from '@/features/learning/demo'
import type { Profile, Student } from '@/lib/api/learning'
import { server } from '../msw/server'

const collection = 'http://localhost:3000/api/v1/learning/students'
const student: Student = {
  id: 'a', name: '林同学', version: 3, class_name: '高一三班', term: '第二学期',
  school: null, target_rate: 90,
}
const profile: Profile = { ...exampleProfile(), student }
const button = (name: string | RegExp) => screen.getByRole('button', { name })

function loadProfile() {
  server.use(
    http.get(collection, () => HttpResponse.json([student])),
    http.get(collection + '/a', () => HttpResponse.json(profile)),
  )
}

describe('学情分析工作台', () => {
  it('空档案只呈现只读示例，创建学生后立即切到空白真实记录', async () => {
    let created = false
    let payload: unknown
    server.use(
      http.get(collection, () => HttpResponse.json(created ? [student] : [])),
      http.post(collection, async ({ request }) => {
        payload = await request.json()
        created = true
        return HttpResponse.json(student, { status: 201 })
      }),
      http.get(collection + '/a', () => HttpResponse.json({ student, exams: [], tasks: [] })),
    )
    render(<LearningPage />)
    expect(await screen.findByText('演示数据不保存')).toBeVisible()
    expect(button('录入成绩')).toBeDisabled()
    expect(created).toBe(false)
    fireEvent.click(button('新建学生'))
    const dialog = within(screen.getByRole('dialog'))
    fireEvent.change(dialog.getByRole('textbox', { name: /学生姓名/ }), { target: { value: student.name } })
    fireEvent.click(dialog.getByRole('button', { name: '创建档案' }))
    expect(await screen.findByRole('heading', { name: /林同学/ })).toBeVisible()
    expect(payload).toEqual({ name: student.name, school: null, class_name: null, term: null, target_rate: 90 })
    expect(screen.queryByText('演示数据不保存')).toBeNull()
    expect(button('录入成绩')).toBeEnabled()
    expect(screen.queryByText('488')).toBeNull()
  })

  it('接口失败不显示示例冒充真实记录，重试后可切换档案', async () => {
    const second = { ...student, id: 'b', name: '陈同学' }
    server.use(
      http.get(collection, () => HttpResponse.json({}, { status: 503 }), { once: true }),
      http.get(collection, () => HttpResponse.json([student, second])),
      http.get(collection + '/a', () => HttpResponse.json(profile)),
      http.get(collection + '/b', () => HttpResponse.json({ student: second, exams: [], tasks: [] })),
    )
    render(<LearningPage />)
    expect(await screen.findByRole('alert')).toHaveTextContent('加载学情档案失败')
    expect(screen.queryByText('演示数据不保存')).toBeNull()
    fireEvent.click(button('重新加载'))
    expect(await screen.findByText('488')).toBeVisible()
    fireEvent.change(screen.getByLabelText('当前学生'), { target: { value: 'b' } })
    expect(await screen.findByRole('heading', { name: /陈同学/ })).toBeVisible()
    expect(screen.queryByText('488')).toBeNull()
  })

  it('类别和分科明细双向联动，打开本场报告后可回看更早的考试', async () => {
    const [midterm, monthly, first] = profile.exams
    const separate = { ...monthly, category: '单科测验', scores: [monthly.scores[0]] }
    server.use(
      http.get(collection, () => HttpResponse.json([student])),
      http.get(collection + '/a', () => HttpResponse.json({ ...profile, exams: [midterm, separate, first] })),
    )
    render(<LearningPage />)
    const navigation = await screen.findByRole('navigation', { name: '学情分析模块导航' })
    fireEvent.click(within(navigation).getByRole('button', { name: /^学科分析/ }))
    const detail = screen.getByLabelText('选择要分析学科明细的考试')
    const subjects = within(screen.getByRole('group', { name: '选择学科' }))
    fireEvent.click(button('单科测验'))
    expect(detail).toHaveValue(separate.id)
    expect(subjects.queryByRole('button', { name: '英语' })).toBeNull()
    expect(screen.getByRole('region', { name: '各科成绩明细对比' })).toHaveTextContent(separate.name)
    fireEvent.change(detail, { target: { value: midterm.id } })
    expect(button('综合考试')).toHaveAttribute('aria-pressed', 'true')
    expect(subjects.getByRole('button', { name: '英语' })).toBeVisible()
    fireEvent.click(button('本场报告'))
    const report = screen.getByLabelText('选择要生成报告的考试')
    expect(report).toHaveValue(midterm.id)
    fireEvent.change(report, { target: { value: first.id } })
    const article = within(screen.getByRole('article'))
    expect(article.getByRole('heading', { name: new RegExp(first.name) })).toBeVisible()
    expect(article.getByLabelText('本次考试核心指标')).toHaveTextContent('446')
  })

  it('编辑携带版本，冲突后保留草稿，删除前要求确认', async () => {
    loadProfile()
    let body: unknown
    let removed = false
    server.use(
      http.put(collection + '/a', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({ error: { code: 'VERSION_CONFLICT' } }, { status: 409 })
      }),
      http.delete(collection + '/a', () => {
        removed = true
        return new HttpResponse(null, { status: 204 })
      }),
    )
    render(<LearningPage />)
    fireEvent.click(await screen.findByRole('button', { name: '编辑档案' }))
    const dialog = within(screen.getByRole('dialog'))
    const name = dialog.getByRole('textbox', { name: /学生姓名/ })
    fireEvent.change(name, { target: { value: '林同学改名' } })
    fireEvent.click(dialog.getByRole('button', { name: '保存修改' }))
    expect(await screen.findByText(/记录已被修改/)).toBeVisible()
    expect(body).toMatchObject({ name: '林同学改名', version: 3 })
    expect(body).not.toHaveProperty('id')
    expect(name).toHaveValue('林同学改名')
    fireEvent.click(dialog.getByRole('button', { name: /删除/ }))
    expect(await screen.findByRole('button', { name: '确认永久删除' })).toBeVisible()
    expect(removed).toBe(false)
  })

  it('完成任务只提交任务字段，不将完成自动记作复查通过', async () => {
    loadProfile()
    const task = profile.tasks[0]
    let body: unknown
    server.use(http.put(collection + '/a/tasks/:taskId', async ({ request }) => {
      body = await request.json()
      return HttpResponse.json({ ...task, status: 'done', version: task.version + 1 })
    }))
    render(<LearningPage />)
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(task.title + '.*标记为已完成') }))
    await waitFor(() => expect(body).toEqual({
      version: task.version, status: 'done', title: task.title, subject: task.subject,
      due_date: task.due_date, review_correct: null, review_total: null,
    }))
  })
})
