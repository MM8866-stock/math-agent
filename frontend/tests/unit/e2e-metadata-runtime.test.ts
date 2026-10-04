// 模块职责：前端自动化测试（frontend/tests/unit/e2e-metadata-runtime.test.ts）。

import os from 'node:os'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  E2E_METADATA_FAKE_MODEL_API_KEY,
  E2E_METADATA_QUEUE,
  E2E_METADATA_SECRET_KEY,
  isMetadataAnalysisE2EEnabled,
  resolveE2EBackendEnvironment,
  resolveE2EMetadataEnvironment,
  resolveE2EMetadataFakeCases,
  resolveE2EMetadataFakeModelBaseUrl,
  resolveE2EMetadataQueue,
} from '../e2e/runtime'


const baseEnvironment = {
  E2E_DATABASE_URL_ASYNC: 'postgresql+asyncpg://e2e:password@127.0.0.1:15432/questionbank_e2e',
  E2E_DATABASE_URL_SYNC: 'postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank_e2e',
  E2E_REDIS_URL: 'redis://127.0.0.1:16379/15',
  E2E_STORAGE_ROOT: path.join(os.tmpdir(), 'math-agent-e2e-playwright-metadata-runtime-test'),
  E2E_METADATA_FAKE_MODEL_BASE_URL: 'http://127.0.0.1:18765/v1',
}

const enabledEnvironment = { ...baseEnvironment, E2E_METADATA_ANALYSIS: '1' }


describe('元数据 E2E 开关', () => {
  it('只在显式 E2E_METADATA_ANALYSIS=1 时启用', () => {
    expect(isMetadataAnalysisE2EEnabled(baseEnvironment)).toBe(false)
    expect(isMetadataAnalysisE2EEnabled({ E2E_METADATA_ANALYSIS: 'true' })).toBe(false)
    expect(isMetadataAnalysisE2EEnabled(enabledEnvironment)).toBe(true)
  })

  it('开关未开启时不改变既有 E2E 环境', () => {
    expect(resolveE2EMetadataEnvironment(baseEnvironment)).toEqual({})

    const result = resolveE2EBackendEnvironment(baseEnvironment)
    expect(result.METADATA_ANALYSIS_ENABLED).toBeUndefined()
    expect(result.MODEL_SECRET_ENCRYPTION_KEY).toBe('')
    expect(result.ENV).toBe('testing')
    expect(result.AUTH_BYPASS_FOR_TEST).toBe('1')
  })

  it('开关开启时补齐专用队列、占位密钥与功能开关', () => {
    const result = resolveE2EBackendEnvironment(enabledEnvironment)

    expect(result).toMatchObject({
      E2E_METADATA_ANALYSIS: '1',
      E2E_METADATA_QUEUE: E2E_METADATA_QUEUE,
      E2E_METADATA_FAKE_MODEL_BASE_URL: 'http://127.0.0.1:18765/v1',
      METADATA_ANALYSIS_ENABLED: 'true',
      MODEL_SECRET_ENCRYPTION_KEY: E2E_METADATA_SECRET_KEY,
      MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: '[]',
    })
    expect(result.MODEL_SECRET_ENCRYPTION_KEY).not.toBe('')
  })

  it('拒绝非本机或带凭证的假模型地址', () => {
    expect(() => resolveE2EMetadataFakeModelBaseUrl({
      E2E_METADATA_FAKE_MODEL_BASE_URL: 'https://api.example.com/v1',
    })).toThrow(/local http/)
    expect(() => resolveE2EMetadataFakeModelBaseUrl({
      E2E_METADATA_FAKE_MODEL_BASE_URL: 'http://user:pass@127.0.0.1:18765/v1',
    })).toThrow(/without credentials/)
    expect(() => resolveE2EMetadataFakeModelBaseUrl({
      E2E_METADATA_FAKE_MODEL_BASE_URL: 'http://127.0.0.1/v1',
    })).toThrow(/local http/)
    expect(resolveE2EMetadataFakeModelBaseUrl({
      E2E_METADATA_FAKE_MODEL_BASE_URL: 'http://127.0.0.1:18765/v1/',
    })).toBe('http://127.0.0.1:18765/v1')
  })

  it('队列名默认专用队列且拒绝非法名', () => {
    expect(resolveE2EMetadataQueue({})).toBe(E2E_METADATA_QUEUE)
    expect(resolveE2EMetadataQueue({ E2E_METADATA_QUEUE: 'metadata-e2e-2' })).toBe('metadata-e2e-2')
    expect(() => resolveE2EMetadataQueue({ E2E_METADATA_QUEUE: 'Metadata E2E' })).toThrow(/queue name/)
  })

  it('假模型用例默认为固定用例并可显式覆盖顺序', () => {
    expect(resolveE2EMetadataFakeCases({})).toEqual(['plain_with_source_tag'])
    expect(resolveE2EMetadataFakeCases({
      E2E_METADATA_FAKE_CASES: 'invalid_catalog_id, plain_with_source_tag',
    })).toEqual(['invalid_catalog_id', 'plain_with_source_tag'])
  })

  it('假模型密钥只使用测试占位值', () => {
    expect(resolveE2EMetadataEnvironment(enabledEnvironment).E2E_METADATA_FAKE_MODEL_API_KEY)
      .toBe(E2E_METADATA_FAKE_MODEL_API_KEY)
    expect(E2E_METADATA_FAKE_MODEL_API_KEY).not.toMatch(/^sk-/)
  })
})
