# Math Agent 题库 MVP

Math Agent 是一个面向数学资料的题库导入、解析、审核与检索工作台。项目当前聚焦 MVP：将 PDF / DOCX / 图片等资料上传到后端，经 MinerU 解析、题目切分、版面块绑定与置信度评估后生成题目草稿；DOCX 默认走 MinerU 原生解析，格式转换失败时可兜底转 PDF 重试。审核人员可在前端进行校对、拆分、合并、发布，并在题库页检索正式题目。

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
│   ├── storage/                      # 后端本地运行产物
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
│   ├── DOCUMENTATION_GUIDE.md        # 文档管理指南
│   ├── MEMORY_SYSTEM_GUIDE.md        # 记忆系统使用指南
│   └── _教训账本.md                  # 已验证问题和规避规则
├── scripts/                          # 本地开发服务启动和辅助脚本
├── storage/                          # 项目级本地数据与导入产物
├── test-results/                     # Playwright 等测试输出
├── 高中讲义/                         # 本地讲义资料样例或导入素材
├── .claude/                          # Claude Code 配置和项目知识层
├── .github/                          # CI 工作流
├── .qoder/                           # Qoder 本地配置
└── .vscode/                          # VS Code 工作区配置
```

## 环境要求

- Python 3.11+
- Node.js 20+
- PostgreSQL 16+
- Redis 7+
- MinerU API Token（真实解析时需要）
- LibreOffice（DOCX 原生解析失败后的 PDF 兜底转换需要；也可通过 `LIBREOFFICE_PATH` 指定 `soffice` 路径）

## 一键启动

Windows / PowerShell 环境下可直接运行：

```powershell
.\scripts\start-dev-services.ps1
```

脚本会先检查 PostgreSQL(5432) 和 Redis(6379) 是否已就绪，然后自动执行 `alembic upgrade head`，并按需启动或复用：

- FastAPI 后端：`http://127.0.0.1:8000/api/v1/health`
- Celery worker
- Next.js 前端：`http://127.0.0.1:3000`

运行日志和摘要会写到系统临时目录下的 `math-agent-dev-services`。

## 后端本地启动

1. 安装依赖：

   ```bash
   cd backend
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. 准备环境变量（可通过 `backend/.env` 覆盖默认值）：

   ```bash
   DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:postgres@localhost:5432/questionbank
   DATABASE_URL_SYNC=postgresql+psycopg2://postgres:postgres@localhost:5432/questionbank
   REDIS_URL=redis://localhost:6379/0
   MINERU_TOKEN=你的 MinerU Token
   LIBREOFFICE_PATH=C:\Program Files\LibreOffice\program\soffice.exe
   CORS_ORIGINS=["http://localhost:3000"]
   ```

3. 初始化数据库并启动服务：

   ```bash
   alembic upgrade head
   uvicorn app.main:app --reload
   ```

4. 启动 Celery Worker（另开终端）：

   ```bash
   cd backend
   source .venv/bin/activate
   celery -A app.tasks.celery_app worker --loglevel=info
   ```

后端健康检查地址：<http://localhost:8000/api/v1/health>。

## 前端本地启动

```bash
cd frontend
npm ci
npm run dev
```

默认访问地址：<http://localhost:3000>。前端默认请求 `http://localhost:8000/api/v1`，如需调整可设置 `NEXT_PUBLIC_API_BASE_URL`。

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

## 📚 文档与 AI 协作

### 文档中心

所有项目文档位于 [docs/](./docs/) 目录：
- **架构设计**: `docs/architecture/` - 系统架构文档
- **详细设计**: `docs/design/` - 模块设计文档
- **功能规划**: `docs/planning/` - 迭代计划和功能规划
- **代码审查**: `docs/reviews/` - 审查报告和修复记录
- **架构决策**: `docs/decisions/` - 重大技术决策（ADR）
- **使用指南**: `docs/guides/` - 开发指南和最佳实践

📖 查看 [文档中心导航](./docs/README.md) 了解完整的文档结构。

### 记忆系统

项目使用 [claude-mem](https://github.com/anthropics/claude-mem) 记忆系统，持久化项目知识：
- **位置**: `.claude/memory/` - 记忆文件
- **索引**: `.claude/MEMORY.md` - 记忆清单（每个会话自动加载）
- **用途**: 记录架构决策原因、代码约定、测试策略等不易从代码推断的上下文

🧠 查看 [记忆系统使用指南](./docs/MEMORY_SYSTEM_GUIDE.md) 了解如何使用。

### AI 协作指南

本项目支持与 Claude Code 高效协作开发：
- 使用 `/make-plan` 生成实施计划
- 使用 `/code-review` 进行代码审查
- 使用 `/mem-search` 检索历史知识
- 使用 `/verify` 验证功能实现

🤝 查看 [AI 协作指南](./docs/guides/ai-collaboration.md) 了解最佳实践。

## 清理说明

本仓库保留项目运行、测试、设计与示例数据所需内容；已移除早期一次性 MinerU 调试脚本、硬编码本地路径 / Token 的试验脚本、Next.js 模板 README、默认 SVG 资产和与当前协作规范无关的工具入口文件，避免误用和噪音。

文档已重组到 `docs/` 目录，按类型分类存放（架构/设计/规划/审查/报告/指南）。
