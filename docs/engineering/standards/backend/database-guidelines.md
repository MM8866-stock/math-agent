# 数据库规范

> 本文说明项目中的数据库使用约定。

---

## 概览

- 主数据库为 PostgreSQL，使用 SQLAlchemy 2.x 声明式 ORM；模型共享 `backend/app/database.py` 中的 `Base`。
- FastAPI 请求使用异步 `AsyncSession` / asyncpg；Celery 任务使用同步 `Session` / psycopg2，避免在同步任务内管理事件循环。
- 新的 ORM 查询使用 SQLAlchemy `select()` 表达式。需要 PostgreSQL 专属能力时（如 JSONB、向量、GIN 或部分索引）明确其数据库依赖。
- 表结构变更通过 `backend/alembic/versions/` 中的 Alembic 迁移管理。新增模型必须在 `backend/app/models/__init__.py` 登记，迁移与 ORM 元数据保持一致。
- HTTP 请求会话由 `get_async_session` 在请求正常结束时提交、异常时回滚；Celery 任务使用自己的同步会话和事务边界。一个业务动作涉及数据库与文件、队列或外部 API 时，应明确哪些副作用能回滚、哪些需要补偿。

---

## 查询与写入模式

使用 `select()` 和绑定参数构造查询；按业务唯一标识查找，写入后需要主键或数据库生成值时使用 `flush()`。多行数据按业务顺序明确排序；`created_at` 可能相同，不能单独作为稳定次序依据。重复数据库往返时先确认是否可批量读取或写入，避免逐行查询。

### 场景：发布时回填来源关联

#### 1. 适用范围与触发条件

- 触发条件：将 `QuestionDraft` 发布为 `Question`，且草稿可能归属于 `zjw_question_draft_links` 这类特定来源追踪表。
- 适用范围：所有将“草稿到来源”的证据存放在 `question_drafts` 之外的来源集成。

#### 2. 接口与数据关系

- 服务边界：`publish_draft_to_question(db, draft_id, body)`、`publish_draft_to_existing_question(db, draft_id, body)` 和 `batch_publish_drafts(db, body)`。
- 来源追踪行：`zjw_question_draft_links.draft_id -> question_drafts.id`。
- 已发布目标：`zjw_question_draft_links.question_id -> questions.id`，状态为 `status='published'`。

#### 3. 约定

- 发布时除了创建 `questions` 记录和 `question_lineage`，还必须为已发布的 `draft_id` 回填所有有效的来源追踪行。
- 使用草稿更新已有 `questions` 记录时，同样必须履行回填约定：将刷新草稿对应的来源追踪行设为 `published`，并关联到已有的 `question_id`。
- 回填逻辑应放在发布服务中，而不是 ZJW API 路由中。通用审核端点也可以触发发布，因此只在特定路由内回填并不完整。
- 回填必须保留历史来源记录。来源追踪表不得对 `(tenant_id, question_id)` 强制全局唯一；刷新或更新流程可能会为同一道正式题保留多个来源版本。
- 同一 `question_id` 已有的 `published` 来源追踪行必须继续保留已发布状态。不能仅因为较新的刷新草稿更新了正式题，就覆盖或删除旧关联。
- 来源表有当前记录指针（例如 `zjw_source_questions.current_question_id`）时，应更新新发布来源题目的指针，不要改写旧来源题目记录。

#### 4. 校验与错误处理表

- 草稿没有来源追踪行：正常发布，不需要回填来源。
- 草稿有有效的来源追踪行：发布成功，并设置 `question_id`，状态改为 `published`。
- 刷新草稿更新已有正式题：更新成功，正式题版本递增，刷新关联变为 `published`，同一道题此前已发布的关联仍可查询。
- 批量发布：每个成功发布的草稿都在各自的事务边界内执行相同回填。
- 重复发布或校验失败：不修改任何来源关联。

#### 5. 正例、基准情况与反例

- 正例：发布 ZJW 草稿后，`zjw_question_draft_links.question_id` 与响应中的 `question_id` 相同，关联状态变为 `published`。
- 正例：通过 `publish-to-question` 用刷新后的 ZJW 草稿更新已有正式题；原始发布关联和刷新后的发布关联都指向同一个 `question_id`。
- 基准情况：普通 PDF 草稿没有 ZJW 关联，发布时不操作 ZJW 表。
- 反例：通用发布端点创建了 `questions` 记录，却让来源关联保持有效状态且 `question_id=null`；来源抽屉或历史视图因此无法追踪正式题。
- 反例：刷新更新覆盖或取代旧的已发布关联，使正式题只保留最新来源版本。

#### 6. 验证要求

- 单条发布验证：为草稿创建来源追踪关联，发布草稿，并检查 `question_id` 和 `status`。
- 批量发布验证：为批量发布的草稿创建来源追踪关联，并检查相同字段。
- 刷新更新验证：先发布一个 ZJW 草稿，再用刷新后的 ZJW 草稿更新同一道正式题，并检查两条历史关联仍都指向该正式题。
- 既有的非 ZJW 发布验证也必须继续通过。

#### 7. 错误写法与正确写法

错误写法：

```python
question = build_question_from_draft(draft, body, source_file)
db.add(question)
await db.flush()
await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
```

正确写法：

```python
question = build_question_from_draft(draft, body, source_file)
db.add(question)
await db.flush()
await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
await link_zjw_source_to_question(db, draft_id=draft.id, question_id=question.id)
```

---

### 场景：查询正式题的来源历史

#### 1. 适用范围与触发条件

- 触发条件：正式 `Question` 详情页需要显示特定来源的历史记录，尤其是刷新草稿更新已有题目之后。
- 适用范围：在 `zjw_question_draft_links` 等关联表中保存历史关联的来源集成。

#### 2. 查询约定

- 对外接口：`GET /api/v1/questions/{question_id}/zjw-source-history`。
- 查询从正式题的 `questions.id` 开始，先确认题目未删除，再筛选 `zjw_question_draft_links.question_id == questions.id` 且 `tenant_id` 一致的关联行。
- 通过 `zjw_source_questions`、`zjw_source_papers` 和 `zjw_split_runs` 关联，返回来源版本、来源顺序、试卷 URL/标题、切分运行、渲染、文件和处理任务信息。

#### 3. 约定

- 不要只凭 `questions.source_file_id` 或 `questions.source_draft_id` 推断正式题的来源历史。这些字段标识当前正式题素材，不代表完整来源历史。
- 历史响应必须包含该 `question_id` 的所有已发布历史关联，包括刷新更新前发布的旧来源版本。
- “当前来源”标记必须明确。优先判断 `questions.source_draft_id == link.draft_id`；只有不存在来源草稿时，才将来源题目的当前指针作为后备判断。
- 端点默认应返回轻量级历史摘要。原始 HTML、预览 PNG 字节和切分报告等大体积产物应通过各自的来源或资源端点获取。

#### 4. 验证要求

- 发布一个 ZJW 草稿，再用刷新后的 ZJW 草稿更新同一道正式题。
- 检查历史端点按稳定顺序返回两个来源版本，并将刷新后的关联标记为当前来源。
- 检查响应包含渲染、切分运行、文件和任务标识符，使前端可以准确提供追踪导航，无须根据 `file_id` 猜测。

#### 5. 错误写法与正确写法

错误写法：

```python
links = await db.execute(
    select(ZjwQuestionDraftLink).where(ZjwQuestionDraftLink.draft_id == question.source_draft_id)
)
```

正确写法：

```python
links = await db.execute(
    select(ZjwQuestionDraftLink).where(
        ZjwQuestionDraftLink.tenant_id == question.tenant_id,
        ZjwQuestionDraftLink.question_id == question.id,
    )
)
```

---

### 场景：MinerU 外部调用预算的依据

#### 1. 适用范围与触发条件

- 触发条件：根据 `processing_tasks.stages` 计算导入批次的 MinerU 成本计数，尤其是组卷网每份试卷只调用一次的导入流程。
- 适用范围：任何报告付费外部解析服务 `planned_calls`、`actual_calls` 或 `reused_calls` 的查询或 API 响应。

#### 2. 接口与数据关系

- 阶段状态写入接口：`mark_mineru_external_call_started(stages, batch_id=...) -> stages`。
- 阶段状态读取接口：`has_mineru_external_call_started(stages) -> bool`。
- 预算查询接口：`compute_batch_mineru_call_budget(db, tenant_id=..., import_batch_id=...)`。
- 持久化证据：`processing_tasks.stages["mineru"].external_call_started == true`，以及 `processing_tasks.stages["mineru"].mineru_batch_id == <external batch id>`。

#### 3. 约定

- `actual_calls` 表示该批次确实已开始向 MinerU 提交外部请求，不能仅因为本地任务进入 MinerU 阶段就计数。
- MinerU 阶段只能在 `submit_file()` 返回批次 ID 后写入外部调用标记。提交前的校验失败、令牌缺失、路径解析失败，以及提交前的本地取消都不得设置该标记。
- 预算查询必须依据标记或批次 ID 计算 `actual_calls`，不得仅依据 `status in {"running", "failed", "succeeded"}` 计数。
- 重试任务只有在自身 MinerU 阶段带有该标记时才计为实际调用。没有标记的失败重试属于本地或提交前失败。
- 跨批次复用旧的成功 `File`、`ProcessingTask` 或 MinerU 结果时，应计入 `reused_calls`，不能计入当前批次的 `actual_calls`。

#### 4. 校验与错误处理表

- 提交前缺少 `MINERU_TOKEN`：任务可能失败，但 `actual_calls=0`。
- `submit_file()` 返回 `batch_id` 后轮询失败：该试卷的 `actual_calls=1`。
- 从 MinerU 阶段重试但在提交前失败：`actual_calls=0`。
- 从 MinerU 阶段重试并取得新的 `batch_id` 后失败：`actual_calls=1`。
- 当前渲染复用另一批次已成功的 MinerU 任务：当前批次 `reused_calls += 1`，`actual_calls` 不变。

#### 5. 正例、基准情况与反例

- 正例：组卷网批次含三份已渲染试卷但缺少令牌时，返回 `planned_calls=3`、`actual_calls=0`、`reused_calls=0`。
- 正例：一份试卷取得 `mineru_batch_id` 并进入 MinerU 轮询，之后轮询失败；批次报告 `actual_calls=1`。
- 基准情况：普通非组卷网文件导入仍可从 `stages` 显示阶段状态，但成本统计必须依据明确的外部调用证据。
- 反例：将 `error="MinerU token is not configured"` 的 MinerU 阶段失败计为 `actual_calls=1`。
- 反例：将刷新批次复用的旧成功任务计作一次新的付费调用。

#### 6. 验证要求

- 通过 MinerU 阶段或预算查询验证 `mark_mineru_external_call_started()` / `has_mineru_external_call_started()`。
- 验证没有标记的 MinerU 阶段失败时，预算仍保持 `actual_calls=0`。
- 验证带有 `mineru_batch_id` 的失败重试任务会增加 `actual_calls`。
- 验证令牌缺失时 API 或批次详情返回终态 `failed`，且 `running_count=0`、`actual_calls=0`。
- 真实端到端报告应记录失败的 MinerU 任务是否带有 `mineru_batch_id`。

#### 7. 错误写法与正确写法

错误写法：

```python
status = task.stages["mineru"]["status"]
if status in {"running", "failed", "succeeded"}:
    actual_calls += 1
```

正确写法：

```python
if has_mineru_external_call_started(task.stages):
    actual_calls += 1
```

## 数据库迁移

- 迁移放在 `backend/alembic/versions/`，使用单一连续的 `revision` / `down_revision` 链；文件名和迁移说明应能概括本次结构或数据变化。
- 修改 ORM 后先生成候选迁移，再人工核对迁移操作、默认值、约束、索引以及升级/降级顺序。自动生成结果不能代替迁移审查；数据回填、部分索引和 PostgreSQL 特性可能需要手写操作。
- 新增或修改迁移后，使用 CI 的临时 PostgreSQL 服务或明确隔离的临时数据库执行 `.venv/bin/python -m alembic upgrade head` 与 `.venv/bin/python -m alembic check`（CI 使用 `alembic upgrade head`、`alembic check`）。不要擅自将迁移应用到本机共享数据库；部署按仓库根 `AGENTS.md` 的主工作树流程执行。
- 能安全回退的迁移提供准确的 `downgrade()`；不可逆的数据变化须在迁移说明中明确，不能编写会假装恢复数据的空降级。
- 数据库元数据和迁移不一致时先定位差异来源，不要通过删除模型注册、跳过检查或修改既有迁移来消除报错。

常用命令（均从 `backend/` 目录执行）：

~~~bash
.venv/bin/python -m alembic revision --autogenerate -m "describe_change"
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic check
~~~

---

## 命名约定

- 表名、字段名、枚举名和约束/索引名使用小写 `snake_case`。现有核心实体表多为复数名，如 `questions`、`papers`、`model_provider_models`；关系表按关系含义命名，如 `paper_questions`。
- 列名使用能表达业务含义的英文标识；外键字段以被引用对象的实体名加 `_id` 表达，如 `paper_id`、`question_id`。
- 普通索引沿用 `idx_<table>_<columns_or_purpose>`，唯一约束/索引沿用 `uq_<table>_<columns_or_purpose>`，具名外键沿用 `fk_<table>_<column>`。例如 `idx_question_candidates_embedding_stale`、`uq_model_provider_models_provider_model`。
- 新索引只为明确的查询、唯一性或并发约束服务；复合索引的列顺序应对应实际过滤和排序路径。沿用现有 PostgreSQL 部分索引等定义时，迁移与 ORM 元数据保持同步。
- 既有迁移中的旧命名是历史事实。新增内容采用上述当前模式，不为统一风格而重命名线上对象。

---

## 常见问题

- 草稿发布后，不得让其特定来源的草稿关联行仍处于 `active` 状态。来源证据行属于正式题追踪约定的一部分。
