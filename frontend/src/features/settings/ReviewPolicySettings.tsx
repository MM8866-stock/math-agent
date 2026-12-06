// 模块职责：前端业务功能模块（frontend/src/features/settings/ReviewPolicySettings.tsx）。
/**
 * 模块职责：审核策略设置页，负责读取、保存与恢复默认审核策略。
 */

'use client'

import { useEffect, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { getReviewPolicy, restoreReviewPolicy, type ReviewPolicyDto, updateReviewPolicy } from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'


/** 渲染审核策略表单；非管理员显示无权访问，保存与恢复默认都走确认流程。 */
export function ReviewPolicySettings() {
  const currentUser = useCurrentUser()
  const [policy, setPolicy] = useState<ReviewPolicyDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [restoreOpen, setRestoreOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  useEffect(() => {
    if (currentUser.role !== 'admin') return
    let cancelled = false
    void getReviewPolicy()
      .then((result) => { if (!cancelled) setPolicy(result) })
      .catch((loadError) => { if (!cancelled) setError(toErrorView(loadError).message) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [currentUser.role])

  if (currentUser.role !== 'admin') return <AccessDenied />
  if (loading) return <section aria-label="正在加载审核策略" className="h-96 animate-pulse rounded-xl bg-slate-200" />
  if (!policy) return <p role="alert" className="rounded-lg bg-red-50 p-4 text-red-700">{error || '审核策略加载失败。'}</p>

  const change = <Key extends keyof ReviewPolicyDto>(key: Key, value: ReviewPolicyDto[Key]) => setPolicy({ ...policy, [key]: value })

  const validate = () => {
    if (policy.auto_approve_min_confidence <= policy.provisional_min_confidence) return '自动入库阈值必须高于建议复核阈值。'
    if (policy.auto_duplicate_threshold <= policy.similar_candidate_threshold) return '自动重复阈值必须高于相似候选阈值。'
    return null
  }

  const save = async () => {
    const validation = validate()
    if (validation) { setError(validation); return }
    setSaving(true)
    setError(null)
    setMessage(null)
    try {
      setPolicy(await updateReviewPolicy(policy))
      setMessage('审核策略已保存，仅影响之后新建的任务；已有任务和普通重试保持原策略。')
    } catch (saveError) {
      const view = toErrorView(saveError)
      if (view.conflict) {
        try {
          const latest = await getReviewPolicy()
          setPolicy({ ...policy, version: latest.version })
          setError('策略已被其他管理员更新，已同步最新版本号并保留当前输入，请确认后重试。')
        } catch {
          setError(view.message)
        }
      } else setError(view.message)
    } finally {
      setSaving(false)
    }
  }

  const restore = async () => {
    setSaving(true)
    setError(null)
    try {
      setPolicy(await restoreReviewPolicy(policy.version))
      setMessage('已创建新的默认策略版本。')
      setRestoreOpen(false)
    } catch (restoreError) {
      setError(toErrorView(restoreError).message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5">
      <div><h2 className="text-xl font-semibold text-slate-950">审核策略</h2><p className="mt-1 text-sm text-slate-600">硬质量门禁不可配置；答案和解析缺失不作为门禁。</p></div>
      <p className="mt-2 text-sm text-slate-600">审核与正式去重阈值在任务创建时冻结，仅影响之后新建的任务，不改变排队中或执行中任务。试算使用当前阈值；结构一致、答案冲突和人工审核门禁仍然有效。新版双审核始终需要两次人工确认。</p>
      {error ? <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p className="mt-4 rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      <div className="mt-5 grid gap-4 md:grid-cols-2">
        <label className="flex items-center gap-3 rounded-lg border border-slate-200 p-3 text-sm font-medium md:col-span-2"><input type="checkbox" checked={policy.auto_approve_enabled} disabled={saving} onChange={(event) => change('auto_approve_enabled', event.target.checked)} />允许高可信题自动入库</label>
        <RatioField label="自动入库最低置信度" value={policy.auto_approve_min_confidence} disabled={saving} onChange={(value) => change('auto_approve_min_confidence', value)} />
        <RatioField label="建议复核最低置信度" value={policy.provisional_min_confidence} disabled={saving} onChange={(value) => change('provisional_min_confidence', value)} />
        <RatioField label="自动入库随机抽查比例" value={policy.random_sample_rate} disabled={saving} onChange={(value) => change('random_sample_rate', value)} />
        <label className="flex items-center gap-3 rounded-lg border border-slate-200 p-3 text-sm font-medium md:col-span-2">
          <input
            type="checkbox"
            checked={policy.duplicate_detection_enabled}
            disabled={saving}
            onChange={(event) => change('duplicate_detection_enabled', event.target.checked)}
          />
          <span>
            启用重复判定
            <span className="ml-2 font-normal text-slate-500">
              关闭后新任务导入时跳过相似与重复判定，按新题继续审核流程；保留既有阈值与向量生成。
            </span>
          </span>
        </label>
        <RatioField label="相似候选最低相似度" value={policy.similar_candidate_threshold} disabled={saving || !policy.duplicate_detection_enabled} onChange={(value) => change('similar_candidate_threshold', value)} />
        <RatioField label="自动重复最低相似度" value={policy.auto_duplicate_threshold} disabled={saving || !policy.duplicate_detection_enabled} onChange={(value) => change('auto_duplicate_threshold', value)} />
      </div>
      <div className="mt-6 flex flex-wrap gap-3">
        <button type="button" disabled={saving} onClick={() => void save()} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{saving ? '保存中' : '保存策略'}</button>
        <button type="button" disabled={saving} onClick={() => setRestoreOpen(true)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium disabled:opacity-50">恢复默认值</button>
        <span className="self-center text-xs text-slate-500">当前版本 {policy.version}</span>
      </div>
      <ConfirmDialog open={restoreOpen} title="恢复默认审核策略？" description="系统会创建一个新的默认配置版本，不会抹除历史记录。" confirmLabel="确认恢复默认值" busy={saving} onCancel={() => setRestoreOpen(false)} onConfirm={restore} />
    </section>
  )
}

function RatioField({ label, value, disabled, onChange }: { label: string; value: number; disabled: boolean; onChange: (value: number) => void }) {
  return <label className="grid gap-1.5 text-sm font-medium text-slate-700">{label}<input aria-label={label} type="number" min="0" max="1" step="0.0001" value={value} disabled={disabled} onChange={(event) => onChange(Number(event.target.value))} className="rounded-lg border border-slate-300 px-3 py-2 font-normal" /></label>
}

/** 渲染「无权访问」提示，供非管理员打开设置页时使用。 */
export function AccessDenied() {
  return <section className="rounded-xl border border-slate-200 bg-white p-10 text-center"><h2 className="text-2xl font-semibold text-slate-950">无权访问</h2><p className="mt-3 text-sm text-slate-600">系统设置仅管理员可见。</p></section>
}
