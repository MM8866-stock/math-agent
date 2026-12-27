// 模块职责：把已验证身份、最小刷新记录与组卷 reducer 接入真实 API，不自动重抽或重发保存。

'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { generatePreview, getComposerIdentity, getComposerOptions, getPaper, getPreview, savePreview } from '@/lib/api/paper-composer'
import { replaceQueryParams } from '@/lib/browser-url'

import { canRetryComposerRequest, composerErrorMessage, ComposerProtocolError, isComposerAccessError, isComposerMissingPreview } from './errors'
import { clearRecovery, loadRecovery, recoverPreview, storeRecovery } from './recovery'
import { hasCompleteSnapshots } from './snapshot'
import { canSave, composerReducer, conditionKey, initialComposerState } from './state'
import { composerSubjectTitle, conditionsSubject, initialDraftForSubject, isShanghaiComposerSubject } from './subject'
import type { ComposerConditions, ComposerDifficulty, ComposerEvent, ComposerOptions, ComposerRecovery, ComposerSubject, Counts, GenerateInput, SaveInput } from './types'
import { copyConditions, copySaveInput, isComposerConditions, isComposerOptions, isEnglishGrade, isFreshPreview, isGenerationResult, isPaperView, isSaveInput, sameCountRows } from './validation'

function browserStorage(): Storage | null {
  try {
    return window.sessionStorage
  } catch {
    return null
  }
}

function urlSubject(): ComposerSubject {
  if (typeof window === 'undefined') return 'math'
  const raw = new URLSearchParams(window.location.search).get('subject')
  if (raw === 'english' || raw === 'physics') return raw
  return 'math'
}

function optionsProtocolMessage(subject: ComposerSubject): string {
  return isShanghaiComposerSubject(subject)
    ? `${composerSubjectTitle(subject)}组卷条件响应格式异常，请重新加载。`
    : '知识目录响应格式异常，请重新加载。'
}

function selectedScopeExists(conditions: ComposerConditions, options: ComposerOptions): boolean {
  if (conditions.knowledge_mode === 'all') return true
  const tree = options.taxonomies.find((entry) => entry.taxonomy.version_id === conditions.taxonomy_version_id)
  return tree !== undefined && conditions.knowledge_ids.every((id) => tree.entries.some((entry) => entry.stable_id === id))
}

export interface ComposerPrefillTarget {
  studentId: string
  studentName: string
  prefillTitle: string
  topicCount: number
}

interface ParsedPrefill {
  active: boolean
  studentId: string | null
  studentName: string | null
  prefillTitle: string
  knowledgeIds: string[]
  taxonomyVersionId: string | null
  difficulty: string
  counts: Counts
  excludeStudentId: string | null
}

function parseNonNegInt(raw: string | null, fallback: number): number {
  if (raw === null || raw.trim() === '') return fallback
  const value = Number(raw)
  return Number.isInteger(value) && value >= 0 && value <= 200 ? value : fallback
}

function parseUrlPrefill(): ParsedPrefill {
  if (typeof window === 'undefined') {
    return {
      active: false, studentId: null, studentName: null, prefillTitle: '',
      knowledgeIds: [], taxonomyVersionId: null, difficulty: 'any',
      counts: { choice: 1, fill_blank: 3, subjective: 2, proof: 0 },
      excludeStudentId: null,
    }
  }
  const params = new URLSearchParams(window.location.search)
  const knowledgeIds = [...new Set(
    (params.get('knowledge_ids') ?? '').split(',').map((item) => item.trim()).filter(Boolean),
  )]
  const counts: Counts = {
    choice: parseNonNegInt(params.get('choice'), 1),
    fill_blank: parseNonNegInt(params.get('fill_blank'), 3),
    subjective: parseNonNegInt(params.get('subjective'), 2),
    proof: parseNonNegInt(params.get('proof'), 0),
  }
  const total = counts.choice + counts.fill_blank + counts.subjective + counts.proof
  return {
    active: params.get('prefill') === '1',
    studentId: params.get('student_id')?.trim() || null,
    studentName: params.get('student_name')?.trim() || null,
    prefillTitle: params.get('prefill_title')?.trim() || '',
    knowledgeIds,
    taxonomyVersionId: params.get('taxonomy_version_id')?.trim() || null,
    difficulty: params.get('difficulty')?.trim() || 'any',
    counts: total >= 1 && total <= 200 ? counts : { choice: 1, fill_blank: 3, subjective: 2, proof: 0 },
    excludeStudentId: params.get('exclude_student_id')?.trim() || null,
  }
}

function resolveMathPrefill(prefill: ParsedPrefill, options: ComposerOptions): {
  conditions: ComposerConditions
  skippedCount: number
  matchedCount: number
} {
  let bestVersionId: string | null = null
  let bestIds: string[] = []
  if (prefill.knowledgeIds.length > 0) {
    const preferred = prefill.taxonomyVersionId
      ? options.taxonomies.find((t) => t.taxonomy.version_id.toLowerCase() === prefill.taxonomyVersionId?.toLowerCase())
      : undefined
    const ordered = preferred
      ? [preferred, ...options.taxonomies.filter((t) => t !== preferred)]
      : options.taxonomies
    for (const tree of ordered) {
      const available = new Set(tree.entries.map((entry) => entry.stable_id))
      const matched = prefill.knowledgeIds.filter((id) => available.has(id))
      if (matched.length > bestIds.length) {
        bestIds = matched
        bestVersionId = tree.taxonomy.version_id
      }
      if (matched.length === prefill.knowledgeIds.length) break
    }
  }
  const difficulty: ComposerDifficulty = options.difficulty_options.some((opt) => opt === prefill.difficulty)
    ? (prefill.difficulty as ComposerDifficulty)
    : 'any'
  return {
    conditions: {
      knowledge_mode: bestIds.length > 0 ? 'selected' : 'all',
      taxonomy_version_id: bestIds.length > 0 ? bestVersionId : null,
      knowledge_ids: bestIds,
      difficulty,
      counts: prefill.counts,
      ...(prefill.excludeStudentId ? { exclude_student_id: prefill.excludeStudentId } : {}),
    },
    skippedCount: Math.max(0, prefill.knowledgeIds.length - bestIds.length),
    matchedCount: bestIds.length,
  }
}

export function usePaperComposer() {
  const [state, setState] = useState(initialComposerState)
  const stateRef = useRef(initialComposerState())
  const [ownerId, setOwnerId] = useState<string | null>(null)
  const ownerRef = useRef<string | null>(null)
  const [subject, setSubject] = useState<ComposerSubject>('math')
  const subjectRef = useRef<ComposerSubject>('math')
  const [options, setOptions] = useState<ComposerOptions | null>(null)
  const optionsRef = useRef<ComposerOptions | null>(null)
  const [optionsLoading, setOptionsLoading] = useState(false)
  const [optionsError, setOptionsError] = useState<string | null>(null)
  const [ready, setReady] = useState(false)
  const readyRef = useRef(false)
  const [bootstrapError, setBootstrapError] = useState<string | null>(null)
  const [bootstrapAttempt, setBootstrapAttempt] = useState(0)
  const [notice, setNotice] = useState<string | null>(null)
  const [title, setTitle] = useState('')
  const [prefillTarget, setPrefillTarget] = useState<ComposerPrefillTarget | null>(null)
  const [retryGenerationInput, setRetryGenerationInput] = useState<GenerateInput | null>(null)
  const [retrySaveInput, setRetrySaveInput] = useState<ComposerRecovery['pendingSave']>(null)
  const storageRef = useRef<Storage | null>(null)
  const recordRef = useRef<ComposerRecovery | null>(null)
  const requestRef = useRef<AbortController | null>(null)
  const optionsAbortRef = useRef<AbortController | null>(null)
  const optionsSeqRef = useRef(0)

  // 同步 ref 与 reducer 转移，单次事件循环内的双击也不能排入第二个 POST。
  const apply = useCallback((event: ComposerEvent) => {
    const next = composerReducer(stateRef.current, event)
    stateRef.current = next
    setState(next)
    return next
  }, [])

  const persist = useCallback((record: ComposerRecovery) => {
    recordRef.current = record
    const owner = ownerRef.current
    const storage = storageRef.current
    if (owner !== null && storage !== null) storeRecovery(storage, owner, record)
  }, [])

  const forgetRecord = useCallback(() => {
    const owner = ownerRef.current
    const storage = storageRef.current
    if (owner !== null && storage !== null) clearRecovery(storage, owner)
    recordRef.current = null
    setRetryGenerationInput(null)
    setRetrySaveInput(null)
  }, [])

  const accessLost = useCallback((error: unknown) => {
    forgetRecord()
    requestRef.current?.abort()
    requestRef.current = null
    optionsAbortRef.current?.abort()
    optionsAbortRef.current = null
    optionsSeqRef.current += 1
    ownerRef.current = null
    optionsRef.current = null
    readyRef.current = false
    setOwnerId(null)
    setOptions(null)
    setOptionsLoading(false)
    setOptionsError(null)
    setReady(false)
    const empty = initialComposerState()
    stateRef.current = empty
    setState(empty)
    setBootstrapError(composerErrorMessage(error, '加载失败，无法确认当前登录身份。'))
  }, [forgetRecord])

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    optionsAbortRef.current?.abort()
    optionsAbortRef.current = null
    optionsSeqRef.current += 1
    readyRef.current = false
    ownerRef.current = null
    optionsRef.current = null
    recordRef.current = null
    const empty = initialComposerState()
    stateRef.current = empty

    async function initialize() {
      setState(empty)
      setReady(false)
      setOwnerId(null)
      setOptions(null)
      setOptionsLoading(false)
      setOptionsError(null)
      setBootstrapError(null)
      setNotice(null)
      setRetryGenerationInput(null)
      setRetrySaveInput(null)
      setTitle('')
      try {
        const identity = await getComposerIdentity(controller.signal)
        if (!active || controller.signal.aborted) return
        // 只有 API 已验签的 user_id 可作为本页存储分区，不使用导航显示角色。
        ownerRef.current = identity.user_id
        storageRef.current = browserStorage()
        const storage = storageRef.current
        const urlPrefill = parseUrlPrefill()
        if (urlPrefill.studentId && urlPrefill.studentName) {
          setPrefillTarget({
            studentId: urlPrefill.studentId,
            studentName: urlPrefill.studentName,
            prefillTitle: urlPrefill.prefillTitle,
            topicCount: urlPrefill.knowledgeIds.length,
          })
        } else {
          setPrefillTarget(null)
        }
        const stored = storage === null ? null : loadRecovery(storage, identity.user_id)
        const initialSubject: ComposerSubject = urlPrefill.active
          ? 'math'
          : (stored !== null ? conditionsSubject(stored.draft) : urlSubject())
        subjectRef.current = initialSubject
        setSubject(initialSubject)
        if (!urlPrefill.active && stored !== null && urlSubject() !== initialSubject) {
          replaceQueryParams({ subject: isShanghaiComposerSubject(initialSubject) ? initialSubject : undefined })
        }
        const response: unknown = await getComposerOptions(initialSubject, controller.signal)
        if (!active || controller.signal.aborted) return
        if (!isComposerOptions(response, initialSubject)) {
          throw new ComposerProtocolError(optionsProtocolMessage(initialSubject))
        }
        const result = storage === null ? null : await recoverPreview(storage, identity.user_id, { getPaper, getPreview }, controller.signal)
        if (!active || controller.signal.aborted) return
        optionsRef.current = response
        setOptions(response)
        setOwnerId(identity.user_id)
        const blockedByPendingSave = result !== null && (
          result.status === 'network' || result.status === 'unknown'
          || ((result.status === 'restored' || result.status === 'pending') && result.record.pendingSave !== null)
        )
        if (urlPrefill.active && initialSubject === 'math' && !blockedByPendingSave) {
          const resolved = resolveMathPrefill(urlPrefill, response)
          apply({ type: 'draftChanged', conditions: resolved.conditions })
          if (urlPrefill.prefillTitle) setTitle(urlPrefill.prefillTitle)
          if (urlPrefill.studentId && urlPrefill.studentName) {
            setPrefillTarget({
              studentId: urlPrefill.studentId,
              studentName: urlPrefill.studentName,
              prefillTitle: urlPrefill.prefillTitle,
              topicCount: resolved.matchedCount,
            })
          }
          if (isComposerConditions(resolved.conditions)) {
            persist({
              version: 1,
              draft: copyConditions(resolved.conditions),
              generation: null,
              previewId: null,
              pendingSave: null,
            })
          }
          replaceQueryParams({
            prefill: undefined,
            knowledge_ids: undefined,
            taxonomy_version_id: undefined,
            difficulty: undefined,
            choice: undefined,
            fill_blank: undefined,
            subjective: undefined,
            proof: undefined,
            exclude_student_id: undefined,
          })
          if (resolved.skippedCount > 0) {
            setNotice(`部分知识点未在当前组卷目录中找到，已自动跳过 ${resolved.skippedCount} 个。请核对右侧条件后点击“生成组卷”。`)
          } else {
            setNotice('已根据学生薄弱知识点预填组卷条件，请核对题量与难度后点击“生成组卷”。')
          }
        } else if (result !== null && (result.status === 'restored' || result.status === 'pending'
          || result.status === 'network' || result.status === 'unknown')) {
          recordRef.current = result.record
          apply({ type: 'draftChanged', conditions: result.record.draft })
          if (result.status === 'restored') {
            if (!hasCompleteSnapshots(result.paper)) throw new ComposerProtocolError('快照格式异常，未恢复不完整试卷。')
            apply({ type: 'previewRestored', conditionKey: conditionKey(result.paper.conditions), paper: result.paper, pendingSave: result.record.pendingSave })
            apply({ type: 'draftChanged', conditions: result.record.draft })
            setTitle(result.record.pendingSave?.body.title ?? result.paper.title ?? '')
            setRetrySaveInput(result.record.pendingSave)
          } else if (result.status === 'pending') {
            setRetryGenerationInput(result.record.generation)
            setNotice(result.record.generation === null ? null : '上次生成尚未确认，请显式重试原请求；不会自动抽题。')
          } else {
            // 尚未确认旧保存结果时只允许读回恢复，不暴露被 pendingSave 拦住的表单。
            setNotice(result.status === 'unknown'
              ? '恢复响应格式异常，原请求已保留，请重试恢复；不会自动重新组卷。'
              : '恢复失败，原请求已保留，请重试恢复；不会自动重新组卷。')
            return
          }
        } else {
          if (result?.status === 'invalid') {
            setNotice(result.reason === 'expired' ? '预览已过期，恢复记录已清理，请明确重新组卷。' : '原预览不存在或无权访问，恢复记录已清理。')
            if (result.reason === 'forbidden') throw { response: { status: 401, data: { error: { code: 'INVALID_TOKEN' } } } }
          }
          if (isShanghaiComposerSubject(initialSubject)) {
            apply({ type: 'subjectChanged', conditions: initialDraftForSubject(initialSubject) })
          }
        }
        readyRef.current = true
        setReady(true)
      } catch (error: unknown) {
        if (!active || controller.signal.aborted) return
        if (isComposerAccessError(error)) {
          const storage = storageRef.current
          const owner = ownerRef.current
          if (storage !== null && owner !== null) clearRecovery(storage, owner)
        }
        ownerRef.current = null
        readyRef.current = false
        setOwnerId(null)
        const clean = initialComposerState()
        stateRef.current = clean
        setState(clean)
        setBootstrapError(composerErrorMessage(error, '加载失败，请确认登录身份后重试。'))
      }
    }

    void initialize()
    return () => {
      active = false
      controller.abort()
      requestRef.current?.abort()
      requestRef.current = null
      optionsAbortRef.current?.abort()
      optionsAbortRef.current = null
      readyRef.current = false
    }
  }, [bootstrapAttempt, apply, persist])

  useEffect(() => {
    const paper = state.preview
    if (paper === null || paper.state !== 'preview' || paper.expires_at === null) return
    const remaining = Math.max(0, Date.parse(paper.expires_at) - Date.now())
    const timer = window.setTimeout(() => {
      if (stateRef.current.preview?.id === paper.id && stateRef.current.preview.state === 'preview'
        && stateRef.current.pendingSave === null) {
        // 本地期限只拦新保存，不能否定已经发出且可能已提交的原保存；服务器失效仍会清见证。
        apply({ type: 'previewInvalidated', paperId: paper.id, error: '组卷预览已过期，请明确重新组卷。' })
      }
    }, Math.min(remaining, 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [state.preview, apply])

  async function loadSubjectOptions(targetSubject: ComposerSubject) {
    const owner = ownerRef.current
    if (!readyRef.current || owner === null) return
    optionsAbortRef.current?.abort()
    const controller = new AbortController()
    optionsAbortRef.current = controller
    const seq = optionsSeqRef.current + 1
    optionsSeqRef.current = seq
    optionsRef.current = null
    setOptions(null)
    setOptionsLoading(true)
    setOptionsError(null)
    try {
      const response: unknown = await getComposerOptions(targetSubject, controller.signal)
      if (optionsAbortRef.current !== controller || optionsSeqRef.current !== seq
        || controller.signal.aborted || subjectRef.current !== targetSubject
        || ownerRef.current !== owner || !readyRef.current) return
      if (!isComposerOptions(response, targetSubject)) {
        throw new ComposerProtocolError(optionsProtocolMessage(targetSubject))
      }
      optionsRef.current = response
      setOptions(response)
      setOptionsLoading(false)
      setOptionsError(null)
    } catch (error: unknown) {
      if (optionsAbortRef.current !== controller || optionsSeqRef.current !== seq
        || controller.signal.aborted || subjectRef.current !== targetSubject
        || ownerRef.current !== owner || !readyRef.current) return
      if (isComposerAccessError(error)) {
        accessLost(error)
        return
      }
      setOptionsLoading(false)
      setOptionsError(composerErrorMessage(error, '加载组卷条件失败，请稍后重试。'))
    } finally {
      if (optionsAbortRef.current === controller) optionsAbortRef.current = null
    }
  }

  function switchSubject(nextSubject: ComposerSubject) {
    if (!readyRef.current || ownerRef.current === null || requestRef.current !== null) return
    if (stateRef.current.generation !== null || stateRef.current.save !== null
      || stateRef.current.pendingSave !== null || recordRef.current?.pendingSave) return
    if (subjectRef.current === nextSubject && optionsRef.current?.subject === nextSubject && optionsError === null) return
    subjectRef.current = nextSubject
    setSubject(nextSubject)
    replaceQueryParams({ subject: isShanghaiComposerSubject(nextSubject) ? nextSubject : undefined })
    const nextDraft = initialDraftForSubject(nextSubject)
    apply({ type: 'subjectChanged', conditions: nextDraft })
    setNotice(null)
    setTitle('')
    forgetRecord()
    if (isComposerConditions(nextDraft)) {
      persist({
        version: 1,
        draft: copyConditions(nextDraft),
        generation: null,
        previewId: null,
        pendingSave: null,
      })
    }
    void loadSubjectOptions(nextSubject)
  }

  function changeDraft(conditions: ComposerConditions) {
    if (!readyRef.current || stateRef.current.save !== null || recordRef.current?.pendingSave) return
    const next = apply({ type: 'draftChanged', conditions })
    if (isComposerConditions(next.draft)) {
      const record = recordRef.current
      persist({
        version: 1,
        draft: copyConditions(next.draft),
        generation: record?.generation ?? null,
        previewId: record?.previewId ?? next.preview?.id ?? null,
        pendingSave: record?.pendingSave ?? null,
      })
    }
  }

  async function runGeneration(original?: GenerateInput) {
    const owner = ownerRef.current
    const current = stateRef.current
    const availableOptions = optionsRef.current
    if (!readyRef.current || owner === null || availableOptions === null || requestRef.current !== null
      || current.save !== null || recordRef.current?.pendingSave) return
    const conditions = original?.conditions ?? current.draft
    const condSubject = conditionsSubject(conditions)
    if (original === undefined && availableOptions.subject !== condSubject) return
    if (original === undefined && condSubject === 'math'
      && !availableOptions.difficulty_options.some((difficulty) => difficulty === conditions.difficulty)) {
      setNotice('当前服务不提供所选估计难度，请明确选择可用难度后再生成；不会自动改为难度不限。')
      return
    }
    if (!isComposerConditions(conditions) || (original === undefined && !selectedScopeExists(conditions, availableOptions))) {
      if (isShanghaiComposerSubject(condSubject)) {
        setNotice(!isEnglishGrade(conditions.grade)
          ? `请先选择${composerSubjectTitle(condSubject)}年级（高一、高二或高三）。`
          : '请检查题量：每型必须为 0–200 的整数，总题量 1–200。')
      } else {
        setNotice('请检查题量：每型必须为 0–200 的整数，总题量 1–200；指定范围需选择知识目录和知识点。')
      }
      return
    }
    const body: GenerateInput = { request_key: original?.request_key ?? crypto.randomUUID(), conditions: copyConditions(conditions) }
    if (original !== undefined) apply({ type: 'draftChanged', conditions: body.conditions })
    const seq = stateRef.current.requestSeq + 1
    const key = conditionKey(body.conditions)
    const next = apply({ type: 'generationStarted', seq, conditionKey: key, requestKey: body.request_key })
    if (next.generation?.seq !== seq) return
    const controller = new AbortController()
    requestRef.current = controller
    setNotice(null)
    setRetryGenerationInput(null)
    setRetrySaveInput(null)
    persist({ version: 1, draft: copyConditions(next.draft), generation: body, previewId: null, pendingSave: null })
    function isCurrent() {
      return requestRef.current === controller && !controller.signal.aborted && ownerRef.current === owner
    }
    try {
      const result: unknown = await generatePreview(body, controller.signal)
      if (!isCurrent()) return
      if (!isGenerationResult(result, body.conditions)
        || (result.preview !== null && (conditionKey(result.preview.conditions) !== key
          || !isFreshPreview(result.preview) || !hasCompleteSnapshots(result.preview)))) throw new ComposerProtocolError()
      apply({ type: 'generationSucceeded', seq, conditionKey: key, result })
      setTitle('')
      const draft = isComposerConditions(stateRef.current.draft) ? stateRef.current.draft : body.conditions
      persist({ version: 1, draft: copyConditions(draft), generation: body, previewId: result.preview?.id ?? null, pendingSave: null })
    } catch (error: unknown) {
      if (!isCurrent()) return
      if (isComposerAccessError(error)) {
        accessLost(error)
        return
      }
      apply({ type: 'generationFailed', seq, error: composerErrorMessage(error, '生成失败，请稍后重试原请求。') })
      if (canRetryComposerRequest(error)) setRetryGenerationInput(body)
      else if (!(error instanceof ComposerProtocolError)) forgetRecord()
      if (isComposerMissingPreview(error) && stateRef.current.preview !== null) {
        apply({ type: 'previewInvalidated', paperId: stateRef.current.preview.id, error: composerErrorMessage(error, '预览已失效，请重新组卷。') })
      }
    } finally {
      if (requestRef.current === controller) requestRef.current = null
    }
  }

  async function runSave(original?: NonNullable<ComposerRecovery['pendingSave']>) {
    const owner = ownerRef.current
    if (!readyRef.current || owner === null || requestRef.current !== null) return
    const paper = stateRef.current.preview
    if (paper === null || paper.state !== 'preview' || !hasCompleteSnapshots(paper)) return
    if (original !== undefined) {
      if (original.paperId !== paper.id) return
      apply({ type: 'draftChanged', conditions: paper.conditions })
    }
    if (original === undefined && !canSave(stateRef.current)) return
    const body: SaveInput = copySaveInput(original?.body ?? { title, preview_hash: paper.preview_hash })
    if (!isSaveInput(body)) {
      setNotice('试卷标题需为 1–120 个字符，不能只包含空白。')
      return
    }
    const seq = stateRef.current.saveSeq + 1
    const next = apply({ type: original === undefined ? 'saveStarted' : 'saveRetryStarted', seq, paperId: paper.id, body })
    if (next.save?.seq !== seq) return
    const pendingSave = { paperId: paper.id, body }
    const controller = new AbortController()
    requestRef.current = controller
    setNotice(null)
    setRetrySaveInput(null)
    setTitle(body.title)
    persist({ version: 1, draft: copyConditions(next.draft), generation: recordRef.current?.generation ?? null, previewId: paper.id, pendingSave })
    function isCurrent() {
      return requestRef.current === controller && !controller.signal.aborted && ownerRef.current === owner
    }
    try {
      const saved: unknown = await savePreview(paper.id, body, controller.signal)
      if (!isCurrent()) return
      if (!isPaperView(saved) || saved.state !== 'saved' || saved.id !== paper.id
        || saved.title !== body.title || saved.preview_hash !== body.preview_hash
        || conditionKey(saved.conditions) !== conditionKey(paper.conditions)
        || !sameCountRows(saved.counts, paper.counts) || !hasCompleteSnapshots(saved)) throw new ComposerProtocolError()
      apply({ type: 'saveSucceeded', seq, paperId: paper.id, saved })
      persist({ version: 1, draft: copyConditions(stateRef.current.draft), generation: recordRef.current?.generation ?? null, previewId: paper.id, pendingSave: null })
    } catch (error: unknown) {
      if (!isCurrent()) return
      if (isComposerAccessError(error)) {
        accessLost(error)
        return
      }
      const message = composerErrorMessage(error, '保存失败，请稍后重试原请求。')
      apply({ type: 'saveFailed', seq, paperId: paper.id, error: message })
      if (canRetryComposerRequest(error)) setRetrySaveInput(pendingSave)
      else if (!(error instanceof ComposerProtocolError)) {
        forgetRecord()
        apply({ type: 'previewInvalidated', paperId: paper.id, error: message })
      } else setNotice('保存响应格式异常，原请求已保留，请重试恢复确认是否已保存。')
    } finally {
      if (requestRef.current === controller) requestRef.current = null
    }
  }

  function editTitle(value: string) {
    if (stateRef.current.save === null && !recordRef.current?.pendingSave) setTitle(value)
  }

  const snapshotsReady = useMemo(
    () => state.preview !== null && hasCompleteSnapshots(state.preview),
    [state.preview],
  )

  const draftLocked = state.save !== null || state.pendingSave !== null
  const optionsReady = !optionsLoading && options !== null && options.subject === subject

  return {
    state, ownerId, subject, options, optionsLoading, optionsError, ready, bootstrapError, notice, title,
    prefillTarget,
    retryGenerationInput, retrySaveInput,
    draftLocked,
    subjectSwitchDisabled: draftLocked || state.generation !== null,
    canGenerate: ready && optionsReady && state.generation === null && !draftLocked,
    canSave: ready && optionsReady && canSave(state) && snapshotsReady,
    switchSubject,
    retryOptions: () => { void loadSubjectOptions(subjectRef.current) },
    changeDraft, editTitle, accessLost,
    generate: () => { void runGeneration() },
    retryGeneration: () => { if (retryGenerationInput !== null) void runGeneration(retryGenerationInput) },
    save: () => { void runSave() },
    retrySave: () => { if (retrySaveInput !== null) void runSave(retrySaveInput) },
    reload: () => setBootstrapAttempt((value) => value + 1),
  }
}
