import Image from 'next/image'
import { Activity, ExternalLink, FileText, Image as ImageIcon, Maximize2, RotateCcw, X } from 'lucide-react'
import type { ReactNode } from 'react'
import { useState } from 'react'

import { Skeleton } from '@/components/Skeleton'
import type {
  ZjwPaperRetryFrom,
  ZjwQuestionRetryFrom,
  ZjwSourceQuestionDetail,
} from '@/lib/api'

import { backendAssetUrl } from '../_utils/sourceTrace'

type ZjwSourceTab = 'preview' | 'metadata' | 'evidence' | 'task'

const tabs: Array<{ id: ZjwSourceTab; label: string; icon: typeof ImageIcon }> = [
  { id: 'preview', label: '预览', icon: ImageIcon },
  { id: 'metadata', label: '元数据', icon: FileText },
  { id: 'evidence', label: '切题证据', icon: Activity },
  { id: 'task', label: '任务/重试', icon: RotateCcw },
]

const questionRetryOptions: Array<{ value: ZjwQuestionRetryFrom; label: string }> = [
  { value: 'split_match', label: '重试匹配' },
  { value: 'draft', label: '重建草稿' },
  { value: 'classify', label: '重新分类' },
]

const paperRetryOptions: Array<{ value: ZjwPaperRetryFrom; label: string }> = [
  { value: 'render', label: '重试渲染' },
  { value: 'mineru', label: '重试 MinerU' },
  { value: 'split', label: '重试切题' },
]

function badgeClass(tone: 'blue' | 'amber' | 'red' | 'slate') {
  return ({
    blue: 'border-blue-200 bg-blue-50 text-blue-800',
    amber: 'border-amber-200 bg-amber-50 text-amber-800',
    red: 'border-red-200 bg-red-50 text-red-800',
    slate: 'border-slate-200 bg-slate-50 text-slate-700',
  } as const)[tone]
}

function SourceBadge({ children, tone = 'slate' }: { children: ReactNode; tone?: 'blue' | 'amber' | 'red' | 'slate' }) {
  return (
    <span className={`rounded-full border px-2 py-0.5 text-xs font-medium ${badgeClass(tone)}`}>
      {children}
    </span>
  )
}

function formatList(items?: string[] | null) {
  return items && items.length > 0 ? items.join('、') : '-'
}

function fieldValue(value: unknown) {
  if (value === null || value === undefined || value === '') return '-'
  if (Array.isArray(value)) return value.length > 0 ? value.join('、') : '-'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function EvidenceRow({ label, value }: { label: string; value: unknown }) {
  return (
    <div className="grid grid-cols-[96px_1fr] gap-3 border-b border-slate-100 py-2 text-sm last:border-0">
      <span className="text-slate-500">{label}</span>
      <span className="break-words text-slate-800">{fieldValue(value)}</span>
    </div>
  )
}

/**
 * 渲染组卷网来源题审核抽屉。
 *
 * 参数:
 * source: ZJW 来源题详情。
 * loading: 是否正在加载来源详情。
 * error: 来源详情加载失败消息。
 * retryingKey: 当前正在提交的重试阶段。
 * retryError: 重试失败消息。
 * onRetryQuestion: 题目级重试回调。
 * onRetryPaper: 试卷级重试回调。
 * onClose: 关闭抽屉回调。
 *
 * 返回:
 * 低密度的来源预览、元数据、切题证据和任务/重试标签页。
 */
export function ZjwSourceDrawer({
  source,
  loading,
  error,
  retryingKey,
  retryError,
  onRetryQuestion,
  onRetryPaper,
  onClose,
}: {
  source: ZjwSourceQuestionDetail | null
  loading: boolean
  error: string | null
  retryingKey: string | null
  retryError: string | null
  onRetryQuestion: (retryFrom: ZjwQuestionRetryFrom) => void
  onRetryPaper: (retryFrom: ZjwPaperRetryFrom) => void
  onClose: () => void
}) {
  const [activeTab, setActiveTab] = useState<ZjwSourceTab>('preview')
  const [imageOpen, setImageOpen] = useState(false)
  const previewUrl = backendAssetUrl(source?.preview.preview_png_url)
  const qualityFlags = source?.metadata.quality_flags || []
  const warnings = source?.split_evidence?.warnings || []
  const lowConfidence = (source?.split_evidence?.confidence ?? 1) < 0.8 || (source?.split?.low_confidence_count ?? 0) > 0

  return (
    <aside
      data-testid="zjw-source-drawer"
      className="w-[520px] shrink-0 overflow-auto border-l border-slate-200 bg-white"
    >
      <div className="sticky top-0 z-20 border-b bg-white px-4 py-3">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-sm font-semibold text-slate-800">组卷网来源</p>
              {source?.metadata.question_no && <SourceBadge tone="blue">第 {source.metadata.question_no} 题</SourceBadge>}
              {lowConfidence && <SourceBadge tone="amber">低置信</SourceBadge>}
              {source && !source.metadata.is_current && <SourceBadge tone="amber">非当前版本</SourceBadge>}
              {source?.metadata.error_code && <SourceBadge tone="red">来源异常</SourceBadge>}
            </div>
            <p className="mt-1 max-w-[420px] truncate text-xs text-slate-500" title={source?.paper.title || ''}>
              {source?.paper.title || '加载中'}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-8 w-8 items-center justify-center rounded text-slate-500 hover:bg-slate-100"
            aria-label="关闭组卷网来源"
            title="关闭"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      <div className="space-y-4 p-4">
        {loading && (
          <div className="space-y-3">
            <Skeleton className="h-8 w-44" />
            <Skeleton className="h-52 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        )}

        {!loading && error && (
          <div className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700">
            {error}
          </div>
        )}

        {!loading && !error && source && (
          <>
            <div className="flex flex-wrap gap-2">
              {tabs.map((tab) => {
                const Icon = tab.icon
                const active = activeTab === tab.id
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setActiveTab(tab.id)}
                    className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-sm ring-1 ${
                      active
                        ? 'bg-slate-900 text-white ring-slate-900'
                        : 'bg-white text-slate-700 ring-slate-200 hover:bg-slate-50'
                    }`}
                  >
                    <Icon className="h-4 w-4" />
                    {tab.label}
                  </button>
                )
              })}
            </div>

            {activeTab === 'preview' && (
              <div className="space-y-3">
                <div className="flex flex-wrap gap-2">
                  {source.metadata.question_type_source && <SourceBadge>{source.metadata.question_type_source}</SourceBadge>}
                  {source.metadata.difficulty_hint && <SourceBadge tone="blue">难度 {source.metadata.difficulty_hint}</SourceBadge>}
                  {qualityFlags.map((flag) => (
                    <SourceBadge key={flag} tone="amber">{flag}</SourceBadge>
                  ))}
                  {warnings.map((warning) => (
                    <SourceBadge key={warning} tone="amber">{warning}</SourceBadge>
                  ))}
                </div>

                {previewUrl ? (
                  <div className="overflow-hidden rounded border bg-slate-50">
                    <div className="flex items-center justify-between border-b bg-white px-3 py-2 text-xs text-slate-500">
                      <span>单题预览</span>
                      <button
                        type="button"
                        onClick={() => setImageOpen(true)}
                        className="inline-flex items-center gap-1 rounded px-2 py-1 text-blue-700 hover:bg-blue-50"
                      >
                        <Maximize2 className="h-3.5 w-3.5" />
                        大图
                      </button>
                    </div>
                    <Image
                      src={previewUrl}
                      alt="组卷网来源题预览"
                      width={480}
                      height={320}
                      unoptimized
                      className="max-h-[360px] w-full object-contain"
                    />
                  </div>
                ) : (
                  <div className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                    暂无单题预览图，可查看切题证据或重试预览生成链路。
                  </div>
                )}
              </div>
            )}

            {activeTab === 'metadata' && (
              <div className="rounded border border-slate-200 bg-white p-3">
                <EvidenceRow label="来源 URL" value={source.paper.url} />
                <EvidenceRow label="版本" value={`v${source.metadata.source_version}${source.metadata.is_current ? ' 当前' : ' 历史'}`} />
                <EvidenceRow label="题型" value={source.metadata.question_type_source || source.metadata.question_type_norm} />
                <EvidenceRow label="难度系数" value={source.metadata.difficulty_coefficient} />
                <EvidenceRow label="难度提示" value={source.metadata.difficulty_hint} />
                <EvidenceRow label="知识点" value={formatList(source.metadata.knowledge_points)} />
                <EvidenceRow label="来源状态" value={source.metadata.status} />
                {source.paper.url && (
                  <a
                    href={source.paper.url}
                    target="_blank"
                    rel="noreferrer"
                    className="mt-3 inline-flex items-center gap-1 text-sm text-blue-700 hover:underline"
                  >
                    <ExternalLink className="h-4 w-4" />
                    打开来源页
                  </a>
                )}
              </div>
            )}

            {activeTab === 'evidence' && (
              <div className="rounded border border-slate-200 bg-white p-3">
                <EvidenceRow label="策略" value={source.split_evidence?.strategy || source.split?.split_strategy} />
                <EvidenceRow label="规则版本" value={source.split_evidence?.rule_version || source.split?.rule_version} />
                <EvidenceRow label="置信度" value={source.split_evidence?.confidence} />
                <EvidenceRow label="页码" value={source.split_evidence?.page_range} />
                <EvidenceRow label="OCR 块" value={source.split_evidence?.block_ids} />
                <EvidenceRow label="Markdown" value={source.split_evidence?.markdown_span} />
                <EvidenceRow label="告警" value={warnings} />
              </div>
            )}

            {activeTab === 'task' && (
              <div className="space-y-4">
                <div className="rounded border border-slate-200 bg-white p-3">
                  <EvidenceRow label="任务" value={source.task?.processing_task_id} />
                  <EvidenceRow label="任务状态" value={source.task?.task_status} />
                  <EvidenceRow label="当前阶段" value={source.task?.current_stage} />
                  <EvidenceRow label="试卷状态" value={source.task?.paper_status} />
                  <EvidenceRow label="切题状态" value={source.split?.status} />
                  <EvidenceRow label="匹配数量" value={`${source.split?.question_count_matched ?? '-'} / ${source.split?.question_count_expected ?? '-'}`} />
                  {(source.task?.error_message || source.split?.error_message) && (
                    <div className="mt-3 rounded border border-red-200 bg-red-50 p-2 text-xs text-red-700">
                      {source.task?.error_message || source.split?.error_message}
                    </div>
                  )}
                </div>

                {retryError && (
                  <div className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700">
                    {retryError}
                  </div>
                )}

                <div className="rounded border border-slate-200 bg-slate-50 p-3">
                  <p className="text-sm font-medium text-slate-700">题目级重试</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {questionRetryOptions.map((item) => (
                      <button
                        key={item.value}
                        type="button"
                        onClick={() => onRetryQuestion(item.value)}
                        disabled={!!retryingKey}
                        className="inline-flex items-center gap-1 rounded bg-white px-3 py-1.5 text-sm text-slate-700 ring-1 ring-slate-200 hover:bg-slate-100 disabled:opacity-50"
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                        {retryingKey === `question:${item.value}` ? '提交中...' : item.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="rounded border border-slate-200 bg-slate-50 p-3">
                  <p className="text-sm font-medium text-slate-700">试卷级重试</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {paperRetryOptions.map((item) => (
                      <button
                        key={item.value}
                        type="button"
                        onClick={() => onRetryPaper(item.value)}
                        disabled={!!retryingKey}
                        className="inline-flex items-center gap-1 rounded bg-white px-3 py-1.5 text-sm text-slate-700 ring-1 ring-slate-200 hover:bg-slate-100 disabled:opacity-50"
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                        {retryingKey === `paper:${item.value}` ? '提交中...' : item.label}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {imageOpen && previewUrl && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-6">
          <button
            type="button"
            onClick={() => setImageOpen(false)}
            className="absolute right-4 top-4 inline-flex h-9 w-9 items-center justify-center rounded bg-white text-slate-700 hover:bg-slate-100"
            aria-label="关闭大图预览"
            title="关闭"
          >
            <X className="h-5 w-5" />
          </button>
          <Image
            src={previewUrl}
            alt="组卷网来源题大图预览"
            width={1200}
            height={900}
            unoptimized
            className="max-h-full max-w-full object-contain"
          />
        </div>
      )}
    </aside>
  )
}
