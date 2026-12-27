// 模块职责：答卷自动批改的新建任务面板（选择共享标准卷、上传私有答卷、隐私计费明示与幂等重试）。

'use client'

import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  ExternalLink,
  FileText,
  Info,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  UploadCloud,
  X,
} from 'lucide-react'
import Link from 'next/link'
import { useEffect, useId, useRef, useState, type ChangeEvent, type DragEvent } from 'react'
import { isAxiosError } from 'axios'

import { startGrading, type GradingRun, type GradingSummary } from '@/lib/api/learningGrading'

import { EditorPaperPicker } from './EditorPaperPicker'
import styles from './Grading.module.css'
import { MultiPhotoArchiveCard } from './MultiPhotoArchiveCard'
import {
  GRADING_ACCEPT,
  GRADING_MAX_PDF_PAGES,
  createGradingRequestId,
  formatFileSize,
  formatGradingTime,
  gradingErrorMessage,
  validateGradingFile,
  gradingTitle,
} from './GradingTypes'

export interface GradingStartPanelProps {
  studentId: string
  studentName: string
  busyGlobal: boolean
  processingRun: GradingSummary | null
  latestReadyDraft: GradingSummary | null
  initialPaperId?: string | null
  initialPaperTitle?: string | null
  onStarted: (run: GradingRun, studentId: string, file: File | null) => void
  onSelectRun: (id: string) => void
  onRefreshHistory: () => void
  onBusyChange: (busy: boolean) => void
}

export function GradingStartPanel({
  studentId,
  studentName,
  busyGlobal,
  processingRun,
  latestReadyDraft,
  initialPaperId = null,
  initialPaperTitle = null,
  onStarted,
  onSelectRun,
  onRefreshHistory,
  onBusyChange,
}: GradingStartPanelProps) {
  const fileInputId = useId()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const requestIdRef = useRef<string>(createGradingRequestId())
  const mountedRef = useRef(true)
  const submittingRef = useRef(false)

  const [paperId, setPaperId] = useState<string | null>(initialPaperId)
  const [paperTitle, setPaperTitle] = useState<string | null>(initialPaperTitle)
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  const [dragActive, setDragActive] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      onBusyChange(false)
    }
  }, [onBusyChange])

  const busy = submitting || busyGlobal
  const locked = busy || processingRun !== null
  const canSubmit = !locked && fileError === null && (file !== null || paperId !== null)

  const rotateRequestId = () => {
    requestIdRef.current = createGradingRequestId()
    setSubmitError(null)
  }

  const handlePaperChange = (nextId: string | null, nextTitle: string | null) => {
    if (locked) return
    setPaperId(nextId)
    setPaperTitle(nextTitle)
    rotateRequestId()
  }

  const rejectFile = (message: string) => {
    setFile(null)
    setFileError(message)
    if (fileInputRef.current) fileInputRef.current.value = ''
    rotateRequestId()
  }

  const acceptFile = (candidate: File | null) => {
    if (locked || !candidate) return
    const validationError = validateGradingFile(candidate)
    if (validationError) {
      rejectFile(validationError)
      return
    }
    setFileError(null)
    setFile(candidate)
    rotateRequestId()
  }

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0] ?? null
    acceptFile(picked)
  }

  const handleClearFile = () => {
    if (locked) return
    setFile(null)
    setFileError(null)
    if (fileInputRef.current) fileInputRef.current.value = ''
    rotateRequestId()
  }

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    if (!locked && !dragActive) setDragActive(true)
  }

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setDragActive(false)
    }
  }

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragActive(false)
    if (locked) return
    const droppedFiles = event.dataTransfer.files
    if (!droppedFiles || droppedFiles.length === 0) return
    if (droppedFiles.length > 1) {
      rejectFile('一次仅支持上传单个答卷文件，请重新选择单个 PDF 或 PNG / JPEG 图片。')
      return
    }
    acceptFile(droppedFiles[0] ?? null)
  }

  const handleSubmit = async () => {
    if (!canSubmit || submittingRef.current) return
    // 同一次表单输入在出错重试时自动复用同一个 requestId，避免重复扣费。
    const requestId = requestIdRef.current
    const submitStudentId = studentId
    submittingRef.current = true
    setSubmitting(true)
    onBusyChange(true)
    setSubmitError(null)
    try {
      const run = await startGrading(submitStudentId, {
        requestId,
        file,
        paperId,
      })
      submittingRef.current = false
      if (!mountedRef.current) return
      setSubmitting(false)
      onBusyChange(false)
      requestIdRef.current = createGradingRequestId()
      setFile(null)
      setFileError(null)
      if (fileInputRef.current) fileInputRef.current.value = ''
      onStarted(run, submitStudentId, file)
    } catch (error) {
      submittingRef.current = false
      if (!mountedRef.current) return
      setSubmitting(false)
      onBusyChange(false)
      const detail = gradingErrorMessage(
        error,
        '提交答卷失败，请检查网络连接后重试（重试将复用本次请求编号，不会重复扣费）。',
      )
      setSubmitError(detail)
      if (isAxiosError(error) && error.response?.status === 409) {
        onRefreshHistory()
      }
    }
  }

  const handleResetAll = () => {
    if (locked) return
    setFile(null)
    setFileError(null)
    setPaperId(null)
    setPaperTitle(null)
    if (fileInputRef.current) fileInputRef.current.value = ''
    rotateRequestId()
  }

  const submitLabel = submitting
    ? file
      ? '正在上传并提交识别…'
      : '正在载入标准卷…'
    : file
      ? '识别并批改'
      : paperId
        ? '载入标准卷并开始批改'
        : '识别并批改'

  return (
    <div className={styles.mainStage}>
      {/* 当前已有正在处理的任务时锁定提交 */}
      {processingRun && (
        <div className={`${styles.callout} ${styles.calloutBlue}`} role="status">
          <Loader2 size={18} className={`${styles.calloutIcon} ${styles.spin}`} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <p className={styles.calloutTitle}>当前学生有一份答卷正在识别批改中</p>
            <span>
              同一学生一次仅支持处理一份答卷（提交时间 {formatGradingTime(processingRun.created_at)}
              ），请等待当前任务完成后再提交新答卷。
            </span>
          </div>
          <button
            type="button"
            className={styles.secondaryBtn}
            disabled={busy}
            onClick={() => onSelectRun(processingRun.id)}
          >
            查看处理进度
            <ArrowRight size={14} aria-hidden="true" />
          </button>
        </div>
      )}

      {/* 存在未确认草稿时提供一键继续核对入口 */}
      {!processingRun && latestReadyDraft && (
        <div className={`${styles.callout} ${styles.calloutGreen}`} role="region" aria-label="未确认批改草稿提示">
          <Info size={18} className={styles.calloutIcon} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <p className={styles.calloutTitle}>有待核对的答卷批改草稿尚未写入成绩</p>
            <span>
              「{gradingTitle(latestReadyDraft)}」创建于{' '}
              {formatGradingTime(latestReadyDraft.created_at)}，可直接继续逐题核对或下方另起新批改。
            </span>
          </div>
          <button
            type="button"
            className={styles.secondaryBtn}
            disabled={busy}
            onClick={() => onSelectRun(latestReadyDraft.id)}
          >
            继续核对草稿
            <ArrowRight size={14} aria-hidden="true" />
          </button>
        </div>
      )}

      {/* 第一步：可选关联共享标准卷 */}
      <section className={styles.card} aria-label="选择共享标准卷">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeading}>
            <div className={styles.cardTitleRow}>
              <span className={styles.accentDot} aria-hidden="true" />
              <h2 className={styles.cardTitle}>一、选择共享标准卷（可选）</h2>
              <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                可仅选标准卷手填作答
              </span>
            </div>
            <p className={styles.cardSubtitle}>
              选择后按标准卷的题号、参考答案和知识点批改。没有答卷文件时，可手填答案。
            </p>
          </div>
        </div>

        <EditorPaperPicker
          paperId={paperId}
          paperTitle={paperTitle}
          disabled={locked}
          onChange={handlePaperChange}
        />

        <div className={`${styles.callout} ${styles.calloutAmber}`} role="note">
          <ShieldAlert size={17} className={styles.calloutIcon} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <p className={styles.calloutTitle}>共享题库与学生私有答卷严格隔离</p>
            <span>
              如需将新的空白标准试卷识别入库，请前往{' '}
              <Link href="/imports" className={styles.inlineLink}>
                导入中心
                <ExternalLink size={12} aria-hidden="true" />
              </Link>
              。<strong>切勿将包含学生手写作答或身份信息的答卷上传到共享题库</strong>；学生私有答卷请仅在下方区域上传。
            </span>
          </div>
        </div>
      </section>

      {/* 第二步：上传私有已作答试卷 */}
      <section className={styles.card} aria-label="上传私有已作答试卷">
        <div className={styles.cardHeader}>
          <div className={styles.cardHeading}>
            <div className={styles.cardTitleRow}>
              <span className={styles.accentDot} aria-hidden="true" />
              <h2 className={styles.cardTitle}>二、上传私有已作答试卷（可选）</h2>
              <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                PDF ≤ {GRADING_MAX_PDF_PAGES} 页 / PNG / JPEG · ≤ 15 MiB
              </span>
            </div>
            <p className={styles.cardSubtitle}>
              为「{studentName}」上传一份已作答试卷。未选标准卷时，系统将直接从答卷识别题目。
            </p>
          </div>
        </div>

        <input
          ref={fileInputRef}
          id={fileInputId}
          type="file"
          accept={GRADING_ACCEPT}
          disabled={locked}
          onChange={handleFileChange}
          className={styles.hiddenFileInput}
        />

        {file ? (
          <div
            className={`${styles.selectedFileRow} ${dragActive ? styles.dropzoneActive : ''}`}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
          >
            <div className={styles.selectedFileInfo}>
              <FileText size={20} color="#1e8e63" aria-hidden="true" />
              <div>
                <p className={styles.selectedFileName}>{file.name}</p>
                <p className={styles.selectedFileMeta}>
                  {formatFileSize(file.size)} · {file.type || '已选答卷文件'}（可拖拽新文件直接替换）
                </p>
              </div>
            </div>
            <div className={styles.topBarActions}>
              <button
                type="button"
                className={styles.secondaryBtn}
                disabled={locked}
                onClick={() => fileInputRef.current?.click()}
              >
                更换文件
              </button>
              <button
                type="button"
                className={styles.ghostBtn}
                disabled={locked}
                onClick={handleClearFile}
                aria-label="移除已选答卷文件"
              >
                <X size={14} aria-hidden="true" />
                移除
              </button>
            </div>
          </div>
        ) : (
          <div
            className={`${styles.dropzone} ${dragActive ? styles.dropzoneActive : ''} ${locked ? styles.dropzoneDisabled : ''}`}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
          >
            <span className={styles.dropzoneIcon} aria-hidden="true">
              <UploadCloud size={22} />
            </span>
            <p className={styles.dropzoneTitle}>拖拽私有已作答试卷到此处，或点击下方按钮选择文件</p>
            <p className={styles.dropzoneHint}>
              支持单个 PDF（至多 {GRADING_MAX_PDF_PAGES} 页）或单张 PNG / JPEG 图片，文件大小不超过 15 MiB。
            </p>
            <button
              type="button"
              className={styles.secondaryBtn}
              disabled={locked}
              onClick={() => fileInputRef.current?.click()}
            >
              <UploadCloud size={15} aria-hidden="true" />
              选择答卷文件
            </button>
          </div>
        )}

        {fileError && (
          <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
            <AlertCircle size={17} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <span>{fileError}</span>
            </div>
            <button
              type="button"
              className={styles.ghostBtn}
              disabled={locked}
              onClick={handleClearFile}
            >
              清除错误
            </button>
          </div>
        )}

        {!file && !fileError && paperId && (
          <div className={`${styles.callout} ${styles.calloutBlue}`} role="status">
            <Info size={17} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <span>
                当前已选标准卷且未上传答卷文件：提交后将直接进入待核对草稿，可逐题手动输入学生答案并保存触发规则题自动批改。
              </span>
            </div>
          </div>
        )}
      </section>

      {/* 第三步：视觉模型 / 隐私 / 计费 / 暂存明示与提交 */}
      <section className={styles.card} aria-label="确认说明并开始批改">
        <div className={`${styles.callout} ${styles.calloutAmber}`} role="region" aria-label="识别与隐私说明">
          <AlertTriangle size={18} className={styles.calloutIcon} aria-hidden="true" />
          <div className={styles.calloutBody}>
            <p className={styles.calloutTitle}>点击「识别并批改」前请注意</p>
            <ul className={styles.calloutList}>
              <li>
                上传的答卷页面会发送给系统配置的<strong>视觉模型</strong>进行识别与批改，<strong>可能产生模型计费</strong>（仅选标准卷手填作答不上传图片）。
              </li>
              <li>
                <strong>建议提前遮挡或裁去学生姓名、学号、条码等个人身份信息</strong>后再上传。
              </li>
              <li>
                <strong>系统不保存原件。</strong>浏览器在本次核对期间暂存文件。查看原卷时会发回本系统临时校验和渲染，不重复调用模型。重新打开记录后需重选同一原件。
              </li>
              <li>
                批改结果先保存为<strong>待核对草稿</strong>，确认后才写入成绩。
              </li>
            </ul>
          </div>
        </div>

        {submitError && (
          <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
            <AlertCircle size={18} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <p className={styles.calloutTitle}>提交未能完成</p>
              <span>{submitError}</span>
            </div>
            <button
              type="button"
              className={styles.secondaryBtn}
              disabled={!canSubmit}
              onClick={() => void handleSubmit()}
            >
              <RefreshCw size={14} aria-hidden="true" />
              重试本次提交
            </button>
          </div>
        )}

        <div className={styles.startActions}>
          <span className={styles.mutedText}>
            {fileError
              ? '文件校验未通过，请重新选择有效文件或先清除错误后再提交'
              : file && paperId
                ? '模式：已选标准卷 + 上传答卷（对齐标准卷自动批改）'
                : file
                  ? '模式：仅上传答卷（视觉模型识题并批改）'
                  : paperId
                    ? '模式：仅选标准卷（载入题目后手填作答）'
                    : '请先选择一份共享标准卷，或上传一份私有答卷文件（至少选一项）'}
          </span>

          <div className={styles.startActionButtons}>
            {(file || fileError || paperId || submitError) && (
              <button
                type="button"
                className={styles.ghostBtn}
                disabled={locked}
                onClick={handleResetAll}
              >
                清空重选
              </button>
            )}
            <button
              type="button"
              className={styles.primaryBtn}
              disabled={!canSubmit}
              onClick={() => void handleSubmit()}
            >
              {submitting ? (
                <Loader2 size={15} className={styles.spin} aria-hidden="true" />
              ) : (
                <Sparkles size={15} aria-hidden="true" />
              )}
              {submitLabel}
            </button>
          </div>
        </div>
      </section>

      <MultiPhotoArchiveCard
        studentId={studentId}
        studentName={studentName}
        disabled={locked}
        onCreated={(run, sid) => onStarted(run, sid, null)}
        onBusyChange={onBusyChange}
      />
    </div>
  )
}
