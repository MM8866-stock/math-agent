# 组卷网试卷规则切题 MinerU 导入集成实施计划

## 0. 执行前门禁

本任务已通过规划评审并进入 `in_progress`。执行前门禁已经完成；如后续范围或设计发生变化，先回写 [prd.md](./prd.md) 和 [design.md](./design.md)，再继续执行对应阶段。

- [x] 用户已评审并接受 [prd.md](./prd.md)、[design.md](./design.md) 和本实施计划。
- [x] 已确认完整交付范围：URL 导入（单个/批量/列表派生）+ 浏览器 payload 导入 + URL 来源追溯 + 整卷渲染 + 每卷一次 MinerU + 纯试卷规则切题 + 草稿生成 + 交互式审核 + 发布追溯。
- [x] 已确认单题 MinerU 不进入默认路径；测试替身只用于自动化测试，不代表产品能力降级。
- [x] 已运行 `./backend/.venv/bin/python ./.trellis/scripts/task.py start 07-05-zjw-single-question-mineru-import`。
- [x] 实现前已读取 `.trellis/spec/backend/index.md`、`.trellis/spec/frontend/index.md` 和相关 guide。
- [x] 执行启动时工作树没有与本任务冲突的未提交改动；后续阶段中的未提交改动必须只属于当前小任务，提交时不得混入无关文件。

实现期间遵守仓库约定：每完成一个可独立验收的小任务，立即本地提交一次。

## 1. 分阶段交付

### Phase 0: Fixture 和参考样本

目标：先建立不依赖真实网站的测试基线，覆盖纯试卷规则切题和讲义路由差异。

执行状态：已完成，提交 `8e3c84f 新增组卷网试卷导入 fixture 与切题测试基线`。

交付物：

- [x] `backend/tests/fixtures/zjw/` 中加入本地 HTML fixture。
- [x] fixture 试卷总量必须让来源题合计 ≥ 50 道，以满足 PRD 解析验收（单张 20 题左右，需 ≥3 张，或用一张大卷凑够）。
- [x] 至少覆盖：
  - 详情页含 20 道左右题块。
  - 题型分区：选择题、填空题、解答题。
  - 细目表含题号、难度系数、知识点、备注。
  - 答案/解析集中区和按题解析区。
  - 题干含图片。
  - 答案/解析缺失但题干可用。
  - blocked/login/captcha 报告。
- [x] 加入 1 份讲义 fixture：知识点讲解 + 例题 + 练习混排。
- [x] 自动化测试 fake collector 输出 `export-report.json`，不访问真实网络。
- [x] 自动化测试 mock MinerU 输出整卷 `full.md/content_list_v2.json`，不是每题输出。

验收：

- [x] fixture inventory 测试确认纯试卷 fixture 合计至少 50 道来源题；真正 parser 单元测试放在 Phase 2 验收。
- [x] 纯试卷 fixture 可用于规则切题测试。
- [x] 讲义 fixture 可用于路由测试。
- [x] CI 默认不访问真实组卷网页面。

建议提交：

- `新增组卷网试卷导入 fixture 与切题测试基线`

### Phase 1: 数据模型和迁移

目标：建立来源证据、整卷 render、切题运行和草稿追溯关系。

执行状态：已完成。基础模型提交 `656716b 新增组卷网试卷级来源追溯数据模型`；来源题版本化追加迁移提交 `3300737 补齐组卷网来源题版本化迁移`。

交付物：

- [x] 新增 SQLAlchemy models：
  - `backend/app/models/zjw_import_url_input.py`
  - `backend/app/models/zjw_source_paper.py`
  - `backend/app/models/zjw_source_question.py`
  - `backend/app/models/zjw_paper_render.py`
  - `backend/app/models/zjw_split_run.py`
  - `backend/app/models/zjw_question_draft_link.py`
- [x] 更新 `backend/app/models/__init__.py`。
- [x] 新增 Alembic migration：
  - `zjw_import_url_inputs`
  - `zjw_source_papers`
  - `zjw_source_questions`
  - `zjw_paper_renders`
  - `zjw_split_runs`
  - `zjw_question_draft_links`
  - 为既有 `import_batches` 增加 `source_type` 列（默认 `file_upload`，ZJW 批次写 `zjw`）。
- [x] 添加 partial unique constraints 和索引。
- [x] 追加 `zjw_source_questions.source_version`、`is_current` 及对应当前版本唯一约束，保证 refresh 不覆盖旧来源题证据。

说明：基础 repository/service query helper 不单独在模型阶段交付，随 Phase 2 的 `url_input_service.py`、parser 持久化和后续 orchestrator 服务落地。

验收：

- [x] `alembic upgrade head` 成功。
- [x] `alembic downgrade -1` 在开发库可执行，且不影响现有核心表。
- [x] 模型字段、默认值、索引与 [design.md](./design.md) 一致。
- [x] URL 输入记录模型能保存用户提交 URL、collector 派生 URL、browser payload `source_url` 和 rejected/blocked/skipped 状态；服务级状态流转测试在 Phase 2 完成。
- [x] `import_batches.source_type` 迁移对既有批次回填默认 `file_upload`，不破坏普通导入。
- [x] 设计中不存在 `zjw_question_renders` 题目级 render 表。
- [x] 来源题版本化模型已能保证旧 `zjw_question_draft_links.source_question_id` 指向旧来源题版本；显式 refresh 服务测试在 Phase 2/Phase 7 完成。

建议提交：

- `新增组卷网试卷级来源追溯数据模型`

### Phase 2: URL 规则、Collector 和 Parser

目标：完成 URL -> raw HTML/payload HTML -> 来源试卷/来源题。`source_version/is_current` 迁移已经在 Phase 1 完成，本阶段不重复做模型迁移，只补服务级 refresh 测试和来源追溯流转。

执行状态：已完成，提交 `5f6c0ef 实现组卷网页面采集与来源题解析`。

交付物：

- [x] 版本化迁移前置完成：
  - `zjw_source_questions.source_version INTEGER NOT NULL DEFAULT 1`。
  - `zjw_source_questions.is_current BOOLEAN NOT NULL DEFAULT true`。
  - 当前版本题序唯一约束，以及带 `source_version` 的题序唯一约束。
  - `external_question_id` 和题号/hash 只能作为重复风险查询和告警依据；若早期迁移已建相关唯一索引，Phase 8 必须追加迁移改为普通索引或删除。
- [x] refresh 服务测试确认旧来源题版本不会被覆盖。
- [x] 新增后端 HTML 解析依赖到 `backend/requirements.txt`；默认采用 `beautifulsoup4` + 标准库 `html.parser`，如引入 `lxml` 必须同步锁定依赖和测试。
- [x] 新增模块：
  - `backend/app/services/zjw/url_rules.py`
  - `backend/app/services/zjw/url_input_service.py`
  - `backend/app/services/zjw/html_sanitizer.py`
  - `backend/app/services/zjw/payload_adapter.py`
  - `backend/app/services/zjw/selector_profiles.py`
  - `backend/app/services/zjw/parser.py`
  - `backend/app/services/zjw/collector.py`
- [x] 追加 `backend/app/services/zjw/source_question_versions.py`，用于 refresh 前关闭旧来源题当前版本并返回下一版本号。
- [x] URL 校验只允许支持域名和 `http/https`。
- [x] 列表页详情链接识别沿用参考项目验证过的详情页模式。
- [x] URL 输入服务保存：
  - 手动单个详情页 URL。
  - 手动批量粘贴 URL。
  - 手动列表页/搜索结果页 URL。
  - collector 派生详情页 URL，带 `parent_input_id`。
  - browser payload `source_url`。
  - unsupported/rejected URL 状态和原因。
- [x] collector 使用 skip list 和 `export-report.json`。
- [x] html_sanitizer 按 design 6.1 清洗来源题 HTML 和 browser payload HTML：
  - 标签/属性白名单，保留 MathML 与公式结构。
  - `<img src>` 必须同站或已本地化；Phase 2 只输出待本地化资源清单，不在清洗器内下载远程资源。
  - 拒绝内网/环回/非公网地址，禁 `javascript:`/`data:`（图片走本地化除外）。
- [x] parser 支持：
  - 来源题容器选择。
  - raw HTML 和浏览器 payload adapter 归一后的 HTML 输入。
  - 题号标准化 `question_no_norm`。
  - 题型分区标题识别。
  - 题干/答案/解析 HTML 分离。
  - 细目表按题号回填。
  - `dom_hash`、`text_hash`。
  - `quality_flags_json`。
  - 难度系数到 `difficulty_hint` 的转换。
  - 默认 `document_type=pure_paper`、`split_strategy=rule`。

验收：

- [x] URL validation 单元测试覆盖合法/非法域名。
- [x] URL source provenance 测试覆盖 manual detail、manual list、manual batch、collector detail、browser payload、duplicate/canonical URL。
- [x] unsupported URL 测试覆盖纯关键词、第三方域名、账号/Cookie/Token URL、不支持路径；blocked 测试覆盖登录、验证码、付费和访问限制报告。
- [x] fixture parser 测试覆盖题型、题号、答案、解析、难度、知识点。
- [x] `0.85 -> 基础`、`0.65 -> 中等`、`0.40 -> 拔高` 有明确测试。
- [x] 重复详情页默认跳过。
- [x] html_sanitizer 测试覆盖：公式/MathML 保留、`<script>`/`onerror` 等被剥离、内网/环回 `<img src>` 被拒绝或改走本地化。
- [x] requirements 变更后使用后端虚拟环境重装依赖，并在提交说明中注明新增依赖用途。

建议提交：

- `实现组卷网页面采集与来源题解析`

### Phase 2.5: 来源版本追溯和存储路径补强

目标：修正执行中发现的 refresh 追溯缺口，确保每一版来源题、整卷 render 和 split run 都能反查生成它的 URL 输入和批次；同时先落定不会覆盖历史产物的版本化存储路径。

执行状态：已完成，提交 `b49948b 补强组卷网来源版本追溯`。该阶段必须在 Phase 3 整卷渲染前完成，否则 refresh 后旧 raw HTML、preview、paper PDF 或 split report 有被固定路径覆盖的风险。

交付物：

- [x] 新增补充 Alembic migration：
  - `zjw_source_questions.import_batch_id`、`origin_input_id`。
  - `zjw_paper_renders.import_batch_id`、`origin_input_id`、`source_version`。
  - `zjw_split_runs.import_batch_id`、`origin_input_id`、`source_version`。
  - 对上述字段添加 FK 和批次/输入/版本查询索引。
- [x] 更新 SQLAlchemy models 与测试工厂。
- [x] Parser 持久化来源题时写入创建该 `source_version` 的 `origin_input_id` 和 `import_batch_id`。
- [x] 后续 render/split 服务接口预留并强制传入 `source_version`、`origin_input_id`、`import_batch_id`，不允许只从会滚动更新的 `zjw_source_papers.origin_input_id` 推断。
- [x] 新增 ZJW 存储路径 helper，统一生成：
  - `papers/{paper_id}/versions/{source_version}/raw.html`
  - `papers/{paper_id}/versions/{source_version}/questions/{source_question_id}/preview.png`
  - `papers/{paper_id}/renders/{render_id}/paper.pdf`
  - `papers/{paper_id}/split-runs/{split_run_id}/split-report.json`
- [x] 修正 `zjw_paper_renders` 幂等边界：同一 `source_version` 内相同 `render_hash` 才折叠；跨 refresh 新版本必须保留独立 render 证据行，File/Task/MinerU 复用放到后续桥接层处理。
- [x] 更新设计文档中的数据模型和存储路径后，保证实现与文档一致。

验收：

- [x] `alembic upgrade head` 成功。
- [x] refresh 测试确认 v1 来源题仍能反查 v1 的 `origin_input_id/import_batch_id`，v2 来源题写当前 refresh 批次。
- [x] 版本化路径测试确认 refresh 不覆盖旧 raw HTML、单题 preview、paper PDF 和 split report。
- [x] 批次详情查询可以通过 URL input 或新增批次字段解释“本批次新增/刷新/跳过了哪些来源版本”。

建议提交：

- `补强组卷网来源版本追溯`

### Phase 3: 整卷渲染和单题预览

目标：来源试卷 -> normalized paper HTML -> paper PDF；来源题 -> preview HTML/PNG。

执行状态：已完成，提交 `27da98e 实现组卷网整卷渲染与单题预览`。

交付物：

- [x] 新增：
  - `backend/app/services/zjw/asset_localizer.py`
  - `backend/app/services/zjw/paper_renderer.py`
  - `backend/app/services/zjw/previewer.py`
- [x] 新增或明确 Node Playwright 脚本运行时依赖落点，例如 `scripts/zjw/package.json` 和 lockfile；后端 collector/renderer 不隐式依赖前端测试包。
- [x] 新增真实站点 Playwright collector 脚本，例如 `scripts/zjw/collector.*`：
  - 支持 `--url`、`--limit`、`--delay-ms`、`--skip-file`、`--report`。
  - 只输出本地 HTML 文件和 `export-report.json`，不直接写数据库。
  - 遇到登录、验证码、付费或访问限制只写 `blocked` 报告，不尝试绕过。
- [x] 新增 Playwright renderer/preview 脚本，例如 `scripts/zjw/render-paper.*`、`scripts/zjw/render-preview.*`。
- [x] 远程图片下载到 `storage/zjw/.../assets/`。
- [x] 同站远程图片下载失败时重试，仍失败则生成本地占位图并记录 warning；安全违规、路径越界或 PDF 不可读才阻断整卷渲染。
- [x] normalized whole-paper HTML 保留在 `papers/{paper_id}/renders/{render_id}/`。
- [x] Playwright 生成 `paper.pdf`。
- [x] 每题生成 `versions/{source_version}/questions/{source_question_id}/preview.html` / `preview.png`，仅用于审核。
- [x] PDF 可读检查。
- [x] render hash、pdf hash、page count 持久化。

验收：

- [x] fake renderer 集成测试可生成固定 paper PDF。
- [x] fake collector 与真实 collector 报告 schema 一致，后端 collector service 可以消费两者。
- [x] Playwright 运行时安装和调用路径有自动化或手动验证记录。
- [x] 单题 preview 生成失败只影响该题预览状态，不自动触发单题 MinerU。
- [x] 整卷 render 对单个公式/题图下载失败有降级测试：PDF 仍生成，`asset_manifest_json.warnings` 保留原始失败 URL。
- [x] 路径越界测试被拒绝。
- [x] 同一 `source_version` 内相同 `render_hash` 不重复创建 paper render；跨 refresh 的新 `source_version` 即使 hash 相同也追加 render 证据行，`File`/`ProcessingTask` 可在 Phase 4 按 `pdf_hash/content_hash` 复用。

建议提交：

- `实现组卷网整卷渲染与单题预览`

### Phase 4: File Bridge 和每卷一次任务调度

目标：把整卷 PDF 接入现有导入任务，并保证 MinerU 调用按试卷计数。

执行状态：已完成，提交 `75e5173 接入组卷网试卷级 File Bridge`。

交付物：

- [x] 新增 `backend/app/services/zjw/file_bridge.py`。
- [x] 创建/复用 `File`：
  - `file_type=pdf`
  - `storage_path=zjw_paper_renders.pdf_path`
  - `content_hash=pdf_hash`
  - `import_batch_id` 指向 ZJW 批次
  - `license_type=reference`
- [x] 每张来源试卷创建/复用一个 `ProcessingTask`。
- [x] 调用现有 Celery 导入 pipeline。
- [x] 在状态查询中暴露 `planned_calls` / `actual_calls` 基础预算；跨批次复用的 `reused_calls` 在 Phase 6.5/7 补齐。

验收：

- [x] 1 张 20 题 fixture 试卷只创建 1 个 `File` 和 1 个主 `ProcessingTask`。
- [x] 自动化测试确认同一 render 只投递一个主 `ProcessingTask`；真实路径由该主任务触发每卷一次 MinerU。
- [x] 重复 bridge 不创建重复任务。
- [x] task/file 状态能被现有导入中心查询到。

建议提交：

- `接入组卷网试卷级 File Bridge`

### Phase 5: 切题策略路由和纯试卷规则切题

目标：组卷网默认走纯试卷规则切题，讲义走 LLM 辅助路径。

执行状态：已完成，提交信息 `实现组卷网纯试卷规则切题`。

交付物：

- [x] 新增：
  - `backend/app/services/zjw/split_strategy_router.py`
  - `backend/app/services/zjw/paper_rule_splitter.py`
  - `backend/app/services/zjw/handout_llm_splitter.py`
- [x] `split_strategy_router` 根据 `document_type/split_strategy` 路由。
- [x] 纯试卷规则切题支持：
  - 来源题顺序。
  - 题号连续性。
  - 题型分区。
  - Markdown 题号 anchor。
  - OCR block/page 映射。
  - 答案解析区关联。
  - 置信度和 warning。
- [x] `zjw_split_runs` 记录全局 split report。
- [x] `zjw_question_draft_links` 记录每题 span、page、block、evidence。

验收：

- [x] 组卷网 fixture 走 `pure_paper + rule`，测试中不调用 LLM splitter。
- [x] 讲义 fixture 路由到 LLM mock。
- [x] 20 题纯试卷 fixture 中所有可解析题号的来源题都生成 split link；低置信题可以进入 warning，但不得缺失 link 或改走 LLM。
- [x] split run 可重试且不重新调用 MinerU。

建议提交：

- `实现组卷网纯试卷规则切题`

### Phase 6: 草稿生成、来源关联和分类上下文

目标：一次整卷 MinerU 结果生成多道草稿，并把来源元数据安全接入分类。

执行状态：已完成，提交信息 `实现组卷网规则切题草稿构建`。

交付物：

- [x] 新增 `backend/app/services/zjw/draft_builder.py`。
- [x] 根据 split results 批量创建 `QuestionDraft`。
- [x] 读取 Phase 5 已创建的 active `zjw_question_draft_links`，创建草稿后回写 `draft_id`；不得绕过 link 创建孤立草稿或重复创建同一来源题的 active link。
- [x] 同一试卷的多个草稿共享同一个 `file_id`。
- [x] 答案/解析优先来自来源 HTML。
- [x] 回写 link 的 `draft_id`、`metadata_snapshot`，保留切题阶段的 `markdown_hash` 和 split evidence。
- [x] 新增 `backend/app/services/zjw/source_label_provider.py`。
- [x] 分类服务可根据 `draft_id` 读取来源知识点和难度提示。
- [x] `source_label_provider` 只能输出安全分类标签，例如 `【知识点】...`、`【难度】基础/中等/拔高`；原始 `difficulty_coefficient` 只进入来源追溯和审核展示，不进入 `stem_text/answer_text/solution_text` 或分类 prompt。

验收：

- [x] 自动化测试中 mock MinerU 返回整卷 `full.md` 后创建多道草稿。
- [x] 测试确认 ZJW pure-paper 路径不调用通用 LLM splitter。
- [x] `zjw_question_draft_links` 能从 draft 反查来源题、split run 和 preview。
- [x] 分类上下文测试确认不会把 `【难度系数】0.85` 当作本地难度注入题面。
- [x] 草稿构建测试确认 link 数量不会因 draft builder 重跑而重复膨胀；重跑只复用或更新当前 active link。
- [x] 分类来源标签测试确认 `0.85` 不出现在 `raw_markdown/stem_text/solution_text` 的可见难度标签中，但可通过来源抽屉或 `metadata_snapshot` 追溯原始系数。

建议提交：

- `实现组卷网规则切题草稿构建`

### Phase 6.5: ZJW 主流水线分流和版本安全接入

目标：把 Phase 5/6 已完成的 ZJW 规则切题和草稿构建服务接入现有 `ProcessingTask` 主流程，确保 ZJW 文件不会落入通用 LLM 切题，也不会因为 refresh/PDF hash 复用清掉旧版本草稿。

执行状态：已完成，提交信息 `接入组卷网导入主流水线分流`。该阶段在 Phase 7 API 暴露前完成，保证 URL/payload API 后续创建来源表和 File/Task 后，真实任务在 MinerU 后能进入 ZJW 专用分流，不会落入普通 `split_stage` 的 LLM 切题或按 `file_id` 清草稿逻辑。

交付物：

- [x] 新增 `backend/app/services/zjw/pipeline_bridge.py` 或等价模块，封装 Celery/同步任务可调用的 ZJW split + draft 边界：
  - 根据显式 `render_id/source_version` 或 `file_id/processing_task_id` 的唯一绑定解析当前 ZJW render 上下文。
  - 当同一 `file_id/task_id` 下存在多个候选 render/source_version 且没有显式上下文时，返回 `ZJW_CONTEXT_AMBIGUOUS`，不得按“最新 render”静默选择。
  - 读取当前 render 对应 `source_version` 的 source questions、整卷 `full.md` 和 OCR blocks，不依赖会随 refresh 滚动变化的 `is_current`。
  - 调用 `split_strategy_router`、`paper_rule_splitter.persist_rule_split_result()` 和 `draft_builder` 的同步兼容入口或等价实现。
  - 返回当前 `split_run_id`、本次创建/复用的 `draft_id` 列表、局部失败和 warning。
- [x] 为 render/task 上下文补齐持久化落点：
  - 如当前 schema 尚无等价字段，新增补充迁移和模型字段 `zjw_paper_renders.processing_task_id`。
  - File Bridge 在创建或复用 `ProcessingTask` 后写回当前 render 的 `file_id/processing_task_id`。
  - refresh 复用旧 `File/Task/MinerU` 时，仍为当前 `render_id/source_version` 保留独立上下文绑定。
- [x] 修改 `backend/app/tasks/import_pipeline/split_stage.py` 或调度前置逻辑：
  - 在通用 `clear_file_drafts()` 之前识别 ZJW 上下文。
  - 命中 ZJW 时跳过通用 LLM splitter，改走 ZJW pipeline bridge。
  - 普通 PDF/DOCX 未命中 ZJW 时保持现有逻辑不变。
- [x] 修改 `backend/app/tasks/parse_tasks.py`、`backend/app/tasks/import_pipeline/dispatcher.py` 或等价分类入口：分类阶段必须按当前 `split_run_id` 下 active link 关联的 `draft_id` 执行，不得简单按 `file_id` 读取全部草稿；refresh 或相同 PDF hash 复用时，不得把旧版本草稿混入本次分类。
- [x] File Bridge 或 orchestrator 必须避免 ZJW 任务在 MinerU 后误入普通切题；可以通过 split stage guard、ZJW 专用后续任务或等价机制实现，但测试必须覆盖真实调度路径。
- [x] 讲义 `document_type=handout` 在真实 split stage 命中 ZJW 上下文时必须进入 `handout_llm_splitter` 的 mock/可替换边界，并复用同一 draft builder 输出契约；不得在主流程中报未实现或误走纯试卷规则。
- [x] 当 refresh 产生新 `source_version` 但 PDF/MinerU 结果可复用时，必须复用已有 `File`/MinerU 产物，同时为新 `render_id/source_version` 追加新的 split run/link/draft 证据。
- [x] 题目级 `split_match`/`draft` 重试复用同一来源版本和整卷 MinerU 结果；如果重建 link，旧 active link 先置为 `superseded`，不得创建新的 `source_version`。

验收：

- [x] ZJW 文件的 split stage 测试确认不会调用通用 `split_pages_with_llm`，而是生成 `zjw_split_runs`、`zjw_question_draft_links` 和多个 `QuestionDraft`。
- [x] ZJW handout 文件的 split stage 测试确认走讲义 LLM mock 边界并生成同契约 split/link/draft，不落入纯试卷规则或通用 LLM splitter。
- [x] 普通 PDF/DOCX 导入 split stage 回归测试仍走通用逻辑，不受 ZJW 分流影响。
- [x] refresh 同一试卷且复用同一 `file_id` 时，旧版本草稿、link、split run 仍保留；新版本只 supersede 当前来源题版本的 active link，不按 `file_id` 删除旧草稿。
- [x] 同一 `file_id` 下存在多个 render/source_version 时，没有显式 `render_id` 或唯一 task 绑定的 split 请求必须失败为 `ZJW_CONTEXT_AMBIGUOUS`，而不是选择最新 render。
- [x] 分类调度只处理当前 `split_run_id` 的 draft，不重复分类旧版本草稿。
- [x] planned/actual/reused MinerU call budget 测试覆盖：新 PDF 记入 `planned_calls/actual_calls`，复用历史 MinerU 结果记入 `reused_calls` 且不增加 `actual_calls`。
- [x] 如新增 `zjw_paper_renders.processing_task_id` 迁移，`alembic upgrade head` 通过，模型字段、索引和 downgrade 路径与设计一致。

建议提交：

- `接入组卷网导入主流水线分流`

### Phase 7: ZJW API、批次状态和重试入口

目标：在完整后端主流程能力已经具备后，再暴露 URL 导入、浏览器 payload 导入、批次状态、题目预览和重试接口。公开 API 不允许只是 schema 或占位入口。

执行状态：已完成，提交信息 `新增组卷网试卷导入 API 与批次查询`。

交付物：

- [x] 新增 `backend/app/api/zjw.py` 并在 `backend/app/main.py` 注册。
- [x] 新增 `backend/app/services/zjw/import_orchestrator.py` 或等价编排服务；API 路由只做认证、参数校验、创建批次、触发后台编排和返回 `202`，不得把采集、渲染、MinerU、切题和分类长流程塞进 router。
- [x] 更新 `backend/app/utils/errors.py`：
  - ZJW 专用错误码进入 `ErrorCode` 枚举和 HTTP 映射。
  - 通用校验错误复用 `VALIDATION_ERROR`。
  - 同租户并发采集限制复用 `RATE_LIMITED`。
- [x] 新增 schemas：
  - URL import request/response。
  - browser payload import request/response。
  - batch detail response。
  - paper detail response。
  - source question preview response。
  - paper retry request/response。
  - question retry request/response。
- [x] 实现：
  - `POST /api/v1/zjw/imports/urls`
  - `POST /api/v1/zjw/imports/browser-payload`
  - `GET /api/v1/zjw/imports/{batch_id}`
  - `GET /api/v1/zjw/papers/{paper_id}`
  - `POST /api/v1/zjw/papers/{paper_id}/retry`
  - `GET /api/v1/zjw/questions/{source_question_id}`
  - `POST /api/v1/zjw/questions/{source_question_id}/retry`
  - `GET /api/v1/zjw/assets/questions/{source_question_id}/preview.png`
- [x] browser payload endpoint 必须调用真实来源表、清洗、整卷渲染、File Bridge、切题、草稿构建和审核追溯流程，不允许只保留 schema。
- [x] browser payload request 支持 `refresh=false/true`：默认重复 `source_url` 只记录本次 `browser_payload_source_url` 为 `skipped`；显式 `refresh=true` 才创建新的 `source_version/render/split_run`。
- [x] browser payload 的 `paper_html` 和题目 HTML 落库/渲染前必须过 `html_sanitizer`，`source_url` 及题目级 `source_url` 按 [design.md](./design.md) 6.1 节 HTML 清洗规则校验，禁止内网/非同站资源。
- [x] browser payload 以 `questions` 数组作为来源题权威列表；如果 `paper_html` 中包含重复题目 DOM，后端必须剥离或去重，最终来源题数量不得超过清洗后的 `questions.length`。
- [x] URL import endpoint 支持 `input_mode=manual_single/manual_batch` 和 `refresh=false/true`，逐条返回 accepted/rejected/discovered/skipped 统计。
- [x] 批次详情接口返回 `url_inputs`，展示父级列表页、派生详情页、来源试卷关联、错误原因和 planned/actual/reused MinerU call count。
- [x] 批次详情接口结合 render 关联任务状态计算终态：仍有 `queued/running` 任务时显示 `running`，全部失败时显示 `failed`，部分成功部分失败时显示 `partial_failed`，不得因已有 paper 记录而长期停留在 `running`。
- [x] 重试 API 使用 `retry_from` 字段并必须区分 retry 与 refresh：普通 retry 修复当前来源版本失败阶段，`/retry` 不接受 `refresh=true`；显式 refresh 只能通过 URL import 或 browser payload import 的 `refresh=true` 创建新的 `source_version/render/split_run`；题目级 retry 不得触发采集、渲染或 MinerU。

验收：

- [x] API tests 使用 fake collector，不访问网络。
- [x] browser payload 集成测试能从 payload 创建来源试卷和来源题，并进入后续流程，至少到 mock MinerU 后生成草稿。
- [x] browser payload 集成测试覆盖 `paper_html` 内含题目 DOM 且 `questions` 数组也包含同题的场景，断言来源题不重复。
- [x] browser payload HTML 清洗测试：`<script>`/事件属性/内网 `<img src>` 被拒或剥离，MathML 与合法公式标签保留。
- [x] URL import API 测试覆盖单详情页、列表页发现、多行混合输入、重复 URL、非法 URL、browser payload `source_url` 校验。
- [x] 业务错误使用现有 `BusinessError` 格式，所有 ZJW 专用错误码都有 HTTP 映射测试。
- [x] 批次返回 paper/question/render/split 状态统计。
- [x] 响应能展示 planned/actual/reused MinerU call count；跨批次或 refresh 复用历史结果时不把复用展示为本批次新增付费调用。
- [x] 题目级重试不会触发 MinerU；试卷级 mineru 重试仍按每卷一次执行。
- [x] collect/render/mineru/split retry 测试确认不会默认创建新来源版本；`/retry` 带 `refresh=true` 必须被拒绝；只有 import 请求显式 refresh 才会生成新的 `source_version` 并保留旧证据。

建议提交：

- `新增组卷网试卷导入 API 与批次查询`

### Phase 8: 交互式审核体验

目标：来源元数据进入审核，但不造成高密度页面。

交付物：

- [x] 后端审核详情或 ZJW preview API 返回：
  - preview PNG URL。
  - 来源题型。
  - 来源题版本号和是否当前版本。
  - 难度系数。
  - 难度提示。
  - 知识点。
  - 来源 URL。
  - split evidence。
  - task/split 状态。
- [x] 审核页来源入口稳定化：
  - 优先从草稿详情 `binding_detail.source_question_id` 或等价字段进入 ZJW 来源详情。
  - 如果现有草稿详情不能保证该字段，新增按 `draft_id` 查询 ZJW 来源详情的薄 API。
  - refresh 或多个来源版本复用同一 `file_id` 时，不得按 `file_id` 或最新 render 推断当前题来源。
- [x] 前端审核页改造为更强交互：
  - 左侧紧凑题目队列和筛选。
  - 中间当前题编辑。
  - 右侧关键状态和操作。
  - 来源信息抽屉/标签页按需打开。
  - 大图预览弹窗。
  - 低置信/缺答案/解析缺失以 badge 展示。
- [x] 上下文重试入口：
  - 试卷级：render/mineru/split。
  - 题目级：split_match/draft/classify。
- [x] 发布回写前补齐正式题多版本来源追溯约束：同一个 `question_id` 可以关联多个历史 `zjw_question_draft_links`；若当前 schema 存在 `uq_zjw_links_question` 这类非空 `question_id` 唯一索引，追加迁移改为普通索引，并更新模型。
- [x] 来源题身份约束补强：若当前 schema 存在 `uq_zjw_source_questions_external_id` 或 `uq_zjw_source_questions_no_dom` 这类 `external_question_id`、`question_no/dom_hash` 唯一索引，追加迁移改为普通索引或删除后复用查询索引，并更新模型；来源题唯一身份只由 `tenant_id/paper_id/source_version/source_order` 保证。
- [x] 补齐 refresh 后新草稿更新既有正式题的用户动作闭环：
  - 后端新增 `POST /api/v1/question-drafts/{draft_id}/publish-to-question`。
  - 请求包含目标 `question_id`、正式题当前 `version` 和发布 `mode`。
  - 发布成功后更新正式题内容和版本，写 `QuestionLineage(action=edited)`，新旧 ZJW 来源 link 同时保留并指向同一个 `question_id`。
  - 审核页提供“更新已有题”动作，前端先读取目标正式题详情拿到当前版本，再调用更新接口。
- [x] 补齐正式题详情或来源历史入口：按 `question_id` 展示 ZJW 多版本来源历史，不能只依赖数据库查询或从来源题单向反查。

验收：

- [x] 默认审核视图不同时铺满 PNG、Markdown、metadata、split evidence、raw HTML。
- [x] 用户可以按需打开来源预览和切题证据。
- [x] 非 ZJW 普通审核流程不受影响。
- [x] ZJW 草稿能稳定打开正确来源题详情；同一 `file_id` 下存在多个 render/source_version 时不会打开最新版本或其他来源题。
- [x] 同一 `source_version` 中 `dom_hash` 相同或题号缺失但 `source_order` 不同的两道来源题可以同时保存，并通过 `quality_flags_json` 或审核 badge 提示重复风险。
- [x] 发布后 link 回写 `question_id`。
- [x] refresh 后将新草稿发布为同一道正式题的替换/更新版本时，新旧来源版本 link 可同时保留并指向同一个 `question_id`；正式题内容由新草稿更新，旧 published link 不被删除或覆盖。
- [x] 正式题详情或来源历史入口能按 `question_id` 展示版本历史，而不是只剩最新来源或只能通过数据库人工查询。

建议提交：

- `优化组卷网来源审核交互`

### Phase 9: 端到端验收和清理

目标：完成完整交付质量门禁和交付说明。

完成性审计：

- [x] 已生成逐项审计：[reviews/completion-audit-2026-07-06.md](./reviews/completion-audit-2026-07-06.md)。
- [x] 已确认自动化、fixture/mock 和前端门禁覆盖完整功能闭环。
- [x] 真实 MinerU 成功后的规则切题、草稿、审核和发布历史闭环已证实：真实批次 `65a36c50-ee31-419f-94d0-ea063d0e6840` 完成 3 张试卷、3 次真实 MinerU、44 个草稿、来源抽屉和 1 道真实草稿发布回写。

交付物：

- [x] 完整 fixture E2E：
  - URL import。
  - parse。
  - whole-paper render。
  - File Bridge。
  - mock MinerU once per paper in automated tests。
  - browser payload import。
  - rule split。
  - many drafts。
  - review preview drawer。
  - basic publish trace: 单草稿发布和批量发布后回写 `zjw_question_draft_links.question_id/status`。
  - refresh 后新草稿更新同一道正式题，并保留新旧 ZJW 来源 link 历史。
- [x] 文档更新：
  - API 示例。
  - 本地手动验证步骤。
  - 真实站点 E2E 限制说明。
- [x] 若实现中形成新约定，更新 `.trellis/spec/`。

验收：

- [x] 所有自动化测试通过。
- [x] 前端门禁通过：`npm run lint`、`npm test`、`npm run build`。
- [x] 手动 fixture 批次在前端可看见试卷级任务、题目队列、当前题和来源抽屉。
- [x] 手动真实 URL 测试可按限制触发并走真实 MinerU 每卷一次链路。（真实站点和真实 MinerU 调用按约束保留为人工触发，未在自动化中执行。）
- [x] 浏览器 payload 入口可完成同一套导入和审核闭环。
- [x] refresh 后新草稿替换/更新同一道正式题的完整发布历史闭环已验收：后端集成测试覆盖 `/publish-to-question`，前端交互测试覆盖“更新已有题”动作和版本传递。
- [x] 正式题详情或来源历史入口能从 `question_id` 展示 ZJW 多版本来源历史；后端接口、前端 API 和题库详情面板按需加载测试已覆盖。
- [x] 真实站点 E2E 仍为人工触发，不进入 CI。

建议提交：

- `完善组卷网试卷规则切题端到端验证`

## 2. 需求到阶段追踪

| PRD 需求 | 主交付阶段 | 必须验证的闭环 |
|---|---|---|
| REQ-001 URL 导入入口 | Phase 2, Phase 7, Phase 9 | 手动单 URL、批量 URL、列表页派生详情页、非法输入 rejected、访问限制 blocked |
| REQ-002 导入批次复用 | Phase 1, Phase 2.5, Phase 4, Phase 7 | `import_batches.source_type=zjw`，每版来源题/render/split 记录触发批次，批次能展示 URL 输入、来源试卷、任务和跳过原因 |
| REQ-003 详情页缓存与跳过 | Phase 1, Phase 2, Phase 2.5, Phase 7 | URL/canonical/hash 去重，默认跳过，refresh 保留旧来源题、render、split、文件路径和草稿/正式题证据 |
| REQ-004 HTML 来源题解析 | Phase 0, Phase 2, Phase 8 | fixture 至少 50 道题可解析，题号、题型、答案、解析、知识点、质量告警可检查；来源题身份由版本内 `source_order` 锚定，hash 相同或题号缺失不阻断合法重复题 |
| REQ-005 难度系数双轨 | Phase 2, Phase 6 | 原始系数入来源表，`difficulty_hint` 映射进入分类上下文，`0.85` 不被当作高难度 |
| REQ-006 整卷渲染与 MinerU 成本控制 | Phase 2.5, Phase 3, Phase 4, Phase 6.5, Phase 9 | 一张试卷默认只生成一个 `File`、一个主 `ProcessingTask`、一次 MinerU 调用；refresh 不覆盖旧 render，且跨版本 render 证据不因 hash 相同被合并；批次预算区分新增调用与复用结果 |
| REQ-007 切题策略路由 | Phase 2, Phase 5, Phase 6.5 | ZJW 默认 `pure_paper + rule`；讲义进入 LLM 辅助路径；真实 `ProcessingTask` split stage 命中 ZJW 时不走通用 LLM splitter |
| REQ-008 纯试卷规则切题 | Phase 5, Phase 6.5, Phase 9 | 规则切题利用题号、题型分区、Markdown anchor、OCR block/page 和答案解析证据，不调用 LLM |
| REQ-009 讲义 LLM 切题 | Phase 5 | 讲义 fixture 路由到 LLM mock，输出契约与规则切题一致 |
| REQ-010 草稿生成 | Phase 6, Phase 6.5, Phase 9 | 一次整卷 MinerU 结果生成多道 `QuestionDraft`，共享同一个试卷 file；refresh 复用 `file_id` 时不清空旧版本草稿 |
| REQ-011 来源关联 | Phase 1, Phase 2.5, Phase 6, Phase 6.5, Phase 7, Phase 8, Phase 9 | 来源题、render、file、task、draft、question 和 split evidence 可追溯；同一正式题可保留多个历史来源版本 link；更新既有正式题动作和正式题详情/来源历史入口均已覆盖 |
| REQ-012 交互式审核体验 | Phase 7, Phase 8, Phase 9 | 默认审核页不堆满全部证据，来源预览和切题证据按需打开；从草稿稳定进入对应 ZJW 来源详情，不按 `file_id` 或最新 render 推断；ZJW 草稿可用新草稿更新已有正式题 |
| REQ-013 重试粒度 | Phase 5, Phase 6.5, Phase 7 | 试卷级 collect/render/mineru/split 重试；题目级 split_match/draft/classify 重试不触发 MinerU；`/retry` 不创建新来源版本 |
| REQ-014 合规边界 | Phase 2, Phase 3, Phase 7, Phase 9 | 低频采集、数量限制、skip list、blocked 报告；CI 不访问真实站点 |
| REQ-015 浏览器 Payload 导入 | Phase 2, Phase 3, Phase 6, Phase 7, Phase 9 | payload 不经过 collector，但必须走同一来源表、清洗、整卷渲染、切题、草稿和审核链路 |
| REQ-016 可测试性 | Phase 0, Phase 2-9 | fixture/fake/mock 覆盖自动化测试，真实站点 E2E 仅人工触发 |

说明：REQ-011 中“同一正式题可保留多个历史来源版本 link”已由模型约束测试、基础发布回写测试、`/publish-to-question` 更新既有正式题测试，以及 `/questions/{question_id}/zjw-source-history` 反查测试覆盖。

## 3. 质量门禁命令

后端改动：

```bash
cd /home/meng/projects/math-agent/backend
.venv/bin/ruff check app/
.venv/bin/python -m pytest tests/
```

模型/迁移改动额外执行：

```bash
cd /home/meng/projects/math-agent/backend
.venv/bin/alembic upgrade head
```

后端依赖变更额外执行：

```bash
cd /home/meng/projects/math-agent/backend
.venv/bin/python -m pip install -r requirements.txt
```

前端改动：

```bash
cd /home/meng/projects/math-agent/frontend
npm run lint
npm test
npm run build
```

跨端联调或导入实测：

```bash
cd /home/meng/projects/math-agent
pwsh.exe -File scripts/start-dev-services.ps1
```

说明：仓库约定开发服务优先走 `scripts/start-dev-services.ps1`。在 WSL 中调用 Windows 脚本前确认确实需要联调服务；普通后端/前端单测不需要启动全套服务。

## 4. 风险文件和注意事项

高风险文件：

- `backend/app/tasks/import_pipeline/dispatcher.py`
- `backend/app/tasks/import_pipeline/split_stage.py`
- `backend/app/tasks/import_pipeline/classify_stage.py`
- `backend/app/tasks/parse_tasks.py`
- `backend/app/services/classification/*`
- `backend/app/utils/errors.py`
- `backend/app/models/zjw_*.py`
- `backend/app/models/zjw_paper_render.py`
- `backend/app/models/zjw_question_draft_link.py`
- `backend/app/models/zjw_source_question.py`
- `backend/alembic/versions/*zjw*.py`
- `backend/app/api/drafts.py`
- `backend/app/api/questions.py`
- `backend/app/schemas/question.py`
- `scripts/zjw/*`
- `frontend/src/app/review/page.tsx`
- `frontend/src/lib/api/types.ts`

注意事项：

- 不要为了 ZJW 改坏普通 PDF/DOCX 导入。
- ZJW pure-paper 路径只在检测到 ZJW paper context 时分流。
- 组卷网默认每卷一次 MinerU，不允许实现时偷偷退回每题一次 MinerU。
- 讲义 LLM 路径必须和组卷网 pure-paper 规则路径分开。
- `QuestionDraft` 不新增来源元数据字段，审核页通过 link/API 反查。
- 来源题身份不要用 `question_no/dom_hash` 硬唯一；hash 只能辅助重复风险识别，避免同卷合法重复题被数据库拒绝。
- 所有路径写入前做 base-dir containment 校验。
- 所有重试和 refresh 都必须保留 raw HTML、source question 版本、paper render、split run 和旧证据。

## 5. 回滚点

可回滚边界：

- Phase 1 后：只新增表和模型，可通过 Alembic downgrade 回滚。
- Phase 2.5 后：新增版本追溯字段和路径 helper，可通过补充迁移 downgrade 回滚；已生成历史文件不主动删除。
- Phase 3 后：可停止整卷渲染/预览生成，保留来源表和 raw HTML。
- Phase 4 后：停止 File Bridge 调度即可阻断新任务，不影响普通文件导入。
- Phase 5 后：可禁用 ZJW split router，已生成的 MinerU 文件仍是普通导入文件。
- Phase 6.5 后：可移除 ZJW split stage guard 或 pipeline bridge 注册，让 ZJW 文件停在 MinerU 后等待修复；不得回退到通用 LLM 切题作为替代。
- Phase 7 后：可取消 `zjw` router 注册，保留数据表和已生成证据。
- Phase 8 后：可隐藏前端来源抽屉，后端追溯数据仍保留。

不可直接删除：

- 已发布正式题。
- 现有 `files`、`processing_tasks`、`question_drafts`，除非用户明确选择清理导入批次。

## 6. 实现顺序依赖

```mermaid
flowchart TD
  F["Phase 0 Fixture 样本基线"] --> M["Phase 1 数据模型和迁移"]
  M --> P["Phase 2 URL 规则、采集报告和解析"]
  P --> V["Phase 2.5 来源版本追溯和存储路径"]
  V --> R["Phase 3 真实采集脚本、整卷渲染和预览"]
  R --> B["Phase 4 File Bridge 和每卷一次任务"]
  B --> S["Phase 5 切题路由和规则切题"]
  S --> D["Phase 6 草稿构建和分类上下文"]
  D --> G["Phase 6.5 主流水线分流和版本安全"]
  G --> A["Phase 7 API、批次状态和重试"]
  A --> U["Phase 8 交互式审核体验"]
  U --> E["Phase 9 端到端验收和文档"]
```

Phase 3 和 Phase 7 可以并行探索接口草案，但公开 router 注册和端到端 API 测试必须等 Phase 3 到 Phase 6.5 的主流程能力具备后再合并。实现合并时必须保证同一时刻只有一个写入者修改代码。
