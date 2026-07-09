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
  - `source_url: str | None`（来源页链接，支撑前端"点击定位到来源页"的交互；直接取来源题 `ZjwSourceQuestion.source_url`，该字段 NOT NULL 必填，每道失败题必有值，无需回退）
- `get_zjw_paper_detail`（`import_orchestrator.py:821`）目前不查 `ZjwQuestionDraftLink`，需**新增一次按 paper 批量查询**：一次性取该卷下 `status='failed'` 的 link，join `ZjwSourceQuestion` 取 `source_order` / `question_no` / `source_url`，按 `source_order` 排序后组装。
- **避免 N+1**：不要复用单条查询的 `_active_or_latest_link`（一次一条），要用 `source_question_id IN (...)` 或按 `split_run_id` 的批量查询一次取全。

### 失败原因分类（本次范围扩展，采用 B2：自定义异常子类）

**方案选择**：为兼顾后续复用性，`_markdown_slice` 的三种失败改为抛自定义异常子类，归类按 `isinstance`（异常类型）而非字符串匹配。异常类型是可被后续调用方复用的稳定契约；字符串匹配是每个调用方都要重抄的脆弱逻辑。

**异常体系**（定义在 `draft_builder.py` 顶部，遵循 `app/services/zjw/` 现有 `XxxError(ValueError)` 惯例，如 `ZjwStoragePathError` / `BrowserPayloadError`）：

```
ZjwMarkdownSliceError(ValueError)      # 基类，继承 ValueError 保证向后兼容
├── ZjwEmptySliceError                  # 原 "empty markdown slice"
├── ZjwInvalidSpanError                 # 原 "invalid markdown span"
└── ZjwMissingSpanError                 # 原 "missing markdown span"
```

- 改 `_markdown_slice`（`:437-447`）：把三处 `raise ValueError(...)` 换成对应子类，**message 原文保留**（如 `raise ZjwEmptySliceError("empty markdown slice")`），确保 `error_message = str(exc)` 落库值不变。

**error_code 归类**（在 async `:71-79` / sync `:133-141` 两处 except 共用的分类函数里，按 `isinstance` 判定）：

  | error_code | 触发异常类型 | 面向审核员的中文文案 |
  |---|---|---|
  | `ZJW_DRAFT_EMPTY_SLICE` | `ZjwEmptySliceError` | 切题内容为空，题目可能定位到了空白或图片区域 |
  | `ZJW_DRAFT_INVALID_SPAN` | `ZjwInvalidSpanError` / `ZjwMissingSpanError` | 题目定位信息异常（缺失或坐标越界） |
  | `ZJW_DRAFT_BUILD_FAILED` | **兜底 else**：其余任何异常（IO / 解析 / hash 等） | 生成草稿失败（保留原始错误供排查） |

- 归类实现：新增纯函数 `_classify_draft_failure(exc) -> str`，按 `isinstance` 判定；async 与 sync 两条路径共用，避免逻辑分叉。**必须有兜底 else**，任何未识别异常归 `ZJW_DRAFT_BUILD_FAILED`，防止漏标或崩溃。
- `error_message` 仍记原始 `str(exc)`，作为辅助信息，不作为前端主展示，也不作为映射键。
- 中文文案映射放在前端（按 `error_code` 查表）；后端只保证 `error_code` 稳定、有区分度。
- 兼容：历史数据里已有的 `ZJW_DRAFT_FAILED` 记录，前端映射表保留该 code 的兜底文案，等同 `ZJW_DRAFT_BUILD_FAILED`。

**影响面与防护**（已核对全仓库）：
- `_markdown_slice` 是模块私有函数，全仓库仅 1 个调用点（`_build_draft` 内 `:329`），被 async/sync 两版 `except Exception` 兜住；子类继承 `ValueError`，两处捕获行为完全不变。
- 无任何 `except ValueError` 专门捕获 draft_builder 异常；无任何代码/测试字符串匹配这三种 message。改造不破坏现有调用方与测试。
- 需同步改的仅 `draft_builder.py` 内部（新增异常类 + 三处 raise + 分类函数）；调用方与全部测试无需改动。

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
- 失败原因分类改动 `_markdown_slice` 源函数（改抛自定义异常子类）与两处归类逻辑，但**不改失败判定与状态流转**，容错语义不变。
- 自定义异常均继承 `ValueError`：现有 `except Exception`（两处 build 函数）与全仓库其它 `except ValueError` 的捕获行为完全不变，向后兼容。
- `_markdown_slice` 全仓库仅 1 个调用点（`_build_draft` 内），无跨模块调用、无测试直接调用，改造影响面已核实为极小。
- 关键校验：归类逻辑必须有 `else` 兜底到 `ZJW_DRAFT_BUILD_FAILED`，保证未识别异常不漏标；并补测试锁死「异常类型 → error_code」映射。
- 历史数据的 `ZJW_DRAFT_FAILED` 记录不回填，靠前端映射表兜底，避免数据迁移。
- 需确认新增 schema 字段有默认值（`failed_question_count` 默认 0、`failed_questions` 默认空列表），保证老数据与无失败卷的兼容。
