# 组卷网切题失败题可观测性与失败分支测试

## Goal

阶段二 `_build_draft` 失败的题目前是"静默留档"：link 被置为 `status=failed` / `error_code=ZJW_DRAFT_FAILED`、`draft_id` 保持 NULL，split_run 标 `partial`，但批次层无任何汇总、无告警，运营/审核方无法感知"这一卷少了几道题"。同时这条失败分支（`draft_builder.py:71-79` / `:133-141`）没有任何自动化测试覆盖，真实 E2E 才第一次触发（卷2 的 20 link / 19 draft）。

本任务补齐三件事：失败题在批次/卷层的可观测性（后端）、失败题在审核页/批次视图的前端展示、以及 `partial` / `failed` 分支的自动化测试。不改变现有容错语义（部分失败不阻断整卷）。

交付范围：**后端 + 前端展示**（已与用户确认）。

## Background（真实代码事实）

- 失败设置点：`backend/app/services/zjw/draft_builder.py` 的 async 版 `:71-79` 与同步版 `:133-141`，异常时置 link/source_question 为 `failed`，记 `error_message`。
- 状态判定：`draft_builder.py:86-91` / `:148-153`，`failed` 非空且有成功草稿 → `partial`；全失败 → `failed`。
- 计数口径：`_update_paper_counts` 只统计 `draft_id IS NOT NULL` 的 link（`:396-414` / `:417-434`），失败 link 不计入 `paper.draft_count`。
- 最可能的失败原因：`_markdown_slice` 抛 `ValueError`（`:437-447`），如 `empty markdown slice` / `invalid markdown span`。
- 现有测试盲区：`test_zjw_draft_builder.py` 全为相等断言（`len(drafts)==20`、`failed_link_ids==[]`），无失败分支用例。
- 后端汇总现状：`_batch_summary`（`import_orchestrator.py:1167`）已聚合 `draft_created_count` / `split_warning_count` / `failed_count`（试卷/输入粒度），但**从不统计 `ZjwQuestionDraftLink.status='failed'`**；批次详情 `papers[]` 只到试卷粒度，**没有 source_question 粒度的逐题失败清单**。
- 前端现状：**前端没有任何 ZJW 批次详情消费链路**——`zjw.ts` 无 `getZjwImportBatch`、`types.ts` 无 `ZjwBatchDetailResponse` / `ZjwBatchSummaryInfo` 类型、`review/` 下无批次汇总组件。当前失败信息只能在 `ZjwSourceDrawer` 任务标签看到单条 `error_message`。选定 B 方案需从零补齐这条链路。

### 后端

- 批次汇总新增失败题计数：`_batch_summary` / `ZjwBatchSummaryInfo` 增加 `failed_question_count`（统计 `ZjwQuestionDraftLink.status='failed'`），沿用现有 `draft_created_count` 的 source_question 子查询模式。
- 批次或卷详情新增 source_question 粒度的失败题清单：每条含 `source_question_id` / `source_order` / `question_no` / `error_code` / `error_message`，让前端能逐条展示"哪几道、为什么失败"。落点优先在卷详情 `get_zjw_paper_detail`（已按 paper 加载 split_runs/questions），或批次详情按需补充。
- 保持现有容错语义不变：部分失败仍标 `partial`，不阻断整卷、不挂 running、不影响其他题草稿生成。
- 不新增割裂的接口，扩展现有 `GET /zjw/imports/{batch_id}` / `GET /zjw/papers/{paper_id}` 响应即可。
- 若引入新的告警/日志，需明确级别与触发条件，避免正常 `partial` 造成噪声。

### 前端（从零补齐 ZJW 批次消费链路）

- `frontend/src/lib/api/zjw.ts` 新增 `getZjwImportBatch(batchId)`（`GET /zjw/imports/{batchId}`）；若失败清单落在卷详情，另加 `getZjwPaperDetail(paperId)`。
- `frontend/src/lib/api/types.ts` 新增 `ZjwBatchDetailResponse` / `ZjwBatchSummaryInfo` / 相关子类型，字段对齐后端 schema。
- 新增批次失败汇总视图（组件或路由页）：展示 `failed_question_count` / `draft_created_count` 等汇总，并逐条列出失败题（source_order / question_no / error_code / error_message）。保持低密度交互，风格对齐现有 review 组件。
- 让审核方直观看到"这一卷少了几道题、每道为什么失败"。

### 测试

- 为失败分支补齐后端单测：构造 `_build_draft` 失败（如空 markdown span），断言 `failed_link_ids` 非空、`split_run.status == partial`、draft 数 < link 数、`paper.draft_count` 口径正确；补一个"全失败 → failed"的用例。
- 补批次汇总/卷详情包含失败题清单的后端 API 测试。
- 前端组件测试覆盖失败题汇总渲染。

## Acceptance Criteria

- [ ] ZJW 批次或卷查询结果包含失败题汇总字段（数量 + 每条失败明细含 error_code / error_message）。
- [ ] 新增单测覆盖 `partial` 分支：1 题失败 + 其余成功，断言失败明细、split_run 状态、draft/link 数量差、paper.draft_count。
- [ ] 新增单测覆盖 `failed` 分支：全部题目失败时 split_run.status == failed 且 paper.status 正确。
- [ ] async 版与同步版（Celery 路径）行为一致，二者均有测试或共享测试覆盖。
- [ ] `cd backend && .venv/bin/ruff check app/` 通过。
- [ ] `cd backend && .venv/bin/python -m pytest tests/` 全绿。
- [ ] 现有 273 项后端测试无回归。
- [ ] 前端审核页/批次视图展示失败题汇总（数量 + 每条失败明细 source_order / error_code / error_message），复用现有 ZJW 视图组件。
- [ ] 前端展示逻辑有对应组件测试覆盖失败题渲染。
- [ ] `cd frontend && npm run lint` / `npm test` / `npm run build` 通过。

## Out of Scope

- 不做失败题的自动重试（按题重试已有独立能力）。
- 不改变切题算法本身、不追求提升切题召回率（属 T3 / 后续）。
- 不改 refresh 的更新匹配逻辑（属 T2）。

## Notes

- 优先级最高，是 T2 / T3 的安全网，建议先落地。
- 采用 B 方案（完整批次级可观测性）：后端汇总/逐题清单已有可扩展的结构，但前端 ZJW 批次消费链路需从零补齐，因此工作量偏中，不再是纯轻量修复。
- 后端沿用既有聚合与查询模式扩展，属增量改动，暂不引入 design 分片；如前端视图交互复杂度上升，再按需补设计说明。
