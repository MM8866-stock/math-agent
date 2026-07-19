# 共享题库受限组卷网导入 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 将 V1 真实组卷网验收的页数、新试卷数和访问间隔冻结到批次快照，并在限制、超时或循环出现时停止自动访问。

**Architecture:** API 把严格受限策略和审计证据写入 ImportBatch.input_payload；Mac 原生 Python 3.14 Celery worker 从不可变快照执行分页、预算、等待和提交后派发；标准 PDF 阶段使用 Node 24 + Playwright 1.60.0，只在首次拉取来源 HTML 前按 job 快照等待，外部限制会暂停父 batch 且禁止自动重试。

**Tech Stack:** Python 3.14, FastAPI, Pydantic, SQLAlchemy 2, Celery, httpx, Node.js 24, Playwright 1.60.0, pytest.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 保留现有允许域名、DNS/重定向、响应大小、存储路径和 SSRF 防护；不引入浏览器绕过、验证码绕过、登录绕过或自动反复提交。
- V1 受限 batch 的 max_pages 上限为 2，max_new_papers 上限为 3，访问等待范围只能是 10 至 20 秒；后续扩容必须有单独批准设计。
- 401、403、429、登录/验证码页面、超时、重复页面或下一页循环必须停止当前 batch；错误和审计不能保存 Cookie、Authorization、敏感 URL 查询或 HTML 正文。
- 测试必须注入 fetch、sleeper 与随机等待；任何自动化测试都不得请求真实组卷网。
- Docker 只提供 PostgreSQL/Redis；本计划不修改基础设施 Compose、前端页面或模型 bootstrap，worker/渲染均使用环境计划生成的本机依赖。

---

### Task 1: 把受限策略冻结到 batch 与审计

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 6、8 节。

**Outcome:** POST /api/v1/imports/zjw-batches 严格接收并持久化两页、三张、10 至 20 秒的 V1 策略，后续 worker 不再从全局常量推断验收限额。

**Files:**
- Modify: backend/app/api/imports.py
- Modify: backend/app/services/imports/submission.py
- Modify: backend/tests/test_import_zjw_api.py

**Interfaces:**
- ZjwBatchRequest 使用 extra='forbid'，新增 max_pages、max_new_papers、request_interval_min_seconds、request_interval_max_seconds；默认值为 2、3、10、20，且每个字段与区间均受 V1 上限校验。
- submission.py 在本任务定义不可变 ZjwBatchPolicy；create_zjw_batch 接收该规范化策略，并在 input_payload 中持久化 limits.max_pages、limits.max_new_papers 与 source_request_policy 的 min_seconds、max_seconds。
- import.zjw_batch_created 审计 evidence.limits 与 input_payload 的规范化快照一致；响应和错误不得回显提交 URL 的敏感查询部分。

**Acceptance behavior:**
- 有效策略返回 202，并可由 GET /api/v1/imports/batches/{batch_id} 读到相同状态和计数。
- 倒置区间、低于 10 秒、高于 20 秒、页数超过 2、新试卷数超过 3、空输入或未知字段返回 422，且不创建 batch。
- 默认策略固定为验收安全值，不能通过缺省值重新获得旧的 1000 页或 20000 条扫描预算。

**Implementation notes:**
- API 层负责输入解析，submission 层负责不可变 payload 与审计；不要在 Celery worker 中重新解释未验证的原始请求字段。

**Focused verification:**
- RED: cd backend && python -m pytest tests/test_import_zjw_api.py -q — expected failure: policy fields are absent or ignored.
- GREEN: cd backend && python -m pytest tests/test_import_zjw_api.py -q — expected: PASS for defaults, boundary values, rejected fields and audit payload.
- Batch check: cd backend && ruff check app/api/imports.py app/services/imports/submission.py — expected: PASS.

**Commit:**

git commit -m "采集：冻结组卷网验收批次策略"

### Task 2: 按 batch 快照有限发现并提交后派发新任务

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 6、8 节。

**Outcome:** 发现 worker 最多请求两页、最多创建三张新试卷，并且只在每个数据库事务成功提交后向 Celery 派发对应的新 job。

**Files:**
- Modify: backend/app/services/imports/submission.py
- Modify: backend/app/services/imports/zjw_discovery.py
- Modify: backend/app/tasks/discovery_tasks.py
- Modify: backend/tests/test_discovery_tasks.py
- Modify: backend/tests/test_zjw_discovery.py

**Interfaces:**
- zjw_discovery.py 定义从 input_payload 恢复 ZjwBatchPolicy 的解析器，负责再次验证页数、预算和等待区间；旧 batch 缺失 policy 时拒绝自动恢复，不回退到无界全局常量。
- persist_zjw_discovered_papers 返回 ZjwPersistenceSummary，包含 created_count、skipped_count、already_recorded_count 和 created_job_ids；每个新 ImportJob 的 stage_inputs.source_request_policy 固化 min_seconds 与 max_seconds。
- run_zjw_discovery_worker 在读取页面前、写入新 job 前都检查 batch policy。事务退出成功后才对 summary.created_job_ids 调用 dispatch_import_job.delay；事务失败、取消或暂停时零派发。

**Acceptance behavior:**
- 达到两页或三张新试卷任一上限后，batch 以完成状态停止后续 fetch；重复来源只计入 skipped 或 already_recorded，不消耗新试卷预算。
- 列表页、详情页、跨页重复、预算耗尽与恢复路径都不能让计数超过 payload 快照；页面扫描、created、skipped、restricted 与审计证据可复核。
- 403、429、限制页、超时、重复页面和下一页循环只请求至触发点，转为 paused，绝不自动第二次 fetch 或自动恢复。

**Implementation notes:**
- 直接详情 URL 与列表页发现共用同一 policy；预算触发不是异常，不记录为 restricted。
- 不改变现有 safe fetcher 的 DNS、HTTPS、响应体大小或重定向防护，只把运行限制从常量迁移到 batch 快照。

**Focused verification:**
- RED: cd backend && python -m pytest tests/test_discovery_tasks.py tests/test_zjw_discovery.py -q — expected failure: worker still uses global limits or dispatches before commit.
- GREEN: cd backend && python -m pytest tests/test_discovery_tasks.py tests/test_zjw_discovery.py tests/test_import_zjw_api.py -q — expected: PASS for two-page/three-new cap, atomic dispatch and all pause cases.
- Batch check: cd backend && ruff check app/tasks/discovery_tasks.py app/services/imports/submission.py app/services/imports/zjw_discovery.py — expected: PASS.

**Commit:**

git commit -m "采集：限制组卷网发现并提交后派发"

### Task 3: 限速详情访问并暂停受限 batch

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 6、8 节。

**Outcome:** 标准 PDF 阶段只在首次抓取来源 HTML 前按 job 快照等待；详情访问受限、登录、验证码或超时时以稳定脱敏错误停止 job 并暂停父 batch。

**Files:**
- Modify: backend/app/services/imports/stages/prepare_pdf.py
- Modify: backend/tests/test_prepare_pdf_stage.py
- Modify: backend/tests/test_security.py

**Interfaces:**
- _AttemptSnapshot 新增 batch_id 与 source_request_policy；prepare_standard_pdf 接受 sleeper 和 random_wait 注入点，生产默认使用 time.sleep 与 10 至 20 秒随机值。
- 仅在 source_html_file_id 为空且即将首次调用 SafeHtmlFetcher 时等待；复用已保存 source HTML 时不等待、不联网。
- 详情层将 401、403、429、Timeout、限制 HTML 和登录/验证码 HTML 映射为不可重试的安全 ImportStageError；pause_parent_batch 原子写入 paused 状态、reason、计数和脱敏审计。

**Acceptance behavior:**
- 等待前后都检查取消；取消、缓存 HTML、来源身份冲突和非受限渲染失败保持现有语义，不被错误映射为访问限制。
- 受限错误只尝试一次，job.error_detail 与 AuditEvent 仅含稳定 code、safe reason 与 retryable=false；不保存响应正文、异常字符串、Cookie 或敏感 URL 查询。
- 父 batch 即使发现阶段此前完成，也能因后续详情受限被标为 paused，防止重新提交同一 batch 后继续自动访问。

**Implementation notes:**
- 使用现有 _validate_zjw_html_fd 的限制信号和 SafeHtmlFetcher 异常分类；新增映射必须集中在 prepare_pdf.py，不能把原始外站异常传到 API。

**Focused verification:**
- RED: cd backend && python -m pytest tests/test_prepare_pdf_stage.py -q — expected failure: no per-job delay and restricted details remain retryable.
- GREEN: cd backend && python -m pytest tests/test_prepare_pdf_stage.py tests/test_zjw_collector.py tests/test_security.py -q — expected: PASS for injected waits, cache reuse, pause mapping and secret-safe errors.
- Batch check: cd backend && ruff check app/services/imports/stages/prepare_pdf.py — expected: PASS.

**Commit:**

git commit -m "采集：限速组卷网详情并暂停受限批次"
