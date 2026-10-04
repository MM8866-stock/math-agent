# 导入 RPC 契约新增字段与 stage1-rpc-v2 验证

- 日期：2026-10-04。
- 状态：把 Python 新增字段 `recognition_evaluation` 纳入冻结 RPC 契约并复验；`stage1-rpc-v2` 经人工批准后两端 compare 通过。旧 `stage1-rpc-v1` 作为历史保留。
- 关联：[S1-05 验证记录](./2026-10-04-S1-05只读R真实链路与失败映射验证.md)、[阶段1实施计划](../plans/2026-09-23-Java后端迁移计划/2026-09-29-阶段1-Java基座与最小RPC实施计划.md)。
- 读回基线：用户提交 `f1f6d46717a2aed64256bd7d084a090869b9bd02`（“临时双路识别对照（简版）评估链路与对比页”）。

## 冲突与裁决

- 该提交让 `backend/app/services/imports/queries.py:_serialize` 多出第 20 个键 `recognition_evaluation`（`inputs.get(...) is True`，始终存在），因此 `GET /api/v1/imports` 的 HTTP 响应变了。
- proto 无该字段，`backend/app/rpc/codec.py` 的 `job_to_wire` 是严格字段投影 → 抛 `RPC_JOB_FIELDS`，`rpc-tests` 的 `PythonCapabilitiesIT`/`RpcAuthIT` 曾出现 7 失败 3 错误（与数据库账号无关：用两个账号直连读回，`import_jobs`/`import_batches`/`papers`/`audit_events` 行数一致）。
- 已批准的 `stage1-rpc-v1` 两份基线不含该键，重新录制会 `FIELD_EXTRA`。用户在 PI-Desktop 会话经 asktool 选择：**把该字段纳入冻结契约**，重录候选并重新人工批准，旧基线原样保留为历史。

## 契约扩展与漂移守卫

- `contracts/python_capabilities/v1/python_capabilities.proto`：新增 `optional bool recognition_evaluation = 20;`（explicit presence）；descriptor SHA-256 `bfed5344d94acea0ba9bb8cfb0babce59932c6f9e1d5c8dccd469d3a673a435d`。
- `backend/app/rpc/codec.py`：`BOOLEANS` 集合纳入该字段，`job_to_wire` 按 presence 写线（false 也显式带 presence，探针实测 `HasField=true`、`a00100`）。
- `backend-java/.../RpcProjection.java`：按 presence 读回；`PythonCapabilitiesTest` 字段数 19→20，`RpcPresenceTest` 增 `recognition_evaluation,a00100`，黄金样本 `stage1_presence.json` 增 `evaluation-false`。
- **漂移守卫**：`tools/migration_parity/tests/test_rpc_job_field_parity.py` 断言 `_serialize` 的键集合 == proto `ImportJobView` 字段集合，并校验字段号唯一/正数、bool 必须 `optional`；另在 `backend/tests/test_rpc_contract.py` 加运行时集合断言。反例实证（scratch `prove_rpc_field_guard_red.py`）：去掉 proto 新字段 → `_serialize 多出 ['recognition_evaluation']`；反向缺一 → `proto 多出 [...]`；把 `optional` 降级 → `PROTO_BOOL_WITHOUT_PRESENCE`。

## 验证

| 检查 | 实际结果 |
|---|---|
| 工具 unittest | **439 项 OK**（基线 436） |
| Ruff（`tools/`、`backend/app/rpc/`、`scripts/`） | All checks passed |
| 默认 Java `verify` | **69 项 / 0 失败 / 0 错误 / 0 跳过**，BUILD SUCCESS（基线 67；`RpcPresenceTest` 17→19） |
| `generate-rpc.sh --write/--check` | `RPC_GENERATION_OK`，descriptor `bfed5344…`，两端生成物一致 |
| `rpc-tests` 真实 IT | **29 项 / 0 失败 / 0 错误 / 0 跳过**（PythonCapabilitiesIT 19 + RpcAuthIT 10）；`rpc_evidence` calls 29/3、sessions 24/3、http 10/9；`log_scan` 3 文件 0 命中；`destroy` 后 0 资源 |
| v2 录制与自检 | record 与全新 out selfcheck 均 `PASS:2`、0 DIFF/ERROR/INCONCLUSIVE/SKIP |
| v2 两端 compare | Python scope `PASS:2`；Java `R-import-list-001`、`R-import-detail-001` 均 `status=PASS`、`issue_count=0`、`completed_steps=1`（证据 `parent-s105v2-compare-*/summary.json`） |

## 人工批准

- 用户经 asktool 明确批准两份 v2 候选（原文：“批准这两份 stage1-rpc-v2 候选（false），继续 Java compare 和后续任务”），审批时间 `2026-10-03T23:40:23.746360+00:00`。
- 发布只改 `state`/`approval`：`recordings/approved/stage1-rpc-v2/R-import-list-001.json` SHA `d1a3435744ad27fe15478f0f4a04e091c4e32779ba43d9bbb49383ad2cea281d`、`R-import-detail-001.json` SHA `85cb023c2414292004eb4490d9adacfbe15ff5ceafeac7cbd47e2c023fad6b37`。
- `stage1-rpc-v1` 两份（`e9509250…`、`273628311…`）、`stage1-read-v1` 三份、`0036_question_figure_role/` 与顶层 0035 十份均未改动（发布前后 SHA 一致）。

## 边界与未完成

- 基线响应里 `recognition_evaluation` 为 `false`（样本 `stage_inputs` 未含该键）；`true` 的 presence 语义由黄金字节与 IT 覆盖，不在基线内。
- 本报告只覆盖该字段与 v2 修订；S2-01.3 及之后的阶段2 任务未开始。
- 未执行 Git 写操作；未访问日常数据库/题库、未迁移日常 schema、未切 Java 日常模式、未 prune。
- 另注（非本任务改动）：`ruff check backend/app/` 现有 2 处违规位于用户并行新增文件（`services/imports/recognition_eval.py:290` E731、`services/zjw/question_fetch.py:211` 未用变量），未修改。