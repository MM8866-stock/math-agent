// 模块职责：临时双路识别对照的对比页（frontend/src/features/imports/recognition-eval/RecognitionComparison.tsx）。
/**
 * 模块职责：临时双路识别对照页，并排展示两种识别结果并记录人工评价。
 */

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'

import { QuestionContent, QuestionOptions } from '@/components/QuestionContent'
import {
  RECOGNITION_EVALUATION_VERDICTS,
  getRecognitionEvaluation,
  saveRecognitionEvaluation,
  type RecognitionEvaluationAssetDto,
  type RecognitionEvaluationDto,
  type RecognitionEvaluationQuestionDto,
  type RecognitionEvaluationSideDto,
  type RecognitionEvaluationVerdict,
} from '@/lib/api'
import { BROWSER_API_BASE_URL } from '@/lib/api/runtime'
import { useAuth } from '@/lib/auth/AuthProvider'
import { toErrorView } from '@/lib/view-models/errors'
import { toStatusView } from '@/lib/view-models/status'


const IMAGE_RE = /!\[[^\]]*\]\(([^)\s]+)\)/g

/** 把秒数格式化成「x.x 秒」；无效值显示「未测到」。 */
export function formatSeconds(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '未测到'
  return `${value.toFixed(1)} 秒`
}

/** MinerU 原始 Markdown 按图片引用切成文本和图片，避免显示成路径占位。 */
export function splitMarkdownImages(markdown: string): Array<{ kind: 'text' | 'image'; value: string }> {
  const blocks: Array<{ kind: 'text' | 'image'; value: string }> = []
  let cursor = 0
  for (const match of markdown.matchAll(IMAGE_RE)) {
    const index = match.index ?? 0
    if (index > cursor) blocks.push({ kind: 'text', value: markdown.slice(cursor, index) })
    blocks.push({ kind: 'image', value: match[1] })
    cursor = index + match[0].length
  }
  if (cursor < markdown.length) blocks.push({ kind: 'text', value: markdown.slice(cursor) })
  return blocks
}

/** 题目键与后端 _valid_key 一致：Unicode 字母数字及下划线、连字符，按码点计长。 */
function assetUrl(jobId: string, questionKey: string, assetKey: string): string | null {
  if (typeof jobId !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(jobId) ||
      typeof questionKey !== 'string' || Array.from(questionKey).length < 1 || Array.from(questionKey).length > 24 ||
      !/^[\p{L}\p{N}_-]+$/u.test(questionKey) ||
      typeof assetKey !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(assetKey)) return null
  return `${BROWSER_API_BASE_URL}/imports/${encodeURIComponent(jobId)}/recognition-evaluation/${encodeURIComponent(questionKey)}/assets/${encodeURIComponent(assetKey)}`
}

/** 原始 Unicode 或百分号编码均逐段解码并重建，绝不直接使用引用作为请求 URL。 */
function registeredMarkdownAsset(reference: string, allowed: Set<string>): string | null {
  const parts = reference.split('/')
  if (parts.length !== 9 || parts[0] !== '' || parts[1] !== 'api' || parts[2] !== 'v1' ||
      parts[3] !== 'imports' || parts[5] !== 'recognition-evaluation' || parts[7] !== 'assets') return null
  try {
    const url = assetUrl(decodeURIComponent(parts[4]), decodeURIComponent(parts[6]), decodeURIComponent(parts[8]))
    return url && allowed.has(url) ? url : null
  } catch {
    return null
  }
}

function AssetImage({ src, alt, className }: { src: string | null; alt: string; className: string }) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null)
  const { checkResourceSession } = useAuth()
  if (!src || failedSrc === src) return <p role="alert" className="text-xs text-amber-800">图片资源不可用。</p>
  // eslint-disable-next-line @next/next/no-img-element -- 受控同源接口需要携带浏览器会话。
  return <img src={src} alt={alt} className={className} onError={() => { setFailedSrc(src); checkResourceSession() }} />
}

/** 只匹配当前题已登记的图片对应的规范路径，不直接请求 Markdown 或 DTO 中的 URL。 */
export function MineruMarkdown({ markdown, jobId, questionKey, images }: {
  markdown: string
  jobId: string
  questionKey: string
  images: RecognitionEvaluationAssetDto[]
}) {
  const blocks = useMemo(() => splitMarkdownImages(markdown), [markdown])
  const allowed = new Set(images.map((image) => assetUrl(jobId, questionKey, image.asset_key)).filter((url): url is string => url !== null))
  return (
    <div className="min-w-0 space-y-1">
      {blocks.map((block, index) => block.kind === 'image' ? (
        <AssetImage key={`image-${index}`} src={registeredMarkdownAsset(block.value, allowed)}
          alt={`MinerU 原始配图 ${index + 1}`}
          className="my-2 max-h-80 w-full rounded border border-slate-200 bg-white object-contain" />
      ) : (
        <QuestionContent key={`text-${index}`} text={block.value} className="text-sm leading-7 text-slate-800" />
      ))}
    </div>
  )
}

function SideBody({ side }: { side: RecognitionEvaluationSideDto }) {
  const result = side.result
  return (
    <div className="space-y-3">
      <p className="text-xs text-slate-500">
        耗时 {formatSeconds(side.seconds)}
        {typeof side.mineru_seconds === 'number' ? ` · MinerU ${formatSeconds(side.mineru_seconds)}` : ''}
        {typeof side.llm_seconds === 'number' ? ` · 文本 LLM ${formatSeconds(side.llm_seconds)}` : ''}
      </p>
      {side.status === 'failed' ? (
        <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
          失败 {side.error?.code ? `(${side.error.code})` : ''}：{side.error?.message || '未提供错误说明'}
        </p>
      ) : null}
      {result ? (
        <>
          <QuestionContent text={result.stem_markdown || '（空题干）'} className="text-sm leading-7 text-slate-900" />
          <QuestionOptions value={result.options} />
          {result.answer ? (
            <div className="rounded-lg bg-slate-50 p-3">
              <h4 className="text-xs font-medium text-slate-500">答案</h4>
              <QuestionContent text={result.answer} className="mt-1 text-sm" />
            </div>
          ) : null}
          {result.solution ? (
            <div className="rounded-lg bg-slate-50 p-3">
              <h4 className="text-xs font-medium text-slate-500">解析</h4>
              <QuestionContent text={result.solution} className="mt-1 text-sm" />
            </div>
          ) : null}
          {result.formulas.length ? (
            <ul aria-label="公式" className="space-y-1 text-xs text-slate-600">
              {result.formulas.map((formula, index) => (
                <li key={`${index}-${formula}`} className="rounded bg-slate-50 px-2 py-1"><QuestionContent text={`$${formula}$`} /></li>
              ))}
            </ul>
          ) : null}
        </>
      ) : (
        <p className="text-sm text-slate-500">没有结构化结果。</p>
      )}
    </div>
  )
}

function SideCard({
  title,
  side,
  extra,
}: {
  title: string
  side: RecognitionEvaluationSideDto | null
  extra?: ReactNode
}) {
  const tone = side?.status === 'failed' ? 'border-red-200' : 'border-slate-200'
  return (
    <section aria-label={title} className={`min-w-0 rounded-xl border ${tone} bg-white p-4`}>
      <header className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
        <span className={`rounded-full px-2 py-0.5 text-xs ${side?.status === 'failed' ? 'bg-red-50 text-red-700' : side ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>
          {side ? (side.status === 'failed' ? '失败' : '成功') : '未执行'}
        </span>
      </header>
      {side ? <SideBody side={side} /> : <p className="text-sm text-slate-500">本题尚未执行这一路。</p>}
      {extra}
    </section>
  )
}

function QuestionRow({
  jobId,
  question,
  onSaved,
}: {
  jobId: string
  question: RecognitionEvaluationQuestionDto
  onSaved: (row: RecognitionEvaluationQuestionDto) => void
}) {
  // 评价草稿从服务端当前值初始化；服务端值变化时由父组件换 key 重新挂载。
  const [verdict, setVerdict] = useState<RecognitionEvaluationVerdict>(question.evaluation.verdict)
  const [note, setNote] = useState(question.evaluation.note)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    setSaving(true)
    setError(null)
    setSaved(false)
    try {
      const updated = await saveRecognitionEvaluation(jobId, question.question_key, { verdict, note })
      onSaved(updated)
      setSaved(true)
    } catch (cause) {
      setError(toErrorView(cause).message)
    } finally {
      setSaving(false)
    }
  }

  const label = question.question_no ? `第 ${question.question_no} 题` : question.question_key
  return (
    <article aria-label={`识别对比 ${label}`} className="rounded-2xl border border-slate-200 bg-slate-50 p-4 sm:p-5">
      <header className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-base font-semibold text-slate-950">{label}</h2>
        <p className="text-xs text-slate-500">
          {question.question_key}
          {question.parts.length ? ` · ${question.parts.map((part) => part.role || part.part_id).join(' / ')}` : ''}
        </p>
      </header>
      <div className="grid gap-4 lg:grid-cols-3">
        <section aria-label={`${label} 原图`} className="min-w-0 rounded-xl border border-slate-200 bg-white p-4">
          <h3 className="mb-2 text-sm font-semibold text-slate-900">原图（两路共用材料）</h3>
          {question.images.length ? (
            <div className="space-y-3">
              {question.images.map((image, index) => (
                <figure key={image.asset_key || index} className="min-w-0">
                  <AssetImage src={assetUrl(jobId, question.question_key, image.asset_key)}
                    alt={`${label} 原图 ${index + 1}`} className="w-full rounded border border-slate-200 bg-white object-contain" />
                  <figcaption className="mt-1 text-xs text-slate-500">{image.role || image.part_id || `片段 ${index + 1}`}</figcaption>
                </figure>
              ))}
            </div>
          ) : (
            <p className="text-sm text-slate-500">没有可用原图。</p>
          )}
        </section>
        <SideCard title="A · 原图 → 视觉 LLM" side={question.a} />
        <SideCard
          title="B · 逐题 PDF → MinerU → 文本 LLM"
          side={question.b}
          extra={question.b?.markdown ? (
            <details className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
              <summary className="cursor-pointer text-xs font-medium text-slate-700">展开 B 的原始 MinerU 结果</summary>
              <div className="mt-2 max-h-96 overflow-auto">
                <MineruMarkdown markdown={question.b.markdown} jobId={jobId} questionKey={question.question_key} images={question.b.markdown_images ?? []} />
              </div>
            </details>
          ) : null}
        />
      </div>
      <section aria-label={`${label} 人工评价`} className="mt-4 flex flex-wrap items-end gap-3 rounded-xl border border-slate-200 bg-white p-4">
        <label className="text-xs font-medium text-slate-600">
          人工核对
          <select
            aria-label={`${label} 评价`}
            value={verdict}
            disabled={saving}
            onChange={(event) => { setVerdict(event.target.value as RecognitionEvaluationVerdict); setSaved(false) }}
            className="mt-1 block rounded-lg border border-slate-300 px-3 py-2 text-sm"
          >
            {RECOGNITION_EVALUATION_VERDICTS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </label>
        <label className="min-w-48 flex-1 text-xs font-medium text-slate-600">
          备注
          <input
            aria-label={`${label} 备注`}
            value={note}
            maxLength={500}
            disabled={saving}
            onChange={(event) => { setNote(event.target.value); setSaved(false) }}
            placeholder="可选，记录判断依据"
            className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        </label>
        <button
          type="button"
          disabled={saving}
          onClick={() => void submit()}
          className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {saving ? '保存中' : '保存评价'}
        </button>
        {saved ? <p role="status" className="text-xs text-emerald-700">已保存当前评价。</p> : null}
        {error ? <p role="alert" className="text-xs text-red-700">保存失败：{error}</p> : null}
      </section>
    </article>
  )
}

/** 渲染识别对照页：加载评价数据、并排展示两路结果并保存人工判定。 */
export function RecognitionComparison({ jobId }: { jobId: string }) {
  const [data, setData] = useState<RecognitionEvaluationDto | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  // 重新加载只在用户操作时进入 loading，效果内部不直接 setState。
  const reload = useCallback(() => {
    setLoading(true)
    setAttempt((value) => value + 1)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    getRecognitionEvaluation(jobId, controller.signal)
      .then((result) => {
        if (!active) return
        setData(result)
        setError(null)
      })
      .catch((cause: unknown) => {
        if (!active || controller.signal.aborted) return
        setData(null)
        setError(toErrorView(cause).message)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [jobId, attempt])

  const replaceQuestion = useCallback((row: RecognitionEvaluationQuestionDto) => {
    setData((current) => {
      if (current === null) return current
      const questions = current.questions.map((item) => item.question_key === row.question_key ? row : item)
      const evaluated = questions.filter((item) => item.evaluation?.verdict).length
      return {
        ...current,
        questions,
        summary: {
          ...current.summary,
          evaluated,
          pending_evaluation: Math.max(0, current.summary.question_count - evaluated),
        },
      }
    })
  }, [])

  const currentData = data?.job_id === jobId ? data : null

  if (loading || (!error && !currentData)) return <p role="status" className="p-4 text-sm text-slate-600">正在读取识别对比结果…</p>
  if (error || !currentData) {
    return (
      <section className="m-4 space-y-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
        <p role="alert">识别对比结果加载失败：{error || '没有数据'}</p>
        <div className="flex gap-2">
          <button type="button" onClick={reload} className="rounded-lg border border-red-300 px-3 py-2">重试</button>
          <Link href="/imports" className="rounded-lg border border-red-300 px-3 py-2">返回导入列表</Link>
        </div>
      </section>
    )
  }

  const summary = currentData.summary
  return (
    <div className="space-y-5 p-4 sm:p-6">
      <header className="rounded-2xl border border-slate-200 bg-white p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-xs font-medium text-slate-500">识别对照（仅评估，不进入题库）</p>
            <h1 className="mt-1 break-words text-xl font-semibold text-slate-950">{currentData.paper_title || currentData.job_id}</h1>
            <p className="mt-1 text-xs text-slate-500">
              {currentData.source === 'zjw' ? '组卷网逐题来源' : 'PDF 导入'}
              {currentData.source_edition === 'student' ? ' · 学生版无答案' : currentData.source_edition === 'annotated' ? ' · 解析版有答案' : ''}
              {` · 任务状态 ${toStatusView(currentData.status).label}`}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={reload} className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium">刷新</button>
            <Link href="/imports" className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium">返回导入列表</Link>
          </div>
        </div>
        <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-3 lg:grid-cols-4">
          <div><dt className="text-xs text-slate-500">题目数</dt><dd className="text-slate-900">{summary.question_count}</dd></div>
          <div><dt className="text-xs text-slate-500">A 成功 / 失败</dt><dd className="text-slate-900">{summary.a_succeeded} / {summary.a_failed}</dd></div>
          <div><dt className="text-xs text-slate-500">B 成功 / 失败</dt><dd className="text-slate-900">{summary.b_succeeded} / {summary.b_failed}</dd></div>
          <div><dt className="text-xs text-slate-500">已核对 / 未核对</dt><dd className="text-slate-900">{summary.evaluated} / {summary.pending_evaluation}</dd></div>
          <div><dt className="text-xs text-slate-500">共用准备耗时</dt><dd className="text-slate-900">{formatSeconds(summary.shared_prep_seconds)}</dd></div>
          <div><dt className="text-xs text-slate-500">A 处理累计</dt><dd className="text-slate-900">{formatSeconds(summary.a_seconds_total)}</dd></div>
          <div>
            <dt className="text-xs text-slate-500">B 处理累计</dt>
            <dd className="text-slate-900">
              {formatSeconds(summary.b_seconds_total)}
              <span className="ml-1 text-xs text-slate-500">
                （MinerU {formatSeconds(summary.b_mineru_seconds_total)} / 文本 LLM {formatSeconds(summary.b_llm_seconds_total)}）
              </span>
            </dd>
          </div>
          <div><dt className="text-xs text-slate-500">文档总等待（含人工）</dt><dd className="text-slate-900">{formatSeconds(summary.document_wait_seconds)}</dd></div>
        </dl>
        <p className="mt-3 text-xs text-slate-500">
          耗时是本机实测的可观测时间；A、B 交错执行，累计值分别来自逐题计时，不是同一条链路的起止跨度。
          人工偏好不等于准确率，未核对不能算正确。
        </p>
      </header>
      {currentData.questions.length ? currentData.questions.map((question) => (
        <QuestionRow
          key={question.question_key}
          jobId={jobId}
          question={question}
          onSaved={replaceQuestion}
        />
      )) : (
        <p className="rounded-xl border border-dashed border-slate-300 bg-white p-6 text-center text-sm text-slate-500">
          本题任务还没有逐题结果。若任务仍在运行，稍后刷新查看。
        </p>
      )}
    </div>
  )
}
