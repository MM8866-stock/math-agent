'use client'

import { useRef, useState } from 'react'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { activateLlmBinding, testLlmBinding, type ActivateBindingRequest, type LlmBindingDto, type LlmBindingPurposeDto, type MineruStatusDto, type ModelProviderDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { BindingDraftDrawer } from './BindingDraftDrawer'

export function PurposeCard({ purpose, providers, onRefresh }: {
  purpose: LlmBindingPurposeDto | MineruStatusDto
  providers: ModelProviderDto[]
  onRefresh: () => Promise<void>
}) {
  if ('read_only' in purpose) return <article aria-label="MinerU OCR" className="min-w-0 space-y-3 rounded-xl border border-slate-200 p-4">
    <h2 className="text-lg font-semibold">MinerU OCR</h2>
    <p className="text-sm text-slate-600">部署配置，只读</p>
    <p className="text-sm">{purpose.configured ? '部署配置已填写，尚未验证连通性。' : '尚未配置完整的 OCR 连接。'}</p>
    <p className="text-xs text-slate-500">本页不发起 OCR 探测，也不显示内部地址或密钥。已有 OCR 任务继续使用原端点。</p>
  </article>
  return <LlmPurposeCard purpose={purpose} providers={providers} onRefresh={onRefresh} />
}

function LlmPurposeCard({ purpose, providers, onRefresh }: { purpose: LlmBindingPurposeDto; providers: ModelProviderDto[]; onRefresh: () => Promise<void> }) {
  const title = purpose.purpose === 'llm_analyzer' ? '切题大模型' : '审核大模型'
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [intent, setIntent] = useState<{ binding: LlmBindingDto; request: ActivateBindingRequest } | null>(null)
  const running = useRef(false)
  const candidate = purpose.ready || purpose.draft || purpose.versions.find((b) => b.status === 'failed')

  const refresh = async () => {
    try { await onRefresh() } catch { setNotice('操作已完成，但列表刷新失败；请刷新页面确认当前生效版本。') }
  }
  const test = async () => {
    if (!candidate || running.current) return
    running.current = true; setBusy(true); setError(null); setNotice(null)
    try {
      await testLlmBinding(candidate.id, candidate.config_version)
      setNotice('配置测试通过；尚未启用，请确认后启用。')
    } catch (testError) { setError(toErrorView(testError).message) }
    finally { await refresh(); running.current = false; setBusy(false) }
  }
  const activate = async () => {
    if (!intent || running.current) return
    running.current = true; setBusy(true); setError(null); setNotice(null)
    try {
      await activateLlmBinding(intent.binding.id, intent.request)
      setIntent(null)
      setNotice('新配置已生效；已开始的任务仍使用原有快照。')
      await refresh()
    } catch (activateError) {
      const view = toErrorView(activateError)
      if (view.conflict) {
        setIntent(null)
        try {
          await onRefresh()
          setError('配置已由其他操作更新，草稿已保留；请查看当前版本并重新确认启用。')
        } catch { setError('版本冲突且刷新失败，草稿已保留；请刷新页面后重新确认。') }
      } else setError(view.message)
    } finally { running.current = false; setBusy(false) }
  }

  return <article aria-label={title} className="min-w-0 space-y-4 rounded-xl border border-slate-200 p-4">
    <header><h2 className="text-lg font-semibold">{title}</h2><p className="mt-1 text-xs text-slate-500">{purpose.mode === 'legacy' ? '显式部署配置来源' : purpose.mode === 'disabled' ? '用途已禁用，禁止新调用' : '纳管配置'} · generation {purpose.generation}</p></header>
    {purpose.active ? <BindingVersion label="当前生效" binding={purpose.active} /> : <p className="text-sm text-slate-600">尚无纳管生效配置</p>}
    {candidate ? <BindingVersion label={candidate.status === 'ready' ? '待生效 · 测试通过' : candidate.status === 'failed' ? '草稿 · 测试失败' : '待验证草稿'} binding={candidate} /> : null}
    {(candidate || purpose.active)?.last_probe ? <ProbeInfo binding={(candidate || purpose.active)!} /> : <p className="text-xs text-slate-500">暂无此版本的配置测试记录。</p>}
    <p className="text-xs text-slate-500">{purpose.purpose === 'llm_auditor' ? '审核配置纳管不等于自动审核业务已接入；不支持备用。' : '只有显式选择此用途的任务才会调用；备用需独立授权。'}</p>
    <div className="flex flex-wrap gap-2">
      <button type="button" disabled={busy || !providers.some((p) => p.enabled)} onClick={() => setEditing(true)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">新建{title}草稿</button>
      {candidate ? <>
        <button type="button" disabled={busy || !['draft', 'failed'].includes(candidate.status)} onClick={() => void test()} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">测试{title}草稿</button>
        <button type="button" disabled={busy || candidate.status !== 'ready' || !candidate.enabled || purpose.mode === 'disabled'} onClick={() => { setError(null); setIntent({ binding: candidate, request: { version: candidate.config_version, expected_generation: purpose.generation, expected_active_binding_id: purpose.active?.id || null, idempotency_key: crypto.randomUUID() } }) }} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-40">启用{title}配置</button>
      </> : null}
    </div>
    {notice ? <p role="status" className="text-sm text-amber-800">{notice}</p> : null}
    {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
    {editing ? <BindingDraftDrawer purpose={purpose.purpose} providers={providers} onClose={() => setEditing(false)} onRefresh={onRefresh} onSaved={async () => { setEditing(false); setNotice('配置草稿已保存，请在启用前先进行单测验证。'); await refresh() }} /> : null}
    <details><summary className="cursor-pointer text-sm text-slate-600">版本记录（{purpose.versions.length}）</summary><ul className="mt-2 space-y-2 text-xs">{purpose.versions.map((b) => <li key={b.id} className="break-all">v{b.config_version} · {b.model_name} · {b.status} · revision {b.provider_revision_id}</li>)}</ul></details>
    <ConfirmDialog open={Boolean(intent)} title={`启用${title}新版本？`} description={`将启用 v${intent?.binding.config_version ?? ''}，仅影响新的逻辑调用。旧任务保留原快照；不会自动修改已有导入策略。`} confirmLabel="确认启用" busy={busy} onCancel={() => setIntent(null)} onConfirm={activate} />
  </article>
}

function BindingVersion({ label, binding }: { label: string; binding: LlmBindingDto }) {
  return <div className="space-y-1 rounded-lg bg-slate-50 p-3 text-sm"><h3 className="font-medium">{label}</h3><p className="break-all">{binding.model_name} · v{binding.config_version}</p><p className="break-all text-xs text-slate-500">revision {binding.provider_revision_id}</p>{binding.fallback ? <p className="break-all text-xs text-amber-800">已授权备用：{binding.fallback.model_name} · revision {binding.fallback.provider_revision_id}</p> : null}<p className="text-xs text-slate-500">配置更新：{new Date(binding.updated_at).toLocaleString()}</p></div>
}

function ProbeInfo({ binding }: { binding: LlmBindingDto }) {
  const probe = binding.last_probe!
  return <div className="space-y-1 text-xs text-slate-500"><p>最近配置测试：{probe.status === 'succeeded' ? '成功' : '失败'}</p><p className="break-all">{probe.operation} · revision {probe.provider_revision_id} · {new Date(probe.tested_at).toLocaleString()} · {probe.duration_ms === null ? '耗时未知' : `${probe.duration_ms}ms`}</p><p>仅代表该版本的一次配置测试，不代表持续在线。</p></div>
}
