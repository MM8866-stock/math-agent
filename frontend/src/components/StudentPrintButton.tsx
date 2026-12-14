import { Printer } from 'lucide-react'
import { useState, type RefObject } from 'react'

const PRINT_PREPARATION_TIMEOUT_MS = 15_000

async function prepareStudentPaper(questions: HTMLElement) {
  const studentContent = '[data-student-question-content]'
  const failedFigure = `${studentContent} [role="alert"]`
  if (questions.querySelector(failedFigure)) throw new Error('Student figure unavailable')

  const images = Array.from(questions.querySelectorAll<HTMLImageElement>(`${studentContent} img`))
  for (const image of images) image.loading = 'eager'

  // The print dialog can capture before lazy images and KaTeX fonts finish loading.
  let timeout: number | undefined
  try {
    await Promise.race([
      Promise.all([document.fonts?.ready, ...images.map((image) => image.decode())]),
      new Promise<never>((_, reject) => {
        timeout = window.setTimeout(() => reject(new Error('Print preparation timed out')), PRINT_PREPARATION_TIMEOUT_MS)
      }),
    ])
  } finally {
    window.clearTimeout(timeout)
  }
  if (images.some((image) => !image.naturalWidth) || questions.querySelector(failedFigure)) {
    throw new Error('Student figure unavailable')
  }
}

/** 打印范围与打印样式共用题面标记，只等待学生可见的题图。 */
export function StudentPrintButton({ contentRef, label }: {
  contentRef: RefObject<HTMLElement | null>
  label: '打印题面' | '打印试卷'
}) {
  const [status, setStatus] = useState<'preparing' | 'failed' | null>(null)

  async function print() {
    const content = contentRef.current
    if (!content || status === 'preparing') return
    const current = () => contentRef.current === content && content.isConnected
    setStatus('preparing')
    try {
      await prepareStudentPaper(content)
      if (current()) window.print()
      setStatus(null)
    } catch {
      setStatus(current() ? 'failed' : null)
    }
  }

  return (
    <>
      <button type="button" data-paper-print-hide disabled={status === 'preparing'} onClick={() => void print()}
        title={label === '打印题面' ? '仅打印题干、选项和题干配图' : label}
        className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60">
        <Printer aria-hidden="true" size={16} />
        {status === 'preparing' ? '正在准备打印…' : label}
      </button>
      {status === 'failed' && (
        <p data-paper-print-hide role="alert" className="basis-full rounded-lg bg-amber-50 p-3 text-sm text-amber-900">题图或字体未能准备完毕，请重新加载后再打印。</p>
      )}
    </>
  )
}
