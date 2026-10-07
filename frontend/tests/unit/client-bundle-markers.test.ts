// 模块职责：前端自动化测试（frontend/tests/unit/client-bundle-markers.test.ts）。

import { describe, expect, it } from 'vitest'

import { forbiddenMarkers } from '../../scripts/client-bundle-markers.mjs'

describe('client bundle leak markers', () => {
  it('always forbids the default Python backend target', () => {
    expect(forbiddenMarkers({})).toContain('127.0.0.1:8000')
    expect(forbiddenMarkers({ BACKEND_INTERNAL_URL: '   ' })).toContain('127.0.0.1:8000')
  })

  it('forbids the configured target too, so a switch does not leave the guard blind', () => {
    const markers = forbiddenMarkers({ BACKEND_INTERNAL_URL: 'http://127.0.0.1:18001' })
    expect(markers).toContain('127.0.0.1:18001')
    // 旧目标仍然禁止：切换后回滚到 Python 也不该漏查。
    expect(markers).toContain('127.0.0.1:8000')
  })

  it('normalizes a trailing slash before deriving the host', () => {
    expect(forbiddenMarkers({ BACKEND_INTERNAL_URL: 'http://backend:18001///' })).toContain(
      'backend:18001',
    )
  })

  it('fails closed on an unusable value instead of skipping the check', () => {
    expect(() => forbiddenMarkers({ BACKEND_INTERNAL_URL: 'not a url' })).toThrow(/not a valid URL/)
  })

  it('always forbids the server-only routing symbols', () => {
    const markers = forbiddenMarkers({})
    expect(markers).toContain('BACKEND_INTERNAL_URL')
    expect(markers).toContain('resolveBackendInternalUrl')
    expect(markers).toContain('buildApiRewriteDestination')
  })
})
