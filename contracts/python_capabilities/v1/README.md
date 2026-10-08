# PythonCapabilitiesV1（S1-04）

唯一源：`contracts/python_capabilities/v1/python_capabilities.proto`；package
`mathagent.python_capabilities.v1`，service `PythonCapabilitiesV1`。
当前注册 **16 个方法**，与 `python_capabilities.proto` 的 `service PythonCapabilitiesV1`
逐条对应，按事务语义分两类（分类依据是**实现是否取锁**，不是「有没有改数据」）：

- **只读**（走 `SET TRANSACTION READ ONLY` 的 `read_session`，退出即回滚）：
  `ListImportJobs` / `GetImportJob` / `GetImportBatch` / `ListImportBatches` /
  `GetImportPagePreview`。
- **写入**（走 `write_session`，Python 侧自行校验原用户身份与对象权限）：
  `SubmitZjwBatch` / `CancelImportDiscovery` / `StartImportBatch` / `ResumeImportBatch` /
  `CancelImportBatchExecution` / `RetryImportBatchItem` / `CancelImportJob` / `RetryImportJob` /
  `ReprocessImportJob` / `DeleteImportJob` / `GetRecognitionOptions`。
  `GetRecognitionOptions` 本身不写库，但它会冻结向量绑定快照并对 `model_bindings` 做
  `SELECT ... FOR UPDATE`，只读事务里会直接报错，因此归入写入一类。
  **非幂等**（响应丢失后客户端不得自动重放）：`SubmitZjwBatch`、`ReprocessImportJob`、
  `RetryImportJob`；批次执行控制 `StartImportBatch` / `ResumeImportBatch` /
  `CancelImportBatchExecution` / `RetryImportBatchItem` 与 HTTP 入口共用同一份
  `batch_execution` 实现，事务边界一致：先落库，再由 best-effort 的 `try_advance` 推进。

仍不包含通用转发、上传、区域确认或识别实验方法；proto 也不接收调用方角色、密钥或转发目标，
角色只从原 Bearer 令牌解析。

## 生成与版本

```bash
# 使用已按 requirements-dev.txt 配置的 Python 3.14 解释器；脚本从不安装依赖。
# 可显式指定 RPC_PYTHON；临时依赖目录通过 PYTHONPATH（不改生成代码）提供。
export JAVA_HOME=/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home
export PATH="$JAVA_HOME/bin:$HOME/Tools/apache-maven-3.9.9/bin:$PATH"
export TMPDIR="$PI_SCRATCH_DIR" PYTHONDONTWRITEBYTECODE=1
./scripts/generate-rpc.sh --write
./scripts/generate-rpc.sh --check
```

- Python `grpcio/grpcio-tools 1.80.0`、`protobuf 6.31.1`；脚本逐包核实精确版本。
- Java `grpc-{protobuf,stub,netty-shaded}` / `protoc-gen-grpc-java 1.73.0`，
  `protobuf-java/protoc 4.31.1`，protobuf plugin 0.6.1、OS plugin 1.7.1。
- Python 生成目录 `backend/python_capabilities/v1/`，Python import 根为 `backend/`；
  Java 生成目录 `backend-java/target/generated-sources/protobuf/{java,grpc-java}`。
  两者均由编译器生成，禁止手改。
- `--check` 在全新 scratch 生成两遍 Python，比较字节确定性，实际导入消息/stub，
  Maven 在 scratch 生成并编译 Java，比较含依赖的 descriptor（按文件名排序，去 source_code_info），
  再比对仓库 Python 生成物。`--write` 只复制上述生成目录，不写 proto、不改类。
- 规范化 descriptor 的 SHA-256 由 `--check` 现场重算并比对仓库生成物，**以脚本实际输出为准**；
  历史记录值 `c9685fe8c9c6662649871bd1262f2946b1890638230031721da0b42b04190dd3` 只对应
  5 方法时期的 proto，方法增补后已不再是当前值。
- 生成物必须与 proto 逐字节一致：`--check` 在 `247074d3` 之后一度失败 —— 那次「批量注释补充」
  给 `python_capabilities_pb2_grpc.py` 手加了中文 docstring，而该文件由编译器生成；
  后续 `--write` 已复原，现在 `--check` 通过。**不要再手改生成文件。**
- requirements 从 `.in` 经 pip-compile 生成；本次生成工具为 scratch pip-tools 7.5.3 / pip 25.3，
  pip 26.2.1 缺少其使用的内部接口，不使用该不兼容组合。

## Presence 与投影

`ImportJobView` 完整对应 `services/imports/queries.py::_serialize` 的 20 字段。
字段集合由 `tools/migration_parity/tests/test_rpc_job_field_parity.py` 逐键守卫：
任一侧多一个或少一个键即失败，并打印两侧差异（Python 运行时的同一对照在
`backend/tests/test_rpc_contract.py::test_complete_original_query_projection_and_defaults`），
不再等到 `job_to_wire` 抛 `RPC_JOB_FIELDS`。
UUID 为规范字符串；可空 ID/string/time 用外层 message presence + 内层 value/null。
未设置内层状态的 wrapper 非法。时间是 Timestamp，HTTP 投影为 UTC ISO（`+00:00`，保留微秒）；
Python datetime 无时区或入站 Timestamp 不能精确表示为微秒时拒绝，不静默舍入。
标量均保留显式 0/false/空串（`recognition_evaluation` 为 `optional bool`：false 也带 presence）；list 的 items wrapper 区分缺失与空数组。
page/page_size 仅缺失时应用 1/20；显式 0/负数及 page_size>100 拒绝。
HTTP 原生请求 422 仍由 HTTP 参数校验负责，RPC 的非法调用不伪造为原生 HTTP 错误体。

`stage_states` / `details` 的有界 JSON 过渡使用 `JsonValue`：

- 通常用 `google.protobuf.Value`，JSON null、bool、数组、对象不折叠。
- 遇到任意绝对值大于 `2^53-1` 的整数，**整个值**改用 `canonical_json` UTF-8 bytes，
  不先经 double；对象键排序、无多余空白、Unicode 不转义。Java 应直接用 Jackson 树/BigInteger，
  不能经 `Map<String,Double>` 或 `Value.number_value` 再恢复。
- 深度≤32、节点≤10000、UTF-8 JSON≤256 KiB；拒绝非有限数字、重复键、无 encoding；
  非文件 RPC 响应≤2 MiB，超限失败而非截断。

黄金样本 `backend/tests/rpc_fixtures/stage1_presence.json` 的 `wire_hex` 是固定 wire 字节，
由 Python 与 Java 原生生成消息分别读回；覆盖 missing/null/空串/false/0/空数组/中文/epoch/
null-time/微秒/9007199254740993（int64 与 JSON）与 `recognition_evaluation=false`（`a00100`）。Python 另测完整原查询投影与
`pipeline_version=legacy_markdown`、`review_mode=manual` 缺省；默认值仍来自原查询，codec 不填造字段。

## 身份、服务与边界

`app.auth.identity.decode_identity(token: str) -> Identity` 复用原 JWT 签名/算法/exp 校验，
保持 UUID 与缺角色默认为 user。`app.api.dependencies` 兼容导出同一个 Identity/UserRole；
原 HTTP 测试旁路留在 HTTP，RPC 没有旁路。metadata 只收原 Bearer，重复/空/伪角色/伪用户拒绝，
上限 16 KiB、64 项。proto 不包含用户 ID、角色或 JWT 参数。

入口 `python -m app.rpc.server` **必须显式启动**；默认 `127.0.0.1:18002`，仅允许
127.0.0.1 / ::1 数字回环地址。不得将此明文入口暴露公网或当作跨机服务认证。
认证在创建 DB session 前；查询复用原可见性，不一概收紧为本人。
只读 session 执行 `SET TRANSACTION READ ONLY` 并在关闭时回滚，不 commit/flush/DML/派发 Celery。
总处理预算最多 5 秒，取消传播并释放 session；SIGTERM/SIGINT 触发 5 秒优雅停止。
取消连接不等于取消导入任务。不改日常启动脚本，不自动启动本服务。

## 错误

trailing metadata `mathagent-error-bin`：`BusinessErrorDetail(version=1,code,message,details?,request_id)`，
最大 8 KiB；request_id 为 null 或有界安全标识符，HTTP 入口生成值优先，proto 不带 http_status。
按阶段 0 `04-RPC契约与错误映射.md` 的 57 码矩阵校验 code/transport 一致性。
未知版本/码/字段、损坏/超限、伪 http_status、未审定 message/details 均 fail closed。
当前只保留已审定读方法可达的安全 message（包括原未发布材料 403）；未知/内部 message 不透传。
结构化 details 当前仅接收审定字段白名单；新增 RPC 方法必须同时补其安全详情样本，不可直接放开上游任意对象。

批次读/写方法（`GetImportBatch`、`ListImportBatches`、`SubmitZjwBatch`、`CancelImportDiscovery`
及批次执行控制 `StartImportBatch` / `ResumeImportBatch` / `CancelImportBatchExecution` /
`RetryImportBatchItem`）的可见性与写路径都复用 HTTP 的同一实现（`services/imports/batches.py`）：
读路径创建者或管理员可见、其余一律 404；取消发现区分 403（非创建者/管理员）与 404（不存在）。
**文案白名单与终态前缀规则必须三处同步** ——
Python `app/rpc/errors.py`、Java `RpcErrorMapper`、工具侧 `test_java_contract`；
漏掉任何一处，404/403 会被 fail closed 成 502。终态文案形如
`Discovery is already terminal: <status>`，无法整串白名单，因此只放行该前缀加已知状态后缀。

**Java 入口先按 FastAPI 的字段级形状校验提交请求**（422），RPC 侧只做同一组约束的兜底
（`VALIDATION_ERROR` → 400）。这与 `list_parameters` 的口径一致：原生 422 由 HTTP 入口拥有。

| 无合法业务详情 | HTTP | 稳定码 |
|---|---:|---|
| UNAVAILABLE | 503 | RPC_UNAVAILABLE |
| DEADLINE_EXCEEDED | 504 | RPC_TIMEOUT |
| CANCELLED | 503 | RPC_CANCELLED |
| 损坏/不兼容/其它 transport | 502 | RPC_PROTOCOL_ERROR |

四码 Python HTTP 映射与前端固定中文一起交付；前端不透传原 message/details，request_id 可 null/省略，
默认提示只说“尚未确认操作结果”，不暗示直接重试或已经回滚。
