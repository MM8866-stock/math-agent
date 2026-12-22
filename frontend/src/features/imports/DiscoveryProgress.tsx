// 模块职责：前端业务功能模块（frontend/src/features/imports/DiscoveryProgress.tsx）。
/**
 * 模块职责：组卷网自动翻页采集的进度面板，含取消入口与暂停原因说明。
 */

'use client'

import type { ZjwBatchDto } from '@/lib/api'


interface DiscoveryProgressProps {
  batch: ZjwBatchDto
  cancelling: boolean
  disabled?: boolean
  onCancel: () => void
}

/** 渲染采集进度与计数；暂停或失败时显示原因说明。 */
export function DiscoveryProgress({
  batch,
  cancelling,
  disabled = false,
  onCancel,
}: DiscoveryProgressProps) {
  const active = ['pending', 'running'].includes(batch.status)
  return (
    <section aria-label="组卷网自动采集进度" className="rounded-xl border border-blue-200 bg-blue-50 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h2 className="font-semibold text-blue-950">{statusLabel(batch.status)}</h2><p className="mt-1 text-sm text-blue-800">沿“下一页”持续采集，重复试卷直接跳过；可随时取消。</p></div>
        {active ? <button type="button" disabled={cancelling || disabled} onClick={onCancel} className="rounded-lg border border-blue-300 bg-white px-3 py-2 text-sm font-medium text-blue-900 disabled:cursor-not-allowed disabled:opacity-50">{cancelling ? '取消中' : '取消自动采集'}</button> : null}
      </div>
      <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Counter label="已扫描" value={`${batch.scanned_pages} 页`} />
        <Counter label="发现" value={`${batch.discovered} 张`} />
        <Counter label="新增" value={`${batch.new} 张`} />
        <Counter label="跳过" value={`${batch.skipped} 张`} />
        <Counter label="访问受限" value={`${batch.restricted} 张`} />
      </div>
      {batch.reason ? <p role="alert" className="mt-3 text-sm text-red-700">{reasonLabel(batch.reason)}</p> : null}
      {!batch.reason && !active && batch.scanned_pages > 0 && batch.discovered === 0 ? (
        <p role="status" className="mt-3 text-sm text-amber-800">本次列表页没有解析到可导入的试卷链接，请确认链接是试卷列表页而非试卷详情页。</p>
      ) : null}
    </section>
  )
}

function Counter({ label, value }: { label: string; value: string }) {
  return <div className="rounded-lg bg-white/80 p-3"><p className="text-xs text-slate-500">{label}</p><p className="mt-1 font-semibold text-slate-950">{value}</p></div>
}

function statusLabel(status: string) {
  if (status === 'completed') return '自动采集已完成'
  if (status === 'cancelled') return '自动采集已取消'
  if (status === 'paused') return '自动采集已暂停'
  if (status === 'failed') return '自动采集失败'
  return '正在自动翻页采集'
}

const reasonLabels: Record<string, string> = {
  javascript_challenge: '组卷网的 JavaScript 校验未能自动完成，采集已暂停。可稍后重新提交链接，或下载试卷 PDF 后使用“PDF 文件”导入。',
  captcha_required: '组卷网要求输入验证码，采集已暂停。',
  login_required: '组卷网登录状态已失效，请重新登录后重试。',
  access_restricted: '组卷网限制了当前访问，采集已暂停。',
  unexpected_page: '组卷网返回的页面结构与预期不符，采集已暂停，请人工确认来源访问状态。',
  rate_limited: '访问过于频繁，采集已暂停，请稍后重试。',
  page_limit_reached: '已达到本次列表页扫描上限，可重新提交链接继续采集。',
  new_paper_limit_reached: '已达到本次新建试卷上限，可重新提交链接继续采集。',
  repeated_page_fingerprint: '检测到重复列表页，采集已暂停以避免死循环。',
  consecutive_empty_pages: '连续多页没有解析到试卷，采集已暂停。',
  page_url_cycle: '检测到翻页循环，采集已暂停。',
  fetch_failed: '抓取列表页失败，请稍后重试。',
  fetch_timeout: '抓取列表页超时，请稍后重试。',
  unsafe_redirect_or_next_link: '翻页链接指向了不受支持的地址，采集已暂停。',
  no_valid_urls: '没有可采集的合规链接。',
  worker_exception: '采集过程出现异常，请稍后重试。',
  cancel_requested: '自动采集已取消。',
}

// 后端 reason 是枚举码，这里翻成带下一步操作的中文说明。
function reasonLabel(reason: string) {
  return reasonLabels[reason] || `采集已暂停（${reason}）。`
}
