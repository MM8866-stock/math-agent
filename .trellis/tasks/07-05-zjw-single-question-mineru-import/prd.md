# 组卷网单题渲染 MinerU 导入集成 PRD

## 目标

把组卷网公开页面中的试卷/单题作为 `math-agent` 现有导入系统的上游题源，完成从 URL 采集、HTML 单题定界、单题渲染、MinerU 结构化、草稿审核到正式题库发布的闭环。

该任务是一个大的功能集成，不是对现有导入流程的小修小补。规划阶段必须产出并通过评审：

- `prd.md`：需求、范围、验收标准。
- `design.md`：架构、数据库、API、流程图、状态机、迁移和回滚。
- `implement.md`：分阶段实施、质量门禁、风险文件和验证命令。

实现代码必须等这些规划文档确认后，再通过 `task.py start` 进入执行阶段。

## 背景

现有 `math-agent` 已具备：

- `import_batches`：面向用户的批量导入容器。
- `files`：PDF/DOCX/图片等文件入口及文件级导入状态。
- `processing_tasks`：MinerU、切题、分类三阶段任务状态。
- `OcrBlock`、`ParsedPage`：MinerU 结果和页级/块级溯源。
- `question_drafts`：审核前草稿。
- `question_metadata_suggestions`、`questions`：分类建议和正式题库。

参考项目 `math-tutor` 已验证过组卷网/学科网页面采集和解析的关键做法：

- URL 域名校验与详情页识别。
- 列表页收集详情页链接。
- 本地 HTML fixture 和 fake downloader 测试。
- 题干、答案、解析、难度系数、知识点解析。
- 难度系数方向：系数越高通常越容易，`0.85` 不能当作高难度。
- 下载脚本只生成报告和本地文件，正式入库逻辑由后端服务控制。

本项目不能照搬 `math-tutor` 的 SQLite 独立题库表。组卷网能力应接入现有 PostgreSQL、导入批次、文件库、异步任务和审核发布链路。

## 范围

范围内：

- 支持提交组卷网列表页 URL 和详情页 URL。
- 缓存详情页 HTML，解析试卷标题、单题 DOM、题号、题型、答案、解析、难度系数、详细知识点。
- 每道来源题独立生成 HTML、PDF、PNG。
- 以单题 PDF 进入现有 `File` 和 `ProcessingTask` 链路。
- 复用现有 MinerU 阶段，生成 `full.md`、`OcrBlock`、`ParsedPage`。
- 对组卷网单题路径生成且只生成一个 `QuestionDraft`，不调用通用整卷切题器判断边界。
- 审核页可看到单题 PNG、MinerU Markdown、组卷网题型、难度系数、难度提示、知识点和来源 URL。
- 支持重复导入跳过、失败题单独重试、来源追溯、发布后回写正式题 ID。
- 自动化测试使用本地 fixture、fake collector、fake renderer、mock MinerU，不访问真实组卷网站点。

范围外：

- 不处理登录态维护、验证码、付费资源、访问限制绕过。
- 不保存第三方账号、密码、Cookie 或浏览器会话。
- 不绕过审核直接写正式题库。
- 不把整张试卷交给 MinerU 后再靠 LLM 切题。
- 不把 HTML 纯文本作为最终检索内容。
- 第一版不重做完整审核 UI，只补足来源预览和来源元数据展示。
- 第一版不做智能组卷算法本身；本任务只为后续组卷提供可靠题源和元数据。

## 需求

### REQ-001 URL 导入入口

系统必须提供组卷网 URL 导入入口，支持列表页和详情页 URL。URL 校验只允许明确支持的组卷网/学科网公开页面域名，非法域名返回业务错误。

### REQ-002 导入批次复用

每次导入必须创建或复用 `import_batches`，组卷网试卷和单题都归属该批次，前端导入中心能够按批次查看总体进度。

### REQ-003 详情页缓存与跳过

系统必须缓存详情页 raw HTML，并能根据来源 URL、canonical URL 或 HTML hash 识别重复导入。默认重复导入跳过；显式刷新时保留旧证据并生成新解析/渲染版本。

### REQ-004 HTML 单题解析

系统必须从详情页 HTML 中解析来源试卷和来源单题，保存单题 DOM、题号、题型、答案、解析、难度系数、知识点、解析器版本和质量告警。

### REQ-005 难度系数双轨

系统必须原样保存来源难度系数，并转换为内部难度提示。`0.85` 应解释为偏基础/较易，不得直接作为高难度证据写入草稿正文或分类提示。

### REQ-006 单题渲染

系统必须把每道来源题独立渲染为 PDF 和 PNG。远程图片必须先本地化；PNG 必须通过非空检查；PDF 必须可打开后才允许提交 MinerU。

### REQ-007 File Bridge

渲染成功后，系统必须为单题 PDF 创建或复用 `files` 记录，并创建或复用对应 `processing_tasks`。不得新增另一套 MinerU 文件表或任务状态机。

### REQ-008 MinerU 复用

系统必须复用现有 MinerU 提交、轮询、归一化和产物存储逻辑，保留 `OcrBlock`、`ParsedPage`、`full.md` 等现有溯源能力。

### REQ-009 单题草稿构建

组卷网单题路径的 split 阶段必须使用专用 single-question draft builder，根据单题 MinerU Markdown 和来源答案解析创建一个 `QuestionDraft`。不得调用通用 LLM splitter 再判断题目边界。

### REQ-010 来源关联

系统必须能从来源题追溯到渲染产物、`File`、`ProcessingTask`、`QuestionDraft` 和发布后的 `Question`，也必须能从审核草稿或正式题反查来源试卷 URL 和单题截图。

### REQ-011 审核展示

审核页必须展示单题 PNG、Markdown/草稿字段、来源题型、来源难度系数、转换后的难度提示、详细知识点、来源试卷 URL 和当前处理状态。

### REQ-012 单题重试

系统必须支持按单题从 `parse`、`render`、`mineru`、`draft`、`classify` 中指定阶段重试。重试不得删除 raw HTML，且必须让旧 render/link 可追溯或标记为 superseded。

### REQ-013 合规边界

采集逻辑必须低频、可限制数量，并在遇到登录、验证码、付费或访问限制时标记 `blocked`，不得尝试绕过。

### REQ-014 可测试性

自动化测试不得访问真实组卷网站点。所有解析、渲染、导入、重试、跳过、分类上下文和审核预览测试必须可通过本地 fixture 或 mock 运行。

## 验收标准

- [ ] 输入 1 个详情页 URL 后，系统创建导入批次并缓存详情页 HTML。
- [ ] 输入 1 个列表页 URL 后，系统能识别详情页链接并按 `limit_per_page` 限制处理数量。
- [ ] 重复导入同一详情页时，默认跳过已存在试卷和题目，不重复创建草稿。
- [ ] 至少 50 道 fixture 来源题可完成 HTML 解析，题干 DOM、题号、题型、难度系数、知识点字段可检查。
- [ ] `0.85 -> 基础`、`0.65 -> 中等`、`0.40 -> 拔高` 的难度提示映射有单元测试覆盖。
- [ ] 每道成功解析的题都有独立 PDF 和 PNG，空白 PNG 不会提交 MinerU。
- [ ] 每道成功 MinerU 的单题 PDF 只生成一个 `QuestionDraft`。
- [ ] 组卷网路径不调用通用 LLM splitter 判断题目边界。
- [ ] 审核页能展示单题 PNG、MinerU Markdown、来源难度系数、难度提示、知识点和来源 URL。
- [ ] 发布后可从正式 `questions` 反查来源试卷、来源题、render、File、ProcessingTask 和草稿。
- [ ] 任一道失败题可从 render 或 MinerU 阶段单独重试，不影响同批次其他题。
- [ ] 自动化测试全程不访问真实组卷网站点。
- [ ] 真实站点 E2E 只允许人工触发，最多 3 张试卷，`delay_ms >= 5000`，并输出可读报告。

## 约束

- 后端继续使用 FastAPI、SQLAlchemy、Alembic、PostgreSQL、Celery。
- 前端继续使用现有 Next.js 导入中心、审核页和 API client 风格。
- 新增表必须带 `tenant_id`，查询不能依赖跨表 join 才能隔离租户。
- 高频查询字段必须升列，不把所有状态和 hash 放进 JSONB。
- 来源 HTML、渲染文件、MinerU 产物都必须保留可回放路径。
- 所有新接口沿用 `/api/v1` 前缀和现有业务错误响应。

## 默认 MVP 决策

MVP 只要求 URL 导入、fixture/fake collector 和后端可验证闭环。浏览器 payload 入口保留 API 设计和数据模型兼容，但不作为第一阶段必须交付；这样可以先把来源表、单题渲染、File Bridge、MinerU 和审核链路跑通。

## 待确认问题

- 浏览器 payload 入口是否必须进入 MVP？推荐答案：不进入 MVP，只保留接口设计，等 URL/fixture 闭环稳定后作为第二阶段补齐。
