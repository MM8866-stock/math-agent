# 技术设计：组卷网切题失败题可观测性

## 一、现状与根因（真实代码事实）

失败题目前"静默留档"，链路如下：

- 失败设置点：`backend/app/services/zjw/draft_builder.py`，async 版 `:71-79`、同步版（Celery 路径）`:133-141`。`_build_draft` 抛异常时，把 link 置为 `status="failed"`、`error_code="ZJW_DRAFT_FAILED"`（**当前恒为此单一常量，无区分度**）、记 `error_message`（异常原始文本），并同步到对应 `ZjwSourceQuestion`，但不生成草稿、`draft_id` 保持 NULL。
- 状态判定：`draft_builder.py:86-91` / `:148-153`。有失败且有成功草稿 → split_run 标 `partial`；全部失败 → `failed`。
- 计数口径：`_update_paper_counts`（`:396-414` / `:417-434`）只统计 `draft_id IS NOT NULL` 的 link，失败 link 不计入 `paper.draft_count`。
- 最可能的失败原因：`_markdown_slice`（`:437-447`）抛 `ValueError`，如 `empty markdown slice`、`invalid markdown span`。

暴露层现状：

- 批次汇总 `_batch_summary`（`backend/app/services/zjw/import_orchestrator.py:1167`）已聚合 `draft_created_count` / `split_warning_count` / `failed_count`（试卷/输入粒度），但**从不统计 `ZjwQuestionDraftLink.status='failed'`**。
- 批次详情 `papers[]` 只到试卷粒度，**没有 source_question 粒度的逐题失败清单**。
- 逐题 `error_code` / `error_message` 目前只在单题详情接口通过 `ZjwSourceQuestion` 冒泡，没有批次/卷层的汇总。
- 前端**没有任何 ZJW 批次/卷详情消费链路**：`zjw.ts` 无 `getZjwPaperDetail` / `getZjwImportBatch`，`types.ts` 无对应类型，`review/` 下无失败题组件。当前只能在 `ZjwSourceDrawer` 任务标签看到单条 `error_message`。

## 二、设计决策

1. **批次层只给计数，卷详情给逐题清单**（已与用户确认）。
   - 批次汇总加一个失败题总数，用于运营快速评估。
   - 逐题明细放卷详情，贴合审核员"审哪张卷看哪张卷"的场景，避免批次响应膨胀。

2. **卷详情新增独立的 `failed_questions` 字段**，不污染既有 `questions` 结构。
   - `ZjwPaperDetailResponse.questions` 当前是 `list[dict[str, Any]]`，直接塞 error 字段会让语义含糊。独立列表语义清晰、前端好消费。

3. **不改变容错语义**。失败判定、`partial` / `failed` 状态、`paper.draft_count` 口径全部保持不变，本任务只做"读取并暴露"，不动"写入与判定"。

4. **不新增接口**，只扩展现有 `GET /zjw/imports/{batch_id}` 与 `GET /zjw/papers/{paper_id}` 的响应。

5. **前端做审核页内嵌面板**（已与用户确认），不新建独立路由页。

6. **后端对失败原因分类**（已与用户确认，本次范围扩展）。
   - 现状：`error_code` 恒为单一常量 `"ZJW_DRAFT_FAILED"`，无区分度；唯一有信息量的是 `error_message` 的英文异常文本（如 `empty markdown slice`）。
   - 若前端靠 `error_message` 英文字符串匹配来映射中文文案，文案一改就失配，契约脆弱。
   - 决策：改 `draft_builder.py` 的 except 分支，按异常归类写入带区分度的 `error_code`，`error_code` 成为稳定契约；`error_message` 保留原始文本作为辅助排查信息。前端按 `error_code` 映射中文文案。

## 三、后端契约

### 批次汇总
- `backend/app/schemas/zjw.py` 的 `ZjwBatchSummaryInfo`（`:47`）新增 `failed_question_count: int = 0`。
- `import_orchestrator.py` 的 `_batch_summary`（`:1167`）新增一次 `count(ZjwQuestionDraftLink.id)` 查询，条件 `status='failed'`，按现有 `draft_created_count` 的 source_question 子查询模式（`:1196-1201`）限定在本批次的题目范围内，填入返回值（`:1252-1269`）。

### 卷详情
- `ZjwPaperDetailResponse`（`schemas/zjw.py:76`）新增 `failed_questions: list[ZjwFailedQuestionInfo]`。
- 新增子 schema `ZjwFailedQuestionInfo`，字段：
  - `source_question_id: str`
  - `source_order: int | None`
  - `question_no: str | None`
  - `error_code: str | None`
  - `error_message: str | None`
  - `source_url: str | None`（来源页链接，支撑前端"点击定位到来源页"的交互；取自来源题/试卷的 `source_url`）
- `get_zjw_paper_detail`（`import_orchestrator.py:821`）查询该卷下 `ZjwQuestionDraftLink.status='failed'` 的 link，join `ZjwSourceQuestion` 取 `source_order` / `question_no` / `source_url`，按 `source_order` 排序后组装。来源题无独立 URL 时回退到试卷 `source_url`。

### 失败原因分类（本次范围扩展）
- 改 `draft_builder.py` 两处 except 分支（async `:71-79` / sync `:133-141`），把当前恒定的 `error_code="ZJW_DRAFT_FAILED"` 改为按异常归类：

  | error_code | 触发来源 | 面向审核员的中文文案 |
  |---|---|---|
  | `ZJW_DRAFT_EMPTY_SLICE` | `_markdown_slice` 抛 `empty markdown slice` | 切题内容为空，题目可能定位到了空白或图片区域 |
  | `ZJW_DRAFT_INVALID_SPAN` | `_markdown_slice` 抛 `invalid markdown span` / `missing markdown span` | 题目定位信息异常（缺失或坐标越界） |
  | `ZJW_DRAFT_BUILD_FAILED` | 其余被 `except Exception` 兜底捕获的异常 | 生成草稿失败（保留原始错误供排查） |

- 归类实现：新增一个纯函数（如 `_classify_draft_failure(exc) -> str`），按异常类型/文本判定 `error_code`；async 与 sync 两条路径共用，避免逻辑分叉。
- `error_message` 仍记原始 `str(exc)`，作为辅助信息，不作为前端主展示，也不作为映射键。
- 中文文案映射放在前端（按 `error_code` 查表）；后端只保证 `error_code` 稳定、有区分度。
- 兼容：历史数据里已有的 `ZJW_DRAFT_FAILED` 记录，前端映射表保留该 code 的兜底文案，等同 `ZJW_DRAFT_BUILD_FAILED`。

### 语义与告警
- 失败判定、状态流转、计数口径不变。
- 若加日志：仅在存在失败题时记 `warning` 级，正常 `partial`（匹配数不足但无失败题）不产日志，避免噪声。

## 四、前端契约

- `frontend/src/lib/api/zjw.ts` 新增 `getZjwPaperDetail(paperId)` → `GET /zjw/papers/{paperId}`；如面板需展示批次级失败总数，再加 `getZjwImportBatch(batchId)`。
- `frontend/src/lib/api/types.ts` 新增 `ZjwPaperDetailResponse` 及 `ZjwFailedQuestionInfo`（字段对齐后端）；按需补 `ZjwBatchDetailResponse` / `ZjwBatchSummaryInfo`。
- 审核页失败题面板：以卷信息区**顶部横幅**形态呈现（组件落在 `frontend/src/app/review/_components/`）：
  - 展示当前卷失败题数量，逐条列出 `source_order` / `question_no` / 可读失败原因。
  - 可读失败原因由前端按 `error_code` 查静态映射表得到（见「失败原因分类」）；`error_message` 原始文本作为折叠的辅助信息，供开发/运营排查。
  - 每条失败题可点击，在新标签打开来源页（依赖后端返回的 `source_url`）。
  - 空清单不渲染面板或渲染克制的"无失败题"占位。
  - 低密度交互，风格对齐现有 `ZjwSourceDrawer` / `SourceTracePanel`。
- 面板位置：审核页卷信息区顶部横幅（已与用户确认），仅在当前卷存在失败题时出现。

## 五、风险与回滚

- 改动均为增量新增字段/查询，不改写入逻辑，回滚只需撤销新增字段与查询。
- 主要风险是新增查询对批次详情性能的影响：失败题查询与既有 `draft_created_count` 同源同模式，量级一致，风险低。
- 失败原因分类只改 `error_code` 的取值，不改异常捕获范围、不改失败判定与状态流转，容错语义不变。
- 历史数据的 `ZJW_DRAFT_FAILED` 记录不回填，靠前端映射表兜底，避免数据迁移。
- 需确认新增 schema 字段有默认值（`failed_question_count` 默认 0、`failed_questions` 默认空列表），保证老数据与无失败卷的兼容。
