import { defaultExclude, defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import path from 'path'

// 只列已核对运行依赖、不需要浏览器或请求拦截的文件；其余测试默认走 jsdom。
const nodeOnly = [
  'tests/unit/region-draft.test.ts',
  'tests/unit/import-stage-failure-message.test.ts',
  'tests/unit/question-options.test.ts',
  'tests/unit/question-preview.test.ts',
  'tests/unit/region-v2-draft.test.ts',
  'tests/unit/usage-view-model.test.ts',
  'tests/unit/binding-failure-errors.test.ts',
  'tests/unit/client-bundle-markers.test.ts',
  'tests/unit/library-listing.test.ts',
  'tests/unit/model-defaults.test.ts',
  'tests/unit/view-models.test.ts',
  'tests/unit/difficulty-reference-recovery.test.ts',
  'tests/unit/paper-composer-difficulty.test.ts',
  'tests/unit/paper-composer-recovery.test.ts',
  'tests/unit/paper-composer-save-replay.test.ts',
  'tests/unit/paper-composer-state.test.ts',
  'tests/unit/e2e-control-client.test.ts',
  'tests/unit/e2e-metadata-runtime.test.ts',
  'tests/unit/e2e-runtime-difficulty-reference.test.ts',
  'tests/unit/e2e-runtime.test.ts',
  'tests/unit/runtime-routing.test.ts',
  'tests/unit/e2e-playwright-config.test.ts',
  'tests/unit/e2e-runtime-hooks.test.ts',
  'tests/unit/import-worker-takeover-spec.test.ts',
]

export default defineConfig({
  // 工作树可能只读复用 node_modules；缓存写入本树已有忽略目录，不能回写共享依赖。
  cacheDir: path.resolve(__dirname, '.next/cache/vitest'),
  plugins: [react()],
  test: {
    globals: true,
    projects: [
      {
        extends: true,
        test: {
          name: 'node',
          environment: 'node',
          include: nodeOnly,
        },
      },
      {
        extends: true,
        test: {
          name: 'dom',
          environment: 'jsdom',
          environmentOptions: { jsdom: { url: 'http://localhost:3000' } },
          setupFiles: ['./tests/setup.ts'],
          include: ['tests/**/*.test.{ts,tsx}'],
          exclude: [...defaultExclude, ...nodeOnly],
        },
      },
    ],
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
})
