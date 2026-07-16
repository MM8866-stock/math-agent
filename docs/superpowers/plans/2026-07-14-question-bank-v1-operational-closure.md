# 历史：共享题库 V1 运行闭环总计划

> **状态：已迁移，不再执行。** 本文保留 2026-07-14 的原始计划、测试样例和验收背景，供历史追溯；它把多个独立子系统写成 70 个微步骤，已不符合当前 `superpowers:writing-plans` 的逻辑批次要求。
>
> **当前实施入口：**
> - [`2026-07-17-question-bank-runtime-compose.md`](2026-07-17-question-bank-runtime-compose.md)：安全运行配置、稳定 Compose 和同源前端。
> - [`2026-07-17-question-bank-wsl-operations.md`](2026-07-17-question-bank-wsl-operations.md)：开发覆盖、服务生命周期和 systemd 恢复。
> - [`2026-07-17-question-bank-runtime-model.md`](2026-07-17-question-bank-runtime-model.md)：临时 Embedding 初始化。
> - [`2026-07-17-question-bank-zjw-bounded-import.md`](2026-07-17-question-bank-zjw-bounded-import.md)：受限组卷网批次发现与详情访问。
> - [`2026-07-17-question-bank-v1-operational-acceptance.md`](2026-07-17-question-bank-v1-operational-acceptance.md)：真实外部验收、质量门禁和发布证据。
>
> 已完成且无需在上述计划中重复实施：WSL GitHub credential helper 修复和 `main` 的普通推送。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **项目执行覆盖规则：** 大型、跨多个逻辑批次的工作按需启用 Goal + SDD；同一职责域中上下文健康时优先复用，只在自然边界重建 Agent；每个里程碑至多一次综合 Review。

**Goal:** 在 WSL 中用可恢复的 Docker Compose 稳定运行共享题库，并完成一次真实硅基流动 Embedding 与受限组卷网两页导入闭环。

**Architecture:** 使用基础 `compose.yml` 管理 PostgreSQL、Redis、迁移、模型初始化、FastAPI、Celery 和 Next.js，使用 `compose.dev.yml` 只覆盖应用容器为热加载模式。浏览器统一请求同源 `/api/v1`，Next.js 转发到 Compose 内网后端；运行密钥由未跟踪 `.env.runtime` 提供，临时 Embedding 配置通过现有模型服务层创建、测试、激活和审计。组卷网批次把页数、新试卷数和请求间隔冻结到批次输入，列表页与详情页均按批次限速，限制或超时后停止且不自动重试。

**Tech Stack:** Docker Compose v5、Docker multi-stage build、Python 3.11、FastAPI、SQLAlchemy 2、Celery 5、PostgreSQL 16 + pgvector、Redis 7、Node.js 22、Next.js 16、Playwright 1.60、systemd user service、pytest、Vitest。

---

## 执行约束

- 实施开始前使用 `superpowers:using-git-worktrees` 创建 `codex/question-bank-v1-operational-closure` 隔离工作树。
- 本计划执行时遵守 `docs/superpowers/specs/2026-07-14-multi-agent-management-design.md`；只有启用 Goal 时才维护对应轻量账本。
- Supervisor 可以直接执行，也可以按逻辑批次复用可选职责 Agent；运行时选择模型和推理等级，并受用户当前配置上限约束。
- 日常使用一至两个、最多三个活跃子 Agent，Supervisor 另计；共享工作区保持单写者，隔离 worktree 才允许独立并行写入。
- 每个任务只运行列出的定向测试；每个里程碑至多一次综合 Review；最终交付才运行完整质量门禁。
- 每个任务验证通过后立即创建一个中文本地提交。
- 外部站点或外部模型失败时停止该次真实验收并记录事实，不自动反复重试。
- 不修改、不暂存、不删除 `.codex/hooks.json` 和 `.codex/hooks/block-dangerous.ps1`。

## 文件结构

### 新建文件

- `.dockerignore`：阻止密钥、本地数据、依赖缓存和工作树进入镜像构建上下文。
- `.env.runtime.example`：列出 Compose 运行变量名和非敏感示例值。
- `backend/Dockerfile`：提供 Python、Node、Playwright Chromium、中文字体和 `libmagic1` 的统一后端/worker 镜像。
- `frontend/Dockerfile`：构建并运行 Next.js standalone 产物。
- `compose.yml`：定义稳定模式、健康检查、迁移、模型初始化和持久化卷。
- `compose.dev.yml`：挂载源码并覆盖 FastAPI、Celery、Next.js 为开发模式。
- `scripts/runtime_env.py`：原子初始化 `.env.runtime`，复制现有 MinerU/硅基流动密钥并生成随机值。
- `scripts/tests/test_runtime_env.py`：验证运行配置保留、复制、权限和无明文输出。
- `scripts/tests/test_compose_contract.py`：通过 `docker compose config --format json` 验证 Compose 契约。
- `scripts/tests/test_service_scripts.py`：验证服务脚本语法和 systemd 单元内容。
- `scripts/dev-services.sh`：提供 `start/dev/stop/status/logs/configure-model` 入口。
- `scripts/install-wsl-service.sh`：安装并启用当前仓库对应的 systemd 用户单元。
- `backend/app/services/settings/runtime_model.py`：用既有服务层初始化或显式替换临时 Embedding 配置。
- `backend/app/cli.py`：提供 `configure-model` 命令。
- `backend/tests/test_runtime_model_config.py`：验证数据库优先、首次初始化、激活和临时密钥替换。
- `frontend/tests/unit/runtime-routing.test.ts`：验证同源 API 基址和 Next.js 后端转发。
- `docs/guides/WSL-Compose运行指南.md`：记录稳定模式、热加载、systemd、日志和模型密钥替换操作。

### 修改文件

- `.gitignore`：忽略 `.env.runtime`、Compose 本地产物和 systemd 生成状态。
- `backend/app/config.py`：增加硅基流动临时初始化所需配置。
- `backend/app/api/imports.py`：接受并校验受限组卷网批次参数。
- `backend/app/services/imports/submission.py`：保存批次策略、限制新试卷创建并返回待派发 job id。
- `backend/app/tasks/discovery_tasks.py`：按批次页数和间隔扫描、继续扫描但停止新增、提交后派发新 job。
- `backend/app/services/imports/stages/prepare_pdf.py`：详情访问前等待，并把访问限制映射为不可自动重试的安全错误。
- `backend/tests/test_import_zjw_api.py`：覆盖批次策略输入与审计证据。
- `backend/tests/test_discovery_tasks.py`：覆盖两页、三张、跨页重复、派发和暂停。
- `backend/tests/test_prepare_pdf_stage.py`：覆盖详情等待、403/429/超时与批次暂停。
- `frontend/next.config.ts`：启用 standalone 和 `/api/v1` 转发。
- `frontend/src/lib/api/client.ts`：默认 API 基址改为 `/api/v1`。
- `frontend/vitest.config.ts`：固定 jsdom 来源为 `http://localhost:3000`。
- `frontend/tests/**/*.test.tsx`、`frontend/tests/e2e/shared-question-bank.spec.ts`：把 mock 地址改为同源地址。
- `README.md`：把默认启动方式改为 WSL Compose，并保留 Windows 脚本说明。
- `docs/guides/前后端联调测试指南.md`：把 WSL Compose 设为远程 WSL 默认入口。
- `docs/reports/集成测试记录.md`：追加真实运行闭环证据。

---

### Task 1: 安全生成运行配置

**Files:**
- Create: `.env.runtime.example`
- Create: `scripts/runtime_env.py`
- Create: `scripts/tests/test_runtime_env.py`
- Modify: `.gitignore`

- [ ] **Step 1: 写入失败的运行配置测试**

```python
class RuntimeEnvTests(unittest.TestCase):
    def test_initialize_copies_only_missing_secrets_and_preserves_runtime_values(self):
        source = self.root / "backend.env"
        runtime = self.root / ".env.runtime"
        source.write_text(
            "MINERU_TOKEN=mineru-source\nLLM_ANALYZER_API_KEY=silicon-source\n",
            encoding="utf-8",
        )
        runtime.write_text("MINERU_TOKEN=mineru-runtime\n", encoding="utf-8")

        result = initialize_runtime_env(runtime, source)
        values = parse_env_file(runtime)

        self.assertEqual(values["MINERU_TOKEN"], "mineru-runtime")
        self.assertEqual(values["SILICONFLOW_API_KEY"], "silicon-source")
        self.assertEqual(len(Fernet(values["MODEL_SECRET_ENCRYPTION_KEY"].encode()).encrypt(b"x")), 100)
        self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o600)
        self.assertEqual(result.changed_keys, (
            "MODEL_SECRET_ENCRYPTION_KEY",
            "POSTGRES_DB",
            "POSTGRES_PASSWORD",
            "POSTGRES_USER",
            "SILICONFLOW_API_KEY",
        ))

    def test_cli_never_prints_secret_values(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "init", "--runtime", str(self.root / ".env.runtime"), "--source", str(self.source)],
            check=True,
            text=True,
            capture_output=True,
        )
        self.assertNotIn("mineru-source", completed.stdout + completed.stderr)
        self.assertNotIn("silicon-source", completed.stdout + completed.stderr)
```

- [ ] **Step 2: 运行测试并确认红灯**

Run: `python -m unittest scripts/tests/test_runtime_env.py -v`

Expected: FAIL，提示 `scripts/runtime_env.py` 或 `initialize_runtime_env` 不存在。

- [ ] **Step 3: 实现原子初始化和权限收紧**

`scripts/runtime_env.py` 使用以下公开契约：

```python
@dataclass(frozen=True)
class RuntimeEnvResult:
    changed_keys: tuple[str, ...]


def initialize_runtime_env(runtime_path: Path, source_path: Path) -> RuntimeEnvResult:
    source = parse_env_file(source_path)
    values = parse_env_file(runtime_path)
    generated = {
        "POSTGRES_USER": "postgres",
        "POSTGRES_DB": "questionbank",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "MINERU_TOKEN": source.get("MINERU_TOKEN", ""),
        "SILICONFLOW_API_KEY": source.get("LLM_ANALYZER_API_KEY", ""),
        "MODEL_SECRET_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }
    changed = []
    for key, value in generated.items():
        if key not in values:
            values[key] = value
            changed.append(key)
    _atomic_write(runtime_path, values, mode=0o600)
    return RuntimeEnvResult(tuple(sorted(changed)))
```

CLI 只输出 `runtime env ready; initialized keys: KEY1, KEY2`，不输出任何 value。解析器支持空行、`#` 注释、可选 `export ` 前缀和单/双引号值；写回时按键名字典序并用 `shlex.quote()` 编码。

`.env.runtime.example` 固定包含：

```dotenv
POSTGRES_USER=postgres
POSTGRES_DB=questionbank
POSTGRES_PASSWORD=replace-with-a-random-local-password
MINERU_TOKEN=
SILICONFLOW_API_KEY=
MODEL_SECRET_ENCRYPTION_KEY=
```

`.gitignore` 增加：

```gitignore
/.env.runtime
/.env.runtime.*
!/.env.runtime.example
```

- [ ] **Step 4: 验证测试和真实初始化结果**

Run: `python -m unittest scripts/tests/test_runtime_env.py -v`

Expected: PASS，且测试输出不含测试密钥。

Run: `python scripts/runtime_env.py init --runtime .env.runtime --source backend/.env && test "$(stat -c '%a' .env.runtime)" = 600`

Expected: 输出仅列出初始化的变量名，命令退出码为 0。

- [ ] **Step 5: 提交运行配置任务**

```bash
git add .gitignore .env.runtime.example scripts/runtime_env.py scripts/tests/test_runtime_env.py
git commit -m "运行：安全初始化 Compose 环境配置"
```

---

### Task 2: 构建稳定 Compose 栈

**Files:**
- Create: `.dockerignore`
- Create: `backend/Dockerfile`
- Create: `frontend/Dockerfile`
- Create: `compose.yml`
- Create: `scripts/tests/test_compose_contract.py`

- [ ] **Step 1: 写入失败的 Compose 契约测试**

```python
class ComposeContractTests(unittest.TestCase):
    def test_stable_stack_has_required_services_ports_and_restart_policy(self):
        config = compose_config("compose.yml")
        services = config["services"]
        self.assertEqual(
            set(services),
            {"db", "redis", "migrate", "configure-model", "backend", "celery", "frontend"},
        )
        self.assertEqual(services["backend"]["restart"], "unless-stopped")
        self.assertEqual(services["celery"]["restart"], "unless-stopped")
        self.assertEqual(services["frontend"]["restart"], "unless-stopped")
        self.assertTrue(all(
            "healthcheck" in services[name]
            for name in ("db", "redis", "backend", "celery", "frontend")
        ))
        self.assertIn("pgdata", config["volumes"])
        self.assertIn("redisdata", config["volumes"])
        self.assertEqual(services["frontend"]["environment"]["BACKEND_INTERNAL_URL"], "http://backend:8000")

    def test_migration_and_model_configuration_are_one_shot_dependencies(self):
        services = compose_config("compose.yml")["services"]
        self.assertEqual(services["migrate"]["restart"], "no")
        self.assertEqual(services["configure-model"]["restart"], "no")
        self.assertEqual(
            services["backend"]["depends_on"]["configure-model"]["condition"],
            "service_completed_successfully",
        )
```

`compose_config()` 执行：

```python
subprocess.run(
    [
        "docker", "compose", "--env-file", ".env.runtime.example", "-f", filename,
        "config", "--no-env-resolution", "--format", "json",
    ],
    cwd=REPO_ROOT,
    check=True,
    text=True,
    capture_output=True,
)
```

- [ ] **Step 2: 运行契约测试并确认红灯**

Run: `python -m unittest scripts/tests/test_compose_contract.py -v`

Expected: FAIL，提示 `compose.yml` 不存在。

- [ ] **Step 3: 创建后端统一运行镜像**

`backend/Dockerfile` 使用 `python:3.11-slim-bookworm`，从 `node:22-bookworm-slim` 复制 Node/npm，安装 `libmagic1`、`fonts-noto-cjk` 和 Playwright Chromium 依赖：

```dockerfile
FROM node:22-bookworm-slim AS node-runtime
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && apt-get update \
 && apt-get install -y --no-install-recommends libmagic1 fonts-noto-cjk ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY scripts/zjw/package.json scripts/zjw/package-lock.json scripts/zjw/
RUN cd scripts/zjw && npm ci && npx playwright install --with-deps chromium
COPY backend backend
COPY scripts/zjw scripts/zjw
WORKDIR /app/backend
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

- [ ] **Step 4: 创建 Next.js standalone 镜像**

`frontend/Dockerfile`：

```dockerfile
FROM node:22-bookworm-slim AS builder
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
ARG BACKEND_INTERNAL_URL=http://backend:8000
ENV BACKEND_INTERNAL_URL=${BACKEND_INTERNAL_URL}
RUN npm run build

FROM node:22-bookworm-slim AS runner
ENV NODE_ENV=production HOSTNAME=0.0.0.0 PORT=3000 BACKEND_INTERNAL_URL=http://backend:8000
WORKDIR /app/frontend
COPY --from=builder /app/frontend/.next/standalone ./
COPY --from=builder /app/frontend/.next/static ./.next/static
CMD ["node", "server.js"]
```

- [ ] **Step 5: 创建稳定 Compose 配置**

`compose.yml` 固定使用新命名卷，应用服务读取 `.env.runtime`，关键契约如下：

```yaml
name: math-agent
services:
  db:
    image: pgvector/pgvector:pg16
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      POSTGRES_DB: ${POSTGRES_DB}
    ports: ["127.0.0.1:5432:5432"]
    volumes: ["pgdata:/var/lib/postgresql/data"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${POSTGRES_USER} -d ${POSTGRES_DB}"]
      interval: 5s
      timeout: 5s
      retries: 20

  redis:
    image: redis:7-alpine
    restart: unless-stopped
    ports: ["127.0.0.1:6379:6379"]
    volumes: ["redisdata:/data"]
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 20

  migrate:
    build: {context: ., dockerfile: backend/Dockerfile}
    restart: "no"
    env_file: [.env.runtime]
    environment: &backend-environment
      ENV: development
      DEBUG: "false"
      AUTH_BYPASS_FOR_TEST: "1"
      DATABASE_URL_ASYNC: postgresql+asyncpg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}
      DATABASE_URL_SYNC: postgresql+psycopg2://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}
      REDIS_URL: redis://redis:6379/0
      STORAGE_ROOT: /app/backend/storage
    command: ["alembic", "upgrade", "head"]
    depends_on:
      db: {condition: service_healthy}

  configure-model:
    build: {context: ., dockerfile: backend/Dockerfile}
    restart: "no"
    env_file: [.env.runtime]
    environment: *backend-environment
    command: ["python", "-m", "app.cli", "configure-model"]
    depends_on:
      migrate: {condition: service_completed_successfully}

  backend:
    build: {context: ., dockerfile: backend/Dockerfile}
    restart: unless-stopped
    env_file: [.env.runtime]
    environment: *backend-environment
    ports: ["0.0.0.0:8000:8000"]
    volumes: ["./backend/storage:/app/backend/storage"]
    depends_on:
      configure-model: {condition: service_completed_successfully}
      redis: {condition: service_healthy}
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"]
      interval: 10s
      timeout: 5s
      retries: 20

  celery:
    build: {context: ., dockerfile: backend/Dockerfile}
    restart: unless-stopped
    env_file: [.env.runtime]
    environment: *backend-environment
    command: ["celery", "-A", "app.tasks.celery_app", "worker", "--loglevel=info", "--pool=solo", "--beat", "--without-gossip", "--without-mingle", "--without-heartbeat"]
    volumes: ["./backend/storage:/app/backend/storage"]
    depends_on:
      configure-model: {condition: service_completed_successfully}
      redis: {condition: service_healthy}
    healthcheck:
      test: ["CMD-SHELL", "celery -A app.tasks.celery_app inspect ping -d celery@$$HOSTNAME --timeout=5 | grep -q pong"]
      interval: 15s
      timeout: 10s
      retries: 20

  frontend:
    build:
      context: .
      dockerfile: frontend/Dockerfile
      args: {BACKEND_INTERNAL_URL: http://backend:8000}
    restart: unless-stopped
    environment:
      BACKEND_INTERNAL_URL: http://backend:8000
      NEXT_PUBLIC_CURRENT_USER_ROLE: admin
    ports: ["0.0.0.0:3000:3000"]
    depends_on:
      backend: {condition: service_healthy}
    healthcheck:
      test: ["CMD", "node", "-e", "fetch('http://127.0.0.1:3000/imports').then(r => { if (!r.ok) process.exit(1) }).catch(() => process.exit(1))"]
      interval: 10s
      timeout: 5s
      retries: 20

volumes:
  pgdata:
  redisdata:
```

`.dockerignore` 必须排除 `.git/`、`.worktrees/`、`.env*`、`backend/.env*`、`backend/storage/`、`**/.venv/`、`**/node_modules/`、`frontend/.next/`、`test-results/`，并重新包含 `!.env.runtime.example` 与 `!backend/.env.example`。

- [ ] **Step 6: 验证配置和镜像构建**

Run: `python -m unittest scripts/tests/test_compose_contract.py -v`

Expected: PASS。

Run: `docker compose --env-file .env.runtime -f compose.yml config --quiet`

Expected: 无输出，退出码为 0。

Run: `docker compose --env-file .env.runtime -f compose.yml build backend frontend`

Expected: 两个镜像构建成功；后端镜像内 `node --version`、`python --version` 和 Chromium 安装步骤均成功。

- [ ] **Step 7: 提交稳定运行栈**

```bash
git add .dockerignore backend/Dockerfile frontend/Dockerfile compose.yml scripts/tests/test_compose_contract.py
git commit -m "运行：建立稳定 Docker Compose 栈"
```

---

### Task 3: 切换同源代理与热加载覆盖

**Files:**
- Create: `compose.dev.yml`
- Create: `frontend/tests/unit/runtime-routing.test.ts`
- Modify: `frontend/next.config.ts`
- Modify: `frontend/src/lib/api/client.ts`
- Modify: `frontend/vitest.config.ts`
- Modify: `frontend/tests/unit/NewImportDialog.test.tsx`
- Modify: `frontend/tests/integration/import-center.test.tsx`
- Modify: `frontend/tests/integration/new-import-flow.test.tsx`
- Modify: `frontend/tests/integration/paper-library.test.tsx`
- Modify: `frontend/tests/integration/settings.test.tsx`
- Modify: `frontend/tests/integration/question-library.test.tsx`
- Modify: `frontend/tests/integration/review-workbench.test.tsx`
- Modify: `frontend/tests/e2e/shared-question-bank.spec.ts`

- [ ] **Step 1: 写入失败的路由测试**

```typescript
import nextConfig, { resolveBackendInternalUrl } from '../../next.config'
import { API_BASE_URL } from '@/lib/api/client'

it('defaults browser requests to the same-origin API prefix', () => {
  expect(API_BASE_URL).toBe('/api/v1')
})

it('rewrites API traffic to the configured internal backend', async () => {
  vi.stubEnv('BACKEND_INTERNAL_URL', 'http://backend:8000')
  expect(resolveBackendInternalUrl()).toBe('http://backend:8000')
  const rewrites = await nextConfig.rewrites!()
  expect(rewrites).toContainEqual({
    source: '/api/v1/:path*',
    destination: 'http://backend:8000/api/v1/:path*',
  })
})
```

- [ ] **Step 2: 运行测试并确认红灯**

Run: `cd frontend && npm test -- tests/unit/runtime-routing.test.ts`

Expected: FAIL，默认基址仍是 `http://127.0.0.1:8000/api/v1`，且无 rewrite。

- [ ] **Step 3: 实现同源客户端和转发**

`frontend/src/lib/api/client.ts`：

```typescript
export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL || '/api/v1'
```

`frontend/next.config.ts`：

```typescript
import type { NextConfig } from 'next'

export function resolveBackendInternalUrl() {
  return (process.env.BACKEND_INTERNAL_URL || 'http://127.0.0.1:8000').replace(/\/$/, '')
}

const nextConfig: NextConfig = {
  output: 'standalone',
  allowedDevOrigins: ['127.0.0.1', 'localhost'],
  async rewrites() {
    return [{
      source: '/api/v1/:path*',
      destination: `${resolveBackendInternalUrl()}/api/v1/:path*`,
    }]
  },
}

export default nextConfig
```

`frontend/vitest.config.ts` 在 `test` 中增加：

```typescript
environmentOptions: { jsdom: { url: 'http://localhost:3000/' } },
```

全部 Vitest/MSW 文件把 BASE 固定为 `http://localhost:3000/api/v1`；Playwright 文件使用同一绝对地址，以匹配 `baseURL` 的 `localhost:3000`。

- [ ] **Step 4: 创建开发模式覆盖**

`compose.dev.yml`：

```yaml
services:
  backend:
    volumes:
      - ./backend:/app/backend
      - ./scripts:/app/scripts
    command: ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]

  celery:
    volumes:
      - ./backend:/app/backend
      - ./scripts:/app/scripts
    develop:
      watch:
        - action: restart
          path: ./backend/app
        - action: restart
          path: ./scripts/zjw

  frontend:
    build:
      target: builder
    environment:
      NODE_ENV: development
      BACKEND_INTERNAL_URL: http://backend:8000
    volumes:
      - ./frontend:/app/frontend
      - frontend_node_modules:/app/frontend/node_modules
      - frontend_next:/app/frontend/.next
    command: ["npm", "run", "dev", "--", "--hostname", "0.0.0.0", "--port", "3000"]

volumes:
  frontend_node_modules:
  frontend_next:
```

- [ ] **Step 5: 验证同源测试和覆盖配置**

Run: `cd frontend && npm test -- tests/unit/runtime-routing.test.ts tests/unit/api.test.ts tests/unit/NewImportDialog.test.tsx tests/integration/new-import-flow.test.tsx`

Expected: PASS，网络 mock 命中 `localhost:3000/api/v1`。

Run: `docker compose --env-file .env.runtime -f compose.yml -f compose.dev.yml config --quiet`

Expected: 无输出，退出码为 0。

- [ ] **Step 6: 提交同源与热加载任务**

```bash
git add compose.dev.yml frontend/next.config.ts frontend/src/lib/api/client.ts frontend/vitest.config.ts frontend/tests
git commit -m "前端：使用同源 API 并提供热加载模式"
```

---

### Task 4: 提供服务生命周期与 WSL 自动恢复

**Files:**
- Create: `scripts/dev-services.sh`
- Create: `scripts/install-wsl-service.sh`
- Create: `scripts/tests/test_service_scripts.py`

- [ ] **Step 1: 写入失败的脚本契约测试**

```python
class ServiceScriptTests(unittest.TestCase):
    def test_shell_scripts_are_syntactically_valid(self):
        subprocess.run(["bash", "-n", "scripts/dev-services.sh"], cwd=ROOT, check=True)
        subprocess.run(["bash", "-n", "scripts/install-wsl-service.sh"], cwd=ROOT, check=True)

    def test_systemd_unit_uses_stable_start_and_non_destructive_stop(self):
        completed = subprocess.run(
            ["bash", "scripts/install-wsl-service.sh", "--print-unit"],
            cwd=ROOT,
            check=True,
            text=True,
            capture_output=True,
        )
        self.assertIn(f"ExecStart={ROOT}/scripts/dev-services.sh start", completed.stdout)
        self.assertIn(f"ExecStop={ROOT}/scripts/dev-services.sh stop", completed.stdout)
        self.assertIn("Restart=on-failure", completed.stdout)
        self.assertNotIn("down -v", completed.stdout)
```

- [ ] **Step 2: 运行测试并确认红灯**

Run: `python -m unittest scripts/tests/test_service_scripts.py -v`

Expected: FAIL，两个 shell 文件不存在。

- [ ] **Step 3: 实现统一服务脚本**

`scripts/dev-services.sh` 使用严格模式并固定 Compose 参数：

```bash
#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runtime_env="$repo_root/.env.runtime"
stable=(docker compose --env-file "$runtime_env" -f "$repo_root/compose.yml")
development=(docker compose --env-file "$runtime_env" -f "$repo_root/compose.yml" -f "$repo_root/compose.dev.yml")

initialize() {
  python "$repo_root/scripts/runtime_env.py" init --runtime "$runtime_env" --source "$repo_root/backend/.env"
}

case "${1:-status}" in
  start) initialize; "${stable[@]}" up -d --build ;;
  dev) initialize; "${development[@]}" up -d --build --watch ;;
  stop) "${development[@]}" down --remove-orphans ;;
  status) "${stable[@]}" ps ;;
  logs)
    shift
    if (($#)); then services=("$@"); else services=(backend celery frontend); fi
    "${stable[@]}" logs -f "${services[@]}"
    ;;
  configure-model)
    initialize
    shift
    "${stable[@]}" run --rm configure-model python -m app.cli configure-model "$@"
    ;;
  *) echo "usage: $0 {start|dev|stop|status|logs|configure-model}" >&2; exit 2 ;;
esac
```

`stop` 不带 `-v`，因此不会删除 PostgreSQL、Redis 或前端开发缓存卷。`start` 是默认稳定模式；`dev` 是显式热加载模式。

- [ ] **Step 4: 实现 systemd 用户服务安装器**

`scripts/install-wsl-service.sh` 支持 `--print-unit`，正常执行时原子写入 `$HOME/.config/systemd/user/math-agent-compose.service`。单元内容由 shell 在运行时展开真实 `repo_root`：

```bash
render_unit() {
  cat <<UNIT
[Unit]
Description=Math Agent stable Docker Compose stack
After=default.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$repo_root/scripts/dev-services.sh start
ExecStop=$repo_root/scripts/dev-services.sh stop
Restart=on-failure
RestartSec=15
TimeoutStartSec=0

[Install]
WantedBy=default.target
UNIT
}
```

安装器用 `repo_root` 的真实绝对路径替换上面的路径行，然后执行：

```bash
systemctl --user daemon-reload
systemctl --user enable --now math-agent-compose.service
loginctl enable-linger "$USER"
```

若 Docker daemon 暂不可用，`dev-services.sh start` 返回非零，systemd 按 `RestartSec=15` 重试；脚本自身不启动额外守护进程。

- [ ] **Step 5: 验证脚本测试**

Run: `python -m unittest scripts/tests/test_service_scripts.py -v`

Expected: PASS。

Run: `chmod +x scripts/dev-services.sh scripts/install-wsl-service.sh && ./scripts/dev-services.sh status`

Expected: 输出当前 Compose 服务状态，不修改数据卷。

- [ ] **Step 6: 提交服务脚本**

```bash
git add scripts/dev-services.sh scripts/install-wsl-service.sh scripts/tests/test_service_scripts.py
git commit -m "运行：增加 WSL 服务生命周期与自动恢复"
```

---

### Task 5: 初始化临时硅基流动 Embedding

**Files:**
- Create: `backend/app/services/settings/runtime_model.py`
- Create: `backend/app/cli.py`
- Create: `backend/tests/test_runtime_model_config.py`
- Modify: `backend/app/config.py`
- Modify: `compose.yml`

- [ ] **Step 1: 写入失败的运行时模型测试**

```python
@pytest.mark.asyncio
async def test_existing_active_binding_wins_without_network_or_database_changes(
    active_embedding_binding,
):
    gateway = SuccessfulEmbeddingGateway()
    async with TestSessionLocal() as session:
        result = await configure_temporary_embedding(
            session,
            api_key="temporary-key-123",
            gateway=gateway,
        )
    assert result.status == "database_binding_preserved"
    assert result.binding_id == active_embedding_binding
    assert gateway.calls == 0


@pytest.mark.asyncio
async def test_empty_database_creates_tests_and_activates_temporary_binding(
    clean_business_tables,
    monkeypatch,
):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    async with TestSessionLocal() as session:
        result = await configure_temporary_embedding(
            session,
            api_key="temporary-key-123",
            gateway=SuccessfulEmbeddingGateway(),
        )
        binding = await session.get(ModelBinding, result.binding_id)
        provider = await session.get(ModelProvider, binding.provider_id)
        audits = list(await session.scalars(select(AuditEvent)))
    assert result.status == "temporary_binding_activated"
    assert binding.status is ModelBindingStatus.active
    assert binding.model_name == "Qwen/Qwen3-Embedding-8B"
    assert binding.parameters["dimension"] == 1024
    assert provider.display_name == "本地临时硅基流动"
    assert "temporary-key-123" not in json.dumps([event.evidence for event in audits], ensure_ascii=False)


@pytest.mark.asyncio
async def test_replace_key_only_updates_named_temporary_provider(clean_business_tables, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    gateway = SuccessfulEmbeddingGateway()
    actor = Identity(user_id=RUNTIME_ADMIN_ID, role=UserRole.admin)
    async with TestSessionLocal() as session:
        temporary = await create_model_provider(
            session,
            body=ModelProviderCreate(
                name="本地临时硅基流动",
                provider_type="siliconflow",
                api_url="https://api.siliconflow.cn/v1",
                api_key="original-key-123",
            ),
            actor=actor,
            gateway=gateway,
        )
        unrelated = await create_model_provider(
            session,
            body=ModelProviderCreate(
                name="管理员服务商",
                provider_type="siliconflow",
                api_url="https://api.siliconflow.cn/v1",
                api_key="unrelated-key-123",
            ),
            actor=actor,
            gateway=gateway,
        )
        await session.commit()
        result = await replace_temporary_provider_key(
            session,
            api_key="replacement-key-456",
            gateway=gateway,
        )
        temporary_row = await session.get(ModelProvider, temporary.id)
        unrelated_row = await session.get(ModelProvider, unrelated.id)
        revision_count = await session.scalar(select(func.count()).select_from(
            ModelProviderRevision
        ).where(ModelProviderRevision.provider_id == temporary.id))
    assert result.status == "temporary_key_replaced"
    assert temporary_row.version == 2
    assert unrelated_row.version == 1
    assert revision_count == 2
```

测试中的 gateway 使用完整成功探针，不访问网络：

```python
class SuccessfulEmbeddingGateway:
    def __init__(self):
        self.calls = 0

    async def resolve_target(self, api_url):
        self.calls += 1
        return object()

    async def probe(self, **kwargs):
        self.calls += 1
        return ProviderConnectionProbe(
            status="success",
            latency_ms=1,
            tested_at=datetime.now(timezone.utc),
            response_model="Qwen/Qwen3-Embedding-8B",
        )

    async def probe_embedding(self, **kwargs):
        self.calls += 1
        return ProviderConnectionProbe(
            status="success",
            latency_ms=1,
            tested_at=datetime.now(timezone.utc),
            response_model="Qwen/Qwen3-Embedding-8B",
        )
```

- [ ] **Step 2: 运行模型测试并确认红灯**

Run: `cd backend && python -m pytest tests/test_runtime_model_config.py -q`

Expected: FAIL，提示 `runtime_model` 不存在。

- [ ] **Step 3: 增加运行配置字段**

`backend/app/config.py` 增加：

```python
SILICONFLOW_API_KEY: str = ""
TEMPORARY_EMBEDDING_PROVIDER_NAME: str = "本地临时硅基流动"
TEMPORARY_EMBEDDING_API_URL: str = "https://api.siliconflow.cn/v1"
TEMPORARY_EMBEDDING_MODEL: str = "Qwen/Qwen3-Embedding-8B"
```

- [ ] **Step 4: 实现数据库优先的模型初始化**

`backend/app/services/settings/runtime_model.py` 的公开接口：

```python
@dataclass(frozen=True)
class RuntimeModelResult:
    status: Literal[
        "database_binding_preserved",
        "temporary_binding_activated",
        "temporary_key_replaced",
    ]
    provider_id: uuid.UUID
    binding_id: uuid.UUID | None


async def configure_temporary_embedding(
    db: AsyncSession,
    *,
    api_key: str,
    gateway: ModelProviderHttpGateway | None = None,
) -> RuntimeModelResult:
    actor = Identity(user_id=RUNTIME_ADMIN_ID, role=UserRole.admin)
    active = await db.scalar(select(ModelBinding).where(
        ModelBinding.purpose == "question_embedding",
        ModelBinding.status == ModelBindingStatus.active,
    ))
    if active is not None:
        return RuntimeModelResult("database_binding_preserved", active.provider_id, active.id)
    if settings.ENV.strip().lower() == "production":
        raise RuntimeError("temporary embedding bootstrap is disabled in production")
    if not api_key.strip():
        raise RuntimeError("SILICONFLOW_API_KEY is required when no active embedding binding exists")

    provider = await _get_or_create_temporary_provider(db, api_key, actor, gateway)
    draft = await create_question_embedding_draft(
        db,
        body=QuestionEmbeddingDraftCreate(provider_id=provider.id),
        actor=actor,
    )
    await db.commit()
    ready = await test_model_binding(
        db,
        binding_id=draft.id,
        expected_version=draft.config_version,
        actor=actor,
        gateway=gateway or get_model_http_gateway(),
    )
    if ready.status != ModelBindingStatus.ready.value:
        raise RuntimeError("temporary embedding binding test failed")
    await db.run_sync(lambda sync_db: create_embedding_rebuild(
        sync_db,
        ready.id,
        expected_version=ready.config_version,
        actor=actor,
    ))
    return RuntimeModelResult("temporary_binding_activated", provider.id, ready.id)
```

`replace_temporary_provider_key()` 必须先按 `display_name == settings.TEMPORARY_EMBEDDING_PROVIDER_NAME` 查询唯一服务商，再调用 `update_model_provider()`，请求体固定为：

```python
ModelProviderUpdate(
    version=provider.version,
    api_key=api_key,
    replace_api_key=True,
    confirm_replace_api_key=True,
)
```

不允许按 provider type 批量替换，也不修改其他管理员创建的服务商。

- [ ] **Step 5: 增加无密钥输出的 CLI**

`backend/app/cli.py` 支持：

```bash
python -m app.cli configure-model
python -m app.cli configure-model --replace-temporary-key
```

CLI 使用 `AsyncSessionLocal`，正常只输出三个中文状态之一：`数据库已有生效配置，保持不变`、`临时题目向量配置已激活`、`临时服务商密钥已替换`；异常输出稳定错误类型，不输出 API key、Fernet key、数据库 URL 或第三方原始响应。

- [ ] **Step 6: 验证定向模型测试和 Compose 命令**

Run: `cd backend && python -m pytest tests/test_runtime_model_config.py tests/test_settings_api.py -q`

Expected: PASS。

Run: `docker compose --env-file .env.runtime -f compose.yml config --quiet`

Expected: PASS，`configure-model` 位于 `migrate` 之后、`backend/celery` 之前。

- [ ] **Step 7: 提交临时模型初始化**

```bash
git add backend/app/config.py backend/app/cli.py backend/app/services/settings/runtime_model.py backend/tests/test_runtime_model_config.py compose.yml
git commit -m "模型：初始化临时硅基流动题目向量配置"
```

---

### Task 6: 冻结组卷网批次限制策略

**Files:**
- Modify: `backend/app/api/imports.py`
- Modify: `backend/app/services/imports/submission.py`
- Modify: `backend/tests/test_import_zjw_api.py`

- [ ] **Step 1: 写入失败的批次策略测试**

```python
@pytest.mark.asyncio
async def test_zjw_batch_persists_acceptance_limits_and_audits_policy(
    unauthenticated_client,
    db_session,
):
    _override_dispatcher(CommitCheckingDispatcher())
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={
            "urls": ["https://zujuan.xkw.com/gzsx/shijuan/jdcs/a310000y2026"],
            "subject": "math",
            "auto_paginate": True,
            "max_pages": 2,
            "max_new_papers": 3,
            "request_interval_min_seconds": 10,
            "request_interval_max_seconds": 20,
        },
    )
    assert response.status_code == 202
    batch = await db_session.get(ImportBatch, response.json()["batch_id"])
    assert batch.input_payload["max_pages"] == 2
    assert batch.input_payload["max_new_papers"] == 3
    assert batch.input_payload["request_interval_seconds"] == {"min": 10.0, "max": 20.0}
    audit = await db_session.scalar(select(AuditEvent).where(
        AuditEvent.entity_id == batch.id,
        AuditEvent.action == "import.zjw_batch_created",
    ))
    assert audit.evidence["limits"] == {
        "max_pages": 2,
        "max_new_papers": 3,
        "request_interval_seconds": {"min": 10.0, "max": 20.0},
    }


@pytest.mark.asyncio
async def test_zjw_batch_rejects_reversed_interval_without_writing_batch(
    unauthenticated_client,
    db_session,
):
    before_count = await db_session.scalar(select(func.count()).select_from(ImportBatch))
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={
            "urls": [DETAIL_URL],
            "request_interval_min_seconds": 20,
            "request_interval_max_seconds": 10,
        },
    )
    after_count = await db_session.scalar(select(func.count()).select_from(ImportBatch))
    assert response.status_code == 422
    assert after_count == before_count
```

- [ ] **Step 2: 运行 API 测试并确认红灯**

Run: `cd backend && python -m pytest tests/test_import_zjw_api.py -q`

Expected: FAIL，新字段被 Pydantic 忽略或未写入批次。

- [ ] **Step 3: 扩展并严格校验请求模型**

`ZjwBatchRequest` 增加：

```python
max_pages: int = Field(default=1_000, ge=1, le=1_000, strict=True)
max_new_papers: int = Field(default=20_000, ge=1, le=20_000, strict=True)
request_interval_min_seconds: float = Field(default=5.0, ge=0, le=60)
request_interval_max_seconds: float = Field(default=10.0, ge=0, le=60)

@model_validator(mode="after")
def validate_interval(self):
    if self.request_interval_max_seconds < self.request_interval_min_seconds:
        raise ValueError("request_interval_max_seconds must be at least request_interval_min_seconds")
    return self
```

请求模型增加 `model_config = ConfigDict(extra="forbid")`，避免拼错限制字段后静默使用默认值。

- [ ] **Step 4: 保存规范化策略和审计证据**

`create_zjw_batch()` 增加四个参数并把 payload 固定为：

```python
input_payload={
    "urls": payload_urls,
    "subject": raw_subject,
    "normalized_subject": normalized_subject,
    "auto_paginate": auto_paginate,
    "max_pages": max_pages,
    "max_new_papers": max_new_papers,
    "request_interval_seconds": {
        "min": float(request_interval_min_seconds),
        "max": float(request_interval_max_seconds),
    },
}
```

`import.zjw_batch_created` 的 `evidence.limits` 保存相同结构；不保存请求头、Cookie、Authorization 或 URL 查询中的敏感字段。

- [ ] **Step 5: 验证 API 测试**

Run: `cd backend && python -m pytest tests/test_import_zjw_api.py -q`

Expected: PASS。

- [ ] **Step 6: 提交批次策略**

```bash
git add backend/app/api/imports.py backend/app/services/imports/submission.py backend/tests/test_import_zjw_api.py
git commit -m "采集：保存组卷网批次限制与审计证据"
```

---

### Task 7: 有限扫描、停止新增并派发导入

**Files:**
- Modify: `backend/app/services/imports/submission.py`
- Modify: `backend/app/tasks/discovery_tasks.py`
- Modify: `backend/tests/test_discovery_tasks.py`

- [ ] **Step 1: 写入失败的两页三张闭环测试**

```python
@pytest.mark.asyncio
async def test_worker_scans_two_pages_creates_only_three_and_dispatches_after_commit(
    setup_database,
    monkeypatch,
):
    detail_3 = "https://zujuan.xkw.com/gzsx/shijuan/960003p1.html"
    detail_4 = "https://zujuan.xkw.com/gzsx/shijuan/960004p1.html"
    list_3 = "https://zujuan.xkw.com/gzsx/shijuan/?worker=3"
    batch_id = await _create_batch(
        [LIST_1],
        max_pages=2,
        max_new_papers=3,
        interval={"min": 10.0, "max": 20.0},
    )
    fetcher = FakeFetcher({
        LIST_1: _page_many([DETAIL_1, DETAIL_2], LIST_2),
        LIST_2: _page_many([DETAIL_2, detail_3, detail_4], list_3),
    })
    sleeps = []
    dispatched = []
    monkeypatch.setattr(dispatch_import_job, "delay", lambda job_id: dispatched.append(job_id))

    await run_zjw_discovery_worker(
        batch_id,
        fetch=fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda seconds: sleeps.append(seconds),
        random_wait=lambda: 12.0,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        jobs = list(await session.scalars(select(ImportJob).where(
            ImportJob.batch_id == batch_id,
            ImportJob.status == ImportJobStatus.queued,
        )))
    assert batch.discovery_status is ImportBatchDiscoveryStatus.completed
    assert batch.pages_scanned == 2
    assert batch.created_count == 3
    assert batch.discovered_count == 4
    assert fetcher.calls == [LIST_1, LIST_2]
    assert sleeps == [12.0]
    assert sorted(dispatched) == sorted(str(job.id) for job in jobs)
    assert all(job.stage_inputs["source_request_policy"] == {"min_seconds": 10.0, "max_seconds": 20.0} for job in jobs)
```

测试文件同时增加以下页面构造器，并扩展 `_create_batch()` 把四个策略值写入 `input_payload`：

```python
def _page_many(details: list[str], next_url: str | None = None) -> str:
    detail_links = "".join(f'<a href="{detail}">任务试卷</a>' for detail in details)
    next_link = f'<a rel="next" href="{next_url}">下一页</a>' if next_url else ""
    return f"<html><body>{detail_links}{next_link}</body></html>"
```

现有 HTTP 状态参数测试增加 timeout case；验证码、重复页指纹和下一页循环继续断言 `paused`，且同一详情跨页只创建并派发一次。

worker 超时测试使用明确异常并验证没有第二次 fetch：

```python
@pytest.mark.asyncio
async def test_worker_timeout_pauses_without_retrying(setup_database):
    batch_id = await _create_batch([LIST_1])
    request = httpx.Request("GET", LIST_1)
    fetcher = FakeFetcher({LIST_1: httpx.ReadTimeout("slow", request=request)})

    await run_zjw_discovery_worker(
        batch_id,
        fetch=fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
    assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
    assert batch.error_summary["reason"] == "fetch_timeout"
    assert fetcher.calls == [LIST_1]
```

- [ ] **Step 2: 运行 worker 测试并确认红灯**

Run: `cd backend && python -m pytest tests/test_discovery_tasks.py -q`

Expected: FAIL，当前 worker 使用全局 1000/20000、5–10 秒且没有派发新导入 job。

- [ ] **Step 3: 返回持久化摘要和创建 job id**

`backend/app/services/imports/submission.py` 增加：

```python
@dataclass(frozen=True)
class ZjwPersistResult:
    created: int
    skipped: int
    already_recorded: int
    limited: int
    created_job_ids: tuple[uuid.UUID, ...]
```

`persist_zjw_discovered_papers()` 接受 `new_paper_budget: int` 和 `source_request_policy: Mapping[str, float]`。循环规则固定为：先判断本批次已记录，再判断全库重复；只有非重复新试卷才消耗 budget。budget 为 0 时返回 `limited`，不创建 `Paper` 或 `ImportJob`；重复试卷仍创建 `skipped_duplicate` 记录。新 job 的 `stage_inputs` 增加：

```python
"source_request_policy": {
    "min_seconds": float(source_request_policy["min"]),
    "max_seconds": float(source_request_policy["max"]),
},
```

- [ ] **Step 4: 按批次策略运行 worker**

`backend/app/tasks/discovery_tasks.py` 增加不可变策略：

```python
@dataclass(frozen=True)
class DiscoveryPolicy:
    max_pages: int
    max_new_papers: int
    interval_min_seconds: float
    interval_max_seconds: float


def _policy(payload: dict) -> DiscoveryPolicy:
    interval = payload.get("request_interval_seconds") or {}
    interval_min = min(60.0, max(0.0, float(interval.get("min", 5.0))))
    interval_max = min(
        60.0,
        max(interval_min, float(interval.get("max", 10.0))),
    )
    return DiscoveryPolicy(
        max_pages=min(MAX_PAGES, max(1, int(payload.get("max_pages", MAX_PAGES)))),
        max_new_papers=min(MAX_DETAILS, max(1, int(payload.get("max_new_papers", MAX_DETAILS)))),
        interval_min_seconds=interval_min,
        interval_max_seconds=interval_max,
    )
```

worker 使用 `random.uniform(policy.interval_min_seconds, policy.interval_max_seconds)`。每页计数按 `created + skipped + limited` 增加 `discovered_count`，只按 `created` 增加 `created_count`，只按 `skipped` 增加 `duplicate_skipped_count`。每次页面事务后，把 `ZjwPersistResult.created_job_ids` 返回 worker；事务退出并提交后才逐个调用 `dispatch_import_job.delay(str(job_id))`。

达到 `policy.max_new_papers` 后继续读取和解析页面，但不再创建新试卷；达到 `policy.max_pages` 后以 `completed` 正常结束并追加 `import.zjw_discovery_limited_completed` 审计，不使用 `page_limit_reached` 错误。全局 `MAX_PAGES/MAX_DETAILS` 仍作为异常保护上限。

HTTP 403/429、解析出的限制页、`httpx.TimeoutException`、重复页面和下一页循环统一调用 `_pause_restricted()` 或 `_mark_terminal(status=ImportBatchDiscoveryStatus.paused)`，返回后不进行第二次 fetch。

- [ ] **Step 5: 验证 discovery 定向测试**

Run: `cd backend && python -m pytest tests/test_discovery_tasks.py tests/test_zjw_discovery.py tests/test_import_zjw_api.py -q`

Expected: PASS；两页测试只睡眠一次、创建三张、派发三次并正常完成。

- [ ] **Step 6: 提交有限发现任务**

```bash
git add backend/app/services/imports/submission.py backend/app/tasks/discovery_tasks.py backend/tests/test_discovery_tasks.py
git commit -m "采集：限制组卷网扫描并派发新试卷导入"
```

---

### Task 8: 限速详情访问并停止受限任务

**Files:**
- Modify: `backend/app/services/imports/stages/prepare_pdf.py`
- Modify: `backend/tests/test_prepare_pdf_stage.py`

- [ ] **Step 1: 写入失败的详情等待和限制测试**

```python
def test_zjw_detail_waits_with_batch_policy_before_fetch(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    events = []
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/81001p1.html"
    valid_html = (
        '<html><head><link rel="canonical" href="' + source_url + '">'
        '<title>详情限速试卷</title></head><body>完整页面试卷</body></html>'
    )
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 81001",
            source_external_id="81001",
            source_url=source_url,
            canonical_url=source_url,
        )
        job.stage_inputs = {
            "source_request_policy": {"min_seconds": 10.0, "max_seconds": 20.0},
        }
        session.commit()
        prepare_standard_pdf(
            session,
            job.id,
            fetcher=OrderedFetcher(events, valid_html),
            renderer=FakeRenderer(),
            sleeper=lambda seconds: events.append(("sleep", seconds)),
            random_wait=lambda low, high: 13.0,
        )
    assert events[:2] == [("sleep", 13.0), ("fetch", source_url)]


@pytest.mark.parametrize(
    ("kind", "status_code", "code", "reason"),
    [
        ("http", 403, "ZJW_ACCESS_RESTRICTED", "access_restricted"),
        ("http", 429, "ZJW_RATE_LIMITED", "rate_limited"),
        ("timeout", None, "ZJW_FETCH_TIMEOUT", "fetch_timeout"),
    ],
)
def test_zjw_restriction_is_non_retryable_and_pauses_batch(
    sync_session_factory,
    tmp_path,
    monkeypatch,
    kind,
    status_code,
    code,
    reason,
):
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/82001p1.html"
    request = httpx.Request("GET", source_url)
    error = (
        httpx.HTTPStatusError(
            "blocked",
            request=request,
            response=httpx.Response(status_code, request=request),
        )
        if kind == "http"
        else httpx.ReadTimeout("slow", request=request)
    )
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 82001",
            source_external_id="82001",
            source_url=source_url,
            canonical_url=source_url,
        )
        batch = session.get(ImportBatch, job.batch_id)
        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=RaisingFetcher(error),
                renderer=FakeRenderer(),
                sleeper=lambda _: None,
            )
        assert raised.value.code == code
        assert raised.value.retryable is False
        session.refresh(job)
        session.refresh(batch)
        assert job.error_detail["retryable"] is False
        assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
        assert batch.error_summary["reason"] == reason
```

测试辅助 fetcher 使用明确事件和异常：

```python
class OrderedFetcher:
    def __init__(self, events, html):
        self.events = events
        self.html = html

    async def __call__(self, url):
        self.events.append(("fetch", url))
        return FetchedHtml(url=url, html=self.html, status_code=200, headers={})


class RaisingFetcher:
    def __init__(self, error):
        self.error = error

    async def __call__(self, url):
        raise self.error
```

- [ ] **Step 2: 运行准备阶段测试并确认红灯**

Run: `cd backend && python -m pytest tests/test_prepare_pdf_stage.py -q`

Expected: FAIL，详情 fetch 前没有等待，限制错误仍被折叠为可重试 `ZJW_FETCH_FAILED`。

- [ ] **Step 3: 把批次策略冻结到 prepare snapshot**

`_AttemptSnapshot` 增加：

```python
request_interval_min_seconds: float | None
request_interval_max_seconds: float | None
```

`_claim_prepare_attempt()` 只接受 `job.stage_inputs["source_request_policy"]` 中 0–60 且 `max >= min` 的数值；无该字段的旧 job 使用 `None`，不额外睡眠。

`prepare_standard_pdf()` 增加可注入参数：

```python
sleeper: Callable[[float], None] = time.sleep,
random_wait: Callable[[float, float], float] = random.uniform,
```

仅在需要新抓取来源 HTML 时执行：先检查取消，按策略计算 delay，调用 sleeper，再检查取消，最后调用 fetcher。复用已保存 `source_html` 时不等待、不访问网站。

- [ ] **Step 4: 精确映射限制错误并暂停批次**

`_run_fetch()` 映射：

```python
except httpx.HTTPStatusError as exc:
    mapped = {
        401: ("ZJW_LOGIN_REQUIRED", "组卷网页面需要登录", "login_required"),
        403: ("ZJW_ACCESS_RESTRICTED", "组卷网页面访问受限", "access_restricted"),
        429: ("ZJW_RATE_LIMITED", "组卷网页面访问频率受限", "rate_limited"),
    }.get(exc.response.status_code)
    if mapped:
        raise ImportStageError(mapped[0], mapped[1], retryable=False) from exc
    raise ImportStageError("ZJW_FETCH_FAILED", "组卷网页面抓取失败") from exc
except httpx.TimeoutException as exc:
    raise ImportStageError("ZJW_FETCH_TIMEOUT", "组卷网页面访问超时", retryable=False) from exc
```

`_fail_attempt_if_current()` 对上述四个错误和 HTML 验证出的验证码/访问限制调用同步 `_pause_zjw_batch()`：只在批次尚未 paused/cancelled 时增加 `restricted_count`，写入 `error_summary.reason`，清除 lease/run token，并追加 `import.zjw_discovery_paused` 审计。错误和审计不得保存异常字符串、URL 查询、响应正文或请求头。

- [ ] **Step 5: 验证详情与安全定向测试**

Run: `cd backend && python -m pytest tests/test_prepare_pdf_stage.py tests/test_zjw_collector.py tests/test_security.py -q`

Expected: PASS，403/429/超时只访问一次，job 标记不可自动重试，批次进入 paused。

- [ ] **Step 6: 提交详情限速任务**

```bash
git add backend/app/services/imports/stages/prepare_pdf.py backend/tests/test_prepare_pdf_stage.py
git commit -m "采集：限速组卷网详情访问并暂停受限批次"
```

---

### Task 9: 验证稳定模式、热加载和 systemd

**Files:**
- Create: `docs/guides/WSL-Compose运行指南.md`
- Modify: `README.md`
- Modify: `docs/guides/前后端联调测试指南.md`

- [ ] **Step 1: 启动稳定模式并等待健康**

Run:

```bash
./scripts/dev-services.sh stop || true
./scripts/dev-services.sh start
docker compose --env-file .env.runtime -f compose.yml ps
curl --fail --silent http://127.0.0.1:8000/api/v1/health
curl --fail --silent --head http://127.0.0.1:3000/imports
curl --fail --silent http://127.0.0.1:3000/api/v1/health
```

Expected: `db`、`redis`、`backend`、`celery`、`frontend` 为 running/healthy；迁移和模型初始化为 exited 0；两个 health 请求成功，同源代理返回 `{"status":"ok"}`。

- [ ] **Step 2: 验证容器重启与数据保持**

Run:

```bash
before="$(docker compose --env-file .env.runtime -f compose.yml exec -T db sh -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "select count(*) from alembic_version"')"
docker compose --env-file .env.runtime -f compose.yml restart backend celery frontend
sleep 15
after="$(docker compose --env-file .env.runtime -f compose.yml exec -T db sh -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "select count(*) from alembic_version"')"
test "$before" = "$after"
curl --fail --silent http://127.0.0.1:3000/api/v1/health
```

Expected: 重启后 API 恢复，迁移记录数量不变，数据卷未删除。

- [ ] **Step 3: 验证显式热加载并恢复稳定模式**

Run:

```bash
./scripts/dev-services.sh dev
docker compose --env-file .env.runtime -f compose.yml -f compose.dev.yml ps
curl --fail --silent http://127.0.0.1:3000/api/v1/health
./scripts/dev-services.sh stop
./scripts/dev-services.sh start
```

Expected: dev 模式后端命令含 `--reload`、前端命令含 `next dev`；恢复后稳定模式前端由 `node server.js` 运行。

- [ ] **Step 4: 安装并验证 systemd 用户服务**

Run:

```bash
./scripts/install-wsl-service.sh
systemctl --user is-enabled math-agent-compose.service
systemctl --user restart math-agent-compose.service
systemctl --user --no-pager status math-agent-compose.service
loginctl show-user "$USER" -p Linger
```

Expected: 单元为 enabled/active exited，`Linger=yes`，Compose 稳定栈处于 healthy。

- [ ] **Step 5: 核对局域网入口**

Run:

```bash
lan_ip="$(hostname -I | awk '{print $1}')"
printf '局域网入口：http://%s:3000/imports\n' "$lan_ip"
curl --fail --silent --head "http://$lan_ip:3000/imports"
```

Expected: 输出具体 IP + 3000 端口，局域网地址返回 HTTP 200。

- [ ] **Step 6: 更新运行文档**

`docs/guides/WSL-Compose运行指南.md` 按以下固定章节编写：

1. `./scripts/dev-services.sh start` 默认稳定模式。
2. `dev/stop/status/logs` 命令和不删除卷的说明。
3. `.env.runtime` 的生成来源、600 权限和禁止提交规则。
4. `configure-model --replace-temporary-key` 的显式替换流程。
5. systemd 安装、禁用和日志 `journalctl --user -u math-agent-compose.service`。
6. 局域网 `http://<WSL-IP>:3000` 与本机 `http://127.0.0.1:3000`。
7. Compose 数据卷、`backend/storage` 和旧 55432/6380 容器不自动清理的边界。

README 与联调指南把 WSL 默认命令指向该指南；其他平台保留手工启动说明，不再维护专用 Windows 启动脚本。

- [ ] **Step 7: 提交运行文档**

```bash
git add README.md docs/guides/WSL-Compose运行指南.md docs/guides/前后端联调测试指南.md
git commit -m "文档：补充 WSL Compose 运行与联调指南"
```

---

### Task 10: 完成真实外部服务联调

**Files:**
- Modify: `docs/reports/集成测试记录.md`

- [ ] **Step 1: 核对运行密钥只存在于未跟踪文件**

Run:

```bash
python - <<'PY'
from pathlib import Path
from scripts.runtime_env import parse_env_file

values = parse_env_file(Path(".env.runtime"))
required = ("MINERU_TOKEN", "SILICONFLOW_API_KEY")
raise SystemExit(0 if all(values.get(name, "").strip() for name in required) else 1)
PY
git check-ignore .env.runtime
test -z "$(git status --short -- .env.runtime)"
```

Expected: 两个值存在，检查脚本无输出，`.env.runtime` 被忽略且不出现在 Git 状态。

- [ ] **Step 2: 真实验证硅基流动 1024 维配置**

Run:

```bash
./scripts/dev-services.sh configure-model
curl --fail --silent http://127.0.0.1:3000/api/v1/settings/model-bindings | jq '.[] | select(.purpose == "question_embedding") | .active | {model_name, dimension: .parameters.dimension, status}'
```

Expected: 输出 `Qwen/Qwen3-Embedding-8B`、`1024`、`active`。首次空库命令完成一次真实 Embedding 连接测试；已有 active 配置时输出“数据库已有生效配置，保持不变”且不重复调用外部服务。

- [ ] **Step 3: 提交受限真实组卷网批次**

Run:

```bash
response_file="$(mktemp)"
curl --fail --silent \
  -X POST http://127.0.0.1:3000/api/v1/imports/zjw-batches \
  -H 'Content-Type: application/json' \
  --data '{
    "urls": ["https://zujuan.xkw.com/gzsx/shijuan/jdcs/a310000y2026"],
    "subject": "math",
    "auto_paginate": true,
    "max_pages": 2,
    "max_new_papers": 3,
    "request_interval_min_seconds": 10,
    "request_interval_max_seconds": 20
  }' | tee "$response_file"
batch_id="$(jq -r '.batch_id' "$response_file")"
test "$batch_id" != null
```

Expected: HTTP 202，batch 初始状态为 pending/running。若遇到 403、429、验证码、访问限制或超时，立即停止本步骤，不再次提交批次；记录 batch id、暂停原因和扫描页数。

- [ ] **Step 4: 轮询批次和导入任务**

Run:

```bash
while true; do
  payload="$(curl --fail --silent "http://127.0.0.1:3000/api/v1/imports/batches/$batch_id")"
  printf '%s\n' "$payload" | jq '{status, scanned_pages, discovered, new, skipped, restricted, reason}'
  status="$(printf '%s' "$payload" | jq -r '.status')"
  case "$status" in completed|paused|failed|cancelled) break ;; esac
  sleep 5
done
test "$status" = completed
test "$(printf '%s' "$payload" | jq -r '.scanned_pages')" -eq 2
test "$(printf '%s' "$payload" | jq -r '.new')" -le 3
```

Expected: 正常情况扫描两页后 completed，新试卷不超过三张；受限情况按 Step 3 停止，不自动重试。

- [ ] **Step 5: 等待至少一张试卷形成正式题**

Run:

```bash
deadline=$((SECONDS + 1800))
while (( SECONDS < deadline )); do
  jobs="$(curl --fail --silent 'http://127.0.0.1:3000/api/v1/imports?page=1&page_size=100&source=zjw')"
  succeeded_job_id="$(printf '%s' "$jobs" | jq -r --arg batch "$batch_id" '.items[] | select(.batch_id == $batch and .status == "succeeded") | .id' | head -1)"
  test -n "$succeeded_job_id" && break
  failed="$(printf '%s' "$jobs" | jq -r --arg batch "$batch_id" '.items[] | select(.batch_id == $batch and .status == "failed") | [.id,.stage,.error_code] | @tsv' | head -1)"
  test -z "$failed" || { printf '真实导入失败：%s\n' "$failed" >&2; exit 1; }
  sleep 10
done
test -n "$succeeded_job_id"
paper_id="$(printf '%s' "$jobs" | jq -r --arg id "$succeeded_job_id" '.items[] | select(.id == $id) | .paper_id')"
```

Expected: 30 分钟内至少一个 job succeeded；任何 MinerU、Embedding 或站点失败都终止等待并保留真实错误，不自动点击重试。

- [ ] **Step 6: 查询最终数据和前端交付证据**

Run:

```bash
docker compose --env-file .env.runtime -f compose.yml exec -T db \
  psql -U postgres -d questionbank -v ON_ERROR_STOP=1 -Atc "
    select p.id, p.paper_title, p.original_filename, p.exam_year, p.region, p.exam_type,
           count(distinct pq.question_id)
    from papers p
    left join paper_questions pq on pq.paper_id = p.id
    where p.id = '$paper_id'::uuid
    group by p.id;
    select min(qe.embedding_dimension), max(qe.embedding_dimension), count(*)
    from question_embeddings qe
    join paper_questions pq on pq.question_id = qe.question_id
    where pq.paper_id = '$paper_id'::uuid;
  "
curl --fail --silent --head "http://127.0.0.1:3000/papers/$paper_id"
curl --fail --silent --head http://127.0.0.1:3000/questions
curl --fail --silent --head http://127.0.0.1:3000/reviews
curl --fail --silent --head http://127.0.0.1:3000/settings/models

question_count="$(docker compose --env-file .env.runtime -f compose.yml exec -T db \
  psql -U postgres -d questionbank -Atc "select count(*) from paper_questions where paper_id = '$paper_id'::uuid")"
dimension="$(docker compose --env-file .env.runtime -f compose.yml exec -T db \
  psql -U postgres -d questionbank -Atc "
    select min(qe.embedding_dimension)
    from question_embeddings qe
    join paper_questions pq on pq.question_id = qe.question_id
    where pq.paper_id = '$paper_id'::uuid")"
test "$question_count" -gt 0
test "$dimension" -eq 1024
```

Expected: 试卷有标准文件名和可识别来源字段；至少一个正式题关系；向量维度 min/max 均为 1024；四个页面返回 200。没有出现的审核等级如实记录，不制造测试数据。

- [ ] **Step 7: 追加真实联调报告并提交**

报告新增 `2026-07-14 共享题库 V1 运行闭环` 章节，包含：commit、Compose 服务、局域网入口、模型名称与维度、batch/job/paper/question id、两页/三张计数、各阶段结果、页面与控制台结果、未覆盖项、外部失败事实。报告不得包含 `.env.runtime` 内容、API key 掩码之外字符、Authorization、第三方原始响应或完整 Cookie。

```bash
git add docs/reports/集成测试记录.md
git commit -m "测试：记录共享题库真实运行闭环"
```

---

### Task 11: 运行最终门禁、审查并推送 main

**Files:**
- Verify only; findings within V1 scope are fixed in their owning files and committed separately.

- [ ] **Step 1: 运行后端质量门禁**

Run:

```bash
cd backend
ruff check app/
python -m pytest tests/
alembic upgrade head
```

Expected: Ruff 0 errors，pytest 全部通过，Alembic 位于 head。

- [ ] **Step 2: 运行前端质量门禁**

Run:

```bash
cd frontend
npm run lint
npm test
npm run build
npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts
```

Expected: lint、Vitest、build、Playwright 全部通过。

- [ ] **Step 3: 运行 Compose 和安全门禁**

Run:

```bash
python -m unittest discover -s scripts/tests -p 'test_*.py' -v
docker compose --env-file .env.runtime -f compose.yml config --quiet
docker compose --env-file .env.runtime -f compose.yml -f compose.dev.yml config --quiet
git diff --check origin/main...HEAD
git status --short
git ls-files | rg '(^|/)(\.env\.runtime|storage/|node_modules/|\.next/)' && exit 1 || true
git grep -n -I -E 'MINERU_TOKEN=.+|SILICONFLOW_API_KEY=.+|sk-[A-Za-z0-9_-]{16,}' -- ':!*.example' ':!docs/reports/集成测试记录.md' && exit 1 || true
```

Expected: 全部脚本测试和 Compose 解析通过；Git 不跟踪运行密钥或数据产物；敏感值扫描无命中。`git status` 只允许保留用户原有未跟踪 `.codex/hooks.json` 和 `.codex/hooks/block-dangerous.ps1`。

- [ ] **Step 4: 执行一次综合代码审查**

使用 `superpowers:requesting-code-review`，只审查：批准设计覆盖、主流程正确性、密钥/鉴权/SSRF/文件路径直接风险、测试缺口。按照 `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`，极端并发、未来监控、长期密钥轮换和非支持环境不阻塞 V1；发现阻塞问题时在原上下文修复、运行对应定向测试并单独提交。

- [ ] **Step 5: 完成前验证和分支收尾**

使用 `superpowers:verification-before-completion` 复核本任务全部命令的最新输出，再使用 `superpowers:finishing-a-development-branch` 把 `codex/question-bank-v1-operational-closure` 合并到本地 `main`。不得删除两个未跟踪 `.codex` 文件。

- [ ] **Step 6: 安全同步并普通推送 main**

Run:

```bash
git config --global --unset-all credential.https://github.com.helper || true
git config --global credential.https://github.com.helper '!"/mnt/c/Program Files/GitHub CLI/gh.exe" auth git-credential'
'/mnt/c/Program Files/GitHub CLI/gh.exe' auth status
git fetch origin main
git merge-base --is-ancestor origin/main main
git status --short --branch
git push origin main
```

Expected: `origin/main` 是本地 `main` 祖先，工作树仅有两个既有未跟踪 `.codex` 文件，普通 push 成功；如果祖先检查失败或远端出现分叉，立即停止，不合并、不 rebase、不 force push。

---

## 完成证据

- 默认 `./scripts/dev-services.sh start` 启动稳定 Compose，`dev` 才启用热加载。
- systemd 用户单元 enabled，WSL 用户服务恢复时可重新拉起稳定栈。
- 前端通过 `/api/v1` 同源访问后端，局域网 IP + 3000 可打开。
- 非生产环境固定管理员旁路可用，`ENV=production` 下现有测试证明旁路关闭。
- `.env.runtime` 权限为 600，MinerU、硅基流动和 Fernet 密钥不进入 Git、日志、API 或审计。
- 数据库已有 active Embedding 绑定时不覆盖；空库时真实测试并激活 1024 维 `Qwen/Qwen3-Embedding-8B`。
- 真实组卷网批次扫描两页、最多新增三张、列表和详情间隔 10–20 秒、受限后停止且不自动重试。
- 至少一张试卷形成标准 PDF、MinerU Markdown、候选题、1024 维向量、重复判断、审核分流和正式题关系。
- 后端、前端、Compose、真实联调、安全扫描和普通 GitHub push 均有最新成功证据。
