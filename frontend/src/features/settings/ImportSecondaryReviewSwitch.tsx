'use client'

/**
 * 模块职责：二次审核模型卡片上的“导入自动二次审核”开关，切换即保存。
 */

import { useCallback, useEffect, useState } from 'react'
import { getProcessPolicy, updateProcessPolicy, type ProcessPolicyDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

const PURPOSE = 'question_secondary_review'
const KEY = 'import_secondary_review_enabled'

export function ImportSecondaryReviewSwitch({ modelEnabled }: { modelEnabled: boolean }) {
  const [policy, setPolicy] = useState<ProcessPolicyDto | null>(null)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setPolicy(await getProcessPolicy(PURPOSE))
    } catch (cause) {
      setError(toErrorView(cause).message)
    }
  }, [])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 状态只在请求返回后写入。
    void load()
  }, [load])

  if (!policy) return error ? <p role="alert" className="text-xs text-red-700">自动二次审核开关读取失败：{error}</p> : null
  if (!policy.editable_fields.includes(KEY)) return null
  // 历史策略行缺该键时后端按开启处理。
  const enabled = policy.parameters[KEY] !== false

  const toggle = async (next: boolean) => {
    setSaving(true)
    setError(null)
    setMessage(null)
    try {
      setPolicy(await updateProcessPolicy(PURPOSE, { version: policy.version, parameters: { [KEY]: next } }))
      setMessage(next ? '已开启，仅影响新建导入任务。' : '已关闭，仅影响新建导入任务。')
    } catch (cause) {
      // 版本冲突或保存失败时以服务端当前值为准，不保留本地勾选。
      setError(toErrorView(cause).message)
      await load()
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="mt-2 space-y-1">
      <label className="flex items-center gap-2 text-sm font-medium text-slate-900">
        <input type="checkbox" checked={enabled} disabled={saving} onChange={(event) => void toggle(event.target.checked)} />
        导入自动二次审核
      </label>
      <p className="text-xs leading-5 text-slate-600">
        开启时，初审不确定或高风险修改自动交二次审核模型终审；关闭后初审不确定直接转人工。
        {enabled && !modelEnabled ? '当前模型未启用，实际不会执行。' : null}
      </p>
      {message ? <p role="status" className="text-xs text-emerald-800">{message}</p> : null}
      {error ? <p role="alert" className="text-xs text-red-700">{error}</p> : null}
    </div>
  )
}
