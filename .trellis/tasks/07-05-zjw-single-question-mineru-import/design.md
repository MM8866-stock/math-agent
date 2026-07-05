# 组卷网试卷规则切题 MinerU 导入集成技术设计

## 1. Introduction

### 1.1 Purpose

本文档定义 `math-agent` 中“组卷网试卷规则切题 MinerU 导入集成”的技术方案，供后端、前端、测试和后续实现 agent 使用。

方案已经从上一版“每题 PDF 调 MinerU”调整为“整卷一次 MinerU + 纯试卷规则切题”。调整原因是 MinerU 按次收费，单题调用会显著放大费用和耗时；而组卷网题目基本以成套试卷出现，题号、题型、答案解析和细目表足够支撑规则切题。

### 1.2 Scope

范围内：

- URL 采集：手动单 URL、批量 URL、列表页、详情页、浏览器 payload `source_url`、低频采集、跳过已知 URL。
- URL 来源追溯：记录用户提交 URL、collector 派生详情页 URL、browser payload `source_url` 和最终来源试卷 URL 的映射。
- HTML 解析：试卷详情页、来源题 DOM、答案解析、细目表、难度系数、知识点。
- 整卷渲染：整张试卷 HTML/PDF，单题 PNG/HTML 仅用于审核预览。
- MinerU 复用：每张来源试卷默认一次 MinerU，复用现有 `OcrBlock` / `ParsedPage` / `full.md`。
- 切题策略：纯试卷规则切题；讲义 LLM 辅助切题；组卷网默认走纯试卷规则切题。
- 草稿生成：一次整卷 MinerU 结果生成多道 `QuestionDraft`。
- 来源追溯：来源试卷、来源题、整卷 render、split run、file、task、draft、question 全链路可查。
- 审核交互：队列式审核、按需来源抽屉/标签页/弹窗，不做高密度大杂烩页面。
- 数据库迁移、API 合约、存储布局、测试策略、回滚策略。

范围外：

- 登录态、验证码、付费内容、访问限制绕过。
- 保存第三方账号、密码、Cookie 或浏览器会话。
- 绕过审核直接发布正式题。
- 智能组卷算法本身。
- 组卷网纯试卷默认 LLM 切题。
- 组卷网按题调用 MinerU 的默认路径。

### 1.3 Definitions and Acronyms

| Term | Definition |
|---|---|
| ZJW | 组卷网/学科网题源页面，主要指 `zujuan.xkw.com` |
| URL 输入证据 | 用户、浏览器 payload 或 collector 本次提交/发现的一条 URL 记录，对应 `zjw_import_url_inputs` |
| 来源试卷 | 一个组卷网试卷详情页，对应 `zjw_source_papers` |
| 来源题 | 从 HTML 中识别出的单题来源证据，对应 `zjw_source_questions` |
| Paper Render | 整张试卷渲染产物，对应 `zjw_paper_renders` |
| Split Run | 一次切题运行，记录策略、版本、证据和质量汇总 |
| Pure Paper | 题号连续、题型分区明确的成套试卷 |
| Handout | 知识点讲解 + 例题 + 练习混排的讲义 |
| Difficulty Coefficient | 来源页面难度系数，通常数值越高越容易 |

### 1.4 References

- PRD: [prd.md](./prd.md)
- 实施计划: [implement.md](./implement.md)
- 入口文档: [docs/planning/组卷网HTML单题渲染MinerU结构化方案-2026-07-05.md](../../../docs/planning/组卷网HTML单题渲染MinerU结构化方案-2026-07-05.md)
- 通用结构化引擎: [docs/design/通用题目结构化引擎设计.md](../../../docs/design/通用题目结构化引擎设计.md)
- math-tutor 参考方案: `/mnt/c/Users/Meng/Documents/CodexProject/math-tutor/XKW_SMART_PAPER_TECHNICAL_DESIGN.md`
- math-tutor 参考实现: `backend/services/xkw_adapter.py`、`backend/services/zjw_service.py`、`backend/repositories/zjw_repository.py`、`backend/zjw_database.py`

## 2. System Overview

### 2.1 System Context

现有 `math-agent` 主链路是“文件导入 -> MinerU -> 切题 -> 分类 -> 审核 -> 发布”。组卷网集成新增的是上游来源域和纯试卷规则切题能力：

1. 从组卷网页面拿到更可靠的题目边界和元数据。
2. 将整张试卷渲染为一个 PDF，并以一个 `File` 进入现有导入系统。
3. 仅调用一次 MinerU 获取整卷 Markdown、块和页图。
4. 用 HTML 来源题顺序、题号、题型分区和 MinerU 块顺序执行规则切题。
5. 每道来源题生成一个草稿，并保留规则证据和审核预览。

组卷网来源域不替代 `QuestionDraft`、`Question`、`ProcessingTask` 或 MinerU 产物表。

### 2.2 High-Level Architecture

```mermaid
flowchart LR
  subgraph Client["前端/人工入口"]
    URLForm["组卷网 URL 导入"]
    BrowserPayload["浏览器 payload 导入"]
    ImportCenter["导入中心"]
    ReviewQueue["审核队列"]
    ReviewWorkspace["当前题审核工作区"]
    SourceDrawer["来源抽屉/弹窗"]
  end

  subgraph Api["FastAPI /api/v1"]
    ZjwApi["zjw router"]
    FileApi["files/tasks router"]
    DraftApi["question-drafts router"]
  end

  subgraph ZjwDomain["组卷网来源域"]
    UrlRules["url_rules\n域名校验/详情页识别"]
    Collector["collector\n低频下载/skip list/报告"]
    Parser["parser\n试卷/来源题/细目表"]
    Previewer["previewer\n单题 HTML/PNG 预览"]
    PaperRenderer["paper_renderer\n整卷 HTML -> PDF"]
    Bridge["file_bridge\npaper render -> File/Task"]
    Router["split_strategy_router\npure_paper/handout"]
    RuleSplitter["paper_rule_splitter\n纯试卷规则切题"]
    HandoutSplitter["handout_llm_splitter\n讲义 LLM 辅助"]
    Builder["draft_builder\nsplit result -> drafts"]
    Labels["source_label_provider\n来源知识点/难度上下文"]
  end

  subgraph Existing["现有导入链路"]
    MinerU["MinerU stage\n每卷一次"]
    Normalizer["normalizer\nOcrBlock/ParsedPage"]
    Classifier["classification"]
    Publisher["review/publish"]
  end

  subgraph Database["PostgreSQL"]
    ZjwTables["zjw_import_url_inputs\nzjw_source_papers\nzjw_source_questions\nzjw_paper_renders\nzjw_split_runs\nzjw_question_draft_links"]
    CoreTables["import_batches\nfiles\nprocessing_tasks\nquestion_drafts\nquestion_metadata_suggestions\nquestions"]
  end

  subgraph Storage["storage/"]
    ZjwFiles["storage/zjw/..."]
    MinerUFiles["storage/{file_id}/mineru_output/..."]
  end

  URLForm --> ZjwApi
  BrowserPayload --> ZjwApi
  ZjwApi --> UrlRules --> Collector --> Parser
  Parser --> Previewer
  Parser --> PaperRenderer --> Bridge --> FileApi
  Bridge --> MinerU --> Normalizer --> Router
  Router --> RuleSplitter --> Builder
  Router --> HandoutSplitter --> Builder
  Builder --> Classifier --> DraftApi --> ReviewQueue --> ReviewWorkspace --> Publisher
  ReviewWorkspace --> SourceDrawer
  Collector --> ZjwFiles
  Previewer --> ZjwFiles
  PaperRenderer --> ZjwFiles
  Parser --> ZjwTables
  Bridge --> CoreTables
  Normalizer --> MinerUFiles
  Normalizer --> CoreTables
  RuleSplitter --> ZjwTables
  Builder --> CoreTables
  Builder --> ZjwTables
  Labels --> Classifier
  Publisher --> CoreTables
  Publisher --> ZjwTables
  ImportCenter --> FileApi
```

### 2.3 Task Lifecycle

```mermaid
flowchart TD
  Plan["Phase 1 Plan\nprd.md + design.md + implement.md"] --> Review["人工评审\n确认完整交付范围和风险"]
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
| `zjw` API router | URL 导入、批次查询、试卷/题目预览、重试请求 | 不直接解析 HTML 或发布题 |
| `url_rules.py` | URL 校验、canonical 归一、详情页识别 | 不访问网络 |
| `url_input_service.py` | 保存手动 URL、批量 URL、collector 派生 URL、browser payload `source_url` 的输入证据 | 不把列表页直接当来源试卷 |
| `collector.py` | 低频采集、skip list、运行脚本、保存报告 | 不直接写正式题库 |
| `parser.py` | raw HTML -> source paper/source questions | 不决定最终 MinerU 文本 |
| `previewer.py` | 单题 HTML/PNG 预览生成 | 不调用 MinerU |
| `paper_renderer.py` | 整卷 HTML -> PDF | 不生成每题 MinerU 输入 |
| `file_bridge.py` | paper render -> `File` + `ProcessingTask` | 不重复实现任务状态机 |
| `split_strategy_router.py` | 判断 `pure_paper` / `handout` 路径 | 不执行具体切题 |
| `paper_rule_splitter.py` | 纯试卷规则切题 | 不默认调用 LLM |
| `handout_llm_splitter.py` | 讲义 LLM 辅助切题 | 不用于组卷网默认路径 |
| `draft_builder.py` | split result -> multiple `QuestionDraft` | 不重新调用 MinerU |
| `source_label_provider.py` | 来源知识点/难度提示 -> 分类上下文 | 不直接发布正式题 |

## 3. Design Considerations

### 3.1 Assumptions

- 用户只提交自己有权访问的公开页面 URL。
- 组卷网页面能显示题号、题型、答案、解析、难度系数和知识点，但字段可能缺失。
- 组卷网默认是 `pure_paper`，不是讲义。
- 纯试卷切题可由规则覆盖大多数场景；LLM 只服务讲义或人工指定重跑。
- MinerU 按次收费，应以“每卷一次”为默认成本边界。
- 审核页的信息应按任务流逐步展开，而不是把所有证据同时铺满。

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
| PostgreSQL JSONB | 来源元数据、报告、质量告警、切题证据 |
| Celery | 异步导入任务 |
| Playwright | 页面采集、整卷渲染、单题预览 |
| BeautifulSoup/lxml | HTML 解析 |
| MinerUClient | 整卷 PDF 结构化解析 |
| Existing classification service | 来源知识点和难度提示进入分类建议 |
| Next.js frontend | 导入入口、审核队列、来源抽屉 |

### 3.4 Risks

| Risk | Impact | Mitigation |
|---|---|---|
| 页面 DOM 变化 | 字段错位或解析失败 | selector profile 版本化，保留 raw HTML 和 fixture |
| MinerU 整卷 Markdown 与 HTML 来源题对齐失败 | 草稿错位 | split run 记录匹配证据；低置信进入人工复核 |
| 纯试卷规则覆盖不足 | 切题漏题或合题 | 分层规则、fixture 覆盖、质量告警、人工重切入口 |
| 讲义被误判为纯试卷 | 规则切题失败 | 文档类型检测 + 用户可切换重跑 |
| 难度系数方向误用 | 分类和后续组卷难度失真 | 原始系数只进来源表，分类只看转换后的 `difficulty_hint` |
| 图片本地化失败 | PDF 或预览缺图 | 关键图片失败阻断整卷渲染，非关键资源记录 warning |
| 审核页信息密度过高 | 用户审核压力大、误操作 | 队列式布局，来源信息默认折叠，按需打开 |
| 访问限制/验证码 | 批次失败 | 标记 `blocked`，不绕过，不保存登录态 |

## 4. Architectural Strategies

### 4.1 Strategy Selection

选用“来源证据表 + 整卷渲染 + 每卷一次 MinerU + 规则切题 + 交互式审核”的架构：

- 组卷网 HTML 负责题界、题号、答案解析和来源元数据。
- 整卷 PDF 是 MinerU 输入，降低按次调用成本。
- 单题 PNG/HTML 只是审核预览，不进入 MinerU。
- `File` 仍是进入现有导入中心的桥。
- `QuestionDraft` 仍是审核前唯一可编辑题目载体。
- `zjw_split_runs` 记录切题策略、规则版本、匹配证据和质量报告。
- 来源元数据通过 link 表反查，不塞进 `QuestionDraft` 大表。

### 4.2 Alternatives Considered

| Option | Pros | Cons | Decision |
|---|---|---|---|
| 每题 PDF -> 每题 MinerU | 题界非常稳定 | MinerU 按次收费，慢且性价比低 | Rejected |
| 整卷 PDF -> LLM 切题 | 实现通用 | 组卷网纯试卷题界清晰，LLM 慢且成本高 | Rejected for ZJW |
| 直接 HTML 文本入库 | 快，少一次 MinerU | 数学公式、图形、表格和检索证据弱 | Rejected |
| 独立 ZJW 题库表直接发布 | 与 math-tutor 类似，实现短 | 绕过现有审核、分类、去重和文件状态系统 | Rejected |
| 整卷 PDF -> MinerU -> 规则切题 | 每卷一次 MinerU，复用现有审核链路 | 需要完善规则和证据记录 | Selected |
| 讲义规则切题 | 快 | 讲解文字和题目混排，规则边界不稳定 | Rejected |
| 讲义 LLM 辅助切题 | 适配复杂文本 | 慢、成本高 | Selected only for handout |

### 4.3 Key Architectural Decisions

| Decision | Rationale | Requirement |
|---|---|---|
| ADR-ZJW-001 复用 `import_batches` | 用户已在导入中心按批次管理文件 | REQ-002 |
| ADR-ZJW-002 每张试卷一个 `File` | 降低 MinerU 调用次数，复用现有任务中心 | REQ-006 |
| ADR-ZJW-003 新增 `zjw_paper_renders` | render 从题目级改为试卷级 | REQ-006 |
| ADR-ZJW-004 新增 `zjw_split_runs` | 规则切题需要版本、证据、质量汇总 | REQ-008 |
| ADR-ZJW-005 组卷网默认 `pure_paper` | 成套试卷题界清晰，默认不应 LLM 切题 | REQ-007 |
| ADR-ZJW-006 讲义才走 LLM 辅助 | 讲义中文本讲解和题目混排，规则不够稳 | REQ-009 |
| ADR-ZJW-007 难度双轨 | 来源系数方向与内部难度不同，必须防误用 | REQ-005 |
| ADR-ZJW-008 fixture-first 测试 | 自动化测试不能依赖真实站点 | REQ-015 |
| ADR-ZJW-009 审核信息按需展开 | 避免信息密度过高影响使用 | REQ-012 |
| ADR-ZJW-010 URL 输入证据独立建模 | 用户提交 URL、collector 派生 URL、browser payload `source_url` 必须可追溯，不能只保存最终详情页 | REQ-001, REQ-015 |

## 5. System Architecture

### 5.1 End-to-End Flow

```mermaid
flowchart TD
  Start["用户提交单个/批量 URL 或 browser payload"] --> Validate["校验域名、URL 类型、参数"]
  Validate --> Batch["创建 import_batches"]
  Batch --> InputRows["写 zjw_import_url_inputs\n记录 URL 来源"]
  InputRows --> InputType{"入口类型?"}
  InputType -- "详情页 URL" --> DetailList["详情页 URL 列表"]
  InputType -- "列表/搜索结果页 URL" --> Discover["Collector 低频收集详情页链接"]
  InputType -- "browser payload" --> PayloadPaper["校验 source_url\n保存 payload HTML"]
  Discover --> DiscoveredRows["写 collector 派生 URL 输入\n关联父级列表 URL"]
  DiscoveredRows --> DetailList
  DetailList --> SkipPaper{"来源试卷已存在且未 refresh?"}
  SkipPaper -- "是" --> PaperSkipped["标记 paper skipped"]
  SkipPaper -- "否" --> Download["低频下载 raw HTML"]
  Download --> PaperRow["写 zjw_source_papers"]
  PayloadPaper --> PaperRow
  PaperRow --> Parse["解析来源题和细目表"]
  Parse --> QuestionRows["写 zjw_source_questions"]
  QuestionRows --> Preview["生成单题审核预览 HTML/PNG"]
  QuestionRows --> RenderPaper["整卷图片本地化并渲染 PDF"]
  RenderPaper --> RenderCheck{"整卷 PDF 可打开?"}
  RenderCheck -- "否" --> RenderFailed["paper render failed"]
  RenderCheck -- "是" --> PaperRenderRow["写 zjw_paper_renders"]
  PaperRenderRow --> FileBridge["创建 1 个 File/ProcessingTask/link context"]
  FileBridge --> MinerU["现有 MinerU stage\n每卷一次"]
  MinerU --> MinerUOk{"MinerU 成功?"}
  MinerUOk -- "否" --> MinerUFailed["task/file/paper failed"]
  MinerUOk -- "是" --> Route["切题策略路由"]
  Route --> Pure{"document_type=pure_paper?"}
  Pure -- "是" --> RuleSplit["规则切题\n不调用 LLM"]
  Pure -- "否" --> HandoutSplit["讲义 LLM 辅助切题"]
  RuleSplit --> SplitRun["写 zjw_split_runs"]
  HandoutSplit --> SplitRun
  SplitRun --> BuildDrafts["生成多道 QuestionDraft"]
  BuildDrafts --> LinkDrafts["写 zjw_question_draft_links"]
  LinkDrafts --> Classify["来源标签 + 现有分类服务"]
  Classify --> Review["审核队列\n当前题 + 按需来源抽屉"]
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
  participant R as Paper Renderer
  participant B as File Bridge
  participant T as ProcessingTask
  participant M as MinerU Stage
  participant S as Split Router
  participant Q as Rule Splitter
  participant D as Draft Builder
  participant DB as PostgreSQL

  U->>API: POST /api/v1/zjw/imports/urls or /browser-payload
  API->>DB: create import_batch + url_input rows
  API->>C: collect urls with skip list and parent input ids
  C->>DB: insert discovered url_input rows + upsert source_papers
  Note over API,P: browser payload skips downloader but still validates source_url and writes the same source tables
  C->>P: parse raw HTML
  P->>DB: insert source_questions
  P->>R: render whole paper PDF + question previews
  R->>DB: insert paper_render
  R->>B: bridge paper PDF
  B->>DB: create one File + one ProcessingTask
  B->>T: dispatch existing import task
  T->>M: run mineru stage once
  M->>DB: write OcrBlock + ParsedPage + task stage
  T->>S: choose split strategy
  S->>Q: pure paper rule split for ZJW
  Q->>DB: write split_run with evidence
  Q->>D: split candidates
  D->>DB: create QuestionDraft rows + draft links
  T->>DB: run classification and update statuses
  API-->>U: batch/task ids and status
```

### 5.2.1 URL Source Model

URL 导入有两个层级：输入 URL 和来源试卷 URL。

- 输入 URL 是用户或系统本次提交/发现的证据，保存到 `zjw_import_url_inputs`。它可能是详情页、列表页、搜索结果页，也可能是 browser payload 的 `source_url`。
- 来源试卷 URL 是最终归一化详情页 URL，保存到 `zjw_source_papers.url`。它不得保存列表页、搜索关键词、账号页或 Cookie/验证码链接。
- 列表页/搜索结果页只负责发现详情页。collector 发现的每个详情页都写入 `zjw_import_url_inputs`，`parent_input_id` 指向用户提交的列表页输入。
- browser payload 入口不依赖 collector 下载页面，但 `source_url` 仍必须通过同一域名、scheme 和详情页模式校验，并作为 `input_kind=browser_payload_source_url` 的输入证据保存。
- 重复详情页跳过时，不创建重复 `zjw_source_papers`，但仍保留本次 `zjw_import_url_inputs`，让批次报告解释本次提交的处理结果。

Input kind:

| Kind | Created by | Page type | Parent |
|---|---|---|---|
| `manual_detail_url` | URL 导入表单单个或多行详情页 URL | `detail` | none |
| `manual_list_url` | URL 导入表单列表页/搜索结果页 URL | `list` | none |
| `collector_detail_url` | collector 从列表页发现的详情页 URL | `detail` | `manual_list_url` |
| `browser_payload_source_url` | browser payload request `source_url` | `detail` | none |

### 5.3 API Design

#### 5.3.1 Endpoints

| Method | Path | Description | Delivery |
|---|---|---|---|
| `POST` | `/api/v1/zjw/imports/urls` | 提交单个/批量列表页或详情页 URL 并创建批次 | Required |
| `POST` | `/api/v1/zjw/imports/browser-payload` | 浏览器侧结构化 payload 导入并进入同一主流程 | Required |
| `GET` | `/api/v1/zjw/imports/{batch_id}` | 查询 ZJW 批次、来源试卷、来源题和阶段状态 | Required |
| `GET` | `/api/v1/zjw/papers/{paper_id}` | 查询来源试卷、整卷 render、split run、任务状态 | Required |
| `POST` | `/api/v1/zjw/papers/{paper_id}/retry` | 试卷级重试 collect/render/mineru/split | Required |
| `GET` | `/api/v1/zjw/questions/{source_question_id}` | 查询单题预览、来源元数据、关联 draft/question | Required |
| `POST` | `/api/v1/zjw/questions/{source_question_id}/retry` | 题目级重试 split_match/draft/classify | Required |
| `GET` | `/api/v1/zjw/assets/questions/{source_question_id}/preview.png` | 受控读取单题 PNG | Required |

#### 5.3.2 `POST /api/v1/zjw/imports/urls`

该接口是组卷网 URL 导入的显式入口。URL 来自用户在前端 URL 导入表单中的输入：可以是单个详情页 URL，也可以是多行批量粘贴的列表页/搜索结果页/详情页 URL。接口不接受搜索关键词，不读取用户浏览器地址栏，也不从 Cookie、历史记录或账号态中推断 URL。

Request:

```json
{
  "urls": ["https://zujuan.xkw.com/gzsx/shijuan/123p1.html"],
  "input_mode": "manual_batch",
  "limit_per_page": 10,
  "delay_ms": 5000,
  "subject": "math",
  "stage": "高中",
  "grade": "高一",
  "document_type": "pure_paper",
  "split_strategy": "rule",
  "refresh": false
}
```

Allowed `input_mode` values:

| Value | Meaning |
|---|---|
| `manual_single` | 前端单 URL 输入框提交 |
| `manual_batch` | 前端多行文本/批量粘贴提交 |

Backend classification per URL:

| Classification | Rule | Result |
|---|---|---|
| `detail` | supported host + detail pattern such as `/123p1.html` | write input row, download detail page, create/reuse `zjw_source_papers` |
| `list` | supported host but not detail pattern, and path belongs to supported paper/list/search pages | write input row, collector discovers detail URLs under `limit_per_page` |
| `unsupported` | third-party host, keyword only, account/captcha/payment/login-only URL, unsupported path | write rejected input row or return business error before collector |

Response `202`:

```json
{
  "batch_id": "uuid",
  "status": "running",
  "input_count": 1,
  "accepted_input_count": 1,
  "rejected_input_count": 0,
  "discovered_detail_url_count": 0,
  "paper_count": 0,
  "question_count": 0,
  "mineru_call_budget": {
    "planned_calls": 0,
    "mode": "per_paper"
  },
  "polling_url": "/api/v1/zjw/imports/{batch_id}"
}
```

Errors:

| Status | Code | Case |
|---|---|---|
| 400 | `INVALID_ARGUMENT` | URL 为空、delay 太低、limit 超范围 |
| 422 | `UNSUPPORTED_SOURCE_URL` | 域名或 URL 形态不支持 |
| 422 | `UNSUPPORTED_INPUT_URL_TYPE` | 纯关键词、账号页、验证码页、付费页或不支持的列表路径 |
| 422 | `UNSUPPORTED_SPLIT_STRATEGY` | 组卷网 pure paper 请求 LLM-only 策略 |
| 429 | `ZJW_RATE_LIMITED` | 同租户已有运行中的 ZJW 采集任务 |
| 500 | `ZJW_COLLECT_FAILED` | 脚本失败且非 blocked |

#### 5.3.3 `POST /api/v1/zjw/imports/browser-payload`

Browser payload 是完整交付入口，不是只预留 schema。它用于用户在浏览器已打开组卷网页面时，把页面结构化数据提交给本地后端。URL 来源来自 payload 顶层 `source_url`，题目级 `source_url` 可继承顶层值或覆盖为同站详情页 URL。后端仍必须执行 URL 校验、`zjw_import_url_inputs` 证据落库、来源表落库、整卷渲染、每卷一次 MinerU、规则切题、草稿审核和发布链路。

Request:

```json
{
  "source_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
  "title": "试卷标题",
  "subject": "math",
  "stage": "高中",
  "grade": "高一",
  "document_type": "pure_paper",
  "split_strategy": "rule",
  "paper_html": "<article class=\"paper\">...</article>",
  "questions": [
    {
      "external_question_id": "q-1",
      "question_no": "1",
      "question_type_source": "单选题",
      "content_html": "<div>...</div>",
      "answer_html": "<div>...</div>",
      "solution_html": "<div>...</div>",
      "difficulty_coefficient": 0.85,
      "knowledge_points": ["函数概念与定义域"]
    }
  ]
}
```

Response `202` mirrors URL import:

```json
{
  "batch_id": "uuid",
  "input_id": "uuid",
  "paper_id": "uuid",
  "status": "running",
  "question_count": 20,
  "polling_url": "/api/v1/zjw/imports/{batch_id}"
}
```

Validation:

- `source_url` still must pass supported source URL rules.
- `source_url` is persisted as `input_kind=browser_payload_source_url`.
- Top-level `source_url` and per-question `source_url` must resolve to supported detail URLs. Per-question overrides are only accepted for the same source site.
- `paper_html` and question HTML are treated as untrusted input and sanitized before rendering.
- Browser payload must not carry cookies, account identifiers or session secrets.

#### 5.3.4 `GET /api/v1/zjw/imports/{batch_id}`

Response:

```json
{
  "batch_id": "uuid",
  "status": "running",
  "summary": {
    "input_count": 2,
    "accepted_input_count": 2,
    "rejected_input_count": 0,
    "discovered_detail_url_count": 10,
    "paper_count": 1,
    "question_count": 20,
    "mineru_call_count": 1,
    "draft_created_count": 18,
    "split_warning_count": 2,
    "failed_count": 0,
    "skipped_count": 0
  },
  "url_inputs": [
    {
      "input_id": "uuid",
      "parent_input_id": null,
      "input_kind": "manual_list_url",
      "page_type": "list",
      "submitted_url": "https://zujuan.xkw.com/gzsx/shijuan/",
      "normalized_url": "https://zujuan.xkw.com/gzsx/shijuan/",
      "status": "discovered",
      "source_paper_id": null,
      "error_code": null
    },
    {
      "input_id": "uuid",
      "parent_input_id": "uuid",
      "input_kind": "collector_detail_url",
      "page_type": "detail",
      "submitted_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
      "normalized_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
      "status": "linked",
      "source_paper_id": "uuid",
      "error_code": null
    }
  ],
  "papers": [
    {
      "paper_id": "uuid",
      "title": "试卷标题",
      "url": "https://zujuan.xkw.com/...",
      "status": "draft_created",
      "document_type": "pure_paper",
      "split_strategy": "rule",
      "question_count": 20,
      "file_id": "uuid",
      "task_id": "uuid",
      "split_run_id": "uuid"
    }
  ]
}
```

#### 5.3.5 `GET /api/v1/zjw/questions/{source_question_id}`

Response:

```json
{
  "source_question_id": "uuid",
  "paper": {
    "paper_id": "uuid",
    "title": "试卷标题",
    "url": "https://zujuan.xkw.com/...",
    "file_id": "uuid",
    "split_run_id": "uuid"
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
  "preview": {
    "preview_png_url": "/api/v1/zjw/assets/questions/{id}/preview.png",
    "preview_html_available": true
  },
  "split_evidence": {
    "strategy": "rule",
    "rule_version": "zjw-paper-rules-v1",
    "markdown_span": {"start": 120, "end": 460},
    "page_range": [1],
    "block_ids": ["uuid"],
    "confidence": 0.94,
    "warnings": []
  },
  "links": {
    "draft_id": "uuid",
    "question_id": null
  }
}
```

#### 5.3.6 Retry APIs

Paper retry:

```http
POST /api/v1/zjw/papers/{paper_id}/retry
```

```json
{
  "from": "split",
  "document_type": "pure_paper",
  "split_strategy": "rule"
}
```

Allowed paper retry stages: `collect`、`render`、`mineru`、`split`。

Question retry:

```http
POST /api/v1/zjw/questions/{source_question_id}/retry
```

```json
{
  "from": "draft"
}
```

Allowed question retry stages: `split_match`、`draft`、`classify`。Question retry must not trigger MinerU automatically.

### 5.4 Data Models

#### 5.4.1 Existing Tables Reused

| Existing Table | How It Is Used | What Not To Add |
|---|---|---|
| `import_batches` | ZJW 导入的用户可见批次 | 不新增 `zjw_batches` |
| `files` | 每张试卷 PDF 一个文件记录 | 不新增每题 `File` |
| `processing_tasks` | 每张试卷一个主任务，跟踪 MinerU/split/classify | 不新增平行任务状态机 |
| `OcrBlock` / `ParsedPage` | 整卷 MinerU 结构化产物和审核来源定位 | 不新增 `zjw_mineru_results` |
| `question_drafts` | 审核前题目内容，多草稿共享同一 `file_id` | 不新增来源元数据大字段 |
| `question_metadata_suggestions` | 来源标签和 LLM 分类建议 | 不把外部知识点直接写死为正式元数据 |
| `questions` | 审核发布后的正式题库 | 来源题不得绕过审核直接发布 |

#### 5.4.2 ERD

```mermaid
erDiagram
  IMPORT_BATCHES ||--o{ FILES : contains
  IMPORT_BATCHES ||--o{ ZJW_IMPORT_URL_INPUTS : records
  IMPORT_BATCHES ||--o{ ZJW_SOURCE_PAPERS : groups
  ZJW_IMPORT_URL_INPUTS ||--o{ ZJW_IMPORT_URL_INPUTS : discovers
  ZJW_IMPORT_URL_INPUTS ||--o| ZJW_SOURCE_PAPERS : creates_or_reuses
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SOURCE_QUESTIONS : has
  ZJW_SOURCE_PAPERS ||--o{ ZJW_PAPER_RENDERS : renders
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SPLIT_RUNS : split_runs
  ZJW_SPLIT_RUNS ||--o{ ZJW_QUESTION_DRAFT_LINKS : creates
  ZJW_SOURCE_QUESTIONS ||--o{ ZJW_QUESTION_DRAFT_LINKS : links
  FILES ||--o{ PROCESSING_TASKS : runs
  FILES ||--o{ QUESTION_DRAFTS : produces
  PROCESSING_TASKS ||--o{ ZJW_SPLIT_RUNS : tracked_by
  QUESTION_DRAFTS ||--o| ZJW_QUESTION_DRAFT_LINKS : source
  QUESTIONS ||--o| ZJW_QUESTION_DRAFT_LINKS : published_as

  ZJW_IMPORT_URL_INPUTS {
    uuid id PK
    uuid tenant_id
    uuid import_batch_id FK
    uuid parent_input_id FK
    uuid source_paper_id FK
    string input_kind
    string page_type
    string submitted_url
    string normalized_url
    string status
  }
  ZJW_SOURCE_PAPERS {
    uuid id PK
    uuid tenant_id
    uuid import_batch_id FK
    uuid origin_input_id FK
    uuid discovered_from_input_id FK
    string source_site
    string url
    string document_type
    string status
  }
  ZJW_SOURCE_QUESTIONS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    string question_no
    numeric difficulty_coefficient
    string difficulty_hint
    string dom_hash
    string status
  }
  ZJW_PAPER_RENDERS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    uuid file_id FK
    string render_hash
    string pdf_path
    string status
  }
  ZJW_SPLIT_RUNS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    uuid render_id FK
    uuid file_id FK
    uuid processing_task_id FK
    string document_type
    string split_strategy
    string status
  }
  ZJW_QUESTION_DRAFT_LINKS {
    uuid id PK
    uuid tenant_id
    uuid source_question_id FK
    uuid split_run_id FK
    uuid file_id FK
    uuid processing_task_id FK
    uuid draft_id FK
    uuid question_id FK
    string status
  }
```

#### 5.4.3 `zjw_import_url_inputs`

One row = one URL ingress evidence item. Rows are append-only for audit and batch reporting; duplicates are allowed because repeated submissions should still explain what happened in the current batch.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `user_id` | `UUID` | Yes | submitter or payload owner |
| `import_batch_id` | `UUID` | Yes | FK -> `import_batches.id`; batch where this URL input was submitted or discovered |
| `parent_input_id` | `UUID` | No | FK -> `zjw_import_url_inputs.id`; set for collector-discovered detail URLs |
| `source_paper_id` | `UUID` | No | FK -> `zjw_source_papers.id` after link/reuse |
| `source_site` | `VARCHAR(64)` | Yes | default `zujuan.xkw.com` |
| `input_kind` | `VARCHAR(32)` | Yes | `manual_detail_url/manual_list_url/collector_detail_url/browser_payload_source_url` |
| `page_type` | `VARCHAR(16)` | Yes | `detail/list/unknown` |
| `input_mode` | `VARCHAR(32)` | No | `manual_single/manual_batch/browser_payload/collector` |
| `submitted_url` | `TEXT` | Yes | raw URL exactly received from user, payload or collector |
| `normalized_url` | `VARCHAR(1024)` | No | validated URL without fragment |
| `canonical_url` | `VARCHAR(1024)` | No | discovered from page when available |
| `status` | `VARCHAR(32)` | Yes | `pending/accepted/rejected/discovered/blocked/skipped/linked/failed` |
| `error_code` | `VARCHAR(64)` | No | e.g. `UNSUPPORTED_INPUT_URL_TYPE` |
| `error_message` | `TEXT` | No | user-facing batch report detail |
| `report_json` | `JSONB` | Yes | default `{}`; collector evidence, discovered count, rejection reason |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | `import_batch_id -> import_batches.id` |
| FK | `parent_input_id -> zjw_import_url_inputs.id` |
| FK | `source_paper_id -> zjw_source_papers.id` |
| Index | `(tenant_id, import_batch_id, created_at)` |
| Index | `(tenant_id, normalized_url)` |
| Index | `(tenant_id, input_kind, status)` |
| Index | `(parent_input_id)` |
| Index | `(source_paper_id)` |

#### 5.4.4 `zjw_source_papers`

One row = one source paper detail page.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `user_id` | `UUID` | Yes | creator |
| `import_batch_id` | `UUID` | Yes | FK -> `import_batches.id`; batch where this source paper was first created |
| `origin_input_id` | `UUID` | Yes | FK -> `zjw_import_url_inputs.id`; direct detail, collector detail, or browser payload input |
| `discovered_from_input_id` | `UUID` | No | FK -> `zjw_import_url_inputs.id`; parent list/search URL when applicable |
| `source_site` | `VARCHAR(64)` | Yes | default `zujuan.xkw.com` |
| `url` | `VARCHAR(1024)` | Yes | normalized detail URL without fragment |
| `canonical_url` | `VARCHAR(1024)` | No | page canonical URL |
| `title` | `VARCHAR(512)` | No | paper title |
| `subject` | `VARCHAR(64)` | No | e.g. `math` |
| `stage` | `VARCHAR(64)` | No | e.g. `高中` |
| `grade` | `VARCHAR(64)` | No | e.g. `高一` |
| `document_type` | `VARCHAR(32)` | Yes | `pure_paper/handout` |
| `split_strategy` | `VARCHAR(32)` | Yes | `rule/llm/hybrid` |
| `raw_html_path` | `VARCHAR(1024)` | No | cached detail HTML |
| `raw_html_hash` | `CHAR(64)` | No | SHA-256 |
| `parser_version` | `VARCHAR(64)` | No | last parser version |
| `status` | `VARCHAR(32)` | Yes | `pending/downloaded/parsed/rendered/mineru_done/draft_created/skipped/blocked/failed` |
| `question_count` | `INTEGER` | Yes | default `0` |
| `draft_count` | `INTEGER` | Yes | default `0` |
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
| FK | `origin_input_id -> zjw_import_url_inputs.id` |
| FK | `discovered_from_input_id -> zjw_import_url_inputs.id` |
| Unique | `(tenant_id, source_site, url)` |
| Partial Unique | `(tenant_id, source_site, canonical_url) WHERE canonical_url IS NOT NULL` |
| Index | `(import_batch_id, updated_at)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, document_type, split_strategy)` |
| Index | `(tenant_id, raw_html_hash)` |

#### 5.4.5 `zjw_source_questions`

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
| `question_no_norm` | `INTEGER` | No | numeric order when available |
| `display_question_no` | `VARCHAR(64)` | No | display label |
| `section_title` | `VARCHAR(128)` | No | 选择题/填空题/解答题 |
| `question_type_source` | `VARCHAR(64)` | No | original type text |
| `question_type_norm` | `VARCHAR(32)` | No | `choice/fill_blank/subjective/proof/unknown` |
| `difficulty_coefficient` | `NUMERIC(5,4)` | No | original source coefficient |
| `difficulty_hint` | `VARCHAR(16)` | No | `基础/中等/拔高` |
| `knowledge_points_json` | `JSONB` | Yes | default `[]` |
| `remark` | `TEXT` | No | table remark |
| `raw_html_path` | `VARCHAR(1024)` | Yes | source question HTML fragment |
| `answer_html_path` | `VARCHAR(1024)` | No | source answer HTML |
| `solution_html_path` | `VARCHAR(1024)` | No | source solution HTML |
| `preview_html_path` | `VARCHAR(1024)` | No | localized single-question preview |
| `preview_png_path` | `VARCHAR(1024)` | No | review preview only |
| `raw_text` | `TEXT` | No | normalized text for debug/hash |
| `dom_hash` | `CHAR(64)` | Yes | question DOM hash |
| `text_hash` | `CHAR(64)` | No | normalized text hash |
| `metadata_json` | `JSONB` | Yes | default `{}` |
| `quality_flags_json` | `JSONB` | Yes | default `[]` |
| `status` | `VARCHAR(32)` | Yes | `parsed/previewed/matched/draft_created/published/failed/skipped` |
| `current_split_run_id` | `UUID` | No | FK -> `zjw_split_runs.id` |
| `current_draft_id` | `UUID` | No | FK -> `question_drafts.id` |
| `current_question_id` | `UUID` | No | FK -> `questions.id` |
| `error_code` | `VARCHAR(64)` | No | current failure code |
| `error_message` | `TEXT` | No | current failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | `paper_id -> zjw_source_papers.id` |
| FK | nullable current pointers to split/draft/question |
| Partial Unique | `(tenant_id, source_site, external_question_id) WHERE external_question_id IS NOT NULL` |
| Unique | `(tenant_id, paper_id, question_no, dom_hash)` |
| Index | `(paper_id, question_no_norm)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, current_draft_id)` |
| Index | `(tenant_id, current_question_id)` |
| Index | `(tenant_id, dom_hash, text_hash)` |

#### 5.4.6 `zjw_paper_renders`

One row = one whole-paper render attempt/version.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `paper_id` | `UUID` | Yes | FK -> `zjw_source_papers.id` |
| `file_id` | `UUID` | No | FK -> `files.id` after bridge |
| `render_version` | `VARCHAR(64)` | Yes | e.g. `zjw-paper-render-v1` |
| `normalized_html_path` | `VARCHAR(1024)` | Yes | whole-paper HTML after asset rewrite |
| `asset_dir` | `VARCHAR(1024)` | No | local assets |
| `asset_manifest_json` | `JSONB` | Yes | default `{}` |
| `pdf_path` | `VARCHAR(1024)` | No | MinerU input PDF |
| `render_hash` | `CHAR(64)` | Yes | normalized HTML + assets + version |
| `pdf_hash` | `CHAR(64)` | No | PDF hash |
| `page_count` | `INTEGER` | No | rendered PDF page count |
| `viewport_json` | `JSONB` | Yes | Playwright viewport/font params |
| `status` | `VARCHAR(32)` | Yes | `rendered/failed/superseded` |
| `error_code` | `VARCHAR(64)` | No | render failure code |
| `error_message` | `TEXT` | No | render failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | `paper_id -> zjw_source_papers.id` |
| FK | `file_id -> files.id` nullable |
| Unique | `(tenant_id, paper_id, render_hash)` |
| Index | `(paper_id, created_at)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, pdf_hash)` |
| Index | `(tenant_id, file_id)` |

#### 5.4.7 `zjw_split_runs`

One row = one split attempt for a paper.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `paper_id` | `UUID` | Yes | FK -> `zjw_source_papers.id` |
| `render_id` | `UUID` | Yes | FK -> `zjw_paper_renders.id` |
| `file_id` | `UUID` | Yes | FK -> `files.id` |
| `processing_task_id` | `UUID` | No | FK -> `processing_tasks.id` |
| `document_type` | `VARCHAR(32)` | Yes | `pure_paper/handout` |
| `split_strategy` | `VARCHAR(32)` | Yes | `rule/llm/hybrid` |
| `rule_version` | `VARCHAR(64)` | Yes | e.g. `zjw-paper-rules-v1` |
| `mineru_markdown_hash` | `CHAR(64)` | No | full.md hash |
| `question_count_expected` | `INTEGER` | Yes | from source questions |
| `question_count_matched` | `INTEGER` | Yes | matched split items |
| `low_confidence_count` | `INTEGER` | Yes | default `0` |
| `split_report_json` | `JSONB` | Yes | global rule report |
| `status` | `VARCHAR(32)` | Yes | `running/succeeded/partial/failed/superseded` |
| `error_code` | `VARCHAR(64)` | No | failure code |
| `error_message` | `TEXT` | No | failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | paper/render/file/task pointers |
| Index | `(tenant_id, paper_id, created_at)` |
| Index | `(tenant_id, file_id)` |
| Index | `(tenant_id, processing_task_id)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, document_type, split_strategy)` |

#### 5.4.8 `zjw_question_draft_links`

Bridge row from source question to split evidence, draft and final question.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `UUID` | Yes | PK |
| `tenant_id` | `UUID` | Yes | tenant isolation |
| `source_question_id` | `UUID` | Yes | FK -> `zjw_source_questions.id` |
| `split_run_id` | `UUID` | Yes | FK -> `zjw_split_runs.id` |
| `file_id` | `UUID` | Yes | FK -> `files.id` |
| `processing_task_id` | `UUID` | No | FK -> `processing_tasks.id` |
| `draft_id` | `UUID` | No | FK -> `question_drafts.id` |
| `question_id` | `UUID` | No | FK -> `questions.id` |
| `markdown_hash` | `CHAR(64)` | No | normalized question markdown hash |
| `markdown_span_json` | `JSONB` | Yes | `{start,end}` char offsets or block order span |
| `page_range_json` | `JSONB` | Yes | page numbers for source display |
| `block_ids_json` | `JSONB` | Yes | OCR block IDs |
| `split_evidence_json` | `JSONB` | Yes | rule evidence and warnings |
| `split_confidence` | `NUMERIC(5,4)` | No | rule confidence |
| `metadata_snapshot` | `JSONB` | Yes | source metadata at draft creation |
| `status` | `VARCHAR(32)` | Yes | `active/superseded/published/failed` |
| `error_code` | `VARCHAR(64)` | No | failure code |
| `error_message` | `TEXT` | No | failure message |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | Yes | audit |

Constraints and indexes:

| Type | Definition |
|---|---|
| FK | source/split/file/task/draft/question pointers |
| Partial Unique | `(tenant_id, source_question_id) WHERE status = 'active'` |
| Partial Unique | `(tenant_id, draft_id) WHERE draft_id IS NOT NULL` |
| Partial Unique | `(tenant_id, question_id) WHERE question_id IS NOT NULL` |
| Index | `(tenant_id, file_id)` |
| Index | `(tenant_id, processing_task_id)` |
| Index | `(tenant_id, split_run_id)` |
| Index | `(tenant_id, status, updated_at)` |
| Index | `(tenant_id, markdown_hash)` |

### 5.5 Status Model

`zjw_import_url_inputs.status` describes URL ingress handling. `zjw_source_papers.status` describes paper-level pipeline. `zjw_source_questions.status` describes per-question split/draft/publish state. None of these replace `files.parse_status` or `processing_tasks.stages`.

URL input state:

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> accepted: supported detail/list URL
  pending --> rejected: unsupported URL or keyword-only input
  accepted --> discovered: list page produced detail URLs
  accepted --> linked: detail URL linked to source paper
  accepted --> skipped: duplicate source paper reused without refresh
  accepted --> blocked: login/captcha/payment/access limit
  accepted --> failed: collector or validation failed after acceptance
  discovered --> linked: child detail URL linked
  linked --> [*]
  rejected --> [*]
  skipped --> [*]
  blocked --> [*]
  failed --> [*]
```

```mermaid
stateDiagram-v2
  [*] --> downloaded
  downloaded --> parsed: parser succeeded
  parsed --> rendered: whole paper PDF rendered
  rendered --> mineru_done: MinerU succeeded once
  mineru_done --> split_done: rule/LLM split run succeeded
  split_done --> draft_created: drafts linked
  draft_created --> published: all selected drafts published
  parsed --> failed: parse/render input invalid
  rendered --> failed: MinerU failed
  mineru_done --> failed: split failed
  failed --> parsed: retry from parse
  failed --> rendered: retry from render
  failed --> mineru_done: retry from mineru
  failed --> split_done: retry from split
  published --> [*]
```

Question state:

```mermaid
stateDiagram-v2
  [*] --> parsed
  parsed --> previewed: preview generated
  previewed --> matched: split rule matched markdown span
  matched --> draft_created: draft linked
  draft_created --> published: review publish
  matched --> failed: draft build failed
  parsed --> failed: no split match
  failed --> matched: retry split_match
  failed --> draft_created: retry draft
  published --> [*]
```

### 5.6 Storage Layout

```text
storage/zjw/
  batches/{import_batch_id}/
    export-report.json
    papers/{paper_id}/
      raw.html
      normalized-paper.html
      assets/
      render/
        paper.pdf
      questions/{source_question_id}/
        raw.html
        answer.html
        solution.html
        preview.html
        preview.png
      split-runs/{split_run_id}/
        split-report.json
        question-{source_question_id}.md

storage/{file_id}/
  mineru_output/
    full.md
    content_list_v2.json
    model.json
    images/
    pages/
```

Rules:

- Raw HTML, normalized paper HTML, paper PDF, question previews and MinerU raw artifacts are not overwritten.
- Single-question previews are review artifacts only and must not be submitted to MinerU by default.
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
| `ZJW_RENDER_FAILED` | paper PDF render failed | Yes from render |
| `ZJW_MINERU_FAILED` | paper-level MinerU task failed | Yes from mineru |
| `ZJW_SPLIT_FAILED` | split run failed | Yes from split |
| `ZJW_SPLIT_LOW_CONFIDENCE` | question matched with low confidence | Manual review or question retry |
| `ZJW_DRAFT_FAILED` | draft builder failed | Yes from draft |
| `ZJW_DUPLICATE` | duplicate existing source or published content | User decision |

Single question split/draft failure must not fail the whole batch unless every question fails.

### 6.3 Logging and Monitoring

Log with `tenant_id`, `batch_id`, `paper_id`, `source_question_id`, `render_id`, `split_run_id`, `file_id`, `task_id` when present.

Required counters:

- URL count, detail count, skipped count, blocked count.
- Parser question count and warning count.
- Paper render success/failure count.
- MinerU call count and success/failure count.
- Rule split matched/low-confidence/unmatched count.
- Draft created count.
- Duplicate candidate count.
- Source drawer and preview failures are backend-visible quality signals when they prevent review; optional usage telemetry can be added separately.

### 6.4 Performance and Cost

- The product flow uses per-paper MinerU. Planned MinerU calls = number of newly rendered papers, not number of questions.
- Single-question MinerU is not part of default flow. It can only be a future manual diagnostic tool with explicit user action.
- Duplicate checks use URL/canonical/hash before expensive rendering or MinerU.
- Rule split runs in-process from existing Markdown and source metadata.
- Review page loads current draft first; source preview and evidence load on demand.

### 6.5 Rollback

Rollback migration order:

1. Stop ZJW workers and collector dispatch.
2. Mark in-flight `zjw_source_papers` as `failed` with rollback error if needed.
3. Roll back API/frontend feature flag or route registration.
4. Drop FKs/indexes first, then new tables in reverse dependency order:
   - `zjw_question_draft_links`
   - `zjw_split_runs`
   - `zjw_paper_renders`
   - `zjw_source_questions`
   - `zjw_source_papers`
   - `zjw_import_url_inputs`

Rollback must not touch existing `files`、`processing_tasks`、`question_drafts` or `questions` rows unless the user explicitly requests cleanup.

## 7. Detailed Design

### 7.1 URL Rules

Responsibilities:

- Normalize URL by stripping fragment.
- Allow only `http`/`https`.
- Allow only supported hosts: `zujuan.xkw.com` and explicitly approved variants.
- Detect detail URL with the math-tutor proven pattern equivalent to `/\d+p\d+\.html`.
- Classify supported non-detail URLs as list/search/result pages only when their path matches an approved ZJW listing route.
- Reject keyword-only input, account pages, captcha pages, payment pages, login-only pages and arbitrary third-party URLs before collector dispatch.
- Build canonical URL when available.

Verification:

- Unit tests for valid/invalid hosts.
- Unit tests for list vs detail URL.
- Unit tests for unsupported input URL types.
- Unit tests for fragment stripping.

### 7.2 URL Input Service

Responsibilities:

- Create `zjw_import_url_inputs` for every URL submitted through the URL form.
- Preserve raw `submitted_url` while also storing validated `normalized_url`.
- Create child `collector_detail_url` rows for details discovered from a list/search/result page, with `parent_input_id` pointing to the original list input.
- Create `browser_payload_source_url` rows for browser payload requests before parser/rendering work starts.
- Link input rows to `zjw_source_papers` after detail-page reuse or creation.
- Keep rejected/blocked/skipped rows visible in batch reports.

Implementation notes:

- The service owns URL provenance state transitions; collector and parser receive input ids but do not decide audit semantics.
- Repeated submissions are not deduplicated in `zjw_import_url_inputs`; dedupe happens at `zjw_source_papers`.

Verification:

- Tests cover manual detail URL, manual list URL, pasted batch URL list, browser payload `source_url`, collector-discovered detail URL, duplicate URL, and unsupported URL.

### 7.3 Collector

Responsibilities:

- Build skip file from `zjw_source_papers`.
- Run Playwright collector with `--url`, `--limit`, `--delay-ms`, `--skip-file`, `--report`.
- Save `export-report.json`.
- Return discovered detail URLs, downloaded raw HTML paths and blocked/failed evidence to the backend service.

Implementation notes:

- The Node script should not write database rows directly.
- The backend service writes `collector_detail_url` input rows before creating or reusing `zjw_source_papers`.
- Collector subprocess timeout is based on URL count, limit and delay.
- `blocked` detection uses explicit report status or known login/captcha/paid markers.

### 7.4 Parser

Responsibilities:

- Parse paper title and metadata.
- Find question containers by selector profile.
- Extract raw question HTML, answer HTML, solution HTML.
- Extract table metadata by question number.
- Merge inline metadata and table metadata.
- Compute `dom_hash` and `text_hash`.
- Store parser version and warnings.
- Determine default `document_type=pure_paper` for ZJW, unless user or detection overrides.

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

### 7.5 Paper Renderer and Question Previewer

Paper renderer responsibilities:

- Localize images and styles for the whole paper.
- Render `paper.pdf`.
- Compute `render_hash` and `pdf_hash`.
- Persist `zjw_paper_renders`.
- Bridge paper PDF into one `File`.

Question previewer responsibilities:

- Render or crop per-question `preview.html` / `preview.png` for review.
- Preview generation failure is a warning unless it indicates missing core content.
- Preview artifacts are never submitted to MinerU by default.

Default paper render parameters:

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

- Create or reuse `File` for paper PDF.
- Set `file_type=pdf`, `content_hash=render_hash`, `import_batch_id` from source paper.
- Set source metadata fields such as `source_name`, `subject`, `stage`, `grade`, `license_type=reference`.
- Create one `ProcessingTask` using existing `TaskType.parse_file` and stage template.
- Dispatch existing import pipeline with ZJW context.

Idempotency:

- If a render with same hash already has a succeeded file/task, do not create duplicate file/task.
- If previous split failed but MinerU succeeded, retry from split without re-calling MinerU.

### 7.7 MinerU Integration

Responsibilities:

- Reuse existing `run_mineru_stage`.
- Persist `OcrBlock` and `ParsedPage` normally.
- Update existing task stage state normally.
- Count and expose MinerU calls at paper level.

ZJW-specific behavior:

- After MinerU success, route split stage to `split_strategy_router`.
- For ZJW `pure_paper`, run `paper_rule_splitter`.
- Do not call generic LLM splitter for ZJW pure-paper path.

### 7.8 Split Strategy Router

Inputs:

- Requested `document_type`.
- Requested `split_strategy`.
- Parser metadata: question count, continuous question numbers, section titles, source question density.
- MinerU Markdown stats: heading density, long explanatory paragraph ratio, question number density.

Routing:

| Condition | Route |
|---|---|
| `document_type=pure_paper` and `split_strategy=rule` | `paper_rule_splitter` |
| `document_type=handout` | `handout_llm_splitter` after rule pre-segmentation |
| ZJW default with no override | `paper_rule_splitter` |
| Low confidence pure-paper detection | rule split + warning; user may rerun as handout |

### 7.9 Pure Paper Rule Splitter

Rule layers:

1. Source-question order: use `zjw_source_questions.question_no_norm`.
2. Section boundaries: detect 选择题、填空题、解答题 and map expected ranges.
3. Markdown anchors: locate `1.`、`1．`、`（1）`、`【题号】1` and variants.
4. Block order: map Markdown anchors to `OcrBlock.reading_order` and page.
5. Answer/solution association: use source answer/solution HTML first, fallback to Markdown answer area.
6. Quality scoring: combine anchor confidence, order consistency, length sanity, next-question boundary, source metadata completeness.

Outputs per question:

- `source_question_id`
- `stem_markdown`
- `answer_text`
- `solution_text`
- `markdown_span_json`
- `page_range_json`
- `block_ids_json`
- `split_confidence`
- `split_evidence_json`
- warning codes

Failure policy:

- One unmatched question becomes a question-level failure.
- Many unmatched questions can make split run `partial` or `failed`.
- Low-confidence questions remain reviewable but sorted earlier in the review queue.

### 7.10 Handout LLM Splitter

Responsibilities:

- Use rules to pre-segment long teaching material.
- Send only candidate segments to LLM, not the entire document when avoidable.
- Preserve output contract with `paper_rule_splitter` so draft builder is shared.

Policy:

- Not used for default ZJW import.
- Requires explicit document type or detection confidence.

### 7.11 Draft Builder

Responsibilities:

- Build multiple `QuestionDraft` rows from split results.
- Populate answer/solution preferentially from source HTML converted to text/Markdown.
- Bind source pages/blocks from `OcrBlock` / `ParsedPage`.
- Compute stem/content hash.
- Update `zjw_question_draft_links`.

Field mapping:

| `QuestionDraft` field | Source |
|---|---|
| `file_id` | paper render file |
| `raw_markdown` | split question markdown |
| `stem_text` | rule split stem |
| `options_json` | Markdown option parser |
| `answer_text` | Source answer HTML first, Markdown fallback |
| `solution_text` | Source solution HTML first, Markdown fallback |
| `question_type` | `question_type_norm` first, rule fallback |
| `source_pages/source_bbox/source_block_ids` | split evidence + OCR binding |
| `confidence` | split confidence + source metadata completeness |

### 7.12 Classification Source Label Provider

Responsibilities:

- Query link by `draft_id`.
- Load source question metadata.
- Convert source knowledge points to candidate topic hints.
- Provide difficulty hint, not raw numeric coefficient, to classification prompt/features.

Rule:

- Never inject `【难度系数】0.85` into visible stem or raw prompt as if it were local difficulty.

### 7.13 Frontend Review UX

Frontend changes:

- Add ZJW URL import entry in import center or source-import view, with a single URL field and a multi-line batch paste area.
- Browser payload import uses a separate action but displays the same source URL provenance in batch details.
- Batch page shows URL input rows, rejected/blocked/skipped reasons, parent list URL -> discovered detail URL mapping, paper-level status and planned/actual MinerU call count.
- Review page becomes a focused workspace:
  - left: compact draft queue with filters and low-confidence badges.
  - center: current题 stem/answer/solution editing area.
  - right: compact checklist/actions only.
  - source drawer/tabs: preview PNG, source metadata, split evidence, raw HTML, task history.
- Large preview opens in modal/lightbox.
- Source metadata is collapsed by default; only high-risk warnings surface as badges.
- Retry actions are contextual:
  - paper-level retry from import batch/paper detail.
  - question-level retry from source drawer or draft action menu.

Design constraints:

- Do not show PNG, Markdown, metadata, split evidence and raw HTML all at once by default.
- Do not rebuild all review workflows; extend existing draft edit/publish flow.
- Existing non-ZJW draft review must remain usable.

## 8. Appendix

### 8.1 Traceability Matrix

| Requirement | Design Component | Verification |
|---|---|---|
| REQ-001 | URL Rules, URL Input Service, ZJW API | URL validation, input provenance, batch/list/browser source tests |
| REQ-002 | ImportBatch reuse | integration test asserts batch/paper/file relation |
| REQ-003 | Collector, source paper uniques | duplicate import test |
| REQ-004 | Parser, source questions | HTML fixture parser tests |
| REQ-005 | difficulty mapping, source label provider | mapping unit tests, classification context test |
| REQ-006 | Paper renderer, File Bridge | one paper -> one file/task/mineru mock test |
| REQ-007 | Split strategy router | pure_paper vs handout routing tests |
| REQ-008 | Paper rule splitter | fixture rule split tests; no LLM called |
| REQ-009 | Handout LLM splitter | handout fixture routes to LLM mock |
| REQ-010 | Draft builder | many drafts from one file test |
| REQ-011 | Draft links and trace APIs | traceability API test |
| REQ-012 | Review UX/API preview | component/API contract tests |
| REQ-013 | Retry APIs | paper/question retry tests |
| REQ-014 | Collector policy | blocked fixture test |
| REQ-015 | Browser payload API, URL Input Service, parser ingress | browser payload source_url provenance integration test |
| REQ-016 | Test strategy | CI does not call network |

### 8.2 Migration Summary

New migration should:

1. Create `zjw_import_url_inputs`.
2. Create `zjw_source_papers`.
3. Create `zjw_source_questions`.
4. Create `zjw_paper_renders`.
5. Create `zjw_split_runs`.
6. Create `zjw_question_draft_links`.
7. Add indexes and partial unique constraints.
8. Add SQLAlchemy models and export from `backend/app/models/__init__.py`.

No existing table alteration is required for the planned delivery unless implementation discovers a missing index on existing `files`/`processing_tasks`.

### 8.3 Planning Readiness Gate

Planning is ready for `task.py start` only when:

- PRD, design and implementation plan have been reviewed.
- The per-paper MinerU cost boundary is accepted.
- Pure paper rule-splitting coverage is accepted.
- Handout LLM path is explicitly scoped as a separate route, not the ZJW default.
- Review UX direction is accepted: compact default view, source detail on demand.
- Browser payload is included as a real delivery path, not a schema-only placeholder.
- Test fixtures, fake collector and mock MinerU are accepted as automated-test strategy, not as substitutes for product capability.
- Implementation does not start from a dirty worktree unrelated to this task.
