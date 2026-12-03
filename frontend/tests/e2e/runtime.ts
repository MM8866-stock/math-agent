// The supervisor, not the host environment, is authoritative for every target.
import { requireControlledE2E } from './control'

export const E2E_DATABASE_NAME = 'questionbank_e2e'
export const E2E_METADATA_ANALYSIS_FLAG = 'E2E_METADATA_ANALYSIS'
export const E2E_METADATA_QUEUE = 'metadata-analysis-e2e'
export const E2E_METADATA_FAKE_MODEL_API_KEY = 'e2e-placeholder-key'
export const E2E_METADATA_SECRET_KEY = 'MNLwmhLx5-s7kItK60wnwDi1PQMyMhX3PPhz4wbI4ZU='
export const E2E_METADATA_DEFAULT_FAKE_CASE = 'plain_with_source_tag'
type Environment = Record<string, string | undefined>

export function isMetadataAnalysisE2EEnabled(environment: Environment): boolean {
  return environment[E2E_METADATA_ANALYSIS_FLAG] === '1'
}

export function resolveE2EMetadataQueue(_environment: Environment): string {
  void _environment // Caller-supplied settings are intentionally ignored.
  return requireControlledE2E().queue
}

export function resolveE2EMetadataFakeModelBaseUrl(_environment: Environment): string {
  void _environment
  return requireControlledE2E().fake_url
}

export function resolveE2EMetadataFakeCases(_environment: Environment): string[] {
  void _environment
  const names = requireControlledE2E().fake_cases.split(',').map(name => name.trim())
  if (!names.length || names.some(name => !/^[a-z][a-z0-9_]*$/.test(name))) {
    throw new Error('E2E_CONTROL: fixed case names are invalid')
  }
  return names
}

export function resolveE2EMetadataEnvironment(_environment: Environment): Record<string, string> {
  void _environment
  const grant = requireControlledE2E()
  return grant.metadata ? {
    E2E_METADATA_ANALYSIS: '1', E2E_METADATA_QUEUE: grant.queue,
    E2E_METADATA_FAKE_MODEL_BASE_URL: grant.fake_url,
    E2E_METADATA_FAKE_MODEL_API_KEY, MODEL_SECRET_ENCRYPTION_KEY: E2E_METADATA_SECRET_KEY,
  } : {}
}

export function resolveE2EBackendEnvironment(_environment: Environment): never {
  void _environment
  // Backend credentials are issued only to Python-owner-spawned purpose children.
  // Frontend/Next/Playwright must never receive or forward those capabilities.
  throw new Error('E2E_CONTROL: frontend backend spawning is closed; Python-owned lifecycle is not wired')
}
