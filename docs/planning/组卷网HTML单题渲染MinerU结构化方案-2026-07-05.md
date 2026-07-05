---
generated_by: Codex
generated_at: 2026-07-05T00:00:00+08:00
task_type: trellis-complex-planning
trellis_task: .trellis/tasks/07-05-zjw-single-question-mineru-import
status: planning
version: 3.0
---

# 组卷网单题渲染 MinerU 导入集成方案

> 本文档是复杂任务入口。正式生命周期产物在 `.trellis/tasks/07-05-zjw-single-question-mineru-import/`：
>
> - PRD: `prd.md`
> - 技术设计: `design.md`
> - 实施计划: `implement.md`

## 1. 当前结论

这是一个大的功能集成，不是“小改动”。

正确做法是按 Trellis 复杂任务生命周期推进：先完成 PRD、技术设计和实施计划，经确认后再启动任务实现。组卷网能力不应另起一套题库，也不应直接把 HTML 文本写入正式题库；它应作为现有 `math-agent` 导入系统的上游题源适配器。

最终链路：

```text
组卷网来源层
  URL -> 试卷 HTML -> 单题 DOM/元数据 -> 单题 PDF/PNG

math-agent 导入层
  单题 PDF -> File/ProcessingTask -> MinerU -> 单题 QuestionDraft -> 分类/审核/发布
```

关键决策：

- 复用 `import_batches`、`files`、`processing_tasks`、`question_drafts`、`question_metadata_suggestions`、`questions`。
- 新增 4 张来源追溯表：`zjw_source_papers`、`zjw_source_questions`、`zjw_question_renders`、`zjw_question_draft_links`。
- 不新增 `zjw_batches`，避免与现有导入批次体系冲突。
- 不新增 `zjw_mineru_results`，MinerU 产物继续由现有 `files`、`processing_tasks`、`OcrBlock`、`ParsedPage` 承载。
- 一道来源题生成一个 PDF/PNG、一个 `File`、一个 MinerU 任务、一个 `QuestionDraft`。
- 组卷网单题路径不调用通用 LLM splitter 判断题目边界。
- 难度系数原样保存，`0.85` 表示更容易，转换为 `基础/中等/拔高` 后再参与分类上下文。
- 自动化测试只使用 fixture、fake collector、fake renderer、mock MinerU，不访问真实组卷网页面。

## 2. 任务生命周期

```mermaid
flowchart TD
  Create["创建 Trellis 任务\n07-05-zjw-single-question-mineru-import"] --> PRD["Phase 1.1 PRD\n目标/范围/验收"]
  PRD --> Design["Phase 1.1 Design\n架构/数据库/API/流程图"]
  Design --> ImplementPlan["Phase 1.1 Implement Plan\n分阶段实施/门禁/回滚"]
  ImplementPlan --> Review["人工评审\n确认 MVP 和风险"]
  Review --> Start{"task.py start?"}
  Start -- "否" --> Review
  Start -- "是" --> Execute["Phase 2 Execute\n按阶段实现"]
  Execute --> Check["Phase 2/3 Check\nlint/test/migration/build"]
  Check --> Commit["Phase 3 Commit\n每个可验收小任务提交"]
  Commit --> Finish["Phase 3 Finish\n总结/归档"]
```

当前状态：planning。尚未启动实现。

## 3. 产物地图

| 生命周期产物 | 文件 | 内容边界 |
|---|---|---|
| PRD | `.trellis/tasks/07-05-zjw-single-question-mineru-import/prd.md` | 目标、范围、需求、验收标准、MVP 默认决策 |
| 技术设计 | `.trellis/tasks/07-05-zjw-single-question-mineru-import/design.md` | SDD 八段式、框架图、流程图、ERD、字段级表设计、API、状态机、回滚 |
| 实施计划 | `.trellis/tasks/07-05-zjw-single-question-mineru-import/implement.md` | Phase 0-8 实施顺序、每阶段验收、质量门禁、风险文件 |
| 实现上下文 | `.trellis/tasks/07-05-zjw-single-question-mineru-import/implement.jsonl` | 后续实现 agent 需要读取的规范和研究资料 |
| 检查上下文 | `.trellis/tasks/07-05-zjw-single-question-mineru-import/check.jsonl` | 后续 review/check agent 需要读取的规范和联调指南 |

## 4. 需求边界

范围内：

- 用户提交组卷网列表页 URL 或详情页 URL。
- 系统低频采集详情页 HTML，生成可读下载报告。
- 系统解析试卷标题、单题 DOM、题号、题型、答案、解析、难度系数、详细知识点。
- 每道题单独生成 PDF/PNG。
- PDF 进入现有 MinerU 三阶段链路。
- 每个成功 MinerU 的单题生成且只生成一个草稿。
- 审核页展示单题 PNG、MinerU Markdown 和来源元数据。
- 发布后可追溯到来源试卷 URL、来源题、render、file、task、draft。

范围外：

- 不做登录态、验证码、付费资源、访问限制绕过。
- 不保存第三方账号、密码、Cookie。
- 不绕过审核直接发布。
- 不把 HTML 纯文本当作最终题面。
- 第一版不实现智能组卷算法。
- 浏览器 payload 入口默认不进 MVP，只保留设计兼容。

## 5. 框架图

```mermaid
flowchart LR
  subgraph Client["前端/人工入口"]
    URLForm["URL 导入表单"]
    ImportCenter["导入中心"]
    ReviewPage["审核页"]
  end

  subgraph Api["FastAPI /api/v1"]
    ZjwApi["zjw router"]
    FileApi["files/tasks"]
    DraftApi["question-drafts"]
  end

  subgraph ZjwDomain["组卷网来源域"]
    Collector["Collector\nURL/低频下载/报告"]
    Parser["Parser\nHTML 题块/答案解析/细目表"]
    Renderer["Renderer\n图片本地化/PDF/PNG"]
    Bridge["File Bridge\nrender -> File/Task"]
    Builder["Single Draft Builder\nfull.md -> 1 draft"]
    LabelProvider["Source Label Provider\n知识点/难度提示"]
  end

  subgraph Existing["现有导入系统"]
    MinerU["MinerU Stage"]
    Normalizer["OcrBlock/ParsedPage"]
    Classifier["Classification"]
    Publisher["Review/Publish"]
  end

  subgraph DB["PostgreSQL"]
    ZjwTables["zjw_source_* / zjw_question_*"]
    CoreTables["import_batches/files/tasks/drafts/questions"]
  end

  subgraph Storage["storage/"]
    ZjwStorage["storage/zjw/..."]
    MinerUStorage["storage/{file_id}/mineru_output/..."]
  end

  URLForm --> ZjwApi
  ZjwApi --> Collector --> Parser --> Renderer --> Bridge --> FileApi
  Bridge --> MinerU --> Normalizer --> Builder --> Classifier --> DraftApi --> ReviewPage --> Publisher
  ImportCenter --> FileApi
  Collector --> ZjwStorage
  Parser --> ZjwTables
  Renderer --> ZjwStorage
  Bridge --> CoreTables
  Normalizer --> MinerUStorage
  Normalizer --> CoreTables
  Builder --> CoreTables
  Builder --> ZjwTables
  LabelProvider --> Classifier
  Publisher --> CoreTables
  Publisher --> ZjwTables
```

## 6. 主流程图

```mermaid
flowchart TD
  Start["用户提交列表页/详情页 URL"] --> Validate["校验 URL 和导入参数"]
  Validate --> Batch["创建 import_batches"]
  Batch --> Discover{"是否详情页 URL?"}
  Discover -- "否，列表页" --> CollectLinks["Collector 收集详情页链接"]
  Discover -- "是" --> DetailUrls["详情页 URL 列表"]
  CollectLinks --> DetailUrls
  DetailUrls --> SkipKnown{"来源试卷已存在且未 refresh?"}
  SkipKnown -- "是" --> MarkSkipped["记录 skipped"]
  SkipKnown -- "否" --> Download["低频下载详情页 HTML"]
  Download --> ParsePaper["写入 zjw_source_papers"]
  ParsePaper --> ParseQuestions["写入 zjw_source_questions"]
  ParseQuestions --> RenderOne["单题图片本地化并生成 PDF/PNG"]
  RenderOne --> RenderOk{"PNG 非空且 PDF 可打开?"}
  RenderOk -- "否" --> RenderFailed["来源题 failed"]
  RenderOk -- "是" --> CreateFile["File Bridge 创建 File/ProcessingTask/link"]
  CreateFile --> MinerU["现有 MinerU stage"]
  MinerU --> MinerUOk{"MinerU 成功?"}
  MinerUOk -- "否" --> MinerUFailed["task/file/link failed"]
  MinerUOk -- "是" --> BuildDraft["Single Draft Builder\n生成 1 个 QuestionDraft"]
  BuildDraft --> LinkDraft["更新 zjw_question_draft_links"]
  LinkDraft --> Classify["来源标签 + 现有分类服务"]
  Classify --> Review["审核页\nPNG + Markdown + 来源元数据"]
  Review --> Publish{"人工发布?"}
  Publish -- "否" --> Pending["草稿待审"]
  Publish -- "是" --> Question["写入 questions 并回写 question_id"]
```

## 7. 数据库设计

### 7.1 复用现有表

| 表 | 复用方式 | 本方案不新增 |
|---|---|---|
| `import_batches` | 组卷网导入的用户可见批次 | 不新增 `zjw_batches` |
| `files` | 每道题 PDF 作为一个文件 | 不新增独立 MinerU 文件表 |
| `processing_tasks` | 单题 MinerU/draft/classify 状态 | 不新增平行任务状态机 |
| `OcrBlock` / `ParsedPage` | MinerU 结构化产物和审核溯源 | 不新增 `zjw_mineru_results` |
| `question_drafts` | 审核前可编辑草稿 | 不新增来源元数据大字段 |
| `question_metadata_suggestions` | 保存来源标签或 LLM 分类建议 | 不把外部知识点直接写死 |
| `questions` | 审核发布后的正式题库 | 来源题不得直接发布 |

### 7.2 ERD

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

  ZJW_SOURCE_PAPERS {
    uuid id PK
    uuid tenant_id
    uuid user_id
    uuid import_batch_id FK
    string source_site
    string url
    string status
    string raw_html_hash
  }
  ZJW_SOURCE_QUESTIONS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    string external_question_id
    string question_no
    numeric difficulty_coefficient
    string difficulty_hint
    string dom_hash
    string status
  }
  ZJW_QUESTION_RENDERS {
    uuid id PK
    uuid tenant_id
    uuid source_question_id FK
    string render_hash
    string pdf_path
    string png_path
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

### 7.3 新增表一览

#### `zjw_source_papers`

一行表示一个组卷网试卷详情页，是“是否下载过”和“这张试卷解析情况”的事实源。

| 类别 | 字段 |
|---|---|
| 主键/归属 | `id`、`tenant_id`、`user_id`、`import_batch_id` |
| 来源定位 | `source_site`、`url`、`canonical_url`、`title`、`subject`、`stage`、`grade` |
| 原始证据 | `raw_html_path`、`raw_html_hash`、`parser_version`、`report_json` |
| 状态统计 | `status`、`question_count`、`skipped_question_count`、`last_downloaded_at` |
| 错误/审计 | `error_code`、`error_message`、`created_at`、`updated_at` |

约束和索引：

- FK：`import_batch_id -> import_batches.id`
- Unique：`(tenant_id, source_site, url)`
- Partial unique：`(tenant_id, source_site, canonical_url) WHERE canonical_url IS NOT NULL`
- Index：`(import_batch_id, updated_at)`、`(tenant_id, status, updated_at)`、`(tenant_id, raw_html_hash)`

#### `zjw_source_questions`

一行表示一个从 HTML 中识别出的来源题，保存题目边界、原始元数据和当前处理指针。

| 类别 | 字段 |
|---|---|
| 主键/归属 | `id`、`tenant_id`、`paper_id` |
| 来源定位 | `source_site`、`source_url`、`external_question_id`、`question_no`、`display_question_no` |
| 题目元数据 | `question_type_source`、`question_type_norm`、`difficulty_coefficient`、`difficulty_hint`、`knowledge_points_json`、`remark` |
| HTML 证据 | `raw_html_path`、`answer_html_path`、`solution_html_path`、`raw_text`、`dom_hash`、`text_hash` |
| 扩展/质量 | `metadata_json`、`quality_flags_json` |
| 状态指针 | `status`、`current_render_id`、`current_file_id`、`current_task_id`、`current_draft_id`、`current_question_id` |
| 错误/审计 | `error_code`、`error_message`、`created_at`、`updated_at` |

约束和索引：

- FK：`paper_id -> zjw_source_papers.id`
- Nullable FK：`current_render_id`、`current_file_id`、`current_task_id`、`current_draft_id`、`current_question_id`
- Partial unique：`(tenant_id, source_site, external_question_id) WHERE external_question_id IS NOT NULL`
- Unique：`(tenant_id, paper_id, question_no, dom_hash)`
- Index：`(paper_id, question_no)`、`(tenant_id, status, updated_at)`、`(tenant_id, current_draft_id)`、`(tenant_id, current_question_id)`、`(tenant_id, dom_hash, text_hash)`

#### `zjw_question_renders`

一行表示一次单题渲染。渲染样式、图片本地化规则或 HTML 输入变化时生成新行，旧行不覆盖。

| 类别 | 字段 |
|---|---|
| 主键/归属 | `id`、`tenant_id`、`source_question_id` |
| 渲染输入 | `render_version`、`normalized_html_path`、`asset_dir`、`asset_manifest_json`、`viewport_json` |
| 渲染产物 | `pdf_path`、`png_path`、`render_hash`、`pdf_hash`、`png_hash` |
| 状态/错误 | `status`、`error_code`、`error_message`、`created_at`、`updated_at` |

约束和索引：

- FK：`source_question_id -> zjw_source_questions.id`
- Unique：`(tenant_id, source_question_id, render_hash)`
- Index：`(source_question_id, created_at)`、`(tenant_id, status, updated_at)`、`(tenant_id, pdf_hash)`

#### `zjw_question_draft_links`

桥接来源题、渲染产物、`File`、任务、草稿和正式题。审核页展示来源元数据和发布后回溯都从这里进入。

| 类别 | 字段 |
|---|---|
| 主键/归属 | `id`、`tenant_id` |
| 关联链路 | `source_question_id`、`render_id`、`file_id`、`processing_task_id`、`draft_id`、`question_id` |
| 内容快照 | `markdown_hash`、`metadata_snapshot` |
| 状态/错误 | `status`、`error_code`、`error_message`、`created_at`、`updated_at` |

约束和索引：

- FK：`source_question_id`、`render_id`、`file_id`、`processing_task_id`、`draft_id`、`question_id`
- Partial unique：`(tenant_id, source_question_id) WHERE status = 'active'`
- Partial unique：`(tenant_id, draft_id) WHERE draft_id IS NOT NULL`
- Partial unique：`(tenant_id, question_id) WHERE question_id IS NOT NULL`
- Index：`(tenant_id, file_id)`、`(tenant_id, processing_task_id)`、`(tenant_id, status, updated_at)`、`(tenant_id, markdown_hash)`

### 7.4 状态流转

```mermaid
stateDiagram-v2
  [*] --> parsed
  parsed --> rendered: render succeeded
  parsed --> failed: invalid DOM or render input
  rendered --> mineru_done: MinerU succeeded
  rendered --> failed: MinerU failed
  mineru_done --> draft_created: draft linked
  draft_created --> published: review publish
  draft_created --> skipped: duplicate accepted
  failed --> parsed: retry from parse
  failed --> rendered: retry from render
  failed --> mineru_done: retry from mineru
  published --> [*]
  skipped --> [*]
```

## 8. API 设计

| Method | Path | 用途 | MVP |
|---|---|---|---|
| `POST` | `/api/v1/zjw/imports/urls` | 提交列表页/详情页 URL 并创建批次 | 是 |
| `POST` | `/api/v1/zjw/imports/browser-payload` | 浏览器侧结构化 payload 导入 | 只保留契约 |
| `GET` | `/api/v1/zjw/imports/{batch_id}` | 查询批次、来源试卷、来源题、阶段状态 | 是 |
| `GET` | `/api/v1/zjw/questions/{source_question_id}` | 查询单题 PNG、Markdown、来源元数据和关联对象 | 是 |
| `POST` | `/api/v1/zjw/questions/{source_question_id}/retry` | 从 `parse/render/mineru/draft/classify` 指定阶段重试 | 是 |
| `GET` | `/api/v1/zjw/assets/questions/{source_question_id}/preview.png` | 受控读取单题 PNG | 是 |

## 9. 实施阶段

```mermaid
flowchart TD
  F["Phase 0\nFixture 和参考样本"] --> M["Phase 1\n数据模型和迁移"]
  M --> P["Phase 2\nURL 规则、Collector、Parser"]
  P --> A["Phase 3\nZJW API 和批次状态"]
  P --> R["Phase 4\n图片本地化和单题渲染"]
  R --> B["Phase 5\nFile Bridge 和任务调度"]
  B --> D["Phase 6\nMinerU 路由和单题草稿"]
  D --> C["Phase 7\n分类上下文和审核展示"]
  C --> E["Phase 8\n端到端验收和清理"]
```

每个阶段的详细交付物、验收标准、建议提交信息和回滚点见 `.trellis/tasks/07-05-zjw-single-question-mineru-import/implement.md`。

## 10. 质量门禁

后端改动：

```bash
cd /home/meng/projects/math-agent/backend
ruff check app/
python -m pytest tests/
```

模型/迁移改动：

```bash
cd /home/meng/projects/math-agent/backend
alembic upgrade head
```

前端改动：

```bash
cd /home/meng/projects/math-agent/frontend
npm run lint
npm test
npm run build
```

联调/导入实测遵守 `docs/guides/前后端联调测试指南.md`，默认通过 `scripts/start-dev-services.ps1` 启动本地服务。

## 11. 待确认问题

唯一仍需确认的产品范围点：

> MVP 是否只做 URL + fixture/fake collector 闭环，浏览器 payload 放第二阶段？

推荐答案：是。先把来源表、单题渲染、File Bridge、MinerU、草稿审核链路跑通；浏览器 payload 入口在数据模型和 API 上预留，但不阻塞 MVP。

## 12. 变更记录

| 日期 | 版本 | 变更内容 |
|---|---|---|
| 2026-07-05 | 1.0 | 初始 HTML 定界、单题渲染、MinerU Markdown 入库方案 |
| 2026-07-05 | 2.0 | 参考 `math-tutor` 重写，引入来源暂存、File Bridge、难度系数方向修正 |
| 2026-07-05 | 2.1 | 补齐框架图、主流程图、数据库 ERD、字段级表设计、索引约束 |
| 2026-07-05 | 3.0 | 改为 Trellis 复杂任务生命周期文档，正式拆分 PRD、技术设计和实施计划 |
