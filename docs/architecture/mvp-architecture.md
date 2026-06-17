# 题库 MVP 架构方案

> MinerU 远程解析 + LLM 主导切题 + 规则校验兜底 + 坐标回填
>
> 配套文档：[实现细节](题库MVP_实现细节.md)（数据模型、API 规范、状态机、错误码）

---

## 1. MVP 目标与边界

第一版目标：跑通 **文件上传 → 自动解析 → 自动初切 → 草稿审核 → 正式入库 → 检索展示** 的完整闭环。

| 类别 | 范围 |
|------|------|
| 必须实现 | 上传 PDF / 图片 / Word；DOCX 优先走 MinerU 原生解析，失败时可转 PDF 兜底；解析为 Markdown + JSON；自动切题；保存草稿；前端审核；确认入库；关键词检索。 |
| 暂不实现 | 自动组卷、个性化讲义、学生画像、知识图谱、复杂 Agent、多学科完整标签体系。 |
| 质量原则 | 自动化负责初步处理，人工审核兜底；每次人工修正沉淀为规则优化和训练数据。 |

### 1.1 非功能性约束

| 指标 | 目标 |
|------|------|
| 单文件上传上限 | 100 MB / 200 页 |
| 并发上传 | 同一用户最多 3 个并发解析任务 |
| 解析 SLA | 50 页 PDF 从上传到草稿可审核 ≤ 5 分钟（OCR 服务正常时） |
| 可用性 | OCR/LLM 服务不可用时，不崩溃，自动降级到人工审核 |
| 数据隔离 | 所有业务查询必须带 `tenant_id` 条件，禁止跨租户读写 |
| 审计追踪 | 上传、重试、LLM 校正、审核发布、软删除均记录操作者与 `request_id` |
| 备份恢复 | 数据库每日全量备份 + WAL 增量；文件存储开启生命周期与版本保留 |

---

## 2. 端到端数据流

```
文件上传 → 文件预处理(类型校验/DOCX兜底转PDF)
  → MinerU API 解析
  → full.md + content_list_v2.json + model.json
  → OCRResultNormalizer → LLMQuestionSplitter（规则仅做候选锚点/校验）
  → JSONBlockBinder → LLMQuestionCorrector（字段补校或人工触发）
  → question_drafts → 前端人工审核 → questions → 检索展示
```

> **解析引擎选型说明**：经实测对比，选用 MinerU 替代 PaddleOCR-VL。MinerU 原生输出 `full.md`（可读 Markdown）+ `content_list_v2.json`（结构化 block 列表，含公式截图追溯）+ `model.json`（归一化 bbox），不需要自研 OCR→Markdown 转换层。数学公式 LaTeX 准确率高（实测 21 个 equation 全识别），直接满足切题器输入需求。

### 2.1 模块职责

| 模块 | 职责 | 输出 |
|------|------|------|
| MinerU API | 解析 PDF/图片，输出 Markdown + 结构化 JSON + 归一化 bbox。 | `full.md`、`content_list_v2.json`、`model.json`、页面图、公式截图。 |
| OCRResultNormalizer | 将 MinerU 的 `content_list_v2.json` 转换为统一 NormalizedBlock。 | NormalizedBlock[]。 |
| LLMQuestionSplitter | 以 LLM 语义理解为主识别题目边界和字段；题号/选项/答案等规则只作为候选锚点、校验器和 LLM 不可用时的降级草稿。 | QuestionCandidate[]。 |
| JSONBlockBinder | 将题目文本回填到 OCR block，绑定 bbox、题图、公式、表格。 | 带来源证据的候选题。 |
| LLMQuestionCorrector | 对低置信草稿做字段补校和完整性判断，不重新创作题目。 | 严格 JSON schema。 |
| 人工审核 | 修正字段、拆题/合并、确认入库或标记错误。 | 正式 questions 记录。 |

### 2.2 流水线阶段契约

为避免“状态已流转但产物不可复用”，每个流水线阶段必须满足统一的输入、输出、幂等和失败处理契约：

| 阶段 | 输入 | 输出 | 幂等键 | 失败处理 |
|------|------|------|--------|----------|
| upload | multipart 文件 + 元数据 | `files` 记录、原始文件路径 | `Idempotency-Key + file_hash` | 删除未提交的临时文件，返回明确错误码 |
| preprocess | `files.storage_path` | 页数、标准化文件、可选页面图 | `file_id:preprocess:v1` | 保留原文件，标记 `failed_pages` 或文件级失败 |
| parse | 标准化文件 / 页范围 | `parsed_pages.raw_markdown/raw_json` 与资产路径 | `file_id:parse:page_range:v1` | 页级失败写入 `failed_pages`，可进入 `partially_failed` |
| normalize | MinerU JSON | `ocr_blocks` | `file_id:normalize:v1` | 不删除 `parsed_pages`，允许重跑覆盖同版本 blocks |
| split | `raw_markdown + ocr_blocks + rule_anchors` | `question_drafts` | `file_id:split:splitter_version:prompt_version:input_hash` | LLM 失败时生成规则降级草稿并标记低置信，进入人工审核 |
| bind | `question_drafts + ocr_blocks` | `source_block_ids/source_bbox/figures/formulas` | `draft_id:bind:binder_version` | `binding_status=failed/partial`，不阻断审核 |
| llm_correct | 低置信草稿或人工触发草稿 | 校正字段、LLM 审计记录 | `draft_id:llm:prompt_version:input_hash` | `llm_status=failed`，保留原草稿结果 |
| publish | 审核后的草稿 | `questions` + `question_lineage` | `draft_id:publish` | 事务回滚，返回可重试/不可重试错误 |

**阶段实现要求：**
- 所有阶段先检查目标产物是否已存在且版本匹配；存在时直接复用，避免重复调用 MinerU/LLM。
- 同一 `file_id` 的流水线任务串行推进；不同文件可并行处理，受用户并发配额限制。
- `splitter_version`、`binder_version`、`prompt_version` 写入日志和产物元数据，支持后续回归评估。

### 2.3 断点续传与中间产物持久化

每个阶段的输出**必须持久化到数据库或文件存储**，而非仅存在内存或 Celery worker 中：

| 阶段 | 持久化产物 | 存储位置 |
|------|-----------|---------|
| 文件预处理 | 页面图片 (page_x.png) | MinIO / 本地存储 |
| OCR 解析 | raw_markdown, raw_json | parsed_pages 表 + 文件存储 |
| 标准化 | NormalizedBlock[] | ocr_blocks 表 |
| 切题 | QuestionCandidate[] | question_drafts 表 |
| LLM 校正 | 校正后字段 | question_drafts 表（更新） |

**断点续传规则：**
- 任务在任意阶段失败时，已完成的阶段产物保留，不删除。
- `retry` 接口支持 `retry_from` 指定从哪个阶段重新开始，后续阶段复用之前的产物。
- 对于单页级别的失败（如第 23 页 OCR 失败），支持 `page_range` 参数只重试指定页面。

---

## 3. 技术栈

| 模块 | 推荐技术 | 说明 |
|------|----------|------|
| 后端 | FastAPI + Python 3.11+ | 提供上传、任务、审核、题库检索 API。 |
| 异步任务 | Celery + Redis | 解析、切题、LLM 校正异步执行；Redis 同时做 Celery broker 和速率限制。 |
| 数据库 | PostgreSQL 15+ | 使用 `tsvector` + `pg_trgm` 做全文检索（MVP 阶段不引入 ES）。 |
| 文件存储 | MinIO 或本地文件系统 | 保存原始文件、页面图、Markdown、JSON、题图。 |
| 解析引擎 | **MinerU 远程 API** | 原生输出 `full.md` + `content_list_v2.json` + `model.json`；数学公式 LaTeX 准确率高。 |
| PDF / 图片 / Word | MinerU、PyMuPDF、LibreOffice headless | PDF / 图片 / Word 优先由 MinerU 解析为 Markdown、结构化 block 与页面资产；DOCX 原生解析失败时转 PDF 后重试。 |
| LLM | 本地 Qwen/DeepSeek 或外部 API | 主导语义切题与字段校正；必须严格按 schema 输出，不做凭空生成。 |
| 前端 | Next.js / React | 上传、审核、题库展示与检索。 |

**选型决策说明：**

- **FastAPI vs Django**：FastAPI 原生异步，与 Celery 配合好；MVP 阶段不需要 Django 的 admin/ORM 全家桶。
- **PostgreSQL 全文检索 vs Elasticsearch**：MVP 阶段题量 < 10 万，PG 内置方案足够，避免引入 ES 的运维复杂度。后续题量增长后可平滑迁移。
- **MinIO vs 本地存储**：开发阶段用本地存储，生产环境切 MinIO；接口统一通过 storage adapter 抽象。
- **Celery vs RQ vs Dramatiq**：Celery 生态最成熟，支持任务优先级、重试、结果后端，与 Redis 天然集成。
- **MinerU vs PaddleOCR-VL**：实测对比后选择 MinerU。理由：① 原生输出 Markdown，无需自研转换层；② 数学公式 LaTeX 准确率更高（21/21 equation 全识别）；③ `content_list_v2.json` 带公式截图追溯，`model.json` 带归一化 bbox，天然支持坐标回填；④ PDF 直传，不需先转图片。

---

## 4. 文件处理架构

### 4.1 文件输入与安全校验

| 校验项 | 规则 |
|--------|------|
| 文件类型 | 白名单：`pdf`, `docx`, `png`, `jpg`, `jpeg`, `webp`。 |
| MIME 验证 | 后端必须校验文件 magic bytes，不能仅依赖扩展名。 |
| 文件大小 | 单文件 ≤ 100 MB；超过返回 `413 PAYLOAD_TOO_LARGE`。 |
| 页数上限 | PDF ≤ 200 页；超过返回 `422 UNPROCESSABLE_ENTITY`。 |
| 文件名清理 | 剥离路径分隔符、`..`、控制字符；存储时使用 UUID 重命名，防止路径穿越。 |
| 并发限制 | 同一用户最多 3 个并发解析任务；超过返回 `429 RATE_LIMITED`。 |

### 4.2 文件处理策略

| 文件类型 | 处理方式 | 进入下游的数据 |
|----------|----------|----------------|
| PDF | **直传 MinerU API**（MinerU 内部处理页面渲染，无需本地转图）。 | full.md、content_list_v2.json、model.json。 |
| 图片 | 直传 MinerU API。 | full.md、content_list_v2.json、model.json。 |
| Word | 优先使用 MinerU DOCX 原生解析；当 MinerU 返回格式/转换类失败时，后端用 LibreOffice headless 转 PDF 后重试。 | MinerU 原生输出，或转换后的 PDF 输出。 |

### 4.3 统一 NormalizedBlock 设计

> 核心原则：不把 MinerU 原始 JSON 直接作为业务结构。从 `content_list_v2.json` 转换为统一 NormalizedBlock，后续切题、坐标回填、前端预览都基于该结构。

```
NormalizedBlock
├── block_id          (系统生成 UUID)
├── source_block_id   (MinerU content_list 原始 block 引用，用于调试回溯)
├── file_id / page_no (定位)
├── block_type        (text / formula / image / table / title / header / footer / unknown)
├── text              (纯文本)
├── markdown_text     (Markdown 格式)
├── bbox              (页面图片像素坐标)
├── reading_order     (阅读顺序)
├── confidence        (OCR 置信度)
└── asset_path        (图片/公式等资产路径)
```

> 完整字段定义见 [实现细节 § 数据模型](题库MVP_实现细节.md#3-核心数据模型)。

---

## 5. 切题器架构

### 5.1 LLMQuestionSplitter 设计思路

> 切题**不能依赖简单正则作为主逻辑**。MVP 默认采用 LLM 主导的语义切题：规则层只负责清洗、生成候选锚点和做一致性校验；当 LLM 不可用时，规则层才生成低置信降级草稿，必须进入人工重点审核。

```
原始 Markdown + NormalizedBlock[]
    │
    ▼
[清洗与分块层] 按页/阅读顺序整理文本，保留 page_no、line_no、block_id、bbox 线索
    │
    ▼
[规则锚点层] 提取题号、选项、答案/解析标题等候选锚点（不直接决定切题结果）
    │
    ▼
[LLM 语义切题层] 在上下文窗口内判断题目边界、题干、选项、答案、解析和跨页关系
    │
    ▼
[结构化校验层] JSON schema 校验 + 锚点一致性校验 + block 覆盖率校验
    │
    ▼
[置信度评估] 计算 confidence、splitter_status、need_manual_review
    │
    ▼
QuestionCandidate[]
```

**核心策略：**

| 策略 | 说明 |
|------|------|
| LLM 主导边界判断 | 以题目语义、题干完整性、选项/答案/解析归属、跨页上下文判断题目边界，避免只靠题号格式误切。 |
| 规则只做锚点 | 题号、选项、答案/解析标题等正则输出 `rule_anchors`，作为 LLM 输入和后置校验依据，不作为最终切题结果。 |
| 分块调用 | 按 1~3 页或约 4k~8k tokens 组成窗口，窗口之间保留上一窗口最后一题摘要和下一页开头片段，降低跨页题漏切。 |
| 结构化输出 | LLM 必须返回严格 JSON：题目数组、字段内容、来源 block 范围、缺失项、置信度和问题说明。 |
| 后置校验 | 用规则锚点、题号连续性、block 覆盖率、选项完整性、答案归属一致性校验 LLM 输出；冲突时降置信并进入人工审核。 |
| 降级草稿 | LLM 超时/熔断时才使用规则锚点拼出草稿，`splitter_status=llm_failed_rule_fallback`，置信度最高不超过 0.50。 |

### 5.2 JSONBlockBinder 设计思路

```
QuestionCandidate (来自 LLM 语义切题)
    │
    ▼
[模糊文本匹配] 将切出的文本片段映射回 normalized_blocks
    │  使用 token 重叠率（Jaccard similarity）做模糊匹配
    │  阈值 ≥ 0.85 视为匹配成功
    │  < 0.85 标记 binding_status = 'failed'，进入人工审核
    ▼
[坐标聚合] 收集 source_block_ids，聚合 bbox
    │
    ▼
[资产绑定] 在 bbox 范围内查找 image / formula / table block
    │
    ▼
[跨页处理] 跨页题按 pages 数组保存每页 bbox
    │
    ▼
带完整来源证据的 QuestionCandidate
```

**匹配策略说明：**
- **不用精确匹配**：OCR 输出和 Markdown 因全半角差异、标点识别误差、空格处理不同，字符串不完全一致。
- **token 重叠率 ≥ 0.85**：将两端文本 token 化后计算 Jaccard 相似度。
- **低于阈值不静默跳过**：标记 `binding_status = 'failed'`，前端审核时明显提示，由人工确认绑定关系。

> 完整数据结构见 [实现细节 § 数据模型](题库MVP_实现细节.md#3-核心数据模型)。

---

## 6. 前端页面设计

| 页面 | 核心功能 |
|------|----------|
| 上传页 | 上传文件（拖拽 + 点击）；选择学科、学段、年级；展示任务状态、页数、草稿题数量；实时进度条。 |
| 草稿审核页 | 左侧原始页面/PDF 预览（支持缩放、翻页）；右侧题号、题干、选项、答案、解析、题型、置信度、题图、页码、bbox 高亮；支持确认入库、修改后入库、标记错误、合并、拆分、删除、重新 LLM 校正。**所有含 LaTeX 的字段（题干、选项、答案、解析）使用 KaTeX 实时渲染，同时保留原始 LaTeX 源码可编辑；渲染失败的公式标红提示审核者手动修正。** |
| 正式题库页 | 关键词搜索（高亮匹配）；按学科、学段、题型、**来源年份**、时间范围筛选；查看来源文件与页面；编辑和软删除。 |

### 6.1 LaTeX 公式渲染

- **渲染引擎**：集成 KaTeX（性能优于 MathJax，适合列表/审核页大量公式场景）。
- **渲染范围**：题干、选项、答案、解析中所有 `$...$` 和 `$$...$$` 包裹的 LaTeX。
- **编辑模式**：点击公式区域切换为原始 LaTeX 源码编辑，失焦后重新渲染。
- **渲染失败处理**：渲染失败的公式显示红色背景和原始源码，提示审核者手动修正。
- **正式题库页**：同样集成 KaTeX 渲染。

### 6.2 审核效率设计

- **批量操作**：支持全选 / 勾选多题 → 批量发布、批量拒绝。
- **键盘快捷键**：Enter 确认、← → 切题、Delete 删除、Ctrl+Z 撤销。
- **进度保存**：审核进度自动保存到 localStorage，刷新页面不丢失。
- **低置信度优先**：默认按置信度升序排列，让问题最多的题优先审核。

---

## 7. 超时、熔断与降级

| 环节 | 超时 | 重试 | 熔断 | 降级 |
|------|------|------|------|------|
| PDF 转图 | —（MinerU 内部处理） | — | — | — |
| MinerU API | 提交后 5min/文件 | 最多 2 次 | 连续 3 次超时 → 暂停任务 | 任务标记 failed，支持 retry |
| LLM 语义切题 | 60s/窗口 | schema 失败重试 1 次 | 连续 3 个窗口失败 → 暂停自动切题 | 生成规则锚点降级草稿，标记低置信进入人工审核 |
| LLM 字段校正 | 30s/题 | schema 失败重试 1 次 | 连续 10 题失败 → 跳过剩余 | 草稿标记 llm_failed，进入人工审核 |
| 文件上传 | 5 min | 客户端断点续传 | - | - |

**设计原则**：OCR/LLM 是外部依赖，它们的失败不应该阻塞整个系统。任何外部服务失败时，系统自动降级到人工审核路径，保证核心流程可用。

---

## 8. 监控与可观测性

### 8.1 核心指标

| 指标 | 采集方式 | 告警阈值 |
|------|---------|---------|
| 解析成功率 | 成功文件数 / 总上传文件数 | < 90% |
| 平均解析耗时 | 从上传到 review_pending 的平均时长 | > 5 min（50 页基准） |
| 切题准确率 | 人工确认无需修改的草稿比例 | < 70% |
| LLM 切题 schema 通过率 | LLM 语义切题输出通过 schema 与后置校验的窗口比例 | < 95% |
| LLM 校正成功率 | LLM 校正后 confidence 提升的比例 | < 50% |
| 人工修正率 | 需要人工修改字段的草稿比例 | > 60% |
| OCR 服务可用性 | 成功请求 / 总请求 | < 95% |
| LLM 服务可用性 | 成功请求 / 总请求 | < 95% |
| API P99 延迟 | 各接口 P99 | > 2s（非上传接口） |
| **高频修正项统计** | **每周聚合 `question_lineage.changes`** | **见下方说明** |

#### 规则迭代闭环（高频修正项统计）

**数据采集**：`question_lineage.changes` JSONB 记录每次人工修正的字段级 diff（before/after）。

**统计维度**（每周自动聚合）：

| 统计项 | 说明 | 驱动的优化 |
|--------|------|---------------|
| 按字段修正频次 | 哪个字段被改最多（如 options_json、answer_text） | 优先优化 LLM 输出约束、字段校验器和少量锚点规则 |
| 按锚点格式漏切率 | 哪类题号/选项/答案锚点最容易漏召回或误召回 | 优化规则锚点 pattern，并同步调整 LLM prompt 的锚点解释 |
| 按文件类型错误率 | PDF vs 图片 vs Word 的错误分布 | 调整不同文件类型的预处理、分块窗口和 prompt 上下文 |
| 按题型错误率 | choice vs fill_blank vs subjective 的错误分布 | 针对性优化特定题型的 prompt 示例、schema 约束和校验器 |

**操作流程**：
1. 每周定时任务聚合 `question_lineage` 数据，生成修正统计报告。
2. 开发者审查报告，识别 Top 3 高频修正项。
3. 针对 Top 3 修改规则锚点、LLM 切题 prompt、结构化校验器或字段识别规则。
4. 用历史失败样本回归测试，确认改进无副作用后上线。

### 8.2 告警分级与处置

| 告警级别 | 触发条件 | 首要处置 | 恢复标准 |
|----------|----------|----------|----------|
| P0 | 上传、审核发布、检索主链路不可用 ≥ 5 分钟 | 回滚最近发布或切换只读降级页 | 核心接口连续 10 分钟成功率 ≥ 99% |
| P1 | MinerU/LLM 熔断、任务积压超过 30 分钟 | 暂停新解析、保留上传、提示稍后重试 | 队列长度回落到阈值以下 |
| P2 | 切题准确率或绑定成功率低于周目标 | 拉取失败样本，补充规则和回归用例 | 指标连续一周恢复 |
| P3 | 单租户配额/权限/数据异常 | 临时冻结相关操作并导出审计日志 | 异常数据修复并完成复盘 |

### 8.3 日志规范

所有日志必须包含：`request_id`、`tenant_id`、`user_id`、`file_id` / `task_id` / `draft_id`（按相关性）。

日志级别：
- `INFO`：正常流程节点（状态转换、接口调用）
- `WARN`：可恢复异常（LLM schema 校验失败重试、单页 OCR 失败）
- `ERROR`：不可恢复异常（任务失败、服务不可用）

---

## 9. 测试与验收策略

| 测试层级 | 覆盖范围 | 最低要求 |
|----------|----------|----------|
| 单元测试 | Splitter 正则、字段提取、置信度、BlockBinder 匹配、错误码映射 | 核心规则分支覆盖 ≥ 80%，历史失败样本必须固化 |
| 集成测试 | 上传、任务状态流转、断点重试、LLM 失败降级、发布事务 | 使用 mock MinerU/LLM，覆盖成功、失败、部分失败三类路径 |
| E2E 测试 | 上传 → 解析 → 审核 → 发布 → 检索 | 至少 5 份代表性试卷：纯文字、含公式、含题图、跨页、答案区集中 |
| 数据回归 | 每次修改切题/绑定规则后重跑样本集 | 新版本准确率不得低于基线，误切样本需可追踪 |
| 安全测试 | 文件类型伪造、超大文件、路径穿越、越权访问、Prompt injection | 高危用例必须阻断并返回规范错误码 |
| 性能压测 | 50 页 PDF、3 并发上传、搜索分页 | 达到 § 1.1 SLA；队列积压可观测、可恢复 |

**上线验收清单：**
- 迁移脚本可在空库和已有测试库重复执行；失败可回滚。
- 关键接口具备结构化日志、指标、追踪 ID 和告警阈值。
- 至少一轮人工审核演练完成，审核者能在页面上定位原文、公式和题图。
- 备份恢复演练完成：能从数据库备份 + 文件存储恢复指定文件的草稿和正式题。

## 10. MVP 分阶段交付

| 阶段 | 目标 | 交付内容 | 验收标准 |
|------|------|----------|---------|
| 0 | ~~已取消~~ | ~~MinerU 输出格式已通过实测验证，无需额外验证阶段~~ | — |
| 1 | LLM 语义切题 | 输入 MinerU full.md + rule_anchors → LLM 输出 question_drafts；规则只做锚点和校验 | 10 份测试 md 文件，切题准确率 ≥ 85%，LLM 失败降级草稿可审核 |
| 2 | 接 MinerU API | PDF/图片 → MinerU → full.md + content_list_v2.json → 自动切题 | 5 份 PDF 端到端跑通，草稿可审核 |
| 3 | JSON 坐标回填 | 每道题关联原始页面位置、题图、公式 | bbox 绑定成功率 ≥ 90% |
| 4 | LLM 校正与回归优化 | 低置信度自动校正，人工可手动触发；沉淀切题/校正失败样本 | LLM 校正后置信度平均提升 ≥ 0.15，失败样本回归集覆盖 |
| 5 | 前端审核与入库 | 审核页、批量发布、修改入库、正式题库检索 | 50 道题审核流程跑通，检索延迟 < 500ms |

---

## 11. 风险与应对

| 风险 | 表现 | 应对 |
|------|------|------|
| Markdown 阅读顺序错误 | 多栏页面串行、题图插入位置异常 | 结合 JSON 坐标重新排序；审核页人工确认 |
| 题号识别不稳定 | 漏切或误切 | 扩展 pattern；记录失败样本；增加连续性校验 |
| 答案解析错配 | 答案区和题干分离时归属错误 | 答案区单独识别，按题号重新匹配；LLM 校正；人工审核 |
| 题图归属错误 | 几何图绑定到上一题或下一题 | 基于 bbox 最近邻归属；前端允许手动调整 |
| 数学公式识别不准 | LaTeX 错误或符号丢失 | MinerU 公式准确率已较高；保留原图/公式截图；人工可修正 |
| **MinerU API 服务不可用** | **解析任务卡死** | **超时 + 熔断 + 降级到人工审核（见第 7 节）；可考虑 PaddleOCR-VL 作为备用引擎** |
| OCR/LLM 服务不可用 | 解析或校正任务卡死 | 超时 + 熔断 + 降级到人工审核（见第 7 节） |
| 恶意文件上传 | 路径穿越、病毒、资源耗尽 | MIME 校验 + UUID 重命名 + 大小限制（见第 4 节） |

---

## 12. 部署与运维基线

| 组件 | MVP 部署建议 | 运维要求 |
|------|--------------|----------|
| API 服务 | 2 个 FastAPI 实例，前置 Nginx/Ingress | 无状态部署；健康检查覆盖数据库、Redis、存储 |
| Worker | 按队列拆分 `parse`、`llm`、`default` | `parse` 队列限并发保护 MinerU；`llm` 队列独立熔断 |
| Redis | 单实例持久化（开发/小规模生产），后续主从 | broker、幂等缓存、速率限制 key 分前缀隔离 |
| PostgreSQL | 托管或主从实例 | 开启自动备份、慢查询日志、连接池 |
| MinIO/对象存储 | 独立 bucket：raw、parsed、assets | 私有读写；前端预览使用短期签名 URL |
| 配置与密钥 | 环境变量 + 密钥管理 | MinerU/LLM token 不入库、不进日志、不提交代码 |

**容量规划起点：** 以 1 万份文件、50 万道题、每题平均 4 KB 文本与 1~2 个资产估算；数据库优先按租户和时间归档，资产文件按 `tenant_id/file_id/page_no` 分层存储，避免单目录过大。

## 13. 关键设计决策摘要

| # | 决策 | 理由 |
|---|------|------|
| 1 | 中间产物持久化 | 支持断点续传和页级重试，避免大文件从头重来 |
| 2 | 通用 merge 接口 | 替代仅支持 merge-previous 的限制，覆盖答案区误切场景 |
| 3 | 批量发布接口 | 解决逐题审核效率低的问题，100 道题时节省大量操作 |
| 4 | 置信度惩罚项 | 更准确反映切题质量，避免只看加分导致虚高 |
| 5 | PostgreSQL 全文检索 | MVP 阶段避免引入 ES 的运维复杂度，后续可平滑迁移 |
| 6 | Prompt injection 防护 | OCR 文本作为 data 字段隔离传入，防止恶意内容注入 |
| 7 | 超时熔断降级 | 保证 OCR/LLM 不可用时系统不崩溃 |
| 8 | **选用 MinerU 远程 API** | 实测对比 PaddleOCR-VL，MinerU 原生输出 Markdown、公式准确率高、PDF 直传无需转图 |
| 9 | **BlockBinder 模糊匹配** | LLM 输出片段与 OCR/Markdown 存在差异，精确匹配失败率高，用 token 重叠率兜底 |
| 10 | **审核页 KaTeX 渲染** | 数学题库不渲染公式等于审核者蒙眼审核，效率和准确率都受影响 |
| 11 | **LLM 语义切题优先** | 简单正则切题效果差；规则仅做锚点、校验和降级，主路径由 LLM 按语义边界输出结构化草稿 |
| 12 | **规则迭代闭环** | 人工修正数据定期聚合分析，驱动规则锚点、校验器和 prompt 迭代，避免"持续优化"成空话 |

---

## 14. 最终建议

第一版不要追求全自动完美切题，而要追求**"LLM 语义初切 + 规则校验 + 人工快速修正 + 保存修正数据 + 持续优化 prompt/规则锚点"**。

API 层优先把异步状态、错误响应、幂等、版本冲突和审核发布链路做扎实，否则前端审核体验和后续数据追踪都会受影响。

最终闭环：**MinerU API → full.md + content_list_v2.json → 规则锚点提取 → LLM 语义切题 → JSON 坐标/图片/公式回填 → LLM 字段校正 → question_drafts → 前端人工审核 → questions → 检索展示。**

## 15. 切题规则复核补充（2026-06）

LLM 语义切题仍是主路径；规则切题只作为候选锚点、校验器和 LLM 失败降级草稿。针对近期发现的“切多/切少”问题，规则层补充以下约束：

1. **答案区识别**：只有独立的“答案/参考答案”标题，或同一行包含多道题编号的集中答案行，才视为全局答案区边界；题内 `答案：...`、`解析：...` 不得终止后续切题。
2. **题号强弱分级**：`第 N 题`、`例 N`、`变式 N` 视为结构化强题号；普通数字题号必须结合题目语义线索校验。
3. **解析步骤防误切**：解析中的 `1. x=2`、`2. 所以...` 等数字步骤不得仅因含公式或等号被切成新题，必须具备“求/计算/证明/已知/下列/题”等题目侧语义。
4. **连续性校验**：候选边界需要结合前后题号、行距和正文长度过滤，避免页码、答案编号、目录编号造成密集误切。
5. **失败样本沉淀**：每次人工拆题/合题或切题规则调整后，都应把样例加入回归集；新规则不得降低既有样本准确率。

该补充不改变最终闭环：规则只提供可审核草稿和校验信号，不直接替代 LLM 语义切题。
