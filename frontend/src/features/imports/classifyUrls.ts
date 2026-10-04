// 模块职责：前端业务功能模块（frontend/src/features/imports/classifyUrls.ts）。
/**
 * 模块职责：组卷网链接的批量清洗与归类，过滤不安全或不可导入的地址。
 */

/** URL 归类：试卷详情页、试卷列表页、重复项或非法链接。 */
export type ClassifiedUrlKind = 'detail' | 'list' | 'duplicate' | 'invalid'

/** 单条输入的归类结果：原文、规范化地址（非法时为 null）与类型。 */
export interface ClassifiedUrl {
  input: string
  normalized: string | null
  kind: ClassifiedUrlKind
}

/** 一次归类的汇总：逐条结果、可提交地址与各类型计数。 */
export interface UrlClassificationResult {
  items: ClassifiedUrl[]
  acceptedUrls: string[]
  detailCount: number
  listCount: number
  duplicateCount: number
  invalidCount: number
}

const sensitiveKeys = new Set([
  'accesstoken',
  'apikey',
  'auth',
  'authorization',
  'cookie',
  'idtoken',
  'jwt',
  'key',
  'password',
  'refreshtoken',
  'secret',
  'session',
  'signature',
  'token',
])

const blockedPathTokens = ['login', 'captcha', 'verify', 'vip', 'pay', 'order', 'user', 'account']
const detailPattern = /\/\d+p\d+\.html$/i

/** 逐行清洗组卷网链接并按类型归类，同时完成去重与计数。 */
export function classifyUrls(input: string): UrlClassificationResult {
  const seen = new Set<string>()
  const acceptedUrls: string[] = []
  const items = input
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map<ClassifiedUrl>((line) => {
      const normalized = normalizeZjwUrl(line)
      if (!normalized) return { input: line, normalized: null, kind: 'invalid' }
      if (seen.has(normalized)) return { input: line, normalized, kind: 'duplicate' }
      seen.add(normalized)
      const path = new URL(normalized).pathname
      const kind = detailPattern.test(path) ? 'detail' : 'list'
      acceptedUrls.push(normalized)
      return { input: line, normalized, kind }
    })

  return {
    items,
    acceptedUrls,
    detailCount: items.filter((item) => item.kind === 'detail').length,
    listCount: items.filter((item) => item.kind === 'list').length,
    duplicateCount: items.filter((item) => item.kind === 'duplicate').length,
    invalidCount: items.filter((item) => item.kind === 'invalid').length,
  }
}

// 只接受 https 的 zujuan.xkw.com 地址：拒绝凭据、非 443 端口、敏感查询参数与登录/支付类路径。
function normalizeZjwUrl(input: string): string | null {
  try {
    const url = new URL(input)
    const hostname = url.hostname.toLowerCase().replace(/\.$/, '')
    if (url.protocol !== 'https:' || hostname !== 'zujuan.xkw.com') return null
    if (url.username || url.password || !['', '443'].includes(url.port)) return null
    if ([...url.searchParams.keys()].some((key) => sensitiveKeys.has(key.toLowerCase()))) {
      return null
    }
    const path = url.pathname.replace(/\/{2,}/g, '/')
    if (blockedPathTokens.some((token) => path.toLowerCase().includes(token))) return null
    if (!detailPattern.test(path) && !path.toLowerCase().includes('/shijuan/')) return null
    url.protocol = 'https:'
    url.hostname = hostname
    url.hash = ''
    url.pathname = path
    return url.toString()
  } catch {
    return null
  }
}
