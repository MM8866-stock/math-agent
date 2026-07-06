---
generated_by: Codex
generated_at: 2026-07-05T00:00:00+08:00
task_type: trellis-complex-planning
trellis_task: .trellis/tasks/07-05-zjw-single-question-mineru-import
status: in_progress
version: 5.1
---

# 组卷网试卷规则切题 MinerU 导入集成方案

> 本文档是复杂任务入口。正式生命周期产物在 `.trellis/tasks/07-05-zjw-single-question-mineru-import/`：
>
> - PRD: `prd.md`
> - 技术设计: `design.md`
> - 实施计划: `implement.md`

## 1. 当前结论

这是一个大的功能集成，不是“小改动”。

上一版“每题 PDF -> 每题 MinerU -> 单题草稿”的设计已被替换。MinerU 接口按次收费，组卷网题目又基本以成套试卷出现，所以默认方案应改为：

```text
组卷网来源层
  URL 输入证据 -> 详情页 URL -> 试卷 HTML -> 来源题 DOM/元数据 -> 整卷 PDF + 单题预览 PNG

math-agent 导入层
  整卷 PDF -> 1 个 File/ProcessingTask -> 1 次 MinerU -> 纯试卷规则切题 -> 多个 QuestionDraft -> 分类/审核/发布
```

关键决策：

- 组卷网默认是 `pure_paper`，使用规则切题，不默认调用 LLM。
- 讲义才走 LLM 辅助切题，因为讲义是“知识点讲解 + 例题 + 练习”混排。
- 每张来源试卷默认只创建 1 个 `File`、1 个主 `ProcessingTask`、1 次 MinerU 调用。
- 单题 PNG/HTML 只用于审核预览，不作为 MinerU 输入。
- 系统必须提供组卷网 URL 导入入口，URL 来源必须可追溯：手动单 URL、批量粘贴、列表页派生详情页、browser payload `source_url` 都要落库。
- 新增表从上一版 4 表调整为 6 表：
  - `zjw_import_url_inputs`
  - `zjw_source_papers`
  - `zjw_source_questions`
  - `zjw_paper_renders`
  - `zjw_split_runs`
  - `zjw_question_draft_links`
- 不新增 `zjw_batches`，复用 `import_batches`。
- 不新增 `zjw_mineru_results`，复用 `files`、`processing_tasks`、`OcrBlock`、`ParsedPage`。
- 难度系数原样保存，`0.85` 表示更容易，转换为 `基础/中等/拔高` 后再参与分类上下文。
- refresh 后如果用新草稿替换或更新同一道正式题，`zjw_question_draft_links` 必须保留新旧来源版本历史，不用 `question_id` 唯一约束挤掉旧证据。
- 审核页必须是交互式工作区：题目队列、当前题编辑、来源抽屉/标签页、按需大图预览；不要把所有信息堆在一个高密度页面里。

### 1.1 URL 来源定义

组卷网 URL 只能来自明确入口，不能靠系统猜测：

| 来源 | 输入位置 | 结果 |
|---|---|---|
| 用户手动输入单个详情页 URL | 前端“组卷网 URL 导入”单 URL 输入框 | 直接校验并创建/复用来源试卷 |
| 用户批量粘贴多行 URL | 同一导入表单的批量文本区域 | 逐行校验，可混合详情页和列表页 |
| 用户提交列表页/搜索结果页 URL | URL 导入表单 | collector 低频提取详情页 URL，受 `limit_per_page` 限制 |
| collector 派生详情页 URL | 系统从列表页/搜索结果页提取 | 作为子输入记录，保留父级列表页 URL |
| 浏览器 payload `source_url` | 浏览器 payload 导入接口 | 校验后作为 payload 的来源 URL 证据 |

落库规则：

- `zjw_import_url_inputs` 保存本次提交/发现的 URL 证据，包括 rejected、blocked、skipped。
- `zjw_source_papers.url` 只保存最终归一化详情页 URL，不保存列表页、关键词、账号页或 Cookie/验证码链接。
- 列表页发现出的详情页必须能反查父级列表页输入。
- 浏览器 payload 的 `source_url` 必须通过同一 URL 校验，不能因为来自浏览器就绕过后端规则。

## 2. 任务生命周期

```mermaid
flowchart TD
  Create["创建 Trellis 任务\n07-05-zjw-single-question-mineru-import"] --> PRD["Phase 1.1 PRD\n目标/范围/验收"]
  PRD --> Design["Phase 1.1 Design\n架构/数据库/API/流程图"]
  Design --> ImplementPlan["Phase 1.1 Implement Plan\n分阶段实施/门禁/回滚"]
  ImplementPlan --> Review["人工评审\n确认每卷一次 MinerU 和规则切题"]
  Review --> Start{"task.py start?"}
  Start -- "否" --> Review
  Start -- "是" --> Execute["Phase 2 Execute\n按阶段实现"]
  Execute --> Check["Phase 2/3 Check\nlint/test/migration/build"]
  Check --> Commit["Phase 3 Commit\n每个可验收小任务提交"]
  Commit --> Finish["Phase 3 Finish\n总结/归档"]
```

当前状态：in_progress。Phase 0 到 Phase 9 的自动化闭环已经覆盖 URL/browser payload 导入、整卷渲染、每卷一次 MinerU mock、规则切题、草稿审核、发布回写、refresh 后新草稿更新同一道正式题，以及正式题按 `question_id` 反查 ZJW 多版本来源历史。剩余不能用自动化替代的验收边界是真实站点 + 真实 MinerU 的人工 E2E。后续如 PRD、设计或实施顺序继续变化，以 `.trellis/tasks/07-05-zjw-single-question-mineru-import/` 中三份生命周期文档为准，并同步回写本文档的概览。

## 3. 文档类型切题策略

| 文档类型 | 典型结构 | 切题策略 | LLM 使用 |
|---|---|---|---|
| 纯试卷 | 题号连续、题型分区、答案解析集中或按题排列 | 规则切题，组卷网默认复用这一套逻辑 | 默认不使用 |
| 讲义 | 知识点讲解 + 例题 + 练习混排，文本讲解占比高 | 规则预分段后由 LLM 辅助识别题目 | 仅在讲义路径使用 |

组卷网导入默认属于“纯试卷”。只有用户明确导入讲义，或系统检测到知识讲解段落占比高、题号连续性弱、例题/变式/练习混排时，才进入讲义 LLM 切题路径。

## 4. 框架图

```mermaid
flowchart LR
  subgraph Client["前端/人工入口"]
    URLForm["URL 导入\n单个/批量/列表页"]
    BrowserPayload["浏览器 payload 导入"]
    ImportCenter["导入中心"]
    ReviewQueue["审核队列"]
    ReviewWorkspace["当前题审核"]
    SourceDrawer["来源抽屉/弹窗"]
  end

  subgraph Api["FastAPI /api/v1"]
    ZjwApi["组卷网路由"]
    FileApi["文件/任务路由"]
    DraftApi["草稿路由"]
  end

  subgraph ZjwDomain["组卷网来源域"]
    Collector["采集器\nURL/低频下载/报告"]
    Parser["解析器\n试卷/来源题/细目表"]
    Previewer["预览生成器\n单题 HTML/PNG"]
    PaperRenderer["整卷渲染器\n生成 PDF"]
    Bridge["文件桥接\n试卷 -> File/Task"]
    Router["切题策略路由"]
    RuleSplitter["纯试卷规则切题器"]
    HandoutSplitter["讲义 LLM 切题器"]
    Builder["草稿构建器\n切题结果 -> 草稿"]
  end

  subgraph Existing["现有导入系统"]
    MinerU["MinerU 阶段\n每卷一次"]
    Normalizer["OcrBlock/ParsedPage"]
    Classifier["分类服务"]
    Publisher["审核/发布"]
  end

  subgraph DB["PostgreSQL"]
    ZjwTables["zjw_import_url_inputs\nzjw_source_papers\nzjw_source_questions\nzjw_paper_renders\nzjw_split_runs\nzjw_question_draft_links"]
    CoreTables["import_batches\nfiles\nprocessing_tasks\nquestion_drafts\nquestions"]
  end

  URLForm --> ZjwApi
  BrowserPayload --> ZjwApi
  ZjwApi --> Collector --> Parser
  Parser --> Previewer
  Parser --> PaperRenderer --> Bridge --> FileApi
  Bridge --> MinerU --> Normalizer --> Router
  Router --> RuleSplitter --> Builder
  Router --> HandoutSplitter --> Builder
  Builder --> Classifier --> DraftApi --> ReviewQueue --> ReviewWorkspace --> Publisher
  ReviewWorkspace --> SourceDrawer
  Parser --> ZjwTables
  PaperRenderer --> ZjwTables
  RuleSplitter --> ZjwTables
  Builder --> CoreTables
  Builder --> ZjwTables
  Publisher --> CoreTables
```

## 5. 主流程图

```mermaid
flowchart TD
  Start["用户提交单 URL/批量 URL/浏览器 payload"] --> Validate["校验 URL 类型和导入参数"]
  Validate --> Batch["创建 import_batches"]
  Batch --> InputRows["写入 zjw_import_url_inputs\n记录 URL 来源"]
  InputRows --> Discover{"入口类型?"}
  Discover -- "详情页 URL" --> DetailUrls["详情页 URL 列表"]
  Discover -- "列表页/搜索结果页" --> CollectLinks["采集器收集详情页链接"]
  Discover -- "浏览器 payload" --> Payload["校验 source_url\n保存 payload HTML"]
  CollectLinks --> ChildInputs["写 collector_detail_url\n关联父级列表 URL"]
  ChildInputs --> DetailUrls
  DetailUrls --> SkipKnown{"来源试卷已存在且未 refresh?"}
  SkipKnown -- "是" --> MarkSkipped["记录 skipped"]
  SkipKnown -- "否" --> Download["低频下载详情页 HTML"]
  Download --> ParsePaper["写入 zjw_source_papers"]
  Payload --> ParsePaper
  ParsePaper --> ParseQuestions["写入 zjw_source_questions"]
  ParseQuestions --> Preview["生成单题预览 PNG/HTML"]
  ParseQuestions --> RenderPaper["整卷图片本地化并生成 paper.pdf"]
  RenderPaper --> RenderOk{"PDF 可打开?"}
  RenderOk -- "否" --> RenderFailed["整卷渲染失败"]
  RenderOk -- "是" --> PaperRender["写 zjw_paper_renders"]
  PaperRender --> CreateFile["文件桥接创建 1 个 File/ProcessingTask"]
  CreateFile --> MinerU["现有 MinerU 阶段\n每卷一次"]
  MinerU --> MinerUOk{"MinerU 成功?"}
  MinerUOk -- "否" --> MinerUFailed["试卷任务失败"]
  MinerUOk -- "是" --> Route["切题策略路由"]
  Route --> Pure{"pure_paper?"}
  Pure -- "是" --> RuleSplit["规则切题\n不调用 LLM"]
  Pure -- "否" --> HandoutSplit["讲义 LLM 辅助切题"]
  RuleSplit --> SplitRun["写 zjw_split_runs"]
  HandoutSplit --> SplitRun
  SplitRun --> Links["写 zjw_question_draft_links\nsplit 证据"]
  Links --> Drafts["生成多个 QuestionDraft"]
  Drafts --> UpdateLinks["回写 draft_id/metadata_snapshot"]
  UpdateLinks --> Classify["来源标签 + 现有分类服务"]
  Classify --> Review["审核队列 + 当前题 + 来源抽屉"]
  Review --> Publish{"人工发布?"}
  Publish -- "否" --> Pending["草稿待审"]
  Publish -- "是" --> Question["写入 questions 并回写 question_id"]
```

## 6. 数据库设计

### 6.1 复用现有表

| 表 | 复用方式 | 本方案不新增 |
|---|---|---|
| `import_batches` | 组卷网导入的用户可见批次 | 不新增 `zjw_batches` |
| `files` | 每张试卷 PDF 一个文件 | 不新增每题 `File` |
| `processing_tasks` | 每张试卷一个主任务 | 不新增平行任务状态机 |
| `OcrBlock` / `ParsedPage` | 整卷 MinerU 产物和审核溯源 | 不新增 `zjw_mineru_results` |
| `question_drafts` | 审核前可编辑草稿 | 不新增来源元数据大字段 |
| `question_metadata_suggestions` | 保存来源标签或 LLM 分类建议 | 不把外部知识点直接写死 |
| `questions` | 审核发布后的正式题库 | 来源题不得直接发布 |

### 6.2 ERD

```mermaid
erDiagram
  IMPORT_BATCHES ||--o{ FILES : 包含
  IMPORT_BATCHES ||--o{ ZJW_IMPORT_URL_INPUTS : 记录
  IMPORT_BATCHES ||--o{ ZJW_SOURCE_PAPERS : 分组
  ZJW_IMPORT_URL_INPUTS ||--o{ ZJW_IMPORT_URL_INPUTS : 发现
  ZJW_IMPORT_URL_INPUTS ||--o| ZJW_SOURCE_PAPERS : 创建或复用
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SOURCE_QUESTIONS : 包含
  ZJW_SOURCE_PAPERS ||--o{ ZJW_PAPER_RENDERS : 渲染
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SPLIT_RUNS : 切题运行
  ZJW_SPLIT_RUNS ||--o{ ZJW_QUESTION_DRAFT_LINKS : 创建
  ZJW_SOURCE_QUESTIONS ||--o{ ZJW_QUESTION_DRAFT_LINKS : 关联
  FILES ||--o{ PROCESSING_TASKS : 运行
  FILES ||--o{ QUESTION_DRAFTS : 产出
  PROCESSING_TASKS ||--o{ ZJW_SPLIT_RUNS : 追踪
  QUESTION_DRAFTS ||--o| ZJW_QUESTION_DRAFT_LINKS : 来源
  QUESTIONS ||--o{ ZJW_QUESTION_DRAFT_LINKS : 来源历史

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
    string split_strategy
    string status
  }
  ZJW_SOURCE_QUESTIONS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    uuid import_batch_id FK
    uuid origin_input_id FK
    int source_version
    boolean is_current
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
    uuid import_batch_id FK
    uuid origin_input_id FK
    int source_version
    uuid file_id FK
    string render_hash
    string pdf_path
    string status
  }
  ZJW_SPLIT_RUNS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    uuid import_batch_id FK
    uuid origin_input_id FK
    int source_version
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

### 6.3 新增表职责

| 表 | 职责 |
|---|---|
| `zjw_import_url_inputs` | URL 输入证据，保存用户提交 URL、collector 派生 URL、browser payload `source_url`、父子关系和 rejected/blocked/skipped 状态 |
| `zjw_source_papers` | 试卷详情页事实源，保存 URL、raw HTML、文档类型、切题策略、状态和统计 |
| `zjw_source_questions` | HTML 解析出的来源题，按 `source_version` 保存题号、题型、难度、知识点、答案解析、单题预览和触发批次 |
| `zjw_paper_renders` | 整卷渲染版本，保存归一化 HTML、本地资源、整卷 PDF、hash、file 指针、`source_version` 和触发批次 |
| `zjw_split_runs` | 一次切题运行，保存规则版本、策略、MinerU hash、匹配统计、切题报告、`source_version` 和触发批次 |
| `zjw_question_draft_links` | 来源题到草稿/正式题的桥，保存 markdown span、page range、block ids、split evidence；同一正式题允许保留多个历史来源版本 link |

## 7. API 设计

| 方法 | 路径 | 用途 | 交付状态 |
|---|---|---|---|
| `POST` | `/api/v1/zjw/imports/urls` | 提交单个/批量列表页或详情页 URL，记录 URL 来源并创建批次 | 必交付 |
| `POST` | `/api/v1/zjw/imports/browser-payload` | 浏览器侧结构化 payload 导入，`source_url` 作为 URL 输入证据进入同一主流程 | 必交付 |
| `GET` | `/api/v1/zjw/imports/{batch_id}` | 查询批次、来源试卷、来源题、阶段状态 | 必交付 |
| `GET` | `/api/v1/zjw/papers/{paper_id}` | 查询来源试卷、整卷 render、split run、任务状态 | 必交付 |
| `POST` | `/api/v1/zjw/papers/{paper_id}/retry` | 试卷级重试 collect/render/mineru/split | 必交付 |
| `GET` | `/api/v1/zjw/questions/{source_question_id}` | 查询单题预览、来源元数据、split evidence、关联草稿 | 必交付 |
| `POST` | `/api/v1/zjw/questions/{source_question_id}/retry` | 题目级重试 split_match/draft/classify | 必交付 |
| `GET` | `/api/v1/zjw/assets/questions/{source_question_id}/preview.png` | 受控读取单题 PNG | 必交付 |

## 8. 审核页交互

默认审核页不再把 PNG、Markdown、来源元数据、split evidence、raw HTML 全部铺开。交互目标：

- 左侧：紧凑题目队列，可按低置信、缺答案、解析缺失、题型筛选。
- 中间：当前题编辑区，聚焦题干、选项、答案、解析。
- 右侧：关键状态和操作，例如发布、拒绝、重试、确认元数据。
- 来源抽屉/标签页：按需查看预览 PNG、来源题型、难度系数、知识点、来源 URL、切题证据、raw HTML。
- 大图预览：单题图片使用弹窗或 lightbox 展示。
- 默认只暴露高风险 badge，不默认展示所有低层证据。

## 9. 实施阶段

```mermaid
flowchart TD
  F["Phase 0\nFixture 和参考样本"] --> M["Phase 1\n数据模型和迁移"]
  M --> P["Phase 2\nURL 规则、采集器和解析器"]
  P --> V["Phase 2.5\n来源版本追溯和存储路径"]
  V --> R["Phase 3\n整卷渲染和单题预览"]
  R --> B["Phase 4\nFile Bridge 和每卷一次任务调度"]
  B --> S["Phase 5\n切题策略路由和纯试卷规则切题"]
  S --> D["Phase 6\n草稿生成、来源关联和分类上下文"]
  D --> G["Phase 6.5\n主流水线分流和版本安全"]
  G --> A["Phase 7\nZJW API、批次状态和重试入口"]
  A --> U["Phase 8\n交互式审核体验"]
  U --> E["Phase 9\n端到端验收和清理"]
```

每个阶段的详细交付物、验收标准、建议提交信息和回滚点见 `.trellis/tasks/07-05-zjw-single-question-mineru-import/implement.md`。

## 10. 质量门禁

后端改动：

```bash
cd /home/meng/projects/math-agent/backend
.venv/bin/ruff check app/
.venv/bin/python -m pytest tests/
```

模型/迁移改动：

```bash
cd /home/meng/projects/math-agent/backend
.venv/bin/alembic upgrade head
```

前端改动：

```bash
cd /home/meng/projects/math-agent/frontend
npm run lint
npm test
npm run build
```

联调/导入实测遵守 `docs/guides/前后端联调测试指南.md`，默认通过 `scripts/start-dev-services.ps1` 启动本地服务。

## 11. 完整交付验收重点

- 20 题组卷网 fixture 在自动化测试中只产生 1 次 MinerU mock 调用；真实路径按每卷一次调用真实 MinerU。
- 批次状态区分本批次 `planned_calls`、`actual_calls` 和 `reused_calls`，复用历史 MinerU 结果不展示为本批次新增付费调用。
- 单个详情页、批量 URL、列表页派生详情页、browser payload `source_url` 都能在 `zjw_import_url_inputs` 中追溯。
- 来源试卷 `url` 只保存详情页 URL；列表页/搜索结果页只作为输入证据和父级发现来源。
- 纯试卷路径规则切题，不调用 LLM splitter。
- 讲义 fixture 能路由到 LLM mock，且与组卷网 pure-paper 路径分离。
- URL 导入和浏览器 payload 导入都能进入同一来源追溯、整卷渲染、切题、草稿生成和审核链路。
- 每道草稿都有来源题、split run、markdown span、page range、block ids 和 preview。
- refresh 后用新草稿替换或更新同一道正式题时，新旧来源版本 link 都能保留并反查同一个 `question_id`；该闭环必须由 `/publish-to-question`、前端“更新已有题”动作和 `/questions/{question_id}/zjw-source-history` 共同验收。
- 审核页默认低密度，来源信息按需展开。

## 12. 变更记录

| 日期 | 版本 | 变更内容 |
|---|---|---|
| 2026-07-05 | 1.0 | 初始 HTML 定界、单题渲染、MinerU Markdown 入库方案 |
| 2026-07-05 | 2.0 | 参考 `math-tutor` 重写，引入来源暂存、File Bridge、难度系数方向修正 |
| 2026-07-05 | 2.1 | 补齐框架图、主流程图、数据库 ERD、字段级表设计、索引约束 |
| 2026-07-05 | 3.0 | 改为 Trellis 复杂任务生命周期文档，拆分 PRD、技术设计和实施计划 |
| 2026-07-05 | 4.0 | 根据成本和体验反馈改为整卷一次 MinerU、纯试卷规则切题、交互式审核体验 |
| 2026-07-05 | 4.1 | 移除缩减交付口径，浏览器 payload 纳入完整交付范围，测试替身仅作为自动化测试策略 |
| 2026-07-05 | 4.2 | 补清 URL 来源：单 URL、批量 URL、列表页派生、browser payload `source_url` 均作为输入证据追溯 |
| 2026-07-06 | 4.3 | 同步任务进入执行阶段后的阶段顺序、版本追溯字段和中文化图示标签 |
| 2026-07-06 | 4.4 | 补充 Phase 6.5 主流水线分流，修正 link 与草稿生成顺序，明确 MinerU 复用预算展示 |
| 2026-07-06 | 4.5 | 细化正式题多版本来源追溯，修正当前阶段状态 |
| 2026-07-06 | 5.1 | 修正外围索引旧标题，拆清基础发布回写与 refresh 替换/更新同题的完整验收边界 |
| 2026-07-06 | 5.2 | 补齐 refresh 更新正式题和正式题来源历史自动化闭环，剩余人工边界收敛为真实站点 E2E |
