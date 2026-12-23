// 模块职责：为当前学生生成或停用学生端登录码。明文登录码只在生成后展示一次。

'use client'

import { isAxiosError } from 'axios'
import { KeyRound } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { issueAccessCode, revokeAccessCode, type Student } from '@/lib/api/learning'

type Step = 'idle' | 'issue' | 'revoke' | 'show'

function failure(error: unknown) {
  const detail = isAxiosError(error) ? error.response?.data?.error?.message : null
  return typeof detail === 'string' ? detail : '操作未完成，请刷新档案后重试。'
}

export function StudentAccessButton({ student, disabled, onChanged }: {
  student: Student
  disabled: boolean
  onChanged: () => void
}) {
  const [step, setStep] = useState<Step>('idle')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)

  async function run(action: () => Promise<void>) {
    setBusy(true)
    try {
      await action()
      onChanged()
    } catch (error) {
      toast.error(failure(error))
      setStep('idle')
    } finally {
      setBusy(false)
    }
  }

  const issue = () => run(async () => {
    setCode(await issueAccessCode(student.id))
    setStep('show')
  })

  const revoke = () => run(async () => {
    await revokeAccessCode(student.id)
    setStep('idle')
    toast.success('已停用学生登录码，已登录的手机需重新登录')
  })

  async function copyAndClose() {
    try {
      await navigator.clipboard.writeText(code)
      toast.success('登录码已复制')
    } catch {
      toast.error('无法写入剪贴板，请手动抄写登录码')
      return
    }
    setStep('idle')
    setCode('')
  }

  return (
    <>
      <button type="button" disabled={disabled} onClick={() => setStep('issue')}>
        <KeyRound size={14} aria-hidden />学生登录码{student.access_enabled ? '（已开通）' : ''}
      </button>
      <ConfirmDialog
        open={step === 'issue'}
        title={student.access_enabled ? '重新生成学生登录码' : '生成学生登录码'}
        description={student.access_enabled
          ? `重新生成后，${student.name}的旧登录码和已登录的手机会立即失效。`
          : `生成后，${student.name}可在学生手机端用登录码上传作业和阶段测试。`}
        confirmLabel="生成登录码"
        busyLabel="正在生成…"
        busy={busy}
        onCancel={() => { if (!busy) setStep('idle') }}
        onConfirm={issue}
      >
        {student.access_enabled && (
          <button type="button" className="mt-4 text-sm font-medium text-red-700 underline-offset-4 hover:underline disabled:opacity-50" disabled={busy} onClick={() => setStep('revoke')}>
            不再使用，停用登录码
          </button>
        )}
      </ConfirmDialog>
      <ConfirmDialog
        open={step === 'revoke'}
        title="停用学生登录码"
        description={`停用后，${student.name}无法再登录学生手机端，已登录的手机会立即退出。已上传的作业保留。`}
        confirmLabel="停用"
        busyLabel="正在停用…"
        busy={busy}
        danger
        onCancel={() => { if (!busy) setStep('issue') }}
        onConfirm={revoke}
      />
      <ConfirmDialog
        open={step === 'show'}
        title="学生登录码"
        description="登录码只显示这一次，关闭后无法再次查看。请发给学生本人，遗失时重新生成即可。"
        confirmLabel="复制并关闭"
        onCancel={() => { setStep('idle'); setCode('') }}
        onConfirm={copyAndClose}
      >
        <p className="mt-5 select-all rounded-xl bg-slate-100 py-4 text-center font-mono text-3xl font-semibold tracking-widest text-slate-950" aria-label="登录码">{code}</p>
      </ConfirmDialog>
    </>
  )
}
