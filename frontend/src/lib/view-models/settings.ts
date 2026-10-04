// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/settings.ts）。

import type { ModelBindingPurposeDto, ModelProviderDto } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


export interface ProviderView {
  id: string
  name: string
  keyLabel: string
  connectionStatus: StatusView
  enabledLabel: string
  version: number
}

export function toProviderView(dto: ModelProviderDto): ProviderView {
  return {
    id: dto.id,
    name: dto.name,
    keyLabel: dto.has_api_key ? `密钥已配置 · ${dto.key_mask}` : '密钥未配置',
    connectionStatus: dto.connection_status
      ? toStatusView(dto.connection_status)
      : { label: '尚未测试', tone: 'neutral' },
    enabledLabel: dto.enabled ? '已启用' : '已停用',
    version: dto.version,
  }
}

export interface BindingPurposeView {
  purposeLabel: string
  activeStatus: StatusView | null
  hasDraft: boolean
  versionCount: number
}

export function toBindingPurposeView(dto: ModelBindingPurposeDto): BindingPurposeView {
  return {
    purposeLabel: toPurposeLabel(dto.purpose),
    activeStatus: dto.active ? toStatusView(dto.active.status) : null,
    hasDraft: dto.draft !== null,
    versionCount: dto.versions.length,
  }
}

export interface BindingStatusView {
  label: string
  dotClass: string
  badgeClass: string
}

const bindingStatusViews: Record<string, BindingStatusView> = {
  active: { label: '当前使用', dotClass: 'bg-emerald-500', badgeClass: 'bg-emerald-50 text-emerald-800' },
  ready: { label: '已测试', dotClass: 'bg-blue-500', badgeClass: 'bg-blue-50 text-blue-800' },
  draft: { label: '草稿', dotClass: 'bg-slate-400', badgeClass: 'bg-slate-100 text-slate-700' },
  testing: { label: '测试中', dotClass: 'bg-amber-500', badgeClass: 'bg-amber-50 text-amber-800' },
  rebuilding: { label: '重建中', dotClass: 'bg-blue-500', badgeClass: 'bg-blue-50 text-blue-800' },
  switching: { label: '切换中', dotClass: 'bg-blue-500', badgeClass: 'bg-blue-50 text-blue-800' },
  retired: { label: '已停用', dotClass: 'bg-slate-400', badgeClass: 'bg-slate-100 text-slate-700' },
}

const pausedBindingStatusView: BindingStatusView = {
  label: '已停用',
  dotClass: 'bg-amber-500',
  badgeClass: 'bg-amber-50 text-amber-800',
}

const failedBindingStatusView: BindingStatusView = {
  label: '失败',
  dotClass: 'bg-red-500',
  badgeClass: 'bg-red-50 text-red-800',
}

export function toBindingStatusView(
  status: string,
  isCurrent: boolean,
  enabled = true,
): BindingStatusView {
  if (isCurrent) return enabled ? bindingStatusViews.active : pausedBindingStatusView
  return bindingStatusViews[status] || failedBindingStatusView
}

/** 模型用途的展示顺序：设置页的服务商卡片与变更记录都按这个顺序渲染。 */
export const PURPOSE_ORDER = [
  'question_embedding',
  'question_split',
  'question_layout',
  'question_extract_vision',
  'question_extract_text',
  'metadata_analyze',
  'metadata_review',
] as const

const PURPOSE_LABELS: Record<string, string> = {
  question_embedding: '题目向量',
  question_split: '切题模型',
  question_layout: '题目定位模型',
  question_extract_vision: '视觉识别模型',
  question_extract_text: '逐题文本识别模型',
  metadata_analyze: '元数据分析模型',
  metadata_review: '元数据复核模型',
}

export function toPurposeLabel(purpose: string): string {
  return PURPOSE_LABELS[purpose] || '其他模型用途'
}
