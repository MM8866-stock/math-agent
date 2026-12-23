'use client'

import { isAxiosError } from 'axios'
import { ChevronDown, GraduationCap, Inbox, Pencil, Plus, RefreshCw } from 'lucide-react'
import { useContext, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  getProfile, listStudents, removeRecord, saveExam, saveStudent, saveTask,
  type Exam, type ExamInput, type Profile, type Student, type StudentInput, type Task, type TaskInput,
} from '@/lib/api/learning'
import { pendingWorks, type GradingRun } from '@/lib/api/learningGrading'
import { AuthContext } from '@/lib/auth/AuthProvider'
import { Dashboard } from './Dashboard'
import { exampleProfile } from './demo'
import { GradingExamEditor } from './GradingExamEditor'
import { GradingWorkspace } from './GradingWorkspace'
import { LearningEditor, type EditorState } from './LearningEditor'
import styles from './LearningPage.module.css'
import { StudentAccessButton } from './StudentAccessButton'
import { StudentWorkSummary } from './StudentWorkSummary'

interface Workspace {
  students: Student[]
  profile: Profile
  demo: boolean
  /** 各学生已提交、等待老师批改的上传份数。 */
  pending: Record<string, number>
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
  const auth = useContext(AuthContext)
  const authUserKey = auth?.state.status === 'authenticated' ? auth.state.user.id : 'anon'
  // 切换登录账号时整体重建页面状态，立即清空旧学生与批改草稿并中止所有请求和轮询。
  return <LearningPageInner key={authUserKey} />
}

function LearningPageInner() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [selection, setSelection] = useState<{ id?: string }>({})
  const [loadError, setLoadError] = useState<string | null>(null)
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [gradingExamEditor, setGradingExamEditor] = useState<Exam | null>(null)
  const [mode, setMode] = useState<'dashboard' | 'grading'>('dashboard')
  const [gradingDirty, setGradingDirty] = useState(false)
  const [gradingBusy, setGradingBusy] = useState(false)
  const [pendingStudentSwitch, setPendingStudentSwitch] = useState<string | null>(null)
  const [dashboardTarget, setDashboardTarget] = useState<{
    nonce: number
    view?: 'overview' | 'report'
    examId?: string
  }>({ nonce: 0 })
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const writing = useRef(false)
  const activeStudentIdRef = useRef<string | null>(null)
  const [refreshing, setRefreshing] = useState(true)

  useEffect(() => {
    activeStudentIdRef.current = workspace?.profile.student.id ?? null
  }, [workspace])

  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    async function load() {
      try {
        const [students, waiting] = await Promise.all([listStudents(signal), pendingWorks(signal)])
        if (signal.aborted) return
        const student = students.find(item => item.id === selection.id) ?? students[0]
        const demo = !student || selection.id === 'demo'
        const profile = demo ? exampleProfile() : await getProfile(student.id, signal)
        const pending = Object.fromEntries(waiting.map(row => [row.student_id, row.count]))
        if (!signal.aborted) setWorkspace({ students, profile, demo, pending })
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
    if (writing.current || gradingBusy) return
    setSaveError(null)
    setGradingExamEditor(null)
    setEditor(next)
  }

  function openEditExam(value: Exam) {
    if (writing.current || gradingBusy) return
    setSaveError(null)
    if (value.grading_id) {
      setEditor(null)
      setGradingExamEditor(value)
    } else {
      setGradingExamEditor(null)
      setEditor({ kind: 'exam', value })
    }
  }

  function requestStudentSwitch(nextId: string) {
    if (saving || refreshing || gradingBusy) return
    if (mode === 'grading' && gradingDirty) {
      setPendingStudentSwitch(nextId)
      return
    }
    setGradingDirty(false)
    refresh(nextId)
  }

  async function mutate(action: () => Promise<string | undefined>, success: string) {
    if (writing.current || refreshing) return
    writing.current = true
    setSaving(true)
    setSaveError(null)
    try {
      const id = await action()
      setEditor(null)
      setGradingExamEditor(null)
      toast.success(success)
      refresh(id)
    } catch (error) {
      const detail = message(error, '操作未确认，请刷新档案核对后再试。')
      if (editor || gradingExamEditor) setSaveError(detail)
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

  const { students, profile, demo, pending } = workspace
  const waiting = demo ? 0 : pending[profile.student.id] ?? 0
  const { student } = profile
  const pageBusy = saving || refreshing
  const busy = pageBusy || gradingBusy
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

  function saveLockedExam(body: ExamInput) {
    if (demo || !gradingExamEditor) return
    const target = gradingExamEditor
    void mutate(async () => {
      await saveExam(student.id, body, target)
      return student.id
    }, '考试信息已更新')
  }

  function removeLockedExam() {
    if (demo || !gradingExamEditor) return
    const target = gradingExamEditor
    void mutate(async () => {
      await removeRecord(student.id, 'exam', target)
      return student.id
    }, '考试记录已删除')
  }

  function openExamReport(examId: string) {
    if (gradingBusy) return
    setGradingDirty(false)
    setGradingBusy(false)
    setMode('dashboard')
    setDashboardTarget((prev) => ({ nonce: prev.nonce + 1, view: 'report', examId }))
  }

  function handleConfirmedGrading(confirmedRun: GradingRun, originStudentId: string) {
    if (originStudentId !== activeStudentIdRef.current) return
    toast.success('已确认批改并写入正式学情成绩')
    setGradingDirty(false)
    setGradingBusy(false)
    setMode('dashboard')
    setDashboardTarget((prev) => ({
      nonce: prev.nonce + 1,
      view: 'report',
      examId: confirmedRun.exam_id ?? undefined,
    }))
    refresh(originStudentId)
  }

  return (
    <main className={styles.shell}>
      <div className={styles.toolbar}>
        <div className={styles.identity}>
          <GraduationCap size={20} aria-hidden />
          <span className={styles.title}>学情分析</span>
          <label className={styles.switcher}>
            <select aria-label="当前学生" disabled={busy} value={student.id}
              onChange={event => requestStudentSwitch(event.target.value)}>
              {students.map(item => <option key={item.id} value={item.id}>
                {[item.name, item.class_name, item.term].filter(Boolean).join(' · ')}
                {pending[item.id] ? `（${pending[item.id]} 份待批改）` : ''}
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
            <StudentAccessButton student={student} disabled={busy} onChanged={() => refresh(student.id)} />
            {waiting > 0 && mode === 'dashboard' && (
              <button type="button" className={styles.primary} disabled={busy} onClick={() => setMode('grading')}>
                <Inbox size={14} aria-hidden />批改学生上传（{waiting}）
              </button>
            )}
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
          : mode === 'grading'
            ? <GradingWorkspace
                key={student.id}
                student={student}
                demo={demo}
                busyGlobal={pageBusy}
                onBack={() => {
                  setGradingDirty(false)
                  setGradingBusy(false)
                  setMode('dashboard')
                  // 回到总览时刷新待批改份数。
                  refresh(student.id)
                }}
                onCreateStudent={() => open({ kind: 'student' })}
                onConfirmed={handleConfirmedGrading}
                onViewExamReport={openExamReport}
                onDirtyChange={setGradingDirty}
                onBusyChange={setGradingBusy}
              />
            : <>
              {!demo && <StudentWorkSummary key={student.id} studentId={student.id} />}
              <Dashboard
                key={`${student.id}:${dashboardTarget.nonce}`}
                profile={profile}
                demo={demo}
                busy={busy}
                initialView={dashboardTarget.view}
                initialReportExamId={dashboardTarget.examId}
                onOpenGrading={() => setMode('grading')}
                onAddExam={() => open({ kind: 'exam' })}
                onEditExam={openEditExam}
                onAddTask={() => open({ kind: 'task' })}
                onEditTask={value => open({ kind: 'task', value })}
                onToggleTask={toggleTask}
              />
            </>}
      </div>
      {editor && <LearningEditor editor={editor} busy={busy} error={saveError}
        onClose={() => open(null)} onDelete={remove} onSave={submit} />}
      {gradingExamEditor && (
        <GradingExamEditor
          key={`${gradingExamEditor.id}:${gradingExamEditor.version}`}
          exam={gradingExamEditor}
          busy={busy}
          error={saveError}
          onClose={() => {
            if (!writing.current) {
              setSaveError(null)
              setGradingExamEditor(null)
            }
          }}
          onSave={saveLockedExam}
          onDelete={removeLockedExam}
          onViewReport={openExamReport}
        />
      )}
      <ConfirmDialog
        open={pendingStudentSwitch !== null}
        title="切换学生将放弃未保存的批改修改"
        description="当前答卷批改工作区有尚未保存的修改。切换学生将清空当前草稿并中止状态轮询，确认继续吗？"
        confirmLabel="放弃修改并切换"
        busy={busy}
        danger
        onCancel={() => {
          if (!busy) setPendingStudentSwitch(null)
        }}
        onConfirm={() => {
          if (busy) return
          const targetId = pendingStudentSwitch
          setPendingStudentSwitch(null)
          setGradingDirty(false)
          if (targetId !== null) refresh(targetId)
        }}
      />
    </main>
  )
}
