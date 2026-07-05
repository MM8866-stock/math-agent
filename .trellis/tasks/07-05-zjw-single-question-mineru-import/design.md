# 组卷网单题渲染 MinerU 导入集成技术设计

## 1. Introduction

### 1.1 Purpose

本文档定义 `math-agent` 中“组卷网单题渲染 MinerU 导入集成”的技术方案，供后端、前端、测试和后续实现 agent 使用。

设计目标不是新增一套独立题库，而是把组卷网公开页面作为上游题源适配器，接入现有导入批次、文件库、MinerU、草稿审核和正式题库链路。

### 1.2 Scope

范围内：

- URL 采集：列表页、详情页、低频采集、跳过已知 URL。
- HTML 解析：试卷详情页、单题 DOM、答案解析、细目表、难度系数、知识点。
- 单题渲染：图片本地化、normalized HTML、PDF、PNG、非空检查。
- File Bridge：单题 PDF 转成现有 `files` 和 `processing_tasks`。
- MinerU 复用：复用现有提交、轮询、归一化和 `OcrBlock` / `ParsedPage`。
- 单题草稿：每个单题 MinerU 结果生成且只生成一个 `QuestionDraft`。
- 来源追溯：来源题、render、file、task、draft、question 全链路可查。
- 审核展示：PNG、Markdown、来源元数据、状态和重试入口。
- 数据库迁移、API 合约、存储布局、测试策略、回滚策略。

范围外：

- 登录态、验证码、付费内容、访问限制绕过。
- 保存第三方账号、密码、Cookie 或浏览器会话。
- 绕过审核直接发布正式题。
- 智能组卷算法本身。
- 用 HTML 纯文本替代 MinerU Markdown 作为最终检索内容。

### 1.3 Definitions and Acronyms

| Term | Definition |
|---|---|
| ZJW | 组卷网/学科网题源页面，主要指 `zujuan.xkw.com` |
| 来源试卷 | 一个组卷网试卷详情页，对应 `zjw_source_papers` |
| 来源题 | 从 HTML 中识别出的单题来源证据，对应 `zjw_source_questions` |
| Render | 单题 DOM 经图片本地化后渲染出的 PDF/PNG，对应 `zjw_question_renders` |
| File Bridge | 把 render PDF 接到现有 `files` / `processing_tasks` 的桥接层 |
| Single Draft Builder | 组卷网单题专用草稿生成器，不调用通用 LLM splitter 判断边界 |
| Difficulty Coefficient | 来源页面难度系数，通常数值越高越容易 |

### 1.4 References

- PRD: [prd.md](./prd.md)
- 实施计划: [implement.md](./implement.md)
- 现有规划材料: [docs/planning/组卷网HTML单题渲染MinerU结构化方案-2026-07-05.md](../../../docs/planning/组卷网HTML单题渲染MinerU结构化方案-2026-07-05.md)
- 通用结构化引擎: [docs/design/通用题目结构化引擎设计.md](../../../docs/design/通用题目结构化引擎设计.md)
- math-tutor 参考方案: `/mnt/c/Users/Meng/Documents/CodexProject/math-tutor/XKW_SMART_PAPER_TECHNICAL_DESIGN.md`
- math-tutor 参考实现: `backend/services/xkw_adapter.py`、`backend/services/zjw_service.py`、`backend/repositories/zjw_repository.py`、`backend/zjw_database.py`

## 2. System Overview

### 2.1 System Context

现有 `math-agent` 已有“文件导入 -> MinerU -> 切题 -> 分类 -> 审核 -> 发布”的主链路。组卷网集成新增的是上游来源域：

1. 从组卷网页面拿到更可靠的题目边界和元数据。
2. 把每道题渲染成独立 PDF/PNG。
3. 以单题 PDF 进入现有导入系统。
4. 保留来源关系，供审核、重试、去重和发布后追溯使用。

组卷网来源域不替代 `QuestionDraft`、`Question`、`ProcessingTask` 或 MinerU 产物表。

### 2.2 High-Level Architecture

```mermaid
flowchart LR
  subgraph Client["前端/人工入口"]
    URLForm["组卷网 URL 导入表单"]
    ImportCenter["导入中心"]
    ReviewPage["审核页"]
  end

  subgraph Api["FastAPI /api/v1"]
    ZjwApi["zjw router"]
    FileApi["files/tasks router"]
    DraftApi["question-drafts router"]
  end

  subgraph ZjwDomain["组卷网来源域"]
    UrlRules["url_rules\n域名校验/详情页识别"]
    Collector["collector\n低频下载/skip list/报告"]
    Parser["parser\n试卷/单题/细目表解析"]
    Localizer["asset_localizer\n图片本地化"]
    Renderer["renderer\nHTML -> PDF/PNG"]
    Bridge["file_bridge\nrender -> File/Task"]
    Builder["draft_builder\nfull.md -> one draft"]
    Labels["source_label_provider\n来源知识点/难度上下文"]
  end

  subgraph Existing["现有导入链路"]
    MinerU["MinerU stage"]
    Normalizer["normalizer\nOcrBlock/ParsedPage"]
    Classifier["classification"]
    Publisher["review/publish"]
  end

  subgraph Database["PostgreSQL"]
    ZjwTables["zjw_source_papers\nzjw_source_questions\nzjw_question_renders\nzjw_question_draft_links"]
    CoreTables["import_batches\nfiles\nprocessing_tasks\nquestion_drafts\nquestion_metadata_suggestions\nquestions"]
  end

  subgraph Storage["storage/"]
    ZjwFiles["storage/zjw/..."]
    MinerUFiles["storage/{file_id}/mineru_output/..."]
  end

  URLForm --> ZjwApi
  ZjwApi --> UrlRules --> Collector --> Parser --> Localizer --> Renderer --> Bridge
  Bridge --> FileApi
  Bridge --> MinerU --> Normalizer --> Builder --> Classifier --> DraftApi --> ReviewPage --> Publisher
  Collector --> ZjwFiles
  Parser --> ZjwTables
  Renderer --> ZjwFiles
  Bridge --> CoreTables
  Normalizer --> MinerUFiles
  Normalizer --> CoreTables
  Builder --> CoreTables
  Builder --> ZjwTables
  Labels --> Classifier
  Publisher --> CoreTables
  Publisher --> ZjwTables
  ImportCenter --> FileApi
```

### 2.3 Task Lifecycle

本任务按 Trellis 复杂任务生命周期推进：

```mermaid
flowchart TD
  Plan["Phase 1 Plan\nprd.md + design.md + implement.md"] --> Review["人工评审\n确认范围/MVP/风险"]
  Review --> Start{"task.py start?"}
  Start -- "未确认" --> Plan
  Start -- "确认" --> Execute["Phase 2 Execute\n分阶段实现"]
  Execute --> Gate["质量门禁\nlint/type/test/migration/build"]
  Gate --> ReviewDiff["代码审查\n功能/安全/数据流"]
  ReviewDiff --> SpecUpdate["必要时更新 .trellis/spec"]
  SpecUpdate --> Commit["本地 commit"]
  Commit --> Finish["Phase 3 Finish\n总结/归档"]
```

当前设计文档完成后仍处于 planning。不得在未确认前实现代码。

### 2.4 Key Components

| Component | Responsibility | Not Responsible For |
|---|---|---|
| `zjw` API router | 接收 URL 导入、批次查询、单题预览、重试请求 | 不直接解析 HTML 或写正式题 |
| `url_rules.py` | URL 校验、canonical 归一、详情页识别 | 不访问网络 |
| `collector.py` | 低频采集、生成 skip list、运行脚本、保存报告 | 不直接写正式题库 |
| `parser.py` | raw HTML -> source paper/question | 不决定最终题面文本 |
| `selector_profiles.py` | 页面选择器版本和 parser_version | 不把 profile 散落到业务逻辑 |
| `asset_localizer.py` | 远程资源下载、本地路径改写、路径越界防护 | 不渲染 PDF |
| `renderer.py` | normalized HTML -> PDF/PNG、像素检查 | 不调用 MinerU |
| `file_bridge.py` | render -> `File` + `ProcessingTask` | 不重复实现任务状态机 |
| `draft_builder.py` | 单题 Markdown -> 一个 `QuestionDraft` | 不调用通用 LLM splitter 判断边界 |
| `source_label_provider.py` | 来源知识点/难度提示 -> 分类上下文 | 不直接发布正式题 |

## 3. Design Considerations

### 3.1 Assumptions

- 用户只提交自己有权访问的公开页面 URL。
- 页面能显示题干、题号、题型、答案、解析、难度系数和知识点，但字段可能缺失。
- 详情页 HTML 结构会变化，因此 parser 必须版本化并保留 raw HTML fixture。
- 单题 PDF 跑 MinerU 成本高于整卷，但第一版优先保证题界准确和审核证据完整。
- 浏览器 payload 入口不是 MVP 必需项，只保留兼容设计。

### 3.2 Constraints

- 数据库为 PostgreSQL，迁移使用 Alembic。
- 新增表必须包含 `tenant_id`。
- 现有前端 API 前缀为 `/api/v1`，错误响应走 `BusinessError`。
- 自动化测试不得访问真实组卷网页面。
- 采集脚本必须低频，真实站点 E2E 只能人工触发。
- 审核页展示来源 PNG 必须走受控接口，不开放整个 `storage/`。

### 3.3 Dependencies

| Dependency | Purpose |
|---|---|
| FastAPI | ZJW API、批次查询、重试和预览 |
| SQLAlchemy + Alembic | 模型和迁移 |
| PostgreSQL JSONB | 来源元数据、报告、质量告警 |
| Celery | 异步导入任务 |
| Playwright | 页面采集和单题渲染 |
| BeautifulSoup/lxml | HTML 解析 |
| MinerUClient | PDF 结构化解析 |
| Existing classification service | 来源知识点和难度提示进入分类建议 |
| Next.js frontend | 导入入口、状态列表、审核预览 |

### 3.4 Risks

| Risk | Impact | Mitigation |
|---|---|---|
| 页面 DOM 变化 | 字段错位或解析失败 | selector profile 版本化，保留 raw HTML 和 fixture |
| 难度系数方向误用 | 分类和后续组卷难度失真 | 原始系数只进来源表，分类只看转换后的 `difficulty_hint` |
| 图片本地化失败 | 题面缺图，MinerU 结果不可用 | 关键图片失败阻断渲染，非关键资源记录 warning |
| 答案解析和题干混入同一 PDF | 草稿字段错乱 | builder 优先使用来源答案解析，必要时支持题干/解析分开渲染 |
| 单题 MinerU 成本高 | 批量速度慢 | MVP 限量、低频、并发受控；后续再评估批处理优化 |
| 重复题污染题库 | 正式题重复发布 | 多层 hash 去重，发布时硬拦截已存在 `content_hash` |
| 访问限制/验证码 | 批次失败 | 标记 `blocked`，不绕过，不保存登录态 |

## 4. Architectural Strategies

### 4.1 Strategy Selection

选用“来源证据表 + 单题渲染 + 现有导入链路复用”的架构：

- 组卷网 HTML 只负责题界和来源元数据。
- 单题 PDF/PNG 是进入 MinerU 和审核的证据。
- `File` 是进入现有导入中心的桥。
- `QuestionDraft` 仍是审核前唯一可编辑题目载体。
- 来源元数据通过 link 表反查，不塞进 `QuestionDraft` 大表。

### 4.2 Alternatives Considered

| Option | Pros | Cons | Decision |
|---|---|---|---|
| 直接 HTML 文本入库 | 快，少一次 MinerU | 数学公式、图形、表格风险高，审核证据弱 | Rejected |
| 整卷 PDF 进 MinerU 后 LLM 切题 | 复用现有 splitter | 浪费组卷网页面已提供的题界，答案解析归属仍不稳 | Rejected |
| 独立 ZJW 题库表直接发布 | 与 math-tutor 类似，实现短 | 绕过现有审核、分类、去重和文件状态系统 | Rejected |
| 单题 HTML -> PDF/PNG -> MinerU -> 一个草稿 | 题界稳定，证据强，可复用导入链路 | 单题 MinerU 成本高 | Selected |
| 浏览器 payload 作为 MVP 主入口 | 适合人工浏览 | 需要额外维护插件/脚本协作 | Deferred |

### 4.3 Key Architectural Decisions

| Decision | Rationale | Requirement |
|---|---|---|
| ADR-ZJW-001 复用 `import_batches` | 用户已在导入中心按批次管理文件 | REQ-002 |
| ADR-ZJW-002 新增 4 张来源表 | 来源证据、渲染版本和草稿关系需要独立追溯 | REQ-010 |
| ADR-ZJW-003 不新增 `zjw_batches` | 避免双批次入口和统计口径分裂 | REQ-002 |
| ADR-ZJW-004 不新增 `zjw_mineru_results` | MinerU 产物已有 `files`、`processing_tasks`、`OcrBlock`、`ParsedPage` | REQ-008 |
| ADR-ZJW-005 单题专用 draft builder | 来源题界已确定，不应再交给通用切题器判断 | REQ-009 |
| ADR-ZJW-006 难度双轨 | 来源系数方向与内部难度不同，必须防误用 | REQ-005 |
| ADR-ZJW-007 fixture-first 测试 | 自动化测试不能依赖真实站点 | REQ-014 |

## 5. System Architecture

### 5.1 End-to-End Flow

```mermaid
flowchart TD
  Start["用户提交 URL"] --> Validate["校验域名、参数、MVP 限制"]
  Validate --> Batch["创建 import_batches"]
  Batch --> UrlType{"详情页 URL?"}
  UrlType -- "否，列表页" --> Discover["Collector 收集详情页链接"]
  UrlType -- "是" --> DetailList["详情页 URL 列表"]
  Discover --> DetailList
  DetailList --> SkipPaper{"来源试卷已存在且未 refresh?"}
  SkipPaper -- "是" --> PaperSkipped["标记 paper skipped"]
  SkipPaper -- "否" --> Download["低频下载 raw HTML"]
  Download --> PaperRow["写 zjw_source_papers"]
  PaperRow --> Parse["解析来源题和细目表"]
  Parse --> QuestionRows["写 zjw_source_questions"]
  QuestionRows --> Render["图片本地化并渲染 PDF/PNG"]
  Render --> RenderCheck{"PNG 非空且 PDF 可打开?"}
  RenderCheck -- "否" --> Failed["来源题 failed"]
  RenderCheck -- "是" --> RenderRow["写 zjw_question_renders"]
  RenderRow --> FileBridge["创建或复用 File/ProcessingTask/link"]
  FileBridge --> MinerU["运行现有 MinerU stage"]
  MinerU --> MinerUOk{"MinerU succeeded?"}
  MinerUOk -- "否" --> MinerUFailed["task/file/link failed"]
  MinerUOk -- "是" --> Draft["Single Draft Builder 创建 1 个草稿"]
  Draft --> Link["更新 zjw_question_draft_links"]
  Link --> Classify["来源标签 + 现有分类服务"]
  Classify --> Review["审核页对照 PNG/Markdown/元数据"]
  Review --> Publish{"人工发布?"}
  Publish -- "否" --> Pending["草稿待审"]
  Publish -- "是" --> Question["写 questions 并回写 question_id"]
```

### 5.2 Sequence Diagram

```mermaid
sequenceDiagram
  participant U as User
  participant API as ZJW API
  participant C as Collector
  participant P as Parser
  participant R as Renderer
  participant B as File Bridge
  participant T as ProcessingTask
  participant M as MinerU Stage
  participant D as Draft Builder
  participant DB as PostgreSQL

  U->>API: POST /api/v1/zjw/imports/urls
  API->>DB: create import_batch
  API->>C: collect urls with skip list
  C->>DB: upsert source_papers
  C->>P: parse raw HTML
  P->>DB: insert source_questions
  P->>R: render each source_question
  R->>DB: insert question_renders
  R->>B: bridge render PDF
  B->>DB: create File + ProcessingTask + draft_link
  B->>T: dispatch existing import task
  T->>M: run mineru stage
  M->>DB: write OcrBlock + ParsedPage + task stage
  T->>D: route ZJW single-question split
  D->>DB: create QuestionDraft and update link
  T->>DB: run classification and update statuses
  API-->>U: batch/task ids and status
```

### 5.3 API Design

#### 5.3.1 Endpoints

| Method | Path | Description | MVP |
|---|---|---|---|
| `POST` | `/api/v1/zjw/imports/urls` | 提交列表页/详情页 URL 并创建批次 | Yes |
| `POST` | `/api/v1/zjw/imports/browser-payload` | 浏览器侧结构化 payload 导入 | Contract only |
| `GET` | `/api/v1/zjw/imports/{batch_id}` | 查询 ZJW 批次、来源试卷、来源题和阶段状态 | Yes |
| `GET` | `/api/v1/zjw/questions/{source_question_id}` | 查询单题预览、来源元数据、关联 draft/question | Yes |
| `POST` | `/api/v1/zjw/questions/{source_question_id}/retry` | 从指定阶段重试单题 | Yes |
| `GET` | `/api/v1/zjw/assets/questions/{source_question_id}/preview.png` | 受控读取单题 PNG | Yes |

#### 5.3.2 `POST /api/v1/zjw/imports/urls`

Request:

```json
{
  "urls": ["https://zujuan.xkw.com/gzsx/shijuan/123p1.html"],
  "limit_per_page": 10,
  "delay_ms": 5000,
  "subject": "math",
  "stage": "高中",
  "grade": "高一",
  "render": true,
  "refresh": false
}
```

Response `202`:

```json
{
  "batch_id": "uuid",
  "status": "running",
  "paper_count": 0,
  "question_count": 0,
  "skipped_count": 0,
  "polling_url": "/api/v1/zjw/imports/{batch_id}"
}
```

Errors:

| Status | Code | Case |
|---|---|---|
| 400 | `INVALID_ARGUMENT` | URL 为空、delay 太低、limit 超范围 |
| 422 | `UNSUPPORTED_SOURCE_URL` | 域名或 URL 形态不支持 |
| 429 | `ZJW_RATE_LIMITED` | 同租户已有运行中的 ZJW 采集任务 |
| 500 | `ZJW_COLLECT_FAILED` | 脚本失败且非 blocked |

#### 5.3.3 `GET /api/v1/zjw/imports/{batch_id}`

Response:

```json
{
  "batch_id": "uuid",
  "status": "running",
  "summary": {
    "paper_count": 1,
    "question_count": 12,
    "rendered_count": 9,
    "draft_created_count": 8,
    "failed_count": 1,
    "skipped_count": 2
  },
  "papers": [
    {
      "paper_id": "uuid",
      "title": "试卷标题",
      "url": "https://zujuan.xkw.com/...",
      "status": "parsed",
      "question_count": 12
    }
  ],
  "questions": [
    {
      "source_question_id": "uuid",
      "question_no": "1",
      "question_type": "choice",
      "difficulty_coefficient": 0.85,
      "difficulty_hint": "基础",
      "knowledge_points": ["函数概念与定义域"],
      "status": "draft_created",
      "file_id": "uuid",
      "task_id": "uuid",
      "draft_id": "uuid",
      "question_id": null,
      "preview_png_url": "/api/v1/zjw/assets/questions/{id}/preview.png"
    }
  ]
}
```

#### 5.3.4 `GET /api/v1/zjw/questions/{source_question_id}`

Response:

```json
{
  "source_question_id": "uuid",
  "paper": {
    "paper_id": "uuid",
    "title": "试卷标题",
    "url": "https://zujuan.xkw.com/..."
  },
  "metadata": {
    "question_no": "1",
    "question_type_source": "单选题",
    "question_type_norm": "choice",
    "difficulty_coefficient": 0.85,
    "difficulty_hint": "基础",
    "knowledge_points": ["函数概念与定义域"],
    "quality_flags": []
  },
  "artifacts": {
    "preview_png_url": "/api/v1/zjw/assets/questions/{id}/preview.png",
    "pdf_path": "storage/zjw/...",
    "markdown": "# MinerU full.md 摘要"
  },
  "links": {
    "render_id": "uuid",
    "file_id": "uuid",
    "processing_task_id": "uuid",
    "draft_id": "uuid",
    "question_id": null
  }
}
```

#### 5.3.5 `POST /api/v1/zjw/questions/{source_question_id}/retry`

Request:

```json
{
  "from": "render",
  "refresh": false
}
```

`from` allowed values: `parse`、`render`、`mineru`、`draft`、`classify`。

Response:

```json
{
  "source_question_id": "uuid",
  "status": "queued",
  "task_id": "uuid",
  "polling_url": "/api/v1/zjw/questions/{source_question_id}"
}
```

### 5.4 Data Models

#### 5.4.1 Existing Tables Reused

| Existing Table | How It Is Used | What Not To Add |
|---|---|---|
| `import_batches` | ZJW 导入的用户可见批次 | 不新增 `zjw_batches` |
| `files` | 每个单题 PDF 一个文件记录 | 不新增独立 MinerU 文件表 |
| `processing_tasks` | 单题 MinerU/draft/classify 状态 | 不新增平行任务状态机 |
| `OcrBlock` / `ParsedPage` | MinerU 结构化产物和审核来源定位 | 不新增 `zjw_mineru_results` |
| `question_drafts` | 审核前题目内容 | 不新增来源元数据大字段 |
| `question_metadata_suggestions` | 来源标签和 LLM 分类建议 | 不把外部知识点直接写死为正式元数据 |
| `questions` | 审核发布后的正式题库 | 来源题不得绕过审核直接发布 |

#### 5.4.2 ERD

```mermaid
erDiagram
  IMPORT_BATCHES ||--o{ FILES : contains
  IMPORT_BATCHES ||--o{ ZJW_SOURCE_PAPERS : groups
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SOURCE_QUESTIONS : has
  ZJW_SOURCE_QUESTIONS ||--o{ ZJW_QUESTION_RENDERS : renders
  ZJW_SOURCE_QUESTIONS ||--o{ ZJW_QUESTION_DRAFT_LINKS : links
  ZJW_QUESTION_RENDERS ||--o{ ZJW_QUESTION_DRAFT_LINKS : uses
  FILES ||--o{ PROCESSING_TASKS : runs
  FILES ||--o{ QUESTION_DRAFTS : produces
  PROCESSING_TASKS ||--o{ ZJW_QUESTION_DRAFT_LINKS : tracked_by
  QUESTION_DRAFTS ||--o| ZJW_QUESTION_DRAFT_LINKS : source
  QUESTIONS ||--o| ZJW_QUESTION_DRAFT_LINKS : published_as

  IMPORT_BATCHES {
    uuid id PK
    uuid tenant_id
    uuid user_id
    string name
  }
  FILES {
    uuid id PK
    uuid tenant_id
    uuid import_batch_id FK
    string storage_path
    string content_hash
  }
  PROCESSING_TASKS {
    uuid id PK
    uuid tenant_id
    uuid file_id FK
    string status
    json stages
  }
  QUESTION_DRAFTS {
    uuid id PK
    uuid tenant_id
    uuid file_id FK
    string review_status
  }
  QUESTIONS {
    uuid id PK
    uuid tenant_id
    string content_hash
  }
  ZJW_SOURCE_PAPERS {
    uuid id PK
    uuid tenant_id
    uuid import_batch_id FK
    string source_site
    string url
    string status
  }
  ZJW_SOURCE_QUESTIONS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    string question_no
    numeric difficulty_coefficient
    string status
  }
  ZJW_QUESTION_RENDERS {
    uuid id PK
    uuid tenant_id
    uuid source_question_id FK
    string render_hash
    string status
  }
  ZJW_QUESTION_DRAFT_LINKS {
    uuid id PK
    uuid tenant_id
    uuid source_question_id FK
    uuid render_id FK
    uuid file_id FK
    uuid processing_task_id FK
    uuid draft_id FK
    uuid question_id FK
    string status
  }
```

#### 5.4.3 `zjw_source_papers`

One row = one source paper detail page.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `user_id` | `UUID` | Yes | creator |
| `import_batch_id` | `UUID` | Yes | FK -> `import_batches.id` |
| `source_site` | `VARCHAR(64)` | Yes | default `zujuan.xkw.com` |
| `url` | `VARCHAR(1024)` | Yes | normalized detail URL without fragment |
| `canonical_url` | `VARCHAR(1024)` | No | page canonical URL |
| `title` | `VARCHAR(512)` | No | paper title |
| `subject` | `VARCHAR(64)` | No | e.g. `math` |
| `stage` | `VARCHAR(64)` | No | e.g. `高中` |
| `grade` | `VARCHAR(64)` | No | e.g. `高一` |
| `raw_html_path` | `VARCHAR(1024)` | No | cached detail HTML |
| `raw_html_hash` | `CHAR(64)` | No | SHA-256 |
| `parser_version` | `VARCHAR(64)` | No | last parser version |
| `status` | `VARCHAR(32)` | Yes | `pending/downloaded/parsed/skipped/blocked/failed` |
| `question_count` | `INTEGER` | Yes | default `0` |
| `skipped_question_count` | `INTEGER` | Yes | default `0` |
| `report_json` | `JSONB` | Yes | default `{}` |
| `error_code` | `VARCHAR(64)` | No | machine-readable |
| `error_message` | `TEXT` | No | operator-readable |
| `last_downloaded_at` | `TIMESTAMPTZ` | No | last successful download |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | `import_batch_id -> import_batches.id` |
| Unique | `(tenant_id, source_site, url)` |
| Partial Unique | `(tenant_id, source_site, canonical_url) WHERE canonical_url IS NOT NULL` |
| Index | `(import_batch_id, updated_at)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, raw_html_hash)` |

#### 5.4.4 `zjw_source_questions`

One row = one source question parsed from HTML.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `paper_id` | `UUID` | Yes | FK -> `zjw_source_papers.id` |
| `source_site` | `VARCHAR(64)` | Yes | redundant for uniqueness |
| `source_url` | `VARCHAR(1024)` | Yes | source page snapshot |
| `external_question_id` | `VARCHAR(128)` | No | page question id if present |
| `question_no` | `VARCHAR(32)` | No | raw number |
| `display_question_no` | `VARCHAR(64)` | No | display label |
| `question_type_source` | `VARCHAR(64)` | No | original type text |
| `question_type_norm` | `VARCHAR(32)` | No | `choice/fill_blank/subjective/proof/unknown` |
| `difficulty_coefficient` | `NUMERIC(5,4)` | No | original source coefficient |
| `difficulty_hint` | `VARCHAR(16)` | No | `基础/中等/拔高` |
| `knowledge_points_json` | `JSONB` | Yes | default `[]` |
| `remark` | `TEXT` | No | table remark |
| `raw_html_path` | `VARCHAR(1024)` | Yes | source question HTML fragment |
| `answer_html_path` | `VARCHAR(1024)` | No | source answer HTML |
| `solution_html_path` | `VARCHAR(1024)` | No | source solution HTML |
| `raw_text` | `TEXT` | No | normalized text for debug/hash |
| `dom_hash` | `CHAR(64)` | Yes | question DOM hash |
| `text_hash` | `CHAR(64)` | No | normalized text hash |
| `metadata_json` | `JSONB` | Yes | default `{}` |
| `quality_flags_json` | `JSONB` | Yes | default `[]` |
| `status` | `VARCHAR(32)` | Yes | `parsed/rendered/mineru_done/draft_created/published/failed/skipped` |
| `current_render_id` | `UUID` | No | FK -> `zjw_question_renders.id` |
| `current_file_id` | `UUID` | No | FK -> `files.id` |
| `current_task_id` | `UUID` | No | FK -> `processing_tasks.id` |
| `current_draft_id` | `UUID` | No | FK -> `question_drafts.id` |
| `current_question_id` | `UUID` | No | FK -> `questions.id` |
| `error_code` | `VARCHAR(64)` | No | current failure code |
| `error_message` | `TEXT` | No | current failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | `paper_id -> zjw_source_papers.id` |
| FK | nullable current pointers to render/file/task/draft/question |
| Partial Unique | `(tenant_id, source_site, external_question_id) WHERE external_question_id IS NOT NULL` |
| Unique | `(tenant_id, paper_id, question_no, dom_hash)` |
| Index | `(paper_id, question_no)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, current_draft_id)` |
| Index | `(tenant_id, current_question_id)` |
| Index | `(tenant_id, dom_hash, text_hash)` |

#### 5.4.5 `zjw_question_renders`

One row = one render attempt/version for a source question.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `source_question_id` | `UUID` | Yes | FK -> `zjw_source_questions.id` |
| `render_version` | `VARCHAR(64)` | Yes | e.g. `zjw-render-v1` |
| `normalized_html_path` | `VARCHAR(1024)` | Yes | local HTML after asset rewrite |
| `asset_dir` | `VARCHAR(1024)` | No | local assets |
| `asset_manifest_json` | `JSONB` | Yes | default `{}` |
| `pdf_path` | `VARCHAR(1024)` | No | MinerU input |
| `png_path` | `VARCHAR(1024)` | No | review preview |
| `render_hash` | `CHAR(64)` | Yes | normalized HTML + assets + version |
| `pdf_hash` | `CHAR(64)` | No | PDF hash |
| `png_hash` | `CHAR(64)` | No | PNG hash |
| `viewport_json` | `JSONB` | Yes | Playwright viewport/font params |
| `status` | `VARCHAR(32)` | Yes | `rendered/failed/superseded` |
| `error_code` | `VARCHAR(64)` | No | render failure code |
| `error_message` | `TEXT` | No | render failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | `source_question_id -> zjw_source_questions.id` |
| Unique | `(tenant_id, source_question_id, render_hash)` |
| Index | `(source_question_id, created_at)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, pdf_hash)` |

#### 5.4.6 `zjw_question_draft_links`

Bridge row from source question to render, file, task, draft and final question.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `source_question_id` | `UUID` | Yes | FK -> `zjw_source_questions.id` |
| `render_id` | `UUID` | Yes | FK -> `zjw_question_renders.id` |
| `file_id` | `UUID` | Yes | FK -> `files.id` |
| `processing_task_id` | `UUID` | No | FK -> `processing_tasks.id` |
| `draft_id` | `UUID` | No | FK -> `question_drafts.id` |
| `question_id` | `UUID` | No | FK -> `questions.id` |
| `markdown_hash` | `CHAR(64)` | No | normalized MinerU `full.md` hash |
| `metadata_snapshot` | `JSONB` | Yes | source metadata at draft creation |
| `status` | `VARCHAR(32)` | Yes | `active/superseded/published/failed` |
| `error_code` | `VARCHAR(64)` | No | failure code |
| `error_message` | `TEXT` | No | failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | source/render/file/task/draft/question pointers |
| Partial Unique | `(tenant_id, source_question_id) WHERE status = 'active'` |
| Partial Unique | `(tenant_id, draft_id) WHERE draft_id IS NOT NULL` |
| Partial Unique | `(tenant_id, question_id) WHERE question_id IS NOT NULL` |
| Index | `(tenant_id, file_id)` |
| Index | `(tenant_id, processing_task_id)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, markdown_hash)` |

### 5.5 Status Model

`zjw_source_questions.status` describes the ZJW source pipeline only. It does not replace `files.parse_status` or `processing_tasks.stages`.

```mermaid
stateDiagram-v2
  [*] --> parsed
  parsed --> rendered: render succeeded
  parsed --> failed: invalid DOM or render input
  rendered --> mineru_done: MinerU succeeded
  rendered --> failed: MinerU failed
  mineru_done --> draft_created: single draft linked
  draft_created --> published: review publish
  draft_created --> skipped: duplicate accepted
  failed --> parsed: retry from parse
  failed --> rendered: retry from render
  failed --> mineru_done: retry from mineru
  published --> [*]
  skipped --> [*]
```

Event mapping:

| Event | `zjw_source_questions.status` | Link status |
|---|---|---|
| HTML parsed | `parsed` | none |
| PDF/PNG rendered | `rendered` | none or old link `superseded` |
| File Bridge creates task | `rendered` | `active` with file/task |
| MinerU succeeded | `mineru_done` | `active` with `markdown_hash` |
| Draft created | `draft_created` | `active` with `draft_id` |
| Human publishes | `published` | `published` with `question_id` |
| Duplicate accepted | `skipped` | `superseded` or `active` retained for review |
| Any stage fails | `failed` | current link `failed` if link exists |

### 5.6 Storage Layout

```text
storage/zjw/
  batches/{import_batch_id}/
    export-report.json
    papers/{paper_id}/
      raw.html
      questions/{source_question_id}/
        raw.html
        answer.html
        solution.html
        normalized.html
        assets/
        render/
          question.pdf
          question.png

storage/{file_id}/
  mineru_output/
    full.md
    content_list_v2.json
    model.json
    images/
    pages/
```

Rules:

- Source files and render files are not overwritten. New parser/render versions create new rows and paths.
- Review PNG is exposed only through controlled API.
- Deleting an unpublished import follows existing `files` cleanup rules, but raw reports should remain unless the user explicitly purges the batch.

## 6. Policies and Tactics

### 6.1 Security and Compliance

- Do not save third-party credentials, cookies or browser sessions.
- Do not bypass login, captcha, payment or access limits.
- Validate URL scheme and hostname before collector runs.
- Use skip list and low default frequency. Real E2E requires manual trigger and `delay_ms >= 5000`.
- All storage asset APIs must validate path containment and file extension.
- Browser payload endpoint, when implemented, must accept only authenticated local app users and still validate source URL.

### 6.2 Error Handling

Error categories:

| Code | Meaning | Retry |
|---|---|---|
| `UNSUPPORTED_SOURCE_URL` | URL domain or pattern unsupported | No |
| `ZJW_BLOCKED` | login/captcha/paid/access limited | Manual only |
| `ZJW_COLLECT_FAILED` | collector failed | Yes from collect |
| `ZJW_PARSE_FAILED` | no usable question DOM | Yes from parse |
| `ZJW_ASSET_FAILED` | critical asset failed to localize | Yes from render |
| `ZJW_RENDER_BLANK` | PNG blank check failed | Yes from render |
| `ZJW_RENDER_FAILED` | Playwright/PDF/PNG failed | Yes from render |
| `ZJW_MINERU_FAILED` | MinerU task failed | Yes from mineru |
| `ZJW_DRAFT_FAILED` | single draft builder failed | Yes from draft |
| `ZJW_DUPLICATE` | duplicate existing source or published content | User decision |

Single question failure must not fail the whole batch unless every question fails.

### 6.3 Logging and Monitoring

Log with `tenant_id`, `batch_id`, `paper_id`, `source_question_id`, `render_id`, `file_id`, `task_id` when present.

Required counters:

- URL count, detail count, skipped count, blocked count.
- Parser question count and warning count.
- Render success/failure count.
- Blank PNG count.
- MinerU success/failure count.
- Draft created count.
- Duplicate candidate count.

### 6.4 Performance

- MVP runs low concurrency. Start with one paper download at a time and bounded render concurrency.
- Database status lists are indexed by `(tenant_id, status, updated_at)`.
- Duplicate checks use URL/canonical/hash before expensive rendering.
- Do not compute image hashes repeatedly; persist `pdf_hash` and `png_hash`.

### 6.5 Rollback

Rollback migration order:

1. Stop ZJW workers and collector dispatch.
2. Mark in-flight `zjw_source_questions` as `failed` with rollback error if needed.
3. Roll back API/frontend feature flag or route registration.
4. If migration rollback is needed, drop FKs/indexes first, then new tables in reverse dependency order:
   - `zjw_question_draft_links`
   - `zjw_question_renders`
   - `zjw_source_questions`
   - `zjw_source_papers`

Rollback must not touch existing `files`、`processing_tasks`、`question_drafts` or `questions` rows unless the user explicitly requests cleanup.

## 7. Detailed Design

### 7.1 URL Rules

Responsibilities:

- Normalize URL by stripping fragment.
- Allow only `http`/`https`.
- Allow only supported hosts: `zujuan.xkw.com` and explicitly approved variants.
- Detect detail URL with the math-tutor proven pattern equivalent to `/\d+p\d+\.html`.
- Build canonical URL when available.

Verification:

- Unit tests for valid/invalid hosts.
- Unit tests for list vs detail URL.
- Unit tests for fragment stripping.

### 7.2 Collector

Responsibilities:

- Build skip file from `zjw_source_papers`.
- Run Playwright collector with `--url`, `--limit`, `--delay-ms`, `--skip-file`, `--report`.
- Save `export-report.json`.
- Upsert source paper rows as `downloaded/skipped/blocked/failed`.

Implementation notes:

- The Node script should not write database rows directly.
- Collector subprocess timeout is based on URL count, limit and delay.
- `blocked` detection uses explicit report status or known login/captcha/paid markers.

### 7.3 Parser

Responsibilities:

- Parse paper title and metadata.
- Find question containers by selector profile.
- Extract raw question HTML, answer HTML, solution HTML.
- Extract table metadata by question number.
- Merge inline metadata and table metadata.
- Compute `dom_hash` and `text_hash`.
- Store parser version and warnings.

Quality rules:

- Missing answer/solution is warning.
- Missing question number is warning if DOM is valid.
- No usable question DOM is hard failure.
- Difficulty coefficient is stored as-is and converted separately.

Difficulty mapping:

| Source coefficient | `difficulty_hint` |
|---|---|
| `>= 0.80` | `基础` |
| `>= 0.55` and `< 0.80` | `中等` |
| `< 0.55` | `拔高` |
| `NULL` | `NULL` |

### 7.4 Asset Localizer

Responsibilities:

- Download remote images into `assets/`.
- Rewrite `src` to local relative paths.
- Reject path traversal.
- Record asset manifest with original URL, local path, hash, status and warning.

Hard failures:

- Critical question image cannot be fetched.
- Local path resolves outside the question asset directory.

### 7.5 Renderer

Responsibilities:

- Wrap question HTML in a stable print template.
- Use Playwright to generate PDF and PNG.
- Compute render hash, PDF hash and PNG hash.
- Check PNG is nonblank.
- Persist `zjw_question_renders`.

Default render parameters:

```json
{
  "viewport": {"width": 960, "height": 1400},
  "device_scale_factor": 2,
  "font_family": "Microsoft YaHei, Noto Sans CJK SC, sans-serif",
  "background": "white"
}
```

### 7.6 File Bridge

Responsibilities:

- Create or reuse `File` for render PDF.
- Set `file_type=pdf`, `content_hash=render_hash`, `import_batch_id` from source paper.
- Set source metadata fields such as `source_name`, `subject`, `stage`, `grade`, `license_type=reference`.
- Create `ProcessingTask` using existing `TaskType.parse_file` and stage template.
- Create active `zjw_question_draft_links`.
- Dispatch existing import pipeline with ZJW context.

Idempotency:

- If active link exists and `render_hash`/`file_id` are unchanged, do not create duplicate file/task.
- If a previous link failed, create a new link and mark old link `superseded` only when a new render/file is valid.

### 7.7 MinerU Integration

Responsibilities:

- Reuse existing `run_mineru_stage`.
- Persist `OcrBlock` and `ParsedPage` normally.
- Update existing task stage state normally.

ZJW-specific behavior:

- After MinerU success, route split stage to `draft_builder.py` when an active `zjw_question_draft_links` exists for `file_id`.
- Do not call generic LLM splitter for ZJW single-question file.

### 7.8 Single Draft Builder

Responsibilities:

- Read `storage/{file_id}/mineru_output/full.md`.
- Normalize Markdown.
- Create exactly one `QuestionDraft`.
- Populate answer/solution preferentially from source HTML converted to text/Markdown.
- Bind source pages/blocks from `OcrBlock` / `ParsedPage`.
- Compute stem/content hash.
- Update link with `draft_id` and `markdown_hash`.

Field mapping:

| `QuestionDraft` field | Source |
|---|---|
| `raw_markdown` | MinerU `full.md` |
| `stem_text` | MinerU Markdown normalized stem |
| `options_json` | Markdown option parser |
| `answer_text` | Source answer HTML first, MinerU fallback |
| `solution_text` | Source solution HTML first, MinerU fallback |
| `question_type` | `question_type_norm` first, rule fallback |
| `source_pages/source_bbox/source_block_ids` | existing OCR binding |
| `confidence` | render + Markdown + answer/solution + metadata completeness |

### 7.9 Classification Source Label Provider

Responsibilities:

- Query link by `draft_id`.
- Load source question metadata.
- Convert source knowledge points to candidate topic hints.
- Provide difficulty hint, not raw numeric coefficient, to classification prompt/features.

Rule:

- Never inject `【难度系数】0.85` into visible stem or raw prompt as if it were local difficulty.

### 7.10 Frontend

MVP frontend changes:

- Add URL import panel in import center or a dedicated source-import view.
- Add ZJW batch status view or extend current batch view.
- Add source metadata panel to review page:
  - preview PNG
  - source question type
  - difficulty coefficient
  - difficulty hint
  - knowledge points
  - source URL
  - parse/render/mineru/draft status
- Add retry action for failed source question.

Design constraint:

- Do not rebuild the whole review workflow. Existing draft edit/publish flow remains primary.

## 8. Appendix

### 8.1 Traceability Matrix

| Requirement | Design Component | Verification |
|---|---|---|
| REQ-001 | URL Rules, ZJW API | URL validation unit tests, API tests |
| REQ-002 | ImportBatch reuse, File Bridge | integration test asserts batch/file relation |
| REQ-003 | Collector, `zjw_source_papers` uniques | duplicate import test |
| REQ-004 | Parser, `zjw_source_questions` | HTML fixture parser tests |
| REQ-005 | difficulty mapping, source label provider | mapping unit tests, classification context test |
| REQ-006 | Asset localizer, Renderer | fake render + nonblank PNG tests |
| REQ-007 | File Bridge | file/task/link integration test |
| REQ-008 | MinerU integration | mock MinerU pipeline test |
| REQ-009 | Single Draft Builder | exactly-one-draft test |
| REQ-010 | `zjw_question_draft_links` | traceability API test |
| REQ-011 | Frontend/API preview | component/API contract tests |
| REQ-012 | Retry API | stage retry tests |
| REQ-013 | Collector policy | blocked fixture test |
| REQ-014 | Test strategy | CI does not call network |

### 8.2 Migration Summary

New migration should:

1. Create `zjw_source_papers`.
2. Create `zjw_source_questions`.
3. Create `zjw_question_renders`.
4. Create `zjw_question_draft_links`.
5. Add indexes and partial unique constraints.
6. Add SQLAlchemy models and export from `backend/app/models/__init__.py`.

No existing table alteration is required for MVP unless implementation discovers a missing index on existing `files`/`processing_tasks`.

### 8.3 MVP Readiness Gate

Planning is ready for `task.py start` only when:

- PRD, design and implementation plan have been reviewed.
- Browser payload MVP scope is confirmed or explicitly deferred.
- DB migration plan is accepted.
- Test fixtures and fake collector strategy are accepted.
- Implementation does not start from a dirty worktree unrelated to this task.
