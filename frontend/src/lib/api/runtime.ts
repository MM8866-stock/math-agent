const BACKEND_INTERNAL_DEFAULT = 'http://127.0.0.1:8000'

const API_PREFIX = '/api/v1'

/**
 * 浏览器侧固定使用的同源 API 基址。
 *
 * 说明:
 * 浏览器只经 Next.js 同源 rewrite 访问后端，不允许出现可配置的 8000 端口、
 * Docker 服务名或 NEXT_PUBLIC_* 覆盖路径。
 */
export const BROWSER_API_BASE_URL = API_PREFIX

/**
 * 归一化 server-only 的后端内部目标地址。
 *
 * 参数:
 * value: 可选的后端内部地址，通常来自 BACKEND_INTERNAL_URL 构建参数。
 *
 * 返回:
 * 去除尾部斜杠后的后端根地址；空值回退到本机回环默认值。
 */
export function resolveBackendInternalUrl(value?: string): string {
  const trimmed = (value ?? '').trim()
  if (trimmed.length === 0) {
    return BACKEND_INTERNAL_DEFAULT
  }
  return trimmed.replace(/\/+$/, '')
}

/**
 * 构造 Next.js rewrite 的目标地址，保证 /api/v1 前缀只出现一次。
 *
 * 参数:
 * value: 可选的后端内部地址；空值回退到本机回环默认值。
 *
 * 返回:
 * 形如 `http://host:port/api/v1/:path*` 的 rewrite 目标。
 */
export function buildApiRewriteDestination(value?: string): string {
  const backend = resolveBackendInternalUrl(value)
  return `${backend}${API_PREFIX}/:path*`
}
