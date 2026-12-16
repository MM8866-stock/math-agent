/** 旧试评曾将首步原样填入点睛。仅对完全相同的文字去重。 */
export function solutionEntry(entry: string | null | undefined, steps: string[]): string {
  const text = entry?.trim() ?? ''
  return steps.some(step => step.trim() === text) ? '' : text
}
