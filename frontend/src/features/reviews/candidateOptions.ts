interface StoredOption {
  label: string | null
  text: string
}

/** PDF/ZJW 使用对象容器；人工编辑及旧候选也可能直接存储数组。 */
export function storedOptions(value: unknown): StoredOption[] {
  const options = Array.isArray(value)
    ? value
    : value && typeof value === 'object' && 'options' in value
      ? (value as { options?: unknown }).options
      : null
  if (!Array.isArray(options)) return []

  const cleaned: StoredOption[] = []
  for (const item of options) {
    const record = item && typeof item === 'object' && !Array.isArray(item)
      ? item as Record<string, unknown>
      : null
    const text = typeof item === 'string' ? item : record?.text
    if (typeof text !== 'string' || !text.trim()) return []
    cleaned.push({ label: typeof record?.label === 'string' ? record.label.trim() || null : null, text })
  }
  return cleaned
}
