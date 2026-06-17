# 导入流程三段式拆分计划

- **日期**: 2026-06-18
- **分支**: `codex/split-import-pipeline`（从 `codex/import-resilience-fixes` 切出）
- **状态**: ✅ 已落地大部分核心能力，少量历史测试待清理
- **优先级**: P1
- **决策来源**: 与用户确认 —— 全链路拆分（含 DB/API/前端）+ 显式 dispatcher + `.delay()` 串联 + 基于 `retry_from` 的阶段重试

---

## 1. 背景与现状（已探索确认）

当前导入链路当前仍是**单个巨型 Celery 任务** `parse_file_pipeline(file_id, task_id)`
（`backend/app/tasks/parse_tasks.py:256`），在一个任务里串行跑完 7 个细粒度阶段：

```
preprocessing → mineru_submitting → mineru_polling → normalizing
→ splitting(切题) → binding(建 draft) → classifying(分类)
```

- 状态靠**一个** `ProcessingTask` 行 + 镜像到 `File.parse_status`。
- 进度用硬编码带宽：`0.05 / 0.20 / 0.50 / 0.65–0.85 / 0.95–1.0`
  （`parse_tasks.py` 内 `_update_stage` 调用处）。
- 前端轮询单个 `task_id`（`frontend/src/app/page.tsx:520` `startPolling`，3s 间隔）。
- `ProcessingTask.retry_from` 字段已预留但**从未被任务逻辑读取**（`files.py:528` 存了值，`parse_tasks.py` 忽略它）。
- 取消靠 `revoke(task.celery_task_id, terminate=True)`（`files.py:587`）+ 任务内协作式 `_raise_if_canceled`。
- `TaskStage` / `ParseStatus` 枚举已覆盖所有细粒度状态（无需新增枚举值）。

本次目标不是只把大任务拆成三个 worker，而是进一步拆成两层：

1. **dispatcher（调度层）**：决定本次从哪一阶段开始、是否跳过前置阶段、下一阶段投递给谁。
2. **stage worker（执行层）**：`parse_mineru_task` / `split_questions_task` / `classify_drafts_task`，每个只执行单个阶段。

**关键文件位置**（本次都会改到）：

| 文件 | 作用 |
|---|---|
| `backend/app/tasks/parse_tasks.py` | 单任务 `parse_file_pipeline`（要拆）+ `llm_correct_draft`（不动） |
| `backend/app/tasks/celery_app.py:12` | `include=["app.tasks.parse_tasks"]` |
| `backend/app/models/processing_task.py` | `ProcessingTask` 模型 + `TaskStage`/`TaskStatus`/`TaskType` 枚举 |
| `backend/app/models/file.py` | `File` + `ParseStatus` 枚举 |
| `backend/app/api/files.py` | upload(:207) / retry(:503) / delete(:553) 派发任务 |
| `backend/app/api/tasks.py` | `GET /tasks/{task_id}` 聚合进度 |
| `backend/app/schemas/task.py` | `TaskStatusResponse` |
| `backend/app/database.py` | `SyncSessionLocal`（Celery）/ `get_async_session`（FastAPI） |
| `frontend/src/lib/api.ts` | `TaskStatus` / `FileRetryRequest` 类型 + API 函数 |
| `frontend/src/app/page.tsx` | 上传 + 轮询 + 进度展示 |
| `frontend/src/app/files/page.tsx` | 文件库列表（parse_status 文案映射，无需改枚举） |
| `backend/alembic/versions/` | 迁移链 `0001`→…→`0007_add_dedup_hashes` |

---

## 2. 三阶段边界定义

三阶段完全通过 **DB + 存储** 解耦，**不依赖跨任务内存对象**。这正是拆分价值所在 —— 每阶段可独立重试。

| 步骤 key | 中文名 | 输入 | 产物（落库/落盘） | 对应旧细粒度 `TaskStage` |
|---|---|---|---|---|
| `mineru` | MinerU 解析 | `File.storage_path` | `OcrBlock` 行、`ParsedPage` 行、`{STORAGE_ROOT}/{file_id}/mineru_output/full.md`、`file.total_pages` | `preprocessing` / `mineru_submitting` / `mineru_polling` / `normalizing` |
| `split` | 切题 | 从 `OcrBlock` 表重建 `page_blocks` + 读 `full.md` | `QuestionDraft` 行（含 confidence/binding/quality/去重 hash/ingestion issues） | `splitting` / `binding` |
| `classify` | 分类 | 该文件的 `QuestionDraft` | drafts 的知识点/难度元数据、`QuestionMetadataSuggestion` 行 | `classifying` |

> **切题阶段如何从 DB 重建输入**（核心解耦点）：
> 现有代码 `parse_tasks.py:343-359` 已展示如何从 `blocks`（内存对象）构造 `page_blocks`。
> 拆分后改为从 `OcrBlock` 表 `select(...).where(file_id=...)` 取出同样的字段
> （`block_type`/`markdown_text`/`text`/`page_no`/`reading_order`），重建 `page_payloads`。
> `full_md` 从 `{storage_root}/mineru_output/full.md` 读取（mineru 阶段已落盘），
> 或 fallback 到 `ParsedPage.markdown_path`。

---

## 3. 改动清单（文件级）

### 3.1 数据模型 — `backend/app/models/processing_task.py`

- 新增枚举：
  ```python
  class PipelineStep(str, enum.Enum):
      mineru = "mineru"
      split = "split"
      classify = "classify"
  ```
- 新增映射函数（细粒度 `TaskStage` → 粗粒度 `PipelineStep`）：
  ```python
  STEP_BY_STAGE = {
      TaskStage.preprocessing: PipelineStep.mineru,
      TaskStage.mineru_submitting: PipelineStep.mineru,
      TaskStage.mineru_polling: PipelineStep.mineru,
      TaskStage.normalizing: PipelineStep.mineru,
      TaskStage.splitting: PipelineStep.split,
      TaskStage.binding: PipelineStep.split,
      TaskStage.classifying: PipelineStep.classify,
      TaskStage.llm_correcting: PipelineStep.classify,  # 兜底
  }
  def coarse_step(stage: TaskStage | None) -> PipelineStep | None: ...
  ```
- `ProcessingTask` 新增列：
  ```python
  stages: Mapped[dict | None] = mapped_column(JSON)
  ```
  结构（JSON）：
  ```json
  {
    "mineru":   {"status":"succeeded","progress":1.0,"celery_task_id":"...","finished_at":"...","error":null},
    "split":    {"status":"running","progress":0.5,"celery_task_id":"...",...},
    "classify": {"status":"pending",...}
  }
  ```
  新增常量 `STAGE_ORDER = [mineru, split, classify]`，用于「目标步骤及之后重置」逻辑。

### 3.2 迁移 — `backend/alembic/versions/0008_add_pipeline_stage_tracking.py`

- `revision = "0008_add_pipeline_stage_tracking"`
- `down_revision = "0007_add_dedup_hashes"`
- `upgrade()`: `op.add_column("processing_tasks", sa.Column("stages", sa.JSON(), nullable=True))`
- `downgrade()`: `op.drop_column("processing_tasks", "stages")`
- 遵循 `0007` 的风格（纯 `op.add_column`，无数据回填）。

### 3.3 Celery 任务拆分 — `backend/app/tasks/parse_tasks.py`

保留 `llm_correct_draft`（:675）不动；**用一个 dispatcher + 三个阶段 worker 替换** `parse_file_pipeline`（:256-672）。
保留并复用现有 helper：`_classify_draft_batch_thread`、`_run_parallel_classification`、
`_question_no_continuity`、`_raise_if_canceled`、`_update_stage`、`_fail_task`、
`_should_retry_docx_as_pdf`、`_run_mineru_parse`。

#### 新增共享 helper（编排层）

```python
def _init_stages() -> dict:
    """新建 umbrella task 时的 stages 初值。"""
    return {
        step.value: {"status": TaskStatus.queued.value, "progress": 0.0,
                     "celery_task_id": None, "finished_at": None, "error": None}
        for step in PipelineStep
    }

def _stage_weight(step: PipelineStep) -> tuple[float, float]:
    """umbrella progress 的步骤权重区间（mineru 0–0.40 / split 0.40–0.80 / classify 0.80–1.0）。"""
    return {mineru:(0.0,0.40), split:(0.40,0.80), classify:(0.80,1.0)}[step]

def _update_umbrella(session, task: ProcessingTask) -> None:
    """根据各 stage.status/progress 重算 umbrella task.status/current_stage/progress。"""
    # current_stage = 当前 running 的步骤对应的最细 TaskStage（或最后 succeeded 的）
    # progress = 跨步骤加权求和（succeeded 步骤贡献满权重，running 按内部 progress 插值）
    # status = 任一 failed→failed；都 succeeded→succeeded；否则 running/queued

def _set_stage(session, task, step, *, status, progress=None, error=None, celery_task_id=None):
    """更新 task.stages[step] 并刷新 umbrella。"""
```

#### 新增 dispatcher：`dispatch_import_pipeline(self, file_id, task_id)`

dispatcher 只做“决定下一步”，不做 MinerU / 切题 / 分类的重活：

- 读取 `task.retry_from`、`task.stages`、当前 DB 产物，决定入口步骤。
- 判断是否可以跳过前置阶段：
  - `retry_from='split'` 且 MinerU 产物完整 -> 直接投递 `split_questions_task`
  - `retry_from='classify'` 且 drafts 已存在 -> 直接投递 `classify_drafts_task`
  - 否则回退到更早步骤
- 在每个阶段完成后，由 dispatcher 决定下一阶段是否可投递，而不是让阶段 worker 自己 `.delay()` 下一个任务。
- 更新 `task.celery_task_id` 为当前活跃 celery 任务 id，保证 cancel 命中。

可补一个 helper：

```python
def _resolve_dispatch_step(session, task: ProcessingTask, file_uuid: uuid.UUID) -> PipelineStep:
    """根据 retry_from / 已有产物 / 当前 stages 决定下一入口阶段。"""
```

#### 任务 1：`parse_mineru_task(self, file_id, task_id)`

对应旧 `parse_file_pipeline` 的 **Stage 1–3**（preprocessing / mineru / normalize）。
- 入口：开 `SyncSessionLocal`；校验 file/task 存在、未被取消。
- 否则：DOCX 预处理（`_should_retry_docx_as_pdf` 回退 PDF）→ `_run_mineru_parse` →
  `normalize_content_list` / `clear_file_parse_artifacts` / `persist_blocks` /
  `persist_parsed_pages`（迁移旧 :325-338 逻辑，不动）。
- 进度：mineru 步骤内部 0–1（submit=0.1, poll done=0.7, normalize done=1.0），写进 `task.stages.mineru`。
- 成功末尾：`_set_stage(mineru, succeeded, progress=1.0)`；不直接串下游，由 dispatcher 再决定是否投递 split。
- 失败：`_fail_task(error_code="MINERU_FAILED", ...)` + `_set_stage(mineru, failed, error=...)`，`raise`。

#### 任务 2：`split_questions_task(self, file_id, task_id)`

对应旧 **Stage 4–6** 前半（splitting / binding / 建 draft）。
- 入口幂等校验 + `_raise_if_canceled`。
- **重切前清理脏数据**：若该文件已有 `QuestionDraft`，删除该 file 的
  `QuestionMetadataSuggestion` / `QuestionIngestionIssue` / `QuestionDraft`
  （复用 `files.py:_cleanup_file_artifacts` 的 drafts 子集，抽成共享函数 `clear_file_drafts(session, file_id)`）。
  **注意：不要删 `OcrBlock`/`ParsedPage`**（那是 mineru 产物）。
- 从 DB 重建输入：
  ```python
  blocks = session.execute(select(OcrBlock).where(OcrBlock.file_id==file_uuid)).scalars().all()
  page_blocks = defaultdict(list)
  for b in blocks:
      if b.block_type.value in {"header","footer"}: continue
      text = (b.markdown_text or b.text or "").strip()
      if text: page_blocks[b.page_no].append((b.reading_order, text))
  page_payloads = [(no, "\n\n".join(t for _,t in sorted(page_blocks[no], key=lambda i:i[0])))
                   for no in sorted(page_blocks)]
  full_md = read {storage_root}/mineru_output/full.md  # 或 ParsedPage.markdown_path
  ```
- `split_pages_with_llm(...)`（带 `_split_progress` / `_record_llm_call` 回调，进度写 `task.stages.split`）。
- `bind_questions` + 建 draft（confidence/quality/去重/ingestion issues）—— 迁移旧 :425-584 逻辑。
- 成功末尾：`_set_stage(split, succeeded, progress=1.0)`；不直接串下游，由 dispatcher 再决定是否投递 classify。
- 失败 `error_code="SPLIT_FAILED"`。

#### 任务 3：`classify_drafts_task(self, file_id, task_id)`

对应旧 **Stage 7 + Finalize**。
- 取该文件所有 `draft_ids = select(QuestionDraft.id).where(file_id=...)`。
- `_run_parallel_classification(...)`（进度写 `task.stages.classify`）。
- Finalize：`file.parse_status = review_pending`；
  `_set_stage(classify, succeeded, 1.0)`；
  `_update_umbrella` → umbrella `task.status=succeeded, progress=1.0, finished_at=now`。
- 失败 `error_code="CLASSIFY_FAILED"`。

#### `task.celery_task_id` 更新（取消传播关键）

每个任务入口写 `task.celery_task_id = self.request.id` 并 commit。
这样取消时 `revoke(task.celery_task_id, terminate=True)`（`files.py:587`）始终命中**当前正在跑的阶段**。

#### 取消传播

- 每阶段入口 + 关键节点调 `_raise_if_canceled`。
- revoke 杀掉当前阶段后，dispatcher 不应再投递后续阶段。
- 即使被竞态 queue 进来，入口 `_raise_if_canceled` 立即退出。

#### E2E 派发兼容

`files.py:321-324` 的 `E2E_TEST` 分支用 `asyncio.to_thread(parse_file_pipeline, ...)`，
不直接改为某个 stage worker；否则 E2E 要同时模拟 dispatcher 和异步链路。
**建议**：保留 `parse_file_pipeline` 函数体作为 E2E 专用（标注 deprecated），生产路径用 dispatcher + 三个 stage worker。

### 3.4 API 层

#### `backend/app/api/files.py`
- **upload**（:316-338）：`parse_file_pipeline.delay` → `dispatch_import_pipeline.delay`；
  新建 task 时 `stages=_init_stages()`（即 import 并调用新 helper）。
- **retry**（:503-550）：`retry_from` 接受新值 `mineru`/`split`/`classify`，保留旧别名兼容：
  ```python
  RETRY_FROM_ALIASES = {
      "splitting":"split","classifying":"classify",
      "parsing":"mineru","normalizing":"mineru",
      "mineru":"mineru","split":"split","classify":"classify",
  }
  retry_from = RETRY_FROM_ALIASES.get(body.retry_from, body.retry_from)
  ```
  重置 `task.stages`：目标步骤及之后置 `queued`/`progress=0`/清 error，之前的保持 `succeeded`。
  派发 `dispatch_import_pipeline.delay`（由 dispatcher 决定是否真正重跑 mineru / split / classify）。
- **delete**（:553-600）：无需改，`revoke(task.celery_task_id)` 仍命中当前阶段。

#### `backend/app/api/tasks.py` — `GET /tasks/{task_id}`
- 响应新增 `current_step`（mineru/split/classify，来自 `task.stages` 中 running 的步骤）
  和 `steps`（数组 `[{step,status,progress,error?}]`，按 `STAGE_ORDER` 序列化）。
- **保留**旧 `stage`/`progress`/`current_item`/`total_items`/`item_label`/`detail_message`
  （向后兼容）。`stage` 映射到当前 running 步骤的最细 `TaskStage`；`progress` 用 umbrella 加权值。
- `splitting` 的 `current_item` 仍按 `LlmCallLog.page_no` 统计（:43-55 保留）。
- `classifying` 的 `current_item` 改为直接读 `task.stages.classify.progress`，**删除**硬编码
  `(task.progress - 0.95) / 0.05 * total_items`（:56-68）。

#### `backend/app/schemas/task.py`
```python
class TaskStageInfo(BaseModel):
    step: str
    status: str
    progress: float | None = None
    error: str | None = None

class TaskStatusResponse(BaseModel):
    # ... 原有字段 ...
    current_step: str | None = None
    steps: list[TaskStageInfo] | None = None
```

### 3.5 前端

#### `frontend/src/lib/api.ts`
- `TaskStatus` 增：
  ```ts
  current_step?: 'mineru' | 'split' | 'classify' | null
  steps?: Array<{ step: string; status: string; progress?: number | null; error?: string | null }>
  ```
- `FileRetryRequest.retry_from` 类型：`'mineru' | 'split' | 'classify' | string`。

#### `frontend/src/app/page.tsx`（上传轮询，:520 `startPolling`）
- 新增 `PipelineSteps` 小组件：根据 `steps` 渲染三步状态条
  （MinerU 解析 / 切题 / 分类，各带 ✅/⏳/❌ + 百分比），作为现有单进度文案的补充。
- 失败态：根据 `current_step` 提示「在『切题』阶段失败」，提供重试按钮：
  - 「从切题重试」→ `retryFile(fileId, {retry_from:'split'})`
  - 「从分类重试」→ `retryFile(fileId, {retry_from:'classify'})`
  - 「整体重试」→ `retryFile(fileId, {retry_from:'mineru'})`
  重试后用返回的新 `task_id` 重新 `startPolling`。

#### `frontend/src/app/files/page.tsx`
- `STATUS_LABEL`（:23-35）无需改 —— `parse_status` 枚举值不变。

### 3.6 测试

- **新增** `backend/tests/test_pipeline_stages.py`：
  1. 正常三段串联 → umbrella succeeded + 三条 stage 都 succeeded。
  2. dispatcher 根据 `retry_from='split'` + MinerU 产物存在，直接投递 split。
  3. split 失败 + `retry_from='split'` → dispatcher 重新从 split 入口恢复。
  4. classify 失败 + `retry_from='classify'` → dispatcher 直接从 classify 入口恢复。
- **更新** `backend/tests/test_api_integration.py`：上传后断言三条 stage 记录。
- **更新** `backend/tests/test_llm_splitter.py`：若直接调 `parse_file_pipeline`，改为调
  `split_questions_task` 或抽出的纯函数；E2E 路径仍走保留的 `parse_file_pipeline`。
- mock dispatcher 的阶段选择与下游投递，验证 `retry_from` 跳过和回退。

---

## 4. 不在本次范围

- `llm_correct_draft` 任务及其缺失的 `/question-drafts/{id}/llm-correct` 路由
  （已知 gap，保持现状，后续单独处理）。
- `task_recovery_service` 的「断点续跑」增强
  （worker 重启仍按现策略把 running 标 failed，由前端 `retry_from` 触发阶段重试即可覆盖恢复场景）。
- 不新增 `ParseStatus` / `TaskStage` 枚举值（现有值已够用）。

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 竞态取消 | 阶段入口 `_raise_if_canceled` + `task.celery_task_id` 始终指向当前阶段，双重保障 |
| 幂等重切的脏数据 | split 任务重跑前显式删该 file 的 drafts/suggestions/issues（**不删** OcrBlock/ParsedPage） |
| 进度映射回归 | umbrella `progress` 改为步骤加权聚合，仍是 0–1 单调，前端旧读法不受影响 |
| dispatcher/worker 职责重新耦合 | 约束 worker 不直接 `.delay()` 下游，统一由 dispatcher 决定下一跳 |
| E2E 派发 | 保留 `parse_file_pipeline` 作 E2E 专用，生产路径走 dispatcher + 三阶段 worker |
| `stages` JSON 并发写 | 每个阶段任务用独立 `SyncSessionLocal`，写前 `refresh(task)`，仅本阶段写自己的 key |

---

## 6. 实施顺序建议

1. ✅ 建分支 `codex/split-import-pipeline`（已完成）
2. 数据模型 + 迁移（3.1, 3.2）—— 独立可测，先合
3. dispatcher + Celery 三阶段 worker + helper（3.3）—— 核心，最大工作量
4. API 层（3.4）—— 适配新任务派发与响应
5. 前端（3.5）—— 展示三步进度 + 阶段重试
6. 测试（3.6）—— 覆盖串联与阶段重试
7. 手动验证：本地起 Redis + Celery worker，上传 PDF 观察前端三步推进；中途 cancel 验证传播；模拟 split LLM 报错验证阶段重试

---

## 7. 当前落地结果（2026-06-18）

- 首页已拆成「导入区 / 审核区」。
- 导入页已拆成 `mineru / split / classify` 三个独立页面。
- MinerU 页支持文件和文件夹入口。
- 上传后默认只跑 MinerU，不再自动切题。
- 每个阶段都支持暂停、取消、重试。
- 后端 `target_step` 已接入，阶段到点会停止。
- 相关前端与后端测试已通过，旧上传页语义已逐步迁移到新入口。

每步完成后可单独提交，便于回滚和 review。
