// 模块职责：私有组卷错误信封、原请求重试分类与安全中文提示。

import { isRecord } from './validation'

export class ComposerProtocolError extends Error {
  constructor(message = '组卷响应格式异常，请重新加载。') {
    super(message)
    this.name = 'ComposerProtocolError'
  }
}

export function composerErrorStatus(error: unknown): number | null {
  if (!isRecord(error) || !isRecord(error.response)) return null
  return typeof error.response.status === 'number' ? error.response.status : null
}

export function composerErrorCode(error: unknown): string | null {
  if (!isRecord(error) || !isRecord(error.response) || !isRecord(error.response.data)) return null
  const data = error.response.data
  // 标准 HTTP 信封是 data.error；兼容已有客户端测试中的旧平铺信封。
  const detail = isRecord(data.error) ? data.error : data
  return typeof detail.code === 'string' ? detail.code : null
}

export function canRetryComposerRequest(error: unknown): boolean {
  if (error instanceof ComposerProtocolError) return false
  const status = composerErrorStatus(error)
  return status === null || status === 429 || status >= 500
    || (status === 409 && composerErrorCode(error) === 'IDEMPOTENCY_CONFLICT')
}

export function composerErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ComposerProtocolError) return error.message
  switch (composerErrorCode(error)) {
    case 'INVALID_TOKEN':
    case 'PERMISSION_DENIED':
    case 'ACCESS_DENIED':
      return '当前身份无效或无权访问，请重新确认登录身份。'
    case 'RESOURCE_NOT_FOUND':
      return '试卷不存在或不属于当前用户。'
    case 'SNAPSHOT_EXPIRED':
      return '组卷预览已过期，请明确重新组卷。'
    case 'VERSION_CONFLICT':
      return '原题或配图已发生变化，不能保存这份预览，请重新组卷。'
    case 'IDEMPOTENCY_CONFLICT':
      return '原请求发生冲突，请重试原请求，不会自动重新抽题。'
    case 'VALIDATION_ERROR':
      return '组卷条件或标题无效，请检查范围、题量与标题。'
  }
  return composerErrorStatus(error) === 422
    ? '组卷条件或标题无效，请检查范围、题量与标题。'
    : fallback
}

export function isComposerAccessError(error: unknown): boolean {
  const status = composerErrorStatus(error)
  return status === 401 || status === 403
}

export function isComposerMissingPreview(error: unknown): boolean {
  return composerErrorStatus(error) === 404 || composerErrorCode(error) === 'SNAPSHOT_EXPIRED'
}
