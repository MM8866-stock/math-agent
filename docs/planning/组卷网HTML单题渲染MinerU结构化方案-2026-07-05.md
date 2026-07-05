---
generated_by: Codex
generated_at: 2026-07-05T00:00:00+08:00
task_type: planning
related_files:
  - backend/app/tasks/import_pipeline/mineru_stage.py
  - backend/app/tasks/import_pipeline/split_stage.py
  - backend/app/pipeline/mineru_client.py
  - backend/app/pipeline/normalizer.py
  - backend/app/models/question_draft.py
  - docs/design/通用题目结构化引擎设计.md
tags:
  - zjw
  - mineru
  - question-ingestion
  - markdown
  - search
version: 1.0
status: draft
---

# 组卷网 HTML 单题渲染 MinerU 结构化方案

- **日期**: 2026-07-05
- **状态**: 🟡 规划中
- **优先级**: P0
- **目标系统**: WSL math-agent
- **相关设计**: [通用题目结构化引擎设计](../design/通用题目结构化引擎设计.md)

## 1. 背景

组卷网/学科网页面可以稳定提供试卷详情页、题目 DOM 边界、题目 ID、难度系数、知识点、题型等元数据。它解决了从整份 PDF 或图片中切题时最容易出错的问题：题目边界、答案解析归属、题图归属。

但组卷网 HTML 中的数学公式大量以图片形式存在。当前如果只从 HTML 提取纯文本，会出现：

- 公式图片在 `content` 中丢失，只剩中文骨架。
- 题图中的文字、几何标注和坐标无法检索。
- 精确公式检索、相似题检索和去重质量不足。
- 后续知识点/难度分析如果只看纯文本，会缺少关键条件。

因此本方案不把 HTML 解析结果作为最终题目内容，而是把 HTML 当成“结构定位和元数据来源”，再对每一道题单独渲染为 PDF 或图片，交给 MinerU 识别出完整 Markdown。

## 2. 目标

建设一条新的组卷网题目规范化流水线：

```text
关键词或 URL
  -> 组卷网搜索/列表页
  -> 试卷详情页 HTML
  -> 单题 DOM 定位
  -> 单题渲染为 PDF/图片
  -> MinerU 解析
  -> 单题 Markdown
  -> 结构化草稿 QuestionDraft
  -> 知识点/难度元数据合并
  -> 人工审核/发布
```

核心目标：

- 用 HTML DOM 解决切题边界，不再让 MinerU 从整张试卷中切题。
- 用 MinerU 解决公式、题图、版面内容转 Markdown 的问题。
- 保留组卷网原始元数据：题目 ID、难度系数、知识点、题型、来源试卷。
- 最终用于检索和分类的是 MinerU 输出的 Markdown，而不是残缺纯文本。
- 全流程支持去重、断点续跑、失败重试和人工审核。

## 3. 非目标

- 不绕过人工审核直接入正式题库。
- 不把整张试卷直接丢给 MinerU 后再切题。
- 不依赖组卷网 HTML 纯文本作为最终检索内容。
- 第一阶段不做训练模型，只接入已有 MinerU 和现有分类/审核链路。
- 不在本方案中实现组卷网登录、付费资源下载或验证码处理。

## 4. 总体架构

```text
ZJW Collect Service
  关键词搜索 / URL 列表 / 详情页下载 / 去重
        ↓
ZJW HTML Parser
  试卷信息 / 题目 DOM / 题号 / 题型 / 难度 / 知识点 / 答案解析 DOM
        ↓
Question Renderer
  单题 HTML 片段 -> 独立 HTML 文档 -> PDF/PNG
        ↓
MinerU Task Adapter
  每题一个 MinerU 任务或批量任务，产出 full.md / content_list.json / assets
        ↓
Question Normalizer
  MinerU Markdown + 组卷网元数据 -> QuestionDraft
        ↓
Classification Pipeline
  复用现有知识点、难度、审核和发布流程
```

关键原则：

- **HTML 只负责边界和元数据**：题目内容最终以 MinerU Markdown 为准。
- **单题是最小解析单位**：每一道题独立渲染、独立 MinerU、独立重试。
- **原始证据全部保留**：raw HTML、截图/PDF、MinerU 产物、Markdown、元数据都可追溯。
- **幂等优先**：按 `source_site + external_question_id`、题目 DOM hash、渲染资产 hash 去重。

## 5. 数据流

### 5.1 关键词采集

输入：

```json
{
  "keyword": "上海 高一 数学 期末 2025 浦东",
  "limit": 10,
  "subject": "math",
  "stage": "high_school"
}
```

流程：

1. Playwright 打开组卷网搜索页或列表页。
2. 低频加载结果页，提取试卷详情页 URL。
3. 查询本地 `zjw_source_papers`，跳过已下载试卷。
4. 保存试卷详情页 HTML。
5. 解析详情页中的题目 DOM 和元数据。

### 5.2 URL 采集

输入：

```json
{
  "urls": ["https://zujuan.xkw.com/gzsx/shijuan/..."],
  "limit": 10
}
```

URL 模式和关键词模式共用后续处理逻辑。URL 模式适合可复现测试，关键词模式适合批量收集。

### 5.3 单题渲染

每个题目 DOM 会被包装成独立 HTML：

```html
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body { background: white; color: #111; font-family: "Microsoft YaHei", sans-serif; }
    .question { width: 900px; padding: 24px; line-height: 1.8; }
    img { max-width: 100%; vertical-align: middle; }
  </style>
</head>
<body>
  <article class="question">
    <!-- 题干 DOM + 选项 DOM + 必要题图 -->
  </article>
</body>
</html>
```

渲染策略：

- 优先输出单题 PDF，保证 MinerU 输入稳定。
- 同时保存 PNG 截图，用于审核页对照。
- 题干、选项、题图作为同一题目资产；答案解析可以单独渲染，也可以在教师版题目中作为同一题解析区。
- 所有远程图片先本地化，避免后续解析受外链失效影响。

### 5.4 MinerU 解析

每道题渲染产物作为独立文档提交给 MinerU：

```text
rendered/question.pdf
  -> mineru_output/full.md
  -> mineru_output/content_list.json
  -> mineru_output/images/*
```

解析结果写回题目规范化记录：

- `mineru_markdown`
- `mineru_content_json_path`
- `mineru_assets_dir`
- `mineru_status`
- `mineru_error_message`

### 5.5 草稿生成

最终草稿使用：

- `raw_markdown`: MinerU 输出的完整 Markdown。
- `stem_text`: 从 MinerU Markdown 抽取的可读题干。
- `options_json`: 从 Markdown 识别选项。
- `answer_text`: 来源于组卷网页面答案 DOM 或 MinerU 解析后的答案区。
- `solution_text`: 来源于组卷网页面解析 DOM 或 MinerU 解析后的解析区。
- `source_metadata`: 组卷网题目 ID、试卷 URL、难度系数、知识点、渲染资产、MinerU 产物路径。

## 6. 数据模型建议

建议新增独立采集域表，避免污染已有上传文件模型。

### 6.1 `zjw_source_papers`

记录试卷详情页去重和批次归属。

| 字段 | 说明 |
|------|------|
| `id` | 主键 |
| `source_site` | `zujuan.xkw.com` |
| `url` | 试卷详情页 URL，唯一 |
| `title` | 试卷标题 |
| `html_path` | 原始 HTML 本地路径 |
| `status` | `downloaded / parsed / skipped / failed` |
| `question_count` | 解析到的题目数 |
| `last_downloaded_at` | 最近下载时间 |
| `created_at / updated_at` | 时间戳 |

### 6.2 `zjw_source_questions`

记录 HTML 层面的题目边界和元数据。

| 字段 | 说明 |
|------|------|
| `id` | 主键 |
| `paper_id` | 关联试卷 |
| `external_question_id` | 组卷网题目 ID |
| `question_no` | 页面题号 |
| `question_type` | 题型 |
| `difficulty_coefficient` | 难度系数 |
| `knowledge_points_json` | 组卷网知识点 |
| `raw_html` | 单题 HTML 片段 |
| `answer_html` | 答案 HTML |
| `solution_html` | 解析 HTML |
| `dom_hash` | 单题 DOM hash |
| `status` | `parsed / rendered / mineru_done / draft_created / failed` |

唯一约束建议：

```text
source_site + external_question_id
```

如果题目 ID 缺失，退化为：

```text
paper_id + question_no + dom_hash
```

### 6.3 `zjw_question_renders`

记录单题渲染产物。

| 字段 | 说明 |
|------|------|
| `id` | 主键 |
| `source_question_id` | 关联题目 |
| `html_path` | 单题独立 HTML |
| `pdf_path` | 单题 PDF |
| `png_path` | 单题截图 |
| `asset_dir` | 本地化图片目录 |
| `render_hash` | 渲染内容 hash |
| `status` | `rendered / failed` |
| `error_message` | 渲染错误 |

### 6.4 `zjw_question_mineru_results`

记录 MinerU 解析结果。

| 字段 | 说明 |
|------|------|
| `id` | 主键 |
| `source_question_id` | 关联题目 |
| `render_id` | 关联渲染产物 |
| `mineru_task_id` | MinerU 任务 ID |
| `markdown_path` | `full.md` 路径 |
| `content_json_path` | `content_list.json` 路径 |
| `assets_dir` | MinerU 图片目录 |
| `markdown_text` | 可选，完整 Markdown 缓存 |
| `status` | `submitted / polling / succeeded / failed` |
| `error_message` | MinerU 错误 |

### 6.5 `question_drafts` 扩展

现有 `QuestionDraft` 不需要第一阶段大改。建议把组卷网来源写入：

```json
{
  "source_kind": "zjw_mineru_question",
  "source_site": "zujuan.xkw.com",
  "paper_url": "...",
  "external_question_id": "...",
  "difficulty_coefficient": 0.65,
  "zjw_knowledge_points": ["..."],
  "render_pdf_path": "...",
  "render_png_path": "...",
  "mineru_markdown_path": "..."
}
```

后续如果使用频率高，再将常用字段升为正式列。

## 7. 后端模块落点

建议新增模块：

```text
backend/app/services/zjw/
  __init__.py
  search.py              # 关键词搜索和详情页发现
  downloader.py          # 详情页下载、去重、低频访问控制
  parser.py              # HTML -> 题目 DOM + 元数据
  asset_localizer.py     # 远程图片本地化和 src 改写
  renderer.py            # 单题 HTML -> PDF/PNG
  mineru_adapter.py      # 单题 MinerU 提交/轮询/结果读取
  draft_builder.py       # MinerU Markdown + 元数据 -> QuestionDraft
```

建议新增任务：

```text
backend/app/tasks/zjw_import/
  collect_stage.py       # 关键词/URL -> 详情页 HTML
  parse_stage.py         # 详情页 HTML -> source_questions
  render_stage.py        # source_questions -> PDF/PNG
  mineru_stage.py        # PDF/PNG -> MinerU Markdown
  draft_stage.py         # Markdown -> QuestionDraft
```

与现有导入流水线的关系：

- `backend/app/pipeline/mineru_client.py`：复用 MinerU 提交/下载能力。
- `backend/app/pipeline/normalizer.py`：可复用 MinerU 产物归一化逻辑。
- `backend/app/tasks/import_pipeline/split_stage.py`：组卷网单题路径不再调用通用切题；只在必要时用结构化引擎拆选项、答案、解析。
- `backend/app/services/classification_service.py`：复用知识点/难度建议，但应把组卷网原始知识点作为强上下文。

## 8. API 设计

### 8.1 关键词采集

```http
POST /api/v1/zjw/imports/search
```

请求：

```json
{
  "keyword": "上海 高一 数学 期末 2025 浦东",
  "limit": 10,
  "delay_ms": 3000,
  "with_answer": true
}
```

响应：

```json
{
  "batch_id": "uuid",
  "status": "queued",
  "estimated_papers": 10
}
```

### 8.2 URL 采集

```http
POST /api/v1/zjw/imports/url
```

请求：

```json
{
  "urls": ["https://zujuan.xkw.com/gzsx/shijuan/..."],
  "limit": 10,
  "delay_ms": 3000,
  "with_answer": true
}
```

### 8.3 批次状态

```http
GET /api/v1/zjw/imports/{batch_id}
```

响应包含：

- 试卷数、题目数、跳过数、失败数。
- 当前阶段进度。
- 每道题的 `parse/render/mineru/draft` 状态。

### 8.4 单题预览

```http
GET /api/v1/zjw/questions/{source_question_id}
```

返回：

- 原始 HTML。
- 渲染 PNG URL。
- MinerU Markdown。
- 组卷网元数据。
- 关联草稿 ID。

## 9. 存储布局

建议将组卷网采集产物放到独立目录：

```text
storage/zjw/
  batches/{batch_id}/
    report.json
    papers/
      {paper_id}/
        raw.html
        questions/
          {source_question_id}/
            raw.html
            normalized.html
            assets/
            render/
              question.pdf
              question.png
            mineru_output/
              full.md
              content_list.json
              images/
```

存储原则：

- `raw.html` 永久保留，便于重新解析。
- `normalized.html` 是本地图片改写后的单题 HTML。
- `question.pdf` 是 MinerU 的主输入。
- `question.png` 是审核页对照图。
- MinerU 原始产物不覆盖，重跑时按版本或 run_id 保存。

## 10. 幂等和去重

### 10.1 试卷去重

优先级：

1. 详情页 URL。
2. 页面 canonical URL。
3. 试卷标题 + 来源站点 + 学科年级筛选条件。

已下载试卷默认跳过，但允许手动强制刷新：

```json
{
  "refresh": true
}
```

### 10.2 题目去重

优先级：

1. `external_question_id`。
2. `dom_hash`。
3. `render_hash`。
4. MinerU Markdown 归一化 hash。

同一题被多张试卷引用时，不重复生成正式题；只新增来源关系。

### 10.3 任务幂等

每个阶段检查前置产物：

- 已有 `source_question` 且 DOM hash 未变化：跳过解析。
- 已有 PDF/PNG 且 render hash 未变化：跳过渲染。
- 已有 MinerU succeeded 且 render hash 未变化：跳过 MinerU。
- 已有关联 draft 且 Markdown hash 未变化：跳过草稿生成。

## 11. 质量校验

每道题生成以下质量信号：

| 检查项 | 失败处理 |
|--------|----------|
| 单题 HTML 是否含有效内容 | 标记 `parse_failed` |
| 远程图片是否全部本地化 | 标记 warning，允许继续 |
| 渲染 PNG 是否非空 | 阻断 MinerU |
| MinerU Markdown 是否非空 | 标记 `mineru_failed` |
| Markdown 中是否保留公式/图片引用 | 低置信进入审核 |
| 题目 ID 是否重复 | 合并来源，不重复建题 |
| 组卷网知识点与模型知识点冲突 | 进入人工复核 |

审核页应优先展示：

- 左侧：单题 PNG。
- 中间：MinerU Markdown 渲染结果。
- 右侧：组卷网难度、知识点、题型、来源试卷。

## 12. 与现有通用结构化引擎的关系

本方案不是替代通用题目结构化引擎，而是给它提供更干净的输入。

区别：

| 场景 | 输入 | 是否需要切题 | 主要风险 |
|------|------|--------------|----------|
| 普通 PDF/讲义 | 整份文档 | 需要 | 边界、答案归属 |
| 组卷网 HTML | 单题 DOM | 不需要传统切题 | 公式图片文本化 |

组卷网链路中，通用结构化引擎的职责降级为：

- 从单题 Markdown 中拆选项、答案、解析。
- 生成质量问题。
- 与 `QuestionDraft` schema 对齐。

不再让它判断“这一题从哪里开始、到哪里结束”。

## 13. 实施计划

### 阶段 0：样本与基线

交付物：

- 固定 10 张组卷网免费试卷详情页 HTML。
- 至少 100 道题的 raw HTML、单题截图、预期 Markdown 抽样。
- 统计公式图片比例、整题图片比例、题图比例。

验收标准：

- 可以离线复现解析，不重复请求组卷网。
- 明确当前 HTML 纯文本检索的损失比例。

### 阶段 1：采集与 DOM 解析

交付物：

- `services/zjw/search.py`
- `services/zjw/downloader.py`
- `services/zjw/parser.py`
- `zjw_source_papers` / `zjw_source_questions` 迁移。

验收标准：

- URL 模式可下载 10 张试卷。
- 关键词模式可发现并下载前 N 张免费试卷。
- 已下载试卷可跳过。
- 每道题都有 raw HTML、题目 ID、难度、知识点。

### 阶段 2：图片本地化与单题渲染

交付物：

- `asset_localizer.py`
- `renderer.py`
- `zjw_question_renders` 迁移。
- 单题 PDF/PNG 产物。

验收标准：

- 公式图片、题图均本地化。
- 每题 PNG 非空，可人工预览。
- 每题 PDF 可提交 MinerU。

### 阶段 3：MinerU 单题解析

交付物：

- `mineru_adapter.py`
- `zjw_question_mineru_results` 迁移。
- MinerU 解析任务状态机。

验收标准：

- 单题 PDF 可解析出 Markdown。
- Markdown 中公式和题图引用可保留。
- 失败题可单独重试，不影响同批次其他题。

### 阶段 4：草稿生成与审核接入

交付物：

- `draft_builder.py`
- `QuestionDraft.source_metadata` 写入组卷网来源。
- 审核页展示单题 PNG、Markdown 和组卷网元数据。

验收标准：

- 组卷网题目可进入现有草稿列表。
- 发布正式题后保留来源关系。
- 知识点/难度建议能利用组卷网原始元数据。

### 阶段 5：检索优化

交付物：

- `searchable_text` 生成策略。
- Markdown 公式文本归一化。
- 图片 OCR 文本可选字段。
- 相似题去重 hash。

验收标准：

- 中文题干、公式文本、知识点均可检索。
- 相同题目跨试卷不重复入库。
- 可按难度系数和知识点筛选。

## 14. 测试计划

### 单元测试

- HTML 详情页解析。
- 题目 DOM 提取。
- 图片 URL 本地化和 src 改写。
- 单题 HTML 包装。
- 去重 hash 计算。
- MinerU 结果到草稿字段映射。

### 集成测试

- 使用本地 HTML fixture，不访问组卷网。
- 使用 mock MinerU 返回固定 Markdown。
- 验证一批 10 张试卷可生成 source questions。
- 验证重复导入时跳过已下载试卷和已解析题目。

### E2E 测试

- 限制 1 个关键词、最多 3 张试卷、低频请求。
- 验证从关键词到草稿生成的完整链路。
- 验证审核页能打开单题 PNG 和 Markdown。

### 性能与频率约束

- 默认 `delay_ms >= 3000`。
- 同一列表页测试不得高频重复访问。
- 开发测试优先使用本地 fixture。
- 真实站点测试必须记录请求次数、批次 ID 和结果。

## 15. 风险与处理

| 风险 | 影响 | 处理 |
|------|------|------|
| 组卷网页面结构变化 | DOM 解析失效 | Parser 使用多 selector 适配，并保留 raw HTML fixture。 |
| 远程图片失效 | 无法渲染完整题目 | 下载后立即本地化图片，记录失败资源。 |
| MinerU 单题调用成本高 | 批量速度慢 | 支持队列、断点续跑、失败重试；后续评估批量 PDF 合并。 |
| 单题渲染样式影响识别 | Markdown 质量波动 | 固定白底黑字、合适宽度、禁用深色主题。 |
| 答案解析是否一起解析不确定 | 草稿字段不稳定 | 第一版题干和答案解析分开渲染/解析，后续按效果合并。 |
| 网站访问频率风险 | 被限流或触发风控 | 默认低频、缓存、去重、fixture 优先。 |

## 16. 验收标准

第一版完成标准：

- 输入关键词或 URL 后，可以自动发现并下载免费试卷。
- 已下载试卷不会重复下载。
- 每道题有单独 PNG/PDF 产物。
- 每道题可通过 MinerU 得到 Markdown。
- 草稿中保留组卷网难度系数、知识点、题型和来源。
- 审核页能对照原题截图和 Markdown。
- 至少 100 道题样本中，人工判定“题干可用”的比例达到 90% 以上。

## 17. 变更记录

| 日期 | 变更内容 | 负责人 |
|------|----------|--------|
| 2026-07-05 | 初始版本：明确 HTML 定界、单题渲染、MinerU Markdown 入库方案 | Codex |
