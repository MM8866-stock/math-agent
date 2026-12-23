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

/** 判断服务商连接状态是否代表连通正常。 */
export function isProviderConnectionSuccess(status: string | null | undefined): boolean {
  return status === 'success'
}

/** 服务商连通性测试状态的中文文案与语义色调，避免复用导入任务的「处理失败」。 */
export function toProviderConnectionStatusView(
  status: string | null | undefined,
): StatusView {
  if (!status) return { label: '尚未测试', tone: 'neutral' }
  if (isProviderConnectionSuccess(status)) return { label: '连接正常', tone: 'success' }
  if (status === 'failed') return { label: '连接测试失败', tone: 'danger' }
  return toStatusView(status)
}

/** 把服务商 DTO 转成视图模型；从未测试过的连接状态显示为「尚未测试」。 */
export function toProviderView(dto: ModelProviderDto): ProviderView {
  return {
    id: dto.id,
    name: dto.name,
    keyLabel: dto.has_api_key ? `密钥已配置 · ${dto.key_mask}` : '密钥未配置',
    connectionStatus: toProviderConnectionStatusView(dto.connection_status),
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

const roleTitles: Record<string, string> = {
  question_extract_vision: '视觉识别模型',
  question_review: '一次审核模型',
  question_secondary_review: '二次审核模型',
  english_collocation_grading: '英语固定搭配分级',
  question_solution_generation: '答案与解析生成模型',
  question_embedding: '向量模型',
}

export function toPurposeLabel(purpose: string): string {
  return roleTitles[purpose] ?? purpose
}
