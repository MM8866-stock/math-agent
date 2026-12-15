'use client'

import { useEffect, useId, useRef, useState } from 'react'

import {
  getZjwImportConcurrency,
  updateZjwImportConcurrency,
  type ZjwImportConcurrencyDto,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'

const CONCURRENCY_HINTS: Record<number, { label: string; hint: string }> = {
  1: { label: '1', hint: '极低风控' },
  2: { label: '2', hint: '低风险稳健' },
  3: { label: '3（推荐）', hint: '均衡推荐' },
  4: { label: '4', hint: '高吞吐提速' },
}

export function ZjwImportConcurrencySettings() {
  const user = useCurrentUser()
  if (user.role !== 'admin') return null
  return <ZjwImportConcurrencyCard key={user.id} />
}

function ZjwImportConcurrencyCard() {
  const headingId = useId()

  const [status, setStatus] = useState<ZjwImportConcurrencyDto | null>(null)
  const [selected, setSelected] = useState<number>(3)
  const [saving, setSaving] = useState(false)
  const [restoring, setRestoring] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [loadNonce, setLoadNonce] = useState(0)
  const inFlight = useRef(false)

  const syncStatus = (next: ZjwImportConcurrencyDto) => {
    setStatus(next)
    setSelected(next.max_concurrency)
  }

  useEffect(() => {
    const controller = new AbortController()
    void getZjwImportConcurrency(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          syncStatus(result)
          setError(null)
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted) {
          setError(`读取组卷网导入并发配置失败。${toErrorView(cause).message}`)
        }
      })
    return () => controller.abort()
  }, [loadNonce])

  const busy = saving || restoring || refreshing

  const refresh = async () => {
    if (inFlight.current || busy) return
    inFlight.current = true
    setRefreshing(true)
    setError(null)
    try {
      const next = await getZjwImportConcurrency()
      syncStatus(next)
    } catch (cause) {
      setError(`刷新组卷网导入并发状态失败。${toErrorView(cause).message}`)
    } finally {
      setRefreshing(false)
      inFlight.current = false
    }
  }

  const submitConcurrency = async (
    target: number,
    { isRestore = false }: { isRestore?: boolean } = {},
  ) => {
    if (!status || inFlight.current || busy) return
    const previous = status.max_concurrency
    inFlight.current = true
    if (isRestore) {
      setRestoring(true)
    } else {
      setSaving(true)
    }
    setError(null)
    setNotice(null)
    try {
      const next = await updateZjwImportConcurrency({ max_concurrency: target })
      syncStatus(next)
      if (isRestore) {
        setNotice(`已恢复默认并发上限（${next.max_concurrency} 份），无需重启服务。`)
      } else if (next.max_concurrency > previous) {
        setNotice(`已保存组卷网整卷导入并发上限为 ${next.max_concurrency} 份，并即时唤醒排队任务补位。`)
      } else {
        setNotice(`已将组卷网整卷导入并发上限调低为 ${next.max_concurrency} 份，运行中任务不受影响。`)
      }
    } catch (cause) {
      setError(`更新组卷网导入并发上限失败。${toErrorView(cause).message}`)
    } finally {
      setSaving(false)
      setRestoring(false)
      inFlight.current = false
    }
  }

  const options = status
    ? Array.from(
        { length: status.max_allowed_concurrency - status.min_concurrency + 1 },
        (_, index) => status.min_concurrency + index,
      )
    : [1, 2, 3, 4]

  return (
    <section aria-labelledby={headingId} className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 id={headingId} className="text-xl font-semibold text-slate-950">组卷网整卷导入并发</h2>
            {status ? (
              <span
                role="status"
                className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-800"
              >
                当前上限 {status.max_concurrency} 份
              </span>
            ) : null}
          </div>
          <p className="mt-1 text-sm text-slate-600">
            实时控制全库同时进行的组卷网整卷导入数量，保存后立即生效，无需重启服务。
          </p>
        </div>
        <button
          type="button"
          disabled={!status || busy}
          onClick={() => void refresh()}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
        >
          {refreshing ? '刷新中…' : '刷新状态'}
        </button>
      </div>

      {notice ? <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p> : null}
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}

      {status ? (
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
              <p className="text-xs text-slate-500">当前生效上限</p>
              <p className="mt-1 text-lg font-semibold text-slate-950">{status.max_concurrency} 份</p>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
              <p className="text-xs text-slate-500">当前运行中</p>
              <p className="mt-1 text-lg font-semibold text-slate-950">{status.active_running_count} 份</p>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
              <p className="text-xs text-slate-500">当前排队中</p>
              <p className="mt-1 text-lg font-semibold text-slate-950">{status.active_queued_count} 份</p>
            </div>
          </div>

          <div className="space-y-2">
            <p className="text-sm font-medium text-slate-800">选择整卷并发档位（1–4 份）</p>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {options.map((level) => {
                const meta = CONCURRENCY_HINTS[level] ?? { label: String(level), hint: '自定义档位' }
                const isSelected = selected === level
                const isActive = status.max_concurrency === level
                return (
                  <button
                    key={level}
                    type="button"
                    aria-pressed={isSelected}
                    disabled={busy}
                    onClick={() => {
                      setSelected(level)
                      setNotice(null)
                      setError(null)
                    }}
                    className={`rounded-lg border px-3 py-2.5 text-left transition ${
                      isSelected
                        ? 'border-slate-950 bg-slate-950 text-white'
                        : 'border-slate-200 bg-white text-slate-900 hover:border-slate-300 hover:bg-slate-50'
                    } disabled:opacity-50`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-sm font-semibold">{meta.label}</span>
                      {isActive ? (
                        <span
                          className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                            isSelected ? 'bg-white/20 text-white' : 'bg-slate-100 text-slate-700'
                          }`}
                        >
                          生效中
                        </span>
                      ) : null}
                    </div>
                    <p className={`mt-1 text-xs ${isSelected ? 'text-slate-200' : 'text-slate-500'}`}>
                      {meta.hint}
                    </p>
                  </button>
                )
              })}
            </div>
          </div>

          <ul className="list-disc space-y-1 rounded-lg border border-slate-200 bg-slate-50/50 py-3 pr-4 pl-8 text-xs text-slate-600">
            <li>调高并发会立即唤醒排队中的组卷网批次或任务补位；若源站访问门禁处于暂停状态，会先保存上限，待恢复门禁后再放行。</li>
            <li>调低并发不会中断已运行中的任务，仅限制后续新任务的准入不超过新上限。</li>
            <li>统一覆盖所有组卷网整卷导入（解析版与学生版共享同一全库并发池），不影响 PDF 导入，也不改变单套试卷内部的逐题并发。</li>
            <li>
              最近更新时间：
              {status.updated_at ? new Date(status.updated_at).toLocaleString('zh-CN', { hour12: false }) : '默认配置（未单独调整）'}
            </li>
          </ul>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={busy || selected === status.max_concurrency}
              onClick={() => void submitConcurrency(selected)}
              className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {saving ? '保存中…' : '保存并发设置'}
            </button>
            <button
              type="button"
              disabled={busy || status.max_concurrency === status.default_concurrency}
              onClick={() => void submitConcurrency(status.default_concurrency, { isRestore: true })}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50"
            >
              {restoring ? '恢复中…' : `恢复默认（${status.default_concurrency}）`}
            </button>
          </div>
        </div>
      ) : !error ? (
        <p role="status" className="text-sm text-slate-600">正在读取组卷网导入并发配置…</p>
      ) : (
        <button
          type="button"
          onClick={() => {
            setError(null)
            setLoadNonce((n) => n + 1)
          }}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-700"
        >
          重新读取
        </button>
      )}
    </section>
  )
}
