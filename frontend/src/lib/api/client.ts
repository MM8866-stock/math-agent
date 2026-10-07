// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/client.ts）。
/**
 * 模块职责：前端 HTTP 客户端底座，提供 axios 实例、API 基址与查询参数清洗工具。
 */

import axios from 'axios'

import { BROWSER_API_BASE_URL } from './runtime'

/** 浏览器侧统一使用的 API 基址，始终是 Next.js 的同源前缀。 */
export const API_BASE_URL = BROWSER_API_BASE_URL

/** 全局 axios 实例：固定同源基址与 30 秒超时，所有接口模块共用。 */
export const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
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
