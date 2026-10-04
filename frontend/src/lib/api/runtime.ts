/**
 * 模块职责：浏览器侧运行时常量，固定同源 API 前缀。
 */
const API_PREFIX = '/api/v1'

/**
 * 浏览器侧固定使用的同源 API 基址。
 *
 * 说明:
 * 浏览器只经 Next.js 同源 rewrite 访问后端，不允许出现可配置的 8000 端口、
 * Docker 服务名或 NEXT_PUBLIC_* 覆盖路径。
 */
export const BROWSER_API_BASE_URL = API_PREFIX
