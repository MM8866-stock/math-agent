// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/settings.ts）。
/**
 * 模块职责：模型服务设置页的视图模型与中文文案映射。
 */

import type { ModelBindingPurposeDto, ModelProviderDto } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


/** 服务商卡片展示字段：名称、密钥状态、连接状态与启用状态。 */
export interface ProviderView {
  id: string
  name: string
  keyLabel: string
  connectionStatus: StatusView
  enabledLabel: string
  version: number
}

/** 把服务商 DTO 转成视图模型；从未测试过的连接状态显示为「尚未测试」。 */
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

/** 某个模型用途的绑定概览：当前生效状态、是否有草稿与版本数。 */
export interface BindingPurposeView {
  purposeLabel: string
  activeStatus: StatusView | null
  hasDraft: boolean
  versionCount: number
}

/** 把用途绑定 DTO 转成概览视图模型。 */
export function toBindingPurposeView(dto: ModelBindingPurposeDto): BindingPurposeView {
  return {
    purposeLabel: toPurposeLabel(dto.purpose),
    activeStatus: dto.active ? toStatusView(dto.active.status) : null,
    hasDraft: dto.draft !== null,
    versionCount: dto.versions.length,
  }
}

/** 绑定状态的展示样式：文案加圆点与徽标的配色类名。 */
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

/** 取绑定状态的展示样式：当前使用的绑定按启用与否区分，未知状态回落到「失败」。 */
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
  'question_review',
  'metadata_analyze',
  'metadata_review',
  'question_enrichment',
  'question_retrieval_embedding',
] as const

const PURPOSE_LABELS: Record<string, string> = {
  question_embedding: '题目向量',
  question_split: '切题模型',
  question_layout: '题目定位模型',
  question_extract_vision: '视觉识别模型',
  question_extract_text: '逐题文本识别模型',
  question_review: '审核模型',
  question_recognize_independent: '独立视觉识别',
  question_recognition_compare: '冲突比较',
  question_recognition_recheck: '一次视觉复核',
  metadata_analyze: '元数据分析模型',
  metadata_review: '元数据复核模型',
  question_enrichment: '题目初加工模型',
  question_retrieval_embedding: '派生检索向量',
}

/** 把模型用途枚举翻成中文标签，未知用途给通用兜底文案。 */
export function toPurposeLabel(purpose: string): string {
  return PURPOSE_LABELS[purpose] || '其他模型用途'
}
