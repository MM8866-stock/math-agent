// 模块职责：题库内英语手选组卷的独立内存状态钩子，隔离自动组卷恢复存储，保障原键重试与选集变更重建。

'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type { QuestionDto } from '@/lib/api'
import { generatePreview, savePreview } from '@/lib/api/paper-composer'

import { buildManualEnglishConditions, classifyManualEnglishQuestions, type ManualEnglishSelection } from './englishManual'
import { canRetryComposerRequest, composerErrorMessage, ComposerProtocolError, isComposerAccessError, isComposerMissingPreview } from './errors'
import { hasCompleteSnapshots } from './snapshot'
import { canSave, composerReducer, conditionKey, initialComposerState } from './state'
import { composerSubjectShortLabel, composerSubjectTitle, initialDraftForSubject } from './subject'
import type {
  ComposerConditions,
  ComposerEvent,
  ComposerState,
  EnglishGrade,
  GenerateInput,
  PendingSave,
  SaveInput,
  ShanghaiComposerSubject,
} from './types'
import { copyConditions, copySaveInput, isComposerConditions, isFreshPreview, isGenerationResult, isPaperView, isSaveInput, sameCountRows } from './validation'

interface UseEnglishManualComposerParams {
  userId: string | null
  appliedSubject?: ShanghaiComposerSubject | null
  appliedEnglish?: boolean
  grade: EnglishGrade | null
  selectedQuestions: QuestionDto[]
}

export interface EnglishManualComposerController {
  open: boolean
  subject: ShanghaiComposerSubject
  appliedRollout: boolean
  appliedEnglish: boolean
  grade: EnglishGrade | null
  selection: ManualEnglishSelection
  liveConditions: ComposerConditions | null
  conditionsChanged: boolean
  state: ComposerState
  title: string
  notice: string | null
  retryGenerationInput: GenerateInput | null
  retrySaveInput: PendingSave | null
  busy: boolean
  draftLocked: boolean
  canTriggerCompose: boolean
  canRegenerate: boolean
  canSave: boolean
  canClose: boolean
  compose(): void
  regenerate(): void
  retryGeneration(): void
  save(): void
  retrySave(): void
  editTitle(value: string): void
  close(): void
}

export function useEnglishManualComposer({
  userId,
  appliedSubject,
  appliedEnglish = false,
  grade,
  selectedQuestions,
}: UseEnglishManualComposerParams): EnglishManualComposerController {
  const activeSubject: ShanghaiComposerSubject | null =
    appliedSubject !== undefined ? appliedSubject : (appliedEnglish ? 'english' : null)
  const effectiveSubject: ShanghaiComposerSubject = activeSubject ?? 'english'
  const appliedRollout = activeSubject !== null
  const [open, setOpen] = useState(false)
  const [state, setState] = useState(initialComposerState)
  const stateRef = useRef(initialComposerState())
  const [title, setTitle] = useState('')
  const [notice, setNotice] = useState<string | null>(null)
  const [retryGenerationInput, setRetryGenerationInput] = useState<GenerateInput | null>(null)
  const [retrySaveInput, setRetrySaveInput] = useState<PendingSave | null>(null)
  const retryGenerationRef = useRef<GenerateInput | null>(null)
  const requestRef = useRef<AbortController | null>(null)
  const userIdRef = useRef(userId)

  const selection = useMemo(
    () => classifyManualEnglishQuestions(selectedQuestions, effectiveSubject),
    [selectedQuestions, effectiveSubject],
  )
  const liveConditions = useMemo(
    () => (appliedRollout && grade !== null
      ? buildManualEnglishConditions(grade, selection.eligible, effectiveSubject)
      : null),
    [appliedRollout, grade, selection.eligible, effectiveSubject],
  )
  const liveConditionKey = useMemo(
    () => (liveConditions !== null ? conditionKey(liveConditions) : null),
    [liveConditions],
  )
  const liveConditionsRef = useRef(liveConditions)
  const liveConditionKeyRef = useRef(liveConditionKey)

  useEffect(() => {
    liveConditionsRef.current = liveConditions
    liveConditionKeyRef.current = liveConditionKey
  }, [liveConditions, liveConditionKey])

  const apply = useCallback((event: ComposerEvent) => {
    const next = composerReducer(stateRef.current, event)
    stateRef.current = next
    setState(next)
    return next
  }, [])

  const resetAll = useCallback(() => {
    requestRef.current?.abort()
    requestRef.current = null
    const clean = initialComposerState()
    stateRef.current = clean
    setState(clean)
    setOpen(false)
    setTitle('')
    setNotice(null)
    retryGenerationRef.current = null
    setRetryGenerationInput(null)
    setRetrySaveInput(null)
  }, [])

  // 切换登录身份时立即清零内存态并中止请求，防止错用他人草稿或预览。
  useEffect(() => {
    if (userIdRef.current !== userId) {
      userIdRef.current = userId
      resetAll()
    }
  }, [userId, resetAll])

  useEffect(() => () => {
    requestRef.current?.abort()
    requestRef.current = null
  }, [])

  // 同步当前题库选集到草稿态（有未决或进行中的保存时锁定草稿，不覆盖原待保存见证）。
  useEffect(() => {
    if (stateRef.current.save !== null || stateRef.current.pendingSave !== null) return
    const nextDraft = liveConditions ?? initialDraftForSubject(effectiveSubject)
    const nextKey = conditionKey(nextDraft)
    if (stateRef.current.draftConditionKey !== nextKey) {
      apply({ type: 'draftChanged', conditions: nextDraft })
    }
  }, [liveConditions, effectiveSubject, apply])

  // 本地过期计时仅阻止新保存，不否定已发出可能已提交的原保存重试。
  useEffect(() => {
    const paper = state.preview
    if (paper === null || paper.state !== 'preview' || paper.expires_at === null) return
    const remaining = Math.max(0, Date.parse(paper.expires_at) - Date.now())
    const timer = window.setTimeout(() => {
      if (stateRef.current.preview?.id === paper.id
        && stateRef.current.preview.state === 'preview'
        && stateRef.current.pendingSave === null) {
        apply({ type: 'previewInvalidated', paperId: paper.id, error: '组卷预览已过期，请重新生成预览。' })
      }
    }, Math.min(remaining, 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [state.preview, apply])

  const runGeneration = useCallback(async (targetConditions: ComposerConditions, original?: GenerateInput) => {
    const owner = userIdRef.current
    const current = stateRef.current
    if (requestRef.current !== null || current.generation !== null || current.save !== null || current.pendingSave !== null) return
    const conditions = original?.conditions ?? targetConditions
    const shortName = composerSubjectShortLabel(effectiveSubject)
    if (!isComposerConditions(conditions) || !Array.isArray(conditions.question_ids)) {
      setNotice(`请确认已选择高一/高二/高三，并至少勾选 1 道符合条件的${shortName}正式题目（最多 200 道）。`)
      return
    }
    const body: GenerateInput = {
      request_key: original?.request_key ?? crypto.randomUUID(),
      conditions: copyConditions(conditions),
    }
    apply({ type: 'draftChanged', conditions: body.conditions })
    const seq = stateRef.current.requestSeq + 1
    const key = conditionKey(body.conditions)
    const next = apply({ type: 'generationStarted', seq, conditionKey: key, requestKey: body.request_key })
    if (next.generation?.seq !== seq) return
    const controller = new AbortController()
    requestRef.current = controller
    setNotice(null)
    retryGenerationRef.current = null
    setRetryGenerationInput(null)
    setRetrySaveInput(null)

    function isCurrent() {
      return requestRef.current === controller && !controller.signal.aborted && userIdRef.current === owner
    }

    try {
      const result: unknown = await generatePreview(body, controller.signal)
      if (!isCurrent()) return
      if (!isGenerationResult(result, body.conditions)
        || result.preview === null
        || conditionKey(result.preview.conditions) !== key
        || !isFreshPreview(result.preview)
        || !hasCompleteSnapshots(result.preview)) {
        throw new ComposerProtocolError('手选题目预览与所选顺序或题量不一致，未展示不完整或被替换的试卷。')
      }
      apply({ type: 'generationSucceeded', seq, conditionKey: key, result })
      setTitle('')
      // 如果请求期间用户改了题库勾选，保持草稿反映最新选集以便立刻提示“条件已更改”。
      const latest = liveConditionsRef.current
      const latestKey = liveConditionKeyRef.current
      if (latest !== null && latestKey !== key) {
        apply({ type: 'draftChanged', conditions: latest })
      } else if (latest === null) {
        apply({ type: 'draftChanged', conditions: initialDraftForSubject(effectiveSubject) })
      }
    } catch (error: unknown) {
      if (!isCurrent()) return
      if (isComposerAccessError(error)) {
        resetAll()
        return
      }
      const message = composerErrorMessage(
        error,
        '手选组卷生成失败，所选题目可能不符合当前年级要求或状态已变化，请核对后重试。',
      )
      apply({ type: 'generationFailed', seq, error: message })
      if (canRetryComposerRequest(error)) {
        retryGenerationRef.current = body
        setRetryGenerationInput(body)
      }
      if (isComposerMissingPreview(error) && stateRef.current.preview !== null) {
        apply({ type: 'previewInvalidated', paperId: stateRef.current.preview.id, error: message })
      }
    } finally {
      if (requestRef.current === controller) requestRef.current = null
    }
  }, [apply, effectiveSubject, resetAll])

  const compose = useCallback(() => {
    if (requestRef.current !== null || stateRef.current.generation !== null
      || stateRef.current.save !== null || stateRef.current.pendingSave !== null) return
    if (!appliedRollout || grade === null) {
      setNotice('请先在上方筛选并应用高一、高二或高三年级，再使用所选题组卷。')
      return
    }
    const conditions = liveConditionsRef.current
    if (conditions === null) {
      setNotice(`请至少勾选 1 道符合条件的${composerSubjectTitle(effectiveSubject)}正式题目（最多 200 道）。`)
      return
    }
    setOpen(true)
    const key = conditionKey(conditions)
    const retryable = retryGenerationRef.current
    if (retryable !== null && conditionKey(retryable.conditions) === key) {
      void runGeneration(conditions, retryable)
      return
    }
    const existing = stateRef.current.preview
    if (existing !== null
      && stateRef.current.previewConditionKey === key
      && stateRef.current.invalidPreviewId !== existing.id
      && (existing.state === 'saved' || isFreshPreview(existing))) {
      return
    }
    void runGeneration(conditions)
  }, [appliedRollout, effectiveSubject, grade, runGeneration])

  const regenerate = useCallback(() => {
    if (requestRef.current !== null || stateRef.current.generation !== null
      || stateRef.current.save !== null || stateRef.current.pendingSave !== null) return
    const conditions = liveConditionsRef.current
    if (!appliedRollout || grade === null || conditions === null) {
      setNotice(`请先确认已应用高一/高二/高三，并勾选至少 1 道符合条件的${composerSubjectShortLabel(effectiveSubject)}正式题目。`)
      return
    }
    const key = conditionKey(conditions)
    const retryable = retryGenerationRef.current
    if (retryable !== null && conditionKey(retryable.conditions) === key) {
      void runGeneration(conditions, retryable)
      return
    }
    void runGeneration(conditions)
  }, [appliedRollout, effectiveSubject, grade, runGeneration])

  const retryGeneration = useCallback(() => {
    const original = retryGenerationRef.current
    if (original === null) return
    void runGeneration(original.conditions, original)
  }, [runGeneration])

  const runSave = useCallback(async (original?: PendingSave) => {
    const owner = userIdRef.current
    if (requestRef.current !== null) return
    const paper = stateRef.current.preview
    if (paper === null || paper.state !== 'preview' || !hasCompleteSnapshots(paper)) return
    const paperKey = conditionKey(paper.conditions)
    if (original !== undefined) {
      if (original.paperId !== paper.id) return
      apply({ type: 'draftChanged', conditions: paper.conditions })
    } else {
      if (liveConditionKeyRef.current === null || liveConditionKeyRef.current !== paperKey) return
      if (!canSave(stateRef.current)) return
    }
    const body: SaveInput = copySaveInput(original?.body ?? { title, preview_hash: paper.preview_hash })
    if (!isSaveInput(body)) {
      setNotice('试卷标题需为 1–120 个字符，不能只包含空白。')
      return
    }
    const seq = stateRef.current.saveSeq + 1
    const next = apply({
      type: original === undefined ? 'saveStarted' : 'saveRetryStarted',
      seq,
      paperId: paper.id,
      body,
    })
    if (next.save?.seq !== seq) return
    const pendingSave: PendingSave = { paperId: paper.id, body }
    const controller = new AbortController()
    requestRef.current = controller
    setNotice(null)
    setRetrySaveInput(null)
    setTitle(body.title)

    function isCurrent() {
      return requestRef.current === controller && !controller.signal.aborted && userIdRef.current === owner
    }

    try {
      const saved: unknown = await savePreview(paper.id, body, controller.signal)
      if (!isCurrent()) return
      if (!isPaperView(saved) || saved.state !== 'saved' || saved.id !== paper.id
        || saved.title !== body.title || saved.preview_hash !== body.preview_hash
        || conditionKey(saved.conditions) !== paperKey
        || !sameCountRows(saved.counts, paper.counts) || !hasCompleteSnapshots(saved)) {
        throw new ComposerProtocolError('保存响应格式异常，请稍后到“我的组卷”核对是否已保存。')
      }
      apply({ type: 'saveSucceeded', seq, paperId: paper.id, saved })
    } catch (error: unknown) {
      if (!isCurrent()) return
      if (isComposerAccessError(error)) {
        resetAll()
        return
      }
      const message = composerErrorMessage(error, '保存失败，请稍后重试原请求。')
      apply({ type: 'saveFailed', seq, paperId: paper.id, error: message })
      if (canRetryComposerRequest(error)) {
        setRetrySaveInput(pendingSave)
      } else if (!(error instanceof ComposerProtocolError)) {
        apply({ type: 'previewInvalidated', paperId: paper.id, error: message })
      } else {
        setNotice(message)
      }
    } finally {
      if (requestRef.current === controller) requestRef.current = null
    }
  }, [apply, resetAll, title])

  const editTitle = useCallback((value: string) => {
    if (stateRef.current.save === null && stateRef.current.pendingSave === null) setTitle(value)
  }, [])

  const close = useCallback(() => {
    if (stateRef.current.generation !== null || stateRef.current.save !== null || stateRef.current.pendingSave !== null) {
      return
    }
    setOpen(false)
  }, [])

  const snapshotsReady = useMemo(
    () => state.preview !== null && hasCompleteSnapshots(state.preview),
    [state.preview],
  )
  const draftLocked = state.save !== null || state.pendingSave !== null
  const busy = state.generation !== null || state.save !== null
  const paper = state.preview
  const conditionsChanged = paper !== null
    && paper.state === 'preview'
    && (liveConditionKey === null || liveConditionKey !== state.previewConditionKey)
  const canSaveNow = !draftLocked
    && !conditionsChanged
    && liveConditionKey !== null
    && liveConditionKey === state.previewConditionKey
    && canSave(state)
    && snapshotsReady

  return {
    open,
    subject: effectiveSubject,
    appliedRollout,
    appliedEnglish: effectiveSubject === 'english' && appliedRollout,
    grade,
    selection,
    liveConditions,
    conditionsChanged,
    state,
    title,
    notice,
    retryGenerationInput,
    retrySaveInput,
    busy,
    draftLocked,
    canTriggerCompose: appliedRollout && grade !== null && liveConditions !== null && !busy && !draftLocked,
    canRegenerate: appliedRollout && grade !== null && liveConditions !== null && !busy && !draftLocked,
    canSave: canSaveNow,
    canClose: !busy && !draftLocked,
    compose,
    regenerate,
    retryGeneration,
    save: () => { void runSave() },
    retrySave: () => { if (retrySaveInput !== null) void runSave(retrySaveInput) },
    editTitle,
    close,
  }
}
