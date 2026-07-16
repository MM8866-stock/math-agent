# 共享题库 Compose 运行基线 Implementation Plan

> **状态：已被 [Mac 环境基线计划](2026-07-17-question-bank-macos-environment.md) 与 [同源 API 计划](2026-07-17-question-bank-same-origin-api.md) 替代，仅供历史追溯。**

> **For agentic workers:** Follow the approved spec and repository instructions. Use `superpowers:subagent-driven-development` for an approved large Goal, or `superpowers:executing-plans` for inline execution.

**Goal:** 在 WSL 中提供可安全初始化、可构建、可通过同源前端访问的基础 Compose 运行栈。

**Architecture:** 运行密钥由未跟踪的 `.env.runtime` 原子生成；基础 Compose 只负责 PostgreSQL、Redis、迁移、FastAPI、Celery 和 Next.js。浏览器默认请求 `/api/v1`，由 Next.js 反向代理到 Compose 内网后端。临时 Embedding 服务在独立计划中接入，避免把基础启动与第三方模型探测绑成同一批变更。

**Tech Stack:** Docker Compose v5、Docker multi-stage build、Python 3.11、FastAPI、Celery、PostgreSQL 16 + pgvector、Redis 7、Next.js 16、pytest、Vitest。

**Approved Spec:** [`../specs/2026-07-14-question-bank-v1-operational-closure-design.md`](../specs/2026-07-14-question-bank-v1-operational-closure-design.md)

## Global Constraints

- 只为 WSL Docker Compose 提供运行基线；不删除旧数据库、Redis 容器、磁盘文件或命名卷。
- `.env.runtime`、密钥、数据库 URL、第三方原始响应和存储产物不得进入 Git、测试快照或日志。
- 非生产鉴权旁路只能以 `AUTH_BYPASS_FOR_TEST=1` 与 `ENV != production` 同时开启；生产 JWT 行为必须保持不变。
- 不修改、不暂存或删除 `.codex/hooks.json` 与 `.codex/hooks/block-dangerous.ps1`。

---

### Task 1: 安全生成运行配置

**Spec:** 第 5.1 节“运行配置”。

**Outcome:** 操作人员可从 `backend/.env` 生成或更新权限为 `0600` 的 `.env.runtime`，已存在值不被覆盖，终端只显示变更的键名。

**Files:**
- Create: `.env.runtime.example`
- Create: `scripts/runtime_env.py`
- Create: `scripts/tests/test_runtime_env.py`
- Modify: `.gitignore`

**Interfaces:**
- Produces `initialize_runtime_env(runtime_path: Path, source_path: Path) -> RuntimeEnvResult`。
- 读取 `MINERU_TOKEN` 与 `LLM_ANALYZER_API_KEY`，分别写入 `MINERU_TOKEN` 与 `SILICONFLOW_API_KEY`；缺失的 PostgreSQL 密码和 Fernet 密钥由本地生成。
- CLI 契约为 `python scripts/runtime_env.py init --runtime .env.runtime --source backend/.env`。

**Acceptance behavior:**
- 保留已有运行值，只补齐缺少的必需键；写入采用原子替换且模式为 `0600`。
- 解析器支持注释、空行、可选 `export` 和引号值；输出、异常和测试断言均不得含秘密值。
- `.gitignore` 忽略 `.env.runtime` 及变体，但保留示例文件。

**Focused verification:**
- RED: `python -m unittest scripts/tests/test_runtime_env.py -v`，预期因实现不存在失败。
- GREEN: `python -m unittest scripts/tests/test_runtime_env.py -v`，预期通过且输出不含 fixture 密钥。
- Batch check: 初始化临时文件后检查权限为 `0600`，并运行 `git check-ignore .env.runtime`。

**Commit:** `git commit -m "运行：安全初始化 Compose 环境配置"`

### Task 2: 构建稳定 Compose 运行栈

**Spec:** 第 3.1、4、7 节“Compose 服务、本地管理员身份、数据边界”。

**Outcome:** 基础 Compose 定义可验证的数据库、Redis、迁移、后端、Celery 和前端依赖顺序，并能构建后端与前端镜像而不将本地数据或密钥带入构建上下文。

**Files:**
- Create: `.dockerignore`
- Create: `backend/Dockerfile`
- Create: `frontend/Dockerfile`
- Create: `compose.yml`
- Create: `scripts/tests/test_compose_contract.py`
- Modify: `backend/tests/test_api_auth.py`

**Interfaces:**
- Compose 服务名固定为 `db`、`redis`、`migrate`、`backend`、`celery`、`frontend`；`db` 与 `redis` 使用新命名卷。
- 后端、Celery 读取容器内数据库与 Redis URL；前端获得 `BACKEND_INTERNAL_URL=http://backend:8000`。
- `migrate` 是一次性服务；应用服务在它成功并且依赖健康后启动。

**Acceptance behavior:**
- 后端镜像包含应用运行所需的 Python、Node、Playwright Chromium、中文字体和文件类型依赖；前端镜像使用 standalone 产物。
- 后端、Celery、前端均使用 `restart: unless-stopped`；停止应用不得删除 PostgreSQL 或 Redis 卷。
- Compose 开发环境明确设置管理员旁路，现有生产环境测试继续证明旁路无法启用。
- `.dockerignore` 排除 Git、工作树、运行密钥、存储、依赖缓存和构建产物。

**Focused verification:**
- RED: `python -m unittest scripts/tests/test_compose_contract.py -v`，预期因 Compose 文件不存在失败。
- GREEN: `python -m unittest scripts/tests/test_compose_contract.py -v` 与 `cd backend && python -m pytest tests/test_api_auth.py -q`。
- Batch check: `docker compose --env-file .env.runtime -f compose.yml config --quiet`，随后构建 `backend` 和 `frontend` 镜像。

**Commit:** `git commit -m "运行：建立稳定 Docker Compose 栈"`

### Task 3: 切换浏览器同源 API

**Spec:** 第 3.4 节“前后端地址”。

**Outcome:** 浏览器、Vitest/MSW 和 Playwright 都以 `localhost:3000` 的 `/api/v1` 为入口，Next.js 在服务端将请求转发到配置的内部后端。

**Files:**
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

**Interfaces:**
- `API_BASE_URL` 默认值为 `/api/v1`。
- `resolveBackendInternalUrl()` 规范化 `BACKEND_INTERNAL_URL`，并供 Next.js rewrite 将 `/api/v1/:path*` 转发到内部后端。
- 测试请求基址固定为 `http://localhost:3000/api/v1`。

**Acceptance behavior:**
- 不把动态 WSL IP 编入前端构建，也不依赖浏览器跨域访问 `8000`。
- Next.js 生产构建保持 standalone 输出；缺失环境变量时本机开发仍转发到 `http://127.0.0.1:8000`。
- 所有更新后的 MSW handler 与 Playwright 请求命中同源地址。

**Focused verification:**
- RED: `cd frontend && npm test -- tests/unit/runtime-routing.test.ts`，预期默认绝对 API 地址或 rewrite 缺失导致失败。
- GREEN: `cd frontend && npm test -- tests/unit/runtime-routing.test.ts tests/unit/api.test.ts tests/unit/NewImportDialog.test.tsx tests/integration/new-import-flow.test.tsx`。
- Batch check: `cd frontend && npm run lint && npm run build`。

**Commit:** `git commit -m "前端：使用同源 API 访问 Compose 后端"`
