// 模块职责：规范原载荷的显式核对与放弃确认；不依据当前表单重造待办。

'use client'

import Link from 'next/link'
import { useState } from 'react'
import type { PendingReferenceRequest } from './recovery'
import { COURSE_LABELS, GRADE_LABELS, LINK_STYLE, PRIMARY_BUTTON, SECONDARY_BUTTON } from './view-models'

export function PendingReferencePanel({
  pending,
  invalidPending,
  busy,
  onVerify,
  onAbandon,
}: {
  pending: PendingReferenceRequest | null
  invalidPending: boolean
  busy: boolean
  onVerify?: () => void
  onAbandon: () => void
}) {
  const [confirmAbandon, setConfirmAbandon] = useState(false)
  if (!pending && !invalidPending) return null

  return (
    <section aria-label="上次提交待核对" className="space-y-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
      <h2 className="font-semibold">上次提交待核对</h2>
      <p>刷新不会发送请求。请核对原请求；结果未知期间不会自动生成新键。</p>
      {pending ? (
        <dl className="space-y-2 break-words">
          <div><dt className="inline font-medium">操作：</dt><dd className="inline">{pending.kind === 'create' ? `建立参考批次（${COURSE_LABELS[pending.body.course_scope]}）` : `人工标注（${GRADE_LABELS[pending.body.grade]}，原修订 ${pending.body.expected_version}）`}</dd></div>
          {pending.kind === 'label' ? <div><dt className="font-medium">原提交理由（与当前草稿独立）：</dt><dd className="mt-1 whitespace-pre-wrap">{pending.body.reason || '未填写理由'}</dd></div> : null}
          <div><dt className="font-medium">原请求键：</dt><dd className="mt-1 break-all font-mono text-xs">{pending.body.request_key}</dd></div>
        </dl>
      ) : <p>存储中的待办已损坏或格式不符，不会发送。可明确放弃该记录后重新操作。</p>}
      <div className="flex flex-wrap gap-2">
        {pending && onVerify ? <button type="button" className={PRIMARY_BUTTON} disabled={busy} onClick={onVerify}>核对上次提交</button> : null}
        {pending?.kind === 'label' && !onVerify ? <Link className={LINK_STYLE} href={`/difficulty-calibration/${pending.set_id}`}>前往待核对参考批次</Link> : null}
        {pending?.kind === 'create' && !onVerify ? <Link className={LINK_STYLE} href="/difficulty-calibration">前往核对创建请求</Link> : null}
        <button type="button" className={SECONDARY_BUTTON} disabled={busy} onClick={() => setConfirmAbandon(true)}>放弃跟踪上次提交</button>
      </div>
      {confirmAbandon ? (
        <div role="alert" className="space-y-3 border-t border-amber-300 pt-3">
          <p>操作可能已提交。放弃跟踪不会撤销服务端结果，之后的新操作可能建立另一批次或追加另一修订。</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={SECONDARY_BUTTON} disabled={busy} onClick={() => { setConfirmAbandon(false); onAbandon() }}>确认放弃跟踪</button>
            <button type="button" className={SECONDARY_BUTTON} disabled={busy} onClick={() => setConfirmAbandon(false)}>继续保留原请求</button>
          </div>
        </div>
      ) : null}
    </section>
  )
}
