import type { ZjwSessionDto } from '@/lib/api'

const HEALTH = { disabled: '未开启', unknown: '暂无执行数据', healthy: '正常', overdue: '已逾期', error: '执行异常' }
const ACTION = { check: '检测', renew: '续登', login: '登录' }
const SOURCE = { manual: '手动操作', scheduled: '定时任务', import: '导入前检查', login: '登录流程', renew: '续登流程', startup: '启动任务', wake: '唤醒任务', update: '凭证更新' }
const OUTCOME = {
  valid: '有效', expired: '已失效', pending: '待检测', restricted: '访问受限',
  failed: '失败', cancelled: '已取消', timeout: '超时', skipped: '已跳过',
}

function timestamp(value?: string | null) {
  if (!value || !Number.isFinite(Date.parse(value))) return '—'
  return <time dateTime={value}>{new Date(value).toLocaleString('zh-CN', { hour12: false })}</time>
}

function remaining(session: ZjwSessionDto, now: number) {
  if (session.status === 'expired') return '登录态已失效'
  const ms = Date.parse(session.auth_expires_at ?? '') - now
  if (!Number.isFinite(ms)) return '到期时间未知'
  if (ms <= 0) return '已到预计到期时间'
  if (session.status !== 'valid') return '有效性待确认'
  const minutes = Math.floor(ms / 60_000)
  if (minutes === 0) return '剩余不足 1 分钟'
  const hours = Math.floor(minutes / 60)
  return `剩余 ${hours ? `${hours} 小时 ` : ''}${minutes % 60} 分钟`
}

export function ZjwSessionMaintenance({ session, now }: { session: ZjwSessionDto; now: number }) {
  const maintenance = session.maintenance
  const health = maintenance?.health ?? (session.auto_check_enabled ? 'unknown' : 'disabled')
  const history = maintenance?.history ?? []
  const renewal = history.find((record) => record.action === 'renew')
  const renewalResult = renewal?.outcome === 'valid' ? '续登成功' : renewal && `续登：${OUTCOME[renewal.outcome]}`
  return (
    <>
      <dl className="grid gap-3 rounded-lg border border-slate-200 p-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <dt className="text-slate-600">预计到期</dt>
          <dd className="mt-1 font-medium text-slate-900">{timestamp(session.auth_expires_at)}</dd>
          <dd className="text-xs text-slate-600">{remaining(session, now)}</dd>
        </div>
        <div>
          <dt className="text-slate-600">后台执行</dt>
          <dd className={`mt-1 font-medium ${health === 'overdue' || health === 'error' ? 'text-amber-800' : 'text-slate-900'}`}>
            {HEALTH[health]}
          </dd>
          <dd className="text-xs text-slate-600">上次执行：{timestamp(maintenance?.last_background_at)}</dd>
          {health === 'healthy' ? (
            <dd className="text-xs text-slate-600">含按策略跳过的任务，在线检测结果请查看维护记录。</dd>
          ) : null}
        </div>
        <div>
          <dt className="text-slate-600">下次计划执行</dt>
          <dd className="mt-1 font-medium text-slate-900">{health === 'disabled' ? '—' : timestamp(maintenance?.next_scheduled_at)}</dd>
        </div>
        <div>
          <dt className="text-slate-600">上次续登结果</dt>
          <dd className="mt-1 font-medium text-slate-900">{renewalResult ?? '暂无记录'}</dd>
          {renewal?.reason ? <dd className="text-xs text-slate-600">{renewal.reason}</dd> : null}
        </div>
      </dl>
      {health === 'overdue' ? (
        <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">后台巡检已逾期，请检查本机后台服务。可点击「立即检测」确认登录态。</p>
      ) : null}
      <details className="text-sm text-slate-700">
        <summary className="cursor-pointer font-medium">维护记录（{history.length}）</summary>
        {history.length ? (
          <ol className="mt-2 max-h-64 divide-y divide-slate-100 overflow-auto">
            {history.map((record, index) => (
              <li key={`${record.at}-${index}`} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-2">
                <span className="text-xs text-slate-500">{timestamp(record.at)}</span>
                <span>来源：{SOURCE[record.source]} · {ACTION[record.action]}：{OUTCOME[record.outcome]}</span>
                {record.reason ? <span className="text-slate-600">{record.reason}</span> : null}
              </li>
            ))}
          </ol>
        ) : <p className="mt-2 text-slate-500">暂无维护记录</p>}
      </details>
    </>
  )
}
