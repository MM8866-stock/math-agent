'use client'

import React, { useState, useEffect, useCallback, Suspense } from 'react'
import Link from 'next/link'
import { useSearchParams } from 'next/navigation'
import type { AxiosError } from 'axios'
import LatexRenderer from '@/components/LatexRenderer'
import DraftCard from '@/components/DraftCard'
import { toast } from 'sonner'
import { Skeleton } from '@/components/Skeleton'
import { Modal } from '@/components/Modal'
import {
  listDrafts,
  getDraftDetail,
  getDraftSource,
  patchDraft,
  publishDraft,
  publishDraftToQuestion,
  batchPublishDrafts,
  deleteDraft,
  getQuestionDetail,
  listTopics,
  classifyDraft,
  skipDraftMetadata,
  listMetadataSuggestions,
  listIngestionIssues,
  acceptMetadataSuggestion,
  rejectMetadataSuggestion,
  batchSkipMetadata,
  batchMarkContentReady,
  getZjwPaperDetail,
  getZjwSourceQuestion,
  retryZjwPaper,
  retryZjwQuestion,
  type DraftSummary,
  type DraftDetail,
  type DraftSource,
  type IngestionIssue,
  type MetadataSuggestion,
  type TopicItem,
  type ZjwPaperRetryFrom,
  type ZjwQuestionRetryFrom,
  type ZjwPaperDetailResponse,
  type ZjwSourceQuestionDetail,
} from '@/lib/api'
import {
  formatPublishWarning,
  getContentStatusTone,
  getMetadataStatusTone,
  getStatusLabel,
} from '@/lib/status-labels'
import { SourceTracePanel } from './_components/SourceTracePanel'
import { ZjwFailedQuestionsBanner } from './_components/ZjwFailedQuestionsBanner'
import { ZjwSourceDrawer } from './_components/ZjwSourceDrawer'
import { sourcePagesLabel } from './_utils/sourceTrace'
import { getZjwSourceQuestionId } from './_utils/zjwSource'

type ApiErrorResponse = {
  error?: {
    message?: string
  }
}

type Notice = {
  type: 'success' | 'warning' | 'error' | 'info'
  title: string
  message?: string
  details?: string[]
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/**
 * 从接口异常中提取审核页提示文本。
 *
 * 参数:
 * err: 捕获到的异常对象。
 * fallback: 没有后端消息时使用的兜底文案。
 *
 * 返回:
 * 可直接传给 toast 或错误面板的消息。
 */
function getApiErrorMessage(err: unknown, fallback: string) {
  const error = err as AxiosError<ApiErrorResponse>
  return error.response?.data?.error?.message || error.message || fallback
}

/**
 * 渲染审核页外层入口。
 *
 * 返回:
 * 带 Suspense 包装的审核内容，支持读取 URL 查询参数。
 */
export default function ReviewPage() {
  return (
    <Suspense fallback={<div className="p-8 text-center text-gray-400">加载中...</div>}>
      <ReviewContent />
    </Suspense>
  )
}

/**
 * 渲染题目草稿审核主界面。
 *
 * 返回:
 * 草稿列表、详情编辑、元数据建议、溯源面板和发布操作区域。
 */
function ReviewContent() {
  const searchParams = useSearchParams()
  const fileId = searchParams.get('file_id') || ''
  const isValidFileId = !fileId || UUID_PATTERN.test(fileId)

  const [drafts, setDrafts] = useState<DraftSummary[]>([])
  const [total, setTotal] = useState(0)
  const [selectedDraft, setSelectedDraft] = useState<DraftDetail | null>(null)
  const [editing, setEditing] = useState(false)
  const [editStem, setEditStem] = useState('')
  const [editAnswer, setEditAnswer] = useState('')
  const [editSolution, setEditSolution] = useState('')
  const [saving, setSaving] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [subject, setSubject] = useState('math')
  const [topics, setTopics] = useState<TopicItem[]>([])
  const [editTopicId, setEditTopicId] = useState('')
  const [editDifficulty, setEditDifficulty] = useState('1')
  const [classifying, setClassifying] = useState(false)
  const [contentFilter, setContentFilter] = useState('')
  const [metadataFilter, setMetadataFilter] = useState('')
  const [publishMode, setPublishMode] = useState<'strict' | 'normal' | 'quick'>('normal')
  const [targetQuestionId, setTargetQuestionId] = useState('')
  const [updatingQuestion, setUpdatingQuestion] = useState(false)
  const [metadataSuggestions, setMetadataSuggestions] = useState<MetadataSuggestion[]>([])
  const [ingestionIssues, setIngestionIssues] = useState<IngestionIssue[]>([])
  const [notice, setNotice] = useState<Notice | null>(null)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [deleteDraftId, setDeleteDraftId] = useState<string | null>(null)
  const [batchPublishModalOpen, setBatchPublishModalOpen] = useState(false)
  const [sourcePanelOpen, setSourcePanelOpen] = useState(false)
  const [sourcePanelMode, setSourcePanelMode] = useState<'ocr' | 'zjw'>('ocr')
  const [sourceData, setSourceData] = useState<DraftSource | null>(null)
  const [sourceLoading, setSourceLoading] = useState(false)
  const [sourceError, setSourceError] = useState<string | null>(null)
  const [activeSourcePage, setActiveSourcePage] = useState<number | null>(null)
  const [zjwSourceData, setZjwSourceData] = useState<ZjwSourceQuestionDetail | null>(null)
  const [zjwSourceLoading, setZjwSourceLoading] = useState(false)
  const [zjwSourceError, setZjwSourceError] = useState<string | null>(null)
  const [zjwPaperDetail, setZjwPaperDetail] = useState<ZjwPaperDetailResponse | null>(null)
  const [zjwPaperError, setZjwPaperError] = useState<string | null>(null)
  const [zjwRetryingKey, setZjwRetryingKey] = useState<string | null>(null)
  const [zjwRetryError, setZjwRetryError] = useState<string | null>(null)

  // Load drafts
  const loadDrafts = useCallback(async () => {
    if (!fileId || !isValidFileId) return
    try {
      // 审核列表始终低置信优先，让人工先处理最可能切错、漏答案或绑定失败的题。
      const res = await listDrafts(fileId, {
        page_size: 100,
        content_status: contentFilter || undefined,
        metadata_status: metadataFilter || undefined,
      })
      // Sort by confidence ascending (low confidence first)
      const sorted = [...res.items].sort(
        (a, b) => (a.confidence ?? 1) - (b.confidence ?? 1),
      )
      setDrafts(sorted)
      setTotal(res.total)
    } catch (err) {
      console.error('Failed to load drafts:', err)
    }
  }, [contentFilter, fileId, isValidFileId, metadataFilter])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadDrafts()
    }, 0)

    return () => window.clearTimeout(timer)
  }, [loadDrafts])

  useEffect(() => {
    void listTopics(subject)
      .then((res) => setTopics(res.chapters.flatMap((chapter) => chapter.topics)))
      .catch((err) => console.error('Failed to load topics:', err))
  }, [subject])

  // Select a draft
  const handleSelect = async (draftId: string) => {
    setLoadingDetail(true)
    try {
      // 详情、元数据建议和导入风险一起加载，确保右侧审核面板能一次性呈现“内容+风险+建议”。
      const [detail, suggestions, issues] = await Promise.all([
        getDraftDetail(draftId),
        listMetadataSuggestions(draftId),
        listIngestionIssues(draftId),
      ])
      setSelectedDraft(detail)
      setMetadataSuggestions(suggestions)
      setIngestionIssues(issues)
      setEditStem(detail.stem_text || '')
      setEditAnswer(detail.answer_text || '')
      setEditSolution(detail.solution_text || '')
      setEditTopicId(detail.primary_topic_id || '')
      setEditDifficulty(String(detail.difficulty || 1))
      setEditing(false)
      setSourcePanelOpen(false)
      setSourceData(null)
      setSourceError(null)
      setActiveSourcePage(null)
      setZjwSourceData(null)
      setZjwPaperDetail(null)
      setTargetQuestionId('')
      setZjwSourceError(null)
      setZjwPaperError(null)
      setZjwRetryError(null)
      setZjwRetryingKey(null)
    } catch (err) {
      toast.error('获取草稿详情失败')
      console.error('Failed to load draft detail:', err)
    } finally {
      setLoadingDetail(false)
    }
  }

  useEffect(() => {
    const sourceQuestionId = getZjwSourceQuestionId(selectedDraft)
    if (!sourceQuestionId) {
      return
    }

    let canceled = false
    void getZjwSourceQuestion(sourceQuestionId)
      .then(async (source) => {
        if (canceled) return null
        setZjwSourceData(source)
        return source.paper.paper_id ? getZjwPaperDetail(source.paper.paper_id) : null
      })
      .then((detail) => {
        if (!canceled) setZjwPaperDetail(detail)
      })
      .catch((err) => {
        if (!canceled) {
          setZjwPaperDetail(null)
          setZjwPaperError(getApiErrorMessage(err, '组卷网失败题清单加载失败'))
        }
      })

    return () => {
      canceled = true
    }
  }, [selectedDraft])

  const handleOpenSource = async () => {
    if (!selectedDraft) return
    const zjwSourceQuestionId = getZjwSourceQuestionId(selectedDraft)
    setSourcePanelOpen(true)

    if (zjwSourceQuestionId) {
      setSourcePanelMode('zjw')
      setZjwSourceError(null)
      setZjwRetryError(null)
      if (zjwSourceData?.source_question_id === zjwSourceQuestionId) return

      setZjwSourceLoading(true)
      try {
        const data = await getZjwSourceQuestion(zjwSourceQuestionId)
        setZjwSourceData(data)
      } catch (err) {
        setZjwSourceError(getApiErrorMessage(err, '组卷网来源加载失败'))
      } finally {
        setZjwSourceLoading(false)
      }
      return
    }

    setSourcePanelMode('ocr')
    if (sourceData?.draft_id === selectedDraft.draft_id) return

    setSourceLoading(true)
    setSourceError(null)
    try {
      const data = await getDraftSource(selectedDraft.draft_id)
      setSourceData(data)
      setActiveSourcePage(data.pages[0]?.page_no ?? null)
    } catch (err) {
      setSourceError(getApiErrorMessage(err, '源文档定位加载失败'))
    } finally {
      setSourceLoading(false)
    }
  }

  const reloadZjwSource = async () => {
    const sourceQuestionId = zjwSourceData?.source_question_id || getZjwSourceQuestionId(selectedDraft)
    if (!sourceQuestionId) return
    const data = await getZjwSourceQuestion(sourceQuestionId)
    setZjwSourceData(data)
    if (data.paper.paper_id) {
      setZjwPaperDetail(await getZjwPaperDetail(data.paper.paper_id))
    }
  }

  const handleRetryZjwQuestion = async (retryFrom: ZjwQuestionRetryFrom) => {
    if (!zjwSourceData) return
    const retryKey = `question:${retryFrom}`
    setZjwRetryingKey(retryKey)
    setZjwRetryError(null)
    try {
      const result = await retryZjwQuestion(zjwSourceData.source_question_id, { retry_from: retryFrom })
      await reloadZjwSource()
      toast.success(result.message || '题目级重试已提交')
    } catch (err) {
      setZjwRetryError(getApiErrorMessage(err, '题目级重试失败'))
    } finally {
      setZjwRetryingKey(null)
    }
  }

  const handleRetryZjwPaper = async (retryFrom: ZjwPaperRetryFrom) => {
    if (!zjwSourceData?.paper.paper_id) return
    const retryKey = `paper:${retryFrom}`
    setZjwRetryingKey(retryKey)
    setZjwRetryError(null)
    try {
      const result = await retryZjwPaper(zjwSourceData.paper.paper_id, { retry_from: retryFrom })
      await reloadZjwSource()
      toast.success(result.message || '试卷级重试已提交')
    } catch (err) {
      setZjwRetryError(getApiErrorMessage(err, '试卷级重试失败'))
    } finally {
      setZjwRetryingKey(null)
    }
  }

  const handleConfirmClassification = async () => {
    if (!selectedDraft) return
    const topic = topics.find((item) => item.id === editTopicId)
    setSaving(true)
    try {
      // 人工确认会同时写入知识点/难度和 confirmed 状态，发布严格模式依赖这两个状态。
      const result = await patchDraft(selectedDraft.draft_id, {
        version: selectedDraft.version,
        primary_topic_id: editTopicId || undefined,
        knowledge_points: topic
          ? [{ topic_id: topic.id, name: topic.name, chapter: topic.chapter, role: 'primary', confidence: 1 }]
          : selectedDraft.knowledge_points || undefined,
        difficulty: Number(editDifficulty),
        difficulty_label: ({ 1: '基础', 2: '中等', 3: '拔高' } as Record<number, string>)[Number(editDifficulty)],
        classification_status: 'confirmed',
        metadata_status: 'confirmed',
      })
      setSelectedDraft({
        ...selectedDraft,
        version: result.version,
        review_status: result.review_status,
        primary_topic_id: editTopicId || selectedDraft.primary_topic_id,
        knowledge_points: topic
          ? [{ topic_id: topic.id, name: topic.name, chapter: topic.chapter, role: 'primary', confidence: 1 }]
          : selectedDraft.knowledge_points,
        difficulty: Number(editDifficulty),
        difficulty_label: ({ 1: '基础', 2: '中等', 3: '拔高' } as Record<number, string>)[Number(editDifficulty)],
        classification_status: 'confirmed',
        metadata_status: 'confirmed',
      })
      void loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '分类保存失败',
        message: getApiErrorMessage(err, '分类保存失败'),
      })
    } finally {
      setSaving(false)
    }
  }

  const handleReclassify = async () => {
    if (!selectedDraft) return
    setClassifying(true)
    try {
      // 重新分类只重跑元数据建议，不改题干、答案和解析等人工内容字段。
      const result = await classifyDraft(selectedDraft.draft_id)
      setSelectedDraft({
        ...selectedDraft,
        classification_status: result.classification_status,
        metadata_status: result.metadata_status || result.classification_status,
        primary_topic_id: result.primary_topic_id || null,
        knowledge_points: result.knowledge_points || null,
        difficulty: result.difficulty || null,
        difficulty_score: result.difficulty_score || null,
        difficulty_label: result.difficulty_label || null,
        difficulty_meta: result.difficulty_meta || null,
        classification_error: result.classification_error || null,
      })
      setEditTopicId(result.primary_topic_id || '')
      setEditDifficulty(String(result.difficulty || 1))
      setMetadataSuggestions(await listMetadataSuggestions(selectedDraft.draft_id))
    } catch (err) {
      setNotice({
        type: 'error',
        title: '重新分类失败',
        message: getApiErrorMessage(err, '重新分类失败'),
      })
    } finally {
      setClassifying(false)
    }
  }

  const handleAcceptSuggestion = async (suggestionId: string) => {
    if (!selectedDraft) return
    setSaving(true)
    try {
      const result = await acceptMetadataSuggestion(selectedDraft.draft_id, suggestionId)
      const detail = await getDraftDetail(selectedDraft.draft_id)
      setSelectedDraft({
        ...detail,
        version: result.version,
        metadata_status: result.metadata_status,
        classification_status: result.classification_status,
      })
      setEditTopicId(detail.primary_topic_id || '')
      setEditDifficulty(String(detail.difficulty || 1))
      setMetadataSuggestions(await listMetadataSuggestions(selectedDraft.draft_id))
      void loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '接受建议失败',
        message: getApiErrorMessage(err, '接受建议失败'),
      })
    } finally {
      setSaving(false)
    }
  }

  const handleRejectSuggestion = async (suggestionId: string) => {
    if (!selectedDraft) return
    setSaving(true)
    try {
      const result = await rejectMetadataSuggestion(selectedDraft.draft_id, suggestionId)
      setSelectedDraft({
        ...selectedDraft,
        version: result.version,
        metadata_status: result.metadata_status,
        classification_status: result.classification_status,
      })
      setMetadataSuggestions(await listMetadataSuggestions(selectedDraft.draft_id))
      void loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '拒绝建议失败',
        message: getApiErrorMessage(err, '拒绝建议失败'),
      })
    } finally {
      setSaving(false)
    }
  }

  const handleSkipMetadata = async () => {
    if (!selectedDraft) return
    setSaving(true)
    try {
      const result = await skipDraftMetadata(selectedDraft.draft_id)
      setSelectedDraft({
        ...selectedDraft,
        version: result.version,
        metadata_status: result.metadata_status,
        classification_status: result.classification_status,
        classification_error: null,
      })
      setMetadataSuggestions(await listMetadataSuggestions(selectedDraft.draft_id))
      void loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '跳过元数据失败',
        message: getApiErrorMessage(err, '跳过元数据失败'),
      })
    } finally {
      setSaving(false)
    }
  }

  const handleBatchSkipMetadata = async () => {
    const ids = Array.from(selected)
    if (ids.length === 0) return
    try {
      const result = await batchSkipMetadata(ids)
      setNotice({
        type: result.summary.failed_count ? 'warning' : 'success',
        title: '批量跳过元数据完成',
        message: `成功 ${result.summary.success_count} 题，失败 ${result.summary.failed_count} 题。`,
        details: result.data.failed.map((item) => item.message || item.draft_id).slice(0, 8),
      })
      setSelected(new Set())
      void loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '批量跳过元数据失败',
        message: getApiErrorMessage(err, '批量跳过元数据失败'),
      })
    }
  }

  const handleBatchMarkReady = async () => {
    const ids = Array.from(selected)
    if (ids.length === 0) return
    try {
      // 批量标记 ready 是人工复核后的显式放行；已发布/已拒绝的草稿后端会拒绝修改。
      const result = await batchMarkContentReady(ids)
      setNotice({
        type: result.summary.failed_count ? 'warning' : 'success',
        title: '批量标记内容可入库完成',
        message: `成功 ${result.summary.success_count} 题，失败 ${result.summary.failed_count} 题。`,
        details: result.data.failed.map((item) => item.message || item.draft_id).slice(0, 8),
      })
      setSelected(new Set())
      void loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '批量标记内容可入库失败',
        message: getApiErrorMessage(err, '批量标记内容可入库失败'),
      })
    }
  }

  // Save draft edits
  const handleSave = async () => {
    if (!selectedDraft) return
    setSaving(true)
    try {
      // 保存内容编辑会触发后端重新计算内容 hash 和质检状态，因此必须携带当前 version。
      const result = await patchDraft(selectedDraft.draft_id, {
        version: selectedDraft.version,
        stem_text: editStem,
        answer_text: editAnswer,
        solution_text: editSolution,
      })
      setSelectedDraft({ ...selectedDraft, version: result.version, review_status: result.review_status })
      setEditing(false)
      loadDrafts()
    } catch (err) {
      setNotice({
        type: 'error',
        title: '保存失败',
        message: getApiErrorMessage(err, '保存失败'),
      })
    } finally {
      setSaving(false)
    }
  }

  // Publish single draft
  const handlePublish = async () => {
    if (!selectedDraft) return
    try {
      // 发布模式决定后端校验强度；普通/快速模式可能成功但返回入库提示。
      const result = await publishDraft(selectedDraft.draft_id, { subject, mode: publishMode })
      const warnings = result.warnings?.map(formatPublishWarning) || []
      if (warnings.length > 0) {
        setNotice({
          type: 'warning',
          title: '已发布，但仍有入库提示',
          message: '题目已进入正式题库，下面这些项建议后续复核。',
          details: warnings,
        })
      } else {
        toast.success('发布成功')
      }
      setSelectedDraft(null)
      loadDrafts()
    } catch (err) {
      toast.error(getApiErrorMessage(err, '发布失败'))
    }
  }

  const handlePublishToExistingQuestion = async () => {
    if (!selectedDraft) return
    const questionId = targetQuestionId.trim()
    if (!UUID_PATTERN.test(questionId)) {
      toast.error('请输入有效的正式题 ID')
      return
    }
    setUpdatingQuestion(true)
    try {
      const question = await getQuestionDetail(questionId)
      const result = await publishDraftToQuestion(selectedDraft.draft_id, {
        question_id: question.question_id,
        version: question.version,
        mode: publishMode,
      })
      const warnings = result.warnings?.map(formatPublishWarning) || []
      if (warnings.length > 0) {
        setNotice({
          type: 'warning',
          title: '已更新正式题，但仍有入库提示',
          message: '当前草稿已更新到指定正式题，下面这些项建议后续复核。',
          details: warnings,
        })
      } else {
        toast.success('已更新已有正式题')
      }
      setTargetQuestionId('')
      setSelectedDraft(null)
      loadDrafts()
    } catch (err) {
      toast.error(getApiErrorMessage(err, '更新已有正式题失败'))
    } finally {
      setUpdatingQuestion(false)
    }
  }

  // Batch publish
  const handleBatchPublish = () => {
    if (selected.size === 0) return
    setBatchPublishModalOpen(true)
  }

  const confirmBatchPublish = async () => {
    setBatchPublishModalOpen(false)
    const ids = Array.from(selected)
    if (ids.length === 0) return
    try {
      // 批量发布按题返回 succeeded/failed，前端汇总 warning 和失败原因给审核人员二次处理。
      const result = await batchPublishDrafts(ids, { subject, mode: publishMode })
      const warningCount = result.data.succeeded.reduce(
        (count, item) => count + (item.warnings?.length || 0),
        0,
      )
      const warningDetails = result.data.succeeded
        .flatMap((item) => (item.warnings || []).map(formatPublishWarning))
        .slice(0, 8)
      const failedDetails = result.data.failed
        .map((item) => item.message || item.error_code || item.draft_id)
        .slice(0, 8)
      if (result.summary.failed_count > 0 || warningCount > 0) {
        setNotice({
          type: 'warning',
          title: '批量发布完成',
          message: `成功 ${result.summary.success_count} 题，失败 ${result.summary.failed_count} 题，入库提示 ${warningCount} 条。`,
          details: [
            ...warningDetails.map((w) => `提示: ${w}`),
            ...failedDetails.map((w) => `失败: ${w}`),
          ],
        })
      } else {
        toast.success(`成功批量发布 ${result.summary.success_count} 题`)
      }
      setSelected(new Set())
      loadDrafts()
    } catch (err) {
      toast.error(getApiErrorMessage(err, '批量发布请求失败'))
    }
  }

  // Delete draft
  const handleDelete = (draftId: string) => {
    setDeleteDraftId(draftId)
  }

  const confirmDelete = async () => {
    if (!deleteDraftId) return
    try {
      await deleteDraft(deleteDraftId)
      if (selectedDraft?.draft_id === deleteDraftId) setSelectedDraft(null)
      toast.success('草稿已删除')
      loadDrafts()
    } catch (err) {
      toast.error(getApiErrorMessage(err, '删除失败'))
    } finally {
      setDeleteDraftId(null)
    }
  }

  // Toggle selection
  const toggleSelect = (draftId: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(draftId)) next.delete(draftId)
      else next.add(draftId)
      return next
    })
  }

  const selectAll = () => {
    if (selected.size === drafts.length) {
      setSelected(new Set())
    } else {
      setSelected(new Set(drafts.map((d) => d.draft_id)))
    }
  }

  if (!fileId) {
    return (
      <div className="p-8 text-center">
        <p className="text-gray-500">请从导入中心完成分类后，再从文件卡片进入审核页</p>
        <Link href="/" className="text-blue-600 hover:underline">← 返回首页</Link>
      </div>
    )
  }

  const readyCount = drafts.filter((item) => item.content_status === 'ready').length
  const needsReviewCount = drafts.filter((item) => item.content_status === 'needs_review').length
  const metadataPendingCount = drafts.filter(
    (item) => !['confirmed', 'skipped'].includes(item.metadata_status || ''),
  ).length
  const noticeClass = notice
    ? ({
        success: 'border-emerald-200 bg-emerald-50 text-emerald-900',
        warning: 'border-amber-200 bg-amber-50 text-amber-900',
        error: 'border-red-200 bg-red-50 text-red-900',
        info: 'border-blue-200 bg-blue-50 text-blue-900',
      } as Record<Notice['type'], string>)[notice.type]
    : ''

  return (
    <div className="flex h-screen bg-slate-50/50">
      <div className="flex-1 flex flex-col overflow-hidden relative">
        {/* Toolbar */}
        <div className="border-b border-slate-200/60 p-4 px-6 flex flex-wrap items-center gap-4 bg-white/80 backdrop-blur-xl z-10">
          <h2 className="text-xl font-bold text-slate-800">
            草稿审核 <span className="text-sm font-normal text-slate-500">({total} 题)</span>
          </h2>
          <label className="text-sm">
            学科:
            <select
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              className="ml-1 border rounded px-2 py-1"
            >
              <option value="math">数学</option>
              <option value="physics">物理</option>
              <option value="chemistry">化学</option>
            </select>
          </label>
          <label className="text-sm">
            内容:
            <select
              value={contentFilter}
              onChange={(e) => setContentFilter(e.target.value)}
              className="ml-1 border rounded px-2 py-1"
            >
              <option value="">全部</option>
              <option value="ready">可入库</option>
              <option value="needs_review">需修题</option>
              <option value="pending">待判定</option>
              <option value="published">已发布</option>
            </select>
          </label>
          <label className="text-sm">
            元数据:
            <select
              value={metadataFilter}
              onChange={(e) => setMetadataFilter(e.target.value)}
              className="ml-1 border rounded px-2 py-1"
            >
              <option value="">全部</option>
              <option value="suggested">有建议</option>
              <option value="confirmed">已确认</option>
              <option value="failed">失败</option>
              <option value="skipped">已跳过</option>
              <option value="pending">待处理</option>
            </select>
          </label>
          <label className="text-sm">
            发布:
            <select
              value={publishMode}
              onChange={(e) => setPublishMode(e.target.value as 'strict' | 'normal' | 'quick')}
              className="ml-1 border rounded px-2 py-1"
            >
              <option value="normal">普通</option>
              <option value="strict">严格</option>
              <option value="quick">快速</option>
            </select>
          </label>
          <span className="text-xs text-slate-500">
            可入库 {readyCount} · 需修题 {needsReviewCount} · 元数据待处理 {metadataPendingCount}
          </span>
          <button
            onClick={selectAll}
            className="text-sm text-blue-600 hover:underline"
          >
            {selected.size === drafts.length ? '取消全选' : '全选'}
          </button>
          {selected.size > 0 && (
            <>
              <button
                onClick={handleBatchMarkReady}
                className="bg-white text-slate-700 px-3 py-1 rounded text-sm ring-1 ring-slate-200 hover:bg-slate-50"
              >
                内容可入库
              </button>
              <button
                onClick={handleBatchSkipMetadata}
                className="bg-white text-slate-700 px-3 py-1 rounded text-sm ring-1 ring-slate-200 hover:bg-slate-50"
              >
                跳过元数据
              </button>
              <button
                onClick={handleBatchPublish}
                className="bg-green-600 text-white px-3 py-1 rounded text-sm hover:bg-green-700"
              >
                批量发布 ({selected.size})
              </button>
            </>
          )}
          <Link href="/" className="ml-auto text-sm text-blue-600 hover:underline">
            ← 返回首页
          </Link>
        </div>
        {notice && (
          <div className={`border-b px-4 py-3 text-sm ${noticeClass}`}>
            <div className="flex items-start justify-between gap-4">
              <div>
                <p className="font-medium">{notice.title}</p>
                {notice.message && <p className="mt-1">{notice.message}</p>}
                {notice.details && notice.details.length > 0 && (
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-xs">
                    {notice.details.map((detail, index) => (
                      <li key={`${detail}-${index}`}>{detail}</li>
                    ))}
                  </ul>
                )}
              </div>
              <button
                type="button"
                onClick={() => setNotice(null)}
                className="rounded bg-white/70 px-2 py-1 text-xs text-slate-600 ring-1 ring-black/5 hover:bg-white"
              >
                关闭
              </button>
            </div>
          </div>
        )}

        <div className="flex flex-1 overflow-hidden relative z-10">
          {/* Draft list */}
          <div className="w-[430px] shrink-0 overflow-auto border-r border-slate-200/60 bg-slate-50/40 p-4 space-y-3">
            {!isValidFileId ? (
              <div className="rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-800 shadow-sm">
                当前审核链接的 file_id 无效，请从上传完成后的“审核”按钮进入。
              </div>
            ) : (
              drafts.map((draft) => (
                <DraftCard
                  key={draft.draft_id}
                  draft={draft}
                  isSelected={selectedDraft?.draft_id === draft.draft_id}
                  isChecked={selected.has(draft.draft_id)}
                  onSelect={handleSelect}
                  onToggleCheck={toggleSelect}
                />
              ))
            )}
          </div>

          {/* Draft detail */}
          <div className="flex-1 overflow-auto bg-white/50 p-8 backdrop-blur-sm">
            {loadingDetail ? (
              <div className="space-y-6">
                <Skeleton className="h-8 w-1/3" />
                <Skeleton className="h-40 w-full" />
                <Skeleton className="h-20 w-full" />
                <Skeleton className="h-20 w-full" />
              </div>
            ) : selectedDraft ? (
              <div className="space-y-6">
                <div className="flex items-center justify-between">
                  <h3 className="text-lg font-semibold">
                    题目 #{selectedDraft.question_no || '?'}
                  </h3>
                  <div className="flex gap-2">
                    <button
                      onClick={handleOpenSource}
                      className="rounded bg-white px-3 py-1 text-sm text-blue-700 ring-1 ring-blue-200 hover:bg-blue-50"
                    >
                      {getZjwSourceQuestionId(selectedDraft) ? '查看组卷网来源' : '查看源文档'}
                    </button>
                    {editing ? (
                      <>
                        <button
                          onClick={handleSave}
                          disabled={saving}
                          className="bg-blue-600 text-white px-3 py-1 rounded text-sm"
                        >
                          {saving ? '保存中...' : '保存'}
                        </button>
                        <button
                          onClick={() => setEditing(false)}
                          className="text-sm text-gray-500"
                        >
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        onClick={() => setEditing(true)}
                        className="text-sm text-blue-600 hover:underline"
                      >
                        编辑
                      </button>
                    )}
                  </div>
                </div>

                {zjwPaperError && getZjwSourceQuestionId(selectedDraft) && (
                  <div className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                    {zjwPaperError}
                  </div>
                )}

                {!zjwPaperError && zjwPaperDetail && (
                  <ZjwFailedQuestionsBanner
                    failedQuestions={zjwPaperDetail.failed_questions}
                    questionCount={zjwPaperDetail.paper.question_count}
                    draftCount={zjwPaperDetail.paper.draft_count}
                  />
                )}

                {/* Stem */}
                <div>
                  <label className="text-sm font-medium text-gray-600">题干</label>
                  {editing ? (
                    <textarea
                      value={editStem}
                      onChange={(e) => setEditStem(e.target.value)}
                      className="w-full border rounded p-2 mt-1 font-mono text-sm"
                      rows={6}
                    />
                  ) : (
                    <div className="mt-1 rounded-lg border bg-white p-4 text-lg leading-8">
                      <LatexRenderer text={selectedDraft.stem_text || ''} fileId={selectedDraft.file_id} />
                    </div>
                  )}
                </div>

                {/* Options */}
                {selectedDraft.options_json && (
                  <div>
                    <label className="text-sm font-medium text-gray-600">选项</label>
                    <div className="mt-1 space-y-2 text-lg leading-8">
                      {Object.entries(selectedDraft.options_json).map(([key, value]) => (
                        <div key={key} className="flex gap-3 rounded-lg bg-white px-3 py-2">
                          <span className="font-medium text-slate-700">{key}.</span>
                          <LatexRenderer text={value} fileId={selectedDraft.file_id} />
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Answer */}
                <div>
                  <label className="text-sm font-medium text-gray-600">答案</label>
                  {editing ? (
                    <textarea
                      value={editAnswer}
                      onChange={(e) => setEditAnswer(e.target.value)}
                      className="w-full border rounded p-2 mt-1 font-mono text-sm"
                      rows={2}
                    />
                  ) : (
                    <div className="mt-1 rounded-lg border bg-white p-4 text-lg leading-8">
                      <LatexRenderer text={selectedDraft.answer_text || '(无)'} fileId={selectedDraft.file_id} />
                    </div>
                  )}
                </div>

                {/* Solution */}
                <div>
                  <label className="text-sm font-medium text-gray-600">解析</label>
                  {editing ? (
                    <textarea
                      value={editSolution}
                      onChange={(e) => setEditSolution(e.target.value)}
                      className="w-full border rounded p-2 mt-1 font-mono text-sm"
                      rows={4}
                    />
                  ) : (
                    <div className="mt-1 rounded-lg border bg-white p-4 text-lg leading-8">
                      <LatexRenderer text={selectedDraft.solution_text || '(无)'} fileId={selectedDraft.file_id} />
                    </div>
                  )}
                </div>

                {/* Binding info */}
                <div className="flex flex-wrap items-center gap-2 text-sm text-gray-500">
                  <span>溯源定位: {selectedDraft.binding_status === 'success' ? '已定位' : '低置信'}</span>
                  {selectedDraft.binding_score != null && (
                    <span>
                      分数: {(selectedDraft.binding_score * 100).toFixed(0)}%
                    </span>
                  )}
                  <span>页码: {sourcePagesLabel(selectedDraft.source_pages)}</span>
                  <button
                    onClick={handleOpenSource}
                    className="text-blue-600 hover:underline"
                  >
                    {getZjwSourceQuestionId(selectedDraft) ? '打开来源' : '打开原文'}
                  </button>
                </div>

                {ingestionIssues.length > 0 && (
                  <div className="rounded border border-amber-200 bg-amber-50 p-3 text-sm">
                    <p className="font-medium text-amber-900">入库风险</p>
                    <div className="mt-2 space-y-1">
                      {ingestionIssues.slice(0, 5).map((issue) => (
                        <div key={issue.issue_id} className="text-xs text-amber-800">
                          {issue.severity} · {issue.message}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Classification */}
                <div className="rounded border bg-slate-50 p-3 text-sm">
                  <div className="mb-2 flex items-center justify-between">
                    <p className="font-medium text-slate-700">知识点与难度</p>
                    <div className="flex gap-1">
                      <span className={`rounded-full px-2 py-1 text-xs ${getContentStatusTone(selectedDraft.content_status)}`}>
                        内容 {getStatusLabel('content', selectedDraft.content_status)}
                      </span>
                      <span className={`rounded-full px-2 py-1 text-xs ${getMetadataStatusTone(selectedDraft.metadata_status || selectedDraft.classification_status)}`}>
                        元数据 {getStatusLabel('metadata', selectedDraft.metadata_status || selectedDraft.classification_status)}
                      </span>
                    </div>
                  </div>
                  <div className="grid gap-2 md:grid-cols-2">
                    <label>
                      <span className="block text-xs text-slate-500">知识点</span>
                      <select
                        value={editTopicId}
                        onChange={(e) => setEditTopicId(e.target.value)}
                        className="mt-1 w-full rounded border px-2 py-1"
                      >
                        <option value="">未选择</option>
                        {topics.map((topic) => (
                          <option key={topic.id} value={topic.id}>
                            {topic.chapter} · {topic.name}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      <span className="block text-xs text-slate-500">难度</span>
                      <select
                        value={editDifficulty}
                        onChange={(e) => setEditDifficulty(e.target.value)}
                        className="mt-1 w-full rounded border px-2 py-1"
                      >
                        <option value="1">基础</option>
                        <option value="2">中等</option>
                        <option value="3">拔高</option>
                      </select>
                    </label>
                  </div>
                  <div className="mt-2 text-xs text-slate-500">
                    建议：
                    {selectedDraft.knowledge_points?.map((item) => item.name).join('、') || '无'} ·
                    {selectedDraft.difficulty_label || '-'}
                    {selectedDraft.difficulty_score != null ? ` · ${selectedDraft.difficulty_score}分` : ''}
                  </div>
                  {selectedDraft.classification_error && (
                    <div className="mt-2 rounded bg-red-50 p-2 text-xs text-red-700">
                      {selectedDraft.classification_error}
                    </div>
                  )}
                  <div className="mt-3 flex gap-2">
                    <button
                      onClick={handleConfirmClassification}
                      disabled={saving}
                      className="rounded bg-blue-600 px-3 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
                    >
                      确认分类
                    </button>
                    <button
                      onClick={handleReclassify}
                      disabled={classifying}
                      className="rounded bg-white px-3 py-1 text-blue-700 ring-1 ring-blue-200 hover:bg-blue-50 disabled:opacity-50"
                    >
                      {classifying ? '分类中...' : '重新分类'}
                    </button>
                    <button
                      onClick={handleSkipMetadata}
                      disabled={saving}
                      className="rounded bg-white px-3 py-1 text-slate-700 ring-1 ring-slate-200 hover:bg-slate-50 disabled:opacity-50"
                    >
                      跳过元数据
                    </button>
                  </div>
                </div>

                {metadataSuggestions.length > 0 && (
                  <div className="rounded border bg-white p-3 text-sm">
                    <p className="font-medium text-slate-700">元数据建议历史</p>
                    <div className="mt-2 space-y-2">
                      {metadataSuggestions.slice(0, 4).map((suggestion) => (
                        <div key={suggestion.suggestion_id} className="rounded border p-2">
                          <div className="flex items-center gap-2">
                            <span className="text-xs text-slate-500">{suggestion.status}</span>
                            <span className="text-xs text-slate-500">
                              {suggestion.difficulty_label || '-'}
                              {suggestion.difficulty_score != null ? ` · ${suggestion.difficulty_score}分` : ''}
                            </span>
                            {suggestion.status === 'active' && (
                              <div className="ml-auto flex gap-2">
                                <button
                                  onClick={() => void handleAcceptSuggestion(suggestion.suggestion_id)}
                                  disabled={saving}
                                  className="text-xs text-blue-700 hover:underline disabled:opacity-50"
                                >
                                  接受
                                </button>
                                <button
                                  onClick={() => void handleRejectSuggestion(suggestion.suggestion_id)}
                                  disabled={saving}
                                  className="text-xs text-red-600 hover:underline disabled:opacity-50"
                                >
                                  拒绝
                                </button>
                              </div>
                            )}
                          </div>
                          <div className="mt-1 text-xs text-slate-600">
                            {suggestion.knowledge_points?.map((item) => item.name).join('、') || '未给出知识点'}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* LLM suggestions */}
                {selectedDraft.llm_suggestions && Object.keys(selectedDraft.llm_suggestions).length > 0 && (
                  <div className="p-2 bg-yellow-50 border rounded text-sm">
                    <p className="font-medium text-yellow-800">LLM 建议:</p>
                    <pre className="text-xs mt-1">{JSON.stringify(selectedDraft.llm_suggestions, null, 2)}</pre>
                  </div>
                )}

                {/* Actions */}
                <div className="flex gap-2 pt-4 border-t">
                  <button
                    onClick={handlePublish}
                    className="bg-green-600 text-white px-4 py-2 rounded hover:bg-green-700"
                  >
                    确认入库
                  </button>
                  <button
                    onClick={() => handleDelete(selectedDraft.draft_id)}
                    className={`px-4 py-2 rounded ${
                      deleteDraftId === selectedDraft.draft_id
                        ? 'bg-red-600 text-white hover:bg-red-700'
                        : 'bg-red-100 text-red-600 hover:bg-red-200'
                    }`}
                  >
                    {deleteDraftId === selectedDraft.draft_id ? '确认删除' : '删除'}
                  </button>
                </div>

                {getZjwSourceQuestionId(selectedDraft) && (
                  <div className="rounded border border-slate-200 bg-slate-50 p-3 text-sm">
                    <div className="flex flex-col gap-2 sm:flex-row">
                      <input
                        value={targetQuestionId}
                        onChange={(event) => setTargetQuestionId(event.target.value)}
                        placeholder="正式题 ID"
                        className="min-w-0 flex-1 rounded border px-3 py-2 text-sm"
                      />
                      <button
                        onClick={() => void handlePublishToExistingQuestion()}
                        disabled={updatingQuestion || !targetQuestionId.trim()}
                        className="rounded bg-slate-900 px-3 py-2 text-white hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {updatingQuestion ? '更新中' : '更新已有题'}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="text-center text-gray-400 mt-20">
                点击左侧草稿查看详细内容
              </div>
            )}
          </div>
          {sourcePanelOpen && (
            sourcePanelMode === 'zjw' ? (
              <ZjwSourceDrawer
                source={zjwSourceData}
                loading={zjwSourceLoading}
                error={zjwSourceError}
                retryingKey={zjwRetryingKey}
                retryError={zjwRetryError}
                onRetryQuestion={(retryFrom) => void handleRetryZjwQuestion(retryFrom)}
                onRetryPaper={(retryFrom) => void handleRetryZjwPaper(retryFrom)}
                onClose={() => setSourcePanelOpen(false)}
              />
            ) : (
              <SourceTracePanel
                source={sourceData}
                loading={sourceLoading}
                error={sourceError}
                activePage={activeSourcePage}
                onActivePageChange={setActiveSourcePage}
                onClose={() => setSourcePanelOpen(false)}
              />
            )
          )}
        </div>
      </div>
      <Modal
        isOpen={!!deleteDraftId}
        onClose={() => setDeleteDraftId(null)}
        onConfirm={confirmDelete}
        title="确认删除草稿"
        description="此操作只会删除当前草稿，不会影响已经发布到题库的题目。此操作不可恢复。"
        variant="danger"
        confirmText="删除"
      />
      <Modal
        isOpen={batchPublishModalOpen}
        onClose={() => setBatchPublishModalOpen(false)}
        onConfirm={confirmBatchPublish}
        title="确认批量发布"
        description={`您选中了 ${selected.size} 个草稿。即将以 "${publishMode}" 模式发布入库，请确认继续。`}
        confirmText="批量发布"
      />
    </div>
  )
}
