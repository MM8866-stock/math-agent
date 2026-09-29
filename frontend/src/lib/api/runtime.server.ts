// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/runtime.server.ts）。

const BACKEND_INTERNAL_DEFAULT = 'http://127.0.0.1:8000'
const API_PREFIX = '/api/v1'


export function resolveBackendInternalUrl(value?: string): string {
  const trimmed = (value ?? '').trim()
  return trimmed.length === 0 ? BACKEND_INTERNAL_DEFAULT : trimmed.replace(/\/+$/, '')
}

export function buildApiRewriteDestination(value?: string): string {
  return `${resolveBackendInternalUrl(value)}${API_PREFIX}/:path*`
}
