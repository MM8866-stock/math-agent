'use client'

import { isAxiosError } from 'axios'
import { ChevronDown, GraduationCap, Pencil, Plus, RefreshCw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

import {
  getProfile, listStudents, removeRecord, saveExam, saveStudent, saveTask,
  type ExamInput, type Profile, type Student, type StudentInput, type Task, type TaskInput,
} from '@/lib/api/learning'
import { Dashboard } from './Dashboard'
import { exampleProfile } from './demo'
import { LearningEditor, type EditorState } from './LearningEditor'
import styles from './LearningPage.module.css'

interface Workspace {
  students: Student[]
  profile: Profile
  demo: boolean
}

function message(error: unknown, fallback: string) {
  if (!isAxiosError(error)) return fallback
  const problem = error.response?.data?.error
  if (problem?.code === 'VERSION_CONFLICT') return '记录已被修改，请关闭编辑窗口，刷新档案后重试。'
  if ([404, 409, 422].includes(error.response?.status ?? 0) && typeof problem?.message === 'string') {
    return problem.message
  }
  return fallback
}

export function LearningPage() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [selection, setSelection] = useState<{ id?: string }>({})
  const [loadError, setLoadError] = useState<string | null>(null)
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const writing = useRef(false)
  const [refreshing, setRefreshing] = useState(true)

  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    async function load() {
      try {
        const students = await listStudents(signal)
        if (signal.aborted) return
        const student = students.find(item => item.id === selection.id) ?? students[0]
        const demo = !student || selection.id === 'demo'
        const profile = demo ? exampleProfile() : await getProfile(student.id, signal)
        if (!signal.aborted) setWorkspace({ students, profile, demo })
      } catch (error) {
        if (!signal.aborted) {
          setWorkspace(null)
          setLoadError(message(error, '加载学情档案失败，请检查网络后重试。'))
        }
      } finally {
        if (!signal.aborted) setRefreshing(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [selection])

  function refresh(id?: string) {
    setLoadError(null)
    setRefreshing(true)
    setSelection({ id })
  }

  function open(next: EditorState | null) {
    if (writing.current) return
    setSaveError(null)
    setEditor(next)
  }

  async function mutate(action: () => Promise<string | undefined>, success: string) {
    if (writing.current || refreshing) return
    writing.current = true
    setSaving(true)
    setSaveError(null)
    try {
      const id = await action()
      setEditor(null)
      toast.success(success)
      refresh(id)
    } catch (error) {
      const detail = message(error, '操作未确认，请刷新档案核对后再试。')
      if (editor) setSaveError(detail)
      else toast.error(detail)
    } finally {
      writing.current = false
      setSaving(false)
    }
  }

  if (!workspace) return (
    <main className={styles.shell}>
      <div className={styles.notice} role={loadError ? 'alert' : 'status'}>
        {loadError || '正在加载学情档案…'}
        {loadError && <button type="button" onClick={() => refresh(selection.id)}>重新加载</button>}
      </div>
    </main>
  )

  const { students, profile, demo } = workspace
  const { student } = profile
  const busy = saving || refreshing
  function submit(body: StudentInput | ExamInput | TaskInput) {
    if (!editor) return
    if (editor.kind === 'student' && 'name' in body && 'target_rate' in body) {
      void mutate(async () => (await saveStudent(body, editor.value)).id, '学生档案已保存')
    } else if (!demo && editor.kind === 'exam' && 'scores' in body) {
      void mutate(async () => {
        await saveExam(student.id, body, editor.value)
        return student.id
      }, '考试成绩已保存')
    } else if (!demo && editor.kind === 'task' && 'status' in body) {
      void mutate(async () => {
        await saveTask(student.id, body, editor.value)
        return student.id
      }, '学习任务已保存')
    }
  }

  function toggleTask(task: Task) {
    if (demo || task.status === 'verified') return
    void mutate(async () => {
      await saveTask(student.id, {
        title: task.title, subject: task.subject, due_date: task.due_date,
        status: task.status === 'pending' ? 'done' : 'pending',
        review_correct: null, review_total: null,
      }, task)
      return student.id
    }, task.status === 'pending' ? '已完成，等待复查' : '任务已恢复为待完成')
  }

  function remove() {
    const current = editor?.value
    if (demo || !current || !editor) return
    void mutate(async () => {
      await removeRecord(student.id, editor.kind, current)
      return editor.kind === 'student' ? undefined : student.id
    }, '记录已删除')
  }

  return (
    <main className={styles.shell}>
      <div className={styles.toolbar}>
        <div className={styles.identity}>
          <GraduationCap size={20} aria-hidden />
          <span className={styles.title}>学情分析</span>
          <label className={styles.switcher}>
            <select aria-label="当前学生" disabled={busy} value={student.id}
              onChange={event => refresh(event.target.value)}>
              {students.map(item => <option key={item.id} value={item.id}>
                {[item.name, item.class_name, item.term].filter(Boolean).join(' · ')}
              </option>)}
              <option value="demo">演示学生A · 只读示例</option>
            </select>
            <ChevronDown size={14} aria-hidden />
          </label>
          <span className={styles.school}>{[student.school, student.term].filter(Boolean).join(' · ')}</span>
        </div>
        <div className={styles.controls}>
          {demo && <span className={styles.hint}>演示数据不保存</span>}
          {!demo && <>
            <button type="button" aria-label="刷新档案" title="刷新档案" disabled={busy} onClick={() => refresh(student.id)}>
              <RefreshCw size={15} aria-hidden />
            </button>
            <button type="button" disabled={busy} onClick={() => open({ kind: 'student', value: student })}>
              <Pencil size={14} aria-hidden />编辑档案
            </button>
          </>}
          <button type="button" className={demo ? styles.primary : undefined}
            disabled={busy} onClick={() => open({ kind: 'student' })}>
            <Plus size={16} aria-hidden />新建学生
          </button>
        </div>
      </div>
      <div className={styles.content} aria-busy={busy}>
        {refreshing && selection.id !== student.id
          ? <div className={styles.notice} role="status">正在切换档案…</div>
          : <Dashboard key={student.id} profile={profile} demo={demo} busy={busy}
              onAddExam={() => open({ kind: 'exam' })}
              onEditExam={value => open({ kind: 'exam', value })}
              onAddTask={() => open({ kind: 'task' })}
              onEditTask={value => open({ kind: 'task', value })}
              onToggleTask={toggleTask}
            />}
      </div>
      {editor && <LearningEditor editor={editor} busy={busy} error={saveError}
        onClose={() => open(null)} onDelete={remove} onSave={submit} />}
    </main>
  )
}
