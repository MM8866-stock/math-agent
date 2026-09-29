// 模块职责：前端构建产物验收脚本（frontend/scripts/assert-client-bundle.mjs）。

import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'


const staticRoot = path.resolve('.next/static')
const forbidden = [
  '127.0.0.1:8000',
  'BACKEND_INTERNAL_URL',
  'resolveBackendInternalUrl',
  'buildApiRewriteDestination',
]

const files = await walk(staticRoot)
const violations = []
for (const file of files.filter((item) => item.endsWith('.js'))) {
  const content = await readFile(file, 'utf8')
  for (const marker of forbidden) {
    if (content.includes(marker)) violations.push(`${path.relative(process.cwd(), file)}: ${marker}`)
  }
}

if (violations.length) {
  throw new Error(`Server-only API routing leaked into the client bundle:\n${violations.join('\n')}`)
}

console.log(`Client bundle isolation verified across ${files.length} static assets.`)

async function walk(directory) {
  const entries = await readdir(directory, { withFileTypes: true })
  const nested = await Promise.all(entries.map((entry) => {
    const target = path.join(directory, entry.name)
    return entry.isDirectory() ? walk(target) : [target]
  }))
  return nested.flat()
}
