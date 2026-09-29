// 模块职责：前端自动化测试（frontend/tests/unit/runtime-routing.test.ts）。

import { describe, expect, it } from 'vitest'

import nextConfig from '../../next.config'
import { BROWSER_API_BASE_URL } from '@/lib/api/runtime'
import { buildApiRewriteDestination, resolveBackendInternalUrl } from '@/lib/api/runtime.server'

describe('same-origin runtime routing', () => {
  it('keeps the browser API base relative and same-origin', () => {
    expect(BROWSER_API_BASE_URL).toBe('/api/v1')
  })

  it('defaults the server-only backend target to the loopback host', () => {
    expect(resolveBackendInternalUrl()).toBe('http://127.0.0.1:8000')
    expect(resolveBackendInternalUrl('')).toBe('http://127.0.0.1:8000')
    expect(resolveBackendInternalUrl('   ')).toBe('http://127.0.0.1:8000')
  })

  it('normalizes an explicit backend target without trailing slashes', () => {
    expect(resolveBackendInternalUrl('http://backend:8000')).toBe('http://backend:8000')
    expect(resolveBackendInternalUrl('http://backend:8000/')).toBe('http://backend:8000')
    expect(resolveBackendInternalUrl('http://127.0.0.1:8000///')).toBe('http://127.0.0.1:8000')
  })

  it('builds a rewrite destination that carries the /api/v1 prefix exactly once', () => {
    expect(buildApiRewriteDestination()).toBe('http://127.0.0.1:8000/api/v1/:path*')
    expect(buildApiRewriteDestination('http://backend:8000')).toBe(
      'http://backend:8000/api/v1/:path*',
    )
    expect(buildApiRewriteDestination('http://127.0.0.1:8000/')).toBe(
      'http://127.0.0.1:8000/api/v1/:path*',
    )
  })

  it('exposes a Next.js rewrite from the same-origin prefix to the internal target', async () => {
    expect(typeof nextConfig.rewrites).toBe('function')
    const rewrites = await nextConfig.rewrites!()
    const list = Array.isArray(rewrites) ? rewrites : rewrites.beforeFiles
    expect(list).toContainEqual({
      source: '/api/v1/:path*',
      destination: 'http://127.0.0.1:8000/api/v1/:path*',
    })
  })
})
