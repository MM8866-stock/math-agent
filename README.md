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
├── backend/                 # FastAPI 后端、Celery 任务、SQLAlchemy 模型与 Alembic 迁移
│   ├── app/api/             # REST API 路由
│   ├── app/models/          # 数据库模型
│   ├── app/pipeline/        # MinerU 解析、切题、绑定、置信度与 LLM 校正流水线
│   ├── app/schemas/         # Pydantic 请求 / 响应模型
│   ├── app/tasks/           # Celery 应用与解析任务
│   └── tests/               # 后端单元与集成测试
├── frontend/                # Next.js 前端工作台
│   ├── src/app/             # 页面路由：导入、审核、题库
│   ├── src/components/      # 上传器、草稿卡片、LaTeX 渲染等组件
│   ├── src/lib/             # API 封装与导入工作台工具
│   └── tests/               # Vitest / Testing Library / Playwright 测试
├── 题库MVP_架构方案.md       # 架构设计文档
└── 题库MVP_实现细节.md       # MVP 实现细节文档
```

## 环境要求

- Python 3.11+
- Node.js 20+
- PostgreSQL 16+
- Redis 7+
- MinerU API Token（真实解析时需要）
- LibreOffice（DOCX 原生解析失败后的 PDF 兜底转换需要；也可通过 `LIBREOFFICE_PATH` 指定 `soffice` 路径）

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

## 清理说明

本仓库保留项目运行、测试、设计与示例数据所需内容；已移除早期一次性 MinerU 调试脚本、硬编码本地路径 / Token 的试验脚本、Next.js 模板 README、默认 SVG 资产和与当前协作规范无关的工具入口文件，避免误用和噪音。
