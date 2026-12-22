// 模块职责：前端自动化测试（frontend/tests/unit/import-stage-failure-message.test.ts）。
/**
 * 模块职责：验收导入任务详情「失败原因」文案——新记录原样展示真实原因；旧记录曾被写成
 * 预算耗尽时，只按已持久化的固定模板投影可确认分类，绝不猜测 HTTP 状态码或回显任意文本。
 */

import { describe, expect, it } from 'vitest'

import type { ImportJobDto } from '@/lib/api/types'
import { stageFailureMessage } from '@/lib/view-models/imports'

type JobOverrides = Partial<ImportJobDto> & { stage_states?: Record<string, Record<string, unknown>> }

function job(over: JobOverrides = {}): ImportJobDto {
  return {
    id: 'import-1',
    batch_id: 'batch-1',
    paper_id: 'paper-1',
    paper_title: '2026年徐汇期末',
    source: 'local_upload',
    status: 'failed',
    stage: 'locating_questions',
    progress: 0.2,
    error_code: null,
    created_at: '2026-10-20T00:00:00Z',
    started_at: '2026-10-20T00:01:00Z',
    finished_at: '2026-10-20T00:02:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: { locating_questions: { status: 'failed', error: { message: '题目定位未完成' } } },
    ...over,
  } as ImportJobDto
}

/** 旧版本定位失败的持久化形态：错误被改写成预算耗尽，真实原因只在 route_history。 */
function legacyBudgetJob(reason?: string, over: JobOverrides = {}): ImportJobDto {
  return job({
    stage_states: {
      locating_questions: {
        status: 'failed',
        error: { code: 'REGION_LAYOUT_BUDGET', message: '定位调用预算已用完，请显式重新处理', retryable: false },
        route_history: reason === undefined
          ? []
          : [{ route: 'mineru_block_labels', status: 'failed', reason }],
      },
    },
    ...over,
  })
}

describe('定位失败原因', () => {
  it('新记录的真实错误说明原样展示', () => {
    const message = '定位服务暂不可用（HTTP 503）；请检查网关服务状态，稍后重试；已停止自动重试，请人工核查后显式重新处理。'
    expect(stageFailureMessage(job({
      error_code: 'REGION_LAYOUT_FAILED',
      stage_states: { locating_questions: { status: 'failed', error: { code: 'REGION_LAYOUT_FAILED', message } } },
    }))).toBe(message)
  })

  it('新记录的 HTTP 429 不显示成预算，也不改写状态码', () => {
    const message = stageFailureMessage(job({
      error_code: 'REGION_LAYOUT_FAILED',
      stage_states: { locating_questions: { status: 'failed', error: { message: '定位服务暂不可用（HTTP 429）；请检查网关限流配置，稍后重试' } } },
    }))
    expect(message).toContain('HTTP 429')
    expect(message).not.toMatch(/预算|尝试次数上限/)
  })

  it('旧预算记录带 HTTPStatusError 模板时说明模型请求失败且不猜状态码', () => {
    const message = stageFailureMessage(legacyBudgetJob('ProviderHttpStatusError: 定位请求未完成'))
    expect(message).toContain('定位模型请求失败')
    expect(message).toContain('旧记录未保存 HTTP 状态码')
    expect(message).not.toMatch(/HTTP \d{3}|预算|尝试次数上限/)
  })

  it('旧预算记录的 timeout 模板给出超时说明', () => {
    const message = stageFailureMessage(legacyBudgetJob('TimeoutError: 定位请求未完成'))
    expect(message).toContain('超时')
    expect(message).not.toMatch(/HTTP \d{3}|预算/)
  })

  it('旧预算记录的连接失败模板给出网络说明', () => {
    const message = stageFailureMessage(legacyBudgetJob('ConnectError: 定位请求未完成'))
    expect(message).toContain('连接')
    expect(message).not.toMatch(/HTTP \d{3}|预算/)
  })

  it('旧预算记录没有安全原因时只给中性定位未完成，不编造具体故障', () => {
    const message = stageFailureMessage(legacyBudgetJob())
    expect(message).toContain('题目定位未完成')
    expect(message).toContain('旧记录未保存可确认的具体原因')
    expect(message).not.toMatch(/HTTP \d{3}|预算|超时|连接失败/)
  })

  it('恶意或任意 route 文本不直接回显，也不当成已知分类', () => {
    const hostile = 'sk-secret https://upstream.invalid/v1?token=abc; HTTP 503 上游正文'
    const message = stageFailureMessage(legacyBudgetJob(hostile))
    expect(message).toContain('题目定位未完成')
    expect(message).not.toContain('sk-secret')
    expect(message).not.toContain('upstream.invalid')
    expect(message).not.toContain('503')
    expect(message).not.toContain('上游正文')
  })

  it('错误对象缺 code 时按任务 error_code 识别旧尝试上限记录', () => {
    const message = stageFailureMessage(job({
      error_code: 'REGION_LAYOUT_BUDGET',
      stage_states: {
        locating_questions: {
          status: 'failed',
          error: { message: '定位已达尝试次数上限，请显式重新处理' },
          route_history: [{ route: 'mineru_block_labels', status: 'failed', reason: 'TimeoutError: 定位请求未完成' }],
        },
      },
    }))
    expect(message).toContain('超时')
    expect(message).not.toMatch(/尝试次数上限|HTTP \d{3}/)
  })

  it('投影展示不改写传入的任务快照', () => {
    const input = legacyBudgetJob('ProviderHttpStatusError: 定位请求未完成')
    const before = JSON.stringify(input)
    stageFailureMessage(input)
    expect(JSON.stringify(input)).toBe(before)
  })

  it('非定位阶段或非失败状态的旧语义不变', () => {
    const mining = job({
      stage: 'mineru',
      error_code: 'MINERU_POLL_BUDGET',
      stage_states: { mineru: { status: 'failed', error: { message: '整卷 MinerU 轮询次数已用尽，未重新上传' } } },
    })
    expect(stageFailureMessage(mining)).toBe('整卷 MinerU 轮询次数已用尽，未重新上传')

    const running = job({
      status: 'running',
      stage_states: { locating_questions: { status: 'running', error: { message: '定位调用预算已用完' } } },
    })
    expect(stageFailureMessage(running)).toBe('定位调用预算已用完')

    expect(stageFailureMessage(job({ stage: null, stage_states: {} }))).toBeNull()
  })

  it('新版非预算提示即使阶段是定位也原样展示', () => {
    const message = '完整块清单压缩后为 30000 字符，超过本任务定位上限 24000 字符；请按完整题目或章节拆成多个文件重新上传，未截断任何块或文本'
    expect(stageFailureMessage(job({
      error_code: 'REGION_LAYOUT_TOO_LARGE',
      stage_states: { locating_questions: { status: 'failed', error: { code: 'REGION_LAYOUT_TOO_LARGE', message } } },
    }))).toBe(message)
  })

  it('独立 AI 审核或独立二审失败停在 embedding 前置点时，展示 ai_review 的具体报错说明', () => {
    const message = '独立二审报错（第 3 题）：独立审核上游返回 HTTP 429（不会自动切换其他模型）。流程已暂停并保留已完成审核进度，请排查或待服务恢复后重试失败阶段。'
    expect(stageFailureMessage(job({
      stage: 'embedding',
      error_code: 'AI_REVIEW_FAILED',
      stage_states: {
        extracting_questions: { status: 'succeeded' },
        ai_review: { status: 'failed', error: { code: 'AI_REVIEW_FAILED', phase: 'secondary_review', message } },
      },
    }))).toBe(message)
  })
})
