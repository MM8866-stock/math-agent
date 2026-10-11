'use client'

const LABELS: Record<string, string> = {
  whole_reused: '整卷结果复用',
  needs_reparse: '需单题重解析',
  reparse_running: '单题重解析中',
  reparse_completed: 'MinerU 单题重解析完成',
  vision_reparse_completed: '视觉 LLM 单题重解析完成',
  reparse_failed: '单题重解析失败，需人工处理',
  needs_recrop: '源裁框漏内容，须退回裁剪',
}

export function reuseEvidence(evidence: unknown): { status: string; reason: string | null } | null {
  if (!evidence || typeof evidence !== 'object' || !('reuse' in evidence)) return null
  const reuse = evidence.reuse
  if (!reuse || typeof reuse !== 'object' || !('status' in reuse) || typeof reuse.status !== 'string') return null
  return { status: reuse.status, reason: 'reason' in reuse && typeof reuse.reason === 'string' ? reuse.reason : null }
}

export function MineruReuseStatus({ evidence, onReparse, disabled = false, regenerationStatus, regenerationError }: {
  evidence: unknown
  onReparse?: () => void
  disabled?: boolean
  regenerationStatus?: string | null
  regenerationError?: string | null
}) {
  const reuse = reuseEvidence(evidence)
  if (!reuse) return null
  const pending = regenerationStatus === 'queued' || regenerationStatus === 'running'
  return <div aria-label="题目识别来源" className="mt-3 space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
    <p className="font-semibold">识别来源：{pending ? '单题重解析中' : LABELS[reuse.status] ?? '需人工核对'}</p>
    {reuse.reason ? <p>{reuse.reason}</p> : null}
    {regenerationError ? <p role="alert">单题重解析失败：{regenerationError}；不会自动循环重试。</p> : null}
    <p>结构化完成不是正确性证明，仍需第二次人工审核。裁框漏内容请退回裁剪，重解析不能找回框外内容。</p>
    {onReparse ? <button type="button" onClick={onReparse} disabled={disabled || pending || reuse.status === 'needs_recrop'} className="rounded border border-slate-300 bg-white px-3 py-1.5 disabled:opacity-40">仅重解析本题</button> : null}
  </div>
}

export function completedReparseCandidateId(evidence: unknown): string | null {
  if (!evidence || typeof evidence !== 'object' || !('regeneration' in evidence)) return null
  const request = evidence.regeneration
  return request && typeof request === 'object' && 'candidate_id' in request && typeof request.candidate_id === 'string' ? request.candidate_id : null
}
