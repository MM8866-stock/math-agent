# 题库 MVP 实现细节

> 配套文档：[架构方案](题库MVP_架构方案.md)（目标边界、数据流、技术栈、模块职责、韧性设计）
>
> 本文档聚焦可直接用于编码的实现规范：数据模型、状态机、API 接口契约、错误码、LLM 规则、置信度算法。

---

## 1. 统一调用约定

| 规则项 | 约定 |
|--------|------|
| Base URL | `/api/v1`；破坏性变更升到 `/api/v2`。 |
| 认证 | 除健康检查外，所有接口必须带 `Authorization: Bearer <token>`。按 `tenant_id` + `user_id` 做权限隔离。 |
| 内容类型 | 普通接口 `application/json`；上传接口 `multipart/form-data`；返回统一 `application/json`。 |
| 时间格式 | ISO 8601；后端存 UTC，前端按用户时区展示。 |
| ID 规则 | UUID；`page_no` 从 1 开始；`bbox` 使用页面图片像素坐标。 |
| 幂等 | `POST` 接口支持 `Idempotency-Key` 请求头；相同 key 24h 内返回首次响应。 |
| 追踪 | 客户端可传 `X-Request-Id`；服务端必须返回 `request_id`，并在任务日志中贯穿 `file_id/task_id/draft_id`。 |
| 并发控制 | 草稿 `PATCH` 必须携带 `version`；版本不一致返回 `409 CONFLICT`。 |
| 分页 | `page`、`page_size`；默认 `page_size=20`，最大 100；响应返回 `total`、`page`、`page_size`、`items`。 |
| 排序 | `order_by` + `sort`（asc/desc）；默认 `created_at desc`；字段白名单，禁止任意 SQL 字段透传。 |
| 速率限制 | 上传 10 req/min；LLM 切题/校正 30 req/min；搜索 60 req/min；超限返回 `429`。 |

---

## 2. 版本化数据契约

为保证切题器、坐标绑定器和 LLM prompt 可迭代，所有自动产物必须显式记录版本和输入摘要：

| 契约项 | 适用对象 | 规则 |
|--------|----------|------|
| `pipeline_version` | `files`、任务日志 | 标识整体流水线版本，格式如 `mvp-2026-06-02` |
| `splitter_version` | `question_drafts`、回归报告 | LLM 切题 prompt、分块策略或规则锚点变更必须升级版本 |
| `binder_version` | `question_drafts`、绑定日志 | bbox/资产归属规则变更必须升级版本 |
| `prompt_version` | LLM 审计记录 | 切题/校正 prompt 或输出 schema 变化必须升级版本 |
| `input_hash` | 各阶段审计记录 | 对阶段输入（含 rule_anchors、上下文窗口）做 SHA-256，用于幂等、缓存和问题复现 |

**兼容规则：**
- 新版本切题/校正规则与 prompt 可以读取旧版本产物，但不得静默覆盖；重跑时写入新的版本字段和 lineage。
- 回归测试报告按版本对比准确率、漏切率、误切率、绑定成功率。
- API 默认返回当前字段；如历史字段无法满足新 schema，返回 `compat_warnings` 供前端提示。

## 3. 核心数据模型

### 3.1 files

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| id | UUID | PK | 文件 ID |
| tenant_id | UUID | NOT NULL | 租户隔离 |
| user_id | UUID | NOT NULL | 上传者 |
| filename | VARCHAR(512) | NOT NULL | 原始文件名（已清理） |
| file_type | ENUM | NOT NULL | pdf / docx / png / jpg / jpeg / webp |
| storage_path | VARCHAR(1024) | NOT NULL | 原始文件存储路径 |
| subject | VARCHAR(64) | | 学科（可选） |
| stage | VARCHAR(64) | | 学段（可选） |
| grade | VARCHAR(64) | | 年级（可选） |
| total_pages | INT | | 总页数 |
| parse_status | ENUM | NOT NULL DEFAULT 'pending' | 见 § 4 状态机 |
| source_name | VARCHAR(256) | | 来源名称（如“2023上海中考卷一”） |
| source_year | SMALLINT | | 来源年份 |
| source_region | VARCHAR(64) | | 来源地区 |
| license_type | ENUM | | self / adapted / reference |
| error_code | VARCHAR(64) | | 最后错误码（可空） |
| error_message | TEXT | | 最后错误信息（可空） |
| failed_pages | JSONB | | 失败页码列表，如 `[23, 45]` |
| pipeline_version | VARCHAR(64) | NOT NULL DEFAULT 'mvp-1' | 流水线版本 |
| file_hash | CHAR(64) | | 原始文件 SHA-256，用于去重和幂等 |
| created_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |
| updated_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |

**索引：**
- `idx_files_tenant_status` — `(tenant_id, parse_status)` 加速按租户+状态查询
- `idx_files_user` — `(user_id, created_at DESC)` 加速用户文件列表
- `idx_files_hash` — `(tenant_id, file_hash)` 支持租户内文件去重和上传幂等

### 3.2 parsed_pages

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| id | UUID | PK | |
| file_id | UUID | FK → files.id, NOT NULL | |
| page_no | INT | NOT NULL | 从 1 开始 |
| page_image_path | VARCHAR(1024) | | 页面图路径 |
| markdown_path | VARCHAR(1024) | | MinerU full.md 文件路径 |
| json_path | VARCHAR(1024) | | MinerU content_list_v2.json 文件路径 |
| model_json_path | VARCHAR(1024) | | MinerU model.json 文件路径（含归一化 bbox） |
| raw_markdown | TEXT | | MinerU full.md 原始内容 |
| raw_json | JSONB | | 原始 OCR JSON |

**唯一约束：** `(file_id, page_no)`

### 3.3 ocr_blocks

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| id | UUID | PK | |
| file_id | UUID | FK → files.id, NOT NULL | |
| page_no | INT | NOT NULL | |
| source_block_id | VARCHAR(128) | | MinerU content_list 原始 block 引用（调试用） |
| block_type | ENUM | NOT NULL | text / formula / image / table / title / header / footer / unknown |
| text | TEXT | | 纯文本 |
| markdown_text | TEXT | | Markdown 格式文本 |
| bbox | JSONB | | `{"x1": int, "y1": int, "x2": int, "y2": int}` 像素坐标 |
| reading_order | INT | | 阅读顺序 |
| confidence | FLOAT | | OCR 置信度 [0, 1] |
| asset_path | VARCHAR(1024) | | 图片/公式等资产路径 |

**索引：**
- `idx_ocr_blocks_file_page` — `(file_id, page_no, reading_order)` 加速按文件+页查询

### 3.4 question_drafts

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| id | UUID | PK | |
| file_id | UUID | FK → files.id, NOT NULL | |
| tenant_id | UUID | NOT NULL | 租户隔离 |
| question_no | INT | | 题号 |
| raw_markdown | TEXT | | 切出的原始 Markdown 片段 |
| stem_text | TEXT | | 题干 |
| options_json | JSONB | | 见 § 3.7 options_json schema |
| answer_text | TEXT | | 答案 |
| solution_text | TEXT | | 解析 |
| question_type | ENUM | | choice / fill_blank / subjective / proof / unknown |
| source_pages | JSONB | | `[{"page_no":1,"bbox":{...}}]` |
| source_bbox | JSONB | | 聚合后的 bbox |
| source_block_ids | JSONB | | 关联的 ocr_block ID 列表 |
| figures | JSONB | | 关联的题图路径列表 |
| formulas | JSONB | | 关联的公式 block 列表 |
| confidence | FLOAT | | 综合置信度 [0, 1]，见 § 9 置信度算法 |
| splitter_status | ENUM | DEFAULT 'llm_success' | llm_success / llm_failed_rule_fallback / validation_conflict |
| splitter_version | VARCHAR(64) | | LLM 切题器版本（含 prompt/分块/锚点策略） |
| binder_version | VARCHAR(64) | | 坐标绑定器版本 |
| input_hash | CHAR(64) | | 切题输入摘要（含上下文窗口和 rule_anchors），用于复现和幂等 |
| binding_status | ENUM | DEFAULT 'success' | success / failed / partial；见架构方案 § 5.2 模糊匹配规则 |
| need_llm_correction | BOOL | DEFAULT false | 是否需要 LLM 校正 |
| llm_status | ENUM | DEFAULT 'pending' | pending / correcting / corrected / failed / skipped |
| review_status | ENUM | NOT NULL DEFAULT 'pending' | 见 § 4 状态机 |
| review_comment | TEXT | | 审核备注 |
| version | INT | NOT NULL DEFAULT 1 | 乐观锁版本号 |
| created_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |
| updated_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |

**索引：**
- `idx_drafts_file_status` — `(file_id, review_status)` 加速按文件+审核状态查询
- `idx_drafts_tenant` — `(tenant_id, created_at DESC)` 加速租户级列表
- `idx_drafts_confidence` — `(file_id, confidence ASC)` 加速低置信度优先排序

### 3.5 questions（正式题）

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| id | UUID | PK | |
| tenant_id | UUID | NOT NULL | 租户隔离 |
| subject | VARCHAR(64) | NOT NULL | 学科 |
| stage | VARCHAR(64) | | 学段 |
| grade | VARCHAR(64) | | 年级 |
| question_type | ENUM | NOT NULL | choice / fill_blank / subjective / proof / unknown |
| stem_text | TEXT | NOT NULL | 题干 |
| options_json | JSONB | | 选项（非选择题为 null） |
| answer_text | TEXT | | 答案 |
| solution_text | TEXT | | 解析 |
| source_file_id | UUID | FK → files.id | 来源文件 |
| source_draft_id | UUID | | 来源草稿 ID（lineage 追溯） |
| source_pages | JSONB | | 来源页面位置 |
| source_bbox | JSONB | | 来源 bbox |
| figures | JSONB | | 题图 |
| formulas | JSONB | | 公式 |
| quality_status | ENUM | NOT NULL DEFAULT 'published' | published / deleted |
| license_type | ENUM | | self / adapted / reference（冗余自 files，避免检索时 join） |
| source_name | VARCHAR(256) | | 来源名称（冗余自 files，便于检索展示） |
| source_year | SMALLINT | | 来源年份（支持检索筛选） |
| source_region | VARCHAR(64) | | 来源地区（支持检索筛选） |
| created_by | UUID | | 上传者 |
| approved_by | UUID | | 审核人 |
| approved_at | TIMESTAMPTZ | | 审核时间 |
| version | INT | NOT NULL DEFAULT 1 | 乐观锁 |
| created_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |
| updated_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |

**索引：**
- `idx_questions_tenant_subject` — `(tenant_id, subject, question_type)` 加速筛选
- `idx_questions_source` — `(tenant_id, source_year, source_region)` 加速来源筛选
- `idx_questions_tsv` — GIN on `stem_tsv` 全文检索
- `idx_questions_trgm` — GIN on `stem_text gin_trgm_ops` 模糊搜索

### 3.6 question_lineage

追踪正式题的完整变更历史：

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| id | UUID | PK | |
| question_id | UUID | FK → questions.id, NOT NULL | 正式题 ID |
| draft_id | UUID | | 关联草稿 ID |
| action | ENUM | NOT NULL | created / edited / split_from / merged_from / deleted |
| changed_by | UUID | | 操作人 |
| changes | JSONB | | 变更 diff（字段级 before/after） |
| created_at | TIMESTAMPTZ | NOT NULL DEFAULT now() | |

**索引：**
- `idx_lineage_question` — `(question_id, created_at DESC)` 加速查看变更历史

### 3.7 options_json schema

```json
// 选择题（最多 A~F，6 个选项）
{ "A": "选项A文本", "B": "选项B文本", "C": "选项C文本", "D": "选项D文本" }

// 非选择题：null
// key 必须为大写字母，按字母序排列
```

### 3.8 全文检索索引

MVP 阶段使用 PostgreSQL 内置方案：

```sql
-- 生成列：自动维护 tsvector
ALTER TABLE questions ADD COLUMN stem_tsv tsvector
  GENERATED ALWAYS AS (
    to_tsvector('simple', coalesce(stem_text, '')) ||
    to_tsvector('simple', coalesce(answer_text, ''))
  ) STORED;

-- 全文检索索引
CREATE INDEX idx_questions_stem_tsv ON questions USING GIN (stem_tsv);

-- 模糊搜索索引（支持 LIKE '%关键词%'）
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX idx_questions_trgm ON questions USING GIN (stem_text gin_trgm_ops);
```

---

## 4. 状态机

### 4.1 parse_status（文件级解析状态）

**状态值：** `pending | uploaded | preprocessing | parsing | normalizing | splitting | llm_correcting | review_pending | published | failed | partially_failed`

**状态转换图：**

```
                          ┌──────────┐
                          │ pending  │
                          └────┬─────┘
                               │ 文件接收成功
                               ▼
                          ┌──────────┐
                          │ uploaded │
                          └────┬─────┘
                               │ 开始预处理
                               ▼
                        ┌──────────────┐
                        │ preprocessing│
                        └──────┬───────┘
                               │ 预处理完成
                               ▼
                          ┌─────────┐ ◄──── retry_from=parsing
                          │ parsing │
                          └────┬────┘
                               │ OCR 完成
                               ▼
                        ┌─────────────┐
                        │ normalizing │
                        └──────┬──────┘
                               │ 标准化完成
                               ▼
                          ┌──────────┐
                          │ splitting│
                          └────┬─────┘
                               │ 切题完成
                               ▼
                       ┌───────────────┐
                       │ llm_correcting│  （可选，无低置信题时跳过）
                       └───────┬───────┘
                               │ LLM 校正完成 / 跳过
                               ▼
                       ┌────────────────┐
                       │ review_pending │ ◄──── 人工可触发 LLM 校正回到 llm_correcting
                       └───────┬────────┘
                               │ 所有草稿已处理
                               ▼
                          ┌──────────┐
                          │ published│
                          └──────────┘

  任何阶段 ──失败──► failed
  部分页失败 ──────► partially_failed ──retry──► 从失败阶段继续
```

**合法转换表：**

| 当前状态 | 允许转换到 |
|----------|-----------|
| pending | uploaded, failed |
| uploaded | preprocessing, failed |
| preprocessing | parsing, failed |
| parsing | normalizing, failed, partially_failed |
| normalizing | splitting, failed |
| splitting | llm_correcting, review_pending, failed |
| llm_correcting | review_pending, failed, partially_failed |
| review_pending | llm_correcting, published |
| partially_failed | 任何先前阶段（通过 retry）, failed |
| published | （终态） |
| failed | 任何先前阶段（通过 retry） |

### 4.2 review_status（题目级审核状态）

**状态值：** `pending | corrected | rejected | published | split | merged | deleted`

**状态转换图：**

```
            ┌─────────┐
            │ pending │ ◄── 初始状态
            └────┬────┘
                 │
       ┌─────────┼──────────┐
       ▼         ▼          ▼
  ┌──────────┐ ┌──────────┐ │
  │ corrected│ │ rejected │ │
  └────┬─────┘ └─────┬────┘ │
       │             │       │
       ▼             │       │
  ┌──────────┐       │       │
  │ published│       │       │
  └──────────┘       │       │
                     ▼       ▼
特殊终态：        ┌──────────┐
  split    ── 原 draft 标记为 split，新 draft 从 pending 开始
  merged   ── 被合并的 draft 标记为 merged（不物理删除）
  deleted  ── 软删除
```

> **注**：原方案中的 `approved` 状态已删除。MVP 阶段不需要两级审批流程，`corrected` 后可直接 `publish`。如后续需要高级审核员审批场景，可加回 `approved` 状态并增加对应的 `POST /drafts/{id}/approve` 端点。

**合法转换表：**

| 当前状态 | 允许转换到 |
|----------|-----------|
| pending | corrected, published, rejected, deleted, split, merged |
| corrected | published, rejected, deleted |
| rejected | pending（重新审核）, deleted |
| published | （终态） |
| split | （终态，原 draft 不再操作） |
| merged | （终态，原 draft 不再操作） |
| deleted | （终态） |

### 4.3 文件级与题目级状态联动规则

| 规则 | 触发条件 |
|------|---------|
| 文件进入 `review_pending` | 所有页面的切题完成，且所有自动 LLM 校正任务结束（成功或失败）。 |
| 文件进入 `published` | 该文件下所有草稿的 `review_status` 均为终态（published / rejected / deleted / split / merged）。 |
| 文件回到 `llm_correcting` | 人工在审核页触发 LLM 校正时，文件状态回退。 |

---

## 5. 错误响应规范

### 5.1 错误响应格式

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "file_type is not supported",
    "details": { "allowed_types": ["pdf", "docx", "png", "jpg", "jpeg", "webp"] },
    "request_id": "req_20260602_xxx"
  }
}
```

### 5.2 HTTP 状态码

| 状态码 | 业务含义 |
|--------|---------|
| 400 | 参数格式错误、缺少必填字段 |
| 401 | 缺少或无效 token |
| 403 | 无权限访问该资源 |
| 404 | 资源不存在或已删除 |
| 409 | 幂等键冲突、草稿 version 冲突、重复发布 |
| 413 | 文件超过大小限制 |
| 415 | 不支持的文件类型 |
| 422 | 字段校验通过但业务规则不成立（如页数超限） |
| 429 | 速率超限 |
| 500 | 内部错误 |
| 503 | OCR/LLM 服务不可用 |
| 504 | 请求超时 |

### 5.3 错误码枚举

| 错误码 | HTTP | 场景 |
|--------|------|------|
| VALIDATION_ERROR | 400 | 参数校验失败 |
| MISSING_FIELD | 400 | 缺少必填字段 |
| INVALID_TOKEN | 401 | token 无效或过期 |
| ACCESS_DENIED | 403 | 无权访问该 file/draft/question |
| RESOURCE_NOT_FOUND | 404 | 资源不存在 |
| VERSION_CONFLICT | 409 | 草稿 version 不匹配 |
| DUPLICATE_PUBLISH | 409 | 重复发布同一草稿 |
| IDEMPOTENCY_CONFLICT | 409 | 相同 Idempotency-Key 但请求体不同 |
| FILE_TOO_LARGE | 413 | 文件超过 100MB |
| UNSUPPORTED_FORMAT | 415 | 不支持的文件类型 |
| MIME_MISMATCH | 415 | 扩展名与实际 MIME 不符 |
| PAGE_LIMIT_EXCEEDED | 422 | PDF 超过 200 页 |
| BINDING_FAILED | 422 | BlockBinder 模糊匹配失败，绑定关系未建立 |
| TASK_NOT_RETRYABLE | 422 | 当前状态不允许重试 |
| DRAFT_NOT_PUBLISHABLE | 422 | 草稿缺少必填字段（如题干为空） |
| SPLIT_NOT_ALLOWED | 422 | 已发布/已删除的草稿不能拆分 |
| RATE_LIMITED | 429 | 请求频率超限 |
| PARSE_TIMEOUT | 504 | OCR 解析超时 |
| LLM_SERVICE_UNAVAILABLE | 503 | LLM 服务不可用 |
| LLM_SCHEMA_INVALID | 500 | LLM 返回不符合 schema |
| OCR_SERVICE_UNAVAILABLE | 503 | MinerU API 服务不可用 |
| INTERNAL_ERROR | 500 | 未预期的内部错误 |

---

## 6. API 接口详细规范

### 6.1 文件与任务接口

#### POST /api/v1/files/upload

上传文件并创建异步解析任务。

```
Headers:
  Authorization: Bearer <token>
  Idempotency-Key: <uuid>

Body: multipart/form-data
  file:          (required) 上传的文件
  subject:       (optional) 学科，如 "math"
  stage:         (optional) 学段，如 "junior"
  grade:         (optional) 年级，如 "grade_9"
  source_name:   (optional) 来源名称，如 "2023上海中考卷一"
  source_year:   (optional) 来源年份，如 2023
  source_region: (optional) 来源地区，如 "上海"
  license_type:  (optional) 版权类型，self / adapted / reference

202 Accepted:
{
  "file_id": "uuid",
  "task_id": "uuid",
  "parse_status": "uploaded",
  "polling_url": "/api/v1/tasks/{task_id}"
}
```

#### GET /api/v1/files/{file_id}

查询文件解析状态。

```
200 OK:
{
  "file_id": "uuid",
  "filename": "期中试卷.pdf",
  "file_type": "pdf",
  "subject": "math",
  "stage": "junior",
  "grade": "grade_9",
  "total_pages": 12,
  "parse_status": "review_pending",
  "draft_count": 25,
  "low_confidence_count": 4,
  "error": null,
  "created_at": "2026-06-02T08:00:00Z",
  "updated_at": "2026-06-02T08:03:20Z"
}
```

#### GET /api/v1/files/{file_id}/pages

查询页面图与 OCR 结果。支持 `?page_no=3` 过滤单页。

```
200 OK:
{
  "file_id": "uuid",
  "total_pages": 12,
  "pages": [
    {
      "page_no": 1,
      "page_image_url": "/storage/pages/file_xxx/page_1.png",
      "markdown_url": "/storage/pages/file_xxx/page_1.md",
      "json_url": "/storage/pages/file_xxx/page_1.json"
    }
  ]
}
```

#### POST /api/v1/files/{file_id}/retry

重试失败阶段。仅 `failed` / `partially_failed` 状态可调用。

```json
// Request
{
  "retry_from": "parsing",
  "page_range": [23, 24, 25]
}

// 202 Accepted
{
  "task_id": "uuid",
  "parse_status": "parsing",
  "polling_url": "/api/v1/tasks/{task_id}"
}
```

- `retry_from` 可选值：`parsing` | `normalizing` | `splitting` | `llm_correcting`
- `page_range` 可选；不传则重试所有失败页

#### DELETE /api/v1/files/{file_id}

软删除文件及关联数据。

```
204 No Content
```

- 关联草稿标记 `review_status=deleted`
- 已发布的 `questions` 保留不删除

#### GET /api/v1/tasks/{task_id}

轮询异步任务进度。

```
200 OK:
{
  "task_id": "uuid",
  "stage": "splitting",
  "progress": 0.65,
  "started_at": "2026-06-02T08:00:05Z",
  "finished_at": null,
  "error": null
}
```

### 6.2 草稿题接口

#### GET /api/v1/question-drafts

按文件和审核状态查询草稿题。

**查询参数：** `file_id`（必填）、`review_status`、`min_confidence`、`need_llm_correction`、`page`、`page_size`

```
200 OK:
{
  "total": 25,
  "page": 1,
  "page_size": 20,
  "items": [ ... ]
}
```

#### GET /api/v1/question-drafts/{draft_id}

读取单道草稿题完整信息。

```
200 OK:
{
  "draft_id": "uuid",
  "file_id": "uuid",
  "question_no": 5,
  "raw_markdown": "...",
  "stem_text": "已知二次函数 y = ax² + bx + c ...",
  "options_json": { "A": "...", "B": "...", "C": "...", "D": "..." },
  "answer_text": "B",
  "solution_text": "...",
  "question_type": "choice",
  "source_pages": [{"page_no": 3, "bbox": {"x1": 100, "y1": 200, "x2": 900, "y2": 600}}],
  "source_bbox": {"x1": 100, "y1": 200, "x2": 900, "y2": 600},
  "figures": ["/storage/assets/file_xxx/fig_003.png"],
  "formulas": [],
  "confidence": 0.82,
  "need_llm_correction": false,
  "llm_status": "skipped",
  "review_status": "pending",
  "review_comment": null,
  "version": 1,
  "created_at": "2026-06-02T08:03:00Z",
  "updated_at": "2026-06-02T08:03:00Z"
}
```

#### PATCH /api/v1/question-drafts/{draft_id}

修改草稿字段。**必须携带 version（乐观锁）。**

```json
// Request
{
  "version": 3,
  "stem_text": "已校正题干",
  "options_json": { "A": "...", "B": "...", "C": "...", "D": "..." },
  "answer_text": "B",
  "solution_text": "...",
  "question_type": "choice",
  "review_comment": "人工修正选项换行"
}

// 200 OK
{
  "draft_id": "uuid",
  "version": 4,
  "review_status": "corrected",
  "updated_at": "2026-06-02T10:20:30Z"
}

// 409 CONFLICT（version 不匹配）
{
  "error": {
    "code": "VERSION_CONFLICT",
    "message": "Draft version conflict, current version is 4",
    "request_id": "req_xxx"
  }
}
```

#### POST /api/v1/question-drafts/{draft_id}/llm-correct

手动触发 LLM 校正。只允许 `pending` / `corrected` / `rejected` 状态。

```
202 Accepted:
{
  "task_id": "uuid",
  "llm_status": "correcting",
  "polling_url": "/api/v1/tasks/{task_id}"
}
```

#### POST /api/v1/question-drafts/{draft_id}/split

将一道草稿拆分为两道。

```json
// Request（二选一）
{
  "split_after_block_id": "b_000045"
  // 或
  "split_after_line": 12
}

// 201 Created
{
  "original_draft_id": "uuid",
  "original_status": "split",
  "new_drafts": [
    { "draft_id": "uuid_1", "question_no": 5, "review_status": "pending", "version": 1 },
    { "draft_id": "uuid_2", "question_no": 6, "review_status": "pending", "version": 1 }
  ]
}
```

**约束：** 仅 `pending` / `corrected` / `rejected` 状态可拆分；已发布/已删除的草稿不可拆分。

#### POST /api/v1/question-drafts/{draft_id}/merge

将两道草稿合并为一道。

```json
// Request
{
  "target_draft_id": "uuid_of_target"
}

// 200 OK
{
  "merged_draft_id": "uuid",
  "source_status": "merged",
  "target_status": "merged",
  "new_draft": {
    "draft_id": "uuid_new",
    "question_no": 5,
    "review_status": "pending",
    "version": 1
  }
}
```

**约束：** 两道草稿必须属于同一文件；均不能是终态。

#### POST /api/v1/question-drafts/{draft_id}/publish

确认入库，将草稿复制为正式题。

```json
// Request
Headers: Idempotency-Key
{
  "subject": "math",
  "stage": "junior",
  "grade": "grade_9",
  "quality_status": "published"
}

// 201 Created
{
  "question_id": "uuid",
  "draft_id": "uuid",
  "quality_status": "published"
}
```

**发布前校验：**
- `stem_text` 不为空
- `question_type` 已确定（不为 unknown）
- `review_status` 为 `corrected`、`pending` 或 `rejected`
- 未重复发布（幂等 key 或 draft_id 去重）

#### POST /api/v1/question-drafts/batch-publish

批量发布多道草稿。

```json
// Request
Headers: Idempotency-Key
{
  "draft_ids": ["uuid1", "uuid2", "uuid3"],
  "subject": "math",
  "stage": "junior",
  "grade": "grade_9"
}

// 207 Multi-Status
{
  "succeeded": [
    { "draft_id": "uuid1", "question_id": "uuid_q1" },
    { "draft_id": "uuid2", "question_id": "uuid_q2" }
  ],
  "failed": [
    { "draft_id": "uuid3", "error_code": "DRAFT_NOT_PUBLISHABLE", "message": "stem_text is empty" }
  ]
}
```

#### DELETE /api/v1/question-drafts/{draft_id}

软删除草稿（`review_status=deleted`）。

```
204 No Content
```

### 6.3 正式题库接口

#### GET /api/v1/questions/search

全文检索正式题库。

**查询参数：**

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| q | string | 否 | 关键词（支持全文检索和模糊搜索） |
| subject | string | 否 | 学科筛选 |
| stage | string | 否 | 学段筛选 |
| grade | string | 否 | 年级筛选 |
| question_type | string | 否 | 题型筛选 |
| has_answer | bool | 否 | 是否有答案 |
| source_year | int | 否 | 来源年份筛选 |
| source_region | string | 否 | 来源地区筛选 |
| license_type | string | 否 | 版权类型筛选 |
| created_after | date | 否 | 创建时间起始 |
| created_before | date | 否 | 创建时间截止 |
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 20，最大 100 |

```
GET /api/v1/questions/search?q=二次函数&subject=math&question_type=choice&created_after=2026-01-01&page=1&page_size=20

200 OK:
{
  "total": 125,
  "page": 1,
  "page_size": 20,
  "items": [
    {
      "question_id": "uuid",
      "question_type": "choice",
      "stem_text": "已知二次函数 y = ax² + bx + c 的图像过点 (1, 0)...",
      "stem_highlight": "已知<b>二次函数</b> y = ax² + bx + c 的图像过点 (1, 0)...",
      "answer_text": "B",
      "source_file_id": "uuid",
      "subject": "math",
      "stage": "junior",
      "grade": "grade_9",
      "created_at": "2026-06-02T10:00:00Z"
    }
  ]
}
```

#### GET /api/v1/questions/{question_id}

读取正式题详情。返回完整字段 + 来源信息。

#### PATCH /api/v1/questions/{question_id}

编辑正式题。必须携带 `version`。变更自动写入 `question_lineage`。

#### DELETE /api/v1/questions/{question_id}

软删除正式题（`quality_status=deleted`）。

```
204 No Content
```

---

## 7. 后台任务与重试规范

| 队列 | 任务 | 默认并发 | 超时 | 重试策略 |
|------|------|----------|------|----------|
| `parse` | 文件预处理、MinerU 解析 | 每 worker 1~2 | 10 min / 50 页 | 指数退避 3 次；页级失败进入 `partially_failed` |
| `default` | 标准化、规则锚点提取、坐标绑定 | CPU 核数 | 5 min | 可安全重跑；失败保留上游产物 |
| `llm` | LLM 语义切题、自动/手动 LLM 校正 | 2~4 | 切题 60s/窗口；校正 30s/草稿 | schema 失败重试 1 次；服务失败最多 2 次，切题失败走规则降级草稿 |
| `maintenance` | 指标聚合、清理临时文件、生成修正规则报告 | 1 | 30 min | 失败告警，不影响主链路 |

**任务幂等要求：**
- Worker 启动时先读取当前 `parse_status`、版本字段和阶段产物，确认是否需要继续执行。
- 写数据库与写文件采用“先临时路径、校验成功后 rename/commit”的方式，避免半成品被下游读取。
- 外部调用（MinerU/LLM）必须记录请求摘要、响应摘要、耗时、错误码；日志不得包含 token 或完整敏感文件内容。
- `retry_from` 只能选择已经存在上游产物的阶段；否则返回 `422 INVALID_RETRY_STAGE`。

## 8. LLM 切题与校正规则

### 8.1 触发条件

LLM 在两个场景中使用：

| 场景 | 触发方式 | 说明 |
|------|----------|------|
| 语义切题 | 自动触发，作为默认切题主路径 | 对 Markdown 窗口输出题目边界、字段和来源 block 范围；规则锚点只作为输入和校验。 |
| 字段校正 | `confidence < 0.65`、关键字段缺失、LLM 切题后校验冲突、人工点击“重新 LLM 校正” | 对单道草稿补校字段和完整性判断，不新增原文没有的内容。 |

**说明**：高置信题（≥ 0.85）默认不再做二次字段校正，但其首次切题仍由 LLM 完成。

### 8.2 输入规范

```
语义切题输入:
├── markdown_window     当前 1~3 页或 4k~8k tokens 文本窗口
├── normalized_blocks   当前窗口 OCR block 摘要（block_id/page_no/text/bbox）
├── rule_anchors        规则层提取的候选题号、选项、答案/解析标题、页码锚点
├── prev_context        上一窗口最后一题摘要（≤ 200 字）
└── next_context        下一窗口开头片段（≤ 200 字）

字段校正输入:
├── raw_markdown        单题原始 Markdown 片段
├── draft_result        当前草稿字段（JSON）
├── validation_errors   schema/锚点/block 绑定校验错误
├── prev_context        前一题的题干摘要（≤ 200 字）
├── next_context        后一题的题干摘要（≤ 200 字）
└── source_block_ids    关联的 OCR block ID 列表
```

**Prompt 安全规则：**
- OCR 文本作为 `data` 字段传入，**不拼入 system prompt**
- 使用 `===DATA_START===` / `===DATA_END===` 分隔符隔离用户数据和指令
- 输出必须通过 JSON schema 校验

### 8.3 输出 schema

语义切题输出：

```json
{
  "questions": [
    {
      "question_no": "",
      "stem_text": "",
      "options_json": { "A": "", "B": "", "C": "", "D": "" },
      "answer_text": "",
      "solution_text": "",
      "question_type": "choice | fill_blank | subjective | proof | unknown",
      "source_block_ids": [],
      "source_pages": [{ "page_no": 1, "bbox": null }],
      "is_complete": true,
      "problems": [],
      "confidence": 0.0
    }
  ],
  "window_problems": []
}
```

字段校正输出：

```json
{
  "question_no": "",
  "stem_text": "",
  "options_json": { "A": "", "B": "", "C": "", "D": "" },
  "answer_text": "",
  "solution_text": "",
  "question_type": "choice | fill_blank | subjective | proof | unknown",
  "is_complete": true,
  "problems": [],
  "confidence": 0.0
}
```

**约束：**
- 不得补写原文没有的答案/解析
- 缺失字段置空字符串或 null
- 疑似不完整时 `is_complete=false` 并说明 `problems`
- 语义切题输出的 `source_block_ids` 必须来自输入 block 列表，不得编造 block_id

### 8.4 模型参数

| 参数 | 值 |
|------|------|
| temperature | 0 ~ 0.2 |
| timeout | 切题 60s/窗口；校正 30s/题 |
| max_tokens | 切题 4096；校正 2048 |
| schema 校验失败重试 | 最多 1 次 |

### 8.5 审计字段

每次 LLM 调用必须记录：

| 字段 | 说明 |
|------|------|
| llm_task_type | split / correct |
| llm_model | 模型标识 |
| prompt_version | 切题或校正 prompt 模板版本 |
| input_hash | 输入内容的 SHA-256 |
| output_json | LLM 原始输出 |
| latency_ms | 调用耗时 |
| error_code | 错误码（成功为空） |

### 8.6 失败策略

- LLM 切题失败**不阻断人工审核**：使用规则锚点生成降级草稿，标记 `splitter_status=llm_failed_rule_fallback`，置信度最高 0.50
- LLM 校正失败时草稿标记 `llm_status=failed`
- 前端展示原草稿结果，并提示“LLM 处理失败，请人工审核”

### 8.7 安全限制

- LLM **只能更新 `question_drafts`**，不直接写 `questions`
- 发布必须由人工动作或明确的审核规则触发

---

## 9. 置信度评分算法

### 9.1 加分项

| 评分项 | 分值 | 条件 |
|--------|------|------|
| LLM 语义切题通过 | +0.20 | LLM 输出通过 schema 校验，且题目边界与上下文一致 |
| 题干长度合理 | +0.20 | 20 ~ 500 字 |
| 选择题选项完整 | +0.15 | A~D 均非空（非选择题此项不适用，直接给满分） |
| 答案字段识别成功 | +0.15 | 答案非空 |
| 解析字段识别成功 | +0.10 | 解析非空 |
| block 坐标绑定成功 | +0.10 | source_bbox 非空 |
| LLM 判断完整 | +0.10 | `is_complete=true` 且无高危 `problems` |

### 9.2 惩罚项

| 评分项 | 分值 | 条件 |
|--------|------|------|
| LLM 与规则锚点冲突 | -0.15 | LLM 边界/题号与 rule_anchors 明显冲突且无法解释 |
| 跨页题 | -0.05 | 题目跨越 2 页或以上 |
| bbox 绑定失败 | -0.10 | source_bbox 为空或 LLM 返回的 source_block_ids 覆盖率不足 |
| 题干过短或过长 | -0.10 | < 10 字或 > 1000 字 |
| 选项存在重复或空值 | -0.10 | 选择题选项有空值或内容重复 |

### 9.3 计算公式

```
confidence = max(0.0, min(1.0, base + sum(bonuses) + sum(penalties)))
```

其中 `base = 0.0`，所有加减分项叠加后 clamp 到 [0, 1]。

### 9.4 审核策略

| 置信度区间 | 处理策略 |
|------------|----------|
| 0.85 ~ 1.00 | 高可信，正常审核，可排在审核队列后面。 |
| 0.65 ~ 0.85 | 普通，进入人工审核。 |
| 0.40 ~ 0.65 | 低可信，前端标红，建议 LLM 校正。 |
| < 0.40 | 疑似失败，整题或整页重点复核。 |

### 9.5 自动 LLM 触发条件

```
need_llm_correction = (
    confidence < 0.65
    or stem_text is empty
    or (question_type == 'choice' and any option is empty)
    or llm_split_result conflicts with rule_anchors
    or source_block_ids coverage is insufficient
    or manual_trigger
)
```

### 8.8 规则降级切题器补充约束（2026-06）

当 LLM 切题失败并进入规则降级时，规则切题器应遵循以下实现细节：

- 全局答案区只由独立 `答案/参考答案` 标题，或包含多个题号答案的集中答案行触发；单题内联 `答案：`、`解析：` 属于当前题字段。
- 数字题号分为结构化题号和普通题号。普通题号需要题目语义词命中，不能只凭 LaTeX、等号或括号判断为新题。
- 选项行、答案行、解析行、年份、日期、章节号、单独页码必须先进入 false-positive 过滤。
- 规则降级输出必须带 `splitter_version` 和 `input_hash`；若人工发现误切/漏切，应把原 Markdown 片段加入 `tests/test_splitter.py` 或专门回归样本集。
- 降级草稿最高置信度仍不得超过 0.50，前端审核页必须明显提示需要人工确认。
