import { api } from './client'

const path = '/imports/zjw-source-gate'

export interface ZjwSourceGateDto {
  paused: boolean
  reason: 'manual' | 'restricted' | null
  retry_after_seconds: number
  revision: string
}

function parseGate(data: ZjwSourceGateDto) {
  if (
    typeof data?.paused !== 'boolean' ||
    (data.paused ? data.reason !== 'manual' && data.reason !== 'restricted' : data.reason !== null) ||
    !Number.isFinite(data.retry_after_seconds) || data.retry_after_seconds < 0 ||
    typeof data.revision !== 'string' || !data.revision
  ) {
    throw new Error('组卷网采集状态格式异常')
  }
  return data
}

export async function getZjwSourceGate() {
  const { data } = await api.get<ZjwSourceGateDto>(path)
  return parseGate(data)
}

export async function updateZjwSourceGate(action: 'pause' | 'resume', revision: string) {
  const { data } = await api.post<ZjwSourceGateDto>(`${path}/${action}`, { revision })
  return parseGate(data)
}
