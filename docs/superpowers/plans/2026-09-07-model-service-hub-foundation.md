# 模型服务中心：一致性、安全与向量沙盒 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在不破坏现有导入与向量检索的前提下，交付可安全切换、回收和诊断的模型服务底座及向量沙盒。

**Architecture:** 复用现有绑定、revision、重建和发布服务，增加用途控制、持久引用及发布版本校验。将安全出站和诊断预算拆为小模块，原设置服务保留兼容入口；所有新运行路径完成联合验收后才开启。

**Tech Stack:** FastAPI、SQLAlchemy sync/async、Alembic、PostgreSQL/pgvector、Redis、Celery、Next.js、Vitest/MSW、Playwright。

**Approved Spec:** [`docs/superpowers/specs/2026-09-07-model-service-hub-redesign.md`](../specs/2026-09-07-model-service-hub-redesign.md)，第四版；底座基线 `ddc1e67`，新增正式 LLM 切题方向已由用户确认。

**Status:** 按用户要求与设计同步生成，待最终书面确认；未执行、不代表生产放行。

## Global Constraints

- 按仓库 AGENTS.md 和规格 §3/§4/§7/§8 执行；中文提交，Python 3.14、Node 24、npm 11、项目本地依赖。规划环境发现 Node 26，执行前必须切回 Node 24，不自动安装系统工具。
- 全部路径相对仓库根目录；命令从根目录执行，括号内显式切目录。每个 Task 一个已验证提交，不提交 RED 中间态。新文件列在 Create，现有文件列在 Modify；共享文件按依赖串行修改，不借任务重构无关模块。
- 编写时有用户未提交改动：`backend/app/schemas/settings.py`、`backend/app/services/settings/model_providers.py`、`docs/superpowers/specs/README.md` 和 `.zcode/`。执行前逐项核对/保留；新 worktree 不会自动包含这些变更，未经用户选择不丢弃或擅自搬运。下面任务不是对其完成度的认定。
- 默认在当前任务编写计划；执行时才按 using-git-worktrees 决定隔离工作树。未授权 Goal/SDD、并行 Agent、部署、付费 API 或推送。
- 安全收紧是显式兼容变更，不能以关闭 TLS、跳过测试、跨空间改名向量或 env 静默回退绕过。MinerU 本期只读。
- 本计划 A1–A10 → [LLM 计划](2026-09-07-model-service-hub-llm.md) B1–B9 → [监控计划](2026-09-07-model-service-hub-observability.md) C1–C2。未完成后续 UI 的阶段不展示伪造 KPI/未实现按钮。

## 仓库事实与文件结构

- 当前 migration head：`0024_candidate_stale_idx`；本计划预留 0025–0029，后续 B1 使用 0030。若执行时 head 已变化，先重编号并同步计划/测试，不改历史迁移。
- `backend/app/services/settings/model_providers.py` 已有 DNS 固定与 revision，不能另造一套绕过它的 HTTP 客户端。
- `backend/app/services/settings/embedding_rebuilds.py`、`backend/app/services/questions/publishing.py`、`backend/app/services/imports/stages/route.py` 是切换和发布核心；规则切题主线不在 A 阶段替换。
- 新增 `purpose_controls.py` 管准入/CAS；`binding_references.py` 管租约和回收；`publication.py` 管锁外准备/锁内提交；`provider_gateway.py` 管传输；`diagnostic_limits.py` 管限额；`call_telemetry.py` 管元数据。各模块不得隐式提交调用方事务。
- 新增的 ORM 文件在 `backend/app/models/__init__.py` 显式注册；新 API DTO 放 `backend/app/schemas/model_hub.py`，旧 `settings.py` 只做兼容转换；前端延续 `frontend/src/lib/api/types.ts` 与 `settings.ts` 的导出方式。

## 验证约定

- RED/GREEN 用同一个测试命令：先加入指定断言看到缺失行为失败，再实现并通过。所有预期均为未来执行要求，本计划编写不运行业务测试。
- PostgreSQL fixture 自动派生 `questionbank_test` 并会重建 schema；只在隔离本地/CI 环境运行，不并行运行主动提交事务的测试文件。A1 添加的 hub fixture 对不可达依赖明确失败，禁止 skip 冒充通过。
- Redis 测试使用 `MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14`，fixture 验证 loopback、DB 14，只删除本次随机前缀 key；不 FLUSHDB。不与 E2E DB 15 或生产队列共享测试 key。
- 常规 Batch check：`(cd backend && .venv/bin/ruff check app/)`；前端为 `(cd frontend && npm run lint && npm run build)`。迁移仅对经过 fixture 白名单校验的测试库运行，禁止计划执行者直接迁移现有开发/生产数据。

---

### Task A1: 用途控制与显式配置来源

**Spec:** 第四版 §3.1、§3.2、§7.1–§7.3。

**Outcome:** 存量配置可迁移为明确的 managed/legacy/disabled，用途切换有单调 generation，旧 CLI 和路由保留行为。

**Files:**
- Create: `backend/app/models/model_purpose_control.py`, `backend/app/schemas/model_hub.py`, `backend/app/services/settings/purpose_controls.py`, `backend/alembic/versions/0025_model_purpose_controls.py`, `backend/tests/model_hub_support.py`, `backend/tests/test_model_purpose_controls.py`。
- Modify: `backend/app/models/model_binding.py`, `backend/app/models/model_provider_revision.py`, `backend/app/models/__init__.py`, `backend/app/services/settings/model_bindings.py`, `backend/app/services/settings/runtime_model.py`, `backend/app/services/settings/model_providers.py`, `backend/app/api/settings.py`, `backend/app/utils/errors.py`, `backend/app/config.py`, `backend/tests/conftest.py`。
- Test: `backend/tests/test_settings_api.py`, `backend/tests/test_runtime_model_config.py`, `backend/tests/test_model_purpose_controls.py`。

**Interfaces:**
- Produces: immutable `PurposeSelection(purpose, mode, generation, binding_id, provider_revision_id)`；`resolve_purpose(db, purpose)`、`activate_binding(db, binding_id, expected_generation, expected_active_binding_id, actor, idempotency_key)` 以及 `check_admission(db, selection)`。sync Session 为核心，AsyncSession 使用 `run_sync`，HTTP 永远在返回后执行。
- DTO：新增 `generation/mode`；保留旧 `version` 表示目标 config_version。幂等键与请求摘要/结果存入有唯一约束的用途操作记录（同 migration），不能仅存在内存。
- `MODEL_HUB_ENABLED=false` 默认禁用新写入 API；完整 A 阶段后方可开启，不能已建立 disabled 控制后又用 flag 绕回无准入旧读取。

**Acceptance behavior:**
- disabled、managed 缺 active、数据库失败均不 env 回退；首次明确 legacy 才沿用现有解析器；显式空密钥/数值 0 语义不变。
- CAS stale/ABA 返回 409，幂等重复不二次递增；旧启用只接受 ready 并在用途锁内串行化，不声称具备客户端 CAS。
- 回填以可验证 revision 证据为准；无法还原则中止迁移并给出无秘密的对象 ID，不推测历史 revision。保留原唯一 active 索引。

**Implementation notes:** 0025 新增控制行、provider_revision_id/RESTRICT、revoked_at 和操作幂等记录；调整空库 CLI 激活入口也使用用途锁。加 feature flag 不是允许混用两个权威指针，迁移切流窗口须停止设置写入。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_model_purpose_controls.py tests/test_runtime_model_config.py tests/test_settings_api.py -q)` — RED 为缺失准入/CAS；GREEN 全 PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`；迁移测试在专用测试库对 0024 数据升级并验证 metadata，含异常回填事务回滚。

**Commit:** `git commit -m "feat: 建立模型用途控制与显式配置来源"`

### Task A2: 任务引用、检索租约与安全回收

**Spec:** §3.1.1–§3.1.2、§3.2；依赖 A1。

**Outcome:** 在途、可重试 failed 及检索引用阻止清理；旧空间清理可恢复，迟到任务无法重新写入。

**Files:**
- Create: `backend/app/models/model_binding_reference.py`, `backend/app/services/settings/binding_references.py`, `backend/alembic/versions/0026_binding_references.py`, `backend/tests/test_binding_references.py`。
- Modify: `backend/app/models/model_binding.py`, `backend/app/models/__init__.py`, `backend/app/services/imports/embedding_snapshot.py`, `backend/app/services/imports/submission.py`, `backend/app/services/imports/control.py`, `backend/app/services/imports/reprocessing.py`, `backend/app/services/imports/deletion.py`, `backend/app/services/imports/stages/embed.py`, `backend/app/tasks/import_pipeline/dispatcher.py`, `backend/app/services/questions/queries.py`, `backend/app/services/questions/embeddings.py`, `backend/app/services/settings/embedding_rebuilds.py`。
- Test: `backend/tests/test_binding_references.py`, `backend/tests/test_import_embedding_snapshot.py`, `backend/tests/test_embedding_rebuild.py`, `backend/tests/test_question_embedding_refresh.py`。

**Interfaces:** Consumes A1 锁协议；produces `acquire_reference(db, binding_id, owner_type, owner_id, execution_token, expires_at)`、`check_reference(db, reference_id, execution_token)`、`release_reference(db, reference_id)`、`begin_cleanup(db, binding_id, actor)`；返回引用 ID，不返回密钥。`vector_storage_state` 独立于 binding.status。

**Acceptance behavior:**
- queued/running/failed 回填引用；任务创建、恢复和 cleanup 使用同一用途锁。cleaning/cleaned 拒绝新引用及迟到写回。
- 查询先租约再生成向量，截止前完成查询，否则放弃结果；旧空间 retired 不等于无引用。
- 7 天保留及回滚保护期内不删除；分批删除崩溃后继续，不级联删配置；已清理返回不可自动重试 `SNAPSHOT_EXPIRED`。

**Implementation notes:** 任务持久引用不按时间失效；取消需先撤销 execution_token 再释放。检索临时引用默认 60 秒，不跨 HTTP 持事务。重跑创建新任务并记录来源，禁止改写原快照。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_binding_references.py tests/test_import_embedding_snapshot.py tests/test_embedding_rebuild.py tests/test_question_embedding_refresh.py -q)` — RED 为引用竞争/过期行为缺失；GREEN 含真实双连接清理竞争 PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 保护模型快照引用与旧向量回收"`

### Task A3: 跨版本发布与可靠重建切换

**Spec:** §3.1 发布/锁协议、§7.3；依赖 A1–A2。

**Outcome:** 旧导入恢复后仍在当前空间完成发布复核，新题不会只写旧向量；重建提交与投递可恢复。

**Files:**
- Create: `backend/app/services/questions/publication.py`, `backend/app/models/model_hub_outbox.py`, `backend/app/services/settings/rebuild_outbox.py`, `backend/alembic/versions/0027_publication_and_outbox.py`, `backend/tests/test_model_hub_publication.py`, `backend/tests/test_rebuild_outbox.py`。
- Modify: `backend/app/models/model_purpose_control.py`, `backend/app/models/__init__.py`, `backend/app/services/questions/publishing.py`, `backend/app/services/questions/editing.py`, `backend/app/services/questions/deletion.py`, `backend/app/services/questions/review.py`, `backend/app/services/questions/duplicate_matcher.py`, `backend/app/services/imports/stages/route.py`, `backend/app/services/settings/review_policy.py`, `backend/app/services/settings/embedding_rebuilds.py`, `backend/app/tasks/embedding_rebuild_tasks.py`, `backend/app/tasks/question_embedding_tasks.py`, `backend/app/tasks/celery_app.py`。
- Test: `backend/tests/test_model_hub_publication.py`, `backend/tests/test_rebuild_outbox.py`, `backend/tests/test_route_embedding_namespace.py`, `backend/tests/test_review_api.py`, `backend/tests/test_embedding_rebuild.py`。

**Interfaces:** `prepare_publication(...) -> PublicationSnapshot(binding_id, generation, policy_version, corpus_revision, candidate_hash, vector, evidence)` 在锁外准备；`commit_publication(db, snapshot, actor)` 在锁内校验并调用已有底层发布。corpus_revision 位于 question_embedding 控制行；outbox 按 rebuild_id/event_type 唯一，投递仅在提交之后。

**Acceptance behavior:**
- v1 导入、v2 切换、v2 新题、v1 任务恢复顺序下，不遗漏当前重复且自动发布写入 v2；策略/候选/题库变化使旧审核结果失效。
- 两发布事务串行化后第二个看到第一个；人工 embedding_pending 保留但不能冒充自动去重成功。来源关系与历史引用不丢失。
- SHARE 锁持有到提交，HTTP 不在锁内；锁超时/取消/旧 generation 保持原 active；重复 outbox 不重复重建。

**Implementation notes:** 控制→策略→job→binding→表→题目锁顺序统一；不得在已有候选锁内反向调用 prepare/commit。0027 承载 corpus_revision 和 outbox；以已有 reconcile task 驱动 outbox，不另建消息平台。3 次有限发布重做和规格事务 deadline 均需注入时钟验证。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_model_hub_publication.py tests/test_rebuild_outbox.py tests/test_route_embedding_namespace.py tests/test_review_api.py tests/test_embedding_rebuild.py -q)` — RED 为跨版本漏检/可靠投递缺失；GREEN 真实竞争 PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 保证跨版本发布与重建切换一致性"`

### Task A4: 统一安全出站与部署目标登记

**Spec:** §4.1、§7.3；依赖 A1。

**Outcome:** 公网/内网连接在服务端强制分流，直调 API 不能绕过目标限制，连接池可适应容器 IP 变化。

**Files:**
- Create: `backend/app/clients/provider_gateway.py`, `backend/app/clients/provider_targets.py`, `backend/app/services/settings/provider_catalog.py`, `backend/tests/test_provider_gateway.py`, `backend/tests/test_provider_targets.py`。
- Modify: `backend/app/services/settings/model_providers.py`, `backend/app/services/safe_http.py`, `backend/app/schemas/settings.py`, `backend/app/schemas/model_hub.py`, `backend/app/config.py`, `backend/app/clients/embedding.py`, `backend/app/services/settings/model_bindings.py`, `backend/app/cli.py`。
- Test: `backend/tests/test_provider_gateway.py`, `backend/tests/test_provider_targets.py`, `backend/tests/test_embedding_client.py`, `backend/tests/test_settings_api.py`。

**Interfaces:** `resolve_target(target_id | public_url) -> ValidatedTarget`；`ProviderGateway.request(target, operation, payload, credential, deadline) -> BoundedResponse`，操作枚举 `models/embedding/chat`。sync/async 入口共享校验规则；原 `ModelProviderHttpGateway` 保留兼容导出。`GET /settings/model-provider-presets` 只返回可选 target_id/展示信息，不回传凭据。

**Acceptance behavior:** 全 A/AAAA 校验、443、SNI、禁代理/重定向、绝对 api_path/编码逃逸拒绝；loopback 只在指定 target 下允许。Compose 名字使用配置解析器，新连接重解析并 pin，老连接最长 60 秒；删除白名单后禁止新调用。

**Implementation notes:** 模板是纯配置，不启动网络；`auth_mode=none` 仅部署目标允许。不得顺便改变 ZJW/MinerU 其他下载策略，复用 safe_http 时保留其现有测试。新网关流式限制解压后字节，限额/duration 由调用层传入。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_provider_targets.py tests/test_provider_gateway.py tests/test_embedding_client.py tests/test_settings_api.py -q)` — RED 为绕过/换 IP 契约缺失；GREEN 含 TLS Host/SNI 与混合地址断言 PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 统一模型服务安全出站与部署目标"`

### Task A5: 诊断并发与持久预算

**Spec:** §4.4；依赖 A1、A4。

**Outcome:** 多进程诊断共享许可与按日预算，超时、重启及重复结算不恢复未知消耗。

**Files:**
- Create: `backend/app/models/diagnostic_budget.py`, `backend/app/services/settings/diagnostic_limits.py`, `backend/alembic/versions/0028_diagnostic_budgets.py`, `backend/tests/test_diagnostic_limits.py`。
- Modify: `backend/app/models/__init__.py`, `backend/app/config.py`, `backend/app/services/settings/model_providers.py`, `backend/app/services/settings/model_bindings.py`, `backend/app/schemas/model_hub.py`, `backend/app/utils/errors.py`, `backend/tests/model_hub_support.py`。
- Test: `backend/tests/test_diagnostic_limits.py`。

**Interfaces:** `DiagnosticPermit`（owner token/deadline）、`reserve_attempt(db, attempt_id, actor_id, units)`、`settle_attempt(db, attempt_id, usage | unknown)`；以 PostgreSQL 账本为权威，Redis 只管频率/许可。调用入口包裹 permit，出站前 commit reservation，返回后结算。

**Acceptance behavior:** 3 个全部署许可、用户/IP 各 20/min；UTC 每日默认 100k/500k；重试每次独立预留但不重复结算。数据库/Redis 不可用不放行；进程退出后租约有限释放，不 FLUSHDB，不在事务内 HTTP。

**Implementation notes:** `MODEL_HUB_TEST_REDIS_URL` 专用 DB 14；预算锁顺序全局→用户。模型无可靠输入上限/输出约束时不开放诊断；缓存命中不占上游许可。限流头只解析可信代理链。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_diagnostic_limits.py -q)` — RED 为跨进程超发/重复预留；GREEN 真 Redis/PG PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 限制模型诊断并发与持久用量预算"`

### Task A6: 调用元数据与隐私审计底座

**Spec:** §4.4、§9；依赖 A1、A4–A5。

**Outcome:** 每次模型上游尝试具有可追踪元数据，失败链路不泄漏正文或密钥；无需等待大盘才采集。

**Files:**
- Create: `backend/app/models/model_call_attempt.py`, `backend/app/services/settings/call_telemetry.py`, `backend/alembic/versions/0029_model_call_attempts.py`, `backend/tests/test_model_call_telemetry.py`。
- Modify: `backend/app/models/__init__.py`, `backend/app/services/audit.py`, `backend/app/clients/provider_gateway.py`, `backend/app/services/settings/model_providers.py`, `backend/app/services/settings/model_bindings.py`, `backend/app/main.py`。
- Test: `backend/tests/test_model_call_telemetry.py`, `backend/tests/test_audit_service.py`。

**Interfaces:** `CallAttemptRecord(logical_call_id, attempt_id, purpose, binding_id?, revision_id?, model, operation, status, duration_ms, token_usage?, usage_estimated, fallback_reason?, task_id?)`；`record_attempt(db, record)` 按 attempt_id 幂等，不接收 payload、response 或任意 usage_json。

**Acceptance behavior:** 网关拒绝/上游超时均有分类；调用量区分逻辑与 attempt；安全错误不回显 canary。audit 与配置变化同事务；应用权限不能 UPDATE/DELETE 配置审计，受控维护身份才可保留期清理。

**Implementation notes:** 0018 已删除 llm_call_logs，本批创建 `model_call_attempts`，不要复活旧 file/task 外键。部署角色赋权与审计表约束需在隔离测试角色验证，不修改当前操作者权限；若 metadata 写入失败，诊断错误可解释，配置变更必须回滚。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_model_call_telemetry.py tests/test_audit_service.py -q)` — RED 为元数据/脱敏/权限约束缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`。

**Commit:** `git commit -m "feat: 采集模型调用元数据并保护隐私审计"`

### Task A7: 服务商发现与降级选择闭环

**Spec:** §4.2(1)、§5.3；依赖 A4–A6。

**Outcome:** 管理员可选择模板、测试目标并查看有来源标记的模型列表；错误不会显示成健康。

**Files:**
- Create: `backend/app/services/settings/model_discovery.py`, `backend/tests/test_model_discovery.py`, `frontend/src/features/settings/ModelDiscoveryDialog.tsx`, `frontend/tests/integration/model-discovery.test.tsx`。
- Modify: `backend/app/api/settings.py`, `backend/app/schemas/model_hub.py`, `frontend/src/features/settings/ProviderTab.tsx`, `frontend/src/lib/api/settings.ts`, `frontend/src/lib/api/types.ts`, `frontend/src/lib/api/index.ts`, `frontend/src/lib/view-models/settings.ts`。
- Test: `backend/tests/test_model_discovery.py`, `frontend/tests/integration/model-discovery.test.tsx`。

**Interfaces:** `GET /settings/model-providers/{id}/models` → `ModelDiscoveryDto`（revision_id/source/is_fallback/fallback_reason/stale/fetched_at/models[type=unknown 可选]）；消费 A4 presets。

**Acceptance behavior:** 5 分钟缓存/同 revision 24 小时陈旧缓存/预设/空列表按序；30 秒负缓存与 single-flight；无权模型手填仍需 probe。403 discovery 不熔断其他操作，安全拒绝不伪装降级。模板本地目标只发送 target_id。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_model_discovery.py -q)`；`(cd frontend && npm test -- tests/integration/model-discovery.test.tsx)` — RED 缺失来源/错误状态；GREEN PASS。
- Batch check: `(cd frontend && npm run lint && npm run build)` 与后端 ruff。

**Commit:** `git commit -m "feat: 提供可追溯的模型发现与降级选择"`

### Task A8: 向量沙盒 API 与页面

**Spec:** §4.2(2)、§5/§6；依赖 A2、A4–A6。

**Outcome:** 管理员针对固定 binding 试算两题相似度，准确显示动态阈值且不修改业务数据。

**Files:**
- Create: `backend/app/services/settings/playground.py`, `backend/tests/test_embedding_playground.py`, `frontend/src/features/settings/PlaygroundTab.tsx`, `frontend/src/features/settings/EmbeddingSimilarityTester.tsx`, `frontend/tests/integration/embedding-playground.test.tsx`。
- Modify: `backend/app/api/settings.py`, `backend/app/schemas/model_hub.py`, `frontend/src/features/settings/ModelServiceSettings.tsx`, `frontend/src/lib/api/settings.ts`, `frontend/src/lib/api/types.ts`, `frontend/src/lib/api/index.ts`。
- Test: `backend/tests/test_embedding_playground.py`, `frontend/tests/integration/embedding-playground.test.tsx`。

**Interfaces:** `POST /settings/playground/embedding-similarity`；`EmbeddingSimilarityDto` 精确沿用规格 binding/config_version/policy_version/evaluation_only/decision/thresholds/is_calibrated。本期没有人工校准记录时始终 false，不假设已有校准表。

**Acceptance behavior:** 使用指定草稿/active revision、生产预处理；空/超长、NaN/Inf/零向量/维度错误拒绝；0.942 默认建议复核，自定义阈值正确；所有分支无题库/审核写入且不保存正文，预算及租约强制执行。

**Focused verification:**
- RED/GREEN: `(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_embedding_playground.py -q)`；`(cd frontend && npm test -- tests/integration/embedding-playground.test.tsx)` — RED 为功能/纯度断言失败；GREEN PASS。
- Batch check: `(cd frontend && npm run lint && npm run build)` 与后端 ruff。

**Commit:** `git commit -m "feat: 提供无副作用的向量相似度沙盒"`

### Task A9: 迁移、回退与出站预检入口

**Spec:** §7.3；依赖 A1–A8。

**Outcome:** 运维能只读预检迁移与宿主/容器目标，识别不可安全回退的旧版本；不会隐式使用收费 API。

**Files:**
- Create: `backend/app/services/settings/hub_preflight.py`, `backend/tests/test_model_hub_migrations.py`, `backend/tests/test_model_hub_preflight.py`, `docs/guides/模型服务中心迁移与运维指南.md`。
- Modify: `backend/app/cli.py`, `docs/guides/前后端联调测试指南.md`。
- Test: `backend/tests/test_model_hub_migrations.py`, `backend/tests/test_model_hub_preflight.py`。

**Interfaces:** `python -m app.cli model-hub-preflight` 返回安全 JSON（control 状态、revision/引用异常、允许目标解析结果摘要），默认无推理请求；`--check-network` 仅执行解析/TLS 诊断，明确标记非模型能力测试。

**Acceptance behavior:** 0024→0029 存量数据 backfill/RESTRICT 验证；无法证明历史 revision 产生清晰失败。新旧 URL 转换不重复 /v1，不打印 env。指南给出设置写入暂停、引用回填、feature flag 切流及禁用状态回退限制。

**Focused verification:**
- RED/GREEN: `(cd backend && .venv/bin/python -m pytest tests/test_model_hub_migrations.py tests/test_model_hub_preflight.py -q)` — RED 为迁移/预检行为缺失；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/)`；文档命令与 CLI help 对照，无实际部署。

**Commit:** `git commit -m "feat: 提供模型服务迁移预检与安全回退指引"`

### Task A10: 底座联合验收与 CI 接线

**Spec:** §8、§9；依赖 A1–A9。

**Outcome:** CI 实际执行新沙盒和一致性门禁，模型服务底座在受控上游环境可端到端验收。

**Files:**
- Create: `frontend/tests/e2e/model-service-hub.spec.ts`, `backend/tests/model_hub_fake_provider.py`。
- Modify: `frontend/tests/e2e/global-setup.ts`, `frontend/tests/e2e/global-teardown.ts`, `frontend/tests/e2e/runtime.ts`, `.github/workflows/ci.yml`, `docs/reports/集成测试记录.md`, `docs/reports/README.md`。
- Test: `frontend/tests/e2e/model-service-hub.spec.ts`。

**Interfaces:** 复用现有 E2E_START_BACKEND、questionbank_e2e 与 Redis DB15 隔离器；fake provider 只由测试 runner 显式启动并登记测试 target_id，不添加生产 auth bypass 路由。

**Acceptance behavior:** 管理员模板/发现→创建草稿→试算→动态阈值；普通用户 403；桌面/窄屏、限额与上游失败均可理解。PG/Redis 不可达不得将新增一致性用例 skip 记作通过；保留原 CI 所有 jobs。

**Focused verification:**
- RED/GREEN: `(cd frontend && npm run test:e2e -- tests/e2e/model-service-hub.spec.ts --project=chromium)` — 在已按现有 runtime 配好隔离 E2E 环境下，RED 为完整链路缺口；GREEN PASS。
- Batch check: `(cd backend && .venv/bin/ruff check app/ && .venv/bin/python -m pytest tests/ -v --tb=short)`；`(cd frontend && npm run lint && npm test && npm run build)`；CI 内保留 `alembic upgrade head`/`alembic check`、原 E2E 与 macOS 门禁。
- 只在用户授权的联调窗口按指南运行真实服务，记录实际覆盖和未覆盖；执行计划本身不授权付费模型调用或生产迁移。

**Commit:** `git commit -m "test: 接入模型服务底座端到端与迁移门禁"`

## 自检与交接

- 规格 §3 对应 A1–A3；§4.1 A4；§4.4 A5–A6；§4.2 向量/发现 A7–A8；§7 A1/A9；§8 A10。LLM 和监控不声称在本计划完成。
- 所有新测试及签名已指定定义批次；共享 API/ORM 注册文件按上述依赖串行修改。A1–A9 可独立审查，但新控制路径必须在 A10 联合通过后开启。
- 本计划无执行证据；执行开始前核对工作树改动、迁移 head、依赖版本与用户选择的执行方式。
