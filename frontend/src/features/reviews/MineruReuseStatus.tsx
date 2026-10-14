'use client'

export function reuseEvidence(evidence: unknown): { status: string; reason: string | null } | null {
  if (!evidence || typeof evidence !== 'object' || !('reuse' in evidence)) return null
  const reuse = evidence.reuse
  if (!reuse || typeof reuse !== 'object' || !('status' in reuse) || typeof reuse.status !== 'string') return null
  return { status: reuse.status, reason: 'reason' in reuse && typeof reuse.reason === 'string' ? reuse.reason : null }
}

export function MineruReuseStatus({ evidence, onReparse, disabled = false, regenerationStatus }: {
  evidence: unknown
  onReparse?: () => void
  disabled?: boolean
  regenerationStatus?: string | null
}) {
  const reuse = reuseEvidence(evidence)
  if (!reuse || !onReparse) return null
  const pending = regenerationStatus === 'queued' || regenerationStatus === 'running'
  return (
    <button
      type="button"
      aria-label="重解析本题"
      aria-busy={pending}
      onClick={onReparse}
      disabled={disabled || pending || reuse.status === 'needs_recrop'}
      className="whitespace-nowrap rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50"
    >
      {pending ? '重解析中…' : '重解析本题'}
    </button>
  )
}

export function completedReparseCandidateId(evidence: unknown): string | null {
  if (!evidence || typeof evidence !== 'object' || !('regeneration' in evidence)) return null
  const request = evidence.regeneration
  return request && typeof request === 'object' && 'candidate_id' in request && typeof request.candidate_id === 'string' ? request.candidate_id : null
}
