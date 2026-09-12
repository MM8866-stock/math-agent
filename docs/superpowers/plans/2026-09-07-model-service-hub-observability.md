# 模型服务中心：调用监控与审计大盘 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 基于已有安全调用元数据展示可解释的用量、延迟、失败与配置审计，不采集题目正文。

**Architecture:** 直接聚合 A6 的 model_call_attempts，分开统计逻辑请求和供应商尝试。先以有限窗口和合适索引提供查询与轮询 UI，不引入实时流平台、商业计费或独立时序数据库。

**Tech Stack:** PostgreSQL、SQLAlchemy、FastAPI、Celery 保留期任务、Next.js、Vitest、Playwright。

**Approved Spec:** [`docs/superpowers/specs/2026-09-07-model-service-hub-redesign.md`](../specs/2026-09-07-model-service-hub-redesign.md)，第四版；正式 LLM 切题方向已获用户确认，安全底座基线 `ddc1e67`。

**Status:** 已完成原分支实现与隔离验收；C1=`f3e3eab`，C2=`5c243cd`，取消竞态修复=`0afce4a`。逐 Task 状态、提交与验证证据以 [实施总览](2026-09-07-model-service-hub-execution-overview.md) 为准；未合并、推送或部署。

## Global Constraints

- 依赖 [A 计划](2026-09-07-model-service-hub-foundation.md) A6 的采集和 [B 计划](2026-09-07-model-service-hub-llm.md) B9 的正式切题/真实目标记录。不能到本阶段才首次记用量。
- 按 A 计划的平台、隔离 DB/Redis、未提交变更保护及一批一提交执行；所有路径相对仓库根目录。本计划编写不执行以下命令。
- 调用正文、Prompt 哈希等可能形成内容侧信道的数据不新增到大盘；key/revision 审计只展示脱敏元数据。
- 无 usage 不等于 0，估算不伪装精确值；默认不显示货币费用。未调用的用途显示“暂无调用”，不是伪造正常率。

## 2026-09-12 实际采集口径补充

A6实际只有`token_usage`总量，且一次attempt成功不证明整个逻辑调用已结束。因此C1作最小加法：

- 增加无正文、append-only的`model_call_outcomes`终态记录；新逻辑调用在重试/备用全部结束后
  仅记一次。未准入单列rejected，旧调用/崩溃缺终态明确unknown，不据最后一条attempt猜成功率。
- 明确新operation区分诊断、普通生产、production_split；无法证明的旧chat/embedding保留unknown。
  流水仍展示每次真实目标，任务汇总按task_id，不把窗口调用数表述为试卷数。
- DTO保留input_tokens/output_tokens但返回null（未采集），补total_tokens及known_usage_count；
  unknown为总量缺失，estimated只计算有数值且标估算的记录。部分已知总量不能假装完整用量。
- 近24h/7d平均与p95直接用窗口内attempt耗时，UI明确“尝试耗时”。日汇总只保留计数与耗时和，
  不存可被误平均的每日p95。30天原始数据足以支撑近7天API。
- 独立维护角色分批增量汇总已闭合UTC日，原始行的聚合标记与汇总同事务提交；晚到记录只累加
  尚未聚合的部分，重复执行不覆盖已清理历史。日汇总逻辑结果仅含明确终态，不伪造旧调用结局。
  原始明细和终态30天、汇总及模型配置审计365天；其他领域审计不在本任务清理范围。

## 并行边界

- C1 必须等待 A6 的真实采集与 B9 的联合验收完成；在此前只允许做只读查询样本、前端展示草图或测试数据设计，不能创建会假定未落地字段的 migration/API。
- C2 以 C1 返回的窗口、游标、unknown/estimated 口径为唯一契约。可在 C1 DTO 冻结后并行准备无状态组件和 mock 测试，但不得在 C1 的保留期、索引、权限测试通过前合并页面或 E2E 改动。
- 监控阶段刻意不再拆出第二条后端写入轨道：C1 的聚合、保留期和权限与 C2 的展示是单一审计口径，强行并行实现会造成指标与页面不一致。执行 worktree、数据库和 Redis 隔离继续遵守 A 计划的并行规则。

## 文件结构

- `model_metrics.py` 负责只读聚合/游标查询；`model_metrics_tasks.py` 负责聚合及保留期维护，两者使用独立数据库权限。
- 前端 `MetricsAndAuditTab.tsx` 组合 KPI/流水与已有 `ModelAuditTab.tsx`；不另造版本审计事实源。
- 新 migration 实际使用 `0034_model_metrics_indexes.py` 接在 B7 的 0033 后（A5补充0030使原编号顺延）；下列早期0033引用按此映射执行，执行时若 head 再变化先同步编号。

---

### Task C1: 指标查询与保留期维护

**Spec:** §4.4、§9 阶段三；依赖 A6、B9。

**Outcome:** 管理员可查询 24h/7d 指标和最近流水，历史原始尝试按策略清理但聚合/审计保留。

**Files:**
- Create: `backend/app/services/settings/model_metrics.py`, `backend/app/models/model_metric_daily.py`, `backend/app/models/model_call_outcome.py`, `backend/app/tasks/model_metrics_tasks.py`, `backend/alembic/versions/0034_model_metrics_indexes.py`, `backend/tests/test_model_metrics.py`, `backend/tests/test_model_metrics_retention.py`。
- Modify: `backend/app/api/settings.py`, `backend/app/schemas/model_hub.py`, `backend/app/models/__init__.py`, `backend/app/tasks/celery_app.py`, `backend/app/config.py`。
- 补充采集：`call_telemetry.py`、六处已有CallTelemetryContext创建点；不增加正文、Prompt哈希或新的模型调用。
- Test: `backend/tests/test_model_metrics.py`, `backend/tests/test_model_metrics_retention.py`。

**Interfaces:**
- `GET /settings/model-metrics`：window仅24h/7d（默认24h），purpose可省略或为question_embedding/llm_analyzer/llm_auditor/mineru_ocr之一；返回 `generated_at/window_start/window_end/groups[]/recent_calls[]`，groups含logical_calls/attempts/success_rate/avg_duration_ms/p95_duration_ms/input_tokens/output_tokens/unknown_usage_count/estimated_usage_count。
- 成功率按结束的逻辑调用口径；attempts按真实尝试计数，未准入请求另列rejected_calls。p95基于窗口内实际耗时，不对每日p95再平均。recent_calls默认50；`GET /settings/model-call-attempts` 接收可省略cursor（使用响应next_cursor）和limit（整数1–100，默认50），按created_at+attempt_id稳定游标，非法cursor或越界limit返回422；分页不能绕过原用途/时间过滤条件。
- 每日汇总任务仅覆盖已闭合 UTC 日，按日期/用途/revision/模型键幂等 upsert；30 天原始尝试清理前先确认对应聚合完成。365 天汇总/审计维护使用受控角色。

**Acceptance behavior:** 重试/备用不重复计算逻辑成功率；unknown 显示未知；诊断/production_split 可区分，窗口调用量不伪装试卷数，按 task_id 展示正式切题汇总；非管理员 403。跨午夜边界、无数据、晚到记录和重复聚合正确；raw 删除不会让近 7 天报告丢数据。

**Implementation notes:** 对有限过滤条件及时间排序加索引，EXPLAIN 验证窗口查询不无限扫描；游标不接受任意 SQL。后台聚合/维护失败要告警，不赋予 API 审计 DELETE 权限。保留期任务先聚合再清理，事务分批且可恢复。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_model_metrics.py tests/test_model_metrics_retention.py -q)` — RED 为重复用量/保留期行为缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`；专用测试库执行 0034 迁移及索引/权限断言。

**Commit:** `git commit -m "feat: 提供模型用量查询与保留期维护"`

### Task C2: 监控页面与整体交付验收

**完成记录（2026-09-13）：** `5c243cd`。实际增加`ModelTaskDialog.tsx`和`model-metrics.ts`
承接只读任务与状态映射；API沿用现有barrel导出，无需修改`api/index.ts`。最终后端1378、
前端143、模型联合E2E5、原界面双端E2E12、代理1、平台合同102均通过；默认Turbopack构建、
87客户端资源隔离、双lint和仓库预检通过。取消竞态另由`0afce4a`先RED后GREEN修复。
稳定原分支预览已启动，保留worktree；这不代表真实供应商/生产网络或费用已获验收。

**Spec:** §5、§8、§9；依赖 C1。

**Outcome:** 页面展示准确 KPI、可追踪调用和配置历史，轮询有限且错误不泄密。

**Files:**
- Create: `frontend/src/features/settings/MetricsAndAuditTab.tsx`, `frontend/src/features/settings/MetricsKpiGrid.tsx`, `frontend/src/features/settings/ModelCallTable.tsx`, `frontend/tests/integration/model-metrics.test.tsx`。
- Modify: `frontend/src/features/settings/ModelServiceSettings.tsx`, `frontend/src/features/settings/ModelAuditTab.tsx`, `frontend/src/lib/api/settings.ts`, `frontend/src/lib/api/types.ts`, `frontend/src/lib/api/index.ts`, `frontend/tests/e2e/model-service-hub.spec.ts`, `docs/guides/模型服务中心迁移与运维指南.md`, `docs/reports/集成测试记录.md`, `docs/reports/README.md`。
- Test: `frontend/tests/integration/model-metrics.test.tsx`, `frontend/tests/e2e/model-service-hub.spec.ts`。

**Interfaces:** 直接消费 C1 DTO；active tab 默认 15 秒刷新，隐藏页面/切走标签停止，异常指数退避上限 60 秒；显示 generated_at 和 stale 提示，不承诺 WebSocket 实时流。

**Acceptance behavior:** 24h/7d、用途筛选、逻辑/尝试计数、unknown/estimated 用量、fallback 目标和错误中文文案正确；最近 50 条可游标继续加载；关联任务只通过已有授权路由访问，审计不带 key/正文。

**Implementation notes:** 使用简单可访问表格/统计卡，不为初版引入大图表依赖；日期展示用户时区，统计窗口仍按 API 返回边界。配置历史和维护策略说明复用原组件/指南，不另建审计写入 API。

**Focused verification:**
- RED/GREEN: `(cd frontend && npm test -- tests/integration/model-metrics.test.tsx)` — RED 为 unknown/轮询/错误状态缺失；GREEN PASS。
- Batch check: `(cd frontend && npm run lint && npm test && npm run build)`；`(cd frontend && npm run test:e2e -- tests/e2e/model-service-hub.spec.ts --project=chromium)`（A10 隔离环境）；后端全量和 CI 既有门禁保持通过。

**Commit:** `git commit -m "feat: 展示模型调用监控与配置审计大盘"`

## 总体验收映射

| 规格验收主题 | 实施批次 |
| --- | --- |
| 单活、CAS、禁用与 legacy | A1、B1 |
| 引用回收、旧快照恢复 | A2 |
| 发布、锁寿命、可靠重建 | A3 |
| 公网/内网准入、DNS/容器 | A4、A9 |
| 分布式许可/累计预算/日志隐私 | A5、A6 |
| 模型发现及向量纯沙盒 | A7、A8 |
| LLM revision/缓存/熔断/切题 | B1–B3 |
| 正式切题策略/生产预算/来源/检查点/审核 UI | B5–B8 |
| 最终 DOM、用途卡、只读 OCR | B4 |
| 迁移、原导入回归、CI | A9–A10、B9 |
| 用量口径、保留期、监控 UI | C1–C2 |

执行完毕需按 verification-before-completion 收集新鲜证据并按仓库分支收尾流程交接；不得仅凭本映射表或单元测试宣称生产可用。没有授权的真实模型/生产环境验收应明确列为未执行。
