# 模型服务中心：一致性、安全与向量沙盒 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在不破坏现有导入与向量检索的前提下，交付可安全切换、回收和诊断的模型服务底座及向量沙盒。

**Architecture:** 复用现有绑定、revision、重建和发布服务，增加用途控制、持久引用及发布版本校验。将安全出站和诊断预算拆为小模块，原设置服务保留兼容入口；所有新运行路径完成联合验收后才开启。

**Tech Stack:** FastAPI、SQLAlchemy sync/async、Alembic、PostgreSQL/pgvector、Redis、Celery、Next.js、Vitest/MSW、Playwright。

**Approved Spec:** [`docs/superpowers/specs/2026-09-07-model-service-hub-redesign.md`](../specs/2026-09-07-model-service-hub-redesign.md)，第四版；底座基线 `ddc1e67`，新增正式 LLM 切题方向已由用户确认。

**Status:** 已批准、执行中。A1 已有实现提交但尚未在本文标记为验收完成；逐 Task 状态、提交与验证证据以 [实施总览](2026-09-07-model-service-hub-execution-overview.md) 为准，未提交改动不代表生产放行。

## Global Constraints

- 按仓库 AGENTS.md 和规格 §3/§4/§7/§8 执行；中文提交，Python 3.14、Node 24、npm 11、项目本地依赖。规划环境发现 Node 26，执行前必须切回 Node 24，不自动安装系统工具。
- 全部路径相对仓库根目录；命令从根目录执行，括号内显式切目录。每个 Task 一个已验证提交，不提交 RED 中间态。新文件列在 Create，现有文件列在 Modify；共享文件按依赖串行修改，不借任务重构无关模块。
- 编写时有用户未提交改动：`backend/app/schemas/settings.py`、`backend/app/services/settings/model_providers.py`、`docs/superpowers/specs/README.md` 和 `.zcode/`。执行前逐项核对/保留；新 worktree 不会自动包含这些变更，未经用户选择不丢弃或擅自搬运。下面任务不是对其完成度的认定。
- 默认在当前任务编写计划；执行时才按 using-git-worktrees 决定隔离工作树。未授权 Goal/SDD、并行 Agent、部署、付费 API 或推送。
- 安全收紧是显式兼容变更，不能以关闭 TLS、跳过测试、跨空间改名向量或 env 静默回退绕过。MinerU 本期只读。
- 本计划 A1–A10 → [LLM 计划](2026-09-07-model-service-hub-llm.md) B1–B9 → [监控计划](2026-09-07-model-service-hub-observability.md) C1–C2。未完成后续 UI 的阶段不展示伪造 KPI/未实现按钮。

## 并行执行拓扑与集成闸门

本计划允许按依赖并行，不允许以共享工作树并发改写同一套 ORM、迁移或设置 API。并行的目标是缩短两个独立关键路径，不是把所有 Task 同时启动后再依赖冲突解决。

```text
A1
├─ A2 → A3 ────────────────────────────┐
└─ A4 → A5 → A6 → A7 ──────────────────┤
       A2 + A4 + A5 + A6 → A8 ─────────┤
所有 A1–A8 → A9 → A10 → LLM 计划 B1…B9 → 监控计划 C1…C2
```

### Gate 0：A1 是唯一写入主线

- A1 的迁移、用途控制、revision 归属、配置来源和 CAS 测试必须 GREEN 后，才允许合并任何 A2/A4 及之后的业务代码。A1 未收口期间可并行做只读影响面盘点、测试样本设计、Docker/宿主目标兼容性审计，但不得产出会依赖未冻结 ORM 或 DTO 的可合并实现。
- A1 的工作者是唯一可修改 `model_binding.py`、`model_provider_revision.py`、`model_hub.py`、`model_bindings.py`、`runtime_model.py`、`api/settings.py` 与 0025 的写入者；发现缺口先回到 A1 修复，不让后续 Task 带着临时兼容层绕过它。

### Wave 1：两条独立关键路径

| 轨道 | 顺序 | 可并行的范围 | 汇合条件 |
| --- | --- | --- | --- |
| 一致性/向量轨道 | A2 → A3 | 引用、清理、检索租约、跨版本发布和重建 outbox | A3 自己依赖 A2；不得在 A2 未完成时实现 A3 的临时引用协议 |
| 安全/诊断轨道 | A4 → A5 → A6 → A7 | 出站目标验证、诊断预算、调用审计、模型发现及其前端 | A5 依赖 A4，A6 依赖 A4–A5，A7 依赖 A4–A6；该轨道内部串行 |

- A8 的逻辑前置为 A2 与 A4–A6；它可在这些契约稳定后准备，但只有在与 A3/A7 对 `api/settings.py`、`model_hub.py`、`config.py` 的改动完成整合后才可合并。
- A9 只在 A1–A8 均已完成且在同一集成基线验证后开始；A10 只在 A9 通过后开始。二者是集成/运维闸门，不拆分为“局部通过”。

### 并行写入与验证规则

- 每条写入轨道必须使用独立 worktree、独立分支和明确文件所有权；不让两个 Agent 在同一目录写文件。`model_binding.py`、`model_bindings.py`、`model_hub.py`、`config.py`、`api/settings.py`、`models/__init__.py` 及迁移序列为高冲突文件，只由指定集成人在每波结束时合并、rebase 并解决冲突。
- 默认 fixture 使用同一个 `questionbank_test`，因此不得并行运行会重建 schema、迁移或持有真实事务竞争的 PostgreSQL 测试。只有测试基座新增并验证了白名单的每轨专用测试库后，才允许物理并行；否则并行编写、串行跑 DB 测试。Redis 仍使用受限 DB 14、随机前缀和 owner token，禁止 `FLUSHDB`。
- 每条轨道完成的提交必须先通过其 Focused verification，再由集成人在合并基线重复相关测试、`ruff` 和 Alembic 检查。冲突不能以跳过迁移、删除对方测试或降低 fail-closed 语义解决。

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
- 下列“执行级契约”是对应 Task 的必做部分，不是新增阶段。测试节点名称为该批须创建的精确名称；先 RED 再 GREEN，不能以测试文件存在或 collect 成功代替行为证据。
- DB 服务函数只接收调用方提供的 Session 并 flush；HTTP 编排层拥有短事务的 begin/commit/rollback。禁止在 `AsyncSession.run_sync` 内执行网络 I/O，禁止把仍挂有懒加载关系的 ORM 对象传出事务作为快照。

---

### Task A1: 用途控制与显式配置来源

**Spec:** 第四版 §3.1、§3.2、§7.1–§7.3。

**Outcome:** 存量配置可迁移为明确的 managed/legacy/disabled，用途切换有单调 generation，旧 CLI 和路由保留行为。

**Files:**
- Create: `backend/app/models/model_purpose_control.py`, `backend/app/models/model_purpose_operation.py`, `backend/app/schemas/model_hub.py`, `backend/app/services/settings/purpose_controls.py`, `backend/alembic/versions/0025_model_purpose_controls.py`, `backend/tests/model_hub_support.py`, `backend/tests/test_model_purpose_controls.py`, `backend/tests/test_model_control_migration.py`。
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

#### A1 执行级契约：数据、回填证据与 CAS

**0025 迁移形状：**

| 对象 | 必需字段和约束 |
| --- | --- |
| model_purpose_controls | purpose VARCHAR(64) PK；mode VARCHAR(16) CHECK legacy/managed/disabled；generation BIGINT NOT NULL CHECK >=0；active_binding_id UUID NULL FK RESTRICT；updated_by UUID NULL（迁移系统写入）、updated_at timestamptz；managed 必须有指针，legacy 必须无指针 |
| model_bindings 扩展 | provider_revision_id UUID，先回填后 NOT NULL/FK RESTRICT；migration_evidence JSONB 仅记录证据种类/源对象 ID；保留 purpose+config_version 及 active 条件唯一索引 |
| model_provider_revisions 扩展 | revoked_at timestamptz NULL；原 provider_id 删除行为改 RESTRICT；创建 `(id, provider_id)` 唯一键，绑定以 `(provider_revision_id, provider_id)` 复合 FK 保证修订归属 |
| model_purpose_operations | id UUID PK；purpose FK、actor_id UUID、operation VARCHAR、idempotency_key VARCHAR(128)、request_hash CHAR(64)、result JSONB、created_at；UNIQUE(purpose, actor_id, operation, idempotency_key)，返回体只含脱敏结果 |

- 事务末校验控制指针与 binding.status 一致：`active_binding_id` 非空必须指向同用途且 status=active；该用途有 active 时控制指针必须指向它。使用两表上的 DEFERRABLE INITIALLY DEFERRED constraint trigger，允许事务内先 retired 再 active；关闭/异常回滚不得留下双事实源。disabled 可保留原 active 指针但准入拒绝。
- 初始化：有且仅有一个可用 active → managed/generation=1；active 或其 provider 已显式禁用 → disabled/generation=1 且保留指针；从未有绑定 → legacy/generation=0。存在历史绑定但无 active、多个 active 或 quarantined active → `MIGRATION_CONTROL_AMBIGUOUS`，不推断 legacy；由运维在迁移前处理，不自动解隔离。

**历史证据解析必须是有限规则，不是“选最近 revision”：**

1. 只使用持久化内容。当前 `_audit_evidence` 不含 provider_revision_id，`BindingTestSnapshot.provider_version` 只在内存里；不能把它们说成迁移证据。
2. 任务快照的 provider_revision_id/version、binding_id/config_version/model/embedding_version 全匹配且 FK 可解析时，它证明**该任务**使用的修订。任务迁移原样保留，不用新 binding 默认修订覆盖；多个任务可合法引用同一 binding 的不同 revision。
3. 绑定默认 revision 可自动回填的证据：已存在且可验证的显式 binding→revision 记录；或该 provider 从绑定创建前至迁移期间仅存在一个可证明完整的 revision 历史，当前 provider.version 及字段与之匹配。revision 是 0019 为旧 provider 补造且创建晚于 binding 时，不满足“历史完整”。禁止靠时间最近、掩码、相同模型名或随意解密比较猜测。
4. 任务快照不能单独证明绑定当前/历史默认值。绑定无确定证据、历史记录断档或已确认记录相互矛盾 → `MIGRATION_REVISION_UNPROVEN`，输出 binding/provider/证据记录 ID，整次 0025 回滚。不得删除 retired 记录、伪造 revision 或自动重新测试来让迁移通过。
5. 这类中止是明确的实施前置条件：运维需提供可审计的历史修复依据，或另行批准历史隔离迁移方案后再执行；本计划不授权 Agent 临场改变语义。A9 预检复用相同规则，提前列出阻断对象，不在正式切流才发现。

**迁移次序：** 停止设置/任务引用写入并排空相关短事务 → 只读预扫描上述证据 → 同一迁移事务创建/回填 → 校验孤儿和指针 → 设置 NOT NULL/FK/trigger → 提交 → 兼容新代码读取。失败时 migration head 保持 0024，不部分改写控制行。新 Schema 已有 managed/disabled/操作记录后，downgrade 明确拒绝有数据的破坏性回退。

**激活事务：** 先以 actor/purpose/operation/key 读取已提交幂等结果；命中且 request_hash 相同直接返回，即使 generation 后来已变化；同 key 不同 hash 返回 409 `IDEMPOTENCY_CONFLICT`。未命中则锁 purpose control，检查 expected_generation+expected_active_binding_id，锁相关 binding，再验证 ready、禁用/撤销、测试 hash；retire/activate、generation+1、操作结果和审计同事务提交。相同 key 并发在锁内二次读幂等记录，不触发两次启用。

**精确测试表（未来新增）：**

| 节点 | 固定输入 / 事务次序 | 必需断言 |
| --- | --- | --- |
| test_revision_backfill_rejects_unproven_history | 0019 补造 revision 晚于 binding，旧测试审计不含 revision | 迁移报 UNPROVEN；head/原行保持 0024 |
| test_job_revision_is_not_binding_default_evidence | 同 binding 的两个任务冻结 r1/r2，无法证明默认 | 任务快照不改；默认回填中止，不随机选 r1/r2 |
| test_control_backfill_preserves_disabled | 原 active 存在但 provider disabled | mode=disabled，调用抛禁用，无 env/HTTP |
| test_cas_aba_and_idempotent_replay | g=7→8→9 回滚到旧 binding，再提交 g=7；同时重放 g=7 成功操作的同 key | 旧新请求409；已成功同 key重放原响应，generation仍9 |
| test_deferred_pointer_consistency | 同事务先 retired/active 后更新指针；另一事务只更新指针到错误用途 | 前者提交成功；后者提交失败且整体回滚 |

命令：`(cd backend && .venv/bin/python -m pytest tests/test_model_control_migration.py tests/test_model_purpose_controls.py -q)`；fixture 只对专用测试库执行 upgrade/downgrade，不要求或调用真实供应商。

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

**Interfaces:** Consumes A1 锁协议；produces `acquire_reference(db, binding_id, provider_revision_id, owner_type, owner_id, execution_token, expires_at)`、`check_reference(db, reference_id, execution_token)`、`release_reference(db, reference_id, execution_token, reason)`、`begin_cleanup(db, binding_id, actor)`；返回ReferenceHandle，不返回密钥。`vector_storage_state` 独立于 binding.status。

**Acceptance behavior:**
- queued/running/failed 回填引用；任务创建、恢复和 cleanup 使用同一用途锁。cleaning/cleaned 拒绝新引用及迟到写回。
- 查询先租约再生成向量，截止前完成查询，否则放弃结果；旧空间 retired 不等于无引用。
- 7 天保留及回滚保护期内不删除；分批删除崩溃后继续，不级联删配置；已清理返回不可自动重试 `SNAPSHOT_EXPIRED`。

**Implementation notes:** 任务持久引用不按时间失效；取消需先撤销 execution_token 再释放。检索临时引用默认 60 秒，不跨 HTTP 持事务。重跑创建新任务并记录来源，禁止改写原快照。

#### A2 执行级契约：引用状态与清理竞态

- `model_binding_references` 字段：id UUID、binding_id FK RESTRICT、provider_revision_id FK RESTRICT（保护任务自身历史修订）、owner_type、owner_id UUID、execution_token UUID、expires_at timestamptz NULL、released_at timestamptz NULL、release_reason；UNIQUE(binding_id, owner_type, owner_id)。owner_type 限 import_job/import_batch/rebuild/search，任务引用无 TTL，search 必须有 expires_at；pending/failed 不能仅因 Worker 不在线释放。
- `model_bindings` 增加 vector_storage_state（available/cleaning/cleaned）、retired_at、rollback_protected_until、cleanup_started_at、cleaned_at。retired_at 在替代事务设置，不能用 updated_at 计算7天；非向量绑定不接受清理调用。
- `ReferenceHandle(id, binding_id, provider_revision_id, execution_token, expires_at)` 是返回值。`check_reference` 在调用前、写回前均检查未释放、token匹配、未过期及空间 available；readonly search 的有效 lease 仅保证本次结果，不延长历史回滚资格。

| 事件 | 同一短事务内操作 | 可观察结果 |
| --- | --- | --- |
| 新任务/批次 | purpose→binding→owner 行，验证 available，插入 owner+引用并冻结无密钥快照 | 任务可见时引用也已可见；提交失败均不存在 |
| 临时失败 | 保留引用；只失效本次 stage execution token | retry可用原快照，清理仍被阻断 |
| 取消/结束重试资格 | 按同锁序锁 owner，写终止状态并更换 token，再 released_at | 旧Worker写回409；取消后如允许重跑只创建新任务 |
| retry | purpose→binding→owner，空间必须 available；刷新执行token，不改快照 | failed→queued与token更新原子，cleaning则SNAPSHOT_EXPIRED |
| 正常终态 | 候选及后续阶段不再需要该配置后释放；LLM批次需确认发现已终止且子引用独立 | 不提前释放仍被下游使用的Embedding引用 |
| 清理准入 | purpose→binding锁内确认retired、7天、rollback窗口、无未释放持久引用/有效search租约，置cleaning后commit | 后续acquire/retry拒绝，不能在删除间隙重新引用 |
| 删除分批 | namespace精确匹配，每批最多1000行，写入方必须检查token/storage_state；最后同锁序复核零行置cleaned | 崩溃停cleaning可恢复；配置/tombstone不删除 |

- 引用 owner_type 为多态，外键只保护 binding/revision；owner 存在、同用途和释放权限必须由服务事务验证，不能宣称多态 owner_id 已有数据库外键。
- search 总 deadline 默认45秒，小于60秒lease；不得在调用未结束时自动续租至无限。过期结果直接丢弃并返回可重试冲突，使用新版本重跑是新请求，不混合两个请求结果。
- 数据清理同时明确删除正式题/候选在该命名空间的向量；若历史候选仍需原向量，其结果引用不得提前释放。禁止只清理 question_id 非空行然后谎称整个空间已清空。

**并发测试编排：** 用两条独立 PG 连接和 Event/barrier，等待 `pg_blocking_pids` 证明锁等待，不用固定 sleep 判断竞争成功；每个等待最多5秒，超时报测试失败。

| tests/test_binding_references.py 节点 | T1 / T2 顺序 | 断言 |
| --- | --- | --- |
| test_acquire_wins_cleanup_race | T1持purpose锁登记引用未提交；T2尝试cleanup；T1提交 | T2锁等待后返回RESOURCE_IN_USE，数据未删 |
| test_cleanup_wins_retry_race | T1置cleaning未提交；T2恢复failed；T1提交 | T2拒绝恢复，无新token/引用 |
| test_late_worker_write_after_cancel | Worker领取token1；取消事务写token2并释放；Worker提交token1结果 | 写回失败，向量/候选无新增 |
| test_expired_search_result_is_discarded | 冻结时钟越过lease，cleanup完成，再返回旧HTTP结果 | 不执行旧namespace查询/不返回旧分数 |
| test_cleanup_resumes_after_partial_delete | 1500行，首批1000提交后注入崩溃 | 重跑删余500并置cleaned，重复调用deleted=0 |

命令：`(cd backend && .venv/bin/python -m pytest tests/test_binding_references.py -q)`；所有竞争用例真实执行事务，不mock FOR UPDATE。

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

**Interfaces:** `prepare_publication(candidate_snapshot, selection, policy_snapshot, corpus_revision, vectorizer) -> PublicationSnapshot` 在锁外准备；返回 candidate_id/version/hash、binding_id、generation、policy_version、corpus_revision、vector、evidence。`commit_publication(db, snapshot, actor)` 在锁内校验并调用已有底层发布。corpus_revision 位于 question_embedding 控制行；outbox 按 rebuild_id/event_type 唯一，投递仅在提交之后。

**Acceptance behavior:**
- v1 导入、v2 切换、v2 新题、v1 任务恢复顺序下，不遗漏当前重复且自动发布写入 v2；策略/候选/题库变化使旧审核结果失效。
- 两发布事务串行化后第二个看到第一个；人工 embedding_pending 保留但不能冒充自动去重成功。来源关系与历史引用不丢失。
- SHARE 锁持有到提交，HTTP 不在锁内；锁超时/取消/旧 generation 保持原 active；重复 outbox 不重复重建。

**Implementation notes:** 控制→策略→job→binding→表→题目锁顺序统一；不得在已有候选锁内反向调用 prepare/commit。0027 承载 corpus_revision 和 outbox；以已有 reconcile task 驱动 outbox，不另建消息平台。3 次有限发布重做和规格事务 deadline 均需注入时钟验证。

#### A3 执行级契约：准备/提交/重试边界

1. **P0 读取事务**：读取候选不可变值、candidate.version/content_hash、当前selection、policy和corpus_revision；取得A2必要引用并提交，返回纯值对象。此时不持candidate/job行锁等待HTTP。
2. **P1 锁外准备**：只在同空间且hash匹配时复用候选向量，否则调用指定revision生成新向量。需要外部证据时绑定其输入hash及corpus_revision；返回PublicationSnapshot，不写正式题。
3. **P2 提交事务**：READ COMMITTED；purpose→policy→job→binding→candidate/相关题目锁。再次核对候选version/hash、generation、准入、policy及依赖的corpus_revision；不相等则整体回滚 `PUBLICATION_SNAPSHOT_STALE`。人工pending入口明确分支，不向自动分支提供缺向量快照。
4. **P3 锁内业务复核**：先处理强制人工审核，再按当前namespace和有效content_hash重新查询相似题。复用现有matcher召回/阈值契约，不在本批重设召回算法或索引；但无有效向量、空间覆盖不完整、过时hash等错误不得映射为“无重复”。语义分数仅供规则已有契约使用，不绕过硬门禁。
5. **P4 原子写入**：正式题/当前向量/来源关系/候选状态/publication_snapshot审计同事务。正式题新增、正文修改、删除令corpus_revision+1；只追加来源关系不递增正文revision。已有候选已成功处理且输入相同则返回既有结果，不能重复建题。
6. **P5 冲突恢复**：编排层最多3次重新执行P0–P2；不在同一旧Session缓存内重试。第三次仍冲突返回409，候选保留；无外部新调用预算时停止，不借发布重试绕过供应商attempt上限。

- 当前 `route.py` 在job锁内循环所有候选并先分重复分支；改为“锁外准备、每候选短提交、整任务结果最后确认”的编排。跨候选失败保留已提交幂等证据，任务重试只继续未提交项；重处理的待替换 PaperQuestion 关系仍到全任务成功才发布，不能暴露半套新试卷关系。
- 题目编辑/删除、规则发布、人工通过、重复关联、后台向量写回必须列入同一锁协议。`question_embedding`用途锁也覆盖corpus_revision的所有写入口，避免修改路径绕过；测试断言所有已知路由而不只测新函数。
- 0027 outbox：id、rebuild_id FK、event_type、payload（仅ID）、state=pending/claimed/sent、claim_token、lease_until、attempt_count、next_attempt_at、sent_at；UNIQUE(rebuild_id,event_type)。锁内claim后提交，再发Celery消息，token匹配才标sent；发出后崩溃允许重复投递，消费者按rebuild_id和任务所有权幂等。

| 精确测试节点 | 交错输入 | 断言 |
| --- | --- | --- |
| test_publish_reprepares_after_embedding_switch | P0读v1；切换v2并新增重复题Q；旧P2 | 409且零写入；重做后只查v2并识别Q |
| test_publish_rejects_changed_candidate_or_policy | P1结束后改candidate.version或policy.version | stale，题目/关系/publication审计未写 |
| test_two_publishers_see_committed_predecessor | T1/T2为同义两候选；T1持purpose锁；T2等待；T1提交 | T2新语句看到T1，不能两条都判无重复 |
| test_llm_gate_precedes_duplicate_route | LLM候选硬门禁，相似度0.999 | review_required，无自动关联PaperQuestion |
| test_publication_side_effects_rollback_together | 插入题目后、写关系前抛异常 | 无正式题/向量/关系/成功审计，候选可重试 |
| test_rebuild_lock_timeout_preserves_active | 写事务阻塞SHARE锁，触发lock_timeout | 新binding不active，旧active不变，无锁内HTTP |
| test_outbox_redelivery_after_send_crash | Celery接收后、标sent前崩溃，再投递 | 可重复消息，最终只有一次有效重建/切换 |

前五节点位于 `backend/tests/test_model_hub_publication.py`；锁测试位于 `backend/tests/test_embedding_rebuild.py`；outbox节点位于 `backend/tests/test_rebuild_outbox.py`。命令：`(cd backend && .venv/bin/python -m pytest tests/test_model_hub_publication.py tests/test_embedding_rebuild.py tests/test_rebuild_outbox.py -q)`。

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

**Interfaces:** `DiagnosticPermit`（owner token/deadline）；`reserve_attempt(db, attempt_id, logical_call_id, actor_id, owner_token, request_hash, units)` 返回 `BudgetReservation(attempt_id, state, reserved_units, budget_date)`；`mark_attempt_dispatching(db, attempt_id, owner_token)` 返回本次是否取得发送权；`settle_attempt(db, attempt_id, usage_units, receipt_hash)`（usage_units为空表示unknown）；`release_reserved_attempt(db, attempt_id, owner_token, reason)` 只取消未发送预留。以 PostgreSQL 账本为权威，Redis 只管频率/许可。调用入口包裹 permit，出站前 commit reservation，返回后结算。

**Acceptance behavior:** 3 个全部署许可、用户/IP 各 20/min；UTC 每日默认 100k/500k；重试每次独立预留但不重复结算。数据库/Redis 不可用不放行；进程退出后租约有限释放，不 FLUSHDB，不在事务内 HTTP。

**Implementation notes:** `MODEL_HUB_TEST_REDIS_URL` 专用 DB 14；预算锁顺序全局→用户。模型无可靠输入上限/输出约束时不开放诊断；缓存命中不占上游许可。限流头只解析可信代理链。

#### A5 执行级契约：额度账本与崩溃窗口

**表形状与计量口径：**

- `diagnostic_budget_counters`：UTC budget_date、subject_type=global/actor、subject_id（global使用固定全局标识）、reserved_units BIGINT、charged_units BIGINT、limit_units BIGINT；复合主键为日期+主体，所有单位非负。准入使用 `reserved_units + charged_units + requested <= limit_units`，不把“余额”同时维护成另一事实源。
- `diagnostic_budget_attempts`：attempt_id UUID PK、logical_call_id UUID、actor_id、budget_date、request_hash、reserved_units、charged_units NULL、state、owner_token、created_at/dispatch_started_at/settled_at。`request_hash`只基于请求契约标识和预算值，不在日志保存正文；任务恢复使用已有attempt ID查询，不能重放网络。
- state 限 `reserved/dispatching/settled/unknown/released`。额度与attempt更新同事务；结算receipt摘要用于判定重复结算，同attempt不同用量receipt报冲突，不二次记账。用量超过预留时照实记超额并报警、阻止后续调用，不裁剪数字掩盖供应商超限。
- UTC 日期在每次attempt预留时从数据库取值；23:59预留、00:01返回仍结算原日；跨日的下一次重试创建新attempt计新日。限额更新不追溯更改已冻结attempt预留。

| 转换 | 触发条件 | 额度变更 / 是否允许发网 |
| --- | --- | --- |
| 无记录→reserved | 全局→actor锁内额度足够，插入attempt | reserved += R；尚不发网 |
| reserved→dispatching | owner/token及准入有效，提交dispatch_started_at | 额度不变；只有这个CAS成功的执行者可发一次 |
| reserved→released | 明确尚未dispatching且取消/验证失败，原owner令牌作废 | reserved -= R；以后不得发送 |
| dispatching→settled | 完整上游结果带可信用量U（成功/错误均可） | reserved -= R，charged += U；返回结果不代表题目已入库 |
| dispatching→unknown | 超时、取消后无法确认或进程崩溃恢复 | reserved -= R，charged += R；不自动退款/重发 |
| settled/unknown/released→同状态 | 相同receipt或恢复查询 | 幂等零变更；unknown迟到响应不退款，留脱敏补充证据 |

- 领取Redis许可和频次令牌 → 主库准入 → 预留事务 → dispatching事务 → HTTP → 结算事务 → 释放许可；所有数据库事务均已结束才发HTTP。许可获取失败不预留，不等待排队。
- Redis许可默认lease为调用deadline+5秒，刷新间隔不超过lease的1/3；释放用owner token比较，不能删除其他调用复用的许可。许可丢失立即停止新尝试；已发出的上游不保证被取消。
- `reserved`崩溃恢复仅在失效owner、未dispatching且恢复器成功CAS为released后退款，迟到owner之后的dispatch CAS失败。`dispatching`即使崩溃发生于实际socket发送前，也保守算unknown；数据库与外部API之间无法承诺exactly-once，不能为退款优化打开双发窗口。
- §4.4 中“崩溃后未知尝试不自动释放”指dispatching/无法证明未发送的情况；有CAS证明从未dispatch的reserved可取消。预算日志只有attempt ID/状态/单位，不记录secret、正文或整个响应对象。

**固定测试样本：** 测试额度缩为global=100、actor=80；R=30，返回U=12应得reserved=0/charged=12/actor余量68。两个不同attempt并发各预留60只有一个成功；同attempt并发预留30两次只占30；R=30超时unknown后余量50；下一次重试新ID再占30，不能沿旧ID发网。

精确节点均在 `backend/tests/test_diagnostic_limits.py`：`test_concurrent_reservations_are_atomic`、`test_same_attempt_cannot_dispatch_twice`、`test_cancel_reserved_fences_late_sender`、`test_unknown_attempt_is_charged_once`、`test_settlement_uses_reservation_utc_date`、`test_conflicting_receipt_is_rejected`、`test_redis_owner_cannot_release_other_permit`、`test_dependency_outage_denies_diagnostic_call`。命令：`(cd backend && MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 .venv/bin/python -m pytest tests/test_diagnostic_limits.py -q)`；断言同时覆盖HTTP mock调用次数与真实PG计数，不能只测HTTP状态。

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
