# Math Agent 题库工作台

Math Agent 是一个面向数学资料的题库导入、解析、审核、分类与检索工作台。系统将 PDF / DOCX / 图片等资料上传到后端，经 MinerU 解析、题目切分、版面块绑定、置信度评估与元数据分类后生成题目草稿；DOCX 默认走 MinerU 原生解析，格式转换失败时可兜底转 PDF 重试。审核人员可在前端进行校对、拆分、合并、分类确认、发布，并在题库页检索正式题目。

## 核心能力

- **资料导入**：支持文件或目录拖拽导入，前端会保留导入工作台状态，便于批量上传与继续审核。
- **异步解析**：后端通过 Celery 调度解析任务，调用 MinerU 远程 API 获取 Markdown、版面块与图片资源。
- **题目草稿生成**：解析结果会经过 Markdown 切分、结构归一化、版面块绑定与置信度评估，形成待审核草稿。
- **人工审核流**：支持草稿列表、详情编辑、拆题、合题、批量发布、低置信题优先处理。
- **正式题库检索**：支持关键词、学科、学段、年级、题型、答案状态、来源年份 / 地区、授权类型等条件筛选。

## 目录结构

```text
.
├── AGENTS.md                         # 跨工具协作规则、开发流程和质量门禁
├── CLAUDE.md                         # Claude Code 入口说明，指向 AGENTS.md
├── README.md                         # 项目入口说明、启动方式和目录总览
├── compose.yml                       # 默认 PostgreSQL/Redis 基础设施
├── compose.integration.yml           # 可选六服务集成栈
├── compose.integration.dev.yml       # 可选集成栈 Compose Watch 覆盖
├── .python-version / .nvmrc          # 已验证的 Python / Node 推荐基线，不是硬性要求
├── .env.runtime.example              # 可选集成栈配置示例（不含真实秘密）
├── backend/                          # FastAPI 后端、Celery 任务、SQLAlchemy 模型与 Alembic 迁移
│   ├── alembic/                      # 数据库迁移脚本
│   ├── app/
│   │   ├── api/                      # REST API 路由；只处理参数、响应和错误映射
│   │   ├── llm/                      # LLM 客户端与模型能力封装
│   │   ├── models/                   # SQLAlchemy 数据库模型
│   │   ├── pipeline/                 # MinerU、切题、绑定、置信度等流水线门面
│   │   │   └── splitting/            # LLM 切题领域实现
│   │   ├── schemas/                  # Pydantic 请求 / 响应模型
│   │   ├── services/                 # 文件、草稿、分类等核心业务服务
│   │   │   ├── classification/       # 知识点匹配、难度校准、LLM 分类和建议生命周期
│   │   │   ├── drafts/               # 草稿查询、编辑、发布和手动分类
│   │   │   └── files/                # 上传、批次、阶段控制和状态序列化
│   │   ├── tasks/                    # Celery 应用与任务入口
│   │   │   └── import_pipeline/      # 导入三阶段任务编排和状态写入
│   │   └── utils/                    # 通用工具函数
│   ├── logs/                         # 本地后端日志
│   ├── storage/                      # Mac 原生应用文件与解析产物
│   └── tests/                        # 后端单元与集成测试
├── frontend/                         # Next.js 前端工作台
│   ├── src/app/                      # 页面路由：导入、审核、题库、文件详情
│   ├── src/components/               # 跨页面复用组件
│   ├── src/features/import-stage/    # 导入三阶段页面实现和阶段状态工具
│   ├── src/lib/api/                  # 按领域拆分的前端 API 客户端
│   └── tests/                        # Vitest / Testing Library / Playwright 测试
├── docs/                             # 项目文档中心
│   ├── architecture/                 # 架构与模块边界说明
│   ├── decisions/                    # 架构决策记录
│   ├── design/                       # 模块参考与既有设计
│   ├── engineering/standards/        # 长期工程规范
│   ├── guides/                       # 使用指南和联调指南
│   ├── roadmap/                      # 项目路线图（roadmap，勿与 plans 混）
│   ├── plans/                        # 实施计划（2026-09-28 由 superpowers/plans 上移）
│   ├── reports/                      # 分析报告、测试记录和迁移报告
│   ├── reviews/                      # 代码审查报告
│   ├── runs/                         # 运行目标账本（滚动记录）
│   ├── specs/                        # 功能设计与需求确认（由 superpowers/specs 上移）
│   └── 教训账本.md                    # 已验证问题和规避规则
├── scripts/                          # 原生环境、基础设施、集成栈与 ZJW 工具
├── storage/                          # 项目级本地数据与导入产物
├── test-results/                     # Playwright 等测试输出
├── 高中讲义/                         # 本地讲义资料样例或导入素材
├── .claude/                          # Claude Code 配置
├── .github/                          # CI 工作流
└── .vscode/                          # VS Code 工作区配置
```

新建独立功能设计、实施计划和实际报告分别归档到 `docs/specs/`、`docs/plans/` 和 `docs/reports/`，命名与归档规则以[文档规范](docs/engineering/standards/docs-guidelines.md)为准；已有文档默认原位维护，不自动搬迁或复制，确需归位时先确认并记录（见 [2026-09-28 文档归位记录](docs/reports/文档目录归位与命名统一-2026-09-28.md)）。Superpowers 仅按需用于设计与计划生成，不是所有任务的前提，使用边界见 [AGENTS.md](AGENTS.md) 及 [ADR-0009](docs/decisions/0009-停用-trellis-与-superpowers-约束.md)。

## 环境要求

Mac 日常开发只要求兼容的语言运行时、项目本地依赖和可访问的 PostgreSQL/Redis。
下表给出最低要求；Python 3.14、Node 24 和 npm 11 是当前 CI 与开发机的推荐基线，
不是本机开发的硬性要求。

| 依赖 | 最低/推荐范围 | 用途 | 是否必需 |
|------|----------------|------|----------|
| Python | 最低 `>=3.12`（推荐 3.14） | 创建 `backend/.venv`，运行 FastAPI/Celery/Alembic | 必需 |
| Node.js / npm | 最低 Node `>=20.9.0`、npm `>=10`（推荐 Node 24、npm 11）；Node 下界来自 Next.js 的 `engines.node` | 运行 Next.js/ZJW | 必需 |
| Playwright | 项目锁定 `1.60.0` | ZJW 与浏览器验收流程；仅运行主应用时可暂不安装 | ZJW/E2E 必需 |
| PostgreSQL / Redis | PostgreSQL 16 + pgvector、Redis 7；可使用 Docker、Homebrew 或已有实例 | 应用数据库与任务队列 | 必需 |
| `libmagic` | 能被 Python 找到的兼容版本 | 后端真实 MIME 检查 | 必需 |
| MinerU API Token | — | 真实文档解析（无 Token 只能跑不依赖解析的流程） | 真实解析时必需 |
| LibreOffice | — | 手工宿主部署中的 DOCX 转 PDF 兜底 | 可选 |
| 兼容 OpenAI 协议的 LLM 接口 | — | 切题、分类、复核等 LLM 能力 | LLM 流程必需 |

项目依赖固定生成到 `backend/.venv`、`frontend/node_modules` 和
`scripts/zjw/node_modules`，不复制 WSL/Linux 原生产物。`package-lock.json` 和
Python requirements lock 决定依赖版本；`.python-version` 与 `.nvmrc` 只是方便版本管理
工具选择已验证推荐基线。`scripts/dev-services.sh` 是基础设施的便利入口，
`scripts/app-services.sh` 是宿主应用的后台启动入口，也可以直接手工启动各进程。
`doctor` 只在低于最低版本或其他环境检查失败时返回 FAIL；括号里的推荐基线仅供参考，
不代表不能使用其他满足最低要求的运行时。

## Mac 本机运行（推荐）

长驻应用服务只在 main 工作树（本机 `~/Documents/project/MathAgent`，分支 `main`）部署；其他分支/工作树只负责开发，不启动服务，以免共享的 8000/3000 端口以及 PostgreSQL/Redis 被多套服务争用。权威步骤见 [macOS 部署指南](docs/guides/macOS部署指南.md#部署与重启服务) 的“部署与重启服务”章节。
前端 `engines` 要求 Node ≥20.9、npm ≥10，推荐基线是 Node 24；启动应用前在当前 shell 执行 `export PATH="$(brew --prefix node@24)/bin:$PATH"` 即可切到推荐基线，然后从仓库根目录准备配置与依赖：

```bash
./scripts/dev-services.sh init-env
./scripts/dev-services.sh bootstrap
```

`backend/.env` 是原生应用和默认基础设施的本机配置，权限为 `0600`；
`.env.runtime` 只服务可选全应用 Compose。两者均被 Git 和 Docker build context 忽略。
如果 doctor 报 `storage status: export_required`，先显式导出旧命名卷：

```bash
./scripts/dev-services.sh export-storage
```

导出把 `math-agent-storage-data` 作为只读源，只接受空目标或首次导出时摘要一致的
`backend/storage`，冲突时停止且不删除源卷。导出 marker 记录旧卷快照；完成后
`backend/storage` 可由原生应用继续更新，不会因内容偏离旧快照而误报冲突。

启动 PostgreSQL/Redis 并检查环境：

```bash
./scripts/dev-services.sh start
./scripts/dev-services.sh status
./scripts/dev-services.sh doctor
```

迁移后在 main 工作树使用后台启动脚本运行 API、Celery worker、Celery beat 和前端；有新迁移时必须在 `restart` 之前执行迁移：

```bash
export PATH="$(brew --prefix node@24)/bin:$PATH"
cd backend
.venv/bin/python -m alembic upgrade head
cd ..
./scripts/app-services.sh restart
./scripts/app-services.sh status
```

日志位于 `.runtime/logs/`，可用 `./scripts/app-services.sh logs api worker beat web` 查看。
停止应用使用 `./scripts/app-services.sh stop`；基础设施停止使用
`./scripts/dev-services.sh stop`，禁止 `docker compose down -v`。

需要前台调试时，在 main 工作树的四个独立终端分别运行以下命令；统一使用 `python -m uvicorn` / `python -m celery`，不要调用虚拟环境中的包装脚本：

```bash
# 终端 1：API
cd backend && source .venv/bin/activate
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 终端 2：Celery worker
cd backend && source .venv/bin/activate
python -m celery -A app.tasks.celery_app worker --loglevel=info

# 终端 3：Celery beat
cd backend && source .venv/bin/activate
python -m celery -A app.tasks.celery_app beat --loglevel=info

# 终端 4：前端
cd frontend
npm run dev -- --hostname 127.0.0.1 --port 3000
```

## 可选全应用 Compose

Linux/容器交付验证、完整镜像构建或原生环境回退使用独立入口：

```bash
./scripts/integration-services.sh doctor
./scripts/integration-services.sh start
./scripts/integration-services.sh status
./scripts/integration-services.sh logs
./scripts/integration-services.sh stop
```

`integration-services.sh dev` 使用 `compose.integration.dev.yml` 运行 Compose Watch。
integration `stop` 移除容器和网络但不带 `-v`，三个命名卷保持。默认入口不会分派
integration 命令，也不会管理应用进程。

## 从零开始准备 Mac 工作树

### 1. 获取代码并确认工具

```bash
git clone <仓库地址> math-agent
cd math-agent
python3 --version  # 最低 3.12（推荐 3.14）
node --version     # 最低 20.9.0（推荐 Node 24）
npm --version
docker version     # 使用 Docker 时才需要
docker compose version
```

### 2. 生成配置和依赖

```bash
./scripts/dev-services.sh init-env
./scripts/dev-services.sh bootstrap
./scripts/dev-services.sh export-storage  # 仅在 doctor 要求时
```

### 3. 启动与验证

```bash
./scripts/dev-services.sh start
./scripts/dev-services.sh doctor
export PATH="$(brew --prefix node@24)/bin:$PATH"
cd backend
.venv/bin/python -m alembic upgrade head
cd ..
```

再执行 `./scripts/app-services.sh restart` 启动四个应用进程（api、worker、beat、web）；首次启动也可使用 `start`。默认地址为前端
<http://127.0.0.1:3000/imports>、API
<http://127.0.0.1:8000/api/v1/health>。真实导入前阅读
[前后端联调测试指南](docs/guides/前后端联调测试指南.md)。

## 环境变量参数详解

后端配置集中在 [backend/app/config.py](backend/app/config.py)，可通过 `backend/.env` 覆盖默认值；模板见 [backend/.env.example](backend/.env.example)。下面按用途分组列出，**粗体**为部署时最需要关注的项。

### 数据库与队列

| 参数 | 默认值 | 说明 |
|------|--------|------|
| **`DATABASE_URL_ASYNC`** | `postgresql+asyncpg://postgres:postgres@localhost:5432/questionbank` | FastAPI 使用的异步连接串 |
| **`DATABASE_URL_SYNC`** | `postgresql+psycopg2://postgres:postgres@localhost:5432/questionbank` | Celery / Alembic 使用的同步连接串 |
| **`REDIS_URL`** | `redis://localhost:6379/0` | Celery 队列与结果后端 |

### MinerU 解析

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `MINERU_BASE_URL` | `https://mineru.net` | MinerU 服务地址 |
| **`MINERU_TOKEN`** | 空 | MinerU API Token，**真实解析必填**，留空则解析阶段不可用 |
| `MINERU_MODEL_VERSION` | `vlm` | 解析模型版本 |
| `MINERU_POLL_INTERVAL` | `10` | 轮询间隔（秒） |
| `MINERU_POLL_TIMEOUT` | `300` | 单文件轮询超时（秒，默认 5 分钟） |

### 文件存储与上传限制

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `STORAGE_ROOT` | `storage` | 从 `backend/` 运行时对应 `backend/storage` |
| `MAX_FILE_SIZE_MB` | `100` | 单文件大小上限（MB） |
| `MAX_PAGES` | `200` | 单文件页数上限 |
| `LIBREOFFICE_PATH` | 空 | `soffice` 可执行文件路径，DOCX 转 PDF 兜底用；留空则尝试从 PATH 查找 |
| `DOCX_CONVERSION_TIMEOUT` | `120` | DOCX 转 PDF 超时（秒） |

### LLM 共享配置

切题与传统分类默认使用这组；各业务角色未单独配置时也继承这里。

| 参数 | 默认值 | 说明 |
|------|--------|------|
| **`LLM_API_URL`** | 空 | 默认 LLM 接口地址，需为**完整的 chat-completions 路径**（客户端原样 POST，不会自动补 `/chat/completions`） |
| **`LLM_API_KEY`** | 空 | 默认 LLM 接口密钥 |
| `LLM_MODEL` | `gpt-5.5` | 默认模型名 |
| `LLM_TEMPERATURE` | `0.1` | 采样温度 |
| `LLM_TIMEOUT` | `120` | 请求超时（秒） |
| `LLM_MAX_TOKENS` | `12000` | 单次最大输出 token |
| `LLM_MAX_ATTEMPTS` | `3` | 旧客户端兼容字段；纳管快照调用由统一执行器在总计 3 次内调度，不在客户端内重试 |
| `LLM_SPLIT_ROUTER_MODEL` | `gpt-5.4-mini` | 切题路由模型 |
| `LLM_SPLIT_MODEL` | `gpt-5.4` | 切题模型 |
| `LLM_CLASSIFICATION_MODEL` | `gpt-5.5` | 分类模型 |
| `LLM_SPLIT_ROUTER_ENABLED` | `true` | 是否启用切题路由 |
| `LLM_CLASSIFICATION_BATCH_SIZE` | `4` | 分类批大小 |
| `LLM_CLASSIFICATION_MAX_CONCURRENCY` | `3` | 分类最大并发 |
| `LLM_CLASSIFICATION_BATCH_MAX_PROMPT_CHARS` | `24000` | 分类单批最大 prompt 字符数 |

### LLM 多角色配置（analyzer / auditor）

元数据流水线区分两个角色：`analyzer`（首轮结构化分析）与 `auditor`（复核 / 冲突检测）。**回退规则**：

- 某角色的 `*_API_URL` 为空 → 该角色回退到上面的共享 `LLM_*` 配置（单模型部署只需配共享那组）。
- 某角色的 `*_API_URL` 已设置 → 该角色使用自己的凭证（密钥不会被 `LLM_API_KEY` 覆盖）；数值类（temperature / max_tokens / timeout / attempts）留空则继承共享值。

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `LLM_ANALYZER_API_URL` | 空 | analyzer 接口地址，空则回退共享配置 |
| `LLM_ANALYZER_API_KEY` | 空 | analyzer 密钥 |
| `LLM_ANALYZER_MODEL` | 空 | analyzer 模型名 |
| `LLM_ANALYZER_TEMPERATURE` / `_MAX_TOKENS` / `_TIMEOUT` / `_MAX_ATTEMPTS` | 空 | 留空继承共享值；`_MAX_ATTEMPTS` 仅兼容旧客户端，纳管调用不读取它做重试 |
| `LLM_AUDITOR_API_URL` | 空 | auditor 接口地址，空则回退共享配置 |
| `LLM_AUDITOR_API_KEY` | 空 | auditor 密钥（本地反代可留空） |
| `LLM_AUDITOR_MODEL` | 空 | auditor 模型名 |
| `LLM_AUDITOR_TEMPERATURE` / `_MAX_TOKENS` / `_TIMEOUT` / `_MAX_ATTEMPTS` | 空 | 留空继承共享值；`_MAX_ATTEMPTS` 仅兼容旧客户端，纳管调用不读取它做重试 |

### 鉴权与应用

| 参数 | 默认值 | 说明 |
|------|--------|------|
| **`JWT_SECRET`** | `dev-secret-change-in-production` | 令牌签名密钥，**生产环境必须改为随机强密钥** |
| `JWT_ALGORITHM` | `HS256` | 令牌签名算法 |
| `APP_NAME` | `QuestionBank MVP` | 应用名 |
| `DEBUG` | `true` | 调试开关，生产环境建议设为 `false` |
| **`CORS_ORIGINS`** | `["http://localhost:3000","http://127.0.0.1:3000"]` | 允许的前端来源；前端非默认地址时需补充 |

### 前端参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `NEXT_PUBLIC_API_BASE_URL` | `http://127.0.0.1:8000/api/v1` | 前端请求后端的 API 基址；未设置时浏览器直连该回环地址，可显式覆盖 |

## 常用测试与检查

### 后端

```bash
cd backend
.venv/bin/ruff check app/ tests/
AUTH_BYPASS_FOR_TEST=0 .venv/bin/python -m pytest tests/ -v
.venv/bin/python -m alembic upgrade head
```

后端数据库测试只允许使用自动派生的 `questionbank_test`。本机存在后台并发 fixture 时，
按测试文件串行执行，禁止把清理事务指向 `questionbank`。

### 前端

```bash
cd frontend
npm run lint
npm test
npm run build
npm run test:e2e
```

默认的浏览器用例使用接口 mock 验证交互。要同时验证 Next.js 同源代理、FastAPI、迁移和
鉴权旁路，请显式启动隔离后端 E2E；它只接受本机 `questionbank_e2e` 数据库、Redis 第
15 库和临时目录，并会重建该数据库的 `public` schema：

```bash
cd frontend
export E2E_START_BACKEND=1
export PYTHON_BIN="$(pwd)/../backend/.venv/bin/python"
export E2E_DATABASE_URL_ASYNC='postgresql+asyncpg://e2e:e2e-local-only@127.0.0.1:15432/questionbank_e2e'
export E2E_DATABASE_URL_SYNC='postgresql+psycopg2://e2e:e2e-local-only@127.0.0.1:15432/questionbank_e2e'
export E2E_REDIS_URL='redis://127.0.0.1:16379/15'
export E2E_STORAGE_ROOT="${TMPDIR%/}/math-agent-e2e-playwright"
npm run test:e2e -- tests/e2e/backend-proxy.spec.ts --project=chromium
```

该模式会清空传给子进程的 MinerU、Embedding 和 LLM 凭据，并以测试值覆盖应用密钥，
因此不会发起外部服务调用或读取本机业务密钥。

## API 概览

- `GET /api/v1/health`：健康检查。
- `POST /api/v1/files/upload`：上传资料并创建解析任务。
- `GET /api/v1/files/{file_id}`：查询文件解析状态与草稿统计。
- `GET /api/v1/tasks/{task_id}`：轮询异步任务进度。
- `GET /api/v1/question-drafts`：按文件查询题目草稿。
- `PATCH /api/v1/question-drafts/{draft_id}`：更新草稿内容。
- `POST /api/v1/question-drafts/{draft_id}/publish`：发布草稿为正式题目。
- `GET /api/v1/questions/search`：检索正式题库。

## 📚 文档

所有项目文档位于 [docs/](./docs/) 目录：

- [模型服务中心使用手册](docs/guides/模型服务中心使用手册.md)：管理员接入服务商、配置用途、试算与常见问题。
- [模型服务中心迁移与运维指南](docs/guides/模型服务中心迁移与运维指南.md)：部署预检、迁移与安全运维边界。
- **架构设计**: `docs/architecture/` - 系统架构文档
- **详细设计**: `docs/design/` - 模块设计文档
- **功能规划**: `docs/roadmap/` - 项目路线图
- **设计与计划**: `docs/specs/`、`docs/plans/` - 功能设计、专题设计与实施计划
- **工程报告**: `docs/reports/` - 集成测试、分析、排障与迁移报告
- **代码审查**: `docs/reviews/` - 审查报告和修复记录
- **架构决策**: `docs/decisions/` - 重大技术决策（ADR）
- **使用指南**: `docs/guides/` - 开发指南和最佳实践

## 清理说明

本仓库保留项目运行、测试、设计与示例数据所需内容；已移除早期一次性 MinerU 调试脚本、硬编码本地路径 / Token 的试验脚本、Next.js 模板 README、默认 SVG 资产和与当前协作规范无关的工具入口文件，避免误用和噪音。

文档已重组到 `docs/` 目录，按类型分类存放（架构/设计/规划/审查/报告/指南）。
