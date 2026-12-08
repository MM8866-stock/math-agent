// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelSelectionPanes.tsx）。
/**
 * 模块职责：模型选择面板，负责展示发现到的模型、编辑自定义模型与能力标记。
 */

'use client'

import { ChevronDown, Plus, RefreshCw, Search, Trash2 } from 'lucide-react'
import { useMemo, useState } from 'react'

import type {
  ModelProviderModelDto,
  ModelProviderModelInputDto,
  ModelProviderModelItemDto,
  ProviderApiStyle,
  ThinkingLevel,
} from '@/lib/api'

import type { ProviderModelsState } from './useProviderModels'

const THINKING_LEVELS: ThinkingLevel[] = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
const MAX_CONTEXT_WINDOW = 1_000_000
const CONTEXT_PRESETS = [128000, 256000, 312000, 500000, MAX_CONTEXT_WINDOW]
const OUTPUT_PRESETS = [4096, 8192, 16384, 32768, 128000]

function formatTokenLimit(value: number): string {
  if (value >= 1_000_000) return `${Math.round(value / 1_000_000)}M`
  if (value >= 1000) return `${Math.round(value / 1000)}K`
  return String(value)
}

function discoveredModel(model: ModelProviderModelItemDto): ModelProviderModelInputDto {
  return {
    id: model.id,
    display_name: model.display_name || model.id,
    alias: model.alias,
    context_window: model.context_window || 8192,
    max_output_tokens: model.max_output_tokens || 4096,
    thinking_levels: model.thinking_levels?.length ? model.thinking_levels : ['off'],
    default_thinking_level: model.default_thinking_level || 'off',
    supports_reasoning: model.supports_reasoning,
    supports_chat: model.supports_chat ?? true,
    supports_embeddings: model.supports_embeddings,
    supports_images: model.supports_images,
    supports_documents: model.supports_documents,
    supports_tools: model.supports_tools,
    supports_structured_output: model.supports_structured_output,
    supports_temperature: model.supports_temperature ?? true,
    available_for_subagents: false,
    capabilities: model.capabilities || {},
    source: 'remote',
  }
}

/** 构造一条自定义模型的最小默认配置（仅聊天、未声明图片能力）。 */
export function customModel(id: string): ModelProviderModelInputDto {
  return {
    id,
    display_name: id,
    alias: null,
    context_window: 8192,
    max_output_tokens: 4096,
    thinking_levels: ['off'],
    default_thinking_level: 'off',
    supports_reasoning: false,
    supports_chat: true,
    supports_embeddings: false,
    supports_images: null,
    supports_documents: null,
    supports_tools: false,
    supports_structured_output: false,
    supports_temperature: true,
    available_for_subagents: false,
    capabilities: {},
    source: 'custom',
  }
}

function capabilityAllowed(apiStyle: ProviderApiStyle, capability: 'chat' | 'embedding') {
  if (capability === 'chat') return true
  return apiStyle === 'chat_completions' || apiStyle === 'google_generative_ai'
}

/** 图片能力是题目定位与视觉识别的前提，列表里必须一眼可见。 */
function imageCapability(value: boolean | null | undefined) {
  if (value === true) return { text: '可识别图片', tone: 'is-image' }
  if (value === false) return { text: '不支持图片', tone: 'is-text-only' }
  return { text: '未声明图片能力', tone: 'is-unknown' }
}

function ImageCapabilityChip({
  value,
  supportsChat = true,
  supportsEmbeddings = false,
}: {
  value: boolean | null | undefined
  supportsChat?: boolean
  supportsEmbeddings?: boolean
}) {
  if (!supportsChat && supportsEmbeddings) {
    return <span className="provider-model-capability is-text-only" title="仅用于向量能力">纯向量</span>
  }
  const { text, tone } = imageCapability(value)
  return <span className={`provider-model-capability ${tone}`} title={`图片能力：${text}`}>{text}</span>
}

/** 渲染模型选择面板：已发现的模型列表与自定义模型入口。 */
export function ModelSelectionPanes({
  discovery,
  models,
  apiStyle,
  busy = false,
  onReload,
  onChange,
}: {
  discovery: ProviderModelsState & { canReload: boolean }
  models: ModelProviderModelInputDto[]
  apiStyle: ProviderApiStyle
  busy?: boolean
  onReload: () => void
  onChange: (models: ModelProviderModelInputDto[]) => void
}) {
  const [availableQuery, setAvailableQuery] = useState('')
  const [chosenQuery, setChosenQuery] = useState('')
  const [customId, setCustomId] = useState('')
  const [customError, setCustomError] = useState('')
  const [expandedId, setExpandedId] = useState<string | null>(() => models[0]?.id || null)
  const selected = useMemo(() => new Set(models.map((model) => model.id.toLowerCase())), [models])

  const rows = useMemo(() => {
    const byId = new Map<string, ModelProviderModelItemDto>()
    for (const model of discovery.models) byId.set(model.id.toLowerCase(), model)
    for (const model of models) {
      if (!byId.has(model.id.toLowerCase())) {
        byId.set(model.id.toLowerCase(), { ...model, owned_by: null, source: model.source || 'custom' })
      }
    }
    return [...byId.values()]
  }, [discovery.models, models])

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

  const toggle = (row: ModelProviderModelItemDto) => {
    const key = row.id.toLowerCase()
    if (selected.has(key)) {
      onChange(models.filter((model) => model.id.toLowerCase() !== key))
      return
    }
    const next = discoveredModel(row)
    onChange([...models, next])
    setExpandedId((current) => current || next.id)
  }

  const selectedVisible = available.filter((model) => selected.has(model.id.toLowerCase())).length
  const allVisibleSelected = available.length > 0 && selectedVisible === available.length

  const toggleVisible = () => {
    const visible = new Set(available.map((model) => model.id.toLowerCase()))
    if (allVisibleSelected) {
      onChange(models.filter((model) => !visible.has(model.id.toLowerCase())))
      return
    }
    const additions = available
      .filter((row) => !selected.has(row.id.toLowerCase()))
      .map(discoveredModel)
    onChange([...models, ...additions])
    setExpandedId((current) => current || additions[0]?.id || null)
  }

  const addCustom = () => {
    const id = customId.trim()
    if (!id) {
      setCustomError('请输入模型 ID。')
      return
    }
    if (selected.has(id.toLowerCase())) {
      setCustomError('该模型已经添加。')
      return
    }
    const model = customModel(id)
    onChange([...models, model])
    setExpandedId(id)
    setCustomId('')
    setCustomError('')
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
                  <ImageCapabilityChip value={row.supports_images} supportsChat={row.supports_chat ?? true} supportsEmbeddings={row.supports_embeddings} />
                  <span className="provider-model-row-limit">{row.context_window || 8192} / {row.max_output_tokens || 4096}</span>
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
          <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-200/80 bg-slate-50/60 px-3 py-2 text-xs">
            <span className="text-slate-500">批量设置</span>
            <button
              type="button"
              disabled={busy}
              title="仅对已开启对话能力的模型勾选图像输入，不影响纯向量模型"
              onClick={() => onChange(models.map((item) => (
                item.supports_chat ? { ...item, supports_images: true } : item
              )))}
              className="rounded-md border border-slate-300 bg-white px-2 py-0.5 text-slate-700 hover:bg-slate-100 disabled:opacity-50"
            >
              全部标为视觉
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onChange(models.map((item) => ({ ...item, context_window: 128000, max_output_tokens: 16384 })))}
              className="rounded-md border border-slate-300 bg-white px-2 py-0.5 text-slate-700 hover:bg-slate-100 disabled:opacity-50"
            >
              统一 128K / 16K
            </button>
          </div>
        ) : null}
        <div className="provider-model-list-wrap provider-chosen-list-wrap">
          {!models.length ? <p className="provider-model-empty">从左侧选择模型，或添加自定义模型</p> : null}
          {models.length > 0 && chosen.length === 0 ? <p className="provider-model-empty">没有匹配的已添加模型</p> : null}
          <ul className="provider-chosen-list">
            {chosen.map((model) => {
              const expanded = expandedId === model.id
              const embeddingAllowed = capabilityAllowed(apiStyle, 'embedding')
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
                    <ImageCapabilityChip value={model.supports_images} supportsChat={model.supports_chat} supportsEmbeddings={model.supports_embeddings} />
                    <span className="provider-model-row-limit">{model.context_window} / {model.max_output_tokens}</span>
                    <button
                      type="button"
                      title="删除模型"
                      aria-label={`删除模型 ${model.id}`}
                      disabled={busy}
                      className="provider-icon-button"
                      onClick={() => onChange(models.filter((item) => item.id !== model.id))}
                    >
                      <Trash2 size={14} aria-hidden />
                    </button>
                  </div>
                  {expanded ? (
                    <div className="provider-model-editor">
                      <label><span>模型 ID</span><input value={model.id} disabled readOnly /></label>
                      <label><span>显示别名</span><input value={model.alias || ''} disabled={busy} placeholder="可选" maxLength={128} onChange={(event) => update(model.id, { alias: event.target.value || null })} /></label>
                      <div className="provider-model-number-grid">
                        <label>
                          <span>上下文窗口</span>
                          <div className="provider-model-presets">{CONTEXT_PRESETS.map((value) => <button type="button" key={value} disabled={busy} className={model.context_window === value ? 'selected' : ''} onClick={() => update(model.id, { context_window: value })}>{formatTokenLimit(value)}</button>)}</div>
                          <input aria-label="上下文窗口" type="number" min={1} max={MAX_CONTEXT_WINDOW} disabled={busy} value={model.context_window} onChange={(event) => update(model.id, { context_window: Number(event.target.value) || 1 })} />
                          <small>保存后热更新，后续调用使用最新上下文窗口。</small>
                        </label>
                        <label>
                          <span>最大输出 tokens</span>
                          <div className="provider-model-presets">{OUTPUT_PRESETS.map((value) => <button type="button" key={value} disabled={busy} className={model.max_output_tokens === value ? 'selected' : ''} onClick={() => update(model.id, { max_output_tokens: value })}>{formatTokenLimit(value)}</button>)}</div>
                          <input aria-label="最大输出 tokens" type="number" min={1} max={1000000} disabled={busy} value={model.max_output_tokens} onChange={(event) => update(model.id, { max_output_tokens: Number(event.target.value) || 1 })} />
                          <small>填写模型真实输出上限；所有流程统一使用此值。</small>
                        </label>
                      </div>
                      <div className="provider-thinking-block">
                        <div className="provider-thinking-head">
                          <label>默认思考级别<select disabled={busy} value={model.default_thinking_level || 'off'} onChange={(event) => {
                            const level = event.target.value as ThinkingLevel
                            update(model.id, {
                              default_thinking_level: level,
                              supports_reasoning: level !== 'off',
                              thinking_levels: level === 'off' ? ['off'] : [...THINKING_LEVELS],
                            })
                          }}>{THINKING_LEVELS.map((level) => <option key={level} value={level}>{level}</option>)}</select></label>
                        </div>
                      </div>
                      <fieldset className="provider-capabilities">
                        <legend>模型能力</legend>
                        <label title="取消勾选后该模型不会出现在切题、视觉识别等对话用途的选项中，且纯向量服务商测试连接将走向量探测。"><input type="checkbox" checked={model.supports_chat} disabled={busy} onChange={(event) => update(model.id, { supports_chat: event.target.checked })} />对话</label>
                        <label title={embeddingAllowed ? undefined : '当前接口格式不支持向量请求，请单独取消此能力或更换协议'}><input type="checkbox" checked={model.supports_embeddings} disabled={busy} onChange={(event) => update(model.id, { supports_embeddings: event.target.checked })} />向量</label>
                        <label title="题目定位与视觉识别模型需要能接收图片；未勾选时这两条识别路径会不可用。"><input type="checkbox" checked={model.supports_images === true} disabled={busy} onChange={(event) => update(model.id, { supports_images: event.target.checked })} />图像输入</label>
                        <label><input type="checkbox" checked={model.supports_documents === true} disabled={busy} onChange={(event) => update(model.id, { supports_documents: event.target.checked })} />文档输入</label>
                      </fieldset>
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
              <input value={customId} placeholder="输入模型 ID" onChange={(event) => { setCustomId(event.target.value); setCustomError('') }} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); addCustom() } }} />
              <button type="button" disabled={busy} onClick={addCustom}><Plus size={14} aria-hidden />添加</button>
            </div>
          </label>
          <p className={customError ? 'is-error' : ''}>{customError || '用于未出现在上游列表中的模型。'}</p>
        </div>
      </section>
    </div>
  )
}

/** 把模型 DTO 转成可提交的模型配置：缓存来源统一记为 legacy。 */
export function publicModels(models: (ModelProviderModelDto | ModelProviderModelInputDto)[]): ModelProviderModelInputDto[] {
  // 只提交输入契约字段；价格与更新时间由专用定价接口管理。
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
