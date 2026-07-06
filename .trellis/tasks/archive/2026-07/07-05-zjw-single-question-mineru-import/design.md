# 组卷网试卷规则切题 MinerU 导入集成技术设计

## 1. 引言

### 1.1 目的

本文档定义 `math-agent` 中“组卷网试卷规则切题 MinerU 导入集成”的技术方案，供后端、前端、测试和后续实现代理使用。

方案已经从上一版“每题 PDF 调 MinerU”调整为“整卷一次 MinerU + 纯试卷规则切题”。调整原因是 MinerU 按次收费，单题调用会显著放大费用和耗时；而组卷网题目基本以成套试卷出现，题号、题型、答案解析和细目表足够支撑规则切题。

### 1.2 范围

范围内：

- URL 采集：手动单 URL、批量 URL、列表页、详情页、浏览器 payload `source_url`、低频采集、跳过已知 URL。
- URL 来源追溯：记录用户提交 URL、collector 派生详情页 URL、browser payload `source_url` 和最终来源试卷 URL 的映射。
- HTML 解析：试卷详情页、来源题 DOM、答案解析、细目表、难度系数、知识点。
- 整卷渲染：整张试卷 HTML/PDF，单题 PNG/HTML 仅用于审核预览。
- MinerU 复用：每张来源试卷默认一次 MinerU，复用现有 `OcrBlock` / `ParsedPage` / `full.md`。
- 切题策略：纯试卷规则切题；讲义 LLM 辅助切题；组卷网默认走纯试卷规则切题。
- 草稿生成：一次整卷 MinerU 结果生成多道 `QuestionDraft`。
- 来源追溯：来源试卷、来源题、整卷渲染、切题运行、文件、任务、草稿、正式题全链路可查。
- 审核交互：队列式审核、按需来源抽屉/标签页/弹窗，不做高密度大杂烩页面。
- 数据库迁移、API 合约、存储布局、测试策略、回滚策略。

范围外：

- 登录态、验证码、付费内容、访问限制绕过。
- 保存第三方账号、密码、Cookie 或浏览器会话。
- 绕过审核直接发布正式题。
- 智能组卷算法本身。
- 不提供组卷网纯试卷“默认 LLM 切题”的路径。
- 不提供组卷网“按题调用 MinerU”的默认路径。

### 1.3 术语与缩写

| 术语 | 定义 |
|---|---|
| ZJW | 组卷网/学科网题源页面，主要指 `zujuan.xkw.com` |
| URL 输入证据 | 用户、浏览器 payload 或 collector 本次提交/发现的一条 URL 记录，对应 `zjw_import_url_inputs` |
| 来源试卷 | 一个组卷网试卷详情页，对应 `zjw_source_papers` |
| 来源题 | 从 HTML 中识别出的单题来源证据，对应 `zjw_source_questions` |
| 试卷渲染 | 整张试卷渲染产物，对应 `zjw_paper_renders` |
| 切题运行 | 一次切题运行，记录策略、版本、证据和质量汇总 |
| 纯试卷 | 题号连续、题型分区明确的成套试卷 |
| 讲义 | 知识点讲解 + 例题 + 练习混排的讲义 |
| 难度系数 | 来源页面难度系数，通常数值越高越容易 |

### 1.4 参考资料

- PRD: [prd.md](./prd.md)
- 实施计划: [implement.md](./implement.md)
- 入口文档: [docs/planning/组卷网HTML单题渲染MinerU结构化方案-2026-07-05.md](../../../docs/planning/组卷网HTML单题渲染MinerU结构化方案-2026-07-05.md)
- 通用结构化引擎: [docs/design/通用题目结构化引擎设计.md](../../../docs/design/通用题目结构化引擎设计.md)
- math-tutor 参考方案: `/mnt/c/Users/Meng/Documents/CodexProject/math-tutor/XKW_SMART_PAPER_TECHNICAL_DESIGN.md`
- math-tutor 参考实现: `backend/services/xkw_adapter.py`、`backend/services/zjw_service.py`、`backend/repositories/zjw_repository.py`、`backend/zjw_database.py`

## 2. 系统概览

### 2.1 系统上下文

现有 `math-agent` 主链路是“文件导入 -> MinerU -> 切题 -> 分类 -> 审核 -> 发布”。组卷网集成新增的是上游来源域和纯试卷规则切题能力：

1. 从组卷网页面拿到更可靠的题目边界和元数据。
2. 将整张试卷渲染为一个 PDF，并以一个 `File` 进入现有导入系统。
3. 仅调用一次 MinerU 获取整卷 Markdown、块和页图。
4. 用 HTML 来源题顺序、题号、题型分区和 MinerU 块顺序执行规则切题。
5. 每道来源题生成一个草稿，并保留规则证据和审核预览。

组卷网来源域不替代 `QuestionDraft`、`Question`、`ProcessingTask` 或 MinerU 产物表。

### 2.2 高层架构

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
    ZjwApi["zjw 路由"]
    FileApi["files/tasks 路由"]
    DraftApi["question-drafts 路由"]
  end

  subgraph ZjwDomain["组卷网来源域"]
    UrlRules["url_rules\n域名校验/详情页识别"]
    ImportOrchestrator["import_orchestrator\n批次编排/后台执行"]
    Collector["collector\n低频下载/跳过列表/报告"]
    PayloadAdapter["payload_adapter\npayload 校验/清洗"]
    Parser["parser\n试卷/来源题/细目表"]
    Previewer["previewer\n单题 HTML/PNG 预览"]
    PaperRenderer["paper_renderer\n整卷 HTML -> PDF"]
    Bridge["file_bridge\n试卷渲染 -> File/Task"]
    PipelineBridge["pipeline_bridge\n任务上下文分流"]
    Router["split_strategy_router\npure_paper/handout"]
    RuleSplitter["paper_rule_splitter\n纯试卷规则切题"]
    HandoutSplitter["handout_llm_splitter\n讲义 LLM 辅助"]
    Builder["draft_builder\n切题结果 -> drafts"]
    Labels["source_label_provider\n来源知识点/难度上下文"]
  end

  subgraph Existing["现有导入链路"]
    MinerU["MinerU 阶段\n每卷一次"]
    Normalizer["normalizer\nOcrBlock/ParsedPage"]
    Classifier["分类服务"]
    Publisher["审核/发布"]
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
  ZjwApi --> ImportOrchestrator --> UrlRules
  UrlRules --> Collector --> Parser
  UrlRules --> PayloadAdapter --> Parser
  Parser --> Previewer
  Parser --> PaperRenderer --> Bridge --> FileApi
  Bridge --> MinerU --> Normalizer --> PipelineBridge --> Router
  Router --> RuleSplitter --> Builder
  Router --> HandoutSplitter --> Builder
  Builder --> Classifier --> DraftApi --> ReviewQueue --> ReviewWorkspace --> Publisher
  ReviewWorkspace --> SourceDrawer
  Collector --> ZjwFiles
  PayloadAdapter --> ZjwFiles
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

### 2.3 任务生命周期

```mermaid
flowchart TD
  Plan["Phase 1 规划\nprd.md + design.md + implement.md"] --> Review["人工评审\n确认完整交付范围和风险"]
  Review --> Start{"task.py start?"}
  Start -- "未确认" --> Plan
  Start -- "确认" --> Execute["Phase 2 执行\n分阶段实现"]
  Execute --> Gate["质量门禁\nlint/type/test/migration/build"]
  Gate --> ReviewDiff["代码审查\n功能/安全/数据流"]
  ReviewDiff --> SpecUpdate["必要时更新 .trellis/spec"]
  SpecUpdate --> Commit["本地 commit"]
  Commit --> Finish["Phase 3 收尾\n总结/归档"]
```

本任务已经通过规划评审并进入 `in_progress` 执行阶段。该生命周期图仍作为后续变更约束：如果执行中发现需求或设计必须调整，先回写 `prd.md` / `design.md` / `implement.md`，再继续实现对应阶段。

### 2.4 关键组件

| 组件 | 职责 | 不负责 |
|---|---|---|
| `zjw` API 路由 | URL 导入、批次查询、试卷/题目预览、重试请求 | 不直接解析 HTML 或发布题 |
| `import_orchestrator.py` | 创建 ZJW 批次后编排 URL/payload -> 来源表 -> 渲染 -> File Bridge -> MinerU 后续分流；提供依赖注入的 fake collector/renderer/mock MinerU 测试边界 | 不把业务逻辑塞进 API 路由；不绕过现有 `ProcessingTask` 阶段状态 |
| `url_rules.py` | URL 校验、canonical 归一、详情页识别 | 不访问网络 |
| `url_input_service.py` | 保存手动 URL、批量 URL、collector 派生 URL、browser payload `source_url` 的输入证据 | 不把列表页直接当来源试卷 |
| `collector.py` | 低频采集、跳过列表、运行脚本、保存报告 | 不直接写正式题库 |
| `payload_adapter.py` | 校验和清洗浏览器 payload，把结构化 DOM 转成 parser 可复用的安全来源 HTML | 不跳过来源表、整卷渲染、切题或审核链路 |
| `parser.py` | raw HTML -> 来源试卷/来源题 | 不决定最终 MinerU 文本 |
| `previewer.py` | 单题 HTML/PNG 预览生成 | 不调用 MinerU |
| `paper_renderer.py` | 整卷 HTML -> PDF | 不生成每题 MinerU 输入 |
| `file_bridge.py` | 试卷渲染产物 -> `File` + `ProcessingTask` | 不重复实现任务状态机 |
| `pipeline_bridge.py` | 在现有 `ProcessingTask` split/classify 阶段识别当前 ZJW `render_id/source_version/split_run_id`，分流到规则/讲义切题并限制当前版本草稿范围 | 不按 `file_id` 猜当前版本；不清空旧来源版本草稿 |
| `split_strategy_router.py` | 判断 `pure_paper` / `handout` 路径 | 不执行具体切题 |
| `paper_rule_splitter.py` | 纯试卷规则切题 | 不默认调用 LLM |
| `handout_llm_splitter.py` | 讲义 LLM 辅助切题 | 不用于组卷网默认路径 |
| `draft_builder.py` | 切题结果 -> 多个 `QuestionDraft` | 不重新调用 MinerU |
| `source_label_provider.py` | 来源知识点/难度提示 -> 分类上下文 | 不直接发布正式题 |

## 3. 设计考虑

### 3.1 前提假设

- 用户只提交自己有权访问的公开页面 URL。
- 组卷网页面能显示题号、题型、答案、解析、难度系数和知识点，但字段可能缺失。
- 组卷网默认是 `pure_paper`，不是讲义。
- 纯试卷切题可由规则覆盖大多数场景；LLM 只服务讲义或人工指定重跑。
- MinerU 按次收费，应以“每卷一次”为默认成本边界。
- 审核页的信息应按任务流逐步展开，而不是把所有证据同时铺满。

### 3.2 约束

- 数据库为 PostgreSQL，迁移使用 Alembic。
- 新增表必须包含 `tenant_id`。
- 现有前端 API 前缀为 `/api/v1`，错误响应走 `BusinessError`。
- 自动化测试不得访问真实组卷网页面。
- 采集脚本必须低频，真实站点 E2E 只能人工触发。
- 审核页展示来源 PNG 必须走受控接口，不开放整个 `storage/`。

### 3.3 依赖

| 依赖 | 用途 |
|---|---|
| FastAPI | ZJW API、批次查询、重试和预览 |
| SQLAlchemy + Alembic | 模型和迁移 |
| PostgreSQL JSONB | 来源元数据、报告、质量告警、切题证据 |
| Celery | 异步导入任务 |
| Node Playwright 脚本运行时 | 页面采集、整卷渲染、单题预览；必须有明确的 `package.json` / lockfile 落点，不能复用前端测试依赖作为隐式运行时 |
| beautifulsoup4 + 标准库 `html.parser` | HTML 解析；若实现改用 `lxml`，必须同步加入后端依赖清单和测试环境 |
| MinerUClient | 整卷 PDF 结构化解析 |
| 现有分类服务 | 来源知识点和难度提示进入分类建议 |
| Next.js 前端 | 导入入口、审核队列、来源抽屉 |

### 3.4 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 页面 DOM 变化 | 字段错位或解析失败 | selector profile 版本化，保留 raw HTML 和 fixture |
| MinerU 整卷 Markdown 与 HTML 来源题对齐失败 | 草稿错位 | split run 记录匹配证据；低置信进入人工复核 |
| 纯试卷规则覆盖不足 | 切题漏题或合题 | 分层规则、fixture 覆盖、质量告警、人工重切入口 |
| 讲义被误判为纯试卷 | 规则切题失败 | 文档类型检测 + 用户可切换重跑 |
| 难度系数方向误用 | 分类和后续组卷难度失真 | 原始系数只进来源表，分类只看转换后的 `difficulty_hint` |
| 图片本地化失败 | PDF 或预览缺图 | 安全违规、路径逃逸或不受支持来源阻断；同站远程公式/题图临时下载失败时重试，仍失败则写本地占位图并记录 warning，不因单个资源失败阻断整卷 |
| 审核页信息密度过高 | 用户审核压力大、误操作 | 队列式布局，来源信息默认折叠，按需打开 |
| 访问限制/验证码 | 批次失败 | 标记 `blocked`，不绕过，不保存登录态 |

## 4. 架构策略

### 4.1 策略选择

选用“来源证据表 + 整卷渲染 + 每卷一次 MinerU + 规则切题 + 交互式审核”的架构：

- 组卷网 HTML 负责题界、题号、答案解析和来源元数据。
- 整卷 PDF 是 MinerU 输入，降低按次调用成本。
- 单题 PNG/HTML 只是审核预览，不进入 MinerU。
- `File` 仍是进入现有导入中心的桥。
- `QuestionDraft` 仍是审核前唯一可编辑题目载体。
- `zjw_split_runs` 记录切题策略、规则版本、匹配证据和质量报告。
- 来源元数据通过 link 表反查，不塞进 `QuestionDraft` 大表。

### 4.2 备选方案

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| 每题 PDF -> 每题 MinerU | 题界非常稳定 | MinerU 按次收费，慢且性价比低 | 不采用 |
| 整卷 PDF -> LLM 切题 | 实现通用 | 组卷网纯试卷题界清晰，LLM 慢且成本高 | 组卷网不采用 |
| 直接 HTML 文本入库 | 快，少一次 MinerU | 数学公式、图形、表格和检索证据弱 | 不采用 |
| 独立 ZJW 题库表直接发布 | 与 math-tutor 类似，实现短 | 绕过现有审核、分类、去重和文件状态系统 | 不采用 |
| 整卷 PDF -> MinerU -> 规则切题 | 每卷一次 MinerU，复用现有审核链路 | 需要完善规则和证据记录 | 采用 |
| 讲义规则切题 | 快 | 讲解文字和题目混排，规则边界不稳定 | 不采用 |
| 讲义 LLM 辅助切题 | 适配复杂文本 | 慢、成本高 | 仅讲义采用 |

### 4.3 关键架构决策

| 决策 | 原因 | 需求 |
|---|---|---|
| ADR-ZJW-001 复用 `import_batches` | 用户已在导入中心按批次管理文件 | REQ-002 |
| ADR-ZJW-002 每张试卷一个 `File` | 降低 MinerU 调用次数，复用现有任务中心 | REQ-006 |
| ADR-ZJW-003 新增 `zjw_paper_renders` | render 从题目级改为试卷级 | REQ-006 |
| ADR-ZJW-004 新增 `zjw_split_runs` | 规则切题需要版本、证据、质量汇总 | REQ-008 |
| ADR-ZJW-005 组卷网默认 `pure_paper` | 成套试卷题界清晰，默认不应 LLM 切题 | REQ-007 |
| ADR-ZJW-006 讲义才走 LLM 辅助 | 讲义中文本讲解和题目混排，规则不够稳 | REQ-009 |
| ADR-ZJW-007 难度双轨 | 来源系数方向与内部难度不同，必须防误用 | REQ-005 |
| ADR-ZJW-008 fixture 优先测试 | 自动化测试不能依赖真实站点 | REQ-016 |
| ADR-ZJW-009 审核信息按需展开 | 避免信息密度过高影响使用 | REQ-012 |
| ADR-ZJW-010 URL 输入证据独立建模 | 用户提交 URL、collector 派生 URL、browser payload `source_url` 必须可追溯，不能只保存最终详情页 | REQ-001, REQ-015 |
| ADR-ZJW-011 来源题身份使用版本内顺序 | 真实试卷可能出现同题复用、题号缺失或 DOM hash 相同，来源证据不能被 hash 唯一约束误删 | REQ-004 |

## 5. 系统架构

### 5.1 端到端流程

```mermaid
flowchart TD
  Start["用户提交单个/批量 URL 或 browser payload"] --> Validate["校验域名、URL 类型、参数"]
  Validate --> Batch["创建 import_batches"]
  Batch --> InputRows["写 zjw_import_url_inputs\n记录 URL 来源"]
  InputRows --> InputType{"入口类型?"}
  InputType -- "详情页 URL" --> DetailList["详情页 URL 列表"]
  InputType -- "列表/搜索结果页 URL" --> Discover["采集器低频收集详情页链接"]
  InputType -- "浏览器 payload" --> PayloadPaper["校验 source_url\n保存 payload HTML"]
  Discover --> DiscoveredRows["写 collector 派生 URL 输入\n关联父级列表 URL"]
  DiscoveredRows --> DetailList
  DetailList --> SkipPaper{"来源试卷已存在且未 refresh?"}
  SkipPaper -- "是" --> PaperSkipped["标记本次 URL 输入 skipped\n不改既有 paper 状态"]
  SkipPaper -- "否，URL 详情页" --> Download["低频下载 raw HTML"]
  Download --> PaperRow["写 zjw_source_papers"]
  PayloadPaper --> SkipPaper
  SkipPaper -- "否，browser payload" --> PaperRow
  PaperRow --> Parse["解析来源题和细目表"]
  Parse --> QuestionRows["写 zjw_source_questions"]
  QuestionRows --> Preview["生成单题审核预览 HTML/PNG"]
  QuestionRows --> RenderPaper["整卷图片本地化并渲染 PDF"]
  RenderPaper --> RenderCheck{"整卷 PDF 可打开?"}
  RenderCheck -- "否" --> RenderFailed["试卷渲染失败"]
  RenderCheck -- "是" --> PaperRenderRow["写 zjw_paper_renders"]
  PaperRenderRow --> FileBridge["创建 1 个 File/ProcessingTask/关联上下文"]
  FileBridge --> MinerU["现有 MinerU 阶段\n每卷一次"]
  MinerU --> MinerUOk{"MinerU 成功?"}
  MinerUOk -- "否" --> MinerUFailed["任务/文件/试卷失败"]
  MinerUOk -- "是" --> Route["切题策略路由"]
  Route --> Pure{"document_type=pure_paper?"}
  Pure -- "是" --> RuleSplit["规则切题\n不调用 LLM"]
  Pure -- "否" --> HandoutSplit["讲义 LLM 辅助切题"]
  RuleSplit --> SplitRun["写 zjw_split_runs"]
  HandoutSplit --> SplitRun
  SplitRun --> LinkEvidence["写 zjw_question_draft_links\nsplit 证据"]
  LinkEvidence --> BuildDrafts["生成多道 QuestionDraft"]
  BuildDrafts --> UpdateLinks["回写 draft_id/metadata_snapshot"]
  UpdateLinks --> Classify["来源标签 + 现有分类服务"]
  Classify --> Review["审核队列\n当前题 + 按需来源抽屉"]
  Review --> Publish{"人工发布?"}
  Publish -- "否" --> Pending["草稿待审"]
  Publish -- "新建正式题" --> NewQuestion["写 questions\n回写 question_id"]
  Publish -- "更新已有题" --> UpdateQuestion["校验 question_id/version\n更新 questions"]
  UpdateQuestion --> Lineage["写 QuestionLineage edited\n保留新旧 ZJW link"]
  NewQuestion --> Lineage
```

### 5.2 时序图

```mermaid
sequenceDiagram
  participant U as 用户
  participant API as ZJW API
  participant C as 采集器
  participant PA as Payload Adapter
  participant P as 解析器
  participant R as 试卷渲染器
  participant B as File Bridge
  participant T as ProcessingTask
  participant M as MinerU 阶段
  participant S as 切题路由
  participant Q as 规则切题器
  participant D as 草稿构建器
  participant DB as PostgreSQL

  U->>API: POST /api/v1/zjw/imports/urls 或 /browser-payload
  API->>DB: 创建 import_batch 和 url_input 记录
  alt URL 导入
    API->>C: 携带 skip list 和父级 input id 执行采集
    C-->>API: 返回详情页、raw HTML 路径和 blocked/failed 报告
    API->>DB: 写入派生 url_input 并 upsert source_papers
    API->>P: 解析 raw HTML
  else 浏览器 payload 导入
    API->>PA: 校验 source_url 并清洗 paper/questions HTML
    PA-->>API: 返回安全 HTML 和来源题结构
    API->>DB: 写入 browser_payload_source_url 和 source_papers
    API->>P: 解析 payload HTML
  end
  P->>DB: 写入 source_questions
  P->>R: 渲染整卷 PDF 和题目预览
  R->>DB: 写入 paper_render
  R->>B: 桥接试卷 PDF
  B->>DB: 创建一个 File 和一个 ProcessingTask
  B->>T: 派发现有导入任务
  T->>M: 执行一次 MinerU 阶段
  M->>DB: 写入 OcrBlock、ParsedPage 和任务阶段
  T->>S: 选择切题策略
  S->>Q: 对 ZJW 纯试卷执行规则切题
  Q->>DB: 写入 split_run 和每题 link 切题证据
  Q->>D: 输出 split_run 和待构建草稿的 link
  D->>DB: 创建 QuestionDraft，并回写 link.draft_id / metadata_snapshot
  T->>DB: 执行分类并更新状态
  API-->>U: 返回批次/任务 ID 和状态
```

### 5.2.1 URL 来源模型

URL 导入有两个层级：输入 URL 和来源试卷 URL。

- 输入 URL 是用户或系统本次提交/发现的证据，保存到 `zjw_import_url_inputs`。它可能是详情页、列表页、搜索结果页，也可能是 browser payload 的 `source_url`。
- 来源试卷 URL 是最终归一化详情页 URL，保存到 `zjw_source_papers.url`。它不得保存列表页、搜索关键词、账号页或 Cookie/验证码链接。
- 每次用户提交 URL 表单或 browser payload 都创建一个 `source_type=zjw` 的 `import_batches` 记录；来源试卷可以复用，但本次批次和本次 URL 输入证据不能被合并掉。
- 列表页/搜索结果页只负责发现详情页。collector 只返回报告和本地文件路径；后端 URL 输入服务把发现的每个详情页写入 `zjw_import_url_inputs`，`parent_input_id` 指向用户提交的列表页输入。
- browser payload 入口不依赖 collector 下载页面，但 `source_url` 仍必须通过同一域名、scheme 和详情页模式校验，并作为 `input_kind=browser_payload_source_url` 的输入证据保存。
- 重复详情页跳过时，不创建重复 `zjw_source_papers`，但仍保留本次 `zjw_import_url_inputs`，让批次报告解释本次提交的处理结果。

输入类型：

| 类型 | 创建方 | 页面类型 | 父级 |
|---|---|---|---|
| `manual_detail_url` | URL 导入表单单个或多行详情页 URL | `detail` | 无 |
| `manual_list_url` | URL 导入表单列表页/搜索结果页 URL | `list` | 无 |
| `collector_detail_url` | collector 从列表页发现的详情页 URL | `detail` | `manual_list_url` |
| `browser_payload_source_url` | 浏览器 payload 请求中的 `source_url` | `detail` | 无 |

### 5.2.2 重复导入与 refresh 语义

一个详情页 URL 在 `zjw_source_papers` 中永远只有一行（受 `(tenant_id, source_site, url)` 唯一约束）。默认与 refresh 两种路径的处理如下：

- **默认（`refresh=false`）**：命中既有 `zjw_source_papers` 时跳过，不重新下载、渲染、MinerU 或切题；本次 `zjw_import_url_inputs` 仍落库并置为 `skipped`，批次报告解释「本次提交为什么没有新增试卷」。
- **显式刷新（`refresh=true`）**：只能由 `POST /api/v1/zjw/imports/urls` 或 `POST /api/v1/zjw/imports/browser-payload` 发起；`/retry` 接口不接受 refresh 语义。刷新时 `zjw_source_papers` **单行原地滚动更新**——status 从 `draft_created`/`published` 等回退到 `downloaded`，重新走 parse → render → mineru → split，并刷新 `raw_html_hash`、`parser_version`、`last_downloaded_at`。paper 主键、`url`、首次创建批次不变；本次触发 refresh 的 `zjw_import_url_inputs.id` 和 `import_batch_id` 必须写入新来源题版本、render 和 split run，不能只依赖会滚动更新的 paper 字段追溯历史。
- **历史版本通过子表多版本保留，不覆盖**：
  - `zjw_source_questions`：refresh 时不覆盖旧来源题行。系统为新解析结果追加新版本来源题，旧来源题 `is_current=false`，新来源题使用递增 `source_version`，并保存创建该版本的 `origin_input_id`、`import_batch_id`。旧草稿/正式题的 `zjw_question_draft_links.source_question_id` 继续指向生成当时的来源题版本。
  - `zjw_paper_renders`：旧 render 置为 `superseded`，新 render 追加一行；render 行保存对应的 `source_version`、`origin_input_id`、`import_batch_id`。同一 `source_version` 内相同 `render_hash` 幂等复用；跨 refresh 产生新 `source_version` 时，即使 `render_hash` 未变，也必须保留本次版本对应的 render 证据行。后续 `File`、`ProcessingTask` 和 MinerU 结果可按 `pdf_hash/content_hash` 复用，但不能用旧 render 行替代新版本追溯。
  - `zjw_split_runs`：旧 split run 置为 `superseded`，新 run 追加一行，并保存对应的 `source_version`、`origin_input_id`、`import_batch_id`。
  - `zjw_question_draft_links`：旧 active/unpublished link 可置为 `superseded`；已发布 link 保持 `published`，继续保存旧 `question_id` 追溯关系。`(tenant_id, source_question_id) WHERE status='active'` 部分唯一约束保证任一来源题同时只有一条 active link。
- **既有草稿/正式题不被 refresh 自动删除**：已发布 `questions` 与人工编辑中的 `question_drafts` 保留，refresh 生成的新草稿走正常审核；是否替换由人工在审核阶段决定。
- **正式题来源允许保留多版本历史**：如果人工审核时选择用 refresh 后的新草稿替换或更新同一道正式题，旧来源版本 link 和新来源版本 link 都可以指向同一个 `question_id`。系统不得用 `(tenant_id, question_id)` 的全局唯一约束强制只保留一条来源 link；当前主要来源应通过发布流程的当前指针、发布时间或显式状态判定，历史 `published` link 继续用于追溯。
- refresh 不跨租户、不改 paper 的 `import_batch_id`（首次创建批次），但本次 refresh 的 `zjw_import_url_inputs` 归属发起 refresh 的当前批次，便于追溯「哪次批次触发了重刷」。
- 浏览器 payload 遵守同一语义：`refresh=false` 命中既有详情页时只保留本次 `browser_payload_source_url` 输入证据并标记 `skipped`；`refresh=true` 时以本次 payload 的 `questions` 数组创建新的 `source_version`。
- 如果 refresh 在 parse 前失败，仍必须在本次 `zjw_import_url_inputs.report_json` 中保存已获取或已提交的 `source_version`、`raw_html_path` / payload 快照路径和失败原因，避免“没有来源题版本行就无法回放失败输入”的追溯空洞。

### 5.3 API 设计

API 层只负责认证、参数校验、创建批次、返回查询入口和触发编排，不在路由函数内直接实现采集、渲染、MinerU、切题和分类业务。URL/payload 导入的长流程由 ZJW import orchestrator 承接；生产路径对合法请求返回 `202` 并可通过批次详情轮询。创建批次后的采集、解析、渲染、MinerU、切题、草稿构建等阶段失败，应优先落到批次、URL 输入、来源试卷或任务状态中，而不是把已经创建的批次改成请求级同步失败。测试可以通过依赖注入使用 fake collector、fake renderer 和 mock MinerU，但这些替身只用于自动化验证。

#### 5.3.1 端点

| 方法 | 路径 | 说明 | 交付 |
|---|---|---|---|
| `POST` | `/api/v1/zjw/imports/urls` | 提交单个/批量列表页或详情页 URL 并创建批次 | 必交付 |
| `POST` | `/api/v1/zjw/imports/browser-payload` | 浏览器侧结构化 payload 导入并进入同一主流程 | 必交付 |
| `GET` | `/api/v1/zjw/imports/{batch_id}` | 查询 ZJW 批次、来源试卷、来源题和阶段状态 | 必交付 |
| `GET` | `/api/v1/zjw/papers/{paper_id}` | 查询来源试卷、整卷 render、split run、任务状态 | 必交付 |
| `POST` | `/api/v1/zjw/papers/{paper_id}/retry` | 试卷级重试 collect/render/mineru/split | 必交付 |
| `GET` | `/api/v1/zjw/questions/{source_question_id}` | 查询单题预览、来源元数据、关联 draft/question | 必交付 |
| `POST` | `/api/v1/zjw/questions/{source_question_id}/retry` | 题目级重试 split_match/draft/classify | 必交付 |
| `GET` | `/api/v1/zjw/assets/questions/{source_question_id}/preview.png` | 受控读取单题 PNG | 必交付 |
| `POST` | `/api/v1/question-drafts/{draft_id}/publish-to-question` | 用草稿更新既有正式题，并回写 ZJW 来源历史 | 必交付 |
| `GET` | `/api/v1/questions/{question_id}/zjw-source-history` 或等价详情扩展 | 从正式题反查 ZJW 多版本来源历史 | 必交付 |

#### 5.3.2 `POST /api/v1/zjw/imports/urls`

该接口是组卷网 URL 导入的显式入口。URL 来自用户在前端 URL 导入表单中的输入：可以是单个详情页 URL，也可以是多行批量粘贴的列表页/搜索结果页/详情页 URL。接口不接受搜索关键词，不读取用户浏览器地址栏，也不从 Cookie、历史记录或账号态中推断 URL。每次合法请求创建一个 `source_type=zjw` 的导入批次；重复来源试卷只复用 `zjw_source_papers`，不复用或吞掉本次批次证据。

请求：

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

输入限制：

- `urls` 清洗空行后必须为 1 到 20 条；每条 URL 独立落库并返回处理状态。
- `limit_per_page` 范围为 1 到 50；真实站点人工 E2E 默认不超过 3 张试卷，自动化测试通过 fake collector 覆盖更大组合。
- `delay_ms` 真实采集不得低于 5000；fixture/fake collector 测试可通过依赖注入绕过等待，不改变产品默认。
- `document_type=pure_paper` 时 `split_strategy` 只能是 `rule`；讲义路径才允许 `llm/hybrid`。

允许的 `input_mode` 值：

| 值 | 含义 |
|---|---|
| `manual_single` | 前端单 URL 输入框提交 |
| `manual_batch` | 前端多行文本/批量粘贴提交 |

后端对每条 URL 的分类：

| 分类 | 规则 | 结果 |
|---|---|---|
| `detail` | 支持的域名 + `/123p1.html` 这类详情页模式 | 写入输入记录，下载详情页，创建/复用 `zjw_source_papers` |
| `list` | 支持的域名但不是详情页，且路径属于支持的试卷列表/搜索页 | 写入输入记录，collector 在 `limit_per_page` 限制内发现详情页 URL |
| `unsupported` | 第三方域名、纯关键词、账号/验证码/付费/登录限定 URL、不支持路径 | 写入 `rejected` 输入记录，不进入 collector/MinerU |

批量 URL 请求采用逐条处理语义：只要请求结构合法，某一行 URL 不支持不会让整个接口返回 4xx；该行写入 `zjw_import_url_inputs.status='rejected'` 并在 `202` 响应和批次详情中展示错误码。只有 `urls` 为空、`limit_per_page`/`delay_ms` 越界、`document_type` 与 `split_strategy` 组合非法等请求级错误才直接返回 4xx。这样可以保证“用户本次提交过什么、为什么没处理”始终可追溯。

`202` 响应：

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
    "mode": "once_per_paper",
    "planned_calls_known": false,
    "planned_calls": null,
    "reused_calls": null,
    "actual_calls": 0
  },
  "polling_url": "/api/v1/zjw/imports/{batch_id}"
}
```

`mineru_call_budget` 说明：

- `mode` 固定为 `once_per_paper`，表示每张来源试卷最多一次 MinerU，绝不按题调用。
- 提交时试卷尚未采集/去重完成，`planned_calls_known=false` 且 `planned_calls=null`、`reused_calls=null`；采集和去重后由 `GET /api/v1/zjw/imports/{batch_id}` 回填。
- `planned_calls` 等于本批次预计需要新触发 MinerU 的试卷数；`actual_calls` 是本批次已经新触发的 MinerU 调用数；`reused_calls` 是本批次因相同 PDF/File/ProcessingTask 或已有 MinerU 产物而复用的试卷数。
- `actual_calls` 必须以 MinerU `submit_file()` 成功返回 `batch_id` 并写入当前任务阶段标记为证据；缺 token、文件路径错误、预提交校验失败或其他提交前失败不得计入本批次实际新增付费调用。
- 统计口径必须以本次 `zjw_paper_renders.import_batch_id` 为边界：当前 render 复用旧批次的 `File`、`ProcessingTask` 或已完成 MinerU 产物时，只增加 `reused_calls`，不得因为旧任务的 MinerU 阶段已启动或已成功而把它计入本批次 `actual_calls`。

请求级错误：

| 状态码 | 错误码 | 场景 |
|---|---|---|
| 400 | `VALIDATION_ERROR` | URL 为空、delay 太低、limit 超范围 |
| 422 | `UNSUPPORTED_SPLIT_STRATEGY` | 组卷网 pure paper 请求 LLM-only 策略 |
| 429 | `RATE_LIMITED` | 同租户已有运行中的 ZJW 采集任务 |
| 500 | `INTERNAL_ERROR` | 批次创建、权限上下文或任务派发入口出现不可恢复服务端异常 |

单条 URL 的 `UNSUPPORTED_SOURCE_URL`、`UNSUPPORTED_INPUT_URL_TYPE` 写入该行 URL 输入记录的 `error_code`，随 `202` 批次响应和批次详情返回。collector、parser、renderer、MinerU 或 split 阶段发生的 `ZJW_COLLECT_FAILED`、`ZJW_PARSE_FAILED`、`ZJW_RENDER_FAILED`、`ZJW_MINERU_FAILED`、`ZJW_SPLIT_FAILED` 等错误也应优先写入批次内状态；只有在批次尚未创建或任务无法入队时才返回请求级 5xx。

#### 5.3.3 `POST /api/v1/zjw/imports/browser-payload`

浏览器 payload 是完整交付入口，不是只预留 schema。它用于用户在浏览器已打开组卷网页面时，把页面结构化数据提交给本地后端。URL 来源来自 payload 顶层 `source_url`，题目级 `source_url` 可继承顶层值或覆盖为同站详情页 URL。后端仍必须执行 URL 校验、`zjw_import_url_inputs` 证据落库、来源表落库、整卷渲染、每卷一次 MinerU、规则切题、草稿审核和发布链路。

请求：

```json
{
  "source_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
  "title": "试卷标题",
  "subject": "math",
  "stage": "高中",
  "grade": "高一",
  "document_type": "pure_paper",
  "split_strategy": "rule",
  "refresh": false,
  "paper_html": "<section class=\"paper-header\">...</section>",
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

`202` 响应与 URL 导入保持一致：

```json
{
  "batch_id": "uuid",
  "input_id": "uuid",
  "paper_id": "uuid",
  "status": "running",
  "question_count": 20,
  "mineru_call_budget": {
    "mode": "once_per_paper",
    "planned_calls_known": true,
    "planned_calls": 1,
    "reused_calls": 0,
    "actual_calls": 0
  },
  "polling_url": "/api/v1/zjw/imports/{batch_id}"
}
```

校验：

- `source_url` 仍必须通过支持的来源 URL 规则。
- `source_url` 按 `input_kind=browser_payload_source_url` 持久化。
- `refresh=false` 命中既有来源试卷时，输入记录标记 `skipped`，响应仍返回本次 `batch_id/input_id/paper_id` 和 `mineru_call_budget.planned_calls=0`、`reused_calls=0`；不清洗并重建题目、不渲染、不调用 MinerU、不切题。
- `refresh=true` 命中既有来源试卷时，以本次 payload 创建新的来源版本；若 PDF/MinerU 结果因 hash 相同被复用，`reused_calls` 增加，`actual_calls` 不增加。
- 顶层 `source_url` 和题目级 `source_url` 都必须解析为受支持的详情页 URL。题目级覆盖只接受同一来源站点。
- `paper_html` 和题目 HTML 都按不可信输入处理，渲染前必须清洗。
- 浏览器 payload 不得携带 Cookie、账号标识或会话密钥。
- payload 题目数量不得超过 200，`paper_html` 和单题 HTML 大小必须有后端上限；超过上限返回 `VALIDATION_ERROR`，避免把浏览器入口变成任意大 HTML 上传通道。

结构化语义：

- `questions` 数组是来源题生成的权威列表，parser 持久化来源题时以该数组为准。
- `paper_html` 只承载试卷标题、说明、容器、样式或非题目材料；如果浏览器侧传入的 `paper_html` 已包含题目 DOM，`payload_adapter` 必须在归一化 HTML 中剥离或去重这些题块，避免 parser 同时从 `paper_html` 和 `questions` 解析出重复来源题。
- payload 集成测试必须覆盖“`paper_html` 含重复题块 + `questions` 数组”场景，断言最终来源题数量等于 `questions.length`。

#### 5.3.4 `GET /api/v1/zjw/imports/{batch_id}`

响应：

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
    "planned_mineru_call_count": 1,
    "actual_mineru_call_count": 1,
    "reused_mineru_result_count": 0,
    "draft_created_count": 18,
    "split_warning_count": 2,
    "failed_count": 0,
    "skipped_count": 0
  },
  "mineru_call_budget": {
    "mode": "once_per_paper",
    "planned_calls_known": true,
    "planned_calls": 1,
    "reused_calls": 0,
    "actual_calls": 1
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

#### 5.3.5 `GET /api/v1/zjw/papers/{paper_id}`

该接口面向导入中心和试卷详情页，展示一张来源试卷的 URL 输入、历史 render、历史 split run 和当前来源题列表。它可以使用当前/最新 render 作为试卷级摘要，但审核页打开单题来源时仍必须使用 `source_question_id`，不得从试卷详情的最新 render 反推当前草稿来源。

响应：

```json
{
  "paper": {
    "paper_id": "uuid",
    "title": "试卷标题",
    "url": "https://zujuan.xkw.com/...",
    "status": "draft_created",
    "document_type": "pure_paper",
    "split_strategy": "rule",
    "source_version": 2,
    "question_count": 20,
    "draft_count": 20,
    "file_id": "uuid",
    "task_id": "uuid",
    "render_id": "uuid",
    "split_run_id": "uuid"
  },
  "url_inputs": [
    {
      "input_id": "uuid",
      "parent_input_id": null,
      "input_kind": "manual_detail_url",
      "page_type": "detail",
      "submitted_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
      "normalized_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
      "status": "linked",
      "source_paper_id": "uuid",
      "error_code": null
    }
  ],
  "renders": [
    {
      "render_id": "uuid",
      "source_version": 2,
      "file_id": "uuid",
      "task_id": "uuid",
      "pdf_hash": "sha256",
      "status": "rendered"
    }
  ],
  "split_runs": [
    {
      "split_run_id": "uuid",
      "source_version": 2,
      "render_id": "uuid",
      "document_type": "pure_paper",
      "split_strategy": "rule",
      "question_count_expected": 20,
      "question_count_matched": 20,
      "low_confidence_count": 0,
      "status": "succeeded"
    }
  ],
  "questions": [
    {
      "source_question_id": "uuid",
      "source_version": 2,
      "is_current": true,
      "source_order": 1,
      "question_no": "1",
      "question_type_norm": "choice",
      "difficulty_hint": "基础",
      "status": "draft_created",
      "draft_id": "uuid",
      "question_id": null
    }
  ]
}
```

#### 5.3.6 `GET /api/v1/zjw/questions/{source_question_id}`

响应：

```json
{
  "source_question_id": "uuid",
  "paper": {
    "paper_id": "uuid",
    "title": "试卷标题",
    "url": "https://zujuan.xkw.com/...",
    "file_id": "uuid",
    "split_run_id": "uuid",
    "render_id": "uuid"
  },
  "metadata": {
    "source_version": 1,
    "is_current": true,
    "question_no": "1",
    "question_type_source": "单选题",
    "question_type_norm": "choice",
    "difficulty_coefficient": 0.85,
    "difficulty_hint": "基础",
    "knowledge_points": ["函数概念与定义域"],
    "quality_flags": [],
    "status": "draft_created",
    "error_code": null,
    "error_message": null
  },
  "preview": {
    "preview_png_url": "/api/v1/zjw/assets/questions/{source_question_id}/preview.png",
    "preview_html_available": true
  },
  "task": {
    "file_id": "uuid",
    "processing_task_id": "uuid",
    "task_status": "completed",
    "paper_status": "draft_created"
  },
  "split": {
    "split_run_id": "uuid",
    "status": "succeeded",
    "low_confidence_count": 0,
    "question_count_expected": 20,
    "question_count_matched": 20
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

#### 5.3.7 重试 API

试卷重试：

```http
POST /api/v1/zjw/papers/{paper_id}/retry
```

```json
{
  "retry_from": "split",
  "document_type": "pure_paper",
  "split_strategy": "rule"
}
```

允许的试卷重试阶段：`collect`、`render`、`mineru`、`split`。

重试与刷新语义：

- `retry` 修复同一来源版本上的失败阶段，默认复用当前 `source_version`、`render_id`、`file_id`、`processing_task_id` 或 MinerU 结果中已经成功的部分。
- `/retry` 请求体不得包含 `refresh=true`，也不得通过 `retry_from=collect` 隐式刷新已成功的来源页面；如果用户要重新获取详情页或重新提交浏览器 payload，必须调用 URL 导入或 browser payload 导入接口并显式传 `refresh=true`。
- 从 `collect` 重试时，如果只是前一次采集失败，成功后仍写当前批次和当前 URL 输入的失败恢复证据；如果用户要求重新获取已成功过的来源页面，必须走显式 refresh，而不是普通 retry。
- retry 允许更新同一 URL 输入或同一 render/split run 的当前状态，但必须把每次尝试追加到 `report_json.retry_attempts` 或等价审计字段中，保留原始失败时间、错误码和重试操作者，避免“成功重试”抹掉失败证据。
- 题目级 `split_match/draft/classify` 重试不得触发 `collect/render/mineru`，也不得创建新的 `source_version`。

题目重试：

```http
POST /api/v1/zjw/questions/{source_question_id}/retry
```

```json
{
  "retry_from": "draft"
}
```

允许的题目重试阶段：`split_match`、`draft`、`classify`。题目重试不得自动触发 MinerU。

#### 5.3.8 更新已有正式题与来源历史

ZJW 审核发布有两条人工确认路径：

- 新建正式题：沿用 `POST /api/v1/question-drafts/{draft_id}/publish`，创建新的 `questions` 行，并把该草稿对应的 `zjw_question_draft_links` 置为 `published`、回写 `question_id`。
- 更新已有正式题：使用 `POST /api/v1/question-drafts/{draft_id}/publish-to-question`，用当前草稿覆盖一个已存在的正式题内容，同时保留正式题历史来源。

更新已有正式题请求：

```json
{
  "question_id": "uuid",
  "version": 7,
  "mode": "normal"
}
```

处理约束：

- `question_id` 必须属于同租户，且目标正式题未删除。
- `version` 必须等于正式题当前版本；冲突时返回 `VERSION_CONFLICT`，前端提示用户重新加载目标正式题后再确认。
- 发布校验强度沿用普通发布的 `strict/normal/quick`，但重复题检查必须排除目标正式题自身，避免“用新草稿更新同一道题”被自身重复阻断。
- 更新成功后，正式题 `version += 1`，`source_draft_id` 指向本次草稿，内容、答案、解析、元数据按草稿覆盖。
- 写入 `QuestionLineage(action=edited)`，`changes.source` 标记为 `publish_to_existing_question`，用于正式题编辑审计。
- 本草稿对应的 `zjw_question_draft_links` 置为 `published` 并回写同一个 `question_id`；关联的 `zjw_source_questions.current_question_id/status` 同步更新。
- 已经发布的旧 ZJW link 保持 `published`，不得被删除、覆盖或置为 `superseded`。同一 `question_id` 可以对应多个历史来源版本 link。

更新成功响应与普通单草稿发布一致：

```json
{
  "question_id": "uuid",
  "draft_id": "uuid",
  "quality_status": "published",
  "warnings": []
}
```

正式题来源历史查询必须以 `question_id` 为入口，可以实现为独立接口 `/api/v1/questions/{question_id}/zjw-source-history`，也可以作为正式题详情响应的按需扩展字段。响应至少包含：

- `question_id` 和正式题当前 `version`。
- 每条历史 link 的 `source_question_id`、`source_version`、`source_order`、`draft_id`、`split_run_id`、`render_id`、`file_id`、`processing_task_id`、`status`、`published_at/created_at`。
- 来源试卷标题、详情页 URL、题号、题型、难度提示和主要质量告警。
- 当前主要来源判定字段，例如“是否为 `questions.source_draft_id` 对应 link”或显式 `is_current_source`。不得用“最新创建的 link”替代明确判定。

### 5.4 数据模型

#### 5.4.1 复用现有表

| 现有表 | 复用方式 | 不新增 |
|---|---|---|
| `import_batches` | ZJW 导入的用户可见批次；新增 `source_type` 列区分来源 | 不新增 `zjw_batches` |
| `files` | 每张试卷 PDF 一个文件记录 | 不新增每题 `File` |
| `processing_tasks` | 每张试卷一个主任务，跟踪 MinerU/split/classify | 不新增平行任务状态机 |
| `OcrBlock` / `ParsedPage` | 整卷 MinerU 结构化产物和审核来源定位 | 不新增 `zjw_mineru_results` |
| `question_drafts` | 审核前题目内容，多草稿共享同一 `file_id` | 不新增来源元数据大字段 |
| `question_metadata_suggestions` | 来源标签和 LLM 分类建议 | 不把外部知识点直接写死为正式元数据 |
| `questions` | 审核发布后的正式题库 | 来源题不得绕过审核直接发布 |
| `question_lineage` | 草稿新建正式题、草稿更新已有正式题和后续人工编辑的审计链 | 不用覆盖式更新替代版本审计 |

`import_batches.source_type` 说明：

- 新增 `source_type VARCHAR(32) NOT NULL DEFAULT 'file_upload'`，取值 `file_upload/zjw`。
- 前端导入中心据此判断一个批次是否为 ZJW 来源，从而展示 URL 输入行、MinerU 预算和来源试卷等专属信息，无需每次反查 `zjw_source_papers` 是否存在。
- 既有批次迁移时默认回填 `file_upload`，不影响普通 PDF/DOCX 导入。
- 这是本任务唯一确定需要改动的既有表；后续若选择用 `ProcessingTask.stages` 以外的升列方式保存 ZJW render/task 上下文，可追加 `zjw_paper_renders.processing_task_id` 等 ZJW 专属补充字段，不改变普通导入表结构。

#### 5.4.2 ERD

```mermaid
erDiagram
  IMPORT_BATCHES ||--o{ FILES : 包含
  IMPORT_BATCHES ||--o{ ZJW_IMPORT_URL_INPUTS : 记录
  IMPORT_BATCHES ||--o{ ZJW_SOURCE_PAPERS : 首次创建
  ZJW_IMPORT_URL_INPUTS ||--o{ ZJW_IMPORT_URL_INPUTS : 发现
  ZJW_SOURCE_PAPERS ||--o{ ZJW_IMPORT_URL_INPUTS : 被输入关联
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SOURCE_QUESTIONS : 包含
  ZJW_SOURCE_PAPERS ||--o{ ZJW_PAPER_RENDERS : 渲染
  ZJW_SOURCE_PAPERS ||--o{ ZJW_SPLIT_RUNS : 切题运行
  ZJW_SPLIT_RUNS ||--o{ ZJW_QUESTION_DRAFT_LINKS : 创建
  ZJW_SOURCE_QUESTIONS ||--o{ ZJW_QUESTION_DRAFT_LINKS : 关联
  FILES ||--o{ PROCESSING_TASKS : 运行
  FILES ||--o{ QUESTION_DRAFTS : 产出
  PROCESSING_TASKS ||--o{ ZJW_PAPER_RENDERS : 承接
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
    uuid processing_task_id FK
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

#### 5.4.3 `zjw_import_url_inputs`

一行表示一条 URL 入口证据。该表记录以追加为主，用于审计和批次报告；允许重复 URL，因为重复提交也需要解释本次批次发生了什么。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离 |
| `user_id` | `UUID` | 是 | 提交者或 payload 所属用户 |
| `import_batch_id` | `UUID` | 是 | FK -> `import_batches.id`；该 URL 输入被提交或发现的批次 |
| `parent_input_id` | `UUID` | 否 | FK -> `zjw_import_url_inputs.id`；collector 派生详情页 URL 时填写 |
| `source_paper_id` | `UUID` | 否 | FK -> `zjw_source_papers.id`；链接或复用来源试卷后填写 |
| `source_site` | `VARCHAR(64)` | 是 | 规范化来源站点；主站默认 `zujuan.xkw.com`，接受其他白名单 host 时必须写入实际规范 host |
| `input_kind` | `VARCHAR(32)` | 是 | `manual_detail_url/manual_list_url/collector_detail_url/browser_payload_source_url` |
| `page_type` | `VARCHAR(16)` | 是 | `detail/list/unknown` |
| `input_mode` | `VARCHAR(32)` | 否 | `manual_single/manual_batch/browser_payload/collector` |
| `submitted_url` | `TEXT` | 是 | 用户、payload 或 collector 提交的原始 URL |
| `normalized_url` | `VARCHAR(1024)` | 否 | 校验后去掉 fragment 的 URL |
| `canonical_url` | `VARCHAR(1024)` | 否 | 页面可用时提取的 canonical URL |
| `status` | `VARCHAR(32)` | 是 | `pending/accepted/rejected/discovered/blocked/skipped/linked/failed` |
| `error_code` | `VARCHAR(64)` | 否 | 例如 `UNSUPPORTED_INPUT_URL_TYPE` |
| `error_message` | `TEXT` | 否 | 面向用户批次报告展示的错误说明 |
| `report_json` | `JSONB` | 是 | 默认 `{}`；collector 证据、发现数量、拒绝原因 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束与索引：

| 类型 | 定义 |
|---|---|
| FK | `import_batch_id -> import_batches.id` |
| FK | `parent_input_id -> zjw_import_url_inputs.id` |
| FK | `source_paper_id -> zjw_source_papers.id` |
| 索引 | `(tenant_id, import_batch_id, created_at)` |
| 索引 | `(tenant_id, normalized_url)` |
| 索引 | `(tenant_id, input_kind, status)` |
| 索引 | `(parent_input_id)` |
| 索引 | `(source_paper_id)` |

#### 5.4.4 `zjw_source_papers`

一行表示一个来源试卷详情页。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离 |
| `user_id` | `UUID` | 是 | 创建者 |
| `import_batch_id` | `UUID` | 是 | FK -> `import_batches.id`；该来源试卷首次创建的批次 |
| `origin_input_id` | `UUID` | 是 | FK -> `zjw_import_url_inputs.id`；当前/最近一次直接详情页、collector 详情页或 browser payload 输入，历史版本以子表字段为准 |
| `discovered_from_input_id` | `UUID` | 否 | FK -> `zjw_import_url_inputs.id`；存在父级列表/搜索 URL 时填写 |
| `source_site` | `VARCHAR(64)` | 是 | 规范化来源站点；主站默认 `zujuan.xkw.com`，接受其他白名单 host 时必须写入实际规范 host |
| `url` | `VARCHAR(1024)` | 是 | 去掉 fragment 后的归一化详情页 URL |
| `canonical_url` | `VARCHAR(1024)` | 否 | 页面 canonical URL |
| `title` | `VARCHAR(512)` | 否 | 试卷标题 |
| `subject` | `VARCHAR(64)` | 否 | 例如 `math` |
| `stage` | `VARCHAR(64)` | 否 | 例如 `高中` |
| `grade` | `VARCHAR(64)` | 否 | 例如 `高一` |
| `document_type` | `VARCHAR(32)` | 是 | `pure_paper/handout` |
| `split_strategy` | `VARCHAR(32)` | 是 | `rule/llm/hybrid` |
| `raw_html_path` | `VARCHAR(1024)` | 否 | 缓存的详情页 HTML |
| `raw_html_hash` | `CHAR(64)` | 否 | SHA-256 |
| `parser_version` | `VARCHAR(64)` | 否 | 最近一次解析器版本 |
| `status` | `VARCHAR(32)` | 是 | `pending/downloaded/parsed/rendered/mineru_done/split_done/draft_created/published/blocked/failed` |
| `question_count` | `INTEGER` | 是 | 默认 `0` |
| `draft_count` | `INTEGER` | 是 | 默认 `0` |
| `skipped_question_count` | `INTEGER` | 是 | 默认 `0` |
| `report_json` | `JSONB` | 是 | 默认 `{}` |
| `error_code` | `VARCHAR(64)` | 否 | 机器可读错误码 |
| `error_message` | `TEXT` | 否 | 操作人员可读错误说明 |
| `last_downloaded_at` | `TIMESTAMPTZ` | 否 | 最近一次成功下载时间 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束与索引：

| 类型 | 定义 |
|---|---|
| FK | `import_batch_id -> import_batches.id` |
| FK | `origin_input_id -> zjw_import_url_inputs.id` |
| FK | `discovered_from_input_id -> zjw_import_url_inputs.id` |
| 唯一约束 | `(tenant_id, source_site, url)` |
| 部分唯一约束 | `(tenant_id, source_site, canonical_url) WHERE canonical_url IS NOT NULL` |
| 索引 | `(import_batch_id, updated_at)` |
| 索引 | `(tenant_id, status, updated_at)` |
| 索引 | `(tenant_id, document_type, split_strategy)` |
| 索引 | `(tenant_id, raw_html_hash)` |

#### 5.4.5 `zjw_source_questions`

一行表示一道从 HTML 解析出的来源题。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离 |
| `paper_id` | `UUID` | 是 | FK -> `zjw_source_papers.id` |
| `import_batch_id` | `UUID` | 是 | FK -> `import_batches.id`；创建该来源题版本的批次，refresh 时写当前批次 |
| `origin_input_id` | `UUID` | 是 | FK -> `zjw_import_url_inputs.id`；创建该来源题版本的详情页或 browser payload URL 输入 |
| `source_site` | `VARCHAR(64)` | 是 | 为唯一性约束冗余保存 |
| `source_url` | `VARCHAR(1024)` | 是 | 来源页面快照 URL |
| `external_question_id` | `VARCHAR(128)` | 否 | 页面存在题目 ID 时保存 |
| `source_version` | `INTEGER` | 是 | 来源试卷解析版本，从 1 开始；refresh 递增 |
| `is_current` | `BOOLEAN` | 是 | 是否为该试卷当前解析版本的来源题 |
| `source_order` | `INTEGER` | 是 | 题目在来源页面中的稳定顺序，从 1 开始 |
| `question_no` | `VARCHAR(32)` | 否 | 原始题号 |
| `question_no_norm` | `INTEGER` | 否 | 可解析时保存数字顺序 |
| `display_question_no` | `VARCHAR(64)` | 否 | 展示用题号 |
| `section_title` | `VARCHAR(128)` | 否 | 选择题/填空题/解答题 |
| `question_type_source` | `VARCHAR(64)` | 否 | 来源题型文本 |
| `question_type_norm` | `VARCHAR(32)` | 否 | `choice/fill_blank/subjective/proof/unknown` |
| `difficulty_coefficient` | `NUMERIC(5,4)` | 否 | 来源原始难度系数 |
| `difficulty_hint` | `VARCHAR(16)` | 否 | `基础/中等/拔高` |
| `knowledge_points_json` | `JSONB` | 是 | 默认 `[]` |
| `remark` | `TEXT` | 否 | 细目表备注 |
| `raw_html_path` | `VARCHAR(1024)` | 是 | 来源题 HTML 片段 |
| `answer_html_path` | `VARCHAR(1024)` | 否 | 来源答案 HTML |
| `solution_html_path` | `VARCHAR(1024)` | 否 | 来源解析 HTML |
| `preview_html_path` | `VARCHAR(1024)` | 否 | 本地化后的单题预览 |
| `preview_png_path` | `VARCHAR(1024)` | 否 | 仅用于审核预览 |
| `raw_text` | `TEXT` | 否 | 用于调试和 hash 的归一化文本 |
| `dom_hash` | `CHAR(64)` | 是 | 题目 DOM hash |
| `text_hash` | `CHAR(64)` | 否 | 归一化文本 hash |
| `metadata_json` | `JSONB` | 是 | 默认 `{}` |
| `quality_flags_json` | `JSONB` | 是 | 默认 `[]` |
| `status` | `VARCHAR(32)` | 是 | `parsed/previewed/matched/draft_created/published/failed/skipped` |
| `current_split_run_id` | `UUID` | 否 | FK -> `zjw_split_runs.id` |
| `current_draft_id` | `UUID` | 否 | FK -> `question_drafts.id` |
| `current_question_id` | `UUID` | 否 | FK -> `questions.id` |
| `error_code` | `VARCHAR(64)` | 否 | 当前失败错误码 |
| `error_message` | `TEXT` | 否 | 当前失败说明 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束与索引：

| 类型 | 定义 |
|---|---|
| FK | `paper_id -> zjw_source_papers.id` |
| FK | `import_batch_id -> import_batches.id` |
| FK | `origin_input_id -> zjw_import_url_inputs.id` |
| FK | 可空的当前 split/draft/question 指针 |
| 索引 | `(tenant_id, paper_id, source_version, external_question_id) WHERE external_question_id IS NOT NULL`；用于查询和重复风险识别，不做唯一约束 |
| 唯一约束 | `(tenant_id, paper_id, source_version, source_order)` |
| 部分唯一约束 | `(tenant_id, paper_id, source_order) WHERE is_current = true`；保证当前版本同一题序只有一行 |
| 索引 | `(tenant_id, paper_id, source_version, question_no, dom_hash)`；用于重复风险识别和查询，不做唯一约束 |
| 索引 | `(paper_id, source_version, question_no_norm)` |
| 索引 | `(tenant_id, import_batch_id, source_version)` |
| 索引 | `(tenant_id, origin_input_id)` |
| 索引 | `(tenant_id, paper_id, is_current)` |
| 索引 | `(tenant_id, status, updated_at)` |
| 索引 | `(tenant_id, current_draft_id)` |
| 索引 | `(tenant_id, current_question_id)` |
| 索引 | `(tenant_id, dom_hash, text_hash)` |

#### 5.4.6 `zjw_paper_renders`

一行表示一次整卷渲染尝试或版本。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离 |
| `paper_id` | `UUID` | 是 | FK -> `zjw_source_papers.id` |
| `import_batch_id` | `UUID` | 是 | FK -> `import_batches.id`；触发本次 render 的批次 |
| `origin_input_id` | `UUID` | 是 | FK -> `zjw_import_url_inputs.id`；触发本次 render 的 URL 输入 |
| `source_version` | `INTEGER` | 是 | render 对应的来源题解析版本 |
| `file_id` | `UUID` | 否 | bridge 后指向 `files.id` |
| `processing_task_id` | `UUID` | 否 | bridge 后指向承接该 render 的 `processing_tasks.id`；复用旧任务时也写当前 render 的任务上下文 |
| `render_version` | `VARCHAR(64)` | 是 | 例如 `zjw-paper-render-v1` |
| `normalized_html_path` | `VARCHAR(1024)` | 是 | 资源重写后的整卷 HTML |
| `asset_dir` | `VARCHAR(1024)` | 否 | 本地资源目录 |
| `asset_manifest_json` | `JSONB` | 是 | 默认 `{}` |
| `pdf_path` | `VARCHAR(1024)` | 否 | MinerU 输入 PDF |
| `render_hash` | `CHAR(64)` | 是 | 归一化 HTML + 资源清单 + 渲染器版本；不包含 `source_version`，便于识别 refresh 后内容未变的渲染 |
| `pdf_hash` | `CHAR(64)` | 否 | PDF hash |
| `page_count` | `INTEGER` | 否 | 渲染后 PDF 页数 |
| `viewport_json` | `JSONB` | 是 | Playwright viewport/font 参数 |
| `status` | `VARCHAR(32)` | 是 | `rendered/failed/superseded` |
| `error_code` | `VARCHAR(64)` | 否 | 渲染失败错误码 |
| `error_message` | `TEXT` | 否 | 渲染失败说明 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束与索引：

| 类型 | 定义 |
|---|---|
| FK | `paper_id -> zjw_source_papers.id` |
| FK | `import_batch_id -> import_batches.id` |
| FK | `origin_input_id -> zjw_import_url_inputs.id` |
| FK | `file_id -> files.id`，可空 |
| FK | `processing_task_id -> processing_tasks.id`，可空 |
| 唯一约束 | `(tenant_id, paper_id, source_version, render_hash)` |
| 索引 | `(paper_id, created_at)` |
| 索引 | `(tenant_id, paper_id, source_version)` |
| 索引 | `(tenant_id, paper_id, render_hash)`，用于跨版本查找可复用渲染内容 |
| 索引 | `(tenant_id, import_batch_id)` |
| 索引 | `(tenant_id, origin_input_id)` |
| 索引 | `(tenant_id, status, updated_at)` |
| 索引 | `(tenant_id, pdf_hash)` |
| 索引 | `(tenant_id, file_id)` |
| 索引 | `(tenant_id, processing_task_id)` |

#### 5.4.7 `zjw_split_runs`

一行表示一张试卷的一次切题尝试。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离 |
| `paper_id` | `UUID` | 是 | FK -> `zjw_source_papers.id` |
| `import_batch_id` | `UUID` | 是 | FK -> `import_batches.id`；触发本次切题运行的批次 |
| `origin_input_id` | `UUID` | 是 | FK -> `zjw_import_url_inputs.id`；触发本次切题运行的 URL 输入 |
| `source_version` | `INTEGER` | 是 | split run 对应的来源题解析版本 |
| `render_id` | `UUID` | 是 | FK -> `zjw_paper_renders.id` |
| `file_id` | `UUID` | 是 | FK -> `files.id` |
| `processing_task_id` | `UUID` | 否 | FK -> `processing_tasks.id` |
| `document_type` | `VARCHAR(32)` | 是 | `pure_paper/handout` |
| `split_strategy` | `VARCHAR(32)` | 是 | `rule/llm/hybrid` |
| `rule_version` | `VARCHAR(64)` | 是 | 例如 `zjw-paper-rules-v1` |
| `mineru_markdown_hash` | `CHAR(64)` | 否 | `full.md` hash |
| `question_count_expected` | `INTEGER` | 是 | 来自来源题数量 |
| `question_count_matched` | `INTEGER` | 是 | 成功匹配的切题项数量 |
| `low_confidence_count` | `INTEGER` | 是 | 默认 `0` |
| `split_report_json` | `JSONB` | 是 | 全局规则报告 |
| `status` | `VARCHAR(32)` | 是 | `running/succeeded/partial/failed/superseded` |
| `error_code` | `VARCHAR(64)` | 否 | 失败错误码 |
| `error_message` | `TEXT` | 否 | 失败说明 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束与索引：

| 类型 | 定义 |
|---|---|
| FK | paper/render/file/task 指针 |
| FK | `import_batch_id -> import_batches.id` |
| FK | `origin_input_id -> zjw_import_url_inputs.id` |
| 索引 | `(tenant_id, paper_id, created_at)` |
| 索引 | `(tenant_id, paper_id, source_version)` |
| 索引 | `(tenant_id, import_batch_id)` |
| 索引 | `(tenant_id, origin_input_id)` |
| 索引 | `(tenant_id, file_id)` |
| 索引 | `(tenant_id, processing_task_id)` |
| 索引 | `(tenant_id, status, updated_at)` |
| 索引 | `(tenant_id, document_type, split_strategy)` |

#### 5.4.8 `zjw_question_draft_links`

来源题到切题证据、草稿和正式题的桥接记录。

该表在切题阶段先写入 split evidence，此时 `draft_id` 可以为空；草稿构建阶段只回写 `draft_id`、`markdown_hash`、`metadata_snapshot` 和错误状态，不应重复创建同一 `source_question_id` 的 active link。

`question_id` 是发布追溯指针，不是全局去重键。refresh 后人工选择用新草稿替换或更新同一道正式题时，多个历史 link 可以指向同一个 `question_id`，以保留不同 `source_version/render/split_run` 的来源证据。若未来需要限制“当前主要来源”只能有一条，应新增明确的 current/primary 字段或使用正式题自身版本关系，不应对所有非空 `question_id` 建唯一约束。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离 |
| `source_question_id` | `UUID` | 是 | FK -> `zjw_source_questions.id` |
| `split_run_id` | `UUID` | 是 | FK -> `zjw_split_runs.id` |
| `file_id` | `UUID` | 是 | FK -> `files.id` |
| `processing_task_id` | `UUID` | 否 | FK -> `processing_tasks.id` |
| `draft_id` | `UUID` | 否 | FK -> `question_drafts.id` |
| `question_id` | `UUID` | 否 | FK -> `questions.id` |
| `markdown_hash` | `CHAR(64)` | 否 | 归一化题目 Markdown hash |
| `markdown_span_json` | `JSONB` | 是 | `{start,end}` 字符偏移或块顺序范围 |
| `page_range_json` | `JSONB` | 是 | 用于来源展示的页码 |
| `block_ids_json` | `JSONB` | 是 | OCR block ID |
| `split_evidence_json` | `JSONB` | 是 | 规则证据和告警 |
| `split_confidence` | `NUMERIC(5,4)` | 否 | 规则置信度 |
| `metadata_snapshot` | `JSONB` | 是 | 草稿创建时的来源元数据快照 |
| `status` | `VARCHAR(32)` | 是 | `active/superseded/published/failed` |
| `error_code` | `VARCHAR(64)` | 否 | 失败错误码 |
| `error_message` | `TEXT` | 否 | 失败说明 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束与索引：

| 类型 | 定义 |
|---|---|
| FK | source/split/file/task/draft/question 指针 |
| 部分唯一约束 | `(tenant_id, source_question_id) WHERE status = 'active'` |
| 部分唯一约束 | `(tenant_id, draft_id) WHERE draft_id IS NOT NULL` |
| 索引 | `(tenant_id, question_id)`；允许同一正式题对应多个历史来源版本 link |
| 索引 | `(tenant_id, file_id)` |
| 索引 | `(tenant_id, processing_task_id)` |
| 索引 | `(tenant_id, split_run_id)` |
| 索引 | `(tenant_id, status, updated_at)` |
| 索引 | `(tenant_id, markdown_hash)` |

### 5.5 状态模型

`zjw_import_url_inputs.status` 描述 URL 入口处理状态。`zjw_source_papers.status` 描述试卷级流水线状态。`zjw_source_questions.status` 描述题目级切题、草稿和发布状态。这些状态都不替代 `files.parse_status` 或 `processing_tasks.stages`。

URL 输入状态：

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> accepted: 支持的详情页/列表页 URL
  pending --> rejected: 不支持的 URL 或纯关键词输入
  accepted --> discovered: 列表页完成发现并写入子详情页输入
  accepted --> linked: 详情页或 browser payload source_url 已关联来源试卷
  accepted --> skipped: 详情页复用重复来源试卷且未 refresh
  accepted --> blocked: 登录/验证码/付费/访问限制
  accepted --> failed: accepted 后采集或校验失败
  pending --> linked: collector_detail_url 子输入已关联来源试卷
  pending --> skipped: collector_detail_url 子输入命中重复来源试卷
  pending --> blocked: collector_detail_url 访问受限
  pending --> failed: collector_detail_url 采集失败
  linked --> [*]
  discovered --> [*]
  rejected --> [*]
  skipped --> [*]
  blocked --> [*]
  failed --> [*]
```

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> downloaded: 下载或 payload 保存成功
  pending --> blocked: 登录/验证码/付费/访问限制
  pending --> failed: 下载失败且非 blocked
  downloaded --> parsed: 解析成功
  parsed --> rendered: 整卷 PDF 渲染成功
  rendered --> mineru_done: MinerU 单次调用成功
  mineru_done --> split_done: 规则/LLM 切题成功
  split_done --> draft_created: 草稿已关联
  draft_created --> published: 选中草稿已全部发布
  downloaded --> blocked: 登录/验证码/付费/访问限制
  parsed --> failed: 解析或渲染输入非法
  rendered --> failed: MinerU 失败
  mineru_done --> failed: 切题失败
  failed --> parsed: 从 parse 重试
  failed --> rendered: 从 render 重试
  failed --> mineru_done: 从 mineru 重试
  failed --> split_done: 从 split 重试
  blocked --> [*]
  published --> [*]
```

题目状态：

题目状态描述单个来源题版本的处理结果。refresh 时旧版本来源题不覆盖、不删除，只将 `is_current=false`；新解析结果创建新的来源题版本并从 `parsed` 开始流转。

局部失败语义：

- 单题预览、切题匹配、草稿构建或分类失败优先落到题目级状态和 link 错误字段；只要同一试卷还有可审核草稿，`zjw_source_papers.status` 可以继续推进到 `draft_created`，并通过 `skipped_question_count`、`report_json` 和 `zjw_split_runs.status='partial'` 暴露局部失败。
- 只有全部来源题都无法切题或无法生成草稿时，试卷级状态才进入 `failed`。
- 分类和审核状态仍以 `question_drafts` / `question_metadata_suggestions` / `questions` 为准，`zjw_source_questions.status` 只保存来源题在 ZJW 链路中的当前处理结果。

```mermaid
stateDiagram-v2
  [*] --> parsed
  parsed --> previewed: 预览已生成
  previewed --> matched: 切题规则匹配到 Markdown 范围
  matched --> draft_created: 草稿已关联
  draft_created --> published: 审核发布
  matched --> failed: 草稿构建失败
  parsed --> failed: 无切题匹配
  failed --> matched: 重试 split_match
  failed --> draft_created: 重试 draft
  published --> [*]
```

### 5.6 存储布局

```text
storage/zjw/
  tenants/{tenant_id}/
    batches/{import_batch_id}/
      export-report.json
    papers/{paper_id}/
      versions/{source_version}/
        raw.html
        questions/{source_question_id}/
          raw.html
          answer.html
          solution.html
          preview.html
          preview.png
      renders/{render_id}/
        normalized-paper.html
        assets/
        paper.pdf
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

规则：

- raw HTML、归一化整卷 HTML、整卷 PDF、题目预览和 MinerU 原始产物默认不覆盖。
- 详情页 raw HTML 和单题预览按 `source_version` 分目录；整卷 render 按 `render_id` 分目录；切题证据按 `split_run_id` 分目录。不得把 refresh 产物写回固定的 `raw.html`、`preview.png` 或 `paper.pdf` 覆盖旧文件。
- `zjw_source_papers.raw_html_path` 只指向当前版本 raw HTML；历史 raw HTML 通过 `zjw_source_questions.source_version`、`raw_html_path`、`zjw_paper_renders.source_version` 和版本化存储路径回放。
- 单题预览只作为审核产物，默认不得提交给 MinerU。
- 审核 PNG 只能通过受控 API 暴露。
- 删除未发布导入时沿用现有 `files` 清理规则，但 raw report 默认保留，除非用户明确清理整个批次。

## 6. 策略与机制

### 6.1 安全与合规

- 不保存第三方账号凭证、Cookie 或浏览器会话。
- 不绕过登录、验证码、付费或访问限制。
- collector 运行前必须校验 URL scheme 和 hostname。
- 使用跳过列表和较低默认频率。真实站点 E2E 必须人工触发，且 `delay_ms >= 5000`。
- 所有存储资源 API 必须校验路径包含关系和文件扩展名。
- 浏览器 payload 端点必须只接受已认证的本地应用用户，并且仍然校验来源 URL。
- 浏览器 payload 端点还必须执行同站 Origin/CSRF 校验或使用不会被第三方网页自动携带的显式认证令牌，避免外站网页借用户登录态向本地后端提交任意 HTML。

#### 6.1.1 不可信 HTML 清洗

来源详情页 HTML 和浏览器 payload 的 `paper_html` / 题目 HTML 都是不可信输入，解析和渲染前必须清洗。清洗遵循以下原则：

- **标签白名单**：只保留展示题目所需的结构标签（如 `p/div/span/table/tr/td/th/ul/ol/li/img/sub/sup/br/strong/em/b/i/u` 及数学公式所需的 MathML `math/mrow/mi/mn/mo/msup/msub/mfrac/msqrt` 等）。白名单外标签整体剥离，不保留其内容中的脚本语义。
- **属性白名单**：只保留 `src/alt/class/style/colspan/rowspan` 等必要属性，且 `style` 过滤掉可触发外部请求或脚本的属性值。彻底移除所有 `on*` 事件属性、`javascript:`/`data:`(非图片) 协议、`<script>`/`<iframe>`/`<object>`/`<embed>`/`<link>`/`<meta>`。
- **图片来源约束**：`<img src>` 必须是组卷网/学科网同站 URL，或已通过 `asset_localizer` 代理下载到 `storage/zjw/.../assets/` 的本地相对路径。不允许直接渲染任意外部 URL。
- **禁止内网地址**：图片和任何资源 URL 在下载前必须校验 host，拒绝 `localhost`、`127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`::1` 等内网/回环地址及非 `http(s)` 协议，防止 SSRF。
- **公式保护**：清洗策略必须保留 MathML 和公式相关标签/属性，避免为了安全把数学内容清洗坏。清洗规则版本化，随 fixture 回归测试。

清洗器本身只负责剥离危险结构、校验资源 URL 并输出待本地化资源清单；真正下载和改写远程图片由 `asset_localizer` 在整卷渲染阶段完成。`asset_localizer` 对同站远程资源执行有限重试；若资源仍不可用，整卷渲染写入本地 SVG 占位图、在 asset manifest 中记录 `asset_localize_failed:<url>` warning，并继续生成 PDF。只有资源 URL 安全校验失败、路径越界、写入越界或 PDF 不可读时，才阻断整卷渲染。

### 6.2 错误处理

ZJW API 继续使用现有 `BusinessError` 响应格式。通用输入错误复用现有 `VALIDATION_ERROR`、`RATE_LIMITED` 等错误码；下表中的 ZJW 专用错误码必须在 `backend/app/utils/errors.py` 的 `ErrorCode` 和 HTTP 映射中显式登记，不能在 service 层抛裸字符串。

URL 批量导入中的单行非法 URL 优先写入 `zjw_import_url_inputs.status='rejected'` 并随 `202` 批次结果返回；只有请求结构非法、策略组合非法、并发限流或浏览器 payload 顶层输入无法形成合法批次时，才使用 HTTP 4xx/5xx 终止整个请求。

错误分类：

| 错误码 | 含义 | 重试 |
|---|---|---|
| `UNSUPPORTED_INPUT_URL_TYPE` | 纯关键词、账号页、验证码页、付费页或不支持的列表路径 | 否 |
| `UNSUPPORTED_SOURCE_URL` | URL 域名或形态不支持 | 否 |
| `UNSUPPORTED_SPLIT_STRATEGY` | 文档类型和切题策略组合不支持 | 否 |
| `VERSION_CONFLICT` | 更新已有正式题时目标题版本已变化 | 重新加载目标题后人工确认 |
| `ZJW_BLOCKED` | 登录/验证码/付费/访问受限 | 仅人工处理 |
| `ZJW_COLLECT_FAILED` | collector 失败 | 可从 collect 重试 |
| `ZJW_PARSE_FAILED` | 没有可用题目 DOM | 可从 parse 重试 |
| `ZJW_ASSET_FAILED` | 关键资源本地化失败 | 可从 render 重试 |
| `ZJW_RENDER_FAILED` | 试卷 PDF 渲染失败 | 可从 render 重试 |
| `ZJW_MINERU_FAILED` | 试卷级 MinerU 任务失败 | 可从 mineru 重试 |
| `ZJW_CONTEXT_AMBIGUOUS` | 同一 `file_id/task_id` 下无法唯一确定当前 ZJW render/source_version | 修复上下文后可从 split 重试 |
| `ZJW_SPLIT_FAILED` | 切题运行失败 | 可从 split 重试 |
| `ZJW_SPLIT_LOW_CONFIDENCE` | 题目匹配置信度低 | 人工审核或题目重试 |
| `ZJW_DRAFT_FAILED` | 草稿构建失败 | 可从 draft 重试 |
| `ZJW_DUPLICATE` | 与既有来源或已发布内容重复 | 由用户决定 |

单题切题或草稿失败不得导致整个批次失败，除非所有题目都失败。

### 6.3 日志与监控

日志在可用时必须带上 `tenant_id`、`batch_id`、`paper_id`、`source_question_id`、`render_id`、`split_run_id`、`file_id`、`task_id`。

必需计数：

- URL 数量、详情页数量、跳过数量、blocked 数量。
- 解析器题目数量和 warning 数量。
- 试卷渲染成功/失败数量。
- MinerU 调用数量和成功/失败数量。
- 规则切题 matched/low-confidence/unmatched 数量。
- 草稿创建数量。
- 重复候选数量。
- 来源抽屉和预览失败如果阻断审核，必须作为后端可见质量信号；可选使用行为遥测可单独增加。

### 6.4 性能与成本

- 产品流程使用每卷一次 MinerU。计划 MinerU 调用次数等于本批次预计需要新触发 MinerU 的试卷数，以 URL/HTML/PDF 去重和历史产物复用判断后的结果为准；它不等于题目数，也不等于新增 render 记录数。
- 单题 MinerU 不属于默认流程。它只能作为未来显式人工触发的诊断工具。
- 昂贵的渲染或 MinerU 前，先使用 URL/canonical/hash 做重复检查。
- 批次预算必须把本批次新增调用和历史结果复用分开统计：`actual_calls` 只表示本批次新触发的 MinerU 调用，跨批次复用已有成功任务或产物时写入 `reused_calls`。
- 本批次实际新增 MinerU 调用以当前 `ProcessingTask.stages["mineru"].mineru_batch_id` 或等价外部调用标记为准；仅有 `running/failed` 阶段状态不能证明已经发生外部调用。
- 判定本批次新增调用时优先看当前 render 是否创建了新的 `File/ProcessingTask` 并在本批次启动 MinerU；如果当前 render 只是绑定了旧批次已完成的 `file_id/task_id`，则无论旧任务状态如何，都只能计入 `reused_calls`。
- 规则切题基于既有 Markdown 和来源元数据在进程内执行。
- 审核页优先加载当前草稿；来源预览和证据按需加载。

### 6.5 回滚

迁移回滚顺序：

1. 停止 ZJW worker 和 collector 调度。
2. 如有必要，将进行中的 `zjw_source_papers` 标记为 `failed` 并记录回滚错误。
3. 回滚 API/前端功能开关或路由注册。
4. 先删除 FK/索引，再按依赖反序删除新表：
   - `zjw_question_draft_links`
   - `zjw_split_runs`
   - `zjw_paper_renders`
   - `zjw_source_questions`
   - `zjw_source_papers`
   - `zjw_import_url_inputs`

除非用户明确要求清理，否则回滚不得改动既有 `files`、`processing_tasks`、`question_drafts` 或 `questions` 行。

## 7. 详细设计

### 7.1 URL 规则

职责：

- 通过移除 fragment 归一化 URL。
- 只允许 `http`/`https`。
- 只允许支持的 host：沿用 `math-tutor` 已验证白名单 `(^|\.)((zujuan\.)?xkw\.com|zujuan\.com)$`，包括 `zujuan.xkw.com`、`xkw.com` 子域和 `zujuan.com`；新增 host 必须先补 fixture 和单元测试。
- URL 输入服务必须把白名单 host 规范化为 `source_site`；不能所有白名单域名都默认为 `zujuan.xkw.com`，否则会破坏 URL 去重和来源追溯。
- 使用 math-tutor 已验证的等价模式 `/\d+p\d+\.html` 识别详情页 URL。
- 对非详情页 URL，只有路径属于公开试卷列表/搜索结果路由时，才分类为列表/搜索/结果页；第一版只批准包含 `/shijuan/` 的公开试卷列表路径和其合法查询参数。
- 这里的“搜索结果页”不是关键词搜索入口，而是 `/shijuan/` 公开试卷列表在筛选条件下形成的结果页；纯关键词、站内全局搜索页、账号态结果页仍按不支持输入拒绝。
- collector 派发前拒绝纯关键词、账号页、验证码页、付费页、登录限定页和任意第三方 URL。
- 页面可用时构造 canonical URL。

验证：

- 单元测试覆盖合法/非法 host。
- 单元测试覆盖列表页 URL 与详情页 URL。
- 单元测试覆盖不支持的输入 URL 类型。
- 单元测试覆盖 fragment 移除。

### 7.2 URL 输入服务

职责：

- 对 URL 表单提交的每条 URL 创建 `zjw_import_url_inputs`。
- 保留原始 `submitted_url`，同时保存校验后的 `normalized_url`。
- 对列表/搜索/结果页发现的详情页创建子级 `collector_detail_url` 记录，`parent_input_id` 指向原始列表输入。
- 在解析/渲染开始前，为浏览器 payload 请求创建 `browser_payload_source_url` 记录。
- 详情页复用或创建来源试卷后，将输入记录关联到 `zjw_source_papers`。
- 批次报告中必须展示 rejected/blocked/skipped 记录。

实现说明：

- 该服务负责 URL 来源追溯状态流转；collector 和 parser 接收 input id，但不决定审计语义。
- `zjw_import_url_inputs` 不对重复提交去重；去重发生在 `zjw_source_papers`。

验证：

- 测试覆盖手动详情页 URL、手动列表页 URL、批量粘贴 URL、浏览器 payload `source_url`、collector 派生详情页 URL、重复 URL 和不支持 URL。

### 7.3 Collector 采集器

职责：

- 从 `zjw_source_papers` 构建 skip 文件。
- 使用 `--url`、`--limit`、`--delay-ms`、`--skip-file`、`--report` 运行 Playwright collector。
- 保存 `export-report.json`。
- 向后端服务返回发现的详情页 URL、下载的 raw HTML 路径和 blocked/failed 证据。

实现说明：

- Node 脚本不直接写数据库。
- 后端服务先写入 `collector_detail_url` 输入记录，再创建或复用 `zjw_source_papers`。
- Collector 子进程超时时间基于 URL 数量、limit 和 delay 计算。
- `blocked` 检测使用显式报告状态，或已知登录/验证码/付费标记。

### 7.4 Parser 解析器

职责：

- 解析试卷标题和元数据。
- 通过 selector profile 查找题目容器。
- 提取题目 raw HTML、答案 HTML、解析 HTML。
- 按题号提取细目表元数据。
- 合并内联元数据和细目表元数据。
- 计算 `dom_hash` 和 `text_hash`。
- 保存解析器版本和 warning。
- 为本次解析分配 `source_version`，新来源题写 `is_current=true`；refresh 前将同一试卷旧来源题置为 `is_current=false`，不覆盖旧行。
- 新来源题必须写入创建该版本的 `origin_input_id` 和 `import_batch_id`；旧版本来源题不得因为 paper 滚动更新而丢失原始批次和输入追溯。
- 除非用户或检测规则覆盖，否则 ZJW 默认设置为 `document_type=pure_paper`。

质量规则：

- 答案/解析缺失记为 warning。
- DOM 有效但题号缺失时记为 warning。
- 同一 `source_version` 内来源题身份以 `source_order` 为准。`dom_hash`、`text_hash`、`question_no` 只用于重复风险识别；即使题号为空或多个题块 DOM 完全相同，也不得通过数据库唯一约束阻断保存。payload 或 parser 发现疑似重复题块时写入 `quality_flags_json`，必要时由审核页提示人工确认。
- 没有可用题目 DOM 是硬失败。
- 难度系数原样保存，另行转换。

难度映射：

| 来源系数 | `difficulty_hint` |
|---|---|
| `>= 0.80` | `基础` |
| `>= 0.55` 且 `< 0.80` | `中等` |
| `< 0.55` | `拔高` |
| `NULL` | `NULL` |

### 7.5 整卷渲染与单题预览

整卷渲染职责：

- 本地化整卷图片和样式。
- 渲染 `paper.pdf`。
- 计算 `render_hash` 和 `pdf_hash`。
- 持久化 `zjw_paper_renders`。
- render 行必须写入对应的 `source_version`、`origin_input_id`、`import_batch_id`，并把输出写到 `renders/{render_id}/`，不得覆盖旧 render。
- render 幂等只在同一 `source_version` 内按 `render_hash` 折叠；refresh 产生新 `source_version` 时必须追加 render 证据行。跨版本的 PDF/File/Task 复用只能发生在桥接层或 MinerU 层，不能合并 render 追溯行。
- 将试卷 PDF 桥接为一个 `File`。

单题预览职责：

- 为审核渲染或裁剪每题 `preview.html` / `preview.png`。
- 预览生成失败默认是 warning，除非它表明核心内容缺失。
- 预览写到 `versions/{source_version}/questions/{source_question_id}/`，refresh 后旧预览仍可由旧来源题 ID 回放。
- 预览产物默认绝不提交给 MinerU。

默认整卷渲染参数：

```json
{
  "viewport": {"width": 960, "height": 1400},
  "device_scale_factor": 2,
  "font_family": "Microsoft YaHei, Noto Sans CJK SC, sans-serif",
  "background": "white"
}
```

### 7.6 文件桥接 File Bridge

职责：

- 为试卷 PDF 创建或复用 `File`。
- 设置 `file_type=pdf`、`content_hash=pdf_hash`，`import_batch_id` 来自 `zjw_paper_renders.import_batch_id`；`render_hash` 保留在 `zjw_paper_renders` 中用于渲染幂等。
- 设置 `source_name`、`subject`、`stage`、`grade`、`license_type=reference` 等来源元数据字段。
- 使用现有 `TaskType.parse_file` 和阶段模板创建一个 `ProcessingTask`。
- 将 `zjw_paper_renders.file_id` 和 `processing_task_id` 写回当前 render，并保证后续 split/orchestrator 能以 `render_id/source_version/file_id/task_id` 解析当前 ZJW 上下文。
- 携带 ZJW 上下文派发现有导入流水线；如果复用既有成功 File/Task/MinerU 产物，orchestrator 必须直接为当前 render/source_version 执行 ZJW split + draft，不得因为 task 属于旧批次就丢失本次 refresh 追溯。

幂等性：

- 如果相同 hash 的渲染结果已经有成功的 file/task，不创建重复 file/task。
- 即使复用既有 file/task，也必须把本次 render 与该 task 建立显式绑定；不能只依赖同一 `file_id` 下创建时间最新的 render。
- 如果上次切题失败但 MinerU 已成功，从 ZJW split 重试，不重新调用 MinerU。

### 7.7 MinerU 集成

职责：

- 复用现有 `run_mineru_stage`。
- 正常持久化 `OcrBlock` 和 `ParsedPage`。
- 正常更新现有任务阶段状态。
- 在试卷级统计并暴露 MinerU 调用次数。

ZJW 特有行为：

- MinerU 成功后，将切题阶段路由到 `split_strategy_router`。
- ZJW `pure_paper` 执行 `paper_rule_splitter`。
- ZJW 纯试卷路径不调用通用 LLM splitter。
- 现有 `ProcessingTask` 进入 split 阶段时，必须先通过显式 render/task 绑定解析当前 ZJW 上下文，例如 `zjw_paper_renders.processing_task_id`、任务阶段元数据中的 `render_id/source_version`，或已存在的 `zjw_split_runs.processing_task_id`。命中 ZJW 上下文后直接执行 ZJW split + draft builder，并跳过通用 `split_stage` 的 LLM 切题逻辑。
- 只有同一 `tenant_id/file_id/task_id` 下恰好存在一个可处理的 ZJW render 时，才允许把 `file_id` 作为兼容兜底；存在多个候选 render/source_version 时必须返回 `ZJW_CONTEXT_AMBIGUOUS`，不得按创建时间或 `source_version` 静默选择“最新”记录。
- ZJW split 分流必须发生在通用 `clear_file_drafts` 之前。refresh 或跨版本 PDF 复用可能让多个来源版本共享同一个 `file_id`；如果先按文件清空草稿，会破坏旧草稿和旧来源证据不可覆盖的要求。
- 普通 PDF/DOCX 导入未命中 ZJW 上下文时，继续走现有通用 split/classify 流程。

### 7.8 切题策略路由

输入：

- 请求的 `document_type`。
- 请求的 `split_strategy`。
- 解析器元数据：题目数量、题号连续性、题型分区标题、来源题密度。
- MinerU Markdown 统计：标题密度、长讲解段落比例、题号密度。

路由：

| 条件 | 路由 |
|---|---|
| `document_type=pure_paper` 且 `split_strategy=rule` | `paper_rule_splitter` |
| `document_type=handout` | 规则预分段后进入 `handout_llm_splitter` |
| ZJW 默认且无覆盖 | `paper_rule_splitter` |
| 纯试卷检测置信度低 | 规则切题 + warning；用户可按讲义重跑，不静默切换到 LLM |

自动检测边界：

- 只有用户明确选择 `document_type=handout`，或检测器基于讲解段落占比、例题/变式/练习混排、题号连续性缺失等信号给出高置信讲义判断时，才允许进入讲义 LLM 路径。
- “纯试卷置信度低”不是“讲义置信度高”。该情况继续执行规则切题并记录 warning，避免因为模糊判断产生额外 LLM 成本。
- 路由结果必须记录 `route_reason`、检测信号摘要和人工覆盖信息，便于审核页和重试入口解释为什么使用当前策略。

与现有导入流水线的衔接：

- ZJW 分流入口必须封装成可被 Celery 同步任务调用的服务边界，例如 `zjw_pipeline_bridge.py` 或同等模块；该边界负责读取当前 render/source_version/source_questions/full.md/OCR blocks，调用路由器，持久化 split run/link，再调用草稿构建器。
- `zjw_pipeline_bridge.py` 的输入契约必须包含或能唯一解析 `render_id` 与 `source_version`。如果调用方只传 `file_id/task_id`，bridge 需要先查显式任务绑定；查不到或查出多个候选时返回 `ZJW_CONTEXT_AMBIGUOUS`，而不是选择同一文件下最新 render。
- 该边界不得把 API 层的请求对象直接传入 Celery split stage；API 只负责创建批次和启动编排。
- 该边界完成后，分类只能针对当前 `split_run_id` 下 active link 关联的 `draft_id` 执行。不能简单按 `file_id` 读取全部草稿，因为 refresh 或 PDF hash 复用可能让不同来源版本共享同一个 `file_id`。

### 7.9 纯试卷规则切题器

规则层：

1. 来源题顺序：使用 `zjw_source_questions.question_no_norm`。
2. 题型分区边界：识别选择题、填空题、解答题并映射预期范围。
3. Markdown 锚点：定位 `1.`、`1．`、`（1）`、`【题号】1` 及其变体。
4. 块顺序：将 Markdown 锚点映射到 `OcrBlock.reading_order` 和页码。
5. 答案/解析关联：优先使用来源答案/解析 HTML，必要时回退到 Markdown 答案区。
6. 质量评分：结合锚点置信度、顺序一致性、长度合理性、下一题边界、来源元数据完整度。

每题输出：

- `source_question_id`
- `stem_markdown`
- `answer_text`
- `solution_text`
- `markdown_span_json`
- `page_range_json`
- `block_ids_json`
- `split_confidence`
- `split_evidence_json`
- 告警码

失败策略：

- 单个未匹配题成为题目级失败。
- 大量未匹配题可使切题运行进入 `partial` 或 `failed`。
- 低置信题仍可审核，但在审核队列中更靠前。
- split run 必须写入对应的 `source_version`、`origin_input_id`、`import_batch_id`；切题证据写到 `split-runs/{split_run_id}/`，refresh 不覆盖旧 split report。
- 题目级 `split_match` 重试应复用既有整卷 MinerU 结果；如果需要重新生成该题 link，旧 active link 先置为 `superseded`，新 link 写入新的匹配证据，不触发试卷级 MinerU。

### 7.10 讲义 LLM 切题器

职责：

- 使用规则对长讲义材料做预分段。
- 在可避免时，只将候选片段发送给 LLM，而不是发送整篇文档。
- 保持与 `paper_rule_splitter` 一致的输出契约，以便复用草稿构建器。

策略：

- 不用于 ZJW 默认导入。
- 需要显式文档类型或检测置信度。

### 7.11 草稿构建器

职责：

- 从切题结果构建多个 `QuestionDraft` 行。
- 读取切题阶段已创建的 active `zjw_question_draft_links`，并在草稿创建后回写 link；不得绕过 link 直接创建孤立草稿。
- 答案/解析优先来自来源 HTML 转换后的文本/Markdown。
- 从 `OcrBlock` / `ParsedPage` 绑定来源页和块。
- 计算题干/内容 hash。
- 更新 `zjw_question_draft_links`。

字段映射：

| `QuestionDraft` 字段 | 来源 |
|---|---|
| `file_id` | 试卷渲染文件 |
| `raw_markdown` | 切题得到的题目 Markdown |
| `stem_text` | 规则切出的题干 |
| `options_json` | Markdown 选项解析器 |
| `answer_text` | 优先来源答案 HTML，回退到 Markdown |
| `solution_text` | 优先来源解析 HTML，回退到 Markdown |
| `question_type` | 优先 `question_type_norm`，回退到规则判断 |
| `source_pages/source_bbox/source_block_ids` | 切题证据 + OCR 绑定 |
| `confidence` | 切题置信度 + 来源元数据完整度 |

草稿正文边界：

- `stem_text`、`answer_text`、`solution_text` 只保存题目内容，不拼接来源难度系数、细目表或审核证据。
- `raw_markdown` 可保存规则切出的题目 Markdown；如果为了复用现有 source-label 分类路径而追加来源标签，只能追加后端生成的安全标签，如 `【知识点】函数概念与定义域`、`【难度】基础`，不得追加 `【难度系数】0.85` 或原始系数。
- 原始 `difficulty_coefficient` 只进入来源表、link 的 `metadata_snapshot` 和审核来源抽屉，不进入分类 prompt 的可见题干。

### 7.12 分类来源标签提供器

职责：

- 按 `draft_id` 查询 link。
- 加载来源题元数据。
- 将来源知识点转换为候选主题提示。
- 向分类提示词和特征提供难度提示，而不是原始数值系数。
- 输出分类专用的安全来源标签上下文，供现有分类服务优先尝试 source-label 规则分类。

规则：

- 不得把 `【难度系数】0.85` 注入可见题干或原始 prompt 中，也不得把它当作本地难度。
- 可注入或传递的难度只能是 `difficulty_hint` 转换后的 `【难度】基础/中等/拔高`。
- 若来源知识点无法匹配本地启用 topic，只能作为低置信候选或审核提示，不得直接写死为正式元数据。

### 7.13 前端审核体验

前端改动：

- 在导入中心或来源导入视图增加 ZJW URL 导入入口，包含单 URL 输入框和多行批量粘贴区域。
- 浏览器 payload 导入使用单独操作，但在批次详情中展示同一套来源 URL 追溯信息。
- 批次页展示 URL 输入行、rejected/blocked/skipped 原因、父级列表 URL -> 派生详情页 URL 映射、试卷级状态以及计划/实际 MinerU 调用数。
- 审核页进入来源抽屉时必须从当前 `QuestionDraft` 稳定解析来源题：优先使用草稿详情中的 `binding_detail.source_question_id` 或等价字段；如果草稿详情无法保证该字段，新增按 `draft_id` 查询 ZJW 来源详情的薄接口。前端不得按 `file_id`、当前最新 render 或队列索引推断来源版本。
- ZJW 草稿必须提供“更新已有题”动作，用于 refresh 后的新草稿替换同一道正式题。前端可以先允许输入正式题 ID；后续可从重复候选、旧来源历史或搜索弹窗选择正式题。调用更新接口前必须读取目标正式题详情拿到当前 `version`，接口返回版本冲突时提示用户重新确认，不得静默重试覆盖。
- 正式题详情页或来源历史入口必须展示 ZJW 多版本来源历史，至少能看到旧来源版本和 refresh 后新来源版本同时指向同一个 `question_id`。该视图应按需展开，不把所有 raw HTML、preview 和 split evidence 一次性铺在正式题详情页。
- 审核页改为聚焦工作区：
  - 左侧：紧凑草稿队列，带筛选和低置信 badge。
  - 中间：当前题题干/答案/解析编辑区。
  - 右侧：仅放紧凑检查项和操作。
  - 来源抽屉/标签页：preview PNG、来源元数据、切题证据、raw HTML、任务历史。
- 大图预览通过弹窗或 lightbox 打开。
- 来源元数据默认折叠，只将高风险 warning 作为 badge 暴露。
- 重试操作按上下文出现：
  - 试卷级重试来自导入批次/试卷详情。
  - 题目级重试来自来源抽屉或草稿操作菜单。

设计约束：

- 默认不要一次性展示 PNG、Markdown、元数据、切题证据和 raw HTML。
- 不重建全部审核流程；扩展现有草稿编辑/发布流程。
- 既有非 ZJW 草稿审核必须保持可用。

## 8. 附录

### 8.1 需求追踪矩阵

| 需求 | 设计组件 | 验证方式 |
|---|---|---|
| REQ-001 | URL 规则、URL 输入服务、ZJW API | URL 校验、输入来源追溯、批次/列表页/浏览器来源测试 |
| REQ-002 | 复用 `import_batches` | 集成测试断言 batch/paper/file 关系 |
| REQ-003 | Collector、来源试卷唯一约束、来源题版本字段 | 重复导入测试、refresh 不覆盖旧来源题证据测试 |
| REQ-004 | Parser、来源题 | HTML fixture 解析测试 |
| REQ-005 | 难度映射、来源标签提供器 | 映射单元测试、分类上下文测试 |
| REQ-006 | 整卷渲染器、File Bridge、MinerU 预算 | 一张试卷 -> 一个 file/task/mineru mock 测试；新增调用和复用结果分开统计 |
| REQ-007 | 切题策略路由、ZJW pipeline bridge | pure_paper 与 handout 路由测试；真实 split stage 命中 ZJW 时不调用通用 LLM splitter |
| REQ-008 | 纯试卷规则切题器、ZJW pipeline bridge | fixture 规则切题测试，确认不调用 LLM；刷新复用 `file_id` 时不清空旧版本草稿 |
| REQ-009 | 讲义 LLM 切题器、ZJW pipeline bridge | 讲义 fixture 路由到 LLM mock；真实 split stage 命中 handout 上下文时走讲义路径而不是纯试卷规则或通用 LLM splitter |
| REQ-010 | 草稿构建器 | 一个 file 生成多个草稿测试 |
| REQ-011 | 草稿关联、`publish-to-question`、正式题来源历史 API | 发布回写测试、refresh 后更新已有正式题测试、按 `question_id` 反查多版本来源历史测试 |
| REQ-012 | 审核 UX/API 预览、更新已有题交互 | 组件/API 契约测试、版本冲突提示测试、来源历史按需展开测试 |
| REQ-013 | 重试 API、ZJW pipeline bridge | 试卷/题目重试测试；`/retry` 不创建新来源版本且不接受 refresh |
| REQ-014 | Collector 策略 | blocked fixture 测试 |
| REQ-015 | 浏览器 payload API、URL 输入服务、parser 入口 | 浏览器 payload `source_url` 来源追溯集成测试 |
| REQ-016 | 测试策略 | CI 不访问网络 |

### 8.2 迁移摘要

新迁移应包含：

1. 创建 `zjw_import_url_inputs`。
2. 创建 `zjw_source_papers`。
3. 创建 `zjw_source_questions`，包含 `source_version`、`is_current`、`origin_input_id`、`import_batch_id`，并使用当前版本题序唯一约束保证 refresh 不覆盖旧来源题证据。不要为 `external_question_id` 或 `(question_no, dom_hash)` 建唯一约束；这些字段只能作为普通索引或重复风险查询条件，避免误拒同卷合法重复题。
4. 创建 `zjw_paper_renders`，包含 `source_version`、`origin_input_id`、`import_batch_id`，保证 render 可追溯到生成它的来源版本和批次；如早期迁移已存在 `(tenant_id, paper_id, render_hash)` 唯一约束，补充迁移必须改为 `(tenant_id, paper_id, source_version, render_hash)`，避免 refresh 后 hash 相同却丢失新批次追溯。
5. 如基础迁移尚未包含 render/task 显式绑定，补充迁移为 `zjw_paper_renders` 增加可空 `processing_task_id` 及 `(tenant_id, processing_task_id)` 索引；File Bridge 在创建或复用任务后写回该字段，用于 split 阶段唯一解析当前 render/source_version。
6. 创建 `zjw_split_runs`，包含 `source_version`、`origin_input_id`、`import_batch_id`，保证切题运行可追溯到生成它的来源版本和批次。
7. 创建 `zjw_question_draft_links`。
8. 添加索引和部分唯一约束。
9. 为 `import_batches` 增加 `source_type VARCHAR(32) NOT NULL DEFAULT 'file_upload'` 列，并对既有行回填 `file_upload`；downgrade 时删除该列。
10. 添加 SQLAlchemy model，并从 `backend/app/models/__init__.py` 导出。

如果早期迁移已经为 `zjw_question_draft_links.question_id` 创建了 `(tenant_id, question_id) WHERE question_id IS NOT NULL` 唯一索引，必须追加迁移将其改为普通索引。该字段需要支持同一正式题关联多个历史来源版本 link，不能用唯一约束破坏 refresh 后的发布追溯。

如果早期迁移已经为 `zjw_source_questions` 创建了 `(tenant_id, paper_id, source_version, external_question_id)` 或 `(tenant_id, paper_id, source_version, COALESCE(question_no, ''), dom_hash)` 唯一索引，必须追加迁移将其改为普通索引或删除后复用现有查询索引。来源题去重由 parser/payload adapter 在服务层显式产出 warning 或跳过报告，数据库只保证 `source_version + source_order` 唯一。

除 `import_batches.source_type` 外不修改既有表结构；`source_type` 带默认值且回填既有行，不影响现有普通导入。除非实现时发现既有 `files`/`processing_tasks` 缺少必要索引。

### 8.3 执行阶段门禁

本任务已完成规划评审并进入 `in_progress`。以下条件作为继续执行和后续范围变更的门禁：

- PRD、设计文档和实施计划已评审。
- 已接受“每卷一次 MinerU”的成本边界。
- 已接受纯试卷规则切题覆盖范围。
- 讲义 LLM 路径已明确为单独路由，而不是 ZJW 默认路径。
- 已接受审核 UX 方向：默认紧凑视图，来源详情按需打开。
- 浏览器 payload 已纳入真实交付路径，而不是只保留 schema。
- fixture、fake collector 和 mock MinerU 仅作为自动化测试策略，而不是产品能力替代。
- 实现不得从与本任务无关的脏工作树开始。
