// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/api/client.ts）。

import axios from 'axios'

import { BROWSER_API_BASE_URL } from './runtime'

export const API_BASE_URL = BROWSER_API_BASE_URL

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
