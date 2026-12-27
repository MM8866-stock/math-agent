// 模块职责：学生端上传记录的老师操作：开始或重新批改、发布与撤回、退回学生、删除，以及查看留存照片。

'use client'

import { AlertCircle, CheckCircle2, Clock, Loader2, Play, Plus, RotateCcw, Send, Trash2, Undo2, Upload } from 'lucide-react'
import { useRef, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import {
  appendArchivePages,
  gradeWork,
  publishWork,
  returnWork,
  updateGradingMeta,
  withdrawWork,
  type Completeness,
  type GradingRun,
  type PageRole,
} from '@/lib/api/learningGrading'

import styles from './Grading.module.css'
import { WORK_KIND_LABEL, formatGradingTime, gradingErrorMessage, gradingTitle } from './GradingTypes'
import { SheetPageButton } from './SheetPreview'

type Pending = 'regrade' | 'return' | null

export interface StudentWorkPanelProps {
  studentId: string
  run: GradingRun
  /** 逐题核对有未保存的修改时禁止发布或重新批改，避免发布的结果与界面不一致。 */
  dirty: boolean
  busyGlobal: boolean
  onUpdated: (run: GradingRun, studentId: string) => void
  onRequestDiscard: () => void
  onBusyChange: (busy: boolean) => void
}

const RESULT_STATUSES: ReadonlyArray<GradingRun['status']> = ['ready', 'confirmed']

export function StudentWorkPanel({
  studentId, run, dirty, busyGlobal, onUpdated, onRequestDiscard, onBusyChange,
}: StudentWorkPanelProps) {
  const [busy, setBusy] = useState(false)
  const [pending, setPending] = useState<Pending>(null)
  const [note, setNote] = useState('')
  const [appendRole, setAppendRole] = useState<PageRole>('answer')
  const appendInputRef = useRef<HTMLInputElement>(null)
  const disabled = busy || busyGlobal
  const kind = run.work_kind ? WORK_KIND_LABEL[run.work_kind] : ''
  const canGrade = (run.status === 'submitted' || run.status === 'failed' || run.status === 'ready')
    && run.published_at === null
  const canAppend = !['processing', 'confirmed'].includes(run.status) && run.published_at === null
  const canDiscard = !['processing', 'confirmed'].includes(run.status)

  const roleCounts = (run.page_roles ?? []).reduce<Record<string, number>>((acc, role) => {
    acc[role] = (acc[role] ?? 0) + 1
    return acc
  }, {})
  const roleSummary = run.page_roles && run.page_roles.length > 0
    ? [
        roleCounts.question ? `试题 ${roleCounts.question} 页` : null,
        roleCounts.answer ? `答题卡 ${roleCounts.answer} 页` : null,
        roleCounts.extra ? `补充 ${roleCounts.extra} 页` : null,
      ].filter(Boolean).join(' · ')
    : null

  async function act(action: () => Promise<GradingRun>, success: string) {
    setBusy(true)
    onBusyChange(true)
    try {
      onUpdated(await action(), studentId)
      toast.success(success)
      setPending(null)
      setNote('')
    } catch (error) {
      toast.error(gradingErrorMessage(error, '操作未完成，请刷新记录后重试。'))
    } finally {
      setBusy(false)
      onBusyChange(false)
    }
  }

  const grade = () => act(() => gradeWork(studentId, run.id, run.version), '已加入批改队列')
  const sendBack = () => act(() => returnWork(studentId, run.id, run.version, note.trim()), '已退回给学生')
  const toggleCompleteness = () => {
    const next: Completeness = run.completeness === 'partial_reference' ? 'complete' : 'partial_reference'
    void act(
      () => updateGradingMeta(studentId, run.id, { version: run.version, completeness: next }),
      next === 'partial_reference' ? '已标为局部参考卷（不计入主成长曲线）' : '已标为完整核分卷',
    )
  }
  const toggleDateEstimated = () => {
    const next = !run.date_estimated
    void act(
      () => updateGradingMeta(studentId, run.id, { version: run.version, date_estimated: next }),
      next ? '已标记卷面日期为推定' : '已取消日期推定标记',
    )
  }
  const handleAppendFiles = (files: FileList | null) => {
    if (!files || files.length === 0) return
    const list = Array.from(files)
    if (appendInputRef.current) appendInputRef.current.value = ''
    void act(
      () => appendArchivePages(studentId, run.id, run.version, list, list.map(() => appendRole)),
      `已补传 ${list.length} 页照片并合入本场档案`,
    )
  }

  const actions = (
    <div className={styles.stateActions}>
      {run.page_count > 0 && run.status !== 'uploading' && <SheetPageButton page={1} />}
      {canAppend && (
        <>
          <select
            aria-label="补传照片类型"
            value={appendRole}
            disabled={disabled}
            onChange={(e) => setAppendRole(e.target.value as PageRole)}
            className={styles.input}
            style={{ width: 'auto', padding: '5px 8px', fontSize: 12 }}
          >
            <option value="answer">补传：答题卡页</option>
            <option value="question">补传：试题页</option>
            <option value="extra">补传：补充页</option>
          </select>
          <button
            type="button"
            className={styles.secondaryBtn}
            disabled={disabled}
            onClick={() => appendInputRef.current?.click()}
          >
            <Plus size={14} aria-hidden />补传照片合场
          </button>
          <input
            ref={appendInputRef}
            type="file"
            accept="image/jpeg,image/png,.jpg,.jpeg,.png"
            multiple
            hidden
            onChange={(e) => handleAppendFiles(e.target.files)}
          />
        </>
      )}
      <button
        type="button"
        className={styles.secondaryBtn}
        disabled={disabled}
        onClick={toggleCompleteness}
      >
        {run.completeness === 'partial_reference' ? '设为完整核分卷' : '标为局部参考卷'}
      </button>
      <button
        type="button"
        className={styles.secondaryBtn}
        disabled={disabled}
        onClick={toggleDateEstimated}
      >
        {run.date_estimated ? '取消日期推定' : '标为日期推定'}
      </button>
      {canGrade && (
        <button
          type="button"
          className={run.status === 'ready' ? styles.secondaryBtn : styles.primaryBtn}
          disabled={disabled || dirty}
          onClick={() => (run.status === 'ready' ? setPending('regrade') : void grade())}
        >
          {run.status === 'submitted' ? <Play size={14} aria-hidden /> : <RotateCcw size={14} aria-hidden />}
          {run.status === 'submitted' ? '开始批改' : '重新批改'}
        </button>
      )}
      {RESULT_STATUSES.includes(run.status) && (run.published_at === null ? (
        <button
          type="button"
          className={styles.primaryBtn}
          disabled={disabled || dirty}
          title={dirty ? '请先保存逐题修改' : undefined}
          onClick={() => void act(() => publishWork(studentId, run.id, run.version), '已发布给学生')}
        >
          <Send size={14} aria-hidden />发布给学生
        </button>
      ) : run.status === 'ready' && (
        <button
          type="button"
          className={styles.secondaryBtn}
          disabled={disabled}
          onClick={() => void act(() => withdrawWork(studentId, run.id, run.version), '已撤回，学生端不再显示结果')}
        >
          <Undo2 size={14} aria-hidden />撤回发布
        </button>
      ))}
      {canGrade && (
        <button type="button" className={styles.secondaryBtn} disabled={disabled} onClick={() => setPending('return')}>
          <Upload size={14} aria-hidden />退回学生
        </button>
      )}
      {canDiscard && (
        <button type="button" className={styles.dangerBtn} disabled={disabled} onClick={onRequestDiscard}>
          <Trash2 size={14} aria-hidden />删除
        </button>
      )}
    </div>
  )

  const tags = [
    roleSummary,
    run.completeness === 'partial_reference' ? '局部参考卷（不进主曲线）' : null,
    run.date_estimated ? '日期推定' : null,
  ].filter(Boolean).join(' · ')
  const summary = `${kind} · ${run.work_date} · ${run.page_count} 张照片${tags ? `（${tags}）` : ''} · 提交于 ${formatGradingTime(run.created_at)}`
  const published = run.published_at
    ? `已于 ${formatGradingTime(run.published_at)} 发布给学生，之后的改分学生端会同步看到。`
    : '尚未发布，学生端显示“等待老师批改”。'

  return (
    <>
      {RESULT_STATUSES.includes(run.status) ? (
        <div className={`${styles.callout} ${run.published_at ? styles.calloutBlue : styles.calloutAmber}`}
          role="region" aria-label="学生上传操作">
          {run.published_at
            ? <CheckCircle2 size={16} className={styles.calloutIcon} aria-hidden />
            : <Clock size={16} className={styles.calloutIcon} aria-hidden />}
          <div className={styles.calloutBody}>
            <p className={styles.calloutTitle}>学生上传：{gradingTitle(run)}</p>
            <span>{summary}。{published}</span>
            {actions}
          </div>
        </div>
      ) : (
        <div className={styles.statePanel} role="region" aria-label="学生上传操作" aria-live="polite">
          <span className={`${styles.stateIcon} ${run.status === 'failed' ? styles.stateIconRed : styles.stateIconBlue}`}
            aria-hidden="true">
            {run.status === 'queued' ? <Loader2 size={24} className={styles.spin} />
              : run.status === 'failed' ? <AlertCircle size={24} /> : <Clock size={24} />}
          </span>
          <h2 className={styles.stateTitle}>{gradingTitle(run)}</h2>
          <p className={styles.stateDesc}>{summary}</p>
          <p className={styles.stateDesc}>
            {run.status === 'uploading' && '学生还没有上传完成，24 小时内未提交会自动清除。'}
            {run.status === 'submitted' && '学生已提交，尚未批改。先查看照片是否清晰完整，再开始批改；不清楚可以退回。'}
            {run.status === 'queued' && '已在排队，同一学生的上一份批改完成后自动开始，通常 1 到 3 分钟。'}
            {run.status === 'failed' && (run.error || '批改失败。')}
            {run.status === 'returned' && `已退回学生：${run.return_note}`}
          </p>
          {actions}
        </div>
      )}

      <ConfirmDialog
        open={pending === 'regrade'}
        title="重新批改这份作业？"
        description="会丢弃当前的批改结果和你做过的修改，并再调用一次模型。"
        confirmLabel="重新批改"
        busyLabel="正在提交…"
        busy={busy}
        danger
        onCancel={() => { if (!busy) setPending(null) }}
        onConfirm={grade}
      />
      <ConfirmDialog
        open={pending === 'return'}
        title="退回给学生"
        description="学生端会显示退回原因，学生删除后可以重新上传。当前的批改结果会被丢弃。"
        confirmLabel="退回"
        busyLabel="正在退回…"
        busy={busy}
        confirmDisabled={!note.trim()}
        onCancel={() => { if (!busy) { setPending(null); setNote('') } }}
        onConfirm={sendBack}
      >
        <label className="mt-4 block text-sm font-medium text-slate-700">
          退回原因
          <textarea
            className="mt-2 block w-full rounded-lg border border-slate-300 p-3 text-sm"
            rows={3}
            maxLength={300}
            value={note}
            placeholder="例如：第 2 页拍糊了，请重新拍清楚"
            onChange={event => setNote(event.target.value)}
          />
        </label>
      </ConfirmDialog>
    </>
  )
}
