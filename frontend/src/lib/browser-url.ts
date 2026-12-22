/** 同步当前页的查询条件，保留其他参数、锚点和历史状态。 */
export function replaceQueryParams(values: Record<string, string | readonly string[] | undefined>) {
  if (typeof window === 'undefined') return
  const url = new URL(window.location.href)
  for (const [key, value] of Object.entries(values)) {
    url.searchParams.delete(key)
    if (typeof value === 'string' && value) url.searchParams.set(key, value)
    else if (value) for (const item of value) url.searchParams.append(key, item)
  }
  try {
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
  } catch {
    // 受限的 History API 不影响当前页已应用的筛选条件。
  }
}
