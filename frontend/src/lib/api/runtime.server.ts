// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/runtime.server.ts）。
/**
 * 模块职责：仅在服务端运行的运行时配置，解析后端内部地址与 rewrite 目标。
 */

const BACKEND_INTERNAL_DEFAULT = 'http://127.0.0.1:8000'
const API_PREFIX = '/api/v1'


/** 解析后端内部地址：空值回落到默认 127.0.0.1:8000，并去掉末尾斜杠。 */
export function resolveBackendInternalUrl(value?: string): string {
  const trimmed = (value ?? '').trim()
  return trimmed.length === 0 ? BACKEND_INTERNAL_DEFAULT : trimmed.replace(/\/+$/, '')
}

/** 生成 Next.js rewrite 目标：后端内部地址加 `/api/v1/:path*`。 */
export function buildApiRewriteDestination(value?: string): string {
  return `${resolveBackendInternalUrl(value)}${API_PREFIX}/:path*`
}
