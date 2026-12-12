// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelSelectionPanes.tsx）。
/**
 * 模块职责：模型选择面板，负责展示发现到的模型、编辑自定义模型与能力标记。
 */

'use client'

import { ChevronDown, Plus, RefreshCw, Search, Trash2 } from 'lucide-react'
import { useId, useMemo, useState } from 'react'

import type {
  ModelProviderModelDto,
  ModelProviderModelInputDto,
  ModelProviderModelItemDto,
  ProviderApiStyle,
  ThinkingLevel,
} from '@/lib/api'

import {
  CHAT_TOKEN_DEFAULTS,
  getModelType,
  isModelTokenLimit,
  MAX_MODEL_TOKEN_LIMIT,
  maxThinkingLevel,
  MODEL_TYPES,
  normalizeThinkingLevels,
  resolveModelDefaults,
  resolveModelThinkingDefaults,
  supportsEmbeddingRequests,
  THINKING_LEVEL_LABELS,
  THINKING_LEVELS,
  thinkingLevelsUpTo,
} from './modelDefaults'
import type { ProviderModelsState } from './useProviderModels'

const TOKEN_FIELDS = [
  { field: 'context_window', label: '上下文窗口', presets: [128_000, 256_000, 512_000, MAX_MODEL_TOKEN_LIMIT] },
  { field: 'max_output_tokens', label: '最大输出 tokens', presets: [16_384, 65_536, 128_000, 262_144, 393_216] },
] as const

function formatTokenLimit(value: number): string {
  if (!isModelTokenLimit(value)) return '—'
  if (value >= 1_000_000) return `${Math.round(value / 1_000_000)}M`
  if (value >= 1000) return `${Math.round(value / 1000)}K`
  return String(value)
}

function discoveredModel(model: ModelProviderModelItemDto): ModelProviderModelInputDto {
  return {
    id: model.id,
    display_name: model.display_name || model.id,
    alias: model.alias,
    ...resolveModelDefaults(model.id, model),
    ...resolveModelThinkingDefaults(model.id, model),
    supports_documents: model.supports_documents,
    supports_tools: model.supports_tools,
    supports_structured_output: model.supports_structured_output,
    supports_temperature: model.supports_temperature ?? true,
    available_for_subagents: model.available_for_subagents ?? false,
    capabilities: model.capabilities || {},
    source: 'remote',
  }
}

function customModel(id: string): ModelProviderModelInputDto {
  return {
    id,
    display_name: id,
    alias: null,
    ...resolveModelDefaults(id),
    ...resolveModelThinkingDefaults(id),
    supports_documents: null,
    supports_tools: false,
    supports_structured_output: false,
    supports_temperature: true,
    available_for_subagents: false,
    capabilities: {},
    source: 'custom',
  }
}

function TokenLimits({ model }: { model: ModelProviderModelInputDto }) {
  const { context_window, max_output_tokens } = model
  return (
    <span className="provider-model-row-limit" title={`上下文窗口 ${context_window} / 最大输出 ${max_output_tokens}`}>
      {formatTokenLimit(context_window)} / {formatTokenLimit(max_output_tokens)}
    </span>
  )
}

function ModelCapabilityChip({ model }: { model: ModelProviderModelInputDto }) {
  const type = getModelType(model)
  const imageSupport = model.supports_images === null
    ? '未声明图片能力' : model.supports_images ? '支持图片' : '无图片能力'
  let label: string | undefined = type?.label
  if (!label) {
    if (model.supports_embeddings) label = model.supports_chat ? '对话与向量' : '向量'
    else label = model.supports_chat ? imageSupport : '能力待配置'
  }
  const tone = model.supports_images === true ? 'is-image' : 'is-unknown'
  return <span className={`provider-model-capability ${tone}`} title={imageSupport}>{label}</span>
}

function ModelOverrides({
  model,
  busy,
  onChange,
}: {
  model: ModelProviderModelInputDto
  busy: boolean
  onChange: (patch: Partial<ModelProviderModelInputDto>) => void
}) {
  const changeDefaultThinkingLevel = (value: string) => {
    const level = value ? (value as ThinkingLevel) : null
    if (!level) {
      onChange({ default_thinking_level: null })
      return
    }
    if (level === 'off') {
      if (model.supports_reasoning && !model.thinking_levels.includes('off')) {
        onChange({
          default_thinking_level: 'off',
          thinking_levels: normalizeThinkingLevels(['off', ...model.thinking_levels], true),
        })
      } else {
        onChange({ default_thinking_level: 'off' })
      }
      return
    }
    const currentCeiling = maxThinkingLevel(model)
    if (!model.supports_reasoning || THINKING_LEVELS.indexOf(level) > THINKING_LEVELS.indexOf(currentCeiling)) {
      onChange({
        default_thinking_level: level,
        supports_reasoning: true,
        thinking_levels: thinkingLevelsUpTo(level),
      })
      return
    }
    onChange({ default_thinking_level: level })
  }

  return (
    <details className="provider-model-overrides">
      <summary>高级覆盖</summary>
      <div className="provider-model-overrides-content">
        <div className="provider-model-number-grid">
          {TOKEN_FIELDS.map(({ field, label, presets }) => (
            <div key={field}>
              <label>
                <span>{label}</span>
                <input
                  type="number"
                  min={1}
                  max={MAX_MODEL_TOKEN_LIMIT}
                  aria-invalid={!isModelTokenLimit(model[field])}
                  disabled={busy}
                  value={Number.isNaN(model[field]) ? '' : model[field]}
                  onChange={(event) => onChange({ [field]: event.target.valueAsNumber })}
                />
              </label>
              <div className="provider-model-presets">
                {presets.map((value) => (
                  <button
                    key={value}
                    type="button"
                    title={String(value)}
                    disabled={busy}
                    className={model[field] === value ? 'selected' : ''}
                    onClick={() => onChange({ [field]: value })}
                  >
                    {formatTokenLimit(value)}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
        {model.supports_chat ? (
          <label className="provider-model-thinking">
            <span>默认思考级别</span>
            <select
              disabled={busy}
              value={model.default_thinking_level ?? ''}
              onChange={(event) => changeDefaultThinkingLevel(event.target.value)}
            >
              <option value="">使用模型默认值</option>
              {THINKING_LEVELS.map((level) => (
                <option key={level} value={level}>{level}</option>
              ))}
            </select>
          </label>
        ) : null}
        <small>保存后供后续调用使用，已发出的请求继续使用原值。</small>
      </div>
    </details>
  )
}

/** 渲染模型选择面板：已发现的模型列表与自定义模型入口。 */
export function ModelSelectionPanes({
  discovery,
  models,
  savedModels,
  apiStyle,
  busy = false,
  onReload,
  onChange,
}: {
  discovery: ProviderModelsState & { canReload: boolean }
  models: ModelProviderModelInputDto[]
  savedModels?: ModelProviderModelInputDto[]
  apiStyle: ProviderApiStyle
  busy?: boolean
  onReload: () => void
  onChange: (models: ModelProviderModelInputDto[]) => void
}) {
  const typeGroupId = useId()
  const [availableQuery, setAvailableQuery] = useState('')
  const [chosenQuery, setChosenQuery] = useState('')
  const [customId, setCustomId] = useState('')
  const [customError, setCustomError] = useState('')
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const embeddingAllowed = supportsEmbeddingRequests(apiStyle)
  const selected = useMemo(() => new Set(models.map((model) => model.id.toLowerCase())), [models])
  const savedById = useMemo(
    () => new Map(savedModels?.map((model) => [model.id.toLowerCase(), model])),
    [savedModels],
  )

  const rows = useMemo(() => {
    const incoming = discovery.source === 'cache'
      ? publicModels(discovery.models)
      : discovery.models.map(discoveredModel)
    const byId = new Map<string, ModelProviderModelInputDto>()
    for (const model of incoming) {
      const id = model.id.toLowerCase()
      byId.set(id, savedById.get(id) ?? model)
    }
    for (const model of models) {
      byId.set(model.id.toLowerCase(), model)
    }
    return [...byId.values()]
  }, [discovery.models, discovery.source, models, savedById])

  const available = useMemo(() => {
    const query = availableQuery.trim().toLowerCase()
    if (!query) return rows
    return rows.filter((model) =>
      model.id.toLowerCase().includes(query)
      || (model.display_name || '').toLowerCase().includes(query),
    )
  }, [availableQuery, rows])

  const chosen = useMemo(() => {
    const query = chosenQuery.trim().toLowerCase()
    if (!query) return models
    return models.filter((model) =>
      model.id.toLowerCase().includes(query)
      || (model.alias || '').toLowerCase().includes(query)
      || (model.display_name || '').toLowerCase().includes(query),
    )
  }, [chosenQuery, models])

  const update = (id: string, patch: Partial<ModelProviderModelInputDto>) => {
    onChange(models.map((model) => model.id === id ? { ...model, ...patch } : model))
  }

  const removeModels = (ids: Set<string>) => {
    onChange(models.filter((model) => !ids.has(model.id.toLowerCase())))
    if (expandedId && ids.has(expandedId.toLowerCase())) setExpandedId(null)
  }

  const toggle = (row: ModelProviderModelInputDto) => {
    const key = row.id.toLowerCase()
    if (selected.has(key)) {
      removeModels(new Set([key]))
      return
    }
    onChange([...models, row])
  }

  const selectedVisible = available.filter((model) => selected.has(model.id.toLowerCase())).length
  const allVisibleSelected = available.length > 0 && selectedVisible === available.length

  const toggleVisible = () => {
    const visible = new Set(available.map((model) => model.id.toLowerCase()))
    if (allVisibleSelected) {
      removeModels(visible)
      return
    }
    const additions = available
      .filter((row) => !selected.has(row.id.toLowerCase()))
    onChange([...models, ...additions])
  }

  const addCustom = () => {
    const id = customId.trim()
    if (!id) {
      setCustomError('请输入模型 ID。')
      return
    }
    const key = id.toLowerCase()
    if (selected.has(key)) {
      setCustomError('该模型已经添加。')
      return
    }
    const model = rows.find((row) => row.id.toLowerCase() === key) ?? savedById.get(key) ?? customModel(id)
    onChange([...models, model])
    setCustomId('')
    setCustomError('')
  }

  const restoreTokenDefaults = () => {
    const remote = new Map(discovery.source === 'cache'
      ? []
      : discovery.models.map((model) => [model.id.toLowerCase(), model]))
    onChange(models.map((model) => {
      const { context_window, max_output_tokens } = resolveModelDefaults(model.id, remote.get(model.id.toLowerCase()) ?? {
        supports_chat: model.supports_chat,
        supports_embeddings: model.supports_embeddings,
      })
      return { ...model, context_window, max_output_tokens }
    }))
  }

  return (
    <div className="provider-model-panes">
      <section className="provider-model-pane" aria-label="该服务的模型">
        <header className="provider-model-pane-head">
          <div className="provider-model-pane-title">
            <input
              type="checkbox"
              aria-label={allVisibleSelected ? '取消选择可见模型' : '选择全部可见模型'}
              checked={allVisibleSelected}
              disabled={busy || available.length === 0}
              ref={(node) => { if (node) node.indeterminate = selectedVisible > 0 && !allVisibleSelected }}
              onChange={toggleVisible}
            />
            <h4>该服务的模型</h4>
            <button
              type="button"
              disabled={busy || !discovery.canReload}
              className="provider-model-refresh"
              onClick={onReload}
            >
              <RefreshCw size={13} aria-hidden className={discovery.status === 'loading' ? 'is-spinning' : ''} />
              {discovery.status === 'loading' ? '获取中' : rows.length ? '刷新列表' : '获取列表'}
            </button>
          </div>
          <label className="provider-model-search">
            <Search size={14} aria-hidden />
            <input
              value={availableQuery}
              placeholder="搜索模型 ID"
              aria-label="搜索模型 ID"
              onChange={(event) => setAvailableQuery(event.target.value)}
            />
          </label>
        </header>
        {discovery.status === 'error' ? (
          <p role="alert" className="provider-model-notice">
            获取失败：{discovery.error || '请检查端点、密钥、接口格式或请求头。'}
            {rows.length ? ' 已保留上次成功列表。' : ' 仍可添加自定义模型。'}
          </p>
        ) : null}
        {discovery.truncated ? <p className="provider-model-notice">上游模型数量过多，列表已截断。</p> : null}
        <div className="provider-model-list-wrap">
          {discovery.status === 'idle' && rows.length === 0 ? <p className="provider-model-empty">填写服务地址后自动获取模型列表</p> : null}
          {discovery.status === 'loading' && rows.length === 0 ? <p className="provider-model-empty">正在获取模型列表...</p> : null}
          {discovery.status !== 'idle' && discovery.status !== 'loading' && rows.length === 0 ? <p className="provider-model-empty">服务没有返回可用模型</p> : null}
          {rows.length > 0 && available.length === 0 ? <p className="provider-model-empty">没有匹配的模型</p> : null}
          <ul className="provider-model-list">
            {available.map((row) => (
              <li key={row.id}>
                <label>
                  <input
                    type="checkbox"
                    checked={selected.has(row.id.toLowerCase())}
                    disabled={busy}
                    onChange={() => toggle(row)}
                  />
                  <span className="provider-model-row-copy">
                    <span className="provider-model-row-id">{row.id}</span>
                    {row.display_name && row.display_name !== row.id ? <span>{row.display_name}</span> : null}
                  </span>
                  <ModelCapabilityChip model={row} />
                  <TokenLimits model={row} />
                </label>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="provider-model-pane provider-chosen-pane" aria-label="模型设置">
        <header className="provider-model-pane-head">
          <div className="provider-model-pane-title">
            <h4>模型设置</h4>
            <span className="provider-model-count">{models.length}</span>
          </div>
          <label className="provider-model-search">
            <Search size={14} aria-hidden />
            <input
              value={chosenQuery}
              placeholder="搜索已添加模型"
              aria-label="搜索已添加模型"
              disabled={!models.length}
              onChange={(event) => setChosenQuery(event.target.value)}
            />
          </label>
        </header>
        {models.length > 0 ? (
          <details className="provider-model-batch provider-model-overrides">
            <summary>批量容量覆盖</summary>
            <div className="provider-model-batch-actions">
              <button type="button" disabled={busy} onClick={() => onChange(models.map((item) => ({ ...item, ...CHAT_TOKEN_DEFAULTS })))}>
                统一 1M / 128K
              </button>
              <button type="button" disabled={busy} onClick={restoreTokenDefaults}>
                恢复默认参数
              </button>
            </div>
          </details>
        ) : null}
        <div className="provider-model-list-wrap provider-chosen-list-wrap">
          {!models.length ? <p className="provider-model-empty">从左侧选择模型，或添加自定义模型</p> : null}
          {models.length > 0 && chosen.length === 0 ? <p className="provider-model-empty">没有匹配的已添加模型</p> : null}
          <ul className="provider-chosen-list">
            {chosen.map((model) => {
              const expanded = expandedId === model.id
              const type = getModelType(model)
              return (
                <li key={model.id} className="provider-chosen-model">
                  <div className="provider-chosen-model-head">
                    <button
                      type="button"
                      className="provider-model-expand"
                      aria-expanded={expanded}
                      onClick={() => setExpandedId(expanded ? null : model.id)}
                    >
                      <ChevronDown size={15} aria-hidden />
                      <span>{model.id}</span>
                    </button>
                    <ModelCapabilityChip model={model} />
                    <TokenLimits model={model} />
                    <button
                      type="button"
                      title="删除模型"
                      aria-label={`删除模型 ${model.id}`}
                      disabled={busy}
                      className="provider-icon-button"
                      onClick={() => removeModels(new Set([model.id.toLowerCase()]))}
                    >
                      <Trash2 size={14} aria-hidden />
                    </button>
                  </div>
                  {expanded ? (
                    <div className="provider-model-editor">
                      <label><span>模型 ID</span><input value={model.id} disabled readOnly /></label>
                      <label><span>显示别名</span><input value={model.alias || ''} disabled={busy} placeholder="可选" maxLength={128} onChange={(event) => update(model.id, { alias: event.target.value || null })} /></label>
                      <fieldset className="provider-capabilities" disabled={busy}>
                        <legend>模型能力</legend>
                        {MODEL_TYPES.map((option) => {
                          const unavailable = option.id === 'embedding' && !embeddingAllowed
                          return (
                            <label key={option.id} title={unavailable ? '当前接口格式不支持向量请求' : undefined}>
                              <input
                                type="radio"
                                name={`${typeGroupId}-${model.id}`}
                                value={option.id}
                                checked={type?.id === option.id}
                                disabled={unavailable}
                                onChange={() => update(model.id, option.id === 'embedding'
                                  ? { ...option.capabilities, supports_reasoning: false, thinking_levels: ['off'], default_thinking_level: 'off' }
                                  : option.capabilities)}
                              />
                              {option.label}
                            </label>
                          )
                        })}
                        {!type && (model.supports_chat || model.supports_embeddings) ? (
                          <small>已保留原有能力。选择类型后将更新对话、图片和向量能力。</small>
                        ) : null}
                      </fieldset>
                      {model.supports_chat ? (() => {
                        const ceiling = maxThinkingLevel(model)
                        const supportedLevels = normalizeThinkingLevels(model.thinking_levels, model.supports_reasoning)
                        return (
                          <>
                            <label className="provider-model-thinking">
                              <span>思考强度上限</span>
                              <select
                                disabled={busy}
                                value={ceiling}
                                onChange={(event) => {
                                  const nextCeiling = event.target.value as ThinkingLevel
                                  if (nextCeiling === 'off') {
                                    update(model.id, {
                                      supports_reasoning: false,
                                      thinking_levels: ['off'],
                                      default_thinking_level: 'off',
                                    })
                                    return
                                  }
                                  const nextLevels = thinkingLevelsUpTo(nextCeiling)
                                  const nextDefault = !model.supports_reasoning
                                    ? null
                                    : model.default_thinking_level === null
                                      ? null
                                      : nextLevels.includes(model.default_thinking_level)
                                        ? model.default_thinking_level
                                        : nextCeiling
                                  update(model.id, {
                                    supports_reasoning: true,
                                    thinking_levels: nextLevels,
                                    default_thinking_level: nextDefault,
                                  })
                                }}
                              >
                                {THINKING_LEVELS.map((level) => (
                                  <option key={level} value={level}>
                                    {level === 'off' ? '不支持思考（off）' : THINKING_LEVEL_LABELS[level]}
                                  </option>
                                ))}
                              </select>
                            </label>
                            <small>
                              {ceiling === 'off'
                                ? '当前仅支持关闭思考（off）。'
                                : `支持 ${supportedLevels.join(' / ')}（从 ${ceiling} 向下兼容）。`}
                            </small>
                          </>
                        )
                      })() : null}
                      <ModelOverrides model={model} busy={busy} onChange={(patch) => update(model.id, patch)} />
                    </div>
                  ) : null}
                </li>
              )
            })}
          </ul>
        </div>
        <div className="provider-custom-model">
          <label>
            <span>自定义模型</span>
            <div>
              <input value={customId} placeholder="输入模型 ID" disabled={busy} onChange={(event) => { setCustomId(event.target.value); setCustomError('') }} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); addCustom() } }} />
              <button type="button" disabled={busy} onClick={addCustom}><Plus size={14} aria-hidden />添加</button>
            </div>
          </label>
          <p className={customError ? 'is-error' : ''}>{customError || '按模型 ID 补齐缺省规格，可展开核对与调整。'}</p>
        </div>
      </section>
    </div>
  )
}

/** 把模型 DTO 转成可提交的模型配置：缓存来源统一记为 legacy。 */
export function publicModels(models: (ModelProviderModelDto | ModelProviderModelInputDto)[]): ModelProviderModelInputDto[] {
  return models.map((model) => ({
    id: model.id,
    display_name: model.display_name,
    alias: model.alias,
    context_window: model.context_window,
    max_output_tokens: model.max_output_tokens,
    thinking_levels: [...model.thinking_levels],
    default_thinking_level: model.default_thinking_level,
    supports_reasoning: model.supports_reasoning,
    supports_chat: model.supports_chat,
    supports_embeddings: model.supports_embeddings,
    supports_images: model.supports_images,
    supports_documents: model.supports_documents,
    supports_tools: model.supports_tools,
    supports_structured_output: model.supports_structured_output,
    supports_temperature: model.supports_temperature,
    available_for_subagents: model.available_for_subagents,
    capabilities: model.capabilities,
    source: model.source === 'cache' ? 'legacy' : model.source,
  }))
}
