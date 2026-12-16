// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderSetupDialog.tsx）。
/**
 * 模块职责：服务商新建/编辑弹窗，负责地址与请求头校验、模型发现与保存。
 */

'use client'

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  createModelProvider,
  probeModelProviderDraft,
  testModelProvider,
  updateModelProvider,
  type ModelProviderDto,
  type ModelProviderModelInputDto,
  type ModelProviderProbeRequestDto,
  type ModelProviderUpdateDto,
  type ProviderApiStyle,
} from '@/lib/api'
import { connectionFailureText, toErrorView, versionFromFailureDetails } from '@/lib/view-models/errors'

import { assignmentSpec, isChatPurpose } from './assignmentSettings'
import { MaskedApiKeyInput } from './MaskedApiKeyInput'
import { isModelTokenLimit, PROVIDER_PRESETS, supportsEmbeddingRequests } from './modelDefaults'
import { ModelSelectionPanes, publicModels } from './ModelSelectionPanes'
import {
  createHeaderPairId,
  pairsToHeaders,
  ProviderHeadersEditor,
  type HeaderPair,
} from './ProviderHeadersEditor'
import { useProviderModels } from './useProviderModels'

const API_STYLES: Array<{ value: ProviderApiStyle; label: string; hint: string }> = [
  { value: 'chat_completions', label: 'OpenAI Chat Completions', hint: '聊天与 OpenAI 兼容 embeddings' },
  { value: 'responses', label: 'OpenAI Responses', hint: '仅聊天，不支持向量用途' },
  { value: 'anthropic_messages', label: 'Anthropic Messages', hint: '仅聊天，不支持向量用途' },
  { value: 'google_generative_ai', label: 'Google Generative AI', hint: '聊天与 Google embeddings' },
]

function endpointSuffixes(style: ProviderApiStyle) {
  if (style === 'responses') return ['/responses', '/models']
  if (style === 'anthropic_messages') return ['/messages', '/models']
  if (style === 'google_generative_ai') return ['/models']
  return ['/chat/completions', '/embeddings', '/models']
}

function normalizeBaseUrl(value: string, style: ProviderApiStyle) {
  const trimmed = value.trim()
  if (!trimmed) return trimmed
  try {
    const parsed = new URL(trimmed)
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.search || parsed.hash) return trimmed
  } catch {
    return trimmed
  }
  let normalized = trimmed.replace(/\/+$/, '')
  const suffix = endpointSuffixes(style)
    .sort((left, right) => right.length - left.length)
    .find((item) => normalized.toLowerCase().endsWith(item))
  if (suffix) normalized = normalized.slice(0, -suffix.length).replace(/\/+$/, '')
  return normalized || trimmed
}

function urlIssue(value: string) {
  try {
    const parsed = new URL(value.trim())
    if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname) return '请输入完整的 http:// 或 https:// 地址。'
    if (parsed.username || parsed.password) return '接口地址不能包含用户名或密码。'
    if (parsed.search || parsed.hash) return '接口地址不能包含查询参数或锚点。'
    return null
  } catch {
    return '请输入完整的 http:// 或 https:// 地址。'
  }
}

function initialHeaders(provider?: ModelProviderDto | null): HeaderPair[] {
  return (provider?.header_names || []).map((key) => ({
    id: createHeaderPairId(),
    key,
    value: '',
    preserved: true,
    mask: provider?.header_masks[key] || '****',
  }))
}

function serializeHeaderPairs(pairs: HeaderPair[]) {
  return pairs.map(({ key, value, preserved, mask }) => ({
    key,
    value: preserved && !value ? (mask || '****') : value,
  }))
}

function validateHeaders(pairs: HeaderPair[]) {
  const seen = new Set<string>()
  for (const pair of pairs) {
    const key = pair.key.trim()
    const hasValue = Boolean(pair.value) || Boolean(pair.preserved)
    if (!key && !hasValue) continue
    if (!key || !hasValue) return '请求头名称和值必须同时填写。'
    if (!/^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/.test(key)) return `请求头名称无效：${key}`
    if (/^(authorization|proxy-authorization|cookie|set-cookie|host|content-length|transfer-encoding|connection)$/i.test(key)) return `请求头由系统管理，不能自定义：${key}`
    const normalized = key.toLowerCase()
    if (seen.has(normalized)) return `请求头名称重复：${key}`
    if (/\r|\n/.test(pair.value)) return `请求头值不能包含换行：${key}`
    seen.add(normalized)
  }
  return null
}

/** 该服务商下受保护或启用中的绑定摘要，用于保存前提示模型移除或能力变更的影响。 */
export interface ProviderActiveBindingRef {
  purpose: string
  modelName: string
  enabled: boolean
  status: string
  role?: 'primary' | 'fallback'
}

function computeImpactedBindings(
  activeBindings: ReadonlyArray<ProviderActiveBindingRef>,
  models: ReadonlyArray<ModelProviderModelInputDto>,
) {
  const byId = new Map(models.map((item) => [item.id, item]))
  const seen = new Set<string>()
  const impacts: Array<{ key: string; title: string; modelName: string; reason: string; role: 'primary' | 'fallback' }> = []
  for (const binding of activeBindings) {
    const spec = assignmentSpec(binding.purpose)
    if (!spec) continue
    const role = binding.role ?? 'primary'
    const key = `${binding.purpose}:${binding.modelName}:${role}`
    if (seen.has(key)) continue
    const model = byId.get(binding.modelName)
    let reason: string | null = null
    if (!model) {
      reason = '模型已从当前服务商移除'
    } else if (!isChatPurpose(spec.purpose)) {
      if (!model.supports_embeddings) reason = '已取消「向量」能力'
    } else if (!model.supports_chat) {
      reason = '已取消「对话」能力'
    } else if (spec.requiresImages && model.supports_images !== true) {
      reason = '未声明或已取消「图像输入」能力'
    }
    if (reason) {
      seen.add(key)
      impacts.push({ key, title: spec.title, modelName: binding.modelName, reason, role })
    }
  }
  return impacts
}

/** 渲染服务商配置弹窗：校验接口地址与请求头，支持模型发现后保存或测试。 */
export function ProviderSetupDialog({
  provider,
  activeBindings = [],
  stale = false,
  onClose,
  onSaved,
}: {
  provider?: ModelProviderDto | null
  stale?: boolean
  activeBindings?: ReadonlyArray<ProviderActiveBindingRef>
  onClose: () => void
  onSaved: () => Promise<void>
}) {
  const titleId = useId()
  const advancedTitleId = useId()
  const editing = Boolean(provider)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const nameRef = useRef<HTMLInputElement>(null)
  const [presetId, setPresetId] = useState('custom')
  const [name, setName] = useState(provider?.name || '')
  const [apiUrl, setApiUrl] = useState(provider?.api_url || '')
  const [apiKey, setApiKey] = useState('')
  const [draftKeyOriginUrl, setDraftKeyOriginUrl] = useState<string | null>(null)
  const [apiStyle, setApiStyle] = useState<ProviderApiStyle>(provider?.api_style || 'chat_completions')
  const [savedModels] = useState(() => publicModels(provider?.models || []))
  const [models, setModels] = useState(savedModels)
  const [headerPairs, setHeaderPairs] = useState<HeaderPair[]>(() => initialHeaders(provider))
  const advancedButton = useRef<HTMLButtonElement>(null)
  const advancedClose = useRef<HTMLButtonElement>(null)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string; source: 'saved' | 'draft'; snapshot: string } | null>(null)
  const [testModelId, setTestModelId] = useState('')
  const [urlTouched, setUrlTouched] = useState(false)
  const [imageReminderOpen, setImageReminderOpen] = useState(false)
  const [impactConfirmOpen, setImpactConfirmOpen] = useState(false)
  const [discardOpen, setDiscardOpen] = useState(false)
  const [pendingRefresh, setPendingRefresh] = useState<'saved' | 'retry' | null>(null)
  const savedNeedsRefresh = pendingRefresh === 'saved'
  const listStale = stale || pendingRefresh !== null
  // 测试（成功或失败）都会让后端写入新的配置版本；之后的测试与保存都必须用这个版本。
  const [version, setVersion] = useState<number | null>(provider?.version ?? null)
  // 保存与测试互斥：状态还没重新渲染前，先用 ref 挡住快速连点造成的并发写入。
  const savingRef = useRef(false)
  const testingRef = useRef(false)
  const probeSeqRef = useRef(0)

  // 只比较本地表单与打开时的公开字段，不读取凭据；父列表刷新不能把草稿视为已保存。
  const [savedForm] = useState(() => JSON.stringify({
    name: provider?.name || '', apiUrl: provider?.api_url || '',
    apiStyle: provider?.api_style || 'chat_completions',
    models: savedModels, headerPairs: serializeHeaderPairs(initialHeaders(provider)),
  }))
  const serializedForm = useMemo(
    () => JSON.stringify({ name, apiUrl, apiStyle, models, headerPairs: serializeHeaderPairs(headerPairs) }),
    [name, apiUrl, apiStyle, models, headerPairs],
  )
  const dirty = Boolean(apiKey) || serializedForm !== savedForm
  const capabilityConflict = !supportsEmbeddingRequests(apiStyle) && models.some((model) => model.supports_embeddings)
  const missingModelType = models.some((model) => !model.supports_chat && !model.supports_embeddings)
  const invalidModelLimits = models.some((model) =>
    !isModelTokenLimit(model.context_window) || !isModelTokenLimit(model.max_output_tokens),
  )
  const headers = useMemo(() => pairsToHeaders(headerPairs), [headerPairs])
  const normalizedUrl = normalizeBaseUrl(apiUrl, apiStyle)
  const currentUrlIssue = apiUrl.trim() ? urlIssue(normalizedUrl) : null
  const headerIssue = validateHeaders(headerPairs)
  const endpointChanged = Boolean(provider && normalizedUrl && normalizedUrl !== provider.api_url)
  const requiresFreshHeaders = endpointChanged && (
    headerPairs.some((pair) => pair.preserved && !pair.value) || Object.values(headers).includes('****')
  )
  const hasSavedApiKey = Boolean(provider?.has_api_key)
  const hasEnteredApiKey = Boolean(apiKey.trim())
  const usingSavedApiKey = hasSavedApiKey && !hasEnteredApiKey
  const usingSavedKeyOnChangedEndpoint = Boolean(usingSavedApiKey && endpointChanged)
  const usingEnteredKeyOnChangedEndpoint = Boolean(
    hasEnteredApiKey && normalizedUrl && draftKeyOriginUrl !== normalizedUrl,
  )
  const retainedKeyOnChangedEndpoint = usingSavedKeyOnChangedEndpoint || usingEnteredKeyOnChangedEndpoint
  const hasUsableCredentialForSubmit = hasEnteredApiKey ? apiKey.trim().length >= 8 : hasSavedApiKey
  const discoveryActive = !listStale && !headerIssue
    && !currentUrlIssue
    && Boolean(normalizedUrl)
    && (hasEnteredApiKey || hasSavedApiKey)
    && !requiresFreshHeaders
  const discovery = useProviderModels(
    discoveryActive,
    { apiUrl: normalizedUrl, apiKey, apiStyle, headers },
    provider,
    {
      autoDiscover: !retainedKeyOnChangedEndpoint,
      confirmReuseApiKey: retainedKeyOnChangedEndpoint,
    },
  )

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const element = dialogRef.current
    element?.showModal()
    nameRef.current?.focus()
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      element?.close()
      document.body.style.overflow = overflow
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  useEffect(() => {
    if (!advancedOpen) return
    advancedClose.current?.focus()
    const button = advancedButton.current
    return () => { button?.focus() }
  }, [advancedOpen])

  const requestClose = useCallback(() => {
    if (saving || testing) return
    if (dirty && !savedNeedsRefresh) setDiscardOpen(true)
    else onClose()
  }, [savedNeedsRefresh, dirty, onClose, saving, testing])

  const impactedBindings = useMemo(
    () => (editing ? computeImpactedBindings(activeBindings, models) : []),
    [activeBindings, editing, models],
  )
  const primaryImpacts = useMemo(
    () => impactedBindings.filter((item) => item.role === 'primary'),
    [impactedBindings],
  )
  const fallbackImpacts = useMemo(
    () => impactedBindings.filter((item) => item.role === 'fallback'),
    [impactedBindings],
  )

  const handleApiKeyChange = (nextValue: string) => {
    setApiKey(nextValue)
    setDraftKeyOriginUrl(nextValue.trim() ? normalizedUrl : null)
    setError('')
  }

  const changeEndpoint = (nextUrl: string, nextStyle: ProviderApiStyle) => {
    if (normalizeBaseUrl(nextUrl, nextStyle) !== normalizedUrl) {
      const hadDraftHeaderValues = headerPairs.some((pair) => Boolean(pair.value))
      setHeaderPairs((pairs) => pairs.map((pair) => ({ ...pair, value: '' })))
      setTestResult(null)
      setNotice(hadDraftHeaderValues ? '接口地址已更换，已清空原自定义请求头的值，请重新填写或移除。' : '')
    }
    setApiUrl(nextUrl)
  }

  const chooseApiStyle = (next: ProviderApiStyle) => {
    setPresetId('custom')
    changeEndpoint(apiUrl, next)
    setApiStyle(next)
    // 协议选择不修改 URL 或模型能力；不兼容能力须由用户另行处理。
    setError('')
  }

  const choosePreset = (id: string) => {
    const preset = PROVIDER_PRESETS.find((item) => item.id === id)
    if (!preset) return
    setPresetId(preset.id)
    changeEndpoint(preset.api_url, preset.api_style)
    setName(preset.api_url ? preset.name : '')
    setApiStyle(preset.api_style)
    setUrlTouched(false)
    setError('')
  }

  // 图片能力是题目定位与视觉识别的前提。这里只在保存前提醒一次，不阻断保存：
  // 服务商也可能稍后再补上能力标记，或本来就只用于文本用途。
  const chatModelsMissingImages = models.filter((model) => model.supports_chat)
  const needsImageReminder = chatModelsMissingImages.length > 0
    && chatModelsMissingImages.every((model) => model.supports_images !== true)

  const save = async () => {
    if (listStale || capabilityConflict || missingModelType || invalidModelLimits) return
    const providerName = name.trim()
    const providerUrl = normalizeBaseUrl(apiUrl, apiStyle)
    const issue = urlIssue(providerUrl)
    if (!providerName || issue || headerIssue || models.length === 0 || !hasUsableCredentialForSubmit) {
      setUrlTouched(true)
      setError(
        !providerName
          ? '请填写名称。'
          : issue || headerIssue || (!models.length ? '请至少添加一个模型。' : 'API Key 至少需要 8 个字符。'),
      )
      return
    }
    if (requiresFreshHeaders) {
      setError('接口地址变化后，请在「高级设置」中重新填写或移除已保存的自定义请求头。')
      return
    }
    if (impactedBindings.length > 0) {
      setImpactConfirmOpen(true)
      return
    }
    if (needsImageReminder) {
      setImageReminderOpen(true)
      return
    }
    await performSave()
  }

  const performSave = async () => {
    if (listStale || savingRef.current || testingRef.current) return
    savingRef.current = true
    const providerName = name.trim()
    const providerUrl = normalizeBaseUrl(apiUrl, apiStyle)
    setSaving(true)
    setError('')
    setNotice('')
    let mutationCompleted = false
    try {
      if (provider) {
        const payload: ModelProviderUpdateDto = {
          // 连接测试（无论成功还是失败）都会推进后端版本，这里始终用采用到的最新版本保存。
          version: version ?? provider.version,
          name: providerName,
          api_url: providerUrl,
          api_style: apiStyle,
          headers,
          models: publicModels(models),
          ...(apiKey.trim()
            ? {
                api_key: apiKey.trim(),
                replace_api_key: true,
                confirm_replace_api_key: true,
              }
            : usingSavedKeyOnChangedEndpoint
              ? { confirm_reuse_api_key: true }
              : {}),
        }
        const saved = await updateModelProvider(provider.id, payload)
        setVersion(saved.version)
      } else {
        await createModelProvider({
          name: providerName,
          provider_type: 'custom',
          api_url: providerUrl,
          api_key: apiKey.trim(),
          api_style: apiStyle,
          headers,
          models: publicModels(models),
          enabled: true,
        })
      }
      mutationCompleted = true
      await onSaved()
      onClose()
    } catch (cause) {
      if (mutationCompleted) {
        setPendingRefresh('saved')
        setNotice('服务已保存，但配置列表刷新失败，请重新读取最新状态。')
        return
      }
      const view = toErrorView(cause)
      if (view.conflict) {
        // 冲突说明别的管理员已经改过；不拿服务端版本自动重写，保留输入让管理员确认后重试。
        setError('配置已被其他管理员更新。请关闭对话框刷新后重试，当前输入尚未丢失。')
      } else {
        // 保存失败也可能是连接测试未通过：详情里带着已写入的版本，采用它再重试。
        const writtenVersion = versionFromFailureDetails(view.details)
        if (writtenVersion !== null) setVersion(writtenVersion)
        setError(view.message)
      }
      await refreshParentList()
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }

  /** 写入或测试可能改变服务商状态与版本；刷新父列表，不关闭对话框、不清空输入。 */
  const refreshParentList = async () => {
    try {
      await onSaved()
    } catch {
      setPendingRefresh('retry')
      setNotice('配置列表刷新失败，请重新读取后再操作。')
    }
  }

  const reloadList = async () => {
    if (savingRef.current || testingRef.current) return
    savingRef.current = true
    setSaving(true)
    try {
      await onSaved()
      if (savedNeedsRefresh) onClose()
      else {
        setPendingRefresh(null)
        setNotice('')
      }
    } catch {
      setNotice('配置列表刷新失败，请重新读取后再操作。')
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }

  const selectedTestModel = useMemo(
    () => (testModelId && models.some((item) => item.id === testModelId) ? testModelId : ''),
    [models, testModelId],
  )
  const probeSnapshotKey = useMemo(
    () => JSON.stringify({
      normalizedUrl,
      apiKey,
      apiStyle,
      headers,
      selectedTestModel,
      models: models.map((item) => [item.id, item.supports_chat, item.supports_embeddings]),
    }),
    [apiKey, apiStyle, headers, models, normalizedUrl, selectedTestModel],
  )

  /** 执行测试并采用后端写入的版本；失败原因只用共享的白名单文案。 */
  const runProviderTest = async (target: ModelProviderDto, snapshot: string, seq: number) => {
    try {
      const result = await testModelProvider(target.id, version ?? target.version, selectedTestModel || undefined)
      setVersion(result.version)
      if (probeSeqRef.current !== seq) return
      if (result.status !== 'success') {
        setTestResult({
          ok: false,
          source: 'saved',
          snapshot,
          text: connectionFailureText(result.failure_reason) || '模型连接测试失败，请检查服务地址和配置。',
        })
        return
      }
      setTestResult({
        ok: true,
        source: 'saved',
        snapshot,
        text: `连接成功 · ${result.probe_kind} · ${Math.round(result.latency_ms)} ms${result.model_name ? ` · ${result.model_name}` : ''}`,
      })
    } catch (cause) {
      const view = toErrorView(cause)
      // 测试失败同样会让后端写入新版本；采用它，下一次测试或保存才不会再用过期版本。
      const writtenVersion = versionFromFailureDetails(view.details)
      if (writtenVersion !== null) setVersion(writtenVersion)
      if (probeSeqRef.current !== seq) return
      setTestResult({ ok: false, source: 'saved', snapshot, text: view.message })
    }
  }

  const test = async () => {
    if (listStale || !provider || dirty || testingRef.current || savingRef.current) return
    testingRef.current = true
    const seq = ++probeSeqRef.current
    const snapshot = probeSnapshotKey
    setTesting(true)
    setTestResult(null)
    setNotice('')
    try {
      await runProviderTest(provider, snapshot, seq)
      await refreshParentList()
    } finally {
      testingRef.current = false
      setTesting(false)
    }
  }

  const canProbeDraft = Boolean(
    !saving
    && !testing
    && !listStale
    && normalizedUrl
    && !currentUrlIssue
    && !headerIssue
    && !capabilityConflict
    && !missingModelType
    && !requiresFreshHeaders
    && models.length > 0
    && hasUsableCredentialForSubmit,
  )

  /** 保存前用当前草稿直接探测，不落库也不修改服务端版本；结果仅绑定发起时的表单快照。 */
  const probeDraft = async () => {
    if (!canProbeDraft || testingRef.current || savingRef.current) return
    const targetModel = models.find((item) => item.id === selectedTestModel)
      ?? models.find((item) => item.supports_chat)
      ?? models[0]
    if (!targetModel) return
    testingRef.current = true
    const seq = ++probeSeqRef.current
    const snapshot = probeSnapshotKey
    setTesting(true)
    setTestResult(null)
    setNotice('')
    try {
      const probeKind = targetModel.supports_chat ? 'chat' : 'embedding'
      const payload: ModelProviderProbeRequestDto = {
        api_url: normalizedUrl,
        api_key: apiKey.trim() || undefined,
        model_name: targetModel.id,
        probe_kind: probeKind,
        api_style: apiStyle,
        headers,
        provider_id: provider?.id,
        ...(retainedKeyOnChangedEndpoint ? { confirm_reuse_api_key: true } : {}),
      }
      const result = await probeModelProviderDraft(payload)
      if (probeSeqRef.current !== seq) return
      if (result.status === 'success') {
        setTestResult({
          ok: true,
          source: 'draft',
          snapshot,
          text: `草稿连接成功 · ${result.probe_kind || probeKind} · ${Math.round(result.latency_ms)} ms · ${targetModel.id}`,
        })
      } else {
        setTestResult({
          ok: false,
          source: 'draft',
          snapshot,
          text: connectionFailureText(result.failure_reason) || '草稿连接测试失败，请检查地址、密钥与模型配置。',
        })
      }
    } catch (cause) {
      if (probeSeqRef.current !== seq) return
      setTestResult({ ok: false, source: 'draft', snapshot, text: toErrorView(cause).message })
    } finally {
      testingRef.current = false
      setTesting(false)
    }
  }

  const canSave = Boolean(
    !saving
    && !testing
    && !listStale
    && name.trim()
    && normalizedUrl
    && !currentUrlIssue
    && !headerIssue
    && !capabilityConflict
    && !missingModelType
    && !invalidModelLimits
    && models.length
    && (editing || apiKey.trim().length >= 8),
  )
  const styleHint = API_STYLES.find((item) => item.value === apiStyle)?.hint

  const fieldsDisabled = saving || listStale
  const hasConfirmModal = imageReminderOpen || impactConfirmOpen || discardOpen
  const hasSubModal = advancedOpen || hasConfirmModal

  return createPortal(
    <dialog
      ref={dialogRef}
      aria-modal="true"
      aria-labelledby={titleId}
      className="provider-setup-overlay"
      onCancel={(event) => {
        event.preventDefault()
        if (saving || testing) return
        if (discardOpen) setDiscardOpen(false)
        else if (imageReminderOpen || impactConfirmOpen) return
        else if (advancedOpen) setAdvancedOpen(false)
        else requestClose()
      }}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !hasSubModal) requestClose()
      }}
    >
      <section
        className="provider-setup-dialog"
        inert={hasSubModal}
        aria-hidden={hasSubModal || undefined}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header className="provider-setup-head">
          <h2 id={titleId}>{editing ? '编辑 AI 服务' : '添加 AI 服务'}</h2>
          <div className="provider-setup-actions">
            <button type="button" ref={advancedButton} disabled={fieldsDisabled || testing} onClick={() => setAdvancedOpen(true)}>高级设置</button>
            {provider ? (
              <button type="button" disabled={fieldsDisabled || testing || dirty} onClick={() => void test()}>{testing ? '测试中' : '测试已保存配置'}</button>
            ) : null}
            {!provider || dirty ? (
              <button type="button" disabled={!canProbeDraft} onClick={() => void probeDraft()}>{testing ? '测试中' : '测试草稿连接'}</button>
            ) : null}
            <button type="button" disabled={saving || testing} onClick={requestClose}>取消</button>
            <button type="button" className="primary" disabled={!canSave} onClick={() => void save()}>{saving ? '保存中' : '保存服务'}</button>
          </div>
        </header>

        <div className="provider-setup-body">
          {error ? <p role="alert" className="provider-setup-error">{error}</p> : null}
          {notice ? <p role="status" className="provider-model-notice">{notice}</p> : null}
          {listStale ? <button type="button" className="provider-icon-text-button self-start" disabled={saving} onClick={() => void reloadList()}>重新读取</button> : null}
          {provider && dirty && !savedNeedsRefresh ? <p role="status" className="provider-model-notice">存在未保存修改，请先保存后再测试已保存配置，或点击「测试草稿连接」验证当前表单。</p> : null}
          {retainedKeyOnChangedEndpoint && !currentUrlIssue ? (
            <p role="status" className="provider-model-notice">
              接口地址已变更，已保留 API Key。仅在手动获取或刷新模型列表、测试草稿连接或保存服务时使用。
            </p>
          ) : null}
          {requiresFreshHeaders ? <p role="alert" className="provider-setup-error">接口地址已变更，为防止旧凭据发往新端点，请在「高级设置」中重新填写或移除已保存的自定义请求头。</p> : null}
          {capabilityConflict ? <p role="alert" className="provider-setup-error">当前接口格式不支持向量请求。请为相关模型选择其他类型，或更换接口格式。</p> : null}
          {missingModelType ? <p role="alert" className="provider-setup-error">有模型未声明对话或向量能力，请为它选择一种类型。</p> : null}
          {invalidModelLimits ? <p role="alert" className="provider-setup-error">上下文窗口和最大输出 tokens 必须为 1 至 1,000,000 的整数。</p> : null}
          {impactedBindings.length > 0 ? (
            <div role="alert" className="provider-setup-error">
              <p>
                {primaryImpacts.length > 0 && fallbackImpacts.length > 0
                  ? '当前修改会影响以下已绑定用途（主模型将不可用，备用模型将失去自动降级能力）：'
                  : primaryImpacts.length > 0
                    ? '当前修改会影响以下已绑定用途（保存后对应用途将不可用）：'
                    : '当前修改会影响以下用途的备用模型（保存后将失去自动降级能力，不影响主模型）：'}
              </p>
              <ul className="mt-1 list-disc pl-5">
                {impactedBindings.map((item) => (
                  <li key={item.key}>
                    {item.title}（{item.modelName}{item.role === 'fallback' ? ' · 备用模型' : ''}）：{item.reason}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {editing && hasEnteredApiKey ? <p className="provider-model-notice">保存新 API Key 将替换原密钥，并按现有安全流程验证连接；可能产生测试请求。</p> : null}
          <div className="provider-credentials">
            {editing ? null : (
              <label className="provider-service-field">
                <span>服务商预设</span>
                <select value={presetId} disabled={fieldsDisabled || testing} onChange={(event) => choosePreset(event.target.value)}>
                  {PROVIDER_PRESETS.map((preset) => <option key={preset.id} value={preset.id}>{preset.name}</option>)}
                </select>
              </label>
            )}
            <div className="provider-field-row provider-identity-row">
              <label><span>名称</span><input ref={nameRef} value={name} maxLength={128} disabled={fieldsDisabled} onChange={(event) => { setName(event.target.value); setError('') }} /></label>
              <label><span>接口地址</span><input type="url" inputMode="url" value={apiUrl} placeholder="http://localhost:11434/v1 或 https://api.example.com/v1" aria-invalid={urlTouched && Boolean(currentUrlIssue)} disabled={fieldsDisabled} onChange={(event) => { setPresetId('custom'); changeEndpoint(event.target.value, apiStyle); setError('') }} onBlur={() => { setUrlTouched(true); setApiUrl(normalizedUrl) }} />{urlTouched && currentUrlIssue ? <small>{currentUrlIssue}</small> : <small>支持本机、局域网和公网 http(s) 服务。</small>}</label>
            </div>
            <div className="provider-field-row provider-auth-row">
              <label>
                <span>API Key {hasSavedApiKey ? <em>留空则保持原密钥</em> : null}</span>
                <MaskedApiKeyInput
                  value={apiKey}
                  hasSavedValue={hasSavedApiKey}
                  disabled={fieldsDisabled}
                  onChange={handleApiKeyChange}
                />
              </label>
              <label><span>接口格式</span><select value={apiStyle} disabled={fieldsDisabled} onChange={(event) => chooseApiStyle(event.target.value as ProviderApiStyle)}>{API_STYLES.map((style) => <option key={style.value} value={style.value}>{style.label}</option>)}</select><small>{styleHint}</small></label>
            </div>
            {models.length > 1 ? (
              <label>
                <span>测试模型</span>
                <select
                  aria-label="测试模型"
                  value={selectedTestModel}
                  disabled={fieldsDisabled || testing}
                  onChange={(event) => setTestModelId(event.target.value)}
                >
                  <option value="">默认测试模型</option>
                  {models.map((item) => (
                    <option key={item.id} value={item.id}>{item.alias || item.display_name || item.id}</option>
                  ))}
                </select>
              </label>
            ) : null}
            {testResult && testResult.snapshot === probeSnapshotKey && (testResult.source === 'draft' || !provider || !dirty) ? (
              <p role={testResult.ok ? 'status' : 'alert'} className={testResult.ok ? 'provider-test-result' : 'provider-setup-error'}>
                {testResult.text}
              </p>
            ) : null}
          </div>

          <ModelSelectionPanes
            discovery={discovery}
            models={models}
            savedModels={endpointChanged ? undefined : savedModels}
            apiStyle={apiStyle}
            busy={fieldsDisabled}
            onReload={discovery.reload}
            onChange={setModels}
          />
        </div>
      </section>

      {advancedOpen ? (
        <div className="provider-advanced-overlay" role="presentation" onMouseDown={(event) => { event.stopPropagation(); if (event.target === event.currentTarget) setAdvancedOpen(false) }}>
          <section role="dialog" aria-modal="true" aria-labelledby={advancedTitleId} className="provider-advanced-dialog" onMouseDown={(event) => event.stopPropagation()}>
            <header><h3 id={advancedTitleId}>高级设置</h3><button type="button" ref={advancedClose} onClick={() => setAdvancedOpen(false)}>关闭</button></header>
            {headerIssue ? <p role="alert" className="provider-setup-error">{headerIssue}</p> : null}
            <ProviderHeadersEditor pairs={headerPairs} disabled={fieldsDisabled} onChange={setHeaderPairs} />
          </section>
        </div>
      ) : null}

      <ConfirmDialog
        open={imageReminderOpen}
        title="所选聊天模型都没有声明图片能力"
        description="需要图片输入的角色只能选择支持图片的模型。若此服务提供这类模型，请在「模型能力」中选择「多模态视觉」。"
        confirmLabel="仍然保存"
        busyLabel="保存中"
        busy={saving}
        onCancel={() => setImageReminderOpen(false)}
        onConfirm={async () => {
          setImageReminderOpen(false)
          await performSave()
        }}
      />

      <ConfirmDialog
        open={impactConfirmOpen}
        title={
          primaryImpacts.length > 0 && fallbackImpacts.length > 0
            ? '保存将影响部分用途的主模型与备用降级'
            : primaryImpacts.length > 0
              ? '保存将导致部分已绑定用途不可用'
              : '保存将导致部分用途失去备用降级能力'
        }
        description={`以下角色依赖被移除的模型或已取消的能力：${impactedBindings.map((item) => `${item.title}（${item.modelName}${item.role === 'fallback' ? ' · 备用模型' : ''}：${item.reason}）`).join('；')}。现有绑定需在「业务模型分配」中单独调整。确认继续保存吗？`}
        confirmLabel="仍然保存"
        busyLabel="保存中"
        busy={saving}
        danger
        onCancel={() => setImpactConfirmOpen(false)}
        onConfirm={async () => {
          setImpactConfirmOpen(false)
          await performSave()
        }}
      />

      <ConfirmDialog
        open={discardOpen}
        title="放弃未保存的修改？"
        description="关闭弹窗会丢弃当前表单中的未保存修改，不会改变已保存的服务商配置。"
        confirmLabel="放弃修改并关闭"
        danger
        onCancel={() => setDiscardOpen(false)}
        onConfirm={onClose}
      />
    </dialog>,
    document.body,
  )
}
