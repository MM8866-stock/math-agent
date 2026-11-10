// 模块职责：导入任务「任务详情」展开契约的聚焦回归（真实 ImportList DOM）。
/**
 * 覆盖 `ensureImportDetailExpanded` 对已自动展开行的处理：已展开不点击、收起时只点
 * 对应 job 一次、同标题不误选，以及缺失/重复 controls、非法 aria-expanded、错误详情
 * 区域、错误 paper 都必须失败。
 *
 * 前四个用例渲染真实 `ImportList`，按钮/详情/链接都由产品组件产生；少数「非法属性」
 * 反例用最小 DOM 夹具，只覆盖 helper 的调用合同，不冒充真实浏览器业务验收。
 */
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it } from 'vitest'

import { ImportList } from '@/features/imports/ImportList'
import type { ImportJobDto } from '@/lib/api/types'

import {
  IMPORT_DETAIL_FAILURE,
  IMPORT_DETAIL_REGION_NAME,
  IMPORT_DETAIL_REVIEW_LINK_NAME,
  IMPORT_LIST_REGION_NAME,
  ensureImportDetailExpanded,
  importDetailSectionSelector,
  importDetailToggleSelector,
  type ImportDetailProbe,
} from './import-detail-expansion'

const ORIGIN = 'http://127.0.0.1:3000'
const JOB_A = '11111111-1111-4111-8111-111111111111'
const PAPER_A = '22222222-2222-4222-8222-222222222222'
const JOB_B = '33333333-3333-4333-8333-333333333333'
const PAPER_B = '44444444-4444-4444-8444-444444444444'
const TITLE = '空间向量及其运算（易）(学生版)'

function job(overrides: Partial<ImportJobDto> = {}): ImportJobDto {
  return {
    id: JOB_A,
    batch_id: 'batch',
    paper_id: PAPER_A,
    paper_title: TITLE,
    source: 'local_upload',
    status: 'succeeded',
    stage: 'routing',
    progress: 1,
    error_code: null,
    created_at: '2026-09-27T12:41:00Z',
    started_at: '2026-09-27T12:41:00Z',
    finished_at: '2026-09-27T12:59:00Z',
    retry_count: 0,
    cancel_requested: false,
    stage_states: { question_review: { status: 'pending', summary: '识别完成，待题目审核' } },
    pipeline_version: 'mineru-region-v1',
    ...overrides,
  }
}

/** 真实 ImportList：展开状态、详情归属与点击都由产品组件自己决定。 */
function Harness({ jobs, initialExpanded, details, clicked }: {
  jobs: ImportJobDto[]
  initialExpanded: string | null
  details: Record<string, ImportJobDto | null>
  clicked: string[]
}) {
  const [expandedId, setExpandedId] = useState<string | null>(initialExpanded)
  const detail = expandedId ? details[expandedId] ?? null : null
  return (
    <ImportList
      jobs={jobs}
      expandedId={expandedId}
      selectedIds={new Set()}
      detail={detail}
      detailLoading={false}
      detailError={null}
      admin={false}
      busyAction={null}
      onToggleExpanded={(jobId) => {
        clicked.push(jobId)
        setExpandedId((current) => (current === jobId ? null : jobId))
      }}
      onToggleSelected={() => {}}
      onToggleAll={() => {}}
      onAction={() => {}}
    />
  )
}

function renderHarness(options: {
  jobs: ImportJobDto[]
  initialExpanded?: string | null
  details?: Record<string, ImportJobDto | null>
}) {
  const clicked: string[] = []
  render(
    <Harness
      jobs={options.jobs}
      initialExpanded={options.initialExpanded ?? null}
      details={options.details ?? {}}
      clicked={clicked}
    />,
  )
  return { clicked, scope: screen.getByRole('region', { name: IMPORT_LIST_REGION_NAME }) }
}

/** jsdom 没有布局：用 hidden/aria-hidden 近似可见性，只服务 helper 合同。 */
function isVisible(element: HTMLElement | null): boolean {
  if (!element) return false
  return !element.hasAttribute('hidden') && element.getAttribute('aria-hidden') !== 'true'
}

/** 把真实 DOM 投影成 helper 需要的窄探针；只读属性，点击走 userEvent。 */
function domProbe(scope: HTMLElement): ImportDetailProbe {
  const toggleElement = (jobId: string) => scope.querySelector<HTMLElement>(importDetailToggleSelector(jobId))
  const detailElement = (jobId: string) => document.querySelector<HTMLElement>(importDetailSectionSelector(jobId))
  return {
    async toggle(jobId) {
      const selector = importDetailToggleSelector(jobId)
      await waitFor(() => {
        if (!scope.querySelector(selector)) throw new Error('pending')
      })
      const matches = Array.from(scope.querySelectorAll<HTMLElement>(selector))
      const first = matches[0]
      return {
        count: matches.length,
        visible: isVisible(first ?? null),
        expanded: first?.getAttribute('aria-expanded') ?? null,
      }
    },
    async clickToggle(jobId) {
      const element = toggleElement(jobId)
      if (!element) throw new Error('missing toggle')
      await userEvent.click(element)
    },
    async waitExpanded(jobId) {
      try {
        await waitFor(() => {
          if (toggleElement(jobId)?.getAttribute('aria-expanded') !== 'true') throw new Error('pending')
        })
        return true
      } catch {
        return false
      }
    },
    async detailVisible(jobId) {
      return isVisible(detailElement(jobId))
    },
    async reviewHref(jobId) {
      const section = detailElement(jobId)
      if (!section) return null
      try {
        return within(section)
          .getByRole('link', { name: IMPORT_DETAIL_REVIEW_LINK_NAME })
          .getAttribute('href')
      } catch {
        return null
      }
    },
  }
}

const hosts: HTMLElement[] = []

/** 最小 DOM 夹具：只用于产品组件无法产生的非法属性/错误归属反例。 */
function mountFixture(html: string): HTMLElement {
  const host = document.createElement('div')
  host.innerHTML = html
  document.body.append(host)
  hosts.push(host)
  const list = host.querySelector<HTMLElement>(`section[aria-label="${IMPORT_LIST_REGION_NAME}"]`)
  if (!list) throw new Error('fixture must contain the import list region')
  return list
}

afterEach(() => {
  for (const host of hosts.splice(0)) host.remove()
})

/** 断言失败文案是固定值，顺带证明没有把选择器/原始异常带进消息。 */
async function fixedError(run: () => Promise<void>): Promise<string> {
  try {
    await run()
  } catch (error) {
    return (error as Error).message
  }
  throw new Error('expected the helper to fail')
}

function expand(probe: ImportDetailProbe, jobId: string, paperId: string): Promise<void> {
  return ensureImportDetailExpanded(probe, { jobId, paperId }, ORIGIN)
}

describe('导入任务详情的展开契约', () => {
  it('已自动展开的行不点击，直接复用已加载的详情与去审核链接', async () => {
    const detail = job()
    const { clicked, scope } = renderHarness({ jobs: [detail], initialExpanded: JOB_A, details: { [JOB_A]: detail } })

    await expand(domProbe(scope), JOB_A, PAPER_A)

    expect(clicked).toEqual([])
    expect(scope.querySelector(importDetailToggleSelector(JOB_A))).toHaveAttribute('aria-expanded', 'true')
    expect(scope.querySelector(importDetailSectionSelector(JOB_A))).toBeVisible()
    expect(screen.getByRole('link', { name: IMPORT_DETAIL_REVIEW_LINK_NAME })).toHaveAttribute(
      'href', `/reviews?paper=${PAPER_A}`)
  })

  it('收起的行只点击该 job 一次，并真正展开到可去审核', async () => {
    const detail = job()
    const { clicked, scope } = renderHarness({ jobs: [detail], details: { [JOB_A]: detail } })

    await expand(domProbe(scope), JOB_A, PAPER_A)

    expect(clicked).toEqual([JOB_A])
    expect(scope.querySelector(importDetailToggleSelector(JOB_A))).toHaveAttribute('aria-expanded', 'true')
    expect(scope.querySelector(importDetailSectionSelector(JOB_A))).toBeVisible()
  })

  it('同标题的另一个 job 不会被误选，按 aria-controls 命中回执 job', async () => {
    const first = job()
    const second = job({ id: JOB_B, paper_id: PAPER_B })
    const { clicked, scope } = renderHarness({
      jobs: [first, second],
      details: { [JOB_A]: first, [JOB_B]: second },
    })
    const probe = domProbe(scope)

    await expand(probe, JOB_B, PAPER_B)
    expect(clicked).toEqual([JOB_B])
    expect(scope.querySelector(importDetailToggleSelector(JOB_B))).toHaveAttribute('aria-expanded', 'true')
    expect(scope.querySelector(importDetailToggleSelector(JOB_A))).toHaveAttribute('aria-expanded', 'false')

    await expand(probe, JOB_A, PAPER_A)
    expect(clicked).toEqual([JOB_B, JOB_A])
    expect(scope.querySelector(importDetailToggleSelector(JOB_A))).toHaveAttribute('aria-expanded', 'true')
  })

  it('旧 exact「展开…」名称假设在已展开行上不成立（真实 DOM 反例）', () => {
    const detail = job()
    renderHarness({ jobs: [detail], initialExpanded: JOB_A, details: { [JOB_A]: detail } })

    expect(screen.queryByRole('button', { name: `展开试卷 ${TITLE} 的任务详情` })).toBeNull()
    const collapsed = screen.getByRole('button', { name: `收起试卷 ${TITLE} 的任务详情` })
    expect(collapsed).toHaveAttribute('aria-controls', `import-detail-${JOB_A}`)
  })

  it('列表里没有回执 job 的展开按钮时失败', async () => {
    const detail = job()
    const { clicked, scope } = renderHarness({ jobs: [detail], initialExpanded: JOB_A, details: { [JOB_A]: detail } })

    expect(await fixedError(() => expand(domProbe(scope), JOB_B, PAPER_B)))
      .toBe(`${IMPORT_DETAIL_FAILURE}detail toggle could not be read`)
    expect(clicked).toEqual([])
  })

  it('同一 aria-controls 出现两个按钮时不当作唯一命中', async () => {
    const scope = mountFixture(`<section aria-label="${IMPORT_LIST_REGION_NAME}">
      <button type="button" aria-controls="import-detail-${JOB_A}" aria-expanded="false">展开试卷 A 的任务详情</button>
      <button type="button" aria-controls="import-detail-${JOB_A}" aria-expanded="false">展开试卷 B 的任务详情</button>
    </section>`)

    expect(await fixedError(() => expand(domProbe(scope), JOB_A, PAPER_A)))
      .toBe(`${IMPORT_DETAIL_FAILURE}detail toggle was not unique in the import list`)
  })

  it('非法的 aria-expanded 既不当作已展开也不点击', async () => {
    for (const attribute of ['aria-expanded="maybe"', 'aria-expanded=""', '']) {
      const scope = mountFixture(`<section aria-label="${IMPORT_LIST_REGION_NAME}">
        <button type="button" aria-controls="import-detail-${JOB_A}" ${attribute}>展开试卷 A 的任务详情</button>
      </section>`)
      expect(await fixedError(() => expand(domProbe(scope), JOB_A, PAPER_A)))
        .toBe(`${IMPORT_DETAIL_FAILURE}detail toggle did not expose a valid expanded state`)
    }
  })

  it('展开状态为 true 但详情区域不是该行时失败', async () => {
    const loading = renderHarness({ jobs: [job()], initialExpanded: JOB_A, details: { [JOB_A]: null } })
    expect(await fixedError(() => expand(domProbe(loading.scope), JOB_A, PAPER_A)))
      .toBe(`${IMPORT_DETAIL_FAILURE}task detail region did not match the expanded row`)

    const wrongId = mountFixture(`<section aria-label="${IMPORT_LIST_REGION_NAME}">
      <button type="button" aria-controls="import-detail-${JOB_A}" aria-expanded="true">收起试卷 A 的任务详情</button>
      <section id="import-detail-${JOB_B}" aria-label="${IMPORT_DETAIL_REGION_NAME}">
        <a href="/reviews?paper=${PAPER_A}">${IMPORT_DETAIL_REVIEW_LINK_NAME}</a>
      </section>
    </section>`)
    expect(await fixedError(() => expand(domProbe(wrongId), JOB_A, PAPER_A)))
      .toBe(`${IMPORT_DETAIL_FAILURE}task detail region did not match the expanded row`)
  })

  it('详情区域没有唯一「去审核」链接时失败', async () => {
    for (const links of [
      '',
      `<a href="/reviews?paper=${PAPER_A}">去审核</a><a href="/reviews?paper=${PAPER_A}">去审核</a>`,
    ]) {
      const scope = mountFixture(`<section aria-label="${IMPORT_LIST_REGION_NAME}">
        <button type="button" aria-controls="import-detail-${JOB_A}" aria-expanded="true">收起试卷 A 的任务详情</button>
        <section id="import-detail-${JOB_A}" aria-label="${IMPORT_DETAIL_REGION_NAME}">${links}</section>
      </section>`)
      expect(await fixedError(() => expand(domProbe(scope), JOB_A, PAPER_A)))
        .toBe(`${IMPORT_DETAIL_FAILURE}review link was not unique in the task detail region`)
    }
  })

  it('「去审核」指向别的试卷或别的路径时失败', async () => {
    const otherPaper = job({ id: JOB_B, paper_id: PAPER_B })
    const detail = job({ paper_id: PAPER_B })
    const mismatched = renderHarness({ jobs: [detail], initialExpanded: JOB_A, details: { [JOB_A]: detail } })
    expect(await fixedError(() => expand(domProbe(mismatched.scope), JOB_A, PAPER_A)))
      .toBe(`${IMPORT_DETAIL_FAILURE}review link did not target the receipt paper`)

    for (const href of [`/imports?paper=${PAPER_A}`, `https://example.test/reviews?paper=${PAPER_A}`,
      `/reviews?paper=${PAPER_A}&paper=${otherPaper.paper_id}`]) {
      const scope = mountFixture(`<section aria-label="${IMPORT_LIST_REGION_NAME}">
        <button type="button" aria-controls="import-detail-${JOB_A}" aria-expanded="true">收起试卷 A 的任务详情</button>
        <section id="import-detail-${JOB_A}" aria-label="${IMPORT_DETAIL_REGION_NAME}">
          <a href="${href}">去审核</a>
        </section>
      </section>`)
      expect(await fixedError(() => expand(domProbe(scope), JOB_A, PAPER_A)))
        .toBe(`${IMPORT_DETAIL_FAILURE}review link did not target the receipt paper`)
    }
  })

  it('未验证的身份不进入选择器，也不触达页面探针', async () => {
    const untouched: ImportDetailProbe = {
      toggle: async () => { throw new Error('probe must not be called') },
      clickToggle: async () => { throw new Error('probe must not be called') },
      waitExpanded: async () => { throw new Error('probe must not be called') },
      detailVisible: async () => { throw new Error('probe must not be called') },
      reviewHref: async () => { throw new Error('probe must not be called') },
    }

    expect(await fixedError(() => expand(untouched, `展开试卷 "${TITLE}" 的任务详情`, PAPER_A)))
      .toBe(`${IMPORT_DETAIL_FAILURE}import job identity was not a verified UUID`)
    expect(await fixedError(() => expand(untouched, JOB_A, TITLE)))
      .toBe(`${IMPORT_DETAIL_FAILURE}receipt paper identity was not a verified UUID`)
    expect(() => importDetailToggleSelector(`import-detail-${JOB_A}"`))
      .toThrow(`${IMPORT_DETAIL_FAILURE}import job identity was not a verified UUID`)
  })
})
