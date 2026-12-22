'use client'

import { isAxiosError } from 'axios'
import { useRef, useState } from 'react'

import { saveQuestionTextbook, type QuestionDto, type TextbookLinkInput, type TextbookView } from '@/lib/api'
import { TextbookSummary, TEXTBOOK_ROLES } from './TextbookSummary'
import { toErrorView } from '@/lib/view-models/errors'
import { isLeaf, nodeLabel, useTextbookCatalog } from './textbook-ui'

const field = 'min-w-0 rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm'
const button = 'rounded-md border border-slate-300 px-3 py-2 text-sm disabled:opacity-50'
type DraftLink = TextbookLinkInput & { key: number }

function draftHint(links: DraftLink[]) {
  if (!links.length) return '请先添加一个主考章节。'
  const primary = new Map<string, number>()
  const nodes = new Set<string>()
  for (const { scope_key: scope, node_id: node, role, evidence } of links) {
    if (!node || !evidence.trim()) return '请选好章节并填写判断依据。'
    if (!/^(whole|[1-9]\d?(?:\.[1-9]\d?)?)$/.test(scope)) return '小问请填写 1、2 或 1.2 这样的编号，整题请留空。'
    if (nodes.has(scope + ':' + node)) return '同一小问不能重复关联相同章节。'
    nodes.add(scope + ':' + node)
    primary.set(scope, (primary.get(scope) ?? 0) + Number(role === 'primary'))
  }
  if (primary.size > 1 && primary.has('whole')) return '整题和小问不能同时标注，请按同一粒度标注。'
  if ([...primary.values()].some((count) => count !== 1)) return '每个小问或整题需要且仅需一个主考章节。'
}

export function TextbookPanel({ question, onSaved, onRefresh }: {
  question: QuestionDto
  onSaved: (view: TextbookView) => void
  onRefresh: () => Promise<void>
}) {
  const view = question.textbook
  const sequence = useRef(0)
  const [draft, setDraft] = useState<{ version: number; revision: number; catalog: string; links: DraftLink[]; reason: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const inFlight = useRef(false)
  const { catalog, error: catalogError, retry } = useTextbookCatalog(draft !== null)
  if (!view || question.subject !== 'math' || question.quality_status !== 'active') return null
  const changed = draft && (draft.version !== question.version || draft.revision !== view.revision)
  const canSave = !conflict && !changed && catalog?.catalog_version === view.catalog_version
  const hint = draft ? draftHint(draft.links) : undefined
  const begin = () => {
    setError(null)
    setConflict(false)
    setDraft({
      version: question.version, revision: view.revision, catalog: view.catalog_version, reason: view.reason ?? '',
      links: view.links.map(({ node_id, scope_key, role, evidence }) => ({ node_id, scope_key, role, evidence, key: sequence.current++ })),
    })
  }
  const compare = async () => {
    setRefreshing(true)
    try {
      await onRefresh()
      setError(null)
      setConflict(false)
    } catch (failure) {
      setError(toErrorView(failure).message)
    } finally {
      setRefreshing(false)
    }
  }
  const save = async (action: 'replace' | 'skip') => {
    if (!draft || inFlight.current || !canSave) return
    inFlight.current = true
    setSaving(true)
    setError(null)
    try {
      const latest = await saveQuestionTextbook(question.id, {
        version: draft.version, revision: draft.revision, catalog_version: draft.catalog, action,
        ...(action === 'skip' ? { reason: draft.reason.trim() }
          : { links: draft.links.map(({ node_id, scope_key, role, evidence }) => ({ node_id, scope_key, role, evidence })) }),
      })
      onSaved(latest)
      setDraft(null)
    } catch (failure) {
      const problem = toErrorView(failure)
      setError(problem.message)
      setConflict(problem.conflict || (isAxiosError(failure) && failure.response?.status === 409))
    } finally {
      inFlight.current = false
      setSaving(false)
    }
  }
  const update = (key: number, patch: Partial<TextbookLinkInput>) =>
    setDraft((value) => value && { ...value, links: value.links.map((link) => link.key === key ? { ...link, ...patch } : link) })
  const nodeById = new Map(catalog?.nodes.map((node) => [node.id, node]))
  return (
    <TextbookSummary view={view} changed={Boolean(changed)} actions={!draft && (
      <button type="button" onClick={begin} className="py-1 text-sm text-slate-500 hover:text-teal-800">编辑教材关联</button>
    )}>
      {draft && (
        <fieldset disabled={saving || refreshing} className="mt-4 min-w-0 space-y-3 border-t border-slate-200 pt-3">
          <legend className="text-sm font-medium text-slate-800">编辑章节</legend>
          <p className="text-sm text-slate-600">每个小问指定一个主考章节，辅助和前置可多选。小问留空表示整题。</p>
          {catalogError ? <p role="alert">{catalogError} <button className={button} type="button" onClick={retry}>重试目录</button></p>
            : !catalog && <p role="status">正在加载教材目录…</p>}
          {error && <p role="alert" className="text-sm text-red-700">{error}。草稿已保留。</p>}
          {conflict && <button type="button" className={button} onClick={() => void compare()}>
            {refreshing ? '正在刷新…' : '刷新题目并比较'}
          </button>}
          {catalog && catalog.catalog_version !== view.catalog_version
            ? <p role="alert">教材版本已变化，请保留草稿内容后重新加载页面。</p>
            : changed && !conflict && (
              <button type="button" className={button} onClick={() => {
                setDraft({ ...draft, version: question.version, revision: view.revision, catalog: view.catalog_version })
                setError(null)
              }}>保留草稿并基于最新版本继续编辑</button>
            )}
          {draft.links.map((link, index) => (
            <div key={link.key} className="grid gap-2 sm:grid-cols-[minmax(0,3fr)_minmax(0,1fr)_minmax(0,1fr)_auto]">
              <select className={field} aria-label={`关联 ${index + 1} 教材章节`} value={link.node_id} onChange={(e) => update(link.key, { node_id: e.target.value })}>
                <option value="">选择教材章节</option>
                {catalog?.nodes.filter(isLeaf).map((node) => (
                  <option key={node.id} value={node.id}>{nodeById.get(node.id.split(':')[0])?.title} · {nodeLabel(node)}</option>
                ))}
              </select>
              <input className={field} aria-label={`关联 ${index + 1} 整题或小问`} maxLength={5} placeholder="整题" value={link.scope_key === 'whole' ? '' : link.scope_key} onChange={(e) => update(link.key, { scope_key: e.target.value || 'whole' })} />
              <select className={field} aria-label={`关联 ${index + 1} 角色`} value={link.role} onChange={(e) => update(link.key, { role: e.target.value as TextbookLinkInput['role'] })}>
                {Object.entries(TEXTBOOK_ROLES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
              <button type="button" className={button} onClick={() => setDraft({ ...draft, links: draft.links.filter((item) => item.key !== link.key) })}>移除</button>
              <textarea placeholder="填写判断依据，如：根据焦点求椭圆方程" className={`${field} sm:col-span-full`} aria-label={`关联 ${index + 1} 证据`} value={link.evidence} maxLength={500} onChange={(e) => update(link.key, { evidence: e.target.value })} />
            </div>
          ))}
          {hint && <p className="text-sm text-slate-600">{hint}</p>}
          <div className="flex flex-wrap gap-2">
            <button type="button" className={button} disabled={!catalog || draft.links.length >= 60}
              onClick={() => setDraft({ ...draft, links: [...draft.links, { key: sequence.current++, node_id: '', scope_key: 'whole', role: 'primary', evidence: '' }] })}>新增章节</button>
            <button type="button" className={button} disabled={!canSave || Boolean(hint)}
              onClick={() => void save('replace')}>保存关联</button>
            <button type="button" className={button} onClick={() => setDraft(null)}>取消编辑</button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input className={field} placeholder="暂不关联原因" aria-label="暂不关联原因" maxLength={500} value={draft.reason} onChange={(e) => setDraft({ ...draft, reason: e.target.value })} />
            <button type="button" className={button} disabled={!canSave || !draft.reason.trim()} onClick={() => void save('skip')}>暂不关联</button>
          </div>
          {saving && <p role="status">正在保存…</p>}
        </fieldset>
      )}
    </TextbookSummary>
  )
}
