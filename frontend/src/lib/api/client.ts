// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/client.ts）。
/**
 * 模块职责：前端 HTTP 客户端底座，提供 axios 实例、API 基址与查询参数清洗工具。
 */

import axios from 'axios'
import { toast } from 'sonner'

import { BROWSER_API_BASE_URL } from './runtime'
import { getBrowserInstallation } from '@/lib/auth/installation'

/** 浏览器侧统一使用的 API 基址，始终是 Next.js 的同源前缀。 */
export const API_BASE_URL = BROWSER_API_BASE_URL

/** 全局 axios 实例：固定同源基址与 30 秒超时，所有接口模块共用。 */
export const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
})

let authFailureHandler: { currentEpoch: () => number; onUnauthorized: () => void } | null = null

/** 身份失效由 provider 统一处理；只处理同一身份周期发出的业务请求。 */
export function setAuthFailureHandler(handler: typeof authFailureHandler) {
  authFailureHandler = handler
}

const requestEpochs = new WeakMap<object, number>()
function authRequestPath(url: string | undefined, baseURL: string | undefined): string | null {
  try {
    const target = new URL(axios.getUri({ baseURL: baseURL || API_BASE_URL, url }), window.location.origin)
    return target.origin === window.location.origin && (target.pathname === '/api/v1/auth' || target.pathname.startsWith('/api/v1/auth/'))
      ? target.pathname : null
  } catch { return null }
}
api.interceptors.request.use(async (config) => {
  const authPath = authRequestPath(config.url, config.baseURL)
  if (authPath) {
    config.headers.delete('Authorization')
    try {
      config.headers.set('X-Browser-Installation', await getBrowserInstallation())
    } catch (error) {
      // /me can identify a local development user without an installation.
      // The server still requires the browser family for ordinary sessions.
      if (authPath !== '/api/v1/auth/me' || config.method?.toLowerCase() !== 'get') throw error
      config.headers.delete('X-Browser-Installation')
    }
  } else {
    config.headers.delete('X-Browser-Installation')
  }
  if (!['get', 'head', 'options'].includes((config.method || 'get').toLowerCase())) {
    config.headers.set('X-CSRF-Request', '1')
  }
  if (authFailureHandler) requestEpochs.set(config, authFailureHandler.currentEpoch())
  return config
})
api.interceptors.response.use(undefined, (error) => {
  if (axios.isAxiosError(error) && error.response?.status === 401 && error.config &&
      !authRequestPath(error.config.url, error.config.baseURL) &&
      authFailureHandler && requestEpochs.get(error.config) === authFailureHandler.currentEpoch()) {
    authFailureHandler.onUnauthorized()
  } else if (axios.isAxiosError(error) && error.response?.status === 403 &&
             !authRequestPath(error.config?.url, error.config?.baseURL)) {
    toast.error('无权执行此操作')
  }
  return Promise.reject(error)
})

/**
 * 过滤接口查询参数中的空值。
 *
 * 参数:
 * params: 待发送到后端的查询参数对象。
 *
 * 返回:
 * 只保留非空业务值的新对象。
 */
export function definedParams(params?: Record<string, unknown>) {
  // 查询参数只传有业务含义的值，避免空字符串把后端筛选成“匹配空值”。
  return Object.fromEntries(
    Object.entries(params || {}).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  )
}
