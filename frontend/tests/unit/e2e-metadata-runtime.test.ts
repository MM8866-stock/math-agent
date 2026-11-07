// Unit tests mock an already verified grant only when checking how it is used;
// they do not establish supervisor, database, or Redis isolation.
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as control from '../e2e/control'
import {
  E2E_METADATA_FAKE_MODEL_API_KEY,
  E2E_METADATA_SECRET_KEY,
  isMetadataAnalysisE2EEnabled,
  resolveE2EMetadataEnvironment,
  resolveE2EMetadataFakeCases,
  resolveE2EMetadataFakeModelBaseUrl,
  resolveE2EMetadataQueue,
} from '../e2e/runtime'

const grant: control.E2EGrant = {
  protocol: 2, run_id: 'a'.repeat(32), repo: '/isolated/repo', active: true,
  authorized_action: 'frontend-context',
  root: '/isolated/run', storage: '/isolated/run/storage', queue: `metadata-analysis-e2e-${'a'.repeat(32)}`,
  auth_bypass: '0',
  metadata: true, fake_url: 'http://127.0.0.1:18765/v1', fake_port: 18765, fake_cases: 'plain_with_source_tag',
  python: '/isolated/python', node: '/isolated/node',
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
})

describe('元数据 E2E 受控配置', () => {
  it('旧开关解析只识别显式值 1', () => {
    expect(isMetadataAnalysisE2EEnabled({})).toBe(false)
    expect(isMetadataAnalysisE2EEnabled({ E2E_METADATA_ANALYSIS: 'true' })).toBe(false)
    expect(isMetadataAnalysisE2EEnabled({ E2E_METADATA_ANALYSIS: '1' })).toBe(true)
  })

  it('没有 supervisor capability 时所有受控入口拒绝调用', () => {
    vi.stubEnv('E2E_CONTROL_TOKEN', '')
    vi.stubEnv('E2E_FRONTEND_TOKEN', '')
    vi.stubEnv('E2E_BACKEND_TOKEN', '')
    vi.stubEnv('E2E_BACKEND_PURPOSE', '')
    for (const resolve of [resolveE2EMetadataQueue, resolveE2EMetadataFakeModelBaseUrl,
      resolveE2EMetadataFakeCases, resolveE2EMetadataEnvironment]) {
      expect(() => resolve({})).toThrow('E2E_CONTROL: frontend requires only its independent supervisor capability')
    }
  })

  it('只使用已授权队列、假模型地址和占位密钥，不信任调用者配置', () => {
    vi.spyOn(control, 'requireControlledE2E').mockReturnValue(grant)
    const hostile = { E2E_METADATA_QUEUE: 'outside', E2E_METADATA_FAKE_MODEL_BASE_URL: 'https://remote/v1',
      E2E_METADATA_FAKE_CASES: 'attacker', E2E_METADATA_ANALYSIS: '0' }
    expect(resolveE2EMetadataQueue(hostile)).toBe(grant.queue)
    expect(resolveE2EMetadataFakeModelBaseUrl(hostile)).toBe(grant.fake_url)
    expect(resolveE2EMetadataFakeCases(hostile)).toEqual(['plain_with_source_tag'])
    expect(resolveE2EMetadataEnvironment(hostile)).toEqual({
      E2E_METADATA_ANALYSIS: '1', E2E_METADATA_QUEUE: grant.queue,
      E2E_METADATA_FAKE_MODEL_BASE_URL: grant.fake_url,
      E2E_METADATA_FAKE_MODEL_API_KEY, MODEL_SECRET_ENCRYPTION_KEY: E2E_METADATA_SECRET_KEY,
    })
    expect(E2E_METADATA_FAKE_MODEL_API_KEY).not.toMatch(/^sk-/)
  })

  it('仅授权方决定禁用元数据并验证假模型用例名格式', () => {
    const mocked = vi.spyOn(control, 'requireControlledE2E')
    mocked.mockReturnValue({ ...grant, metadata: false })
    expect(resolveE2EMetadataEnvironment({ E2E_METADATA_ANALYSIS: '1' })).toEqual({})
    mocked.mockReturnValue({ ...grant, fake_cases: 'invalid_catalog_id, plain_with_source_tag' })
    expect(resolveE2EMetadataFakeCases({})).toEqual(['invalid_catalog_id', 'plain_with_source_tag'])
    mocked.mockReturnValue({ ...grant, fake_cases: 'bad-name' })
    expect(() => resolveE2EMetadataFakeCases({})).toThrow('E2E_CONTROL: fixed case names are invalid')
  })
})
