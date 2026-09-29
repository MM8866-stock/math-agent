// 模块职责：前端业务功能模块（frontend/src/features/settings/ProviderSetupDialog.tsx）。

'use client'

import { useEffect, useId, useMemo, useRef, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  createModelProvider,
  testModelProvider,
  updateModelProvider,
  type ModelProviderDto,
  type ModelProviderModelInputDto,
  type ProviderApiStyle,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

import { ModelSelectionPanes, publicModels } from './ModelSelectionPanes'
import {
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
    key,
    value: provider?.header_masks[key] || '****',
  }))
}

function validateHeaders(pairs: HeaderPair[]) {
  const seen = new Set<string>()
  for (const pair of pairs) {
    const key = pair.key.trim()
    if (!key && !pair.value) continue
    if (!key || !pair.value) return '请求头名称和值必须同时填写。'
    if (!/^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/.test(key)) return `请求头名称无效：${key}`
    if (/^(authorization|proxy-authorization|cookie|set-cookie|host|content-length|transfer-encoding|connection)$/i.test(key)) return `请求头由系统管理，不能自定义：${key}`
    const normalized = key.toLowerCase()
    if (seen.has(normalized)) return `请求头名称重复：${key}`
    if (/\r|\n/.test(pair.value)) return `请求头值不能包含换行：${key}`
    seen.add(normalized)
  }
  return null
}

export function ProviderSetupDialog({
  provider,
  onClose,
  onSaved,
}: {
  provider?: ModelProviderDto | null
  onClose: () => void
  onSaved: () => Promise<void>
}) {
  const titleId = useId()
  const advancedTitleId = useId()
  const editing = Boolean(provider)
  const nameRef = useRef<HTMLInputElement>(null)
  const [name, setName] = useState(provider?.name || '')
  const [apiUrl, setApiUrl] = useState(provider?.api_url || '')
  const [apiKey, setApiKey] = useState('')
  const [apiStyle, setApiStyle] = useState<ProviderApiStyle>(provider?.api_style || 'chat_completions')
  const [models, setModels] = useState<ModelProviderModelInputDto[]>(() => publicModels(provider?.models || []))
  const [headerPairs, setHeaderPairs] = useState<HeaderPair[]>(() => initialHeaders(provider))
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [error, setError] = useState('')
  const [testResult, setTestResult] = useState('')
  const [urlTouched, setUrlTouched] = useState(false)
  const [imageReminderOpen, setImageReminderOpen] = useState(false)

  const headers = useMemo(() => pairsToHeaders(headerPairs), [headerPairs])
  const normalizedUrl = normalizeBaseUrl(apiUrl, apiStyle)
  const currentUrlIssue = apiUrl.trim() ? urlIssue(normalizedUrl) : null
  const headerIssue = validateHeaders(headerPairs)
  const canUseSavedSecret = Boolean(provider && normalizedUrl === provider.api_url)
  const discoveryActive = !currentUrlIssue && Boolean(normalizedUrl) && (Boolean(apiKey.trim()) || canUseSavedSecret)
  const discovery = useProviderModels(
    discoveryActive,
    { apiUrl: normalizedUrl, apiKey, apiStyle, headers },
    provider,
  )

  useEffect(() => {
    nameRef.current?.focus()
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || saving) return
      // 图片能力提醒开着时，Esc 只关提醒，不关整个配置对话框。
      if (imageReminderOpen) return
      if (advancedOpen) setAdvancedOpen(false)
      else onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [advancedOpen, imageReminderOpen, onClose, saving])

  const chooseApiStyle = (next: ProviderApiStyle) => {
    setApiStyle(next)
    setApiUrl((current) => normalizeBaseUrl(current, next))
    if (next === 'responses' || next === 'anthropic_messages') {
      setModels((current) => current.map((model) => ({ ...model, supports_embeddings: false })))
    }
    setError('')
  }

  // 图片能力是题目定位与视觉识别的前提。这里只在保存前提醒一次，不阻断保存：
  // 服务商也可能稍后再补上能力标记，或本来就只用于文本用途。
  const chatModelsMissingImages = models.filter((model) => model.supports_chat)
  const needsImageReminder = chatModelsMissingImages.length > 0
    && chatModelsMissingImages.every((model) => model.supports_images !== true)

  const save = async () => {
    const providerName = name.trim()
    const providerUrl = normalizeBaseUrl(apiUrl, apiStyle)
    const issue = urlIssue(providerUrl)
    if (!providerName || issue || headerIssue || models.length === 0 || (!editing && apiKey.trim().length < 8)) {
      setUrlTouched(true)
      setError(
        !providerName
          ? '请填写名称。'
          : issue || headerIssue || (!models.length ? '请至少添加一个模型。' : 'API Key 至少需要 8 个字符。'),
      )
      return
    }
    if (models.some((model) => !model.supports_chat && !model.supports_embeddings)) {
      setError('每个模型必须至少支持聊天或向量用途。')
      return
    }
    if (needsImageReminder) {
      setImageReminderOpen(true)
      return
    }
    await performSave()
  }

  const performSave = async () => {
    const providerName = name.trim()
    const providerUrl = normalizeBaseUrl(apiUrl, apiStyle)
    setSaving(true)
    setError('')
    try {
      if (provider) {
        await updateModelProvider(provider.id, {
          version: provider.version,
          name: providerName,
          api_url: providerUrl,
          api_style: apiStyle,
          headers,
          models,
          ...(apiKey.trim() ? {
            api_key: apiKey.trim(),
            replace_api_key: true,
            confirm_replace_api_key: true,
          } : {}),
        })
      } else {
        await createModelProvider({
          name: providerName,
          provider_type: 'custom',
          api_url: providerUrl,
          api_key: apiKey.trim(),
          api_style: apiStyle,
          headers,
          models,
          enabled: true,
        })
      }
      await onSaved()
      onClose()
    } catch (cause) {
      const view = toErrorView(cause)
      if (view.conflict) {
        setError('配置已被其他管理员更新。请关闭对话框刷新后重试，当前输入尚未丢失。')
      } else {
        setError(view.message)
      }
    } finally {
      setSaving(false)
    }
  }

  const test = async () => {
    if (!provider) return
    setTesting(true)
    setTestResult('')
    try {
      const result = await testModelProvider(provider.id, provider.version)
      setTestResult(`连接成功 · ${result.probe_kind} · ${Math.round(result.latency_ms)} ms${result.model_name ? ` · ${result.model_name}` : ''}`)
    } catch (cause) {
      setTestResult(toErrorView(cause).message)
    } finally {
      setTesting(false)
    }
  }

  const canSave = Boolean(
    !saving
    && name.trim()
    && normalizedUrl
    && !currentUrlIssue
    && !headerIssue
    && models.length
    && (editing || apiKey.trim().length >= 8),
  )
  const styleHint = API_STYLES.find((item) => item.value === apiStyle)?.hint

  return (
    <div className="provider-setup-overlay" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !saving) onClose() }}>
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="provider-setup-dialog"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header className="provider-setup-head">
          <h2 id={titleId}>{editing ? '编辑 AI 服务' : '添加 AI 服务'}</h2>
          <div className="provider-setup-actions">
            <button type="button" disabled={saving} onClick={() => setAdvancedOpen(true)}>高级设置</button>
            {provider ? <button type="button" disabled={saving || testing} onClick={() => void test()}>{testing ? '测试中' : '测试连接'}</button> : null}
            <button type="button" disabled={saving} onClick={onClose}>取消</button>
            <button type="button" className="primary" disabled={!canSave} onClick={() => void save()}>{saving ? '保存中' : '保存服务'}</button>
          </div>
        </header>

        <div className="provider-setup-body">
          {error ? <p role="alert" className="provider-setup-error">{error}</p> : null}
          <div className="provider-credentials">
            <label className="provider-service-field">
              <span>服务</span>
              <select value="custom" disabled><option value="custom">自定义端点</option></select>
            </label>
            <div className="provider-field-row provider-identity-row">
              <label><span>名称</span><input ref={nameRef} value={name} maxLength={128} disabled={saving} onChange={(event) => { setName(event.target.value); setError('') }} /></label>
              <label><span>接口地址</span><input type="url" inputMode="url" value={apiUrl} placeholder="http://localhost:11434/v1 或 https://api.example.com/v1" aria-invalid={urlTouched && Boolean(currentUrlIssue)} disabled={saving} onChange={(event) => { setApiUrl(event.target.value); setError('') }} onBlur={() => { setUrlTouched(true); setApiUrl(normalizedUrl) }} />{urlTouched && currentUrlIssue ? <small>{currentUrlIssue}</small> : <small>支持本机、局域网和公网 http(s) 服务。</small>}</label>
            </div>
            <div className="provider-field-row provider-auth-row">
              <label><span>API Key {editing ? <em>留空则保持原密钥</em> : null}</span><input type="password" autoComplete="new-password" value={apiKey} placeholder="sk-..." disabled={saving} onChange={(event) => { setApiKey(event.target.value); setError('') }} /></label>
              <label><span>接口格式</span><select value={apiStyle} disabled={saving} onChange={(event) => chooseApiStyle(event.target.value as ProviderApiStyle)}>{API_STYLES.map((style) => <option key={style.value} value={style.value}>{style.label}</option>)}</select><small>{styleHint}</small></label>
            </div>
            {testResult ? <p className="provider-test-result">{testResult}</p> : null}
          </div>

          <ModelSelectionPanes
            discovery={discovery}
            models={models}
            apiStyle={apiStyle}
            busy={saving}
            onReload={discovery.reload}
            onChange={setModels}
          />
        </div>
      </section>

      {advancedOpen ? (
        <div className="provider-advanced-overlay" role="presentation" onMouseDown={(event) => { event.stopPropagation(); if (event.target === event.currentTarget) setAdvancedOpen(false) }}>
          <section role="dialog" aria-modal="true" aria-labelledby={advancedTitleId} className="provider-advanced-dialog" onMouseDown={(event) => event.stopPropagation()}>
            <header><h3 id={advancedTitleId}>高级设置</h3><button type="button" onClick={() => setAdvancedOpen(false)}>关闭</button></header>
            {headerIssue ? <p role="alert" className="provider-setup-error">{headerIssue}</p> : null}
            <ProviderHeadersEditor pairs={headerPairs} disabled={saving} onChange={setHeaderPairs} />
          </section>
        </div>
      ) : null}

      <ConfirmDialog
        open={imageReminderOpen}
        title="所选聊天模型都没有声明图片能力"
        description={`题目定位与视觉识别需要能接收图片的模型；继续保存后，这两条识别路径会不可用，导入时会被拒绝或退回文本路径。可以在「模型能力」里勾选「图像输入」，或改选支持图片的模型。${models.filter((model) => model.supports_chat).length > 1 ? '（当前已选多个聊天模型，只要有一个支持图片即可。）' : ''}`}
        confirmLabel="仍然保存"
        busyLabel="保存中"
        busy={saving}
        onCancel={() => setImageReminderOpen(false)}
        onConfirm={async () => {
          setImageReminderOpen(false)
          await performSave()
        }}
      />
    </div>
  )
}
