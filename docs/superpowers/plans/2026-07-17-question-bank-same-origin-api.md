# 共享题库同源 API 接入 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 让浏览器、Vitest/MSW 和 Playwright 统一经前端同源 /api/v1 访问后端，而不是直接访问宿主机 8000 端口。

**Architecture:** 前端 API 客户端固定使用相对同源基址；Next.js 服务端 rewrite 将请求转发到环境基线提供的 BACKEND_INTERNAL_URL。运行期内部目标仅存在于服务端或 Compose 环境变量，浏览器构建不携带 Docker 服务名、Mac IP 或 WSL 地址。

**Tech Stack:** Next.js 16, TypeScript, Axios, Vitest, MSW, Playwright.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 依赖 Mac 环境基线计划的稳定 Compose 服务和 frontend standalone 输出；本计划不修改 Dockerfile、Compose、LaunchAgent、运行密钥或端口绑定。
- 浏览器默认 API 基址必须是 /api/v1；不得将 127.0.0.1:8000、Docker 服务名、动态 WSL IP 或 NEXT_PUBLIC_API_BASE_URL 作为浏览器默认路径。
- 后端 /api/v1 路由、CORS、认证和管理员旁路不在本计划修改范围。
- 保留本机非 Compose 的服务端 fallback http://127.0.0.1:8000，仅用于 Next.js rewrite 内部目标，不能暴露为浏览器 API 基址。

---

### Task 1: 固化同源客户端与 Next.js rewrite 契约

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 4.1、4.2、8 节。

**Outcome:** 前端页面与测试请求均命中 localhost:3000 的 /api/v1；Next.js 保持路径和查询串，将请求安全转发到 BACKEND_INTERNAL_URL 指向的后端。

**Files:**
- Create: frontend/src/lib/api/runtime.ts
- Create: frontend/tests/unit/runtime-routing.test.ts
- Modify: frontend/next.config.ts
- Modify: frontend/src/lib/api/client.ts
- Modify: frontend/vitest.config.ts
- Modify: frontend/tests/unit/NewImportDialog.test.tsx
- Modify: frontend/tests/integration/import-center.test.tsx
- Modify: frontend/tests/integration/new-import-flow.test.tsx
- Modify: frontend/tests/integration/paper-library.test.tsx
- Modify: frontend/tests/integration/question-library.test.tsx
- Modify: frontend/tests/integration/review-workbench.test.tsx
- Modify: frontend/tests/integration/settings.test.tsx
- Modify: frontend/tests/e2e/shared-question-bank.spec.ts

**Interfaces:**
- frontend/src/lib/api/runtime.ts 导出 BROWSER_API_BASE_URL = '/api/v1'、resolveBackendInternalUrl(value?: string): string 和 buildApiRewriteDestination(value?: string): string；后两个函数去除尾部斜杠并在空值时返回本机开发 fallback。
- frontend/src/lib/api/client.ts 的 Axios 实例只能使用 BROWSER_API_BASE_URL；不再读取 NEXT_PUBLIC_API_BASE_URL 作为覆盖路径。
- frontend/next.config.ts 维持环境计划添加的 standalone 输出，并用 buildApiRewriteDestination 配置 /api/v1/:path* rewrite；目标必须是 BACKEND_INTERNAL_URL 加上相同 API 前缀与动态路径。
- Vitest 的 jsdom URL 固定为 http://localhost:3000；所有 MSW 与 Playwright 拦截常量改为 http://localhost:3000/api/v1。

**Acceptance behavior:**
- 无 BACKEND_INTERNAL_URL 时，Next.js 开发模式将同源请求转给 http://127.0.0.1:8000；Compose 中将其转给 http://backend:8000。
- 请求 /api/v1/health、/api/v1/imports 和带查询参数的 API 均保留路径与查询串；前端 bundle 中不出现 Docker 内网地址或 Mac 局域网 IP。
- 所有现有组件测试和共享题库 Playwright mock 继续拦截同一请求，只是从直连后端地址迁移到同源地址。

**Implementation notes:**
- runtime.ts 是唯一的 URL 规范化位置，防止 next.config.ts、Axios 与测试各自拼接产生双重 /api/v1 或尾斜杠差异。
- 不为该迁移增加浏览器 CORS 例外；前端正常访问路径始终为 3000，同源代理内部失败由现有错误展示处理。

**Focused verification:**
- RED: cd frontend && npm test -- tests/unit/runtime-routing.test.ts — expected failure: runtime routing module and rewrite contract are absent.
- GREEN: cd frontend && npm test -- tests/unit/runtime-routing.test.ts tests/unit/api.test.ts tests/unit/NewImportDialog.test.tsx tests/integration/import-center.test.tsx tests/integration/new-import-flow.test.tsx — expected: PASS.
- Batch check: cd frontend && npm run lint && npm run build && npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts — expected: lint, production build and same-origin browser mocks pass.

**Commit:**

git commit -m "前端：切换共享题库同源 API"
