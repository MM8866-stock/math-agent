'use client'

// 与试卷阅读页共用当前生效的知识点与三维难度，生成和取消由此面板管理。
import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { ReadingMetadata } from '@/features/papers/PaperReadingCard'
import { projectMetadata } from './projectMetadata'
import type { ReaderData } from '@/features/papers/PaperReaderTypes'
import styles from '@/features/papers/PaperReadingCard.module.css'
import { GenerationElapsed } from './GenerationElapsed'
import type { ProcessingFeatureCardDto, QuestionDto } from '@/lib/api'
import {
  cancelQuestionMetadataRun, createQuestionMetadataRun, getQuestionMetadata, getQuestionMetadataRun,
  type MetadataCourseScope, type MetadataRunDto, type MetadataRunStatus, type QuestionMetadataDto,
} from '@/lib/api/question-metadata'
import { usePolling } from '@/lib/hooks/usePolling'
import {
  metadataErrorMessage,
  metadataFailureLabel, metadataRunActive, metadataScopeLabels, metadataStatusLabel,
} from '@/lib/view-models/question-metadata'

interface Props {
  featureCard?: ProcessingFeatureCardDto
  anchorId?: string
  question: QuestionDto; onQuestionChanged: () => Promise<void>
  processingActive?: boolean; onActiveChange?: (active: boolean) => void
}

/** 即使调用方忘记 key，切题或内容版本改变也会终止旧请求并重新读取适用性。 */
export function QuestionMetadataPanel(props: Props) {
  const [openId, setOpenId] = useState<string | null>(null)
  return <MetadataSession key={`${props.question.id}:${props.question.version}`} {...props}
    open={openId === props.question.id} setOpen={(open) => setOpenId(open ? props.question.id : null)} />
}

function MetadataSession({ featureCard, anchorId, question, onQuestionChanged, processingActive, onActiveChange, open, setOpen }: Props & {
  open: boolean; setOpen: (open: boolean) => void
}) {
  const scopeSelect = useRef<HTMLSelectElement>(null)
  const [view, setView] = useState<QuestionMetadataDto | null>(null)
  const [run, setRun] = useState<MetadataRunDto | null>(null)
  const [target, setTarget] = useState<{ id: string; status: MetadataRunStatus } | null>(null)
  const [chosenScope, setScope] = useState<MetadataCourseScope | ''>()
  const pilotScope = question.pilot_solution?.version === question.version ? question.pilot_solution.assessment_scope : undefined
  const generatedScope = view && 'generated_course_scope' in view
    ? view.generated_course_scope : featureCard?.course_scope.uncertain ? undefined : featureCard?.assessment_scope ?? pilotScope
  const scope = chosenScope ?? generatedScope ?? ''
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  const sequence = useRef(0)
  const requestKey = useRef<string | null>(null)
  const active = metadataRunActive(target?.status)
  const disabled = view?.analysis_enabled === false
  const syncing = !!view && view.version > question.version
  const occupied = active || busy || syncing
  const blocked = occupied || loading || !view || disabled || processingActive
  // 建议或人工复核可能推进题目版本。每个新版本只通知一次，失败后由手动刷新重试。
  const syncedVersion = useRef(question.version)
  useEffect(() => {
    if (!view || view.version <= syncedVersion.current) return
    syncedVersion.current = view.version
    const signal = controller.current?.signal
    void onQuestionChanged().catch((cause) => {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    })
  }, [view, onQuestionChanged])
  useEffect(() => {
    onActiveChange?.(occupied)
    return () => onActiveChange?.(false)
  }, [occupied, onActiveChange])

  const readMetadata = useCallback(async (signal?: AbortSignal) => {
    const data = await getQuestionMetadata(question.id, signal)
    if (data.question_id !== question.id || data.version < question.version) throw new Error('题目信息已变化，请刷新分析状态。')
    return data
  }, [question.id, question.version])

  const refreshRun = useCallback(async (id: string, knownStatus?: MetadataRunStatus) => {
    const signal = controller.current?.signal
    const serial = ++sequence.current
    const current = () => !signal?.aborted && sequence.current === serial
    try {
      const data = await getQuestionMetadataRun(question.id, id, signal)
      if (!current()) return false
      if (data.question_id !== question.id || data.run_id !== id) throw new Error('分析结果与当前题目不匹配。')
      if (!metadataRunActive(data.status) && knownStatus !== data.status) {
        const metadata = await readMetadata(signal)
        if (!current()) return false
        setView(metadata)
        if (data.status === 'succeeded' && metadata.latest_run?.id === id && 'generated_course_scope' in metadata) {
          setScope(undefined)
        }
      }
      setRun(data)
      setTarget({ id: data.run_id, status: data.status })
      setError(null)
      return true
    } catch (cause) {
      if (current()) setError(metadataErrorMessage(cause))
      return false
    }
  }, [question.id, readMetadata])

  useEffect(() => {
    const abort = new AbortController()
    controller.current = abort
    void readMetadata(abort.signal).then((data) => {
      if (abort.signal.aborted) return
      setView(data)
      if (data.latest_run && data.version <= question.version) {
        setTarget({ id: data.latest_run.id, status: data.latest_run.status })
        void refreshRun(data.latest_run.id, data.latest_run.status)
      }
    }).catch((cause) => {
      if (!abort.signal.aborted) setError(metadataErrorMessage(cause))
    }).finally(() => {
      if (!abort.signal.aborted) setLoading(false)
    })
    return () => { abort.abort(); sequence.current += 1 }
  }, [question.version, readMetadata, refreshRun])

  const targetId = target?.id
  usePolling(active && !busy, () => targetId ? refreshRun(targetId) : false)

  const start = async () => {
    if (!scope || blocked) return
    sequence.current += 1
    const signal = controller.current?.signal
    setBusy(true)
    setError(null)
    requestKey.current ??= crypto.randomUUID()
    try {
      const data = await createQuestionMetadataRun(question.id, {
        question_version: question.version, course_scope: scope, idempotency_key: requestKey.current,
      }, signal)
      if (signal?.aborted) return
      requestKey.current = null
      setOpen(false)
      setRun(null)
      setTarget({ id: data.run_id, status: data.status })
      await refreshRun(data.run_id)
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }
  const cancel = async () => {
    if (!targetId || busy) return
    const signal = controller.current?.signal
    setBusy(true)
    sequence.current += 1 // 作废取消之前在途的轮询，不能让迟到的 running 覆盖取消结果。
    try {
      const data = await cancelQuestionMetadataRun(question.id, targetId, signal)
      if (signal?.aborted) return
      setTarget({ id: data.run_id, status: data.status })
      await refreshRun(targetId)
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }
  const reload = async () => {
    setBusy(true)
    sequence.current += 1
    const signal = controller.current?.signal
    try {
      const data = await readMetadata(signal)
      if (signal?.aborted) return
      syncedVersion.current = question.version
      setView(data)
      setError(null)
      if (data.latest_run) {
        setTarget({ id: data.latest_run.id, status: data.latest_run.status })
        if (data.version <= question.version) await refreshRun(data.latest_run.id, data.latest_run.status)
      }
    } catch (cause) {
      if (!signal?.aborted) setError(metadataErrorMessage(cause))
    } finally {
      if (!signal?.aborted) setBusy(false)
    }
  }

  const defaultId = useId()
  const id = anchorId ?? defaultId
  const pilot = question.pilot_solution?.version === question.version ? question.pilot_solution : null
  const data: ReaderData = {
    difficulty: [], loading, error: error ?? undefined,
    knowledge: featureCard?.knowledge.map(({ name, role }) => ({ name, role, note: '' })) ?? pilot?.knowledge ?? [],
    methods: featureCard?.methods.map(({ name }) => ({ name, note: '' })) ?? pilot?.methods ?? [],
    aiKnowledge: Boolean(featureCard || pilot),
    courseScope: generatedScope ? metadataScopeLabels[generatedScope] : featureCard?.course_scope.uncertain ? '待确定'
      : featureCard?.course_scope.applicable.map(key => metadataScopeLabels[key as MetadataCourseScope]).filter(Boolean).join('、'),
  }
  if (view && view.version === question.version) {
    projectMetadata(data, view, run && run.run_id === targetId ? run : undefined)
  }
  const hasMetadataContent = Boolean(data.knowledge.length || data.methods.length || data.difficulty.length)
  const failed = target?.status === 'failed' || target?.status === 'cancelled'
  const expired = view && Object.values(view.dimensions).some(state => state.stale || state.applicability === 'stale')
  return (
    <div className={styles.layout}>
      <ReadingMetadata data={data} id={id}>
        {expired && <p className="text-xs text-amber-800">部分结果已过期，请重新生成。</p>}
        {active && target && (
          <div role="status" className="mt-3 space-y-2 rounded-lg bg-[#ecf7f4] p-3 text-xs text-[#066e63]">
            <p className="font-medium">
              任务状态：{metadataStatusLabel(target.status)}
              <GenerationElapsed key={target.id} created={run?.created_at ?? (target.id === view?.latest_run?.id ? view.latest_run.created_at : undefined)} active />
            </p>
            <div className="flex flex-wrap gap-2">
              <button type="button" disabled={busy} onClick={() => void cancel()}
                className="rounded-md border border-[#bfe5df] bg-white px-2.5 py-1 font-medium text-[#00786c] hover:bg-[#eff7f7] disabled:opacity-50">取消分析</button>
              <button type="button" disabled={busy || loading} onClick={() => void reload()}
                className="rounded-md border border-[#bfe5df] bg-white px-2.5 py-1 font-medium text-[#00786c] hover:bg-[#eff7f7] disabled:opacity-50">刷新状态</button>
            </div>
          </div>
        )}
        {failed && target && !active && (
          <div role="alert" className="mt-3 space-y-1.5 rounded-lg bg-[#fff3e3] p-3 text-xs text-[#965317]">
            <p className="font-medium">任务状态：{metadataStatusLabel(target.status)}</p>
            {run && (run.error_code || run.error_message || run.stop_reason) && (
              <p>停止原因：{metadataFailureLabel(run.error_code) ?? run.error_message ?? run.stop_reason ?? run.error_code}</p>
            )}
          </div>
        )}
        {error && (
          <div role="alert" className="mt-3 space-y-2 rounded-lg bg-rose-50 p-3 text-xs text-rose-700">
            <p>{error}</p>
            <button type="button" disabled={busy || loading} onClick={() => void reload()}
              className="rounded-md border border-rose-200 bg-white px-2.5 py-1 font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50">刷新分析状态</button>
          </div>
        )}

        <div className="mt-4 space-y-2.5">
          <button
            type="button"
            disabled={blocked}
            aria-expanded={open}
            onClick={() => {
              const next = !open
              setOpen(next)
              if (next) requestAnimationFrame(() => scopeSelect.current?.focus())
            }}
            className="inline-flex min-h-[38px] w-full cursor-pointer items-center justify-center gap-1.5 rounded-lg border border-[#bfe5df] bg-white px-3 py-2 text-[13px] font-medium text-[#00786c] hover:bg-[#eff7f7] active:bg-[#deeeec] disabled:cursor-not-allowed disabled:opacity-50"
          >
            <RefreshCw size={14} className={active ? 'animate-spin' : ''} />
            {active ? '正在分析难度与知识点…' : hasMetadataContent ? '重新生成难度与知识点' : '生成难度与知识点'}
          </button>
          {disabled && <p className="text-xs text-[#965317]">暂未开启 AI 分析。</p>}
          {processingActive && !disabled && <p className="text-xs text-[#627585]">答案与解析生成中，请等待任务结束后再分析。</p>}

          {open && (
            <div className="space-y-3 rounded-xl border border-[#dee6e9] bg-[#f8fbfb] p-3.5 text-xs text-[#192d3d]">
              <label className="grid gap-1.5 font-medium text-[#192d3d]">
                <span>课程范围</span>
                <select
                  ref={scopeSelect}
                  className="min-w-0 max-w-full rounded-lg border border-[#d9e3e7] bg-white px-2.5 py-2 text-[13px] font-normal text-[#192d3d] disabled:opacity-50"
                  value={scope}
                  disabled={blocked}
                  onChange={(event) => {
                    const value = event.target.value
                    if (value === '' || value === 'hs_required' || value === 'hs_required_plus_selective') {
                      setScope(value)
                      requestKey.current = null
                    }
                  }}
                >
                  <option value="">请选择课程范围</option>
                  <option value="hs_required">高中数学必修</option>
                  <option value="hs_required_plus_selective">高中数学必修与选择性必修</option>
                </select>
              </label>
              <p className="leading-5 text-[#627585]">
                分析结果将自动保存，可能产生模型费用。
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={!scope || blocked}
                  onClick={() => void start()}
                  className="rounded-lg bg-[#00786c] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#006359] disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {failed ? '重新分析' : '发起分析'}
                </button>
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  className="rounded-lg border border-[#d9e3e7] bg-white px-3 py-1.5 text-xs font-medium text-[#627585] hover:text-[#192d3d]"
                >
                  收起
                </button>
              </div>
            </div>
          )}
        </div>
      </ReadingMetadata>
    </div>
  )
}
