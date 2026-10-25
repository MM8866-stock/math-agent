// 模块职责：前端自动化测试（frontend/tests/unit/binding-failure-errors.test.ts）。

import { describe, expect, it } from 'vitest'

import {
  connectionFailureText,
  toErrorView,
  versionFromFailureDetails,
} from '@/lib/view-models/errors'

function bindingFailure(details: unknown, message = 'Model provider connection test failed') {
  return { response: { data: { error: { code: 'BINDING_FAILED', message, details } } } }
}

describe('connection failure reasons', () => {
  it.each([
    ['timeout', '请求超时，请确认服务可达或稍后重试。'],
    ['connection_error', '无法连接到服务，请检查网络、域名和端口。'],
    ['tls_error', 'TLS 握手失败，请检查 HTTPS 证书和接口地址。'],
    ['http_401', 'API Key 被拒绝（HTTP 401），请编辑服务并替换密钥。'],
    ['http_403', '服务拒绝访问（HTTP 403），请确认密钥权限、可用区域或接口白名单。'],
    ['http_404', '接口地址不存在（HTTP 404），请确认地址、路径与模型名。'],
    ['http_429', '请求过于频繁（HTTP 429），请稍后重试或降低调用频率。'],
    ['http_5xx', '服务返回服务器错误（HTTP 5xx），请稍后重试或联系服务提供方。'],
    ['http_503', '服务返回服务器错误（HTTP 503），请稍后重试或联系服务提供方。'],
    ['invalid_chat_response', '没有返回可用文本，请确认模型支持当前接口格式。'],
  ])('maps %s to actionable Chinese text', (reason, text) => {
    expect(connectionFailureText(reason)).toBe(text)
    expect(toErrorView(bindingFailure({ status: 'failed', failure_reason: reason })).message).toBe(text)
  })

  it('matches only whitelisted reasons and numeric status codes', () => {
    expect(connectionFailureText('http_20')).toBeNull()
    expect(connectionFailureText('http_4040')).toBeNull()
    expect(connectionFailureText(404)).toBeNull()
    expect(connectionFailureText('')).toBeNull()
    expect(connectionFailureText('upstream_body_sk-secret')).toBeNull()
  })

  it('never echoes the backend message or details in the visible text', () => {
    const view = toErrorView(bindingFailure(
      { status: 'failed', config_version: 4, failure_reason: 'upstream_body_sk-secret' },
      'upstream refused sk-secret-value',
    ))

    expect(view.message).toBe('模型连接测试失败，请检查服务地址和配置。')
    expect(view.message).not.toContain('sk-secret')
    expect(view.message).not.toContain('upstream_body')
  })

  it('keeps the generic message when a binding failure carries no details', () => {
    const view = toErrorView({
      response: { data: { error: { code: 'BINDING_FAILED', message: 'Model binding test failed' } } },
    })

    expect(view.message).toBe('模型连接测试失败，请检查服务地址和配置。')
  })
})

describe('retrieval unavailable errors', () => {
  it.each([
    [
      'QUESTION_RETRIEVAL_MODEL_UNAVAILABLE',
      '尚未启用可用的独立检索向量模型，请到模型服务中心的“题目初加工”中配置；不会回退为关键词检索。',
    ],
    [
      'QUESTION_RETRIEVAL_INDEX_UNAVAILABLE',
      '当前独立检索空间没有可用索引，请显式分析题目后重试；不会回退为关键词检索。',
    ],
    [
      'QUESTION_RETRIEVAL_QUERY_FAILED',
      '独立语义查询暂不可用，请检查检索模型连接后重试；不会回退为关键词检索。',
    ],
  ])('maps %s to safe actionable Chinese without echoing upstream text', (code, text) => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code,
            message: 'upstream 502 sk-live-secret http://internal-llm.invalid:9999',
            details: { secret: 'sk-live-secret' },
          },
        },
      },
    })

    expect(view.message).toBe(text)
    expect(view.message).not.toContain('sk-live-secret')
    expect(view.message).not.toContain('internal-llm')
    expect(view.message).not.toContain('upstream 502')
    expect(view.validation).toBe(false)
    expect(view.fields).toEqual({})
  })
})

describe('failure version adoption', () => {
  it('reads only a positive integer version from provider test details', () => {
    expect(versionFromFailureDetails({ version: 7 })).toBe(7)
    expect(versionFromFailureDetails({ status: 'failed', version: 1 })).toBe(1)
  })

  it('ignores versions that are not written by the provider test', () => {
    expect(versionFromFailureDetails({ config_version: 3 })).toBeNull()
    expect(versionFromFailureDetails({ current_version: 9 })).toBeNull()
    expect(versionFromFailureDetails({ version: 0 })).toBeNull()
    expect(versionFromFailureDetails({ version: -1 })).toBeNull()
    expect(versionFromFailureDetails({ version: '7' })).toBeNull()
    expect(versionFromFailureDetails(null)).toBeNull()
    expect(versionFromFailureDetails('version')).toBeNull()
  })
})
