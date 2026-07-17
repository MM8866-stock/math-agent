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
├── compose.yml                       # 平台无关的稳定 Docker Compose 栈
├── compose.dev.yml                   # Compose Watch 开发模式覆盖
├── .env.runtime.example              # Compose 运行配置键名示例（不含真实秘密）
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
│   ├── storage/                      # 旧本地产物迁移源；容器运行使用命名卷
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
│   ├── design/                       # 详细设计文档
│   ├── guides/                       # 使用指南和联调指南
│   ├── planning/                     # 阶段计划和实施路线
│   ├── reports/                      # 分析报告、测试记录和迁移报告
│   ├── reviews/                      # 代码审查报告
│   └── 教训账本.md                    # 已验证问题和规避规则
├── scripts/                          # 平台无关服务入口、运行工具和 Mac 适配器
├── storage/                          # 项目级本地数据与导入产物
├── test-results/                     # Playwright 等测试输出
├── 高中讲义/                         # 本地讲义资料样例或导入素材
├── .claude/                          # Claude Code 配置
├── .github/                          # CI 工作流
└── .vscode/                          # VS Code 工作区配置
```

## 环境要求

推荐的容器运行路径只要求宿主安装 Docker Engine/Desktop 与 Docker Compose。
Python、Node.js、PostgreSQL、Redis、ZJW Playwright、中文字体及项目依赖均由镜像和
锁文件提供，不读取宿主 `.venv` 或 `node_modules`。

| 依赖 | 版本 | 用途 | 是否必需 |
|------|------|------|----------|
| Docker Engine/Desktop | 当前受支持版本 | 构建并运行完整项目环境 | 容器路径必需 |
| Docker Compose | 支持 `develop.watch` 的版本 | 稳定栈与开发源码同步 | 容器路径必需 |
| Python 3.11+ | 仅手工宿主部署 | 后端 FastAPI + Celery 运行时 | 容器路径不需要 |
| Node.js 20+ | 仅手工宿主部署 | 前端 Next.js 构建与运行 | 容器路径不需要 |
| PostgreSQL 16+ / Redis 7+ | 仅手工宿主部署 | 数据库与任务队列 | 容器路径不需要 |
| MinerU API Token | — | 真实文档解析（无 Token 只能跑不依赖解析的流程） | 真实解析时必需 |
| LibreOffice | — | 手工宿主部署中的 DOCX 转 PDF 兜底 | 可选 |
| 兼容 OpenAI 协议的 LLM 接口 | — | 切题、分类、复核等 LLM 能力 | LLM 流程必需 |

手工宿主部署还需自行准备 `libmagic` 等系统库；容器镜像已包含运行所需版本。

## Mac 本机运行（推荐）

Mac 的当前主路径是 Docker Desktop + Compose。宿主不需要安装 Python、Node、
PostgreSQL、Redis 或 Playwright；只需完成 Docker Desktop 安装、首次许可和仓库目录
访问授权。

在仓库根目录执行：

```bash
./scripts/dev-services.sh start   # 稳定模式
./scripts/dev-services.sh status
```

首次 `start` 或 `dev` 由 runtime-tools 镜像创建被 Git 忽略、权限为 `0600` 的
`.env.runtime`，它是 Compose 的唯一配置输入；`backend/.env` 不存在也可启动，存在
时仅作为可选旧 Token 迁移源。启动过程会自动运行聚合、脱敏的 doctor；初始化完成后
也可单独执行 `./scripts/dev-services.sh doctor`。开发时执行
`./scripts/dev-services.sh dev`，命令会在前台运行 Compose Watch；Ctrl-C 只结束
Watch，容器继续运行。停止服务使用
`./scripts/dev-services.sh stop`，它保留 PostgreSQL、Redis 和应用 storage 三个命名卷。

旧 `backend/storage` 非空时，先显式执行
`./scripts/dev-services.sh migrate-storage`。迁移只向空目标复制并校验，不删除源目录。

需要登录后自动恢复稳定栈时安装用户级 LaunchAgent：

```bash
./scripts/install-macos-launch-agent.sh install
```

完整的权限前置、日志、局域网边界和故障处理见
[Mac Docker Compose 运行指南](docs/guides/Mac-Docker-Compose运行指南.md)。

## 从零开始部署

核心 Compose 在 Mac、Linux 和 WSL 上使用同一份服务拓扑。下面的步骤是绕过
Compose 的手工宿主部署，仅用于排错或迁移，不是推荐开发环境。

> 各平台应优先使用上面的 Compose 入口；Mac 的简明适配说明见
> [macOS 部署指南](docs/guides/macOS部署指南.md)。

### 1. 获取代码

```bash
git clone <仓库地址> math-agent
cd math-agent
```

### 2. 启动 PostgreSQL 与 Redis

确保两者在本机监听默认端口（PostgreSQL `5432`、Redis `6379`），并创建数据库：

```bash
# 以 psql 为例，创建空库（库名需与 DATABASE_URL 一致，默认 questionbank）
createdb questionbank
# 或在 psql 中： CREATE DATABASE questionbank;
```

Docker 起依赖的最小示例：

```bash
docker run -d --name math-pg  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=questionbank -p 5432:5432 postgres:16
docker run -d --name math-redis -p 6379:6379 redis:7
```

### 3. 配置后端环境变量

项目已提供 `backend/.env.example`，复制为 `.env` 后按需修改（每项含义见[环境变量参数详解](#环境变量参数详解)）：

```bash
cd backend
cp .env.example .env   # Windows PowerShell: Copy-Item .env.example .env
```

至少要确认 / 填写以下几项：

- `DATABASE_URL_ASYNC` / `DATABASE_URL_SYNC`：指向第 2 步创建的库。
- `REDIS_URL`：Redis 地址。
- `MINERU_TOKEN`：真实解析所需，留空则解析阶段不可用。
- `LLM_API_URL` / `LLM_API_KEY`：LLM 能力所需（单模型场景只配这组即可）。
- `JWT_SECRET`：生产环境务必改成随机强密钥。

### 4. 安装后端依赖并初始化数据库

```bash
# 仍在 backend/ 目录下
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
alembic upgrade head             # 建表 / 迁移到最新版本
```

### 5. 启动后端与 Celery Worker

```bash
# 终端 A：API 服务
uvicorn app.main:app --reload

# 终端 B：异步解析 Worker（同样先激活 .venv）
celery -A app.tasks.celery_app worker --loglevel=info
```

后端健康检查：<http://127.0.0.1:8000/api/v1/health>，返回正常即代表 API 与数据库连接就绪。

> Windows 上 Celery 默认 prefork 池可能不稳定，建议手工启动时加 `--pool=solo`。

### 6. 启动前端

```bash
cd ../frontend
npm ci
# 如后端不在默认地址，需先设置 NEXT_PUBLIC_API_BASE_URL（见参数详解）
npm run dev
```

默认访问地址：<http://127.0.0.1:3000>，前端默认请求 `http://127.0.0.1:8000/api/v1`。

### 7. 验证

打开前端导入页上传一份样例资料，观察任务状态推进；或参考 `docs/guides/前后端联调测试指南.md` 做导入三阶段实测。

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
| `STORAGE_ROOT` | `storage` | 上传文件与解析产物的本地根目录 |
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
| `LLM_MAX_ATTEMPTS` | `3` | 失败重试次数 |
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
| `LLM_ANALYZER_TEMPERATURE` / `_MAX_TOKENS` / `_TIMEOUT` / `_MAX_ATTEMPTS` | 空 | 留空继承共享值 |
| `LLM_AUDITOR_API_URL` | 空 | auditor 接口地址，空则回退共享配置 |
| `LLM_AUDITOR_API_KEY` | 空 | auditor 密钥（本地反代可留空） |
| `LLM_AUDITOR_MODEL` | 空 | auditor 模型名 |
| `LLM_AUDITOR_TEMPERATURE` / `_MAX_TOKENS` / `_TIMEOUT` / `_MAX_ATTEMPTS` | 空 | 留空继承共享值 |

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
| `NEXT_PUBLIC_API_BASE_URL` | `http://127.0.0.1:8000/api/v1` | 前端请求的后端 API 基址；后端非默认地址时需设置（一键脚本会自动注入） |

## 常用测试与检查

### 后端

```bash
cd backend
python -m pytest tests/ -v
ruff check app/ tests/
alembic upgrade head
```

### 前端

```bash
cd frontend
npm run lint
npm test
npm run build
npm run test:e2e
```

> Playwright 端到端测试需要前后端服务、数据库和 Redis 可用；真实解析用例还需要可用的 MinerU Token。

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
- **架构设计**: `docs/architecture/` - 系统架构文档
- **详细设计**: `docs/design/` - 模块设计文档
- **功能规划**: `docs/planning/` - 迭代计划和功能规划
- **代码审查**: `docs/reviews/` - 审查报告和修复记录
- **架构决策**: `docs/decisions/` - 重大技术决策（ADR）
- **使用指南**: `docs/guides/` - 开发指南和最佳实践

## 清理说明

本仓库保留项目运行、测试、设计与示例数据所需内容；已移除早期一次性 MinerU 调试脚本、硬编码本地路径 / Token 的试验脚本、Next.js 模板 README、默认 SVG 资产和与当前协作规范无关的工具入口文件，避免误用和噪音。

文档已重组到 `docs/` 目录，按类型分类存放（架构/设计/规划/审查/报告/指南）。
