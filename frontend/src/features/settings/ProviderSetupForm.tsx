'use client'

/**
 * 添加 / 编辑服务商的表单，字段顺序与分支与 PI-Desktop 的
 * ProviderSetupDialog 一致：
 *
 * - 命名服务：只需「服务 + API Key」，名称与地址来自预设，另有一行主机摘要；
 * - 自定义服务：需要「名称 + API 地址 + API Key」；
 * - 高级：命名服务可覆盖显示名称。
 *
 * 与 PI-Desktop 的差异只有一处：那边模型列表从端点拉取，本仓库没有模型发现
 * 接口，因此「模型」留在常用路径上——它既用于保存前连接测试，也会生成一条
 * 对应的向量配置草稿。
 */

import { useState } from 'react'

import type { ModelProviderDto } from '@/lib/api'
import { ServicePicker } from './ServicePicker'
import {
  CUSTOM_SERVICE,
  NAMED_ENDPOINT_PRESETS,
  endpointHost,
  getBaseUrlIssue,
  matchNamedPreset,
  normalizeBaseUrlInput,
} from './providerPresets'

export interface ProviderFormPayload {
  name: string
  providerType: string
  apiUrl: string
  apiKey: string
  modelName: string
}

export interface ProviderSetupFormProps {
  title: string
  busy: boolean
  probing?: boolean
  /** 编辑已有服务商时传入，用于回填服务与名称。 */
  provider?: ModelProviderDto | null
  /** 仅替换密钥时只显示密钥输入。 */
  keyOnly?: boolean
  /** 保存前的连接测试结论文本；null 表示尚未测试。 */
  probeStatus?: { text: string; tone: string } | null
  onProbe?: (payload: ProviderFormPayload) => void
  onCancel: () => void
  onSave: (payload: ProviderFormPayload) => void
}

export function ProviderSetupForm({
  title,
  busy,
  probing = false,
  provider = null,
  keyOnly = false,
  probeStatus = null,
  onProbe,
  onCancel,
  onSave,
}: ProviderSetupFormProps) {
  const matched = provider
    ? matchNamedPreset({ providerType: provider.provider_type, baseUrl: provider.api_url })
    : undefined
  const [service, setService] = useState(matched?.id ?? (provider ? CUSTOM_SERVICE : ''))
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState(provider && !matched ? provider.api_url : '')
  const [apiKey, setApiKey] = useState('')
  const [modelName, setModelName] = useState('')
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [baseUrlTouched, setBaseUrlTouched] = useState(false)

  const preset = NAMED_ENDPOINT_PRESETS.find((item) => item.id === service)
  const named = Boolean(preset)
  const custom = service === CUSTOM_SERVICE
  const resolvedName = preset ? name.trim() || preset.name : name.trim()
  const resolvedBaseUrl = preset ? preset.baseUrl : normalizeBaseUrlInput(baseUrl)
  const resolvedProviderType = preset?.providerType ?? 'custom'
  const baseUrlIssue = getBaseUrlIssue(resolvedBaseUrl)
  const baseUrlError = baseUrlTouched && baseUrlIssue ? '请输入不含账号、查询参数或锚点的 http(s) 地址。' : null

  const payload: ProviderFormPayload = {
    name: resolvedName,
    providerType: resolvedProviderType,
    apiUrl: resolvedBaseUrl,
    apiKey,
    modelName: modelName.trim(),
  }
  const missing = !service
    ? '请先选择服务。'
    : keyOnly
      ? apiKey.trim().length < 8
        ? 'API Key 至少需要 8 个字符。'
        : null
      : !apiKey.trim()
        ? '请填写 API Key。'
        : !payload.modelName
          ? '请填写模型；它用于连接测试并生成默认向量配置。'
          : custom && !resolvedName
            ? '请填写名称。'
            : custom && !resolvedBaseUrl.trim()
              ? '请填写 API 地址。'
              : baseUrlIssue
                ? 'API 地址无效。'
                : null

  return (
    <section className="rounded-xl border border-slate-300 bg-slate-50 p-4">
      <h3 className="font-semibold">{title}</h3>

      {!keyOnly ? (
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1 text-sm">
            服务
            <ServicePicker
              value={service}
              disabled={busy}
              onChange={(next) => {
                setService(next)
                setBaseUrlTouched(false)
              }}
            />
          </label>
          {named ? (
            <label className="grid gap-1 text-sm">
              API Key
              <input
                type="password"
                autoComplete="new-password"
                value={apiKey}
                disabled={busy}
                placeholder="sk-…"
                onChange={(event) => setApiKey(event.target.value)}
                className="rounded-lg border border-slate-300 px-3 py-2 font-mono"
              />
            </label>
          ) : null}
        </div>
      ) : null}

      {named && resolvedBaseUrl ? (
        <p title={resolvedBaseUrl} className="mt-2 font-mono text-xs text-slate-500">
          {endpointHost(resolvedBaseUrl)}
        </p>
      ) : null}

      {custom ? (
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1 text-sm">
            名称
            <input
              value={name}
              disabled={busy}
              onChange={(event) => setName(event.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-2"
            />
          </label>
          <label className="grid gap-1 text-sm">
            API 地址
            <input
              type="url"
              inputMode="url"
              autoComplete="url"
              placeholder="https://api.example.com/v1"
              value={baseUrl}
              disabled={busy}
              aria-invalid={Boolean(baseUrlError)}
              onChange={(event) => {
                setBaseUrl(event.target.value)
                setBaseUrlTouched(true)
              }}
              onBlur={() => setBaseUrlTouched(true)}
              className="rounded-lg border border-slate-300 px-3 py-2 font-mono"
            />
          </label>
          {baseUrlError ? (
            <p role="alert" className="text-xs text-red-700 sm:col-span-2">{baseUrlError}</p>
          ) : null}
          <label className="grid gap-1 text-sm">
            API Key
            <input
              type="password"
              autoComplete="new-password"
              value={apiKey}
              disabled={busy}
              placeholder="sk-…"
              onChange={(event) => setApiKey(event.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-2 font-mono"
            />
          </label>
        </div>
      ) : null}

      {!keyOnly ? (
        <label className="mt-3 grid gap-1 text-sm">
          模型
          <input
            value={modelName}
            disabled={busy}
            placeholder={named ? '例如 Qwen/Qwen3-Embedding-8B' : '例如 text-embedding-3-large'}
            onChange={(event) => setModelName(event.target.value)}
            className="rounded-lg border border-slate-300 px-3 py-2"
          />
          <span className="text-xs text-slate-500">用于保存前连接测试，并生成一条对应的向量配置草稿。</span>
        </label>
      ) : null}

      {keyOnly ? (
        <label className="mt-4 grid gap-1 text-sm">
          新 API Key
          <input
            type="password"
            autoComplete="new-password"
            value={apiKey}
            disabled={busy}
            placeholder="sk-…"
            onChange={(event) => setApiKey(event.target.value)}
            className="rounded-lg border border-slate-300 px-3 py-2 font-mono"
          />
        </label>
      ) : null}

      {!keyOnly ? (
        <div className="mt-3">
          {advancedOpen ? (
            <div className="grid gap-3 rounded-lg border border-slate-200 bg-white p-3">
              <label className="grid gap-1 text-sm">
                显示名称
                <input
                  value={name}
                  disabled={busy || custom}
                  placeholder={preset?.name ?? '自定义名称'}
                  onChange={(event) => setName(event.target.value)}
                  className="rounded-lg border border-slate-300 px-3 py-2 disabled:bg-slate-100"
                />
              </label>
              <p className="text-xs text-slate-500">
                {custom
                  ? '自定义服务的名称在上面填写。'
                  : `留空则使用 ${preset?.name ?? '预设名称'}。`}
              </p>
            </div>
          ) : null}
          <button
            type="button"
            disabled={busy}
            onClick={() => setAdvancedOpen((current) => !current)}
            className="mt-2 text-xs text-slate-600 hover:text-slate-950 disabled:opacity-50"
          >
            {advancedOpen ? '收起高级选项' : '高级选项'}
          </button>
        </div>
      ) : null}

      {probeStatus ? (
        <p role="status" className={`mt-3 rounded-lg p-2 text-xs ${probeStatus.tone}`}>{probeStatus.text}</p>
      ) : null}
      {!keyOnly && missing && apiKey ? (
        <p className="mt-2 text-xs text-amber-800">{missing}</p>
      ) : null}

      <div className="mt-4 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy || Boolean(missing)}
          onClick={() => onSave(payload)}
          className="rounded-lg bg-slate-950 px-3 py-2 text-sm text-white disabled:opacity-50"
        >
          {busy ? '保存中' : '保存'}
        </button>
        {onProbe ? (
          <button
            type="button"
            disabled={busy || probing || Boolean(missing)}
            onClick={() => onProbe(payload)}
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50"
          >
            {probing ? '测试中' : '测试连接'}
          </button>
        ) : null}
        <button
          type="button"
          disabled={busy}
          onClick={onCancel}
          className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
        >
          取消
        </button>
      </div>
    </section>
  )
}
