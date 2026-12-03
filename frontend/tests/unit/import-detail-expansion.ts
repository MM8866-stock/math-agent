// 模块职责：导入列表「任务详情」展开契约的共享实现（e2e spec 与聚焦单测都调用它）。
/**
 * 只表达页面上可观察、稳定的契约：
 * - 展开按钮由 `aria-controls="import-detail-<job id>"` 标识，名称随状态在「展开…」
 *   与「收起…」之间切换，所以不能按名称、标题或「第一个按钮」定位；
 * - 详情区域 id 与 `aria-controls` 相同，`aria-label` 固定为「任务详情」；
 * - 详情区域内的 exact「去审核」链接 href 为 `/reviews?paper=<paper id>`。
 *
 * 这个 helper 不 goto、不拦截路由、不调审批 API、不做重试框架；job/paper 只接受
 * 已验证 UUID，因此标题等不可信字符串不会进入选择器；所有失败都是固定文案，不含
 * 原始异常、标题、题目内容或凭据。
 */

export const IMPORT_DETAIL_FAILURE = 'IMPORT_DETAIL: '
export const IMPORT_LIST_REGION_NAME = '导入任务列表'
export const IMPORT_DETAIL_REGION_NAME = '任务详情'
export const IMPORT_DETAIL_REVIEW_LINK_NAME = '去审核'

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

/** 回执 job id 必须先被验证为 UUID，才能拼进 CSS 属性选择器。 */
export function assertVerifiedJobId(jobId: string): void {
  if (!UUID.test(jobId)) throw new Error(`${IMPORT_DETAIL_FAILURE}import job identity was not a verified UUID`)
}

/** 回执 paper id 必须先被验证为 UUID，才能与链接目标比较。 */
export function assertVerifiedPaperId(paperId: string): void {
  if (!UUID.test(paperId)) throw new Error(`${IMPORT_DETAIL_FAILURE}receipt paper identity was not a verified UUID`)
}

/** 与 `aria-controls` / 详情 section id 共用的稳定 id。 */
export function importDetailId(jobId: string): string {
  assertVerifiedJobId(jobId)
  return `import-detail-${jobId}`
}

export function importDetailToggleSelector(jobId: string): string {
  return `button[aria-controls="${importDetailId(jobId)}"]`
}

export function importDetailSectionSelector(jobId: string): string {
  return `section#${importDetailId(jobId)}[aria-label="${IMPORT_DETAIL_REGION_NAME}"]`
}

export type ImportDetailToggleState = {
  /** 在「导入任务列表」区域内匹配到的展开按钮数量；契约要求恰好 1。 */
  count: number
  visible: boolean
  /** `aria-expanded` 原值；契约只接受 'true' 与 'false'。 */
  expanded: string | null
}

/**
 * 页面投影的窄接口。Playwright 实现只读 DOM 属性并在需要时点击一次；
 * 单测实现基于真实 ImportList 渲染出的 DOM。两者都不提供隐藏兜底。
 */
export interface ImportDetailProbe {
  /** 在列表区域内等待该 job 的展开按钮出现，返回数量/可见性/展开值。 */
  toggle(jobId: string): Promise<ImportDetailToggleState>
  clickToggle(jobId: string): Promise<void>
  /** 有界等待直到该 job 的展开按钮为 aria-expanded=true；超时返回 false。 */
  waitExpanded(jobId: string): Promise<boolean>
  /** 该 job 的「任务详情」区域当前是否可见（id 与 aria-controls 一致才算）。 */
  detailVisible(jobId: string): Promise<boolean>
  /** 该区域内的 exact「去审核」链接 href；缺失或不唯一返回 null。 */
  reviewHref(jobId: string): Promise<string | null>
}

export type ImportJobIdentity = { jobId: string; paperId: string }

/** 链接必须是本站 `/reviews?paper=<回执 paper id>`，相对与绝对写法都接受。 */
export function assertReviewHref(href: string, paperId: string, origin: string): void {
  assertVerifiedPaperId(paperId)
  let url: URL
  try {
    url = new URL(href, origin)
  } catch {
    throw new Error(`${IMPORT_DETAIL_FAILURE}review link target was not understood`)
  }
  const papers = url.searchParams.getAll('paper')
  if (url.origin !== new URL(origin).origin || url.pathname !== '/reviews'
      || papers.length !== 1 || papers[0] !== paperId) {
    throw new Error(`${IMPORT_DETAIL_FAILURE}review link did not target the receipt paper`)
  }
}

/** 探针抛出的原始异常（可能含选择器与调用日志）在这里收敛成固定文案。 */
async function step<T>(failure: string, run: () => Promise<T>): Promise<T> {
  try {
    return await run()
  } catch {
    throw new Error(`${IMPORT_DETAIL_FAILURE}${failure}`)
  }
}

/**
 * 让回执 job 的任务详情处于「已展开且可去审核」状态，并验证详情与链接归属：
 * 1. 按钮在列表区域内唯一且可见，缺失或重复都失败；
 * 2. `aria-expanded` 只能是 true/false，其他值失败；
 * 3. 只有 false 时点击一次；已展开时绝不点击（点击会把详情收起）；
 * 4. 最终必须 expanded=true，且该 id 的「任务详情」区域可见；
 * 5. 区域内 exact「去审核」链接必须指向回执 paper。
 */
export async function ensureImportDetailExpanded(
  probe: ImportDetailProbe, job: ImportJobIdentity, origin: string,
): Promise<void> {
  assertVerifiedJobId(job.jobId)
  assertVerifiedPaperId(job.paperId)

  const state = await step('detail toggle could not be read', () => probe.toggle(job.jobId))
  if (state.count !== 1) {
    throw new Error(`${IMPORT_DETAIL_FAILURE}detail toggle was not unique in the import list`)
  }
  if (!state.visible) {
    throw new Error(`${IMPORT_DETAIL_FAILURE}detail toggle was not visible in the import list`)
  }
  if (state.expanded === 'false') {
    await step('detail toggle could not be clicked', () => probe.clickToggle(job.jobId))
  } else if (state.expanded !== 'true') {
    throw new Error(`${IMPORT_DETAIL_FAILURE}detail toggle did not expose a valid expanded state`)
  }

  if (!await step('detail toggle state could not be read', () => probe.waitExpanded(job.jobId))) {
    throw new Error(`${IMPORT_DETAIL_FAILURE}task detail did not stay expanded`)
  }
  if (!await step('task detail region could not be read', () => probe.detailVisible(job.jobId))) {
    throw new Error(`${IMPORT_DETAIL_FAILURE}task detail region did not match the expanded row`)
  }
  const href = await step('review link could not be read', () => probe.reviewHref(job.jobId))
  if (!href) {
    throw new Error(`${IMPORT_DETAIL_FAILURE}review link was not unique in the task detail region`)
  }
  assertReviewHref(href, job.paperId, origin)
}
