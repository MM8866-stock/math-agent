import type {
  ModelBindingPurposeDto,
  ModelDiscoveryDto,
  ModelProviderDto,
} from '@/lib/api/types'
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

export interface ModelDiscoveryView {
  sourceLabel: string
  shouldWarn: boolean
}

export function toModelDiscoveryView(dto: ModelDiscoveryDto): ModelDiscoveryView {
  if (dto.source === 'remote_api') {
    return { sourceLabel: '来源：在线拉取', shouldWarn: false }
  }
  if (dto.source === 'stale_cache') {
    return { sourceLabel: '来源：24 小时内缓存（上游不可用）', shouldWarn: true }
  }
  return { sourceLabel: '来源：静态预设（上游不可用）', shouldWarn: true }
}

export interface BindingPurposeView {
  purposeLabel: string
  activeStatus: StatusView | null
  hasDraft: boolean
  versionCount: number
}

export function toBindingPurposeView(dto: ModelBindingPurposeDto): BindingPurposeView {
  return {
    purposeLabel: dto.purpose === 'question_embedding' ? '题目向量' : '其他模型用途',
    activeStatus: dto.active ? toStatusView(dto.active.status) : null,
    hasDraft: dto.draft !== null,
    versionCount: dto.versions.length,
  }
}
