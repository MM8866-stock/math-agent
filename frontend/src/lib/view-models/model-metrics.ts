import type { MetricsCallKind, MetricsPurpose, ModelCallAttemptDto } from '@/lib/api/types'

export const metricPurposeLabels: Record<MetricsPurpose, string> = {
  question_embedding: '题目向量', llm_analyzer: '切题大模型', llm_auditor: '审核大模型', mineru_ocr: 'MinerU OCR',
}
export const metricKindLabels: Record<MetricsCallKind, string> = {
  diagnostic: '诊断试算', production: '生产调用', production_split: '正式切题', unknown: '历史类型未知',
}
export const logicalStatusLabels: Record<ModelCallAttemptDto['logical_status'], string> = {
  succeeded: '逻辑调用成功', failed: '逻辑调用失败', cancelled: '已取消', rejected: '准入拒绝', unknown: '结果未知',
}

export function attemptStatusLabel(status: string) {
  return ({ succeeded: '尝试成功', upstream_http_401: '上游鉴权失败', upstream_http_403: '上游拒绝访问',
    upstream_http_429: '上游限流', upstream_http_5xx: '上游服务异常', upstream_timeout: '上游超时',
    upstream_network_error: '上游网络异常', upstream_invalid_response: '上游响应无效', cancelled: '尝试已取消',
    upstream_http_4xx: '上游拒绝请求（4xx）', upstream_tls_error: '证书校验失败', gateway_rejected: '出站安全检查拒绝', unknown: '尝试结果未知',
    tls_error: '证书校验失败', output_truncated: '输出截断' } as Record<string, string>)[status] || '尝试结果异常'
}

export function fallbackLabel(reason: string) {
  return ({ primary_timeout: '主模型超时', primary_temporary: '主模型暂不可用', primary_rate_limited: '主模型限流',
    primary_circuit_open: '主模型熔断', approved_fallback: '备用配置测试' } as Record<string, string>)[reason] || '已授权备用'
}

export function isMetricTaskId(value: string | null): value is string {
  return value !== null && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
}

export const metricNumber = (value: number) => value.toLocaleString('zh-CN')
