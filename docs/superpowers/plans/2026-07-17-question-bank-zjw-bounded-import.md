# 共享题库受限组卷网导入 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use `superpowers:subagent-driven-development` for an approved large Goal, or `superpowers:executing-plans` for inline execution.

**Goal:** 将真实组卷网验收的页数、新试卷数和访问间隔冻结为批次策略，并在限制、超时或访问受限时停止自动访问。

**Architecture:** API 将规范化策略与审计证据写入 `ImportBatch.input_payload`；发现 worker 以该不可变快照控制分页、预算、等待和提交后派发；标准 PDF 阶段沿用每个 job 的策略，详情访问受限时将 batch 置为 paused 并禁止自动重试。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy 2、Celery、httpx、pytest。

**Approved Spec:** [`../specs/2026-07-14-question-bank-v1-operational-closure-design.md`](../specs/2026-07-14-question-bank-v1-operational-closure-design.md)

## Global Constraints

- 保留现有允许域名、DNS/重定向、响应大小、文件路径和 SSRF 防护；不引入浏览器绕过、验证码绕过或自动反复提交。
- 策略只约束本批次，不降低正常业务的全局异常保护上限。
- 403、429、登录/验证码限制页、超时、重复页和下一页循环必须停止当前批次；错误和审计不保存请求头、Cookie、查询敏感字段或响应正文。
- 测试必须注入 fetch、sleep 与随机等待，禁止真实访问组卷网。

---

### Task 1: 将验收限制冻结到批次与审计

**Spec:** 第 6.1 节“输入与限制”。

**Outcome:** `POST /api/v1/imports/zjw-batches` 可接受、严格校验并持久化页数、新试卷预算和访问间隔，使后续 worker 不依赖全局默认值。

**Files:**
- Modify: `backend/app/api/imports.py`
- Modify: `backend/app/services/imports/submission.py`
- Modify: `backend/tests/test_import_zjw_api.py`

**Interfaces:**
- `ZjwBatchRequest` 增加 `max_pages`、`max_new_papers`、`request_interval_min_seconds`、`request_interval_max_seconds`；未知字段拒绝，最大间隔不得小于最小间隔。
- `ImportBatch.input_payload` 保存规范化的 `max_pages`、`max_new_papers` 与 `request_interval_seconds.{min,max}`。
- `import.zjw_batch_created` 审计的 `evidence.limits` 与持久化策略一致。

**Acceptance behavior:**
- 有效策略返回 `202` 并能通过 batch 查询读回；倒置区间、越界或拼错字段返回 `422` 且不创建 batch。
- 默认值仍受全局安全上限约束；策略和审计不含敏感 URL 查询或凭据。

**Focused verification:**
- RED: `cd backend && python -m pytest tests/test_import_zjw_api.py -q`，预期新字段被忽略或未持久化。
- GREEN: `cd backend && python -m pytest tests/test_import_zjw_api.py -q`。
- Batch check: `cd backend && ruff check app/api/imports.py app/services/imports/submission.py`。

**Commit:** `git commit -m "采集：保存组卷网批次限制与审计证据"`

### Task 2: 按批次策略有限发现并在提交后派发任务

**Spec:** 第 6.1、6.2 节“输入与限制、限流与错误处理”。

**Outcome:** 发现 worker 最多扫描指定页数、最多创建指定的新试卷；跨页重复仍记入跳过记录，新 job 仅在数据库提交后派发。

**Files:**
- Modify: `backend/app/services/imports/submission.py`
- Modify: `backend/app/tasks/discovery_tasks.py`
- Modify: `backend/tests/test_discovery_tasks.py`
- Modify: `backend/tests/test_zjw_discovery.py`

**Interfaces:**
- `persist_zjw_discovered_papers()` 接受新试卷预算与来源请求策略，并返回包含 `created_job_ids` 的持久化摘要。
- `run_zjw_discovery_worker()` 从 batch payload 构造不可变 discovery policy，向每个新 job 的 `stage_inputs.source_request_policy` 写入 `{min_seconds,max_seconds}`。
- 发现 job 的 dispatch 在事务提交后执行。

**Acceptance behavior:**
- 两页、三张验收策略可继续读取页面以记录发现，但预算耗尽后不创建新的 `Paper` 或 `ImportJob`；达到页数上限正常 `completed`，不是失败或暂停。
- 同一详情跨页只创建一次；新试卷计数、重复跳过计数、受限计数和审计准确反映结果。
- 403/429、限制页、超时、重复页面和下一页循环均只访问到触发点并进入 `paused`，不自动第二次 fetch。

**Focused verification:**
- RED: `cd backend && python -m pytest tests/test_discovery_tasks.py -q`，预期 worker 使用全局限制且未派发新 job。
- GREEN: `cd backend && python -m pytest tests/test_discovery_tasks.py tests/test_zjw_discovery.py tests/test_import_zjw_api.py -q`。
- Batch check: `cd backend && ruff check app/tasks/discovery_tasks.py app/services/imports/submission.py`。

**Commit:** `git commit -m "采集：限制组卷网扫描并派发新试卷导入"`

### Task 3: 限速详情访问并暂停受限批次

**Spec:** 第 6.2 节“限流与错误处理”。

**Outcome:** 标准 PDF 阶段仅在首次抓取来源 HTML 前按 job 快照等待；详情受限、登录、超时或限制页会产生脱敏、不可自动重试的错误并暂停 batch。

**Files:**
- Modify: `backend/app/services/imports/stages/prepare_pdf.py`
- Modify: `backend/tests/test_prepare_pdf_stage.py`
- Modify: `backend/tests/test_security.py`

**Interfaces:**
- `_AttemptSnapshot` 读取并验证 `source_request_policy`；旧 job 缺失策略时不额外等待。
- `prepare_standard_pdf()` 允许注入 sleeper 和随机等待函数，确保测试不睡眠。
- 访问限制映射为稳定 `ImportStageError` code，并通过同步 batch pause 逻辑更新状态、计数和审计。

**Acceptance behavior:**
- 已缓存 `source_html` 时不等待、不访问外站；新抓取时在等待前后检查取消。
- 401、403、429、超时以及可识别的限制页均只尝试一次、标记不可重试、暂停未终止 batch。
- 状态、错误和审计只保留安全 reason，不泄露底层异常、URL 查询或响应内容。

**Focused verification:**
- RED: `cd backend && python -m pytest tests/test_prepare_pdf_stage.py -q`，预期详情抓取前没有策略等待且限制错误可重试。
- GREEN: `cd backend && python -m pytest tests/test_prepare_pdf_stage.py tests/test_zjw_collector.py tests/test_security.py -q`。
- Batch check: `cd backend && ruff check app/services/imports/stages/prepare_pdf.py`。

**Commit:** `git commit -m "采集：限速组卷网详情访问并暂停受限批次"`
