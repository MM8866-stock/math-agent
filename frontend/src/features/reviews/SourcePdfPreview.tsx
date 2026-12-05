'use client'

import { useState } from 'react'

/** 仅展开本批完整材料持有的 PDF URL；不另起下载，也不持有或释放 URL。 */
export function SourcePdfPreview({ pdfUrl }: { pdfUrl: string | null }) {
  const [open, setOpen] = useState(false)
  return (
    <details className="rounded-lg border border-slate-200 p-3" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="flex cursor-pointer items-center justify-between gap-2 text-sm text-slate-600">
        <span>逐题材料 PDF</span>
        {pdfUrl ? (
          <a
            href={pdfUrl}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(event) => event.stopPropagation()}
            className="text-xs font-medium text-indigo-700 hover:underline"
          >
            新窗口打开
          </a>
        ) : null}
      </summary>
      {open ? pdfUrl ? (
        <iframe title="逐题材料 PDF" src={pdfUrl} className="mt-3 h-[32rem] w-full rounded-md bg-white" />
      ) : <p role="status" className="mt-3 text-sm text-slate-600">正在加载 PDF…</p> : null}
    </details>
  )
}
