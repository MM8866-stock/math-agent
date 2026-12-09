/** 同步当前页的查询条件，保留其他参数、锚点和历史状态。 */
export function replaceQueryParams(values: Record<string, string | undefined>) {
  if (typeof window === 'undefined') return
  const url = new URL(window.location.href)
  for (const [key, value] of Object.entries(values)) {
    if (value) url.searchParams.set(key, value)
    else url.searchParams.delete(key)
  }
  try {
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
  } catch {
    // 受限的 History API 不影响当前页已应用的筛选条件。
  }
}
