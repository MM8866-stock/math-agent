# 模型服务中心集成记录

## 范围与隔离

用户已授权修复 A1/A2、接管 A3，并继续 A4-A10。集成分支为
`codex/model-service-hub-integration`，起点为 `a007cd1`。
原 A3/A4 worktree 的在制内容保留，不以未提交修改认定完成。

仅使用隔离 PostgreSQL `127.0.0.1:65260`，fixture 白名单为
`questionbank_test` 与 `questionbank_model_hub_migration_test`，串行运行。
没有迁移开发或生产数据库、调用收费模型、推送或部署。

## A1/A2 首批评审修复

- 用途 disabled 阻止新导入冻结和旧快照出站；每次 embedding 重试前重新检查主库。
- 新导入固定 binding 指定的 revision，不追随可变 provider.version。
- 已撤销 revision 不再解析为可用凭据；测试 binding 使用固定 revision。
- HTTP 激活接受完整 CAS 字段，stale 返回 409；幂等结果与激活状态同事务持久化。
- 引用检查刷新数据库状态，拒绝其他事务已经释放但 Session 中仍缓存的引用。
- 保留旧 URL 和旧 version 激活兼容入口；修正原测试中缺失控制行/双指针不一致的建模。

RED：五项缺陷在原集成基线上均复现失败。
GREEN（2026-09-10）：以下命令 258 passed，无跳过；ruff 与 diff check 通过。

```sh
.venv/bin/python -m pytest tests/test_model_hub_gate_contracts.py tests/test_model_control_migration.py tests/test_model_purpose_controls.py tests/test_runtime_model_config.py tests/test_import_embedding_snapshot.py tests/test_embedding_repository.py tests/test_embedding_rebuild.py tests/test_settings_api.py tests/test_embedding_client.py -q --tb=short
.venv/bin/ruff check app/ tests/test_model_hub_gate_contracts.py
git diff --check
```

以上为修复批次证据，不是 A1-A10 联合验收。后续仍需核查 A1 DTO/测试证据、
A2 引用所有权和分批清理，以及 A3 实际发布入口、outbox 与后续底座任务。

## A1 DTO 与测试证据补齐

首批修复提交：`cc313bb`。
用途列表新增权威 `mode/generation`，绑定暴露固定 `provider_revision_id`。
成功探针记录包含固定 revision 与无秘密配置摘要；激活和重建创建均验证摘要。
缺少证据或测试后配置发生变化返回 409，不能凭 ready 状态直接放行。

RED：新增 3 项用例分别复现 DTO 缺失与两类无效证据启用。
GREEN：以下命令 203 passed；ruff 通过。

```sh
.venv/bin/python -m pytest tests/test_model_hub_gate_contracts.py tests/test_model_purpose_controls.py tests/test_settings_api.py tests/test_embedding_rebuild.py tests/test_runtime_model_config.py -q --tb=short
.venv/bin/ruff check app/ tests/model_hub_support.py tests/test_model_hub_gate_contracts.py
```

## A2 引用与清理修复

A1 DTO/证据提交：`5e3ec4e`。
导入 worker 冻结引用令牌，在每次实际出站、写回及失败状态写入时核验；
旧执行者不能读取新令牌后冒充当前执行者。取消、重试、dispatcher 与 embedding
阶段先锁用途和绑定再锁任务。持久 owner 必须存在，且绑定和 revision 与其快照匹配；
释放操作刷新并锁定引用，已释放的历史引用不允许复活。

清理数据库函数每批最多删除 1000 行，编排层逐批提交；真实 1500 行崩溃用例
确认首批提交后保持 cleaning/剩余 500，恢复只删剩余行，重复执行返回 0。
相似题入口使用控制行准入，60 秒引用租约、45 秒总 deadline，过期结果不返回。

RED：5 项引用/清理缺陷、2 项检索入口缺陷、2 项旧 worker 继续发送/覆盖状态缺陷已分别复现。
GREEN：2026-09-10 以下串行集成命令 133 passed，无 skip；ruff/diff check 通过。

```sh
.venv/bin/python -m pytest tests/test_binding_reference_fencing.py tests/test_binding_references.py tests/test_reference_entrypoints.py tests/test_model_hub_gate_contracts.py tests/test_import_embedding_snapshot.py tests/test_embedding_repository.py tests/test_embedding_rebuild.py tests/test_question_embedding_refresh.py tests/test_import_control_api.py tests/test_import_job_pipeline.py tests/test_question_api.py -q --tb=short
.venv/bin/ruff check app/ tests/test_binding_reference_fencing.py tests/test_reference_entrypoints.py
```

后续整合重点仍是 A3：后台刷新当前仍持题目锁调用 embed、正式发布尚未消费新协议，
以及编辑/删除/重处理的全入口锁顺序；不以本批通过认定这些路径已完成。

## A3 跨版本发布与可靠重建切换

提交：`8c216a3 feat: 保证跨版本发布与重建切换一致性`。

- 发布拆为锁外 P0/P1 与短 P2 事务：候选、用途 generation、策略版本、题库
  revision 与当前命名空间均在提交前复核。切换后恢复的旧导入会重做准备，只写
  当前向量空间；缺向量或过时哈希不会被解释成“无重复”。
- 正式题新增、正文编辑和删除在用途锁下原子递增 `corpus_revision`；人工通过可
  明确保留 `embedding_pending`，LLM 硬门禁仍优先于自动去重。
- 后台刷新和重建客户端均把凭据解析/数据库锁限制在短会话内，HTTP 不再持有用途、
  binding、provider 或题目锁。重建固定 binding 的 provider revision，不跟随
  可变 provider 版本。
- 0027 增加 outbox 与历史可恢复 rebuild 回填。协调器只通过 outbox 分发，遵守
  claim lease；已投递但非终态的任务可有界重投，retry 会原子重置其事件。
- 复核补充了 P2 可注入事务 deadline 与 P5 三次 stale-snapshot 重做上限：超时零写入
  回滚，连续冲突不会超过三次，也不会泄漏 P0 的临时 binding 引用。

GREEN（2026-09-10）：以下隔离数据库命令 94 passed；`ruff check app/` 与
`git diff --cached --check` 通过。Alembic 升级和 0026→0027 的历史 outbox 回填
均由真实 fixture 覆盖。

```sh
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_model_hub_publication.py tests/test_rebuild_outbox.py \
  tests/test_route_embedding_namespace.py tests/test_review_api.py \
  tests/test_embedding_rebuild.py tests/test_question_embedding_refresh.py \
  tests/test_model_control_migration.py -q --tb=short
```

后续闸门为 A4：统一服务端安全出站和部署目标登记；A5–A10 仍未开始，不能以
A3 通过代替底座联合验收。

## A4 安全出站与部署目标登记

提交：`578d121 feat: 统一模型服务安全出站与部署目标`。

- 新增统一 ProviderGateway，服务商探针与 Embedding 客户端都走同一条操作白名单、
  DNS 校验和 IP 固定传输链路；公网仅 HTTPS/443，部署内网仅能使用显式
  `target://target_id`。
- 每次调用重新解析并验证全部 A/AAAA 地址，禁止代理和重定向，保留原 hostname
  的 Host/SNI 与证书校验；响应按解压后字节限制为 1 MiB，连接生命周期不超过
  60 秒。白名单删除、地址范围收紧或 target 配置变化都会阻止下一次调用。
- 设置写入 API 不接受内网 URL/IP/端口覆盖；仅部署声明为 `auth_mode=none` 的
  target 可没有密钥。预设 API/CLI 只输出 target ID 和展示信息，不返回内网地址或
  凭据；相同 hostname 不能被多个 target 重用。
- A3 的用途准入、固定 revision、引用租约与锁外 HTTP 编排保持不变；A4 后又回归
  了发布、重建、outbox 和题目刷新路径。

GREEN（2026-09-10）：以下 A4 聚焦命令 250 passed；静态检查及差异完整性检查通过。

```sh
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_provider_targets.py tests/test_provider_gateway.py \
  tests/test_embedding_client.py tests/test_settings_api.py -q --tb=short
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  ruff check app/ tests/test_provider_targets.py tests/test_provider_gateway.py \
  tests/test_embedding_client.py tests/test_embedding_repository.py tests/test_settings_api.py
git diff --check
```

当前合并基线复验（2026-09-10）：在上述四个 A4 聚焦文件之外加入
`tests/test_embedding_repository.py`，隔离 PostgreSQL 共 276 passed；`ruff check app/`
与差异完整性检查通过。审查确认 A6 的调用遥测接线未改变 A4 的 DNS 重解析、IP 固定、
SNI、操作路径或凭据隔离契约。

集成回归：A3 原聚焦命令 92 passed；`test_security.py`、运行时配置及 A1/A2
gate 回归共 57 passed。

安全核对（密钥处理、部署清单与出站网络路径）：无未解决发现。配置和错误路径不输出
明文凭据；白名单配置只由部署读取，客户端不能以 URL、IP、端口、绝对路径、重定向或
缓存的旧 target 绕过准入。未修改 MinerU、ZJW 的既有下载策略。

后续闸门为 A5：分布式诊断许可与持久用量预算；A5–A10 仍未开始，不能以 A4 通过
代替底座联合验收。

## A5 诊断并发与持久预算

提交：`02a8207 feat: 限制模型诊断并发与持久用量预算`；补充修复：
`bbfca27 fix: 安全回收过期诊断预留`。

- 0028 新增以 PostgreSQL 为权威的 UTC 日预算计数器和 attempt 账本；所有准入按
  全局→用户顺序锁定，预留、dispatch CAS、结算和可证明未发送的释放均与计数器在
  同一事务内完成。超时、取消和崩溃窗口后的 `dispatching` 尝试按 unknown 全额记账，
  迟到的不同 receipt 不会退款或二次结算；供应商报告超预留用量照实入账并阻止后续准入。
- Redis 只承担独立 namespace 的 owner-token 许可与用户/IP 每分钟限制：默认全局
  并发 3、用户/IP 各 20/min，租约为调用 deadline 加 5 秒，调用中至多以 lease 三分之一
  的间隔刷新。测试只允许 loopback Redis DB 14 和随机 `:test:` 前缀，未使用 `FLUSHDB`。
- 服务商连通性测试、替换密钥试连和 embedding binding 测试均经“Redis 许可 → PG 预留
  提交 → dispatch 提交 → HTTP → 结算 → owner release”编排；绑定受限模式禁止网关内部
  重试，防止一笔预算产生多次出站。既有设置 API 测试显式注入无网络 limiter，真实 A5
  用例独立使用 PG/Redis，避免把非预算回归变为隐式 Redis 依赖。
- 0030 为新预留持久化 `permit_lease_until`。后续诊断在有限扫描内只回收租约已过期且
  仍是 `reserved` 的记录，并在同一全局→用户→attempt 锁序中把它围栏为 `released`；
  迟到 owner 不能再取得 dispatch 权。修复前历史记录的该字段为 NULL，无法证明未发送，
  因而继续 fail-closed；`dispatching` 与 `unknown` 也绝不自动退款。

GREEN（2026-09-10，当前合并基线）：A5 聚焦命令 17 passed；A4/A5/A6 受影响回归
（含用途控制基线修复）共 303 passed。静态检查和差异完整性检查通过。

```sh
MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 \
  .venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_diagnostic_limits.py -q --tb=short

MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 \
  .venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_diagnostic_limits.py tests/test_provider_targets.py \
  tests/test_provider_gateway.py tests/test_embedding_client.py \
  tests/test_embedding_repository.py tests/test_settings_api.py \
  tests/test_model_call_telemetry.py -q --tb=short

.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  ruff check app/ tests/test_diagnostic_limits.py tests/test_settings_api.py
git diff --check
```

安全核对（预算 SQL、Redis 租约、可信代理与日志）：无未解决发现。SQL 仅使用固定语句或
绑定参数；账本和日志不保存正文、URL 或凭据，超额告警只包含 attempt ID 与单位数；
`X-Forwarded-For` 仅在直连 peer 位于部署声明 CIDR 时解析，其他来源共用受限桶。

后续闸门为 A6：调用元数据与隐私审计底座；A6–A10 仍未开始，不能以 A5 通过代替
联合验收。

## A6 调用元数据与隐私审计底座

提交：`e33d8d9 feat: 采集模型调用元数据并保护隐私审计`。

- 0029 新增 `model_call_attempts`：以 `attempt_id` 为主键，保存逻辑调用 ID、用途、
  binding/revision、模型、操作、状态、耗时、总 token 用量和估算标志等脱敏元数据；
  不含正文、请求体、响应、`usage_json`，也没有旧 `file_id`/任务外键。
- 网关通过纯内存的 `CallTelemetryContext` 收集单次实际尝试，区分网关拒绝、上游
  HTTP、超时、网络、TLS 和无效响应；只提取标准 `usage.total_tokens`，并在所有 HTTP
  尝试结束后由服务商/绑定诊断入口持久化。因此网关不会在持有数据库事务时执行网络 I/O。
- 配置审计继续由调用方事务写入，调用元数据写入失败返回可解释的 503 并阻止对应配置
  更新提交。迁移在 `audit_events` 与 `model_call_attempts` 上建立 append-only trigger：
  应用身份即使具有 UPDATE/DELETE 权限也会被拒绝，只有部署受控的
  `math_agent_audit_maintenance` 身份可执行保留期维护；迁移不创建角色、不改变当前
  操作者权限。30 天原始尝试清理和 365 天聚合/审计维护留待 C1 在受控身份下执行。
- API 与 Celery worker 同时将 httpx/httpcore/OpenAI SDK 日志提高到 Warning，避免 SDK
  调试日志记录 URL、请求正文或响应摘要。

GREEN（2026-09-10）：A6 focused、A4/A5 网关、设置 API、导入快照和迁移回归在
`0030_diagnostic_reserved_lease` 当前迁移 head 上共 373 passed。静态检查、Alembic
head 和 `git diff --check` 亦通过；此前以 0029 为 head 的 370 项历史结果只保留追溯价值。

```sh
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_model_call_telemetry.py tests/test_audit_service.py \
  tests/test_diagnostic_limits.py tests/test_provider_targets.py \
  tests/test_provider_gateway.py tests/test_embedding_client.py \
  tests/test_import_embedding_snapshot.py tests/test_model_hub_gate_contracts.py \
  tests/test_settings_api.py tests/test_model_control_migration.py -q --tb=short

.venv/bin/ruff check app/ tests/test_model_call_telemetry.py \
  tests/test_audit_service.py tests/test_diagnostic_limits.py \
  tests/test_import_embedding_snapshot.py tests/test_model_hub_gate_contracts.py \
  tests/test_settings_api.py tests/model_hub_support.py \
  alembic/versions/0029_model_call_attempts.py \
  alembic/versions/0030_diagnostic_reserved_lease.py
.venv/bin/alembic heads
git diff --check
```

安全核对（调用元数据、SQL、审计权限与日志）：无未解决发现。持久化 SQL 使用 ORM/
绑定参数；attempt 记录、错误和审计均不回显测试 canary、正文、URL、凭据、密文或完整
上游响应；受控角色围栏已在隔离 PostgreSQL 角色中验证。

后续依赖 A7/A8 的收口记录见下节；A9–A10 仍需完成，不能以 A6 通过代替底座联合验收。

## A7 服务商发现与降级选择闭环

提交：`a6c7f4f feat: 提供可追溯的模型发现与降级选择`。

- 新增管理员模型发现 API。服务商与当前 revision 会在出站前快照并提交事务；缓存键为
  provider/revision，远端成功结果保留 5 分钟，同 revision 可在上游故障时使用最多 24 小时
  的陈旧缓存。每个进程内同 key 使用 single-flight，失败结果负缓存 30 秒。
- 404、429、5xx、超时、网络或上游畸形响应按“同 revision 陈旧缓存 → 静态预设 → 空列表”
  降级，并返回 `source`、`is_fallback`、安全枚举 `fallback_reason`、`stale`、
  `fetched_at` 与 `revision_id`。所有未确认能力均显式为 `unknown`，列表和手填模型名都不
  表示推理权限或健康。
- 401、TLS/重定向等响应拒绝、禁用/撤销配置，以及出站安全网关拒绝均保留安全错误，绝不
  伪装为预设成功；403 仅影响模型发现本身。真实发现调用复用诊断限额、总 deadline 与 A6
  脱敏调用元数据，不在 HTTP 期间持有数据库事务。
- 服务商页新增模板选择与“发现模型”对话框；本地部署模板只提交 `target_id`，切回手动公网
  模式会清除该 target 并恢复 URL/Bearer 语义。降级来源和失败状态均明确显示，不能呈现为
  连接健康。

GREEN（2026-09-10）：A7 聚焦隔离测试 7 passed；A4–A7 受影响后端回归 265 passed，
后端 ruff 通过；前端发现页与既有设置页共 20 passed，lint 通过。webpack 生产构建完成
TypeScript、静态页生成，并通过 96 个客户端资源隔离校验。

```sh
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_model_discovery.py tests/test_provider_targets.py \
  tests/test_provider_gateway.py tests/test_diagnostic_limits.py \
  tests/test_model_call_telemetry.py tests/test_settings_api.py -q --tb=short

.venv/bin/ruff check app/ tests/test_model_discovery.py

npm test -- tests/integration/model-discovery.test.tsx tests/integration/settings.test.tsx
npm run lint
./node_modules/.bin/next build --webpack && node scripts/assert-client-bundle.mjs
```

构建环境说明：本 worktree 的 `frontend/node_modules` 是指向工作树根外的符号链接，因而默认
Turbopack `npm run build` 在编译前即报 “Symlink … points out of the filesystem root”。上述
webpack 路径已验证代码本身可完成生产构建；不得把它表述为默认 Turbopack 门禁已通过。

安全核对（缓存、降级、出站与前端状态）：无未解决发现。缓存只保存经验证的模型标识和安全
来源元数据，不保存密钥、请求/响应正文或 URL；所有数据库查询使用 ORM/绑定值，内网目标
始终由服务端部署清单解析。

随后进入 A8：无副作用的向量相似度沙盒；其闭环记录见下节，A10 仍需在 A9 后完成底座联合验收。

## A8 向量相似度沙盒闭环

提交：`46b8cba feat: 提供无副作用的向量相似度沙盒`。

- 新增管理员 `POST /settings/playground/embedding-similarity`。请求只能指定已有
  `binding_id`；服务端在出站前冻结 binding/revision 与当前策略版本，使用与正式向量相同的
  文本预处理，并返回当次动态阈值、未四舍五入分数的决策、配置/策略版本和 `evaluation_only=true`。
  草稿、就绪和生效 binding 均可在服务端准入后试算，不接收服务商 URL、模型名或密钥。
- 每段正文仍受 1–4000 字符 DTO 约束，生产预处理后的双文本还受 8192 UTF-8 保守单位及固定
  binding token/batch 限制。无效维度、NaN/Inf、零范数和错误响应条数均拒绝且不返回分数。
- 总 15 秒 deadline 覆盖快照锁、Redis 许可、PostgreSQL 预算预留/结算、DNS/HTTP 与清理路径；
  未知结算若到期则保守保留已 dispatch 账本，绝不为等待清理超时、退款或重发。上游异常/超时分别
  映射为受控 502/504，限额依赖不可用仍 fail-closed。
- 沙盒不写题库、候选、向量或审核表；仅复用 A5 诊断预算账本及 A6 无正文调用元数据。请求正文、
  向量、密钥、URL 和上游正文均不进入错误、日志、审计或持久化记录；验证错误也移除 input 值。
- 模型设置页增加“在线调试”标签。前端只提交 binding 与两段文本，不使用 local/sessionStorage、
  query 或全局状态保存它们；显示后端决定和阈值、未校准提示及固定“仅试算，未修改题库”说明，提交
  期间禁用表单并防止重复发起。

GREEN（2026-09-10）：A8 聚焦隔离测试 9 passed；A8/A5/A7 受影响后端回归共 275 passed，
后端 `ruff check app/` 通过；前端全量 100 passed、lint 通过。webpack 生产构建完成 TypeScript、
静态页生成，并通过 96 个客户端资源隔离校验。

```sh
MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 \
  .venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_embedding_playground.py tests/test_diagnostic_limits.py \
  tests/test_model_discovery.py -q --tb=short

.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_provider_targets.py tests/test_provider_gateway.py \
  tests/test_model_call_telemetry.py tests/test_settings_api.py -q --tb=short

.venv/bin/ruff check app/ tests/test_embedding_playground.py tests/test_diagnostic_limits.py
npm test
npm run lint
./node_modules/.bin/next build --webpack && node scripts/assert-client-bundle.mjs
```

构建环境说明：默认 Turbopack `npm run build` 仍受本 worktree 的外部 `node_modules` 符号链接
限制，不能表述为该默认命令已通过；上述 webpack 路径验证了代码本身的生产构建。

安全核对（鉴权、SQL、限额、遥测与前端状态）：无未解决发现。新 SQL 仅使用静态语句与绑定
参数；路由继续由管理员依赖保护；输入正文只在本次请求/UI 生命周期内存中存在。

后续闸门为 A9：迁移、回退与出站预检入口；A10 仍需在 A9 完成后做底座联合验收。

## A9 迁移、回退与出站预检入口

提交：`af0f6fd feat: 提供模型服务迁移预检与安全回退指引`。

- 新增 `python -m app.cli model-hub-preflight`。默认路径仅读取 Alembic、控制行、
  provider/revision、binding/reference 与本地目标准入配置，输出脱敏 JSON；不读取明文
  凭据、不做 DNS/TLS/HTTP/模型调用。0024 数据库会在迁移前按 0025 的有限证据规则预扫描：
  同 provider 必须恰有一个完整且字段一致、创建时间不晚于 binding 的 revision；无法证明时
  报 `MIGRATION_REVISION_UNPROVEN` 和有限 binding UUID，不选“最近” revision。
- 当前 schema 预检校验每个已知用途的控制指针/active 数量、binding 与 revision 归属、撤销
  revision、迁移证据、当前 provider revision 与引用 revision 一致性。Alembic 版本表为空、
  多行、未知或不可读均 fail-closed；旧应用回退统一标为 blocked，managed/disabled/revoked
  等原因明确列出，未提供破坏性 downgrade 路径。
- `--check-network` 才会运行 DNS 与 TLS：复用安全目标准入后对固定验证 IP 使用原 hostname/SNI
  和系统 CA 握手，不发送 HTTP 字节、Authorization、模型名或任何模型路径；结果固定声明
  `model_capability_tested=false`。URL、查询参数、密文、密钥和上游异常均不出现在 JSON 或
  CLI 错误；非业务异常只输出稳定 `INTERNAL_ERROR`。
- 新增迁移与运维指南，并在前后端联调指南接入宿主/Compose 双环境预检、暂停设置/引用写入、
  前向迁移、feature flag 小范围切流、`/v1` 基础路径与 disabled 状态的回退限制。

GREEN（2026-09-10）：A9 聚焦隔离测试（迁移、预扫描、预检、控制迁移、目标与网关）89
passed；A1–A8 受影响的模型中心回归 335 passed。后端 `ruff check app/`、`alembic heads`
（`0030_diagnostic_reserved_lease`）、CLI 总帮助与子命令帮助、`git diff --check` 均通过。
独立安全审查确认默认无出站、显式网络只握手、迁移版本多行 fail-closed、旧库扫描不把密文
加载到进程、CLI 不回显异常，未留 P1/P2。

```sh
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_model_hub_migrations.py tests/test_model_hub_preflight.py \
  tests/test_model_control_migration.py tests/test_provider_targets.py \
  tests/test_provider_gateway.py -q --tb=short

MODEL_HUB_TEST_REDIS_URL=redis://127.0.0.1:6379/14 \
  .venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_model_hub_migrations.py tests/test_model_hub_preflight.py \
  tests/test_model_control_migration.py tests/test_provider_targets.py \
  tests/test_provider_gateway.py tests/test_model_call_telemetry.py \
  tests/test_diagnostic_limits.py tests/test_model_discovery.py \
  tests/test_embedding_playground.py tests/test_model_hub_publication.py \
  tests/test_rebuild_outbox.py tests/test_binding_references.py \
  tests/test_import_embedding_snapshot.py tests/test_model_hub_gate_contracts.py \
  tests/test_settings_api.py -q --tb=short

.venv/bin/ruff check app/ tests/test_model_hub_migrations.py \
  tests/test_model_hub_preflight.py
.venv/bin/python -m alembic heads
.venv/bin/python -m app.cli --help
.venv/bin/python -m app.cli model-hub-preflight --help
git diff --check
```

后续闸门为 A10：底座联合验收与 CI 接线；B/C 计划仍不可提前启动。

## A10 底座联合验收与 CI 接线（已完成）

CI 增加独立的模型服务中心 Playwright 门禁。既有隔离后端 E2E 维持原有环境与
单一 backend proxy 用例；新 step 显式设置 `E2E_START_BACKEND=1` 和
`E2E_START_FAKE_PROVIDER=1`，复用本地 `questionbank_e2e` 与 Redis DB 15 隔离器，运行
`tests/e2e/model-service-hub.spec.ts --project=chromium`。测试 runner 才会启动绑定
`127.0.0.1`、动态端口的 fake provider；运行时只登记该端口对应的测试 target，清空所有已知
外部模型端点和凭据。诊断限额改用 Redis DB 14 的随机 `:test:` 前缀，并在 teardown 中以
loopback、DB 14 和前缀三重校验后逐键清理，绝不 `FLUSHDB`。

本机受控联合验收实际通过（2026-09-10）：

```sh
E2E_START_BACKEND=1 E2E_START_FAKE_PROVIDER=1 \
  npm run test:e2e -- tests/e2e/model-service-hub.spec.ts --project=chromium
```

结果为 `1 passed (13.3s)`。该用例以真实 FastAPI、PostgreSQL、Redis 和浏览器请求验证：

| 覆盖 | 实际断言 |
| --- | --- |
| 管理员主链 | 模板 → 服务商连接测试 → 模型发现 → 用途草稿测试 → 相似度试算 |
| 策略快照 | 将建议复核/自动重复阈值写为 `0.6000`/`0.7000`，并在试算结果中读取该快照 |
| 权限 | 显式普通用户 JWT 在 `AUTH_BYPASS_FOR_TEST=1` 下仍收到真实 `403 PERMISSION_DENIED` |
| 失败可理解性 | fake 的受控上游失败显示“模型服务暂时不可用”，第六次诊断请求被 DB 14 Redis 限额拒绝并显示频率提示 |
| 视口 | `1280×900` 完成主流程；`375×844` 切换服务商连接页并确认已保存服务商仍可访问 |

为使 Uvicorn/uvloop 下的相同网关路径可用，修正了把 `time.monotonic()` 的 deadline 直接传给
事件循环 `timeout_at` 的时钟域错误，改为传递剩余时长，并增加 uvloop 回归。认证测试旁路也改为
仅在请求没有 `Authorization` 时提供固定管理员；显式 JWT 始终按正常角色解析。两项均有单测，
没有增加生产 bypass 路由或任何真实服务白名单。

最终门禁：后端 `ruff check app/ tests/` 与隔离 PostgreSQL 全量 pytest 为 `1086 passed`；前端
`npm run lint`、`npm test`（`102 passed`）及 webpack production build 加客户端包隔离检查
（96 个静态资源）均通过。该 worktree 的默认 Turbopack `npm run build` 仍受外部
`node_modules` 符号链接限制；上述 webpack 构建是已验证的等价生产构建路径。现有共享题库
浏览器 E2E、隔离后端浏览器 E2E、后端 Alembic `upgrade head`/`check` 与 macOS CI 门禁均保留。

结论：A10 的受控联合验收和 CI 接线完成；证据只覆盖 loopback fake provider，未调用真实模型、
未使用真实凭据、未执行生产迁移。B1 可以在其自身的显式 LLM 契约与测试边界内开始。

## B3 结构化切题沙盒（实现与修复回归完成，待定向复查）

代码提交：`f78fa2d`，基线 `c1ed12e`（B1/B2 状态见实施总览）。本批继续使用
`worktree-model-service-hub` 独立工作树，不修改主目录在制文件、不推送、不部署。
数据库仍限定 `127.0.0.1:65260` 的 fixture 测试库，Redis 使用
`127.0.0.1:16379/14` 和随机测试前缀；测试串行运行，不触碰业务开发数据库。

本批交付的接口与边界：

- `POST /api/v1/settings/playground/llm-test` 仅接受 `binding_id/content/mode=split`。
  真实 JWT 管理员校验先于试算；实际请求流不超过 64 KiB，正文不超过 8000 字符。
  非法 JSON、未知字段及超限输入使用不含原文的安全错误对象。
- 服务端将原文按保留 CRLF/Unicode 码点的 `source-unit-v1` 单元编号，严格验证
  `production-split-v1` 来源范围、重叠、缺口和完整性，再调用既有规范化构建预览。
  页块缺少证据时为空；分离答案仅在题号和答案关联均唯一时附入，否则保留待人工关联。
  共享材料的图片同样参与来源质量检查，不下载远程 URL。
- 纯来源构造器可传 `artifact_id` 关键字；图片映射采用
  `路径 -> {artifact_id, source_artifact_id}`，只有本地路径且来源归属匹配才列为已验证图片。
  沙盒不接受这些额外来源字段；后续正式导入必须先由有权限的 artifact 加载器提供证据。
- 草稿可试算，但不会产生成功探针审计、改变生命周期或获得启用资格。每次真实尝试
  重新校验用途、精确 binding/revision、配置和凭据，HTTP 前释放全部数据库事务；不使用备用。
- 系统 Prompt、输出 Schema 和原文序列化后的整体输入按 UTF-8 保守计量到 8192，
  输出最多 2048，整体 deadline 为 30 秒，上游解压响应最多 1 MiB。
  诊断许可和逐尝试账本复用 A5，未知用量不退还预留，记录仅为 A6 脱敏元数据。
- `json_valid` 与 `schema_valid` 独立；模型输出截断、错误 Schema、未知来源或覆盖缺口
  不重试修复 JSON、不切备用、不返回成功预览。`finish_reason=length` 即使残片可解析也标为截断。
  请求内存可返回有界原始 output，但错误链、日志和持久记录不含正文、凭据或密文。

验证证据（2026-09-10，`f78fa2d`）：

```sh
# backend/ 下；包装器验证隔离容器端口并注入测试库及 Redis DB 14。
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_split_source_spans.py tests/test_llm_playground.py \
  tests/test_llm_execution.py tests/test_llm_bindings.py tests/test_llm_snapshot.py \
  tests/test_llm_client.py tests/test_model_circuit_breaker.py tests/test_diagnostic_limits.py \
  tests/test_embedding_playground.py tests/test_settings_api.py tests/test_model_call_telemetry.py \
  -q --tb=short
# 326 passed，56.98 秒；其中 B3 自身 60 项。

.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/ -q --tb=short
# 1231 passed，201.90 秒，无跳过。

.venv/bin/ruff check app tests
.venv/bin/python -m alembic heads
# 0031_llm_binding_fallbacks (head)；本批没有 ORM 或迁移变更。
```

仓库预检为 `PASS (0 findings)`，5 项 Compose 合同通过，`git diff --check` 通过。
Compose 第一次检查因终端 PATH 未含 Docker Desktop CLI 失败，补充本条命令的 PATH 后通过；
未修改系统或仓库启动配置。全量 pytest 的 94 个警告来自现有依赖弃用、历史 JWT 测试 key
长度与兼容别名的重复 Operation ID，未通过删除测试或屏蔽警告使门禁通过。

以上不等于 B9 正式导入或浏览器端联合验收；本批无前端改动，未重跑前端构建/E2E。
B3 独立里程碑评审及修复后的状态见下节，定向复查完成前不放行 B4/B5。

### 2026-09-11：三项 P2 修复与最终后端回归

Darwin 已完成 `c1ed12e..f78fa2d` 的独立审查，无 P1，发现三项 P2。主流程均已复现并修复：

| 发现 | 修复提交与行为 | 对应验证 |
| --- | --- | --- |
| R1：直接答案可绕过唯一性；模型题号未核对原文 | `dc5e8af`；直接和 unmatched 答案共同计数。题号只从可识别的原文标签提取，不采信模型填充的题号；无号、重复、多个答案或 direct owner 不符均保留未匹配原文证据。标签 NFKC 比对不改动源文偏移。 | 直接分离答案重号、错标题号、两类答案冲突、未知编号、错误 owner、裸数值/小数/比值和合法唯一关联；沙盒响应继续展示被移入 unmatched 的答案。 |
| R2：孤立 shared_context 覆盖原文却不展示 | `dc5e8af`；完整单窗口拒绝没有任何题目引用的共享区间。 | `1.A 2.B` 的孤立共享反例被拒绝；合法多题共享仍只占有一次物理范围。 |
| R3：上游硬失败被标成可重试 | `fbe06fa`；安全失败分类传入 API，不按消息文本猜测。401/403/TLS/400/422/畸形补全为不可重试，429保留安全等待值。 | 7项新 API 断言 RED→GREEN；服务端尝试数未增加。 |

修复后测试使用前述隔离环境和包装器，命令为：

```sh
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_split_source_spans.py tests/test_llm_playground.py \
  tests/test_llm_execution.py tests/test_llm_client.py tests/test_settings_api.py \
  -q --tb=short
# 293 passed，46.47秒；其中B3自身87项。

.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/ -q --tb=short
# dc5e8af：1258 passed，206.54秒，无skip；94个既有警告类别同上。
```

`ruff check app tests` 与差异检查通过。未新增迁移、前端实现、业务模型调用或部署。
引用式 Markdown 图片的质量提示仍是独立审查记录的非阻断后续项；当前识别内联图片且没有联网读取路径。

定向复查已发给同一 Darwin，仅覆盖 `f78fa2d..dc5e8af` 的 R1/R2/R3 修复；该请求以
GPT-6/medium 发起，但工具接口返回 `400 / invalid_request_error`（param=input），未取得复查结论。
这不是测试失败，也不能据此认定模型或推理强度不受支持；不把主流程回归通过冒充独立复查通过。
当前保留 B3 定向复查待办，B4/B5 尚未启动。

### 2026-09-11：按用户要求完成 B3 直接复核

用户明确要求不使用子 Agent、直接完成全部剩余任务，覆盖之前的独立子 Agent 复查等待。
主 Agent 直接核对 R1 的统一原文编号/答案计数及错误 owner 留存、R2 的共享区间反向引用，
以及 R3 从执行器到 API 的安全重试标记；上述三项均与具名反例和正例测试一致。
重新执行隔离环境的 `test_split_source_spans.py`、`test_llm_playground.py`，结果
`87 passed, 6 warnings in 39.15s`。这是主 Agent 的直接复核，不是原失败的独立复查通过。
B3 复核待办闭合，继续按依赖顺序串行执行 B4–B9、C1–C2。

### 2026-09-11：按用户要求记录并暂停

进入 B4 前的阶段提交为 `9376112`（完成 B3 直接复核并串行继续计划）。本轮新增完成证据是
B3 聚焦 `87 passed / 39.15s`；之前 `dc5e8af` 的后端全量 `1258 passed` 对应的后端代码
没有在本轮发生变化。本轮未使用子 Agent，也未推送、部署或调用真实业务模型。

B4 仅完成准备，尚未实现或通过验证：

- 核对 npm 官方 registry 的版本、仓库和 integrity，新增精确依赖
  `marked@18.0.12`、`dompurify@3.4.15`，`package.json` 与 lockfile 的变更尚未提交。
- 原 `frontend/node_modules` 是指向主目录依赖的符号链接，现已移至
  `.superpowers/sdd/2026-09-07-model-service-hub-llm/node_modules.original-link` 保留；
  工作树已独立安装 519 个包，主目录依赖未修改。默认生产构建尚未运行，不能宣称此前
  Turbopack 构建例外已验证解决。
- 保留三个未提交测试草稿：`frontend/tests/unit/model-preview.test.ts`、
  `frontend/tests/integration/llm-playground.test.tsx`、
  `frontend/tests/integration/model-purposes.test.tsx`。
- 测试命令为 `npm test -- tests/unit/model-preview.test.ts tests/integration/model-purposes.test.tsx tests/integration/llm-playground.test.tsx`。
  结果是三个测试文件失败：前两个因 `model-preview` / `LlmSplitTester` 实现模块不存在而未完成加载，
  用途矩阵用例因页面尚无“切题大模型”而断言失败（另有 fixture 的 `untested` 状态警告）。
  这不是已通过的回归，未把这些中间态纳入功能提交。

前端命令需要使用 `PATH=/opt/homebrew/opt/node@24/bin:$PATH`，实际 Node 为 `24.18.0`；
当前终端默认 Node 是 `26.5.0`。安装退出码为 0，但 npm 提示 fsevents、msw、sharp、
unrs-resolver 等既有包的安装脚本尚未在 allowScripts 中批准；本轮未自动批准，后续构建前需核对实际需要。

暂停时安装和测试进程均已结束，没有继续运行新的实现或验证。
恢复点为 B4：补齐安全预览、用途卡/LLM 草稿与试算组件、API/DTO 和只读 MinerU 状态，再运行聚焦验证。
B5–B9、C1–C2 尚未开始；继续遵守无子 Agent、独立工作树、隔离 DB/Redis 和逐批验证提交的要求。

### 2026-09-12：B4 用途矩阵与安全切题预览

按用户“继续任务”恢复，由主 Agent 直接实现和复核，未使用子 Agent。

- 四用途矩阵保留向量重建、恢复、取消和重试逻辑；LLM 创建不可变主备草稿，备用需要独立数据传输授权。审核用途不接受备用，不宣称自动 LLM 审核已接入。
- LLM 与向量启用都带 generation / active binding / 幂等键；确认时冻结意图，409 刷新状态并要求重新确认，不自动重发，保存错误保留草稿输入。
- 用途卡展示匹配完整配置 hash 的最近配置探针元数据，不把 updated_at 当作探针时间；只读 MinerU 仅给出配置是否完整，不返回凭据/内部地址、不发 DNS/HTTP 探测。
- 安全渲染固定为禁用原始 HTML 的 marked → 每次独立宏字典的受限 KaTeX → DOMPurify 最终白名单。选择浏览器原生 MathML，无需放行内联 CSS/SVG。只允许无凭据 HTTPS 链接并加 noopener/noreferrer；外链图片不请求。
- 5000 节点 / 32 深度 / 单公式 2000 字符的硬上限不能被调用方增大，整次题目预览共享预算，解析失败或超限回退纯文本。JSON 用文本展示；截断与 Schema 错误不能显示成功。输入、输出不持久化，切换模式/标签后清空。

RED 证据：最初缺失模块补最小空实现后，普通公式 / HTTPS 链接 / 用途矩阵断言失败；LLM 表单与 MinerU 路由缺失分别产生可见控件缺失和 404。新增整次渲染预算与向量 CAS 反例分别复现逐题重置预算及仅传 version；探针元数据回归在未实现时返回 None。修复后未删减这些断言。

最终验证（工作树，Node 24.18.0，2026-09-12）：

```sh
# frontend/，每条 npm 命令均显式使用 Node 24 PATH
npm test
# 19 files / 122 passed，23.85 秒
npm run lint
npm run build
# 默认 Next.js 16.2.6 Turbopack 成功，86 个客户端静态资源隔离检查通过。
# B4 独立 node_modules 解除了之前 A7–B1 的 worktree 符号链接构建例外；未批准额外安装脚本。

# backend/，包装器仍只使用已批准的 127.0.0.1:65260 PG 和 Redis DB 14
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_settings_api.py tests/test_llm_bindings.py tests/test_llm_snapshot.py \
  tests/test_llm_playground.py -q --tb=short
# 212 passed，67.34 秒；6 个既有依赖警告，无 skip。
.venv/bin/ruff check app tests
git diff --check
```

安全复核未发现本批残留的凭据/正文泄漏、危险最终 DOM 或越权路径。新依赖沿暂停前已核验的精确版本和 lockfile；无 ORM/迁移变更。以上不是 B9 浏览器联合验收或全量后端复验；B5–B9、C1–C2 仍待完成。未推送、部署或调用真实收费服务，主目录用户变更未动。

### 2026-09-12：B5 显式导入策略与不可变批次快照

B4 已提交为 `7e056e6`。本批由主 Agent 直接实施、复核，新增以下经验证行为：

- PDF / 组卷网批次 / reparse、resplit 均默认 rule；LLM 必须管理员、显式费用授权和匹配 analyzer generation，且目标为具有匹配生产 Schema 探针的 managed active。普通用户 `/split-options` 只见 rule；配置查询不发模型请求，也不暴露端点或凭据。
- 新任务冻结 SplitConfig 的主备 revision、Prompt / Schema / source-unit / chunker 版本、预算与授权人/时间；保留 A2 的顶层快照引用入口。发现子任务复制批次快照，中途切模不漂移；failed 子任务保留引用。retry 拒绝新策略，reprocess 重新明确选择；重复 PDF 保持 200/跳过并返回实际旧策略。
- 模型用途控制先按 purpose 排序，随后按 binding ID 锁绑定，再进入 owner/job/paper；删除链路也遵循此顺序。真实两连接测试先复现 `DeadlockDetectedError`，修正删除模型锁前置后通过。
- 发现终止只释放批次引用，不释放子任务引用；删除最后一个已结束子任务不能连带删除 pending/running/paused 的发现批次。显式取消 paused 批次会释放其引用。
- 删除含真实标准 PDF 的导入时，保留尚被 Paper 外键引用的 File，待 Paper 删除后再移除数据库文件记录；新场景曾复现 FK 违规，已修复。未删除用户实际资料。
- 旧并发测试不能在工作线程持有同一 SQLAlchemy session 时查询其 PID：这会等待锁超时并错过观测窗口。改为启动工作线程前取得 PID，仍保留真实 PostgreSQL 阻塞和最终结果断言。

验证（同一工作树，串行使用批准的隔离 PG/Redis）：

```sh
# backend/
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_import_split_strategy.py tests/test_binding_references.py \
  tests/test_deletion_services.py tests/test_deletion_api.py tests/test_discovery_tasks.py \
  tests/test_import_embedding_snapshot.py tests/test_import_job_pipeline.py \
  tests/test_import_file_api.py tests/test_import_zjw_api.py tests/test_import_control_api.py -q --tb=short
# 107 passed，52.67 秒。
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/ -q --tb=short
# 1275 passed，350.93 秒，无 skip；120 个依赖/JWT/兼容别名既有警告类别。
.venv/bin/ruff check app tests
.venv/bin/python -m alembic heads
# 0031_llm_binding_fallbacks；本批没有 ORM/迁移变更。
```

首次全新策略用例为 11 failed，随后补充重新处理、删除和真并发反例；未通过删除或放宽核心断言使测试通过。错误文件名导致的一次 pytest 收集退出未计入验证结果。直接安全复核未发现本批未闭合的越权、敏感输出或锁序问题。
前端代码自 B4 起未改变，本批未把旧前端结果冒充新一轮 E2E；B6–B9、C1–C2 未完成，正式 LLM 执行开关继续默认关闭，不部署、不推送、不调用收费上游。

### 2026-09-12：B6 独立生产许可、累计预算与恢复记账

B5提交为 `e4a0e84`。本批由主Agent直接实现、复核；未使用子Agent。

- `0032_production_split_budget` 引入 global/day、actor/day、batch、job 四层Token账本及attempt/runtime记录；日期类和终身类使用独立部分唯一索引，删除业务job不能抹掉历史消耗。空账本允许回退，任何已有记录均阻止破坏性downgrade。
- Redis生产namespace提供全部署2许可/每job1许可；独立于诊断池和频率桶。短PostgreSQL advisory事务与活动runtime计数防止Redis重启后遗忘在途并发。HTTP期间无数据库事务或业务行锁。
- 冻结任务上限、60秒窗口deadline、15分钟累计runtime、最多3次实际dispatch与20窗口；主调用、重试、已授权备用都独立预留/结算。跨日保持job/batch累计，多日期恢复先锁所有day计数再锁batch/job，unknown按预留全额结算；只释放确认未dispatch的过期预留。
- 出站CAS校验使用数据库 `clock_timestamp()`，避免事务锁等待期间冻结时间导致过期发送；许可丢失取消在途coroutine并保留未知消耗。任务恢复先处理旧租约，已耗尽窗口不能再分配runtime。Session建立故障也输出脱敏依赖错误。
- A5和B6共用纯余额算法，但账本、额度与入口独立；生产输出使用冻结≤4096上限，不套用诊断2048。生产调用元数据标记operation=production_split，不记录正文。

RED→GREEN证据包括多层原子回滚、跨日、重复dispatch/结算、许可丢失、实际发送前deadline过期、耗尽窗口runtime拒绝，以及预检最低迁移版本。阶段受影响测试121 passed；后续新增主重试/备用真实PG/Redis参数化用例与runtime反例，全量结果如下：

```sh
# backend/，既有run_isolated.py只连接127.0.0.1:65260与Redis16379/14
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/ -q --tb=short
# 1298 passed, 123 warnings in 234.53s，无skip。
.venv/bin/ruff check app tests
# All checks passed!
git diff --check
.venv/bin/python ../scripts/repository_preflight.py
# PASS (0 findings)
# 仓库根目录，显式将Docker.app的bin放入PATH
backend/.venv/bin/python -m unittest scripts.tests.test_compose_contract -v
# 5 tests OK。
```

首次全量1293 passed / 4 failed：预检仍只识别0031，另一个共享模型迁移测试也保留旧head。已增加“0031缺生产账本必须提示升级”反例，预检最低版本与迁移契约同步0032，未弱化业务断言。一次Compose测试因shell未包含docker路径退出，补入既有Docker.app路径后5项通过，没有修改容器或配置。依赖/JWT/OpenAPI既有警告类别保留。

直接安全复核未发现本批未闭合的凭据输出、预算绕过或数据库锁跨HTTP问题。B7分窗与检查点尚未实现，B8/B9/C1/C2继续待办；部署开关保持默认关闭。主目录用户更改保留，未推送、部署或调用真实收费模型。

### 2026-09-12：B7 可恢复分窗与原子候选提交

B6提交为`a0235ce`。本批仍由主Agent直接实施和复核，无子Agent。

- 正式LLM策略进入独立runner；旧请求仍走原规则。共用规范化函数，规则候选黄金样本不变。输入沿用执行器保守UTF-8字节计量，不依赖估算token比例；core/上下文/完整序列化messages均受冻结限制，原单元不截短。
- 确定性source/config/core/visible/registry/message hash；下一窗口发送前才物化。题目起点决定归属，相同源范围只提交一次，冲突范围整体失败；共享材料ID绑定source hash与范围，允许相同材料跨窗用不同局部ID重申。分离答案延后至全卷唯一关联，重号不猜配。
- 一次边界重规划保留core分区，移除无关前向之外上下文并扩展前方可见范围至完整输入上限；已成功前驱复用，后继消息重新物化。superseded窗口仍占20窗口总额并保留花费。仍不完整明确失败。
- `0033_import_split_windows` 存位置/hash/token/lease/计数及受控结果artifact引用；每job最多一条running。阶段与窗口租约≤120秒，每次调度最多一个逻辑窗口，未完成仍在splitting。
- 只把已验证边界JSON落入专用`.split.json`不可变文件；恢复校验文件/内容摘要/源与配置/消息hash。损坏检查点不自动重算。写回和finalize重查token、取消与引用；原文在HTTP之后、finalize之前锁外复验，artifact指针/摘要也在finalize事务再次核对。
- 完整候选一个事务提交，第二条插入前故障全部回滚；成功重投递核对finalize标记并返回原ID，不覆盖人工编辑。所有LLM候选保留原始source片段、分段证据、排除与未关联区间，并强制人工审核。
- 复用A3发布服务的前置hard gate；已有当前向量只生成重复建议，即使相似度≥0.999也不自动关联。不为建议另发付费向量请求。失败任务不会自动续派；不可重试LLM错误不能通过原job retry重新授权。
- 删除先移除checkpoint FK owner再删artifact，独立生产花费账本保留；存储对账只扩展明确命名的`.split.json`及staging，不清理任意JSON文件。Celery同步runner的每个事件循环使用独立NullPool异步会话，避免跨loop复用asyncpg连接。

验证：最初分窗7项与阶段8项RED；新增8项反例复现后完成修复，33项关联检查GREEN；共享材料重申与原文证据保真另有RED→GREEN。真实PG/Redis+假网关验证两个worker事件循环、两个独立attempt及34单位累计用量，未调用真实模型。

```sh
# backend/，批准的隔离环境，串行数据库测试
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/ -q --tb=short
# 1324 passed, 124 warnings in 341.28s，无skip。
.venv/bin/ruff check app tests
git diff --check
.venv/bin/python -m alembic heads
# 0033_import_split_windows (head)
```

全量包含0033元数据一致性、非空检查点拒绝回退、0032空账本跨版本回退/升级、真实存储删除、原规则与审核发布回归。预检最低版本与三处历史迁移契约同步0033。主Agent安全复核未发现本批未闭合的正文日志、跨任务来源、越权或部分候选发布问题；UI/浏览器联合验收仍待B8/B9，不能视作部署批准。未推送、部署，主目录用户改动未动。

### 2026-09-12：B8 显式策略与可核对的来源审核

B7提交`3cff7bc`。主Agent直接实施、复核，未使用子Agent。

- 新建PDF/ZJW与reparse/resplit共用策略组件；每次挂载默认为rule，不在localStorage保留费用授权。仅管理员显示LLM；勾选费用与原文传输授权后才提交所展示的generation。409保留文件/URL输入，刷新配置、取消费用确认，不自动重发。
- retry不传新策略，不可重试LLM失败无重试按钮。重复PDF显示实际旧策略与“本次未执行新的切题模型”，提供明确新建resplit入口。
- 时间线区分规则/LLM、冻结模型版本、已验证窗口、累计单位/运行时间及真实fallback；失败明确未提交部分候选，不暗示切换规则成功。
- 来源区使用B4受限Markdown/MathML净化组件，主片段与分页证据共享受限DOM预算；显示LLM人工确认提示、排除原因、未关联答案和服务端Unicode范围。
- 为实际查看被忽略原文及未发布候选题图，增加同review-context权限边界的两个只读接口。只服务当前结果候选，严格复核artifact属于该job、来源hash/文件checksum/安全文件句柄，分页1–50；图片仅PNG/JPEG/GIF/WebP，固定MIME、nosniff/private no-store。请求不能传文件路径或任意URL，非当前/跨job/未引用图片返回404，匿名401。

验证（Node24，既有隔离PG/Redis）：

```sh
# frontend/
npm test
# 20 files / 131 passed，23.52秒。
npm run lint
npm run build
# 默认Turbopack成功，88客户端资源隔离通过；build后仅补测试，无前端生产变更。
# backend/
.venv/bin/ruff check app tests
.venv/bin/python ../.superpowers/sdd/2026-09-07-model-service-hub-foundation/run_isolated.py \
  pytest tests/test_split_review_evidence.py tests/test_review_api.py \
  tests/test_import_split_strategy.py tests/test_llm_split_stage.py -q --tb=short
# 51 passed, 33 warnings in 37.23s，无skip。
git diff --check
```

首次UI7项RED覆盖费用/配置/证据缺失，API3项RED为未实现读取路径；修复后全量/关联回归通过。PDF表单测试遇到Node24 undici与jsdom File不同brand导致multipart解析异常，改为断言真实HTTP multipart字节里的三个授权字段，不替换生产序列化或弱化请求断言。普通上传回归期望同步显式`split_strategy=rule`。
本批无迁移；安全复核未发现未闭合的越权、来源URL下载、危险HTML或费用确认绕过。B9浏览器与假服务联合验收尚待执行，正式部署开关仍关闭；未推送、部署、调用真实收费模型。

### 2026-09-12：B9 正式切题与沙盒联合验收

B8提交`3a6788e`。主Agent直接实施、调试和安全复核，未使用子Agent。

- 两个独立loopback假服务分别承担原A10诊断阈值和生产模型故障场景。真实FastAPI、Celery、
  PostgreSQL、Redis与浏览器接线保持；仅OCR和组卷网外部边界使用本地夹具。测试工厂只位于
  `backend/tests`，需testing/auth开关、固定本地`questionbank_e2e`、Redis14/15、随机namespace及
  loopback目标全部通过才能启用，生产app不导入它。没有增加生产测试API。
- PDF上传明确费用授权后，主模型两次失败、备用成功，产生2候选、真实向量化及必须人工审核；
  来源公式、本地图、被忽略原文分页在桌面/手机可读。ZJW真实发现worker生成子任务，批次创建后
  激活新模型不改变旧快照。恶意Markdown最终DOM无script/iframe/远程img，公式保留。
- 截断、取消、401及运维撤销均无部分候选；撤销后实际LLM attempts=0，401不启用备用。
  长卷逐窗自然累计至生产预算耗尽；不是手工篡改计数。resplit保留旧结果，rule实际LLM attempts=0。
- 联合测试发现人工审批误复用先前`review_required`自动分流的幂等结果，导致无正式题。
  `publication_snapshot`现包含`human_approved`并比较审批意图；自动分流→人工批准产生active正式题，
  重复人工批准仍复用同一ID。新增回归先RED后GREEN。
- 原有shared-question-bank回归暴露重切成功提示变化及旧夹具遗漏LLM/MinerU/split-options接口。
  恢复分操作成功提示、补完整mock DTO，保留原重建、切换和历史删除断言；不是删测试绕过。

隔离环境继续使用既有`math-agent-hub-a4-postgres-20260909`的127.0.0.1:65260、Redis16379的
14/15库；浏览器127.0.0.1:8000 / localhost:3000。应用与假服务由测试runner创建并结束，worker
broker/backend均有本批前缀。仅清理相应测试前缀，不FLUSHDB，不操作主目录/开发库或生产数据。
测试内部`reset-diagnostics`只移除本批频率键，不清理生产许可或持久预算。

验证（Node24 / Python3.14）：

| 门禁 | 结果 |
| --- | --- |
| 后端全量隔离pytest | 1345 passed / 243.67秒，124条既有依赖/JWT/兼容告警，无skip |
| 收尾审批与E2E基础设施聚焦 | 30 passed / 12.66秒 |
| 前端全量 / lint | 132 passed / 22.09秒；lint通过 |
| 默认Turbopack生产构建 | 通过，88个客户端静态资源隔离 |
| 模型中心真实worker联合E2E | 4 passed / 44.3秒 |
| 原有桌面+手机shared-question-bank | 12 passed / 19.8秒 |
| 不启用假服务的backend-proxy | 1 passed / 9.7秒 |
| 环境脚本与Compose合同 | 102 tests OK / 11.761秒 |
| Ruff / repository_preflight / diff检查 | 全部通过，预检0 findings |

联合E2E以显式`E2E_START_BACKEND=1 E2E_START_FAKE_PROVIDER=1`接入CI，沿用受控运行时清空
全部外部端点和凭据。原先误并发build/dev的一次环境失败未计为通过，收尾二者已串行验证。
主Agent直接复核未发现本批未闭合的真实上游出站、测试开关泄入生产、凭据输出或审批绕过问题。
B9验收通过；C1/C2仍待执行。此结论不代替真实供应商/生产网络/质量与费用验收，也不授权部署。

### 2026-09-12：C1 指标、逻辑终态与保留期

B9已提交`32a0a9e`。主Agent直接实施和复核，无子Agent。

- 管理员只读24h/7d指标与50条默认/100条上限流水；purpose限四个已知用途。时间+UUID游标固定
  原时间窗和用途并签名，非法/篡改/越界422，匿名401、普通用户403；不接受任意SQL或时间范围。
- A6只有总usage且没有逻辑终态，因此0034最小增加append-only的`model_call_outcomes`，六处
  已有采集入口明确诊断/生产操作，LLM在所有重试与备用结束后只记录一个终态及实际最终目标。
  参数/权限校验前的HTTP请求不当作模型调用；准入拒绝单列。旧记录/崩溃无终态保持unknown，
  不据最后一次attempt猜成功率。没有新增模型出站、正文、Prompt摘要或密钥采集。
- Token总量仅对已知值求和，unknown与有数值的estimated分别计数；输入/输出分项未采集，返回null。
  p95直接在窗口原始attempt耗时上计算，不平均每日分位数。正式切题按task_id汇总窗口调用，不算试卷数。
- 日汇总与raw聚合标记同事务、分批增量；仅闭合UTC日，重复/晚到/原始清理后晚到均不丢历史。
  30天raw/outcome、365天汇总与模型配置审计，其他业务审计不动。独立角色/DSN/队列，API不能清理。
  默认不启动维护。真实双连接RED复现日汇总锁竞争，非阻塞事务级维护者锁GREEN；无跨HTTP锁。
- 失败提交脱敏为CALL_TELEMETRY_UNAVAILABLE；维护失败只记录固定告警。E2E运行时显式清空
  新维护DSN，不继承操作者环境。0034非空终态/汇总拒绝downgrade，预检与历史迁移head同步。

验证：最初指标API12项404 RED，调用终态2项及四入口/调度5项RED；针对提交失败、并发维护、
队列隔离均有失败证据后修复。最初两项新测试缺清表导致跨用例残留，补隔离fixture，不改变业务断言；
一次测试插入缩进/一次不存在测试路径的收集失败未计入通过。

- 后端全量：1375 passed / 279.95秒，125条既有依赖/JWT/兼容告警，无skip。
- 全量后仅补专用维护队列路由；收尾指标/保留/遥测37 passed / 12.74秒，包含真实迁移元数据比较、
  非空拒退、独立角色、双连接防重、故障回滚、晚到记录、跨午夜与EXPLAIN（3000条旧记录使用时间索引）。
- 受影响设置/LLM/生产预算等回归262 passed / 61.00秒；前端隔离环境13 passed，lint通过。
- 收尾原模型中心E2E仍4 passed / 43.8秒；Ruff、仓库预检（0 findings）与diff检查通过。

默认生产开关与维护配置未改变，未推送、部署或调用真实模型。C2监控页面和最终联合门禁待执行。

### 2026-09-13：C2 监控页面与最终隔离验收

沿原 `worktree-model-service-hub` 分支完成，C1为`f3e3eab`，取消竞态修复为`0afce4a`。
全部由主Agent直接实施、复核和验证，没有使用子Agent。此前启动旧main的记录不作为本批
新功能验收证据；本批没有修改、合并或重测main的业务代码。

#### 取消竞态的确定性修复

上轮失败任务在隔离库中确认为`cancel_requested=true`、`failed / VERSION_CONFLICT`，
窗口failed，生产attempt/runtime/模型attempt均为0。沿调用链定位到：取消撤销引用后，生产准入
在首次runtime预留前拒绝；阶段错误处理没有重新判定取消状态，把拒绝写成普通失败。

新增回归通过真实取消服务、PostgreSQL、Redis和生产准入固定该时序；未修复时得到
1 failed / 16 passed，与联合测试症状一致。修复在同一owner锁内、执行token校验之后，
将已接受取消的当前执行归一化为`SPLIT_CANCELLED`，统一窗口、任务、审计及抛出错误。
另加反例保护：未取消的VERSION_CONFLICT仍失败，旧执行不能修改替换后的token/窗口。
没有移除准入或引用检查，也没有退还已消耗预算。阶段/预算关联回归41 passed / 79.45秒。

#### 监控与审计交付

- 模型设置新增“监控与审计”标签；24h/7d及四用途筛选，区分逻辑调用、实际attempt、
  已知终态、准入拒绝、未知和估算用量。各组平均/P95按C1原始attempt统计，不合并分位数，
  不推算未采集的输入/输出Token或货币费用。
- 可见且处于当前标签时15秒轮询；首次立即请求，隐藏/卸载清理定时器，失败30→60→60秒
  退避。扩展usePolling的可选参数，保留旧调用默认2秒/30秒上限。
- 服务端时间与窗口边界按本地时区展示；初次失败不伪造空成功，刷新失败保留旧快照并标过期。
  筛选切换/卸载通过请求token与AbortController避免旧响应覆盖。
- 流水50条起步、固定窗口游标继续加载；展开后流水快照固定，指标继续刷新；刷新按钮重建。
  展示实际模型、revision、主备原因和中文状态，只有4xx分类时不猜具体401。
- 关联任务使用既有授权GET接口的只读弹窗，支持Escape和焦点恢复；没有伪造任务定位深链接。
  历史配置扩展LLM不可变版本，密钥与正文不进入页面。截图复核发现active被题库通用状态
  误译为“已入库”，补RED→GREEN回归后局部改为“已启用”，未改变题库状态语义。

#### 最终验证

| 门禁 | 结果 |
| --- | --- |
| 后端全量隔离pytest | 1378 passed / 443.29秒，125条既有依赖/JWT/兼容告警，无skip |
| 前端全量 / lint | 143 passed / 26.36秒；lint通过 |
| 默认Turbopack生产构建 | 通过，87个客户端静态资源隔离 |
| 模型中心真实worker联合E2E | 最终5 passed / 93.013秒；0 skipped、0 flaky、0 unexpected |
| 原有桌面+手机界面回归 | 最终12 passed / 21.4秒，运行目录仍是本功能worktree |
| 独立backend-proxy | 1 passed / 10.9秒 |
| 环境脚本 / Compose合同 | 102 tests OK / 13.195秒 |
| Ruff / repository_preflight / diff检查 | 全部通过；预检0 findings |

模型E2E先后完成三轮5/5；最后一轮包含配置状态文案断言。监控计时记录为初始2次请求事件、
真实周期15053ms：正确排除了React开发严格模式的首次mount/cleanup/remount事件，未放宽
周期下界。离开标签后16秒无指标请求、普通用户403、稳定游标、真实主备流水、关联任务和
MinerU无数据状态均通过。监控桌面1280×900及手机390×844截图已实际查看，手机无页面级
横向溢出。已通过门禁之后没有再修改后端业务代码。

完整最终JSON报告和截图保存在本机：
`/Users/mac/.antigravity_cockpit/instances/codex/243a413f411aa795/visualizations/2026/09/10/01a08b4e-f9cc-7c43-b914-7daa71d279ac/model-hub-c2-20260913.eumTyS`。
最终报告为`model-hub-accepted.json`，最终截图以`accepted-`开头；`preview-monitor.png`
为独立预览进程的只读复核截图，不依赖测试runner存活。

#### 原分支预览与交接边界

独立Terminal在2026-09-13 02:54启动本工作树：前端3000、API8000、worker使用隔离Redis15
随机前缀；后端连接已批准的PostgreSQL65260 / `questionbank_e2e`，诊断使用Redis16379/14。
沿用最后一次验收存储、配置和审计，不重建schema或清空预算。复用受控E2E环境配置，维护DSN
和外部端点/凭据保持为空，仅启动两个loopback假模型和测试目录中的OCR/ZJW夹具。

API健康检查与页面HTTP均200；独立浏览器核对四标签、用途矩阵、34条已有调用流水、配置
“已启用”文案及1280px无横向溢出，0脚本/HTTP错误。API/worker/frontend进程cwd均已核实为
本功能worktree。kimi-webbridge扩展未连接，未声称通过该扩展验收；采用本地Playwright。
端口被占用时预览助手拒绝启动，不终止现有进程。日志与启动入口保留于
`/tmp/math-agent-hub-preview-20260913.oO4nIC`，临时入口不是生产部署方式。

主Agent直接复核未发现本批未闭合的越权、正文/凭据泄漏、旧执行覆盖或预算绕过问题。
C2达到原分支的代码与隔离验收标准；保留分支和worktree，不合并main、不推送、不部署。
预览数据有撤销、预算耗尽等故障案例，不能把配置active或调用成功理解成真实上游可用；
真实模型质量、费用和生产网络验证仍需另行授权。

### 2026-09-13：设置分类同级导航跟进

用户截图指出审核策略整页与右上角“模型服务”按钮的层级不一致。本批仅在原功能分支
增加共享设置布局，将“审核策略 / 模型服务”放在标题下方并排切换；保留原 URL、主导航
数量及各模块权限校验。模型页与无权限提示使用二级标题，两页均只保留一个主标题和 main。
当前分类使用 `aria-current="page"`，普通用户不显示分类导航，也不加载设置内容。

- 新增5项导航回归，连同既有前端全量共148 passed / 22.63秒；lint通过。
- 默认Turbopack生产构建及TypeScript通过；客户端隔离检查覆盖88个静态资源。
- 暂停已核实cwd的原预览supervisor后构建，完成即通过原Terminal入口恢复；未同时运行
  build与dev，未清库、重建schema或更改模型凭据。
- 本地Playwright只读访问现有隔离API，在1280×720及390×844分别验证两个分类并排、
  当前高亮、双向跳转、直接刷新、单一main和主标题；共8次页面状态检查通过。
  页面宽度分别为1280/390，无脚本、控制台或HTTP错误，无模型调用及写请求。
- kimi-webbridge扩展仍未连接，因此没有把本地浏览器结果称为扩展验收。
- 实际查看桌面审核策略和手机模型页截图；证据目录为
  `/Users/mac/.antigravity_cockpit/instances/codex/243a413f411aa795/visualizations/2026/09/10/01a08b4e-f9cc-7c43-b914-7daa71d279ac/settings-navigation-20260913.AAR7jF`。

本批没有修改后端业务，也未重跑main、付费模型或导入端到端链路。模型用途的操作手册
作为后续独立文档批次补充，不将导航修正宣称为模型配置交互已全面重设计。

#### 操作手册交付

导航已提交为 `384b4ba`。独立补充 `docs/guides/模型服务中心使用手册.md`，并在根README
文档入口和既有迁移运维指南建立链接。手册按真实按钮顺序覆盖服务商接入、向量及LLM草稿、
测试/启用、备用授权、在线试算、正式导入、监控与灰色按钮，不编造页面不存在的控件。

对照前后端特别核实：向量模型/维度固定；服务商连接及换Key探测也是固定向量能力，
不能据失败推断聊天模型不可用；候选可能比active旧；试算不授予启用资格；换服务商配置
不会改写冻结用途/任务；审核配置不等于自动审核业务接入。当前预览为假模型并保留撤销等
故障案例，手册明确标出，不指导补真实Key或绕过准入。

Markdown解析、24个标题及9个链接目标检查通过；模型常量与手册描述一致，新增文档入口
和diff检查通过。本批只有文档改动，沿用上一批148项前端测试和构建结果，没有重复运行
后端全量或调用真实模型。已记录的交互限制作为后续产品改进依据，本次没有声称一并修复。
