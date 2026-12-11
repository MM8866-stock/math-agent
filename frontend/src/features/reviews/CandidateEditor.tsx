// 模块职责：前端业务功能模块（frontend/src/features/reviews/CandidateEditor.tsx）。
/**
 * 模块职责：候选题的编辑与审核操作面板（保存、通过、判重、驳回与下一题）。
 */

'use client'

import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { isAxiosError } from 'axios'

import type { QuestionFigureDto, ReviewContextDto } from '@/lib/api'
import { getCandidateFigure } from '@/lib/api'
import { figureCaption, QuestionContent, QuestionFigures } from '@/components/QuestionContent'
import { ContentProvenance } from '@/components/ContentProvenance'
import { isOptionLabel, optionBindingProblem, type OptionDraft } from '@/lib/question-options'
import { toErrorView } from '@/lib/view-models/errors'

import { manualSourceCandidate, probeImageDecodes, solutionFigureReviewPending } from './sourceReview'
import { reuseEvidence } from './MineruReuseStatus'
import { RecognitionReview } from './RecognitionReview'
import { AiReviewStatus } from './AiReviewStatus'
import { QuestionSourceField } from './QuestionSourceField'

/** 候选题编辑草稿：题型、题干、选项（含标签与空文本纯图选项）、答案、解析、原文备注与配图。 */
export interface CandidateDraft {
  questionType: string
  stem: string
  options: OptionDraft[]
  answer: string
  solution: string
  /** 可选以兼容旧调用；工作台草稿始终读取已保存的原文备注。 */
  notes?: string
  figures: QuestionFigureDto[]
}

interface CandidateEditorProps {
  context: ReviewContextDto
  draft: CandidateDraft
  repaired: boolean
  busy: boolean
  submissionDisabled: boolean
  error: string | null
  onDraftChange: (draft: CandidateDraft) => void
  onSave: () => void
  onApprove: () => void
  onDuplicate: () => void
  onReject: (reason: string) => void
  onNext: () => void
  approveBlockedReason?: string | null
}

const OPTION_LABELS = 'ABCDEFGH'

/** 渲染候选题编辑器与审核按钮；不满足提交条件时给出阻塞原因。 */
export function CandidateEditor({
  context,
  draft,
  repaired,
  busy,
  submissionDisabled,
  error,
  onDraftChange,
  onSave,
  onApprove,
  onDuplicate,
  onReject,
  onNext,
  approveBlockedReason = null,
}: CandidateEditorProps) {
  const manualSource = manualSourceCandidate(context.candidate)
  const pdfManualSource = context.candidate.split_evidence?.source_type === 'pdf_manual'
  const manualRequired = context.candidate.manual_content_required === true || context.candidate.split_evidence?.manual_content_required === true
  const [editing, setEditing] = useState(manualRequired)
  const [expanded, setExpanded] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [reason, setReason] = useState('')
  const disabled = busy || submissionDisabled
  const reasons = hardGateReasons(context.candidate.split_evidence)
  const reuse = reuseEvidence(context.candidate.split_evidence)
  const recognitionFailed = reuse?.status === 'reparse_failed' || reuse?.status === 'needs_recrop'
  const duplicateLabel = pendingDuplicateLabel(context.candidate.status, context.candidate.duplicate_evidence)
  const reviewLabel = manualRequired ? '待人工补录' : manualSource ? '必须人工审核' : context.candidate.recognition_review ? '必须人工审核'
    : context.candidate.hard_gate_failed ? '必须审核'
      : duplicateLabel ?? '建议复核'
  const explainDuplicateReview = duplicateLabel !== null
    && !context.candidate.recognition_review && !context.candidate.hard_gate_failed
    && context.candidate.ai_review?.status === 'passed'
  const answerModified = draft.answer !== (context.candidate.answer_text ?? '')
  const solutionModified = draft.solution !== (context.candidate.solution_text ?? '')

  const optionProblem = optionBindingProblem(draft.options, draft.figures)
  // 实际存在的选项标签是配图关联的唯一合法目标；不按图数量或顺序猜标签。
  const optionLabels = [...new Set(draft.options.map((option) => option.label).filter((label): label is string => label !== null && isOptionLabel(label)))]

  const change = (values: Partial<CandidateDraft>) => onDraftChange({ ...draft, ...values })
  const changeOptionText = (index: number, text: string) => {
    const options = draft.options.map((option, position) => position === index ? { ...option, text } : option)
    change({ options })
  }
  // 改选项标签时同步迁移该选项的配图关联：标签是关联身份，改标签不丢绑定，也不静默换答案。
  const changeOptionLabel = (index: number, label: string | null) => {
    const previous = draft.options[index]?.label ?? null
    if (previous === label) return
    change({
      options: draft.options.map((option, position) => position === index ? { ...option, label } : option),
      figures: previous === null
        ? draft.figures
        : draft.figures.map((figure) => figure.option_label === previous ? { ...figure, option_label: label } : figure),
    })
  }
  // 删除选项时安全解除它的配图关联：被删标签的图回到未关联并保留在题干图里。
  const removeOption = (index: number) => {
    const label = draft.options[index]?.label ?? null
    change({
      options: draft.options.filter((_, position) => position !== index),
      figures: label === null
        ? draft.figures
        : draft.figures.map((figure) => figure.option_label === label ? { ...figure, option_label: null } : figure),
    })
  }
  // 新增选项：结构化草稿取下一个未用标签；旧字符串数组草稿保持无标签（按位置显示）。
  const addOption = () => {
    const used = new Set(optionLabels)
    const label = optionLabels.length ? OPTION_LABELS.split('').find((candidate) => !used.has(candidate)) ?? null : null
    change({ options: [...draft.options, { label, text: '' }] })
  }
  // 选项关联只允许题干图：改角色离开题干时清空关联，避免留下无效标签。
  const changeFigureRole = (index: number, role: QuestionFigureDto['role']) => change({
    figures: draft.figures.map((figure, position) => position === index
      ? (role === 'stem' ? { ...figure, role } : { ...figure, role, option_label: null })
      : figure),
  })
  const changeFigureOption = (index: number, label: string | null) => change({
    figures: draft.figures.map((figure, position) => position === index ? { ...figure, option_label: label } : figure),
  })

  return (
    <section aria-label="候选题编辑" className="min-w-0 rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">题目预览</h2>
          <p className="mt-1 text-xs text-slate-500">{context.candidate.question_no ? `原卷题号 ${context.candidate.question_no}` : '原卷题号未知'}</p>
        </div>
        <span className="rounded-full bg-red-50 px-2 py-1 text-xs text-red-700">{reviewLabel}</span>
      </div>
      {manualSource ? <div role="status" className="mt-3 space-y-1 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">
        <p className="font-medium">{manualRequired ? pdfManualSource ? '裁片已确认，文字与题型待人工补录' : '本题识别未完成，原材料已保留，文字与题型待人工补录' : '人工来源草稿，内容仍须逐题人工审核'}</p>
        <p>请对照右侧真实来源录入；题型未知、空正文或缺图不能当作已识别内容。不自动调用视觉解析、不自动批准，保存内容不等于审核通过。</p>
        <p className="text-xs">保存题干、题型、选项等变更会沿用已有候选保存流程，可能触发向量刷新模型调用；修改会撤销旧批准，仍须来源核验与整卷定稿。</p>
      </div> : null}
      {explainDuplicateReview ? <p className="mt-2 text-xs text-slate-600">图文审核已通过；发现题库相似题，请确认是否重复。</p> : null}

      {context.candidate.recognition_review ? <RecognitionReview key={`${context.candidate.id}:${context.candidate.version}`} candidateId={context.candidate.id} version={context.candidate.version} review={context.candidate.recognition_review} /> : null}
      <AiReviewStatus review={context.candidate.ai_review} solutionFiguresPending={solutionFigureReviewPending(context.candidate)} />
      {recognitionFailed ? (
        <div role="alert" className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          <p className="font-medium">上次识别未完成</p>
          <p className="mt-1">{reuse?.reason?.trim() || '未保存具体失败原因，请对照来源材料核对。'}</p>
          <p className="mt-1">{reuse?.status === 'needs_recrop'
            ? '请先退回裁剪修改，重新确认完整材料；不会自动重试。'
            : '不会自动重试；请对照确认材料人工修改，或在来源区确认“仅重解析本题”。'}</p>
        </div>
      ) : null}
      {repaired ? <p className="mt-3 text-xs text-slate-500">已整理格式，保存后生效。</p> : null}
      {reasons.length ? (
        <div className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          <p className="font-medium">质量提示</p>
          <ul className="mt-1 list-disc pl-5">{reasons.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      ) : null}
      {optionProblem ? (
        <div role="status" className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          <p className="font-medium">选项与配图关联待核对</p>
          <p className="mt-1">{optionProblem}</p>
        </div>
      ) : null}
      {error ? <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p> : null}

      <div className="mt-4 space-y-4">
        <CandidateFigures candidateId={context.candidate.id} value={draft.figures} preview={{ stem: draft.stem, options: draft.options }} optionLabels={optionLabels} disabled={disabled} editing={editing} onRoleChange={changeFigureRole} onOptionLabelChange={changeFigureOption}>
          <div>
            <h3 className="mb-2 flex flex-wrap items-center gap-2 font-medium">答案<ContentProvenance provenance={context.candidate.content_provenance?.answer} modified={answerModified} /></h3>
            <QuestionContent text={draft.answer || '暂无答案'} />
          </div>
          <div>
            <h3 className="mb-2 flex flex-wrap items-center gap-2 font-medium">解析<ContentProvenance provenance={context.candidate.content_provenance?.solution} modified={solutionModified} /></h3>
            <QuestionContent text={draft.solution || '暂无解析'} />
          </div>
        </CandidateFigures>
        {draft.notes?.trim() ? (
          <div className="text-sm">
            <h3 className="mb-2 font-medium">备注</h3>
            <QuestionContent text={draft.notes} />
          </div>
        ) : null}
        <button type="button" aria-expanded={editing} aria-controls="question-editor-fields" onClick={() => setEditing((value) => !value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium">{editing ? '收起编辑' : '编辑题目'}</button>
        <div id="question-editor-fields" hidden={!editing} className="space-y-4">
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          题型
          <select value={draft.questionType} disabled={disabled} onChange={(event) => change({ questionType: event.target.value })} className="rounded-lg border border-slate-300 px-3 py-2 font-normal">
            <option value="choice">选择题</option><option value="fill_blank">填空题</option><option value="subjective">解答题</option><option value="proof">证明题</option><option value="unknown">题型待确认</option>
          </select>
        </label>
        <QuestionSourceField
          label="题干"
          value={draft.stem}
          onChange={(next) => change({ stem: next })}
          disabled={disabled}
          rows={7}
          placeholder="暂无题干"
        />
        <div className="grid gap-2">
          <div className="flex items-center justify-between gap-3">
            <span className="text-sm font-medium text-slate-700">选项</span>
            <button type="button" disabled={disabled || draft.options.length >= OPTION_LABELS.length} onClick={addOption} className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium disabled:opacity-50">添加选项</button>
          </div>
          {draft.options.length ? draft.options.map((option, index) => {
            // 无标签的旧字符串数组形态按位置显示；结构化标签（含非连续）原样使用。
            const displayLabel = option.label ?? OPTION_LABELS[index] ?? String(index + 1)
            const freeLabels = OPTION_LABELS.split('').filter((label) => !optionLabels.includes(label) || label === option.label)
            return (
              <div key={`${displayLabel}-${index}`} className="grid grid-cols-[2rem_minmax(0,1fr)_auto_auto] items-start gap-2 text-sm">
                <span className="pt-2 font-medium text-slate-700">{displayLabel}</span>
                <QuestionSourceField
                  label={`选项 ${displayLabel}`}
                  value={option.text}
                  onChange={(next) => changeOptionText(index, next)}
                  disabled={disabled}
                  rows={2}
                  placeholder="空选项"
                  hideVisibleLabel
                />
                <select aria-label={`选项 ${displayLabel} 标签`} value={option.label ?? ''} disabled={disabled} onChange={(event) => changeOptionLabel(index, event.target.value || null)} className="mt-1 rounded-lg border border-slate-300 px-2 py-1.5 text-xs">
                  <option value="">未设标签</option>
                  {freeLabels.map((label) => <option key={label} value={label}>{label}</option>)}
                </select>
                <button type="button" aria-label={`删除选项 ${displayLabel}`} disabled={disabled} onClick={() => removeOption(index)} className="pt-2 text-xs text-slate-500">删除</button>
              </div>
            )
          }) : <p className="text-sm text-slate-500">这道题没有识别出选项。</p>}
        </div>
        <button type="button" onClick={() => setExpanded((value) => !value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium">{expanded ? '收起答案与解析' : '展开答案与解析'}</button>
        {expanded ? (
          <div className="space-y-4">
            <QuestionSourceField label="答案" value={draft.answer} onChange={(next) => change({ answer: next })} disabled={disabled} rows={2} placeholder="暂无答案" provenance={context.candidate.content_provenance?.answer} modified={answerModified} />
            <QuestionSourceField label="解析" value={draft.solution} onChange={(next) => change({ solution: next })} disabled={disabled} rows={5} placeholder="暂无解析" provenance={context.candidate.content_provenance?.solution} modified={solutionModified} />
          </div>
        ) : null}
        <label className="grid gap-1.5 text-sm font-medium text-slate-700">
          备注
          <textarea aria-label="备注" value={draft.notes ?? ''} disabled={disabled} onChange={(event) => change({ notes: event.target.value })} rows={3} placeholder="仅录入原文【备注】或【标注】，不填写审核理由" className="rounded-lg border border-slate-300 px-3 py-2 font-normal" />
          <span className="text-xs font-normal text-slate-500">与解析独立保存；清空后保存即可移除备注。</span>
        </label>
        </div>
      </div>

      {rejecting ? (
        <div className="mt-5 rounded-lg border border-red-200 bg-red-50 p-3">
          <label className="grid gap-1.5 text-sm font-medium text-red-900">拒绝原因<textarea value={reason} required maxLength={4000} placeholder="请写明需要修正的内容，作为重生成建议" disabled={disabled} onChange={(event) => setReason(event.target.value)} rows={3} className="rounded-lg border border-red-200 bg-white px-3 py-2 font-normal text-slate-900" /></label>
          <p className="mt-2 text-xs text-red-800">拒绝只保存修改建议，不会调用模型。可在本卷的拒绝记录中确认重新生成本题；新结果仍需人工复审。</p>
          <div className="mt-3 flex gap-2">
            <button type="button" disabled={disabled || !reason.trim()} onClick={() => onReject(reason.trim())} className="rounded-lg bg-red-600 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">确认拒绝</button>
            <button type="button" disabled={disabled} onClick={() => setRejecting(false)} className="rounded-lg border border-red-200 bg-white px-3 py-2 text-sm">取消</button>
          </div>
        </div>
      ) : null}

      <div className="mt-6 grid gap-2 sm:grid-cols-2">
        {approveBlockedReason ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-950 sm:col-span-2">{approveBlockedReason}</p> : null}
        <button type="button" disabled={disabled || !draft.stem.trim()} onClick={onSave} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">{busy ? '处理中' : '保存修改'}</button>
        <button type="button" disabled={disabled || !draft.stem.trim() || (manualSource && draft.questionType === 'unknown') || Boolean(approveBlockedReason) || optionProblem !== null} onClick={onApprove} className="rounded-lg bg-slate-950 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">通过并保存</button>
        <button type="button" disabled={disabled} onClick={onDuplicate} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium disabled:opacity-50">关联相似题</button>
        <button type="button" disabled={disabled} onClick={() => setRejecting(true)} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 disabled:opacity-50">拒绝候选</button>
        <button type="button" disabled={busy} onClick={onNext} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium sm:col-span-2">下一题</button>
      </div>
    </section>
  )
}

/** 候选 figures 里的一条：只有带 artifact_id 的条目才有可读取的真实资产。 */
interface CandidateFigureEntry {
  key: string
  artifactId: string | null
  path: string
  role: 'stem' | 'solution' | null
  /** 选项身份 A—H：题干图与实际存在选项标签的显式关联；非法值按未关联处理。 */
  optionLabel: string | null
  index: number
}

const FIGURE_MISSING_ASSET = '这条题图没有 artifact_id，缺少可核对的资产：请在来源 PDF 中查看题图'
const FIGURE_EMPTY_ASSET = '题图资产是空文件，没有可核对的图像。'
const FIGURE_DECODE_PROBLEM = '题图没有解码成图像。'
/** 审核预览栏比题库详情页窄，题图按更小的上限显示，避免一张图占满整屏。 */
const REVIEW_FIGURE_CLASS = 'max-h-56 w-full object-contain'

function candidateFigureEntries(value: unknown): CandidateFigureEntry[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item, index) => {
    if (!item || typeof item !== 'object') return []
    const record = item as Record<string, unknown>
    const artifactId = typeof record.artifact_id === 'string' && record.artifact_id ? record.artifact_id : null
    const path = typeof record.path === 'string' ? record.path : ''
    if (!artifactId && !path) return []
    return [{
      key: `${artifactId || 'no-artifact'}-${index}`,
      artifactId,
      path,
      role: record.role === 'stem' || record.role === 'solution' ? record.role : null,
      optionLabel: isOptionLabel(record.option_label) ? record.option_label : null,
      index,
    }]
  })
}


/** blob 响应的错误体读不到结构化错误码，按状态给可执行说明；本地失败（空文件等）保留自己的原因。 */
function figureProblem(cause: unknown): string {
  if (isAxiosError(cause)) {
    const status = cause.response?.status
    if (status === 403) return '当前账号没有读取这张题图的权限。'
    if (status === 404) return '这张题图的资产不存在或已被删除。'
    return '题图接口没有返回图像，请重试。'
  }
  if (cause instanceof Error && cause.message) return cause.message
  return toErrorView(cause).message
}


/**
 * 候选编辑区的题图：只从认证接口读 blob，不把候选里的 path 当 img src。
 *
 * 参数:
 * candidateId: 当前候选题 id，接口按它限制作用域。
 * value: 候选 DTO 的 figures。
 *
 * 返回:
 * 有 artifact_id → 取回 blob 后交给 QuestionFigures 显示；
 * 加载或解码失败 → 报错，占位说明不算成功；
 * 没有 artifact_id → 保留占位并说明缺少可核对资产。
 */
function CandidateFigures({ candidateId, value, preview, optionLabels, disabled, editing, onRoleChange, onOptionLabelChange, children }: {
  candidateId: string
  value: unknown
  preview: { stem: string; options: OptionDraft[] }
  /** 实际存在的选项标签：配图关联的唯一合法目标。 */
  optionLabels: string[]
  disabled: boolean
  editing: boolean
  onRoleChange: (index: number, role: 'stem' | 'solution' | null) => void
  onOptionLabelChange: (index: number, label: string | null) => void
  children: ReactNode
}) {
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<{ key: string; urls: Record<string, string>; errors: Record<string, string> } | null>(null)
  const artifactIds = useMemo(() => {
    const ids: string[] = []
    for (const entry of candidateFigureEntries(value)) {
      if (entry.artifactId && !ids.includes(entry.artifactId)) ids.push(entry.artifactId)
    }
    return ids
  }, [value])
  const artifactSignature = artifactIds.join(',')
  const expectedKey = `${candidateId}:${attempt}:${artifactSignature}`

  useEffect(() => {
    const controller = new AbortController()
    // 本次加载创建的对象 URL 全在这里释放：切换候选题、artifact 变化、重试、卸载和失败都不留给下一次。
    const urls: string[] = []
    const ids = artifactSignature ? artifactSignature.split(',') : []
    let active = true
    const load = async () => {
      const ready: Record<string, string> = {}
      const errors: Record<string, string> = {}
      await Promise.all(ids.map(async (artifactId) => {
        try {
          const blob = await getCandidateFigure(candidateId, artifactId, controller.signal)
          if (!active || controller.signal.aborted) return
          if (!blob.size) throw new Error(FIGURE_EMPTY_ASSET)
          const url = URL.createObjectURL(blob)
          urls.push(url)
          // HTTP 200 不等于能看：同一份 Blob 要让浏览器解出图像才算可核对。
          if (await probeImageDecodes(url) === 'failed') {
            URL.revokeObjectURL(url)
            const idx = urls.indexOf(url)
            if (idx >= 0) urls.splice(idx, 1)
            errors[artifactId] = FIGURE_DECODE_PROBLEM
            return
          }
          ready[artifactId] = url
        } catch (cause) {
          if (controller.signal.aborted) return
          errors[artifactId] = figureProblem(cause)
        }
      }))
      if (!active) return
      setLoaded({ key: expectedKey, urls: ready, errors })
    }
    void load()
    return () => {
      active = false
      controller.abort()
      urls.forEach((url) => URL.revokeObjectURL(url))
    }
  }, [artifactSignature, candidateId, expectedKey])

  const entries = candidateFigureEntries(value).map((entry, position) => ({ ...entry, caption: figureCaption(entry.path, position) }))
  // 旧结果只在 artifact 集合与重试轮次一致时使用：修改角色或选项归属时复用已解码图像。
  const current = loaded?.key === expectedKey ? loaded : null
  const withArtifact = entries.filter((entry): entry is CandidateFigureEntry & { artifactId: string; caption: string } => entry.artifactId !== null)
  const withoutArtifact = entries.filter((entry) => entry.artifactId === null)
  // 只解析已登记、角色为题干的精确路径；不猜 MinerU 文件名，不请求模型给出的 URL。
  const pieces = preview.stem.split(/(!\[[^\]]*\]\((?:<[^>]+>|[^)]+)\))/g)
  const imageRefs = pieces.map((piece) => /^!\[([^\]]*)\]\((?:<([^>]+)>|([^)]+))\)$/.exec(piece))
  const inlinePaths = new Set(imageRefs.flatMap((match) => match ? [match[2] || match[3]] : []))
  const ready = withArtifact.flatMap((entry) => {
    const url = current?.urls[entry.artifactId]
    return url && !(entry.role === 'stem' && inlinePaths.has(entry.path))
      ? [{ artifact_id: entry.artifactId, path: entry.caption, role: entry.role, option_label: entry.optionLabel }]
      : []
  })
  const failed = withArtifact.flatMap((entry) => {
    const problem = current?.errors[entry.artifactId]
    return problem ? [{ entry, problem }] : []
  })

  return (
    <div className="space-y-3">
      <div aria-label="题干预览" className="min-w-0 rounded-lg bg-slate-50 p-3 text-sm leading-7 text-slate-800">
        {pieces.map((piece, index) => {
          const match = imageRefs[index]
          if (!match) return <QuestionContent key={index} text={piece || (pieces.length === 1 ? '暂无题干' : '')} />
          const imagePath = match[2] || match[3]
          const entry = withArtifact.find((item) => item.path === imagePath && item.role === 'stem')
          if (!entry) return <p key={index} role="alert" className="my-2 rounded border border-amber-200 p-2 text-amber-900">原文图片引用尚未匹配题干资产，请对照原图核对；不会猜测配图归属。</p>
          const url = current?.urls[entry.artifactId]
          if (!url) return <p key={index} className="my-2 text-amber-900">{current ? '配图未加载成功，请查看下方错误并重试。' : '正在加载原文配图…'}</p>
          return <figure key={index} className="my-3 min-w-0">
            {/* eslint-disable-next-line @next/next/no-img-element -- authenticated, decoded blob only; never a model-provided URL. */}
            <img src={url} alt={match[1] || entry.caption} className="max-h-96 w-full object-contain" />
            <figcaption className="text-xs text-slate-500">{entry.caption}</figcaption>
          </figure>
        })}
        {preview.options.length ? <ol aria-label="选项预览" className="mt-3 space-y-2">
          {preview.options.map((option, index) => {
            // 无标签的旧字符串数组形态按位置显示；结构化标签原样展示（含非连续标签）。
            const displayLabel = option.label ?? OPTION_LABELS[index] ?? String(index + 1)
            const bound = option.label === null ? [] : withArtifact.filter((entry) => entry.role === 'stem' && entry.optionLabel === option.label)
            return (
              <li key={`${displayLabel}-${index}`} className="grid grid-cols-[2rem_minmax(0,1fr)] gap-2">
                <span className="font-medium">{displayLabel}</span>
                <div className="min-w-0 space-y-2">
                  {option.text.trim() ? <QuestionContent text={option.text} /> : null}
                  {bound.map((entry) => {
                    const url = current?.urls[entry.artifactId]
                    return url ? (
                      <figure key={entry.key} className="min-w-0">
                        {/* eslint-disable-next-line @next/next/no-img-element -- authenticated, decoded blob only; never a model-provided URL. */}
                        <img src={url} alt={`选项 ${displayLabel} 配图`} className={REVIEW_FIGURE_CLASS} />
                        <figcaption className="text-xs text-slate-500">{`选项 ${displayLabel} 配图`}</figcaption>
                      </figure>
                    ) : (
                      <p key={entry.key} className="text-xs text-amber-900">{current ? '选项配图未加载成功，请查看下方错误并重试。' : '正在加载选项配图…'}</p>
                    )
                  })}
                  {option.label !== null && !bound.length && !option.text.trim() ? (
                    <p className="text-xs text-amber-800">纯图选项尚未关联配图：请先在配图归属里绑定，或补充文字。</p>
                  ) : null}
                </div>
              </li>
            )
          })}
        </ol> : null}
      </div>
      {withArtifact.length && !current ? <p role="status" className="text-sm text-slate-600">正在加载题图资产…</p> : null}
      {ready.length ? <>
        <QuestionFigures value={ready} role="stem" label="题干配图" imageClassName={REVIEW_FIGURE_CLASS} resolveUrl={(figure) => current?.urls[figure.artifactId] ?? ''} />
        <QuestionFigures value={ready} role="unclassified" label="未分类配图" imageClassName={REVIEW_FIGURE_CLASS} resolveUrl={(figure) => current?.urls[figure.artifactId] ?? ''} />
      </> : null}
      {failed.length ? (
        <div role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">
          {failed.map(({ entry, problem }) => (
            <p key={entry.key} className="break-all">题图 {entry.caption} 没有加载成图像：{problem}</p>
          ))}
          <p className="mt-1">占位说明不代表题图已经核对，请重试或按材料处理。</p>
          <button type="button" onClick={() => setAttempt((current) => current + 1)} className="mt-2 rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-medium">重试加载题图</button>
        </div>
      ) : null}
      <fieldset hidden={!editing || !entries.length} className="space-y-2 rounded-lg border border-slate-200 p-3 text-sm">
        <legend className="font-medium">配图归属（答案图也归解析）</legend>
        {entries.map((entry) => (
          <div key={entry.key} className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1 truncate" title={entry.path}>{entry.caption}</span>
            <select aria-label={`${entry.caption} 归属`} value={entry.role ?? ''} disabled={disabled || !entry.artifactId} onChange={(event) => onRoleChange(entry.index, event.target.value === 'stem' || event.target.value === 'solution' ? event.target.value : null)} className="rounded border border-slate-300 p-2">
              <option value="">未分类</option><option value="stem">题干图</option><option value="solution">解析图（含答案图）</option>
            </select>
            {/* 选项关联只提供给题干图；目标只列实际存在的选项标签，不按图数量或顺序猜。 */}
            {entry.role === 'stem' && optionLabels.length ? (
              <select aria-label={`${entry.caption} 选项关联`} value={entry.optionLabel ?? ''} disabled={disabled || !entry.artifactId} onChange={(event) => onOptionLabelChange(entry.index, event.target.value || null)} className="rounded border border-slate-300 p-2">
                <option value="">未关联选项</option>
                {optionLabels.map((label) => <option key={label} value={label}>{`选项 ${label}`}</option>)}
                {entry.optionLabel && !optionLabels.includes(entry.optionLabel) ? <option value={entry.optionLabel}>{`选项 ${entry.optionLabel}（已不存在）`}</option> : null}
              </select>
            ) : null}
          </div>
        ))}
      </fieldset>
      {withoutArtifact.length ? (
        <section aria-label="缺少可核对资产的题图" className="grid gap-3 sm:grid-cols-2">
          {withoutArtifact.map((entry) => (
            <figure key={entry.key} className="overflow-hidden rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="flex min-h-28 items-center justify-center p-2 text-center text-sm text-slate-500">{FIGURE_MISSING_ASSET}</div>
              {entry.path ? <figcaption className="mt-2 break-all text-xs text-slate-500">{entry.caption}</figcaption> : null}
            </figure>
          ))}
        </section>
      ) : null}
      <details>
        <summary className="cursor-pointer text-sm text-slate-600">答案与解析</summary>
        <div className="mt-3 space-y-3 text-sm">
          {children}
          <QuestionFigures value={ready} role="solution" label="解析配图" imageClassName={REVIEW_FIGURE_CLASS} resolveUrl={(figure) => current?.urls[figure.artifactId] ?? ''} />
        </div>
      </details>
    </div>
  )
}

/** 只解释仍待审候选的明确查重证据，不改变批准规则。 */
function pendingDuplicateLabel(status: string, value: unknown): string | null {
  if (status !== 'review_required' || !value || typeof value !== 'object' || Array.isArray(value)) return null
  const evidence = value as Record<string, unknown>
  if (typeof evidence.reason === 'string'
    && ['duplicate', 'duplicate_suggestion', 'structural_conflict', 'known_answer_conflict', 'multiple_structural_targets'].includes(evidence.reason)) {
    return '疑似重复，待确认'
  }
  const automatic = evidence.automatic_review
  const automaticReview = automatic && typeof automatic === 'object' && !Array.isArray(automatic)
    ? automatic as Record<string, unknown>
    : null
  if (evidence.reason === 'similar'
    || (Array.isArray(evidence.similar_matches) && evidence.similar_matches.length > 0)
    || (automaticReview?.status === 'needs_review' && automaticReview.reason === 'duplicate_requires_review')) {
    return '发现相似题，待确认'
  }
  return null
}

function hardGateReasons(value: unknown) {
  if (!value || typeof value !== 'object') return []
  const evidence = value as Record<string, unknown>
  const reasons = evidence.hard_gate_reasons
  const labels: Record<string, string> = {
    missing_figure_reference: '题目中的图片引用缺失',
    missing_options: '选择题选项不完整',
    overlap: '切题区间存在重叠',
    gap: '切题区间可能存在遗漏',
    truncated_stem: '题干可能被截断',
    broken_options: '选项可能不完整',
    mineru_evidence_incomplete: '解析证据不完整',
  }
  const problemLabels: Record<string, string> = {
    answer_expected_missing: '原卷有答案片段，但答案未识别，请对照来源核对。',
    solution_expected_missing: '原卷有解析片段，但解析未识别，请对照来源核对。',
    answer_source_ref_missing: '答案缺少来源片段引用，请对照来源核对。',
    solution_source_ref_missing: '解析缺少来源片段引用，请对照来源核对。',
  }
  const gates = Array.isArray(reasons)
    ? reasons.filter((item): item is string => typeof item === 'string').map((item) => labels[item] || '存在需要人工确认的质量问题')
    : []
  const problems = Array.isArray(evidence.problems)
    ? evidence.problems.filter((item): item is string => typeof item === 'string' && item in problemLabels).map((item) => problemLabels[item])
    : []
  return [...new Set([...gates, ...problems])]
}
