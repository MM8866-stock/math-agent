---
generated_by: Codex
generated_at: 2026-07-05T00:00:00+08:00
task_type: planning
related_files:
  - backend/app/models/file.py
  - backend/app/models/import_batch.py
  - backend/app/models/question_draft.py
  - backend/app/models/processing_task.py
  - backend/app/tasks/import_pipeline/mineru_stage.py
  - backend/app/tasks/import_pipeline/split_stage.py
  - backend/app/pipeline/mineru_client.py
  - backend/app/services/classification/difficulty.py
  - docs/design/通用题目结构化引擎设计.md
reference_projects:
  - /mnt/c/Users/Meng/Documents/CodexProject/math-tutor/XKW_SMART_PAPER_TECHNICAL_DESIGN.md
  - /mnt/c/Users/Meng/Documents/CodexProject/math-tutor/backend/services/xkw_adapter.py
  - /mnt/c/Users/Meng/Documents/CodexProject/math-tutor/backend/services/zjw_service.py
  - /mnt/c/Users/Meng/Documents/CodexProject/math-tutor/scripts/xkw_batch_download.js
tags:
  - zjw
  - xkw
  - mineru
  - question-ingestion
  - render
  - math-tutor-reference
version: 2.1
status: draft
---

# 组卷网 HTML 单题渲染 MinerU 结构化方案

- 日期：2026-07-05
- 状态：规划中
- 优先级：P0
- 目标系统：`math-agent`
- 参考项目：`math-tutor`
- 相关设计：[通用题目结构化引擎设计](../design/通用题目结构化引擎设计.md)

## 1. 重写结论

本方案采用 `math-tutor` 已验证过的“题源采集先暂存、审核后再入库”思路，但不直接照搬它的轻量 SQLite 实现。`math-agent` 已有 PostgreSQL、`ImportBatch`、`File`、三阶段导入任务、`QuestionDraft`、分类建议和审核发布链路，因此组卷网能力应作为现有导入系统的一个上游题源适配器，而不是另起一套完整题库。

最终链路分成两层：

```text
组卷网来源层
  URL/浏览器 payload -> 试卷 HTML -> 单题 DOM/元数据 -> 单题 PDF/PNG

math-agent 导入层
  单题 PDF -> File/ProcessingTask -> MinerU -> 单题 QuestionDraft -> 分类/审核/发布
```

关键决策：

- HTML 只作为边界、元数据和渲染依据；正式检索内容以 MinerU Markdown 为准。
- 每道题独立渲染、独立 MinerU、独立重试，避免整卷切题误差。
- 外部来源元数据不硬塞进 `QuestionDraft`，第一版放在专用 `zjw_*` 来源表，并通过 `file_id/draft_id/question_id` 关联。
- 复用现有 `import_batches/files/processing_tasks` 做导入中心、轮询、暂停、重试和审核入口。
- 沿用 `math-tutor` 的合规边界：不保存账号、密码、Cookie，不处理验证码、付费资源或访问限制绕过。

## 2. 参考 math-tutor 的可复用经验

`math-tutor` 中已落地的组卷网/学科网导入能力提供了本方案的实现基线。

| math-tutor 经验 | 在 math-agent 中的迁移方式 |
|---|---|
| `scripts/xkw_batch_download.js` 只负责列表页收集、详情页下载、报告生成 | 新增 `scripts/zjw_collect.js` 或复用脚本思路；脚本不直接写数据库 |
| `zjw_batches / zjw_detail_pages / zjw_questions / zjw_papers` 独立保存题源状态 | 改成 PostgreSQL 下的 `zjw_source_papers / zjw_source_questions / zjw_question_renders / zjw_question_draft_links` |
| `xkw_adapter.py` 用 BeautifulSoup + selector profile 解析题干、答案、解析、细目表 | 新增 `backend/app/services/zjw/parser.py`，记录 `parser_version`，保留 raw HTML fixture |
| `collect_detail_urls_from_html` 使用 `/\d+p\d+\.html` 识别详情页 | 作为默认详情页识别规则，允许 profile 扩展 |
| `known-detail-urls.json` 跳过已下载详情页 | 从 `zjw_source_papers` 生成跳过列表，重复导入返回 `skipped` |
| `map_difficulty_coefficient`: 系数越高越容易 | `math-agent` 必须单独保存来源系数，不能把 `0.85` 当成本地高难度分 |
| 测试用本地 HTML 和 fake downloader，不访问真实站点 | 本项目测试同样只用 fixture；真实站点测试只做人工触发的小样本验证 |

需要特别注意难度方向：组卷网/学科网页面里的 `difficulty_coefficient=0.85` 通常表示“较容易”，而 `math-agent` 现有 `extract_source_label_features()` 对原文 `【难度系数】0.85` 的数字解释会偏向“难”。因此第一版不要把原始系数作为 `【难度系数】0.85` 注入草稿正文；应在来源表保存原值，并转换成内部提示 `基础/中等/拔高` 或通过专用 source-label provider 传给分类服务。

## 3. 背景

组卷网详情页能稳定提供试卷标题、题目 DOM 边界、题号、题型、难度系数、详细知识点、答案和解析。这些信息正好补足普通 PDF/MinerU 流程最容易出错的部分：题目边界、答案归属、解析归属和题源元数据。

但直接抽取 HTML 文本不可作为最终题面：

- 数学公式常以图片、MathJax 渲染节点或混合 HTML 形式存在，纯文本会丢关键条件。
- 题图、坐标、几何标注和表格如果不渲染，会缺少检索和审核证据。
- 组卷网 HTML 的 CSS/脚本结构会变化，直接把网页 HTML 入库会增加长期维护成本。
- 现有 `math-agent` 的审核、发布和搜索依赖 `QuestionDraft` 和正式 `questions`，不应绕过。

因此方案把 HTML 用作“定位和元数据来源”，把单题渲染产物用作 MinerU 输入，最终进入现有草稿审核链路。

## 4. 目标与非目标

### 4.1 目标

- 支持用户输入组卷网列表页 URL、详情页 URL，或浏览器端结构化 payload。
- 下载并缓存详情页 HTML，解析单题 DOM、答案解析、难度系数和知识点。
- 每道题生成独立 HTML、PDF 和 PNG，PDF 提交 MinerU，PNG 供审核对照。
- MinerU 输出 Markdown 后直接生成单题 `QuestionDraft`，不再让通用切题器判断题目边界。
- 来源元数据可追溯到试卷 URL、题目 ID、DOM hash、render hash、MinerU 产物和最终草稿/正式题。
- 支持重复导入跳过、失败题单独重试、批次状态查询和离线 fixture 测试。

### 4.2 非目标

- 不做登录态维护、验证码处理、付费资源下载或访问限制绕过。
- 不保存第三方账号、密码、Cookie 或浏览器会话。
- 不把组卷网题目绕过审核直接写入正式题库。
- 不把整张试卷交给 MinerU 后再切题。
- 不把组卷网 HTML 纯文本作为最终检索内容。
- 第一版不训练模型，不重做审核 UI，只补来源预览和元数据显示。

## 5. 总体架构

### 5.1 框架图

```mermaid
flowchart LR
  subgraph Client["前端和浏览器侧"]
    ImportPage["导入页 URL 表单"]
    ReviewPage["审核页"]
    BrowserPayload["浏览器 payload 可选入口"]
  end

  subgraph Api["FastAPI API 层"]
    ZjwApi["/api/v1/zjw/imports"]
    FileApi["/api/v1/files 与 tasks"]
    DraftApi["/api/v1/drafts"]
  end

  subgraph ZjwDomain["组卷网来源域"]
    Collector["Collector\nURL 校验、详情页发现、低频下载"]
    Parser["Parser\nHTML 题块、答案解析、细目表解析"]
    Renderer["Renderer\n图片本地化、单题 PDF/PNG"]
    Bridge["File Bridge\nrender -> File/ProcessingTask"]
  end

  subgraph ExistingPipeline["现有 math-agent 导入链路"]
    MinerU["MinerU Stage\nsubmit/poll/normalize"]
    DraftBuilder["Single Draft Builder\nfull.md -> 1 个 QuestionDraft"]
    Classifier["Classification\n来源标签 + LLM 兜底"]
    Publisher["Review/Publish\n人工审核后发布正式题"]
  end

  subgraph Database["PostgreSQL"]
    ZjwTables["zjw_source_* / zjw_question_*"]
    CoreTables["import_batches / files / processing_tasks / question_drafts / questions"]
  end

  subgraph Storage["本地存储"]
    ZjwStorage["storage/zjw\nraw HTML / normalized HTML / PDF / PNG"]
    MinerUStorage["storage/{file_id}/mineru_output\nfull.md / blocks / images / pages"]
  end

  ImportPage --> ZjwApi
  BrowserPayload --> ZjwApi
  ZjwApi --> Collector --> Parser --> Renderer --> Bridge
  Collector --> ZjwStorage
  Parser --> ZjwTables
  Renderer --> ZjwStorage
  Bridge --> FileApi
  Bridge --> CoreTables
  FileApi --> MinerU --> DraftBuilder --> Classifier --> DraftApi --> ReviewPage --> Publisher
  MinerU --> MinerUStorage
  MinerU --> CoreTables
  DraftBuilder --> CoreTables
  DraftBuilder --> ZjwTables
  Classifier --> CoreTables
  Publisher --> CoreTables
  Publisher --> ZjwTables
```

### 5.2 分层职责

| 层 | 负责什么 | 不负责什么 |
|---|---|---|
| 前端/浏览器侧 | 提交 URL、查看批次、审核单题 PNG/Markdown/元数据 | 不解析 HTML、不直接写库 |
| ZJW API | 创建批次、触发采集、返回来源题和状态 | 不持有登录态、不绕过站点限制 |
| Collector | 低频下载、生成报告、跳过已知 URL | 不把题目写入正式题库 |
| Parser | 把 HTML 转成来源试卷和来源题 | 不决定最终题干文本 |
| Renderer | 把单题 DOM 渲染成 PDF/PNG | 不调用分类和发布逻辑 |
| File Bridge | 把单题 PDF 接到现有 `File/ProcessingTask` | 不重复实现 MinerU |
| Single Draft Builder | 把单题 MinerU Markdown 写成一个草稿 | 不做整卷切题 |
| Classification/Review | 复用现有分类建议、审核、发布链路 | 不信任外部元数据直接发布 |

核心边界：

- Collector 和 Renderer 可以调用 Playwright；数据库写入必须在后端服务中完成。
- Parser 产出的题目只是来源题，不是草稿题。
- `File` 是进入 MinerU 三阶段的桥接对象，不替代来源表。
- 单题路径的 split 阶段语义是“Markdown 到单题草稿”，不是传统切题。

## 6. 端到端数据流

### 6.0 主流程图

```mermaid
flowchart TD
  Start["用户提交列表页/详情页 URL"] --> Validate["校验 URL 和导入参数"]
  Validate --> Batch["创建或复用 import_batches"]
  Batch --> Discover{"是否详情页 URL?"}
  Discover -- "否，列表页" --> CollectLinks["Collector 收集详情页链接"]
  Discover -- "是" --> DetailUrls["详情页 URL 列表"]
  CollectLinks --> DetailUrls
  DetailUrls --> SkipKnown{"zjw_source_papers 已存在且未 refresh?"}
  SkipKnown -- "是" --> MarkSkipped["记录 skipped，不重复下载"]
  SkipKnown -- "否" --> Download["低频下载详情页 HTML"]
  Download --> ParsePaper["Parser 写入 zjw_source_papers"]
  ParsePaper --> ParseQuestions["Parser 写入 zjw_source_questions"]
  ParseQuestions --> RenderOne["Renderer 单题图片本地化并生成 PDF/PNG"]
  RenderOne --> RenderOk{"PNG/PDF 校验通过?"}
  RenderOk -- "否" --> RenderFailed["zjw_source_questions.status=failed"]
  RenderOk -- "是" --> CreateFile["File Bridge 创建 files 和 processing_tasks"]
  CreateFile --> MinerU["现有 MinerU stage\nOcrBlock / ParsedPage / full.md"]
  MinerU --> MinerUOk{"MinerU 成功?"}
  MinerUOk -- "否" --> MinerUFailed["记录 task failed 和来源题失败原因"]
  MinerUOk -- "是" --> BuildDraft["Single Draft Builder\n生成 1 个 QuestionDraft"]
  BuildDraft --> LinkDraft["写入 zjw_question_draft_links"]
  LinkDraft --> Classify["分类阶段\n来源标签优先，LLM 兜底"]
  Classify --> Review["审核页\nPNG + Markdown + 来源元数据"]
  Review --> Publish{"人工发布?"}
  Publish -- "否" --> Pending["保留草稿待审"]
  Publish -- "是" --> Question["写入 questions，回写 question_id"]
```

### 6.0.1 阶段产物对照

| 阶段 | 输入 | 主要产物 | 状态字段 |
|---|---|---|---|
| collect | URL 列表 | `zjw_source_papers.raw_html_path`、`export-report.json` | `zjw_source_papers.status` |
| parse | 详情页 HTML | `zjw_source_questions` | `zjw_source_questions.status` |
| render | 单题 HTML | `zjw_question_renders`、PDF、PNG | `zjw_question_renders.status` |
| bridge | render 记录 | `files`、`processing_tasks`、link 初始行 | `files.parse_status`、`processing_tasks.status` |
| mineru | `File.storage_path` | `OcrBlock`、`ParsedPage`、`full.md` | `processing_tasks.stages.mineru` |
| draft | MinerU Markdown + 来源题 | `question_drafts`、`zjw_question_draft_links.draft_id` | `zjw_source_questions.status` |
| classify | draft + 来源元数据 | `question_metadata_suggestions`、draft 元数据字段 | `processing_tasks.stages.classify` |
| review/publish | 审核后的 draft | `questions`、`zjw_question_draft_links.question_id` | `question_drafts.review_status` |

### 6.1 URL 采集

请求形态：

```json
{
  "urls": ["https://zujuan.xkw.com/gzsx/shijuan/..."],
  "limit_per_page": 10,
  "delay_ms": 5000,
  "version": "teacher",
  "render": true
}
```

处理规则：

1. 校验 URL 只允许 `xkw.com`、`zujuan.xkw.com`、`zujuan.com` 等受支持域名。
2. 如果输入是详情页，直接入队；如果是列表页，用 `/\d+p\d+\.html` 收集详情页。
3. 从 `zjw_source_papers` 查询已下载/已解析 URL，生成 skip list。
4. Playwright 低频打开页面，展开答案/解析，保存 raw HTML 和下载报告。
5. 每个结果写入 `zjw_source_papers`，状态为 `downloaded / skipped / blocked / failed`。

与 `math-tutor` 一致，脚本失败报告必须可读，不允许只在控制台丢错误。

### 6.2 HTML 解析

Parser 输入是详情页 raw HTML，输出是来源题记录：

```json
{
  "external_question_id": "q-zjw-1",
  "question_no": "1",
  "question_type": "fill_blank",
  "difficulty_coefficient": 0.85,
  "knowledge_points": ["函数概念与定义域", "二次函数图像与性质"],
  "raw_html": "<div class=\"exam-item\">...</div>",
  "answer_html": "<div class=\"answer\">...</div>",
  "solution_html": "<div class=\"analysis\">...</div>",
  "parser_version": "zjw-dom-v1"
}
```

Parser 需要支持两类元数据来源：

- 单题容器内的字段：`data-question-id`、`data-q-type`、`.answer`、`.analysis`、`[class*="knowledge"]`。
- 试卷细目表：`题号 / 难度系数 / 详细知识点 / 备注`，按题号回填到单题。

如果题干 HTML 不足、题号缺失或答案解析无法归属，记录 warning，不立即丢弃题目。第一版只把“无有效题干 DOM”作为硬失败。

### 6.3 图片本地化与单题渲染

每个 `zjw_source_question` 渲染为独立 HTML：

```html
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body { margin: 0; background: #fff; color: #111; font-family: "Microsoft YaHei", sans-serif; }
    .question { width: 900px; padding: 24px; line-height: 1.8; font-size: 16px; }
    img { max-width: 100%; vertical-align: middle; }
    table { border-collapse: collapse; max-width: 100%; }
  </style>
</head>
<body>
  <article class="question">
    <!-- 题干 + 选项 + 必要题图 -->
  </article>
</body>
</html>
```

渲染约束：

- 远程图片必须先下载到 `assets/` 并改写为本地相对路径。
- 公式图片、题图、表格和选项必须与题干同图渲染。
- 默认生成 `question.pdf` 作为 MinerU 主输入，同时生成 `question.png` 供审核对照。
- 答案解析第一版可放进同一教师版渲染，也可单独生成 `solution.pdf/png`；如果合并后 MinerU 容易混题，再改成题干和解析分开解析。
- PNG 必须做非空像素检查，空白图不得提交 MinerU。

### 6.4 File Bridge

渲染成功后，为每道题创建或复用一个 `File`：

- `filename`: `zjw-{paper_id}-{question_no}.pdf`
- `file_type`: `pdf`
- `storage_path`: `zjw_question_renders.pdf_path`
- `content_hash`: `render_hash`
- `import_batch_id`: 对应用户可见导入批次
- `source_name`: 试卷标题或 `zujuan.xkw.com`
- `subject/stage/grade`: 由请求、页面元数据或用户选择填充
- `license_type`: 默认 `reference`，后续由审核确认

重复导入时，如果 `render_hash` 未变且已有可用 `file_id/draft_id`，直接标记来源题 `skipped`，不重复跑 MinerU。

### 6.5 MinerU 解析

复用现有三阶段中的 MinerU 阶段：

```text
File.storage_path
  -> MinerUClient.submit_file()
  -> MinerUClient.poll_result()
  -> storage/{file_id}/mineru_output/full.md
  -> OcrBlock
  -> ParsedPage
```

需要新增的是来源链路的调度入口，而不是重写 MinerUClient。来源题维度记录：

- `mineru_status`
- `mineru_batch_id`，如果后续从客户端返回值中持久化
- `file_id`
- `task_id`
- `markdown_path`
- `content_json_path`
- `assets_dir`
- `error_message`

### 6.6 单题草稿生成

组卷网路径不应调用通用 LLM 切题器来判断边界。单题 split 阶段应执行专用 builder：

```text
read full.md
  -> normalize Markdown
  -> parse options / answer / solution
  -> create exactly one QuestionDraft
  -> link zjw_source_question -> draft_id
```

草稿字段来源：

| `QuestionDraft` 字段 | 来源 |
|---|---|
| `raw_markdown` | MinerU `full.md` 原文 |
| `stem_text` | 从 MinerU Markdown 提取的题干 |
| `options_json` | 从 Markdown 识别 A/B/C/D 或空 |
| `answer_text` | 优先组卷网 `answer_html` 转 Markdown/文本；必要时用 MinerU 解析结果 |
| `solution_text` | 优先组卷网 `solution_html` 转 Markdown/文本；必要时用 MinerU 解析结果 |
| `question_type` | 组卷网页面题型映射，缺失时再规则推断 |
| `source_pages/source_bbox/figures/formulas` | MinerU `OcrBlock`/页图绑定 |
| `confidence` | 单题渲染、Markdown 非空、答案解析存在、来源元数据完整度综合 |

来源元数据不直接加到 `QuestionDraft` 新字段。第一版通过 `zjw_question_draft_links` 关联，审核页需要时按 `draft_id` 反查。

### 6.7 分类与审核

分类阶段应把组卷网知识点和难度系数作为强上下文，但不能无条件覆盖本地规则。

处理策略：

1. `zjw_source_questions.knowledge_points_json` 先按本地 `topics` 精确匹配。
2. 精确匹配失败时走别名表或人工映射队列，不让模型凭空新增知识点。
3. `difficulty_coefficient` 原值保留在来源表。
4. 按 `math-tutor` 规则生成本地粗难度提示：
   - `coefficient >= 0.80` -> `基础`
   - `0.55 <= coefficient < 0.80` -> `中等`
   - `coefficient < 0.55` -> `拔高`
5. 分类服务可新增 source-label provider，通过 `draft_id` 查询来源表生成 `features`；不要把原始 `【难度系数】0.85` 混入题面文本。

审核页第一版展示：

- 左侧：单题 PNG。
- 中间：MinerU Markdown 渲染结果和可编辑草稿字段。
- 右侧：组卷网题型、难度系数、映射后难度提示、详细知识点、来源试卷 URL、解析状态。

## 7. 数据模型

### 7.1 设计原则

- 组卷网来源域只新增来源证据表和桥接表，不修改 `QuestionDraft` 大表来硬塞来源字段。
- 所有新表都带 `tenant_id`，查询和清理时不依赖跨表 join 才能做租户隔离。
- URL、HTML、渲染和 MinerU 产物全部可重放；重跑生成新 render/link，旧记录标记 `superseded`。
- `difficulty_coefficient` 原样保存为来源事实，内部难度只保存为 `difficulty_hint` 或分类建议，不覆盖来源值。
- JSON 字段用 `JSONB`，但高频筛选字段必须升列：`status`、`source_site`、`external_question_id`、`dom_hash`、`render_hash`、`draft_id`、`question_id`。

### 7.2 表关系 ERD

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
  ZJW_SOURCE_PAPERS {
    uuid id PK
    uuid tenant_id
    uuid import_batch_id FK
    string source_site
    string url
    string status
    string raw_html_path
  }
  ZJW_SOURCE_QUESTIONS {
    uuid id PK
    uuid tenant_id
    uuid paper_id FK
    string external_question_id
    string question_no
    numeric difficulty_coefficient
    string status
  }
  ZJW_QUESTION_RENDERS {
    uuid id PK
    uuid source_question_id FK
    string render_hash
    string pdf_path
    string png_path
    string status
  }
  ZJW_QUESTION_DRAFT_LINKS {
    uuid id PK
    uuid source_question_id FK
    uuid render_id FK
    uuid file_id FK
    uuid processing_task_id FK
    uuid draft_id FK
    uuid question_id FK
    string status
  }
```

### 7.3 复用现有表

| 表 | 复用方式 | 本方案不新增的能力 |
|---|---|---|
| `import_batches` | 每次组卷网导入创建一个用户可见批次，所有单题 `File` 挂到该批次 | 不再新增平行的 `zjw_batches` 用户入口 |
| `files` | 每道单题 PDF 创建一个 `File`，复用文件库、导入中心和清理逻辑 | 不新增独立 MinerU 文件表 |
| `processing_tasks` | 跟踪单题 MinerU、draft、classify 阶段状态 | 不新增另一套任务状态机 |
| `question_drafts` | 保存审核前题目内容 | 不新增 `source_metadata` 字段，来源通过 link 表反查 |
| `question_metadata_suggestions` | 保存来源标签或 LLM 分类建议 | 不把外部知识点直接写死为正式元数据 |
| `questions` | 审核发布后的正式题库 | 不允许来源题绕过审核直接发布 |

### 7.4 `zjw_source_papers`

一行表示一个组卷网试卷详情页，是“是否下载过”和“这张试卷解析情况”的事实源。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离字段 |
| `user_id` | `UUID` | 是 | 创建人 |
| `import_batch_id` | `UUID` | 是 | FK -> `import_batches.id` |
| `source_site` | `VARCHAR(64)` | 是 | 默认 `zujuan.xkw.com` |
| `url` | `VARCHAR(1024)` | 是 | 详情页 URL，去掉 fragment 后保存 |
| `canonical_url` | `VARCHAR(1024)` | 否 | 页面 canonical URL，缺失时为空 |
| `title` | `VARCHAR(512)` | 否 | 试卷标题 |
| `subject` | `VARCHAR(64)` | 否 | 学科，默认 `math` |
| `stage` | `VARCHAR(64)` | 否 | 学段 |
| `grade` | `VARCHAR(64)` | 否 | 年级 |
| `raw_html_path` | `VARCHAR(1024)` | 否 | 原始详情页 HTML 路径 |
| `raw_html_hash` | `CHAR(64)` | 否 | raw HTML SHA-256 |
| `parser_version` | `VARCHAR(64)` | 否 | 最近一次解析器版本 |
| `status` | `VARCHAR(32)` | 是 | `pending/downloaded/parsed/skipped/blocked/failed` |
| `question_count` | `INTEGER` | 是 | 解析出的来源题数量，默认 0 |
| `skipped_question_count` | `INTEGER` | 是 | 因重复跳过的题数，默认 0 |
| `report_json` | `JSONB` | 是 | 下载脚本报告摘要，默认 `{}` |
| `error_code` | `VARCHAR(64)` | 否 | 失败码 |
| `error_message` | `TEXT` | 否 | 失败原因 |
| `last_downloaded_at` | `TIMESTAMPTZ` | 否 | 最近成功下载时间 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束和索引：

| 类型 | 定义 |
|---|---|
| 唯一约束 | `uq_zjw_source_papers_tenant_site_url (tenant_id, source_site, url)` |
| 唯一约束 | `uq_zjw_source_papers_tenant_site_canonical (tenant_id, source_site, canonical_url)`，partial where `canonical_url is not null` |
| 索引 | `idx_zjw_source_papers_batch (import_batch_id, updated_at)` |
| 索引 | `idx_zjw_source_papers_status (tenant_id, status, updated_at)` |
| 索引 | `idx_zjw_source_papers_hash (tenant_id, raw_html_hash)` |

### 7.5 `zjw_source_questions`

一行表示一个从 HTML 中识别出的来源题，保存题目边界、原始元数据和当前处理指针。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离字段 |
| `paper_id` | `UUID` | 是 | FK -> `zjw_source_papers.id` |
| `source_site` | `VARCHAR(64)` | 是 | 冗余字段，便于外部题号唯一约束 |
| `source_url` | `VARCHAR(1024)` | 是 | 来源详情页 URL 快照 |
| `external_question_id` | `VARCHAR(128)` | 否 | 组卷网页面题目 ID |
| `question_no` | `VARCHAR(32)` | 否 | 页面题号，如 `1`、`12` |
| `display_question_no` | `VARCHAR(64)` | 否 | 展示题号，如 `一、1` |
| `question_type_source` | `VARCHAR(64)` | 否 | 来源题型原文 |
| `question_type_norm` | `VARCHAR(32)` | 否 | 映射到 `choice/fill_blank/subjective/proof/unknown` |
| `difficulty_coefficient` | `NUMERIC(5,4)` | 否 | 来源难度系数，原样保存 |
| `difficulty_hint` | `VARCHAR(16)` | 否 | `基础/中等/拔高`，由来源系数转换 |
| `knowledge_points_json` | `JSONB` | 是 | 来源详细知识点数组，默认 `[]` |
| `remark` | `TEXT` | 否 | 细目表备注 |
| `raw_html_path` | `VARCHAR(1024)` | 是 | 单题 HTML 片段路径 |
| `answer_html_path` | `VARCHAR(1024)` | 否 | 答案 HTML 路径 |
| `solution_html_path` | `VARCHAR(1024)` | 否 | 解析 HTML 路径 |
| `raw_text` | `TEXT` | 否 | HTML 转文本缓存，仅用于摘要和 hash 排查 |
| `dom_hash` | `CHAR(64)` | 是 | 单题 DOM hash |
| `text_hash` | `CHAR(64)` | 否 | HTML 文本 hash |
| `metadata_json` | `JSONB` | 是 | 其他来源字段，如 `bank_id/data_sys_id`，默认 `{}` |
| `quality_flags_json` | `JSONB` | 是 | 解析阶段 warning 列表，默认 `[]` |
| `status` | `VARCHAR(32)` | 是 | `parsed/rendered/mineru_done/draft_created/published/failed/skipped` |
| `current_render_id` | `UUID` | 否 | 最新 render，FK -> `zjw_question_renders.id` |
| `current_file_id` | `UUID` | 否 | 最新 File，FK -> `files.id` |
| `current_task_id` | `UUID` | 否 | 最新任务，FK -> `processing_tasks.id` |
| `current_draft_id` | `UUID` | 否 | 最新草稿，FK -> `question_drafts.id` |
| `current_question_id` | `UUID` | 否 | 发布后的正式题，FK -> `questions.id` |
| `error_code` | `VARCHAR(64)` | 否 | 当前失败码 |
| `error_message` | `TEXT` | 否 | 当前失败原因 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束和索引：

| 类型 | 定义 |
|---|---|
| 唯一约束 | `uq_zjw_source_questions_external (tenant_id, source_site, external_question_id)`，partial where `external_question_id is not null` |
| 唯一约束 | `uq_zjw_source_questions_dom (tenant_id, paper_id, question_no, dom_hash)` |
| 索引 | `idx_zjw_source_questions_paper (paper_id, question_no)` |
| 索引 | `idx_zjw_source_questions_status (tenant_id, status, updated_at)` |
| 索引 | `idx_zjw_source_questions_draft (tenant_id, current_draft_id)` |
| 索引 | `idx_zjw_source_questions_question (tenant_id, current_question_id)` |
| 索引 | `idx_zjw_source_questions_hash (tenant_id, dom_hash, text_hash)` |

### 7.6 `zjw_question_renders`

一行表示一次单题渲染。渲染样式、图片本地化规则或 HTML 输入变化时生成新行，旧行不覆盖。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离字段 |
| `source_question_id` | `UUID` | 是 | FK -> `zjw_source_questions.id` |
| `render_version` | `VARCHAR(64)` | 是 | 渲染器版本，如 `zjw-render-v1` |
| `normalized_html_path` | `VARCHAR(1024)` | 是 | 本地化图片后的 HTML |
| `asset_dir` | `VARCHAR(1024)` | 否 | 本地资源目录 |
| `asset_manifest_json` | `JSONB` | 是 | 远程图片、本地文件、失败资源清单，默认 `{}` |
| `pdf_path` | `VARCHAR(1024)` | 否 | MinerU 输入 PDF |
| `png_path` | `VARCHAR(1024)` | 否 | 审核对照 PNG |
| `render_hash` | `CHAR(64)` | 是 | normalized HTML + assets + render_version 的 hash |
| `pdf_hash` | `CHAR(64)` | 否 | PDF 文件 hash |
| `png_hash` | `CHAR(64)` | 否 | PNG 文件 hash |
| `viewport_json` | `JSONB` | 是 | Playwright viewport、缩放、字体等参数，默认 `{}` |
| `status` | `VARCHAR(32)` | 是 | `rendered/failed/superseded` |
| `error_code` | `VARCHAR(64)` | 否 | 渲染失败码 |
| `error_message` | `TEXT` | 否 | 渲染失败原因 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束和索引：

| 类型 | 定义 |
|---|---|
| 唯一约束 | `uq_zjw_question_renders_hash (tenant_id, source_question_id, render_hash)` |
| 索引 | `idx_zjw_question_renders_question (source_question_id, created_at)` |
| 索引 | `idx_zjw_question_renders_status (tenant_id, status, updated_at)` |
| 索引 | `idx_zjw_question_renders_pdf_hash (tenant_id, pdf_hash)` |

### 7.7 `zjw_question_draft_links`

桥接来源题、渲染产物、`File`、任务、草稿和正式题。它是审核页展示来源元数据和发布后回溯的主入口。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | `UUID` | 是 | 主键 |
| `tenant_id` | `UUID` | 是 | 租户隔离字段 |
| `source_question_id` | `UUID` | 是 | FK -> `zjw_source_questions.id` |
| `render_id` | `UUID` | 是 | FK -> `zjw_question_renders.id` |
| `file_id` | `UUID` | 是 | FK -> `files.id` |
| `processing_task_id` | `UUID` | 否 | 最近一次任务，FK -> `processing_tasks.id` |
| `draft_id` | `UUID` | 否 | FK -> `question_drafts.id` |
| `question_id` | `UUID` | 否 | FK -> `questions.id` |
| `markdown_hash` | `CHAR(64)` | 否 | MinerU full.md 归一化 hash |
| `metadata_snapshot` | `JSONB` | 是 | 建草稿时的来源元数据快照，默认 `{}` |
| `status` | `VARCHAR(32)` | 是 | `active/superseded/published/failed` |
| `error_code` | `VARCHAR(64)` | 否 | 失败码 |
| `error_message` | `TEXT` | 否 | 失败原因 |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | 是 | 审计时间 |

约束和索引：

| 类型 | 定义 |
|---|---|
| 唯一约束 | `uq_zjw_links_active_source (tenant_id, source_question_id)`，partial where `status = 'active'` |
| 唯一约束 | `uq_zjw_links_draft (tenant_id, draft_id)`，partial where `draft_id is not null` |
| 唯一约束 | `uq_zjw_links_question (tenant_id, question_id)`，partial where `question_id is not null` |
| 索引 | `idx_zjw_links_file (tenant_id, file_id)` |
| 索引 | `idx_zjw_links_task (tenant_id, processing_task_id)` |
| 索引 | `idx_zjw_links_status (tenant_id, status, updated_at)` |
| 索引 | `idx_zjw_links_markdown_hash (tenant_id, markdown_hash)` |

### 7.8 状态流转

来源题状态只描述组卷网链路，不替代 `files.parse_status` 和 `processing_tasks.stages`。

```mermaid
stateDiagram-v2
  [*] --> parsed
  parsed --> rendered: render succeeded
  parsed --> failed: parse/render input invalid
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

状态写入规则：

| 事件 | `zjw_source_questions.status` | link 状态 |
|---|---|---|
| HTML 解析出题 | `parsed` | 无 |
| PDF/PNG 渲染成功 | `rendered` | 无或旧 link `superseded` |
| File Bridge 创建任务 | `rendered` | `active`，仅有 `file_id/task_id` |
| MinerU 成功 | `mineru_done` | `active`，写入 `markdown_hash` |
| 草稿生成 | `draft_created` | `active`，写入 `draft_id` |
| 人工发布 | `published` | `published`，写入 `question_id` |
| 判定重复不发布 | `skipped` | `superseded` 或保留 `active` 待审，取决于用户动作 |
| 任一阶段失败 | `failed` | 当前 link `failed` |

### 7.9 最小迁移清单

第一版建议只新增 4 张表：

1. `zjw_source_papers`
2. `zjw_source_questions`
3. `zjw_question_renders`
4. `zjw_question_draft_links`

不新增 `zjw_batches`，因为现有 `import_batches` 已经能承载用户可见批次。不新增 `zjw_mineru_results`，因为 MinerU 产物已经通过 `files`、`processing_tasks`、`OcrBlock`、`ParsedPage` 和 link 表可追溯。

## 8. 存储布局

来源证据和现有 MinerU 产物分开保存。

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

原则：

- `raw.html`、`normalized.html`、`question.pdf`、`question.png` 和 MinerU 原始产物都不覆盖，重跑时按 render hash 或 run id 生成新记录。
- 审核页展示 PNG 时走受控接口，不开放整个 `storage/`。
- 删除未发布导入时，遵守现有 `files` 清理规则，同时保留可复现所需的来源报告，除非用户明确清空批次。

## 9. 后端模块落点

建议新增：

```text
backend/app/services/zjw/
  __init__.py
  url_rules.py             # 域名校验、详情页 URL 识别、URL 归一化
  collector.py             # 调用 Playwright 脚本、生成下载报告
  parser.py                # HTML -> source paper/question
  selector_profiles.py     # selector profile 与 parser_version
  asset_localizer.py       # 图片下载、本地路径改写
  renderer.py              # normalized HTML -> PDF/PNG
  file_bridge.py           # render -> File/ProcessingTask
  draft_builder.py         # MinerU Markdown -> 单题 QuestionDraft
  source_label_provider.py # 来源知识点/难度提示 -> 分类 features

backend/app/tasks/zjw_import/
  collect_stage.py
  parse_stage.py
  render_stage.py
  dispatch_stage.py
```

建议新增脚本：

```text
scripts/zjw_collect.js
```

它可以从 `math-tutor/scripts/xkw_batch_download.js` 迁移，但必须保留这些行为：

- `--url` 可重复传入。
- `--limit` 限制详情页数量。
- `--delay-ms` 默认不低于 3000。
- `--skip-file` 支持跳过已知详情页。
- 输出 `export-report.json`，包含每个详情页的 `ok/skipped/error/written`。

## 10. API 设计

### 10.1 URL 导入

```http
POST /api/v1/zjw/imports/urls
```

请求：

```json
{
  "urls": ["https://zujuan.xkw.com/gzsx/shijuan/..."],
  "limit_per_page": 10,
  "delay_ms": 5000,
  "version": "teacher",
  "render": true
}
```

响应：

```json
{
  "batch_id": "uuid",
  "status": "running",
  "paper_count": 0,
  "question_count": 0
}
```

### 10.2 浏览器 payload 导入

```http
POST /api/v1/zjw/imports/browser-payload
```

用于后续浏览器插件或人工页面脚本提交结构化 JSON。payload 结构参考 `math-tutor` 的 `parse_browser_payload()`：题目数组包含 `content_html/answer_html/solution_html/difficulty_coefficient/knowledge_points`。

### 10.3 批次状态

```http
GET /api/v1/zjw/imports/{batch_id}
```

返回：

- 来源试卷列表。
- 来源题列表。
- 每题 `parse/render/mineru/draft/classify` 状态。
- 跳过数、失败数、blocked 原因。
- 关联 `file_id/task_id/draft_id/question_id`。

### 10.4 单题预览

```http
GET /api/v1/zjw/questions/{source_question_id}
```

返回：

- 原始 HTML 摘要。
- 单题 PNG URL。
- MinerU Markdown。
- 来源难度系数、难度提示、知识点。
- 关联草稿和正式题状态。

### 10.5 单题重试

```http
POST /api/v1/zjw/questions/{source_question_id}/retry
```

请求：

```json
{
  "from": "render"
}
```

`from` 可选值：`parse / render / mineru / draft / classify`。重试时只清理对应阶段之后的来源链路，不删除 raw HTML。

## 11. 幂等与去重

### 11.1 试卷去重

优先级：

1. `source_site + url`
2. `source_site + canonical_url`
3. `title + source_site + subject/stage/grade`

已下载试卷默认跳过。用户显式 `refresh=true` 时重新下载，但保留旧记录并生成新 parser/render 版本。

### 11.2 题目去重

优先级：

1. `external_question_id`
2. `paper_id + question_no + dom_hash`
3. `render_hash`
4. MinerU Markdown 归一化 hash
5. 正式题库 `stem_hash/content_hash`

同一题出现在多张试卷中时，不重复发布正式题，只新增来源关系。

### 11.3 阶段幂等

每个阶段先检查产物：

- 已有 `zjw_source_paper` 且 HTML 未刷新：跳过下载。
- 已有 `zjw_source_question` 且 `dom_hash` 未变：跳过解析。
- 已有 `zjw_question_render` 且 `render_hash` 未变：跳过渲染。
- 已有 `File` 且 `content_hash == render_hash` 且任务成功：跳过 MinerU。
- 已有 active draft link 且 Markdown hash 未变：跳过草稿生成。

## 12. 质量校验

每道题至少记录以下信号：

| 检查项 | 失败处理 |
|---|---|
| 单题 DOM 是否含有效题干 | `parse_failed` |
| 答案解析 DOM 是否能归属 | warning，允许继续 |
| 远程图片是否全部本地化 | warning；关键图片失败时阻断渲染 |
| PNG 是否非空 | 阻断 MinerU |
| PDF 是否可打开 | 阻断 MinerU |
| MinerU Markdown 是否非空 | `mineru_failed` |
| Markdown 是否包含公式/图片引用 | 低置信进入审核 |
| 来源知识点是否可映射 | 保持 `metadata_status=pending`，记录 `needs_mapping` 来源质量问题或分类低置信 |
| 来源难度系数方向是否已转换 | 发现原始数字被当作难度标签时阻断分类 |
| 与正式题库是否重复 | 保留草稿但发布时硬拦截 |

## 13. 测试计划

### 13.1 单元测试

- URL 域名校验和详情页 URL 正则。
- 详情页 HTML 解析、单题容器选择、答案解析选择器。
- 细目表按题号回填难度系数和知识点。
- 难度系数映射：`0.85 -> 基础`、`0.65 -> 中等`、`0.40 -> 拔高`。
- 图片本地化路径越界防护。
- render hash、dom hash、Markdown hash 计算。
- 单题 Markdown 到 `QuestionDraft` 字段映射。

### 13.2 集成测试

- 使用本地 HTML fixture，不访问组卷网。
- fake collector 返回 `export-report.json`，验证批次、试卷、来源题落库。
- fake renderer 生成固定 PDF/PNG，验证 `File` 创建和 `import_batch_id` 关联。
- `E2E_TEST` 或 mock MinerU 返回固定 `full.md/content_list_v2.json`。
- 重复导入同一详情页，验证返回 `skipped` 且不新增草稿。

### 13.3 E2E 测试

真实站点测试必须人工触发，并限制规模：

- 1 个列表页或详情页。
- 最多 3 张试卷。
- `delay_ms >= 5000`。
- 记录请求数量、批次 ID、下载报告和失败 URL。

验收不以“脚本跑完”为准，而以草稿审核页能看到“单题 PNG + MinerU Markdown + 来源元数据”并能发布为准。

## 14. 实施计划

### 阶段 0：样本和 fixture

交付物：

- 10 张免费公开详情页 HTML fixture。
- 至少 50 道题的 raw HTML、答案解析 HTML、细目表样本。
- 从 `math-tutor` 迁移一个 fake download 集成测试。

验收标准：

- 本地测试不访问真实站点。
- 能复现难度系数、知识点、题型、答案解析解析结果。

### 阶段 1：来源采集与解析

交付物：

- `zjw_source_papers`、`zjw_source_questions` 迁移。
- URL 导入 API。
- collector 脚本和 parser。

验收标准：

- URL 模式可下载并缓存详情页。
- 重复导入会跳过已知 URL。
- 每道来源题都有 DOM hash、来源题型、难度系数和知识点。

### 阶段 2：单题渲染与 File Bridge

交付物：

- `zjw_question_renders`、`zjw_question_draft_links` 迁移。
- 图片本地化和 HTML 包装。
- 单题 PDF/PNG 渲染。
- render -> File 创建逻辑。

验收标准：

- 每题 PNG 非空可预览。
- 每题 PDF 可进入现有导入中心。
- 同一 render hash 不重复创建 File。

### 阶段 3：MinerU 与单题草稿

交付物：

- 单题来源路径的任务调度。
- `draft_builder.py`。
- 来源题到 `QuestionDraft` 的关联。

验收标准：

- 每个成功 MinerU 的单题 PDF 生成且仅生成一个草稿。
- 不调用通用切题器判断边界。
- 失败题可从 render 或 MinerU 单独重试。

### 阶段 4：分类、审核和发布

交付物：

- 来源知识点/难度 provider。
- 审核页展示单题 PNG 和组卷网元数据。
- 发布后回写 `question_id` 到来源关系。

验收标准：

- 来源知识点能优先匹配本地 topic。
- 难度系数方向不被反用。
- 发布后可从正式题追溯到来源试卷和单题截图。

### 阶段 5：检索与去重优化

交付物：

- Markdown 公式文本归一化。
- 相似题去重 hash。
- 来源题跨试卷引用关系。

验收标准：

- 中文题干、公式、知识点均可检索。
- 同题跨试卷不重复发布。
- 可按来源难度系数和本地难度分筛选。

## 15. 风险与处理

| 风险 | 影响 | 处理 |
|---|---|---|
| 页面 DOM 变化 | 解析失败或字段错位 | selector profile 版本化，保留 raw HTML fixture |
| 来源难度方向误用 | 分类和组卷难度失真 | 原始系数独立保存，转换为内部难度提示后再参与分类 |
| 远程图片失效 | 渲染题面不完整 | 下载后本地化，关键资源失败阻断渲染 |
| 单题 PDF 跑 MinerU 成本高 | 批量速度慢 | 先保证质量；后续评估多题 PDF 打包但仍按题拆结果 |
| 答案解析和题干同页导致 MinerU 混合 | 草稿字段错乱 | 支持题干/解析分开渲染和解析 |
| 访问频率风险 | 被限流或 blocked | 默认低频、skip list、fixture 优先；blocked 不重试绕过 |
| `QuestionDraft` 无来源元数据字段 | 审核页无法直接展示来源 | 用 `zjw_question_draft_links` 反查，不在第一版改草稿大表 |

## 16. 第一版验收标准

- 输入详情页 URL 后，可以离线缓存详情页 HTML。
- 重复导入同一详情页不会重复下载和重复生成草稿。
- 每道题有独立 `question.pdf` 和 `question.png`。
- 每道题可通过 MinerU 得到 Markdown。
- 每道题生成一个 `QuestionDraft`，并保留来源题关联。
- 审核页能对照单题 PNG、MinerU Markdown、题型、难度系数、知识点和来源 URL。
- 至少 50 道 fixture 题中，人工判定“题干可用”的比例达到 90% 以上。
- 所有自动化测试不访问真实组卷网页面。

## 17. 变更记录

| 日期 | 版本 | 变更内容 | 负责人 |
|---|---|---|---|
| 2026-07-05 | 1.0 | 初始版本：HTML 定界、单题渲染、MinerU Markdown 入库方案 | Codex |
| 2026-07-05 | 2.0 | 参考 `math-tutor` 重写：引入来源暂存、File Bridge、难度系数方向修正、fixture-first 测试策略 | Codex |
| 2026-07-05 | 2.1 | 补齐框架图、主流程图、数据库 ERD、字段级表设计、索引约束和来源题状态流转 | Codex |
