# 执行计划：组卷网切题失败题可观测性

## 交付波次与提交节奏

每个波次是一个可独立验收的小任务，完成即本地提交一次。

### 波次 1：后端失败分支测试（先补安全网）

先锁定现有容错行为，再改暴露层，避免后续改动破坏语义而无测试发现。

- 在 `backend/tests/test_zjw_draft_builder.py` 新增用例：
  - `partial` 分支：构造 1 题 `_build_draft` 失败（喂空 markdown span 触发 `empty markdown slice`）+ 其余成功，断言 `failed_link_ids` 非空、`split_run.status == "partial"`、draft 数 < link 数、`paper.draft_count` 只计成功题。
  - `failed` 分支：全部题目失败，断言 `split_run.status == "failed"`、`paper.status` 正确。
  - async 版与同步版行为一致（共享构造或分别断言）。
- 验证：`cd backend && .venv/bin/python -m pytest tests/test_zjw_draft_builder.py`
- 提交：`补齐 ZJW 切题失败分支单测`

### 波次 2：后端批次汇总失败题计数

- `backend/app/schemas/zjw.py`：`ZjwBatchSummaryInfo` 新增 `failed_question_count: int = 0`。
- `backend/app/services/zjw/import_orchestrator.py`：`_batch_summary` 新增失败题计数查询并填入返回值。
- 补/改 `backend/tests/test_zjw_api.py`：断言批次汇总含 `failed_question_count` 且数值正确。
- 验证：`ruff check app/` → `pytest tests/`
- 提交：`ZJW 批次汇总新增失败题计数`

### 波次 3：后端卷详情逐题失败清单

- `backend/app/schemas/zjw.py`：新增 `ZjwFailedQuestionInfo`，`ZjwPaperDetailResponse` 新增 `failed_questions`。
- `import_orchestrator.py`：`get_zjw_paper_detail` 查询失败 link + join 来源题，组装 `failed_questions`。
- 补 `test_zjw_api.py`：断言卷详情返回 `failed_questions`，字段与顺序正确；无失败卷返回空列表。
- 验证：`ruff check app/` → `pytest tests/`
- 提交：`ZJW 卷详情返回逐题失败清单`

### 波次 4：前端消费链路 + 类型

- `frontend/src/lib/api/types.ts`：新增 `ZjwPaperDetailResponse` / `ZjwFailedQuestionInfo`（及按需的批次类型）。
- `frontend/src/lib/api/zjw.ts`：新增 `getZjwPaperDetail`（及按需 `getZjwImportBatch`）。
- 补 API/类型层测试（若有 `api.test.ts` 或 MSW handler，按现有风格加）。
- 验证：`cd frontend && npm run lint && npm test`
- 提交：`前端新增 ZJW 卷详情 API 与类型`

### 波次 5：前端审核页失败题面板

- 在 `frontend/src/app/review/_components/` 新增失败题面板组件，接入审核页当前卷。
- 展示失败题数量 + 逐条明细（source_order / question_no / error_code / error_message），风格对齐现有组件。
- 新增组件测试：覆盖空清单与多条失败两种情形。
- 验证：`npm run lint` → `npm test` → `npm run build`
- 提交：`审核页新增 ZJW 失败题面板`

## 依赖关系

- 波次 1 独立，最先做（安全网）。
- 波次 2、3 均依赖后端模型现状，可顺序做；波次 4 依赖波次 3 的接口契约；波次 5 依赖波次 4 的 API/类型。

## 质量门禁（对齐 CI 与仓库规范）

- 后端：`cd backend && .venv/bin/ruff check app/` → `.venv/bin/python -m pytest tests/`
- 前端：`cd frontend && npm run lint` → `npm test` → `npm run build`
- 全量回归：最终确认现有后端 273 项测试无回归。

## 回滚边界

- 每个波次是独立提交，可单独回滚。
- 后端改动为增量新增字段/查询，回滚不影响写入与判定逻辑。
- 前端为新增组件与 API 函数，回滚不影响既有审核流程。
