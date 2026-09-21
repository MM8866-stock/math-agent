'use client'

import { useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { createModelProvider, deleteModelProvider, disableModelProvider, discoverModelProviderModels, probeModelProviderDraft, testModelProvider, type ModelBindingDto, type ModelProviderDto, type ModelProviderModelsDto, type ModelProviderProbeDto, type ModelProviderTestDto, type ModelProviderTestFailureDetails, updateModelProvider } from '@/lib/api'
import { toErrorView, type ErrorView } from '@/lib/view-models/errors'
import { toProviderView } from '@/lib/view-models/settings'

import { ModelPicker } from './ModelPicker'


interface ProviderTabProps {
  providers: ModelProviderDto[]
  boundProviderIds: Set<string>
  protectedProviderIds: Set<string>
  /** 全部用途的绑定版本；服务商本身不存模型，模型可见性只能来自绑定。 */
  bindings: ModelBindingDto[]
  onRefresh: () => Promise<void>
}

type FormValues = { name: string; apiUrl: string; apiKey: string; modelName: string }

// 添加、编辑、替换密钥三种流程互斥：同一时间最多一个表单，且各自有独立草稿。
// 以前用三个布尔/ID 状态加一份共享 form，切换行或模式时旧输入会残留并被显示成
// 新表单的内容，保存时就把上一行的值写了出去。
type FormMode =
  | { kind: 'none' }
  | { kind: 'add' }
  | { kind: 'edit'; providerId: string }
  | { kind: 'replace'; providerId: string }

const emptyForm: FormValues = { name: '', apiUrl: '', apiKey: '', modelName: '' }

// 与后端 ModelProviderCreate / ModelProviderUpdate 的校验口径保持一致：
// 绝对 HTTPS、无凭据、无查询串与锚点、密钥至少 8 位。前端先挡住，避免 422
// 被翻译成无从行动的「操作失败」。
function validateName(name: string): string | null {
  const normalized = name.trim()
  if (!normalized) return '请填写显示名称。'
  if (normalized.length > 128) return '显示名称不能超过 128 个字符。'
  return null
}

function validateApiUrl(apiUrl: string): string | null {
  const normalized = apiUrl.trim()
  if (!normalized) return '请填写 API 地址。'
  if (normalized.length > 2048) return 'API 地址不能超过 2048 个字符。'
  let parsed: URL
  try {
    parsed = new URL(normalized)
  } catch {
    return 'API 地址必须是完整地址，例如 http://api.example.com/v1 或 https://api.example.com/v1。'
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return 'API 地址必须使用 http:// 或 https://。'
  if (!parsed.hostname) return 'API 地址缺少主机名。'
  if (parsed.username || parsed.password) return 'API 地址不能包含用户名或密码。'
  if (parsed.search) return 'API 地址不能带查询参数，请只填服务基地址。'
  if (parsed.hash) return 'API 地址不能带 # 锚点，请只填服务基地址。'
  return null
}

function validateApiKey(apiKey: string): string | null {
  const normalized = apiKey.trim()
  if (!normalized) return '请填写 API Key。'
  if (normalized.length < 8) return 'API Key 至少需要 8 个字符。'
  if (normalized.length > 4096) return 'API Key 过长，请确认是否粘贴了多余内容。'
  return null
}

// 连接测试的 failure_reason 与 ModelPicker 同源，这里按 provider 级语义解释。
const TEST_FAILURE_TEXT: Record<string, string> = {
  timeout: '请求超时，请确认服务可达或稍后重试。',
  request_failed: '请求失败，请确认 API 地址与密钥。',
  unauthorized: 'API Key 被拒绝，请替换密钥后重试。',
  invalid_embedding_response: '上游返回的向量结构不可用，请确认该模型是向量模型。',
  invalid_chat_response: '上游没有返回可用的文本内容，请确认该模型支持对话补全。',
  models_endpoint_not_found: '该服务没有 /models 接口，请先为它添加模型配置后再测试。',
  empty_model_list: '该服务返回的模型列表为空，请先为它添加模型配置后再测试。',
  invalid_model_list_response: '该服务返回的模型列表无法识别，请先添加模型配置后再测试。',
  redirect_not_allowed: '服务返回了重定向，出于安全不跟随，请确认 API 地址。',
  response_too_large: '响应过大已放弃解析，请确认 API 地址指向的是模型服务。',
  provider_validation_failed: 'API 地址无法通过安全校验或解析失败，请检查地址。',
  api_key_unreadable: '已保存的密钥无法解密，请先替换该服务商的 API Key。',
}

const PROBE_KIND_TEXT: Record<string, string> = {
  embedding: '题目向量（/embeddings）',
  chat: '切题对话补全（/chat/completions）',
  models: '模型列表（/models）',
}

function describeTestTarget(
  probeKind: string | undefined,
  modelName: string | null | undefined,
): string {
  const kind = PROBE_KIND_TEXT[probeKind || 'models'] || PROBE_KIND_TEXT.models
  return modelName ? `${kind} · 模型 ${modelName}` : kind
}

function testSuccessMessage(result: ModelProviderTestDto): string {
  return `连接测试成功 · 验证项：${describeTestTarget(result.probe_kind, result.model_name)} · 延迟 ${Math.round(result.latency_ms)} ms`
}

function testFailureMessage(details: ModelProviderTestFailureDetails | null): string {
  if (!details) return '连接测试失败，请确认 API 地址与密钥。'
  const reason = details.failure_reason
  const explanation = (reason && TEST_FAILURE_TEXT[reason]) || '请确认 API 地址与密钥。'
  return `连接测试失败 · 验证项：${describeTestTarget(details.probe_kind, details.model_name)} · ${explanation}`
}

/**
 * 只在 details 确实是连接测试失败详情时返回。
 *
 * 停用、删除失败时 details 是 affected_purposes 之类的别的结构，不能误当成
 * 探测结果去拼「验证项」文案。
 */
function asTestFailureDetails(details: unknown): ModelProviderTestFailureDetails | null {
  if (!details || typeof details !== 'object' || Array.isArray(details)) return null
  const candidate = details as ModelProviderTestFailureDetails
  if (typeof candidate.probe_kind !== 'string' && typeof candidate.failure_reason !== 'string') {
    return null
  }
  return candidate
}

/**
 * 统一的失败文案入口：连接测试类失败要说明验证了哪种能力、哪个模型。
 *
 * 替换密钥走 PATCH，后端在换钥探测失败时返回的也是 BINDING_FAILED 加同一份
 * details；不消费它就会退回「模型连接测试失败」这种看不出原因的泛化提示。
 */
function describeActionError(view: ErrorView): string {
  const details = asTestFailureDetails(view.details)
  return details ? testFailureMessage(details) : view.message
}

export function ProviderTab({ providers, boundProviderIds, protectedProviderIds, bindings, onRefresh }: ProviderTabProps) {
  const [mode, setMode] = useState<FormMode>({ kind: 'none' })
  const [confirmAction, setConfirmAction] = useState<{ kind: 'replace' | 'disable' | 'delete'; provider: ModelProviderDto } | null>(null)
  const [form, setForm] = useState(emptyForm)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [probe, setProbe] = useState<ModelProviderProbeDto | null>(null)
  const [probing, setProbing] = useState(false)
  // 探测是异步的，而输入框、取消和重新打开在探测期间都可用。只清 probe 不够：
  // 在途请求返回后仍会写 success/error/loading。递增序号后，迟到的那一轮
  // 三条收尾路径全部作废，只有当前序号的结果能落到界面上。
  const probeSequence = useRef(0)
  // 模型发现结果绑定在「当前地址 + 当前密钥」上。地址或密钥一改，已发现的列表
  // 就不再属于这套凭据，必须整轮作废，否则会把 URL-1 的模型保存给 URL-2。
  const [modelResetKey, setModelResetKey] = useState(0)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  // 服务商卡片上的模型可见性只能来自绑定：provider 表里没有模型字段。
  const embeddingByProvider = useMemo(() => {
    const map = new Map<string, ModelBindingDto>()
    for (const binding of bindings) {
      if (binding.purpose !== 'question_embedding') continue
      const current = map.get(binding.provider_id)
      // 同一服务商可能有多个版本，展示最新的那条，与「保存后去哪里改」一致。
      if (!current || binding.config_version > current.config_version) {
        map.set(binding.provider_id, binding)
      }
    }
    return map
  }, [bindings])

  const splitByProvider = useMemo(() => {
    const map = new Map<string, ModelBindingDto>()
    for (const binding of bindings) {
      if (binding.purpose !== 'question_split') continue
      const current = map.get(binding.provider_id)
      if (!current || binding.config_version > current.config_version) {
        map.set(binding.provider_id, binding)
      }
    }
    return map
  }, [bindings])

  const run = async (providerId: string, action: () => Promise<unknown>, success: string) => {
    setBusyId(providerId)
    setError(null)
    setMessage(null)
    try {
      await action()
    } catch (actionError) {
      const view = toErrorView(actionError)
      if (view.conflict) {
        await onRefresh().catch(() => undefined)
        setError('配置已被其他管理员更新，已刷新列表并保留当前输入，请确认后重试。')
      } else {
        setError(describeActionError(view))
        // fields 为空说明失败不在任何输入框上（例如域名解析失败），不要标注字段。
        if (Object.keys(view.fields).length) setFieldErrors(view.fields)
      }
      setBusyId(null)
      return false
    }
    setMessage(success)
    try {
      await onRefresh()
    } catch {
      setError('操作已完成，但服务商列表刷新失败，请刷新页面确认最新状态。')
    } finally {
      setBusyId(null)
    }
    return true
  }

  // 作废在途探测并清掉已显示的结论。表单改动、取消、重新打开都要调用：
  // 返回新序号只是为了让 probeDraft 记住自己那一轮的编号。
  const invalidateProbe = () => {
    probeSequence.current += 1
    setProbe(null)
    setProbing(false)
    return probeSequence.current
  }

  // 切换流程时一次性重置全部草稿状态：表单值、字段错误、探测结论、
  // 已发现的模型列表和 API Key 都不跨模式复用。
  const openMode = (next: FormMode, values: FormValues = emptyForm) => {
    setMode(next)
    setForm(values)
    setFieldErrors({})
    invalidateProbe()
    setModelResetKey((previous) => previous + 1)
  }

  const closeForm = () => openMode({ kind: 'none' })

  // 表单改动后上一次探测结论即失效，避免把旧结果当成新配置的结论。
  // 地址或密钥变化还要让模型发现结果失效：模型清单属于某一套具体凭据。
  const updateForm = (next: FormValues) => {
    const credentialsChanged = next.apiUrl !== form.apiUrl || next.apiKey !== form.apiKey
    // 光递增 resetKey 只清掉下拉列表，输入框里那个旧模型名还会以「手工填写」的
    // 形式提交出去，等于把 URL-1 的模型存给了 URL-2。所以必须同时清空模型名。
    setForm(credentialsChanged ? { ...next, modelName: '' } : next)
    setFieldErrors({})
    invalidateProbe()
    if (credentialsChanged) setModelResetKey((previous) => previous + 1)
  }

  const add = async () => {
    const errors: Record<string, string> = {}
    const nameError = validateName(form.name)
    const urlError = validateApiUrl(form.apiUrl)
    const keyError = validateApiKey(form.apiKey)
    if (nameError) errors.name = nameError
    if (urlError) errors.api_url = urlError
    if (keyError) errors.api_key = keyError
    if (Object.keys(errors).length) {
      setFieldErrors(errors)
      setError('请先修正表单中的问题。')
      return
    }
    setFieldErrors({})
    const succeeded = await run(
      'new',
      () => createModelProvider({
        name: form.name.trim(),
        api_url: form.apiUrl.trim(),
        api_key: form.apiKey.trim(),
        model_name: form.modelName.trim() || undefined,
        enabled: true,
      }),
      form.modelName.trim() ? '服务商已添加，并创建了题目向量草稿配置。' : '服务商已添加。',
    )
    if (succeeded) closeForm()
  }

  const probeDraft = async () => {
    const errors: Record<string, string> = {}
    const urlError = validateApiUrl(form.apiUrl)
    const keyError = validateApiKey(form.apiKey)
    if (urlError) errors.api_url = urlError
    if (keyError) errors.api_key = keyError
    if (!form.modelName.trim()) errors.model_name = '测试连接需要填写题目向量模型。'
    if (Object.keys(errors).length) {
      setFieldErrors(errors)
      setError('请先修正表单中的问题。')
      return
    }
    setFieldErrors({})
    // 本轮序号：探测期间表单仍可编辑，回来时必须确认自己还是最新一轮。
    // success、error、finally 三条路径都要判断，否则迟到响应会覆盖新状态。
    const sequence = invalidateProbe()
    setProbing(true)
    setError(null)
    setMessage(null)
    try {
      const result = await probeModelProviderDraft({ api_url: form.apiUrl.trim(), api_key: form.apiKey.trim(), model_name: form.modelName.trim() })
      if (probeSequence.current !== sequence) return
      setProbe(result)
    } catch (probeError) {
      if (probeSequence.current !== sequence) return
      const view = toErrorView(probeError)
      setError(view.message)
      // fields 为空说明失败不在任何输入框上（例如域名解析失败），不要标注字段。
      if (Object.keys(view.fields).length) setFieldErrors(view.fields)
    } finally {
      if (probeSequence.current === sequence) setProbing(false)
    }
  }

  const saveEdit = async (provider: ModelProviderDto) => {
    const errors: Record<string, string> = {}
    const nameError = validateName(form.name)
    const urlError = validateApiUrl(form.apiUrl)
    if (nameError) errors.name = nameError
    if (urlError) errors.api_url = urlError
    if (Object.keys(errors).length) {
      setFieldErrors(errors)
      setError('请先修正表单中的问题。')
      return
    }
    setFieldErrors({})
    const succeeded = await run(provider.id, () => updateModelProvider(provider.id, { version: provider.version, name: form.name.trim(), api_url: form.apiUrl.trim() }), '服务商信息已更新。')
    if (succeeded) closeForm()
  }

  const testProvider = async (provider: ModelProviderDto) => {
    setBusyId(provider.id)
    setError(null)
    setMessage(null)
    try {
      const result = await testModelProvider(provider.id, provider.version)
      setMessage(testSuccessMessage(result))
    } catch (testError) {
      const view = toErrorView(testError)
      if (view.conflict) {
        await onRefresh().catch(() => undefined)
        setError('配置已被其他管理员更新，已刷新列表并保留当前输入，请确认后重试。')
      } else {
        const details = asTestFailureDetails(view.details)
        setError(details ? testFailureMessage(details) : view.message)
      }
      setBusyId(null)
      return
    }
    try {
      await onRefresh()
    } catch {
      setError('测试已完成，但服务商列表刷新失败，请刷新页面确认最新状态。')
    } finally {
      setBusyId(null)
    }
  }

  const confirm = async () => {
    if (!confirmAction) return
    const provider = confirmAction.provider
    if (confirmAction.kind === 'replace') {
      const succeeded = await run(provider.id, () => updateModelProvider(provider.id, { version: provider.version, api_key: form.apiKey.trim(), replace_api_key: true, confirm_replace_api_key: true }), '密钥已替换并通过连接测试。')
      if (succeeded) closeForm()
    } else if (confirmAction.kind === 'disable') {
      await run(provider.id, () => disableModelProvider(provider.id, provider.version), '服务商已停用。')
    } else {
      await run(provider.id, () => deleteModelProvider(provider.id, provider.version), '服务商配置已删除。')
    }
    setConfirmAction(null)
  }

  return (
    <section aria-label="服务商连接" className="space-y-4">
      <div className="flex items-center justify-between gap-3"><div><h2 className="text-lg font-semibold">服务商连接</h2><p className="mt-1 text-sm text-slate-600">密钥保存后只显示掩码，连接测试由后端发起。</p></div><button type="button" onClick={() => openMode({ kind: 'add' })} className="rounded-lg bg-slate-950 px-4 py-2 text-sm font-medium text-white">添加服务商</button></div>
      {error ? <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}
      {message ? <p className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p> : null}
      {mode.kind === 'add' ? <ProviderForm title="添加服务商" form={form} fieldErrors={fieldErrors} busy={busyId === 'new'} includeKey includeModel onChange={updateForm} onCancel={closeForm} onSave={() => void add()} probe={probe} probing={probing} onProbe={() => void probeDraft()} onFetchModels={() => discoverModelProviderModels({ api_url: form.apiUrl.trim(), api_key: form.apiKey.trim() })} canFetchModels={validateApiUrl(form.apiUrl) === null && validateApiKey(form.apiKey) === null} modelResetKey={modelResetKey} /> : null}
      {!providers.length ? <div className="rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500">还没有服务商</div> : null}
      <div className="space-y-3">
        {providers.map((provider) => {
          const view = toProviderView(provider)
          const bound = boundProviderIds.has(provider.id)
          const protectedBinding = protectedProviderIds.has(provider.id)
          const embeddingBinding = embeddingByProvider.get(provider.id) || null
          const splitBinding = splitByProvider.get(provider.id) || null
          const disableDisabled = busyId === provider.id || !provider.enabled || protectedBinding
          const deleteDisabled = busyId === provider.id || provider.enabled || bound
          const disableHint = !provider.enabled
            ? '服务商已经停用。'
            : protectedBinding
              ? '当前仍被进行中的模型配置使用，请先切换或删除相关配置。'
              : ''
          const deleteHint = provider.enabled && bound
            ? protectedBinding
              ? '当前服务商仍被进行中的模型配置使用，请先切换或删除相关配置，再停用服务商。'
              : '请先停用服务商，并删除其模型配置记录。'
            : provider.enabled
              ? '删除前请先停用服务商。'
              : bound
                ? '该服务商仍有模型配置记录（包括已停用历史配置），请先删除这些配置。'
                : ''
          if (mode.kind === 'edit' && mode.providerId === provider.id) return <ProviderForm key={provider.id} title={`编辑 ${provider.name}`} form={form} fieldErrors={fieldErrors} busy={busyId === provider.id} onChange={updateForm} onCancel={closeForm} onSave={() => void saveEdit(provider)} modelResetKey={modelResetKey} />
          if (mode.kind === 'replace' && mode.providerId === provider.id) return <ProviderForm key={provider.id} title={`替换 ${provider.name} 的密钥`} form={form} fieldErrors={fieldErrors} busy={busyId === provider.id} includeKey keyOnly onChange={updateForm} onCancel={closeForm} onSave={() => { const keyError = validateApiKey(form.apiKey); if (keyError) { setFieldErrors({ api_key: keyError }); setError('请先修正表单中的问题。') } else { setFieldErrors({}); setConfirmAction({ kind: 'replace', provider }) } }} modelResetKey={modelResetKey} />
          return (
            <article key={provider.id} className="rounded-xl border border-slate-200 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="font-semibold text-slate-950">{view.name}</h3><p className="mt-1 text-sm text-slate-600">{provider.api_url}</p><p className="mt-1 text-sm text-slate-600">{view.keyLabel}</p></div><div className="text-right text-xs text-slate-500"><p>{view.enabledLabel}</p><p className="mt-1">{view.connectionStatus.label}</p></div></div>
              <dl className="mt-3 grid gap-1 text-xs text-slate-600">
                <div className="flex flex-wrap gap-1"><dt className="text-slate-500">题目向量模型：</dt><dd>{embeddingBinding ? `${embeddingBinding.model_name}（配置版本 ${embeddingBinding.config_version}）· 在「题目向量」页签修改` : '未配置 · 在「题目向量」页签添加'}</dd></div>
                <div className="flex flex-wrap gap-1"><dt className="text-slate-500">切题模型：</dt><dd>{splitBinding ? `${splitBinding.model_name}（配置版本 ${splitBinding.config_version}）· 在「切题模型」页签修改` : '未配置 · 在「切题模型」页签添加'}</dd></div>
              </dl>
              {bound ? <p className="mt-3 rounded-lg bg-amber-50 p-2 text-xs text-amber-800">{protectedBinding ? '当前被进行中的模型配置使用，不能停用或删除。请先切换或删除相关配置。' : '当前仍有模型配置记录，删除前请先删除相关配置。'}</p> : null}
              <div className="mt-4 flex flex-wrap gap-2">
                <button type="button" disabled={busyId === provider.id} onClick={() => void testProvider(provider)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{busyId === provider.id ? '测试中' : '测试连接'}</button>
                <button type="button" onClick={() => openMode({ kind: 'edit', providerId: provider.id }, { name: provider.name, apiUrl: provider.api_url, apiKey: '', modelName: '' })} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">编辑</button>
                <button type="button" onClick={() => openMode({ kind: 'replace', providerId: provider.id })} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">替换密钥</button>
                <span className="inline-flex" title={disableDisabled ? disableHint : undefined}><button type="button" disabled={disableDisabled} onClick={() => setConfirmAction({ kind: 'disable', provider })} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-800 disabled:cursor-not-allowed disabled:opacity-40">停用</button></span>
                <span className="inline-flex" title={deleteDisabled ? deleteHint : undefined}><button type="button" disabled={deleteDisabled} onClick={() => setConfirmAction({ kind: 'delete', provider })} className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700 disabled:cursor-not-allowed disabled:opacity-40">删除</button></span>
              </div>
            </article>
          )
        })}
      </div>
      <ConfirmDialog open={confirmAction !== null} title={confirmAction?.kind === 'replace' ? '确认替换 API Key？' : confirmAction?.kind === 'disable' ? '确认停用服务商？' : '确认删除服务商？'} description={confirmAction?.kind === 'replace' ? '旧密钥不会回显；后端会先测试新密钥，失败时保留旧配置。' : confirmAction?.kind === 'disable' ? '停用后不能用于新的模型请求。' : '配置删除后不可恢复，但审计记录会保留。'} confirmLabel={confirmAction?.kind === 'replace' ? '替换并测试' : confirmAction?.kind === 'disable' ? '确认停用' : '确认删除'} busy={confirmAction ? busyId === confirmAction.provider.id : false} danger={confirmAction?.kind === 'delete'} onCancel={() => setConfirmAction(null)} onConfirm={confirm} />
    </section>
  )
}

function probeStatusView(probe: ModelProviderProbeDto): { text: string; tone: string } {
  if (probe.status === 'success') {
    return {
      text: `连接成功 · 延迟 ${Math.round(probe.latency_ms)} ms · 上游返回 ${probe.response_model ?? '未知模型'} · 维度 ${probe.response_dimension ?? '未知'}`,
      tone: 'bg-emerald-50 text-emerald-800',
    }
  }
  if (probe.response_dimension !== null && probe.response_dimension !== probe.expected_dimension) {
    return {
      text: `维度不匹配：期望 ${probe.expected_dimension}，实际 ${probe.response_dimension}。该模型产出的向量无法写入题库。`,
      tone: 'bg-red-50 text-red-700',
    }
  }
  return { text: `连接失败（${probe.failure_reason ?? '未知原因'}）`, tone: 'bg-red-50 text-red-700' }
}

function FieldError({ text }: { text?: string }) {
  if (!text) return null
  return <span className="text-xs font-normal text-red-700">{text}</span>
}

function ProviderForm({ title, form, fieldErrors, busy, includeKey = false, keyOnly = false, includeModel = false, onChange, onCancel, onSave, probe = null, probing = false, onProbe, onFetchModels, canFetchModels = false, modelResetKey = 0 }: { title: string; form: FormValues; fieldErrors: Record<string, string>; busy: boolean; includeKey?: boolean; keyOnly?: boolean; includeModel?: boolean; onChange: (form: FormValues) => void; onCancel: () => void; onSave: () => void; probe?: ModelProviderProbeDto | null; probing?: boolean; onProbe?: () => void; onFetchModels?: () => Promise<ModelProviderModelsDto>; canFetchModels?: boolean; modelResetKey?: number }) {
  const status = probe ? probeStatusView(probe) : null
  return (
    <section className="rounded-xl border border-slate-300 bg-slate-50 p-4">
      <h3 className="font-semibold">{title}</h3>
      <div className="mt-4 grid gap-3">
        {!keyOnly ? <>
          <label className="grid gap-1 text-sm">显示名称<input value={form.name} disabled={busy} onChange={(event) => onChange({ ...form, name: event.target.value })} aria-invalid={Boolean(fieldErrors.name)} className="rounded-lg border border-slate-300 px-3 py-2" /><FieldError text={fieldErrors.name} /></label>
          <label className="grid gap-1 text-sm">API 地址<input value={form.apiUrl} disabled={busy} placeholder="https://api.example.com/v1" onChange={(event) => onChange({ ...form, apiUrl: event.target.value })} aria-invalid={Boolean(fieldErrors.api_url)} className="rounded-lg border border-slate-300 px-3 py-2" /><FieldError text={fieldErrors.api_url} /></label>
        </> : null}
        {includeKey ? <label className="grid gap-1 text-sm">API Key<input type="password" autoComplete="new-password" value={form.apiKey} disabled={busy} onChange={(event) => onChange({ ...form, apiKey: event.target.value })} aria-invalid={Boolean(fieldErrors.api_key)} className="rounded-lg border border-slate-300 px-3 py-2" /><FieldError text={fieldErrors.api_key} /></label> : null}
        {includeModel && onFetchModels ? (
          <div className="grid gap-1">
            <ModelPicker
              value={form.modelName}
              onChange={(modelName) => onChange({ ...form, modelName })}
              onFetch={onFetchModels}
              canFetch={canFetchModels}
              resetKey={modelResetKey}
              fetchHint="请先填写合法的 API 地址和 API Key（至少 8 位）。"
              label="题目向量模型（可选）"
              placeholder="Qwen/Qwen3-Embedding-8B"
              disabled={busy}
            />
            <p className="text-xs text-slate-500">填写后会创建题目向量草稿配置，需在「题目向量」页签测试并启用；切题模型请在「切题模型」页签配置。</p>
            <FieldError text={fieldErrors.model_name} />
          </div>
        ) : null}
      </div>
      {status ? <p role="status" className={`mt-3 rounded-lg p-2 text-xs ${status.tone}`}>{status.text}</p> : null}
      <div className="mt-4 flex gap-2">
        <button type="button" disabled={busy} onClick={onSave} className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50">{busy ? '保存中' : '保存'}</button>
        {onProbe ? <button type="button" disabled={busy || probing} onClick={onProbe} className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">{probing ? '测试中' : '测试连接'}</button> : null}
        <button type="button" disabled={busy} onClick={onCancel} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">取消</button>
      </div>
    </section>
  )
}
