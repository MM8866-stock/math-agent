// 模块职责：前端构建产物验收（frontend/scripts/client-bundle-markers.mjs）。

/**
 * 计算客户端 bundle 里**禁止出现**的标记。
 *
 * 默认后端是 Python 的 127.0.0.1:8000；切换后 `BACKEND_INTERNAL_URL` 会指向别处
 * （例如 Java 的 18001）。只查写死的 8000，就会在新目标上留下一个「看起来通过、
 * 其实没查」的守卫，所以这里把实际配置的目标一并禁止。
 *
 * 配置非法时直接抛错，不静默跳过 —— 守卫失败必须是响的。
 */
export function forbiddenMarkers(env = {}) {
  const configured = (env.BACKEND_INTERNAL_URL ?? '').trim().replace(/\/+$/, '')
  const targets = new Set(['127.0.0.1:8000'])
  if (configured) {
    let parsed
    try {
      parsed = new URL(configured)
    } catch {
      throw new Error(`BACKEND_INTERNAL_URL is not a valid URL: ${configured}`)
    }
    targets.add(parsed.host)
  }
  return [
    ...targets,
    'BACKEND_INTERNAL_URL',
    'resolveBackendInternalUrl',
    'buildApiRewriteDestination',
  ]
}
