// 模块职责：前端自动化测试（frontend/tests/unit/view-models.test.ts）。

import { describe, expect, it, vi } from 'vitest'

import { batchItemRetryError, toErrorView } from '@/lib/view-models/errors'
import { toPaperView } from '@/lib/view-models/papers'
import { toQuestionView } from '@/lib/view-models/questions'
import { isProviderConnectionSuccess, toProviderConnectionStatusView } from '@/lib/view-models/settings'
import { toStatusView } from '@/lib/view-models/status'


describe('Chinese view model mappings', () => {
  it.each([
    ['active', '已入库'],
    ['provisional', '建议复核'],
    ['review_required', '必须审核'],
    ['duplicate', '已判定重复'],
    ['cancelled', '已取消'],
    ['succeeded', '已完成'],
    ['success', '成功'],
  ])('maps %s to Chinese UI text', (status, label) => {
    expect(toStatusView(status).label).toBe(label)
  })

  it('maps unknown statuses to a neutral observable fallback', () => {
    const warning = vi.spyOn(console, 'warn').mockImplementation(() => undefined)

    expect(toStatusView('future_status')).toEqual({ label: '状态未知', tone: 'neutral' })
    expect(warning).toHaveBeenCalledWith('Unknown UI status:', 'future_status')
  })

  it('never exposes source_order as a user label', () => {
    const view = toQuestionView({
      id: '3f0c2257-7c50-4c46-b42e-05e8cb54544e',
      question_number: 10231,
      question_type: 'choice',
      stem_text: '已知集合 A，求集合 A 的补集。',
      quality_status: 'active',
      subject: 'math',
      stage: 'high_school',
      grade: 'grade_10',
      difficulty_score: null,
      difficulty_label: null,
      paper_count: 2,
      version: 1,
      created_at: '2026-07-12T00:00:00Z',
      updated_at: '2026-07-12T00:00:00Z',
    })

    expect(JSON.stringify(view)).not.toContain('source_order')
    expect(view.title).toBe('题目详情')
    expect(view.numberLabel).toBe('题目编号 10231')
  })

  it('shows only available paper source fields', () => {
    const view = toPaperView({
      id: 'paper-1',
      paper_title: '徐汇期末数学卷',
      source_provider: 'zjw',
      subject: 'math',
      stage: null,
      grade: null,
      semester: null,
      exam_year: 2026,
      region: '徐汇',
      exam_type: '期末',
      source_citation: '2026年徐汇期末',
      question_count: 20,
      current_result_job_id: null,
      version: 1,
      created_at: '2026-07-12T00:00:00Z',
      updated_at: '2026-07-12T00:00:00Z',
    })

    expect(view.sourceLabel).toBe('2026年 · 徐汇 · 期末')
  })

  it('maps API codes to actionable Chinese errors without exposing the code', () => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code: 'VERSION_CONFLICT',
            message: 'Question version conflict',
            request_id: 'request-1',
          },
        },
      },
    })

    expect(view.message).toBe('数据已被其他操作更新，请刷新后重试。')
    expect(JSON.stringify(view)).not.toContain('VERSION_CONFLICT')
  })

  it('explains that imports require an active embedding model', () => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code: 'MODEL_NOT_CONFIGURED',
            message: 'Active question embedding binding is required',
          },
        },
      },
    })

    expect(view.message).toBe('尚未配置题目向量模型，请先在模型设置中完成配置。')
    expect(view.conflict).toBe(false)
  })

  it('explains that a quarantined embedding namespace is temporarily unavailable', () => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code: 'EMBEDDING_NAMESPACE_QUARANTINED',
            message: 'Embedding namespace is quarantined',
          },
        },
      },
    })

    expect(view.message).toBe(
      '当前题目向量正在修复，检索和新导入暂不可用，请稍后重试。',
    )
  })
})

const rpcErrors = [
  ['RPC_UNAVAILABLE', 503, '处理服务暂时不可用，尚未确认操作结果。'],
  ['RPC_TIMEOUT', 504, '等待处理服务响应超时，尚未确认操作结果。'],
  ['RPC_CANCELLED', 503, '与处理服务的请求连接已取消，尚未确认操作结果。'],
  ['RPC_PROTOCOL_ERROR', 502, '处理服务响应异常，尚未确认操作结果。'],
] as const

describe.each(rpcErrors)('%s display (%i)', (code, status, message) => {
  it.each(['request-1', null, undefined])('safe display with request_id=%s', (request_id) => {
    const raw = 'http://127.0.0.1:18002 upstream-raw-body fake-secret'
    const view = toErrorView({ response: { status, data: { error: {
      code, message: raw, details: { upstream: raw },
      ...(request_id === undefined ? {} : { request_id }),
    } } } })
    expect(view.message).toBe(message)
    expect(view.requestId).toBe(request_id || undefined)
    expect(view.details).toBeUndefined()
    expect(JSON.stringify(view)).not.toMatch(/127\.0\.0\.1|upstream-raw-body|fake-secret|操作失败，请稍后重试/)
    expect(view).toMatchObject({ conflict: false, forbidden: false, validation: false, fields: {} })
  })
})

// 真实故障 envelope 回验：正文原样取自 S1-05 隔离 IT 写出的 rpc-faults/it-evidence.json
// （java-test -Ppostgres-it,rpc-it -Dit.test=PythonCapabilitiesIT,RpcAuthIT verify）。
const observedFaultEnvelopes = [
  ['RPC_UNAVAILABLE', 503, '处理服务暂时不可用，尚未确认操作结果。', 'req-unavailable'],
  ['RPC_TIMEOUT', 504, '等待处理服务响应超时，尚未确认操作结果。', 'req-pause'],
  ['RPC_CANCELLED', 503, '与处理服务的请求连接已取消，尚未确认操作结果。', 'req-cancel'],
  ['RPC_PROTOCOL_ERROR', 502, '处理服务响应异常，尚未确认操作结果。', 'req-detail'],
] as const

describe.each(observedFaultEnvelopes)('observed %s envelope (%i)', (code, status, message, request_id) => {
  it('shows the fixed Chinese text and keeps the ingress request id', () => {
    const data = JSON.parse(JSON.stringify({ error: { code, message, request_id } }))
    const view = toErrorView({ response: { status, data } })
    expect(view.message).toBe(message)
    expect(view.requestId).toBe(request_id)
    expect(view).toMatchObject({ conflict: false, forbidden: false, validation: false, fields: {} })
    expect(view.message).not.toBe('操作失败，请稍后重试。')
    expect(JSON.stringify(view)).not.toMatch(/127\.0\.0\.1|18004|Traceback|grpc|upstream/)
  })
})

describe('observed business envelopes', () => {
  it('keeps the real 403 and 404 semantics instead of a gateway message', () => {
    const forbidden = toErrorView({
      response: { status: 403, data: { error: {
        code: 'PERMISSION_DENIED', message: '无权访问该导入任务的未发布材料', request_id: 'req-forbidden',
      } } },
    })
    expect(forbidden).toMatchObject({
      message: '当前账号没有执行此操作的权限。', requestId: 'req-forbidden', forbidden: true,
    })
    const missing = toErrorView({
      response: { status: 404, data: { error: {
        code: 'RESOURCE_NOT_FOUND', message: 'Import job not found', request_id: 'req-missing',
      } } },
    })
    expect(missing.message).toBe('请求的数据不存在或已被删除。')
    expect(missing.requestId).toBe('req-missing')
    expect(missing.message).not.toBe('操作失败，请稍后重试。')
  })

  it('maps provider connection statuses without reusing import failure copy', () => {
    expect(toProviderConnectionStatusView('success')).toEqual({ label: '连接正常', tone: 'success' })
    expect(toProviderConnectionStatusView('failed')).toEqual({ label: '连接测试失败', tone: 'danger' })
    expect(toProviderConnectionStatusView(null)).toEqual({ label: '尚未测试', tone: 'neutral' })
    expect(isProviderConnectionSuccess('success')).toBe(true)
    expect(isProviderConnectionSuccess('succeeded')).toBe(false)
    expect(isProviderConnectionSuccess('failed')).toBe(false)
  })

  it('distinguishes duplicate names, disabled configs, in-use bindings, and non-embedding model errors', () => {
    const duplicate = toErrorView({
      response: { data: { error: { code: 'RESOURCE_ALREADY_EXISTS', message: 'Model provider name already exists' } } },
    })
    expect(duplicate.conflict).toBe(false)
    expect(duplicate.message).toBe('该名称或配置已存在，请更换后重试。')

    const disabled = toErrorView({
      response: { data: { error: { code: 'CONFIG_DISABLED', message: 'Model provider is disabled' } } },
    })
    expect(disabled.message).toBe('所选配置或服务商已停用，请先启用后再操作。')

    const inUse = toErrorView({
      response: {
        data: {
          error: {
            code: 'RESOURCE_IN_USE',
            message: 'Model provider still has model bindings',
            details: {
              reason: 'provider_has_bindings',
              affected_purposes: ['question_extract_vision', 'question_review'],
            },
          },
        },
      },
    })
    expect(inUse.conflict).toBe(false)
    expect(inUse.message).toBe('该服务商仍关联用途配置（视觉识别模型、一次审核模型），请先删除对应绑定后再删除服务商。')

    const reprocessInUse = toErrorView({
      response: {
        status: 409,
        data: {
          error: {
            code: 'RESOURCE_IN_USE',
            message: 'A reprocess of this import is still running',
            details: { reason: 'import_reprocess_running' },
          },
        },
      },
    })
    expect(reprocessInUse.message).toBe('该导入仍有进行中的重处理任务，请待其完成后再删除或等待系统自动清理。')

    const providerDisabledModel = toErrorView({
      response: { data: { error: { code: 'MODEL_NOT_CONFIGURED', message: '模型服务商已停用' } } },
    })
    expect(providerDisabledModel.message).toBe('绑定的模型服务商已停用，请先启用服务商或切换其他可用配置。')

    const genericUnconfigured = toErrorView({
      response: { data: { error: { code: 'MODEL_NOT_CONFIGURED', message: 'Current model provider revision is unavailable' } } },
    })
    expect(genericUnconfigured.message).toBe('所选模型配置不可用或尚未配置，请先在模型服务中检查配置。')
  })

  it('translates candidate approval blocker messages into actionable Chinese hints', () => {
    const formula = toErrorView({
      response: {
        status: 400,
        data: {
          error: {
            code: 'VALIDATION_ERROR',
            message: 'Candidate content is not ready for approval: content_asset_formula_unconfirmed',
          },
        },
      },
    })
    expect(formula.validation).toBe(true)
    expect(formula.message).toBe('暂不能通过审核。公式图尚未确认，请对照原图核对正文中的公式。')
    expect(formula.message).not.toContain('content_asset_formula_unconfirmed')

    const multiple = toErrorView({
      response: {
        status: 400,
        data: {
          error: {
            code: 'VALIDATION_ERROR',
            message: 'Candidate content is not ready for approval: missing_stem, figure_asset_missing, missing_stem',
          },
        },
      },
    })
    expect(multiple.message).toBe('暂不能通过审核。缺少题干，请对照原图补全题干。缺少原题配图，请对照原图补全配图。')

    const unknown = toErrorView({
      response: {
        status: 400,
        data: {
          error: {
            code: 'VALIDATION_ERROR',
            message: 'Candidate content is not ready for approval: some_future_blocker_code',
          },
        },
      },
    })
    expect(unknown.message).toBe('暂不能通过审核。有未识别的阻塞项，请刷新审核页后核对题目状态。')
    expect(unknown.message).not.toContain('some_future_blocker_code')

    const withFields = toErrorView({
      response: {
        status: 400,
        data: {
          error: {
            code: 'VALIDATION_ERROR',
            message: 'Candidate content is not ready for approval: missing_stem',
            details: [{ loc: ['body', 'stem_text'], msg: 'Field required' }],
          },
        },
      },
    })
    expect(withFields.fields).toEqual({ stem_text: '为必填项。' })
    expect(withFields.message).not.toContain('暂不能通过审核')

    const genericValidation = toErrorView({
      response: {
        status: 400,
        data: {
          error: {
            code: 'VALIDATION_ERROR',
            message: 'Choice questions require options',
          },
        },
      },
    })
    expect(genericValidation.message).toBe('提交的内容不符合要求，请按提示修正后重试。')
  })

  it('translates TASK_NOT_RETRYABLE and batchItemRetryError conflicts cleanly', () => {
    const manifestError = toErrorView({
      response: {
        status: 422,
        data: {
          error: {
            code: 'TASK_NOT_RETRYABLE',
            message: 'Use the batch item retry endpoint for manifest jobs',
          },
        },
      },
    })
    expect(manifestError.message).toBe('批量清单任务请前往对应批量导入清单，从失败条目发起重试。')

    const aiRecoveryError = toErrorView({
      response: {
        status: 422,
        data: {
          error: {
            code: 'TASK_NOT_RETRYABLE',
            message: 'AI review recovery must resume on the original job',
          },
        },
      },
    })
    expect(aiRecoveryError.message).toBe('该审核恢复任务需在原任务上继续处理。')

    const fallbackError = toErrorView({
      response: {
        status: 422,
        data: {
          error: {
            code: 'TASK_NOT_RETRYABLE',
            message: 'Some future unretryable reason',
          },
        },
      },
    })
    expect(fallbackError.message).toBe('当前任务不支持直接重试，请刷新列表后核对状态。')

    for (const message of [
      '原任务关联已变化，请刷新后重试',
      '失败记录已变化，请刷新后重新核对',
      '批次尚未开始处理，不能重试条目',
    ]) {
      expect(batchItemRetryError({
        response: { status: 409, data: { error: { code: 'IDEMPOTENCY_CONFLICT', message } } },
      })).toBe(message)
    }
  })
})
