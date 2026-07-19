# 共享题库 Mac 原生同源 API 接入 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 让浏览器、Vitest/MSW 和 Playwright 统一经 Mac 原生 Next.js 的 `/api/v1` 访问原生 FastAPI，不再直接访问浏览器可配置的 8000 端口。

**Architecture:** 前端 API 客户端固定使用相对同源基址；Next.js server-only rewrite 在本机 build 时使用回环后端，在可选集成镜像 build 时显式使用 `backend:8000`。内部目标只进入服务端 routes manifest，不进入浏览器客户端 chunk 或 `NEXT_PUBLIC_*` 配置。

**Tech Stack:** Node.js 24 LTS, npm 11, Next.js 16, TypeScript, Axios, Vitest, MSW, Playwright 1.60.0.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 依赖 Mac 原生环境计划完成；日常 Docker 仍只提供 PostgreSQL/Redis。本计划只允许为可选集成前端镜像补充 build-time rewrite 参数，不改变默认 Compose、卷、Python 环境、模型或导入策略。
- 浏览器默认 API 基址精确为 `/api/v1`；不得把 `127.0.0.1:8000`、Docker 服务名、局域网 IP 或 `NEXT_PUBLIC_API_BASE_URL` 作为浏览器默认/覆盖路径。
- server-only `BACKEND_INTERNAL_URL` 缺省和正常本机目标均为 `http://127.0.0.1:8000`；它只能在 Next.js rewrite 配置中读取。
- 后端 `/api/v1` 路由、CORS、认证和管理员旁路不在本计划修改范围。

---

### Task 1: 固化同源客户端与原生 Next.js Rewrite

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 4.2、8 节；[Mac 原生环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 4、8 节。

**Outcome:** 前端页面与测试请求均命中 `localhost:3000/api/v1`；Next.js 保留路径和查询串转发到 `127.0.0.1:8000`，浏览器 bundle 不含内部目标。

**Files:**
- Create: `frontend/src/lib/api/runtime.ts`
- Create: `frontend/tests/unit/runtime-routing.test.ts`
- Modify: `frontend/next.config.ts`
- Modify: `frontend/src/lib/api/client.ts`
- Modify: `frontend/vitest.config.ts`
- Modify: `frontend/tests/unit/NewImportDialog.test.tsx`
- Modify: `frontend/tests/unit/api.test.ts`
- Modify: `frontend/tests/integration/import-center.test.tsx`
- Modify: `frontend/tests/integration/new-import-flow.test.tsx`
- Modify: `frontend/tests/integration/paper-library.test.tsx`
- Modify: `frontend/tests/integration/question-library.test.tsx`
- Modify: `frontend/tests/integration/review-workbench.test.tsx`
- Modify: `frontend/tests/integration/settings.test.tsx`
- Modify: `frontend/tests/e2e/shared-question-bank.spec.ts`
- Modify: `frontend/Dockerfile`
- Modify: `compose.integration.yml`
- Modify: `scripts/tests/test_compose_contract.py`

**Interfaces:**
- `runtime.ts` 导出 `BROWSER_API_BASE_URL='/api/v1'`、`resolveBackendInternalUrl(value?)` 和 `buildApiRewriteDestination(value?)`；去除尾斜杠，空值返回 `http://127.0.0.1:8000`。
- Axios 实例只使用 `BROWSER_API_BASE_URL`；Next rewrite 将 `/api/v1/:path*` 映射到内部目标的同路径。
- Vitest jsdom URL 固定 `http://localhost:3000`；MSW/Playwright 拦截统一为 `http://localhost:3000/api/v1`。
- `frontend/Dockerfile` 的 builder 接受 `BACKEND_INTERNAL_URL` build arg；`compose.integration.yml` 固定传入 `http://backend:8000`，本机无该环境变量的 `npm run build` 继续使用 `http://127.0.0.1:8000`。运行时环境变量不冒充可覆盖静态 rewrite。

**Acceptance behavior:**
- health、imports 和带查询参数的请求均保留路径/查询串；空/尾斜杠内部目标不会生成双重 `/api/v1`。
- `.next/static` 浏览器客户端产物不出现 `backend:8000`、`127.0.0.1:8000` 或 `NEXT_PUBLIC_API_BASE_URL`；服务端 routes manifest 分别包含本机回环目标或集成 build 的容器目标。
- 现有组件测试和共享题库 Playwright mock 只改变请求入口，业务断言保持。

**Implementation notes:**
- URL 规范化只能存在于 `runtime.ts`；不增加 CORS 例外或客户端运行时配置分支。

**Focused verification:**
- RED: `cd frontend && npm test -- tests/unit/runtime-routing.test.ts` — expected failure: runtime helper/rewrite contract absent.
- GREEN: `cd frontend && npm test -- tests/unit/runtime-routing.test.ts tests/unit/api.test.ts tests/unit/NewImportDialog.test.tsx tests/integration/import-center.test.tsx tests/integration/new-import-flow.test.tsx` — expected: PASS.
- Batch check: `cd frontend && npm run lint && npm test && npm run build && npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts && grep -F 'http://127.0.0.1:8000/api/v1' .next/routes-manifest.json && ! rg 'backend:8000|127.0.0.1:8000|NEXT_PUBLIC_API_BASE_URL' .next/static`；then `docker compose --env-file .env.runtime -f compose.integration.yml build frontend && docker run --rm --entrypoint grep math-agent-frontend:local -F 'http://backend:8000/api/v1' .next/routes-manifest.json` — expected: native/integration server targets differ while browser chunks remain same-origin.

**Commit:**

`git commit -m "前端：切换 Mac 原生同源 API"`
