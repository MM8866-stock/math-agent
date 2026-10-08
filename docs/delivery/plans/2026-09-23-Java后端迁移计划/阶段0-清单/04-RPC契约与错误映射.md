# RPC 契约与错误映射

> **2026-10-08 口径更正（技术参考）**：本文件是 **2026-09-29 的 RPC 设计草案**。文中「18 个业务方法」「拟建/未创建 `.proto`」反映当时状态；**协议实际为 16 个方法**（唯一生成源 `contracts/python_capabilities/v1/python_capabilities.proto`，包 `mathagent.python_capabilities.v1`、服务 `PythonCapabilitiesV1`），且已实现运行。**现行方法、身份、presence、网关错误码与限额契约以[执行入口](../README.md) §4.1 为准**；本文件的**错误映射 57 行表、字段 presence 规则、文件传输与日志口径仍是现行技术参考**。旧 R18/C24 卡不得充当现行任务清单。

- **日期**：2026-09-29
- **状态（历史：2026-09-29）**：阶段 0 方法边界、身份、文件与错误策略已定稿；当时 `.proto`、两端适配层及应用代码生成/运行均未实现。
- **关联计划**：[Java/Python 双实现建设与维护计划](../../2026-09-23-Java后端迁移计划.md)、[阶段 0 清单](README.md)
- **核对起点**：`e5dce68`

登记 Java → Python 的拟建 gRPC 契约：方法、消息、身份、文件传输、错误映射、版本与非幂等策略。方法只覆盖 Python 专属能力（单元 R），不提供通用 HTTP 转发。涉及的 HTTP 入口见 [01-接口盘点与双实现归属.md](01-接口盘点与双实现归属.md)。

> **方法数对照**：下文按当时设计列 **18** 个（17 导入＋1 动态裁图），是**历史设计口径**。现行 proto **实际 16** 个方法，见[执行入口](../README.md) §4.1。

## 范围、归属与现状

本表是**设计契约，不是可调用的 RPC**。按[01](01-接口盘点与双实现归属.md)的能力归属，17 个 R 导入入口（`imports-01`～`14`、`16`～`18`）及 `reviews-13` 动态裁图各用一个专用方法，共 **18** 个；`imports-15/19/20/21/22` 为已存字节的 A 授权读取，不经 Python RPC。路径省略共同 `/api/v1`；HTTP 状态、MIME 和同源 `polling_url` 由 Java 适配保留。不得把目录或 URL 前缀当归属。

- **走 R**：导入列表/详情/识别选项、控制、删除、PDF 提交、发现批次、区域详情/保存/确认/重开、动态原页渲染（`imports-01`～`14`、`16`～`18`）；以及 `reviews-13` 从已确认 PNG 动态裁图并提交。导入阶段内的向量/去重/LLM 仍在 R 管线，非前端通用 RPC。
- **不走 R**：A/B/C 独立能力及 `imports-15/19/20/21/22`、`reviews-10/11/12`、`qfigures-01` 的已存文件读取由 Java 自行授权、核归属/摘要/大小并安全打开；动态渲染 `imports-14` 才走 R。禁止通用 HTTP Forward/Proxy；若后续发现某 GET 动态生成，应先更新 01 归属与契约，不能擅自代理。
- Python 现有 HTTP 层对 `UploadFile`、`Form/Query`、`Response`、`Depends`、`db.run_sync` 和提交后派发的处理分别见 `imports.py:180-230,233-288,444-559`；拟建 `backend/app/rpc/` 需复用 `services/imports/`，将鉴权、字段校验、响应与派发适配抽出共用，不得复制业务事务或把 HTTP handler 当 RPC 代理。共享 `.proto` 拟放 `contracts/python_capabilities/v1/python_capabilities.proto`，Java 客户端拟在 `backend-java/` integration 层（计划 §4.2），**均未在本清单内创建**。

## 方法清单（proto3 设计；18 个业务方法）

`身份`：U = Python 验证原 JWT；O = U 且按原服务判定任务/批次创建者或管理员；A = 管理员。查询仍遵循各自对象可见性，不一概按 O 收紧。只读方法允许在总预算内有限重试；所有写入、删除、上传及控制方法**不自动重放**。表中 deadline 为目标初值（单次 RPC 而非后台任务时限），非文件响应目标上限 2 MiB，区域详情 8 MiB，流式文件按源上限和单块 1 MiB 检查；上线前须以固定样本与实际大小核验，不得截断为成功。

| 方法（`PythonCapabilitiesV1`） | HTTP 能力 ID、方法和路径 | 请求要点 | 响应要点 | 身份 | 幂等/自动重试 | deadline 建议 | 备注 |
|---|---|---|---|---|---|---|---|
| `ListImportJobs` | imports-01 GET `/imports` | `status/source/title` 可选，`page=1,page_size=20` | `items,total,page,page_size`，顺序不变 | U | 读/可 | 5s | `queries.py:14-29`，1≤page_size≤100 |
| `GetRecognitionOptions` | imports-02 GET `/imports/recognition-options` | 空消息 | 模型/识别路径可用性投影 | U | 读/可 | 5s | `imports.py:123-132`，仍由 Python 模型配置计算 |
| `GetImportJob` | imports-03 GET `/imports/{job_id}` | UUID `job_id` | 状态/阶段/进度、错误、时间、阶段状态等 | U | 读/可 | 5s | `queries.py:32-44` 的可见性 |
| `CancelImportJob` | imports-04 POST `/imports/{job_id}/cancel` | UUID `job_id` | 更新后 job 详情 | O | 状态控制/否 | 10s | `control.py:31-48`；显式取消，已有终态返回原任务 |
| `RetryImportJob` | imports-05 POST `/imports/{job_id}/retry` | UUID `job_id` | job 详情；Java 返回 202 | O | 非幂等/否 | 15s | `control.py:51-83` 递增 retry_count；提交后派发 |
| `ReprocessImportJob` | imports-06 POST `/imports/{job_id}/reprocess` | `mode,source_job_id?,markdown_artifact_id?,pipeline_version?` | 新 job 详情；Java 返回 202 | A（服务内） | 非幂等/否 | 15s | `reprocessing.py:98-180`；不能按旧 job ID 盲重放 |
| `DeleteImportJob` | imports-07 DELETE `/imports/{job_id}` | UUID `job_id` | `summary.to_dict()` | A | 破坏性/否 | 30s | `deletion.py` 的数据库/资产清理副作用 |
| `DeleteImportJobResult` | imports-08 DELETE `/import-jobs/{job_id}/result` | UUID `job_id` | `summary.to_dict()` | A | 破坏性/否 | 30s | 结果删除非整个任务删除；`imports.py:170-177` |
| `SubmitLocalPdf`（client stream） | imports-09 POST `/imports/file` | 首帧元数据与文件名/MIME，后续有界 PDF 块 | `duplicate,batch_id,paper_id,job_id,paper_title,job_status,polling_url`；重复 200，新增 202 | U | 非幂等/否 | 120s | `imports.py:180-230`、`files.py:223-290`；不能重放完整上传 |
| `CreateZjwDiscoveryBatch` | imports-10 POST `/imports/zjw-batches` | `urls` 字符串或数组、subject/auto_paginate/受限预算、识别与审核模式 | batch 状态、计数、reason、polling_url、dispatch_pending；202 | U | 非幂等/否 | 15s | `imports.py:39-101,233-288`；派发失败仍返回待派发 |
| `GetZjwDiscoveryBatch` | imports-11 GET `/imports/batches/{batch_id}` | UUID `batch_id` | batch 状态与计数 | O | 读/可 | 5s | `imports.py:291-304`，不可见按 404 |
| `CancelZjwDiscovery` | imports-12 POST `/imports/batches/{batch_id}/cancel-discovery` | UUID `batch_id` | batch 状态、`cancel_requested` | O | 状态控制/否 | 10s | `imports.py:307-397`；终态为冲突，不吞掉 |
| `GetImportRegions` | imports-13 GET `/imports/{job_id}/regions` | UUID `job_id` | 修订、schema_version、诊断、questions、预览 URLs 等原投影 | O | 读/可 | 10s | `region_review.py:31-68`；v2 按流程分支 |
| `RenderImportPagePreview`（server stream） | imports-14 GET `/imports/{job_id}/pages/{page_no}/preview` | `job_id,page_no,source_sha256?` | 有界 PNG 块/MIME | O | 只读但计算昂贵/有界可 | 30s | `region_review.py:71-79`；动态渲染，非静态 A |
| `SaveImportRegions` | imports-16 PUT `/imports/{job_id}/regions` | `expected_revision,manifest` | 新版完整区域详情 | O | 修订写入/否 | 60s | `region_review.py:109-159` 可能裁图/产物落盘 |
| `ConfirmImportRegions` | imports-17 POST `/imports/{job_id}/regions/confirm` | `expected_revision,accepted_warnings,evidence_hash?,page_reviewed?,accepted_warning_reasons?,bundle_hashes?,confirmation_mode` | `confirmed,dispatched,revision` 等分支响应 | O | 控制/否 | 30s | `imports.py:427-436,505-530`；提交后派发 |
| `ReopenImportRegions` | imports-18 POST `/imports/{job_id}/regions/reopen` | `expected_revision` | 区域状态投影 | O | 控制/否 | 15s | `region_review.py:230-236`，仅特定流程 |
| `SupplementCandidateFigure` | reviews-13 POST `/question-candidates/{candidate_id}/figures` | `candidate_id,version,source_part_id,rect,reason,bundle_hash` | 新增配图结果 | O | 非幂等/否 | 30s | 从确认材料动态裁图、存文件/产物并提交；失败不得自动重放 |

提交类 deadline 是单次接入/事务或文件接收的预算，**不是任务运行时限**；限额建议需与文件类型、实际渲染耗时和现有 HTTP 行为作样本验收后锁定。流式 RPC 的每块 ≤ 1 MiB、累计 ≤ 当前 PDF 上限（输入）或对应产物限额（输出），以计数器和 deadline 双限流；超过边界返回非 OK 错误，不截断为成功。`MAX_ASSET_BYTES=8 MiB` 并非所有源 PDF 的上限（`limits.py:4,10`）。若 v2 区域投影超过 8 MiB，先测量和商定分页/上限，不能静默截断。

## 消息字段、presence 与草案

字段对照（现有 HTTP 定义：`imports.py:39-107,109-197,421-443,455-605`；job 投影：`queries.py:42-44`；batch 投影：`imports.py:400-418`）：

| HTTP 字段 | RPC 表示与缺失/null 规则 |
|---|---|
| `job_id,batch_id,paper_id,source_job_id,markdown_artifact_id` | UUID 规范字符串（`uuid.UUID` 解析），必填缺失/空/非法拒绝；可空 ID 用 oneof `value/null_value` 加外层字段 presence，省略与 JSON `null` 区分，响应 nullable ID 同理。 |
| `created_at,started_at,finished_at` 及区域/批次中时间 | `google.protobuf.Timestamp` 转带时区的 HTTP ISO 时间；响应 nullable 时间用显式 presence/null，不能让 epoch 或零值表示缺失；保留实际 HTTP 编码格式待固定样本核对。 |
| `status,stage,job_status,recognition_mode,pipeline_version,review_mode,confirmation_mode,reason,source` | 对照原字符串枚举值而非数字序数；`review_mode=manual/automatic`、`confirmation_mode=individual/bulk`（`imports.py:57,436`），非法值拒绝；未知未来值不能默认为第一个枚举，`stage` 可为 null（`queries.py:44`）。 |
| `urls`、`accepted_warnings`、`page_reviewed`、`accepted_warning_reasons`、`bundle_hashes`、`manifest` | `urls` oneof 原多行字符串/非空数组，禁止折叠空项（`imports.py:48-68`）；`accepted_warnings` 缺省 `[]` 但显式 null 无效（`:431`），空数组与缺省经 HTTP 默认后可同值；`page_reviewed` 为 null/bool/整数数组，`accepted_warning_reasons` 为 null/dict/list，后两者不能用裸 repeated 表示 null；`manifest` 必填 JSON object，`bundle_hashes` 可空 map 另设 presence，不将缺省 map 误读为空对象。 |
| `page,page_size,page_no,part,revision,expected_revision,exam_year,max_pages,max_new_papers,request_interval_*` | 使用显式 optional/oneof；`page=1,page_size=20,part=0` 等缺省仅在缺失时应用；显式 0/负数按 HTTP Query/Form/模型校验；`expected_revision≥1` 必填，`revision≥1` 可缺，`exam_year` 可空且 0 是合法值（`imports.py:113-115,189,423-429,456-479`）。 |
| `auto_paginate,cancel_requested,dispatch_pending,duplicate,confirmed,dispatched,question.reviewed` | true/false 显式值与缺失分开：仅 `auto_paginate` 缺省 true（`imports.py:50`）；输出 false 必须编码为 false 而不是“未给出”。 |
| `paper_title,stage,grade,semester,region,exam_type,recognition_mode,pipeline_version,source_sha256,bundle_hash,evidence_hash` | HTTP multipart/query/JSON 各有不同的缺省/null 规则：`paper_title` 等 Form(None)、`source_sha256` Query(None)、reprocess JSON `null` 可表示无值；RPC 保留 `missing/null/value`，Java 按原入口校验后转换，Python 服务只收到语义化结果；空串绝非缺失，hash 校验 64 字符（`imports.py:184-196,455-479,549-603`）。 |
| `items/questions/diagnostics/stage_states/manifest` 与 `error.details` | 列表保序，`items=[]` ≠ 字段未加载；嵌套 JSON 以受上限约束的 `google.protobuf.Value/Struct` 过渡（保留 JSON null/array/object），固定 canonical HTTP 投影测试后逐字段类型化；不得把 JSON `null` 写成字符串 `"null"`。 |

规则：proto3 标量有“缺失”语义时用 `optional`，可为 null 再用 `oneof`；重复字段/map 用包裹 message 表示缺失与空集合。Java/Python 显式保留 HTTP null/false/0 与缺失区别，校验 400/422 须按样本确认。以下草案仅示意字段语义，**未创建 `.proto` 文件，也未列全 18 个方法的消息**。

```proto
// 草案，未创建文件；其余 RPC 按上表分别命名、分别定义请求/响应。
syntax = "proto3";
package mathagent.python_capabilities.v1;
import "google/protobuf/struct.proto";
import "google/protobuf/timestamp.proto";
service PythonCapabilitiesV1 {
  rpc ListImportJobs(ListImportJobsRequest) returns (ListImportJobsResponse);
  rpc GetImportJob(JobKey) returns (ImportJobView);
  rpc SubmitLocalPdf(stream LocalPdfUploadFrame) returns (LocalPdfSubmission);
  rpc CreateZjwDiscoveryBatch(CreateZjwBatchRequest) returns (ZjwBatchView);
  rpc SaveImportRegions(SaveRegionsRequest) returns (RegionView);
  rpc SupplementCandidateFigure(SupplementFigureRequest) returns (SupplementFigureView);
}
```

```proto
// 草案，未创建文件；Header 仅第一帧，后续仅 data；两端限总量/顺序。
message NullableString { oneof state { string value = 1; google.protobuf.NullValue null_value = 2; } }
message NullableInt { oneof state { int32 value = 1; google.protobuf.NullValue null_value = 2; } }
message LocalPdfMetadata {
  optional NullableString paper_title = 1; // 外层缺失、内层 null/具体值
  optional string subject = 2; optional NullableInt exam_year = 3;
  optional NullableString stage = 4; optional NullableString grade = 5;
  optional NullableString semester = 6; optional NullableString region = 7;
  optional NullableString exam_type = 8; optional NullableString recognition_mode = 9;
  optional NullableString pipeline_version = 10; optional string review_mode = 11;
}
message UploadHeader { string filename = 1; string mime_type = 2; LocalPdfMetadata metadata = 3; }
message LocalPdfUploadFrame { oneof frame { UploadHeader header = 1; bytes data = 2; } }
message LocalPdfSubmission {
  bool duplicate = 1; string batch_id = 2; string paper_id = 3;
  string job_id = 4; string paper_title = 5; string job_status = 6;
  string polling_url = 7; // Java HTTP 保持 200/202 差异
}
```

```proto
// 草案，未创建文件；嵌套异构字段须用 Value 保留 null/数组/对象。
message JobKey { string job_id = 1; }
message ListImportJobsRequest {
  optional string status = 1; optional string source = 2; optional string title = 3;
  optional int32 page = 4; optional int32 page_size = 5;
}
message ImportJobView {
  string id = 1; string batch_id = 2; string paper_id = 3; string status = 4;
  optional NullableString stage = 5; optional google.protobuf.Timestamp created_at = 6;
  optional google.protobuf.Timestamp started_at = 7;
  optional google.protobuf.Timestamp finished_at = 8;
  google.protobuf.Struct stage_states = 9;
  optional string error_code = 10; // 需细分 JSON null 与缺失时包裹 presence
}
message ListImportJobsResponse { repeated ImportJobView items = 1; int64 total = 2; int32 page = 3; int32 page_size = 4; }
message SaveRegionsRequest { string job_id = 1; int32 expected_revision = 2; google.protobuf.Struct manifest = 3; }
message RegionView { string job_id = 1; int32 revision = 2; google.protobuf.Struct projection = 3; }
message SupplementFigureRequest { string candidate_id = 1; int32 version = 2; string source_part_id = 3; google.protobuf.Struct rect = 4; string reason = 5; string bundle_hash = 6; }
message SupplementFigureView { google.protobuf.Struct projection = 1; }
```

## 身份、地址、文件与日志

- 用户触发的每个 RPC（含查询、流上传/读取、取消）在 gRPC metadata 的 `authorization` 传**原始 `Bearer <JWT>`**，Java 不伪造 `user_id`/`role`；Python 先用 `security.py:160-184` 的 `jwt.decode(..., JWT_SECRET, algorithms=[JWT_ALGORITHM], require exp)` 检签、算法白名单和过期，再按 `dependencies.py:60-95,98-145` 解析 UUID/角色并执行管理员/创建者/对象可见性检查。缺/坏/过期 token 为 `INVALID_TOKEN`，权限为 `PERMISSION_DENIED`，不可见批次按已有 404；`imports.py:160-175` 的管理员与 `reprocessing.py:98` 的服务内管理员检查均不得遗漏。`AUTH_BYPASS_FOR_TEST` 仅是 `dependencies.py:16-37,113-116` 的非生产无头测试旁路，**禁止用于 RPC 验收或代替鉴权**；JWT 不写 proto 字段、日志或错误详情。
- 单机目标 Python gRPC `PYTHON_RPC_BIND=127.0.0.1:18002`、Java 客户端 `PYTHON_RPC_TARGET=127.0.0.1:18002`；配置名与监听目前**未实现**。只允许受信部署配置指定目标，禁止由用户 URL、文件名或 header 决定。不得公网监听；跨主机需要另行批准 TLS、双方服务身份与网络白名单，原 JWT 仅是用户身份，不能充当服务身份。
- 文件输入（`imports-09`）：分块背压、首帧唯一 header、空块/重复 header/无 header/总量越界立即失败；建议每块 ≤ `files.py:20` 的 1 MiB、总量 ≤ `pdf_admission.py:42-48` 的 `min(MAX_FILE_SIZE_MB,100 MiB)`，禁止 Java/Python 一次性聚合整文件。Python 以适配的受限文件流复用 `files.py:223-290`：清理文件名；只收 `.pdf` 和声明 `application/pdf`（`:40-50`）；安全目录 `O_NOFOLLOW`/独占暂存写入（`:53-89`）；逐块计数、SHA256、`%PDF` 文件头（`:248-268`）；完整 EOF/trailer/xref、非修复 PDF、逐页可渲染及加密/页数/像素/产物限制（`:124-153`、`pdf_admission.py:51-89`）；**暂存→校验→提升资产→数据库提交/失败清理**（`submission.py:481-526`，`files.py:188-220,276-290`），重复命中须清理暂存（`submission.py:408-427`）。不可提前提升未验文件或丢掉失败清理；文件名、MIME 声明与真实结构都要核对。
- 文件输出仅针对动态 `imports-14`：Python 授权后有界流式传输，Java 在成功 HTTP 响应前验证累计大小、类型和摘要；超限/损坏不可交付半个成功文件。`imports-15/19/20/21/22` 等 A 静态读取由 Java 从固定共享 storage 根目录安全打开并重新核身份、对象/产物引用、MIME、大小和摘要；禁止任意路径、`..`、符号链接逃逸及先 `resolve()` 后普通打开。共享盘布局/授权接口未验证前不得启用 Java 的这些 A 入口。
- 日志只记 request_id、job_id/batch_id、RPC 方法、HTTP 入口、Java 适配方/Python 执行方、transport/业务 code、耗时与大小（`errors.py:249-265` 的 request_id、`imports.py:142-157,228-229` 的任务 ID 与派发）；贯穿 metadata 且禁止客户端任意覆写服务生成的关联 ID。**不记录 JWT、供应商密钥、上传正文、未脱敏响应或带凭据采集 URL**（`imports.py:243-248` 已拒绝敏感查询）；启用 metadata/错误详情脱敏与大小限制。

## 错误映射（业务 code 与 gRPC transport code 分层）

以下 **57 行**按 `backend/app/utils/errors.py:10-99,103-161` 的枚举与实际 HTTP 映射逐项登记；`R 同步`指上述 HTTP→RPC 调用及直接下沉服务可抛（举证见括号），`任务/待核对`仅表示 R 异步任务可能记录或尚未证实经同步 RPC 抛出，**不将 worker 任务失败误报为 RPC transport 失败**。相同 transport code 可以对应不同 HTTP 状态；Java 先读已验证的业务详情中的 `code` 并按此表原 HTTP 状态映射，绝不只凭 transport code 推断 413/415/422/429/502 等。`message`/可选结构化 `details` 原样保留在有大小和脱敏上限的 gRPC error details（如 `google.rpc.Status.details` 内的版本化业务详情）；metadata 仅放有界 request_id/业务 code 索引，不能放大详情。Java 返回 `{ "error": { "code":…, "message":…, "request_id":…[, "details":…] } }`，缺失 details 不强加 null（`errors.py:230-268`），request_id 用入口关联值。

| ErrorCode（业务 code 原值） | 原 HTTP | gRPC transport code | R 同步可达性/依据 |
|---|---:|---|---|
| VALIDATION_ERROR | 400 | INVALID_ARGUMENT | 是：`imports.py:245-248`、`region_review.py:115-128` |
| MISSING_FIELD | 400 | INVALID_ARGUMENT | 待核对：`errors.py:20` 有定义；未见上述 R 服务显式抛出 |
| INVALID_TOKEN | 401 | UNAUTHENTICATED | 是：`dependencies.py:118-132`、`security.py:173-184` |
| ACCESS_DENIED | 403 | PERMISSION_DENIED | 待核对：`errors.py:26` 有定义；未见 R 入口直接抛出 |
| PERMISSION_DENIED | 403 | PERMISSION_DENIED | 是：`region_review.py:264-274`、`control.py:86-99` |
| RESOURCE_NOT_FOUND | 404 | NOT_FOUND | 是：`imports.py:299-304`、`queries.py:32-39` |
| VERSION_CONFLICT | 409 | ABORTED | 是：`region_review.py:118-119,200-201` |
| DUPLICATE_PUBLISH | 409 | ALREADY_EXISTS | 待核对：非本表 R 同步入口（`errors.py:34`） |
| IDEMPOTENCY_CONFLICT | 409 | FAILED_PRECONDITION | 是：`imports.py:334-338,388-395`、`reprocessing.py:115` |
| RESULT_IS_CURRENT | 409 | FAILED_PRECONDITION | 是：`deletion.py:380` |
| RESOURCE_IN_USE | 409 | FAILED_PRECONDITION | 是：`deletion.py:62-68` |
| CONFIG_DISABLED | 409 | FAILED_PRECONDITION | 待核对：`errors.py:38`；R 同步入口未确认 |
| SNAPSHOT_EXPIRED | 409 | FAILED_PRECONDITION | 待核对：`errors.py:39`；R 同步入口未确认 |
| PUBLICATION_SNAPSHOT_STALE | 409 | ABORTED | 待核对：`errors.py:40`；R 同步入口未确认 |
| LLM_SPLIT_UNAVAILABLE | 409 | FAILED_PRECONDITION | 任务/待核对：`services/imports/stages/split.py`，非同步返回未确认 |
| SPLIT_BUDGET_EXHAUSTED | 409 | RESOURCE_EXHAUSTED | 任务/待核对：`services/imports/stages/split.py`，非同步返回未确认 |
| SPLIT_RUNTIME_EXHAUSTED | 409 | RESOURCE_EXHAUSTED | 任务/待核对：`services/imports/stages/split.py`，非同步返回未确认 |
| SPLIT_ATTEMPTS_EXHAUSTED | 409 | RESOURCE_EXHAUSTED | 任务/待核对：`services/imports/stages/split.py`，非同步返回未确认 |
| FILE_TOO_LARGE | 413 | RESOURCE_EXHAUSTED | 是：`files.py:248-259` |
| UNSUPPORTED_FORMAT | 415 | INVALID_ARGUMENT | 是：`files.py:40-45` |
| MIME_MISMATCH | 415 | INVALID_ARGUMENT | 是：`files.py:46-50` |
| INVALID_FILE | 415 | INVALID_ARGUMENT | 是：`files.py:124-153,264-268` |
| PAGE_LIMIT_EXCEEDED | 422 | OUT_OF_RANGE | 待核对：`errors.py:55`；入场页数现用 PDF_ADMISSION_REJECTED |
| PDF_ADMISSION_REJECTED | 422 | FAILED_PRECONDITION | 是：`pdf_admission.py:51-89` |
| BINDING_FAILED | 422 | FAILED_PRECONDITION | 待核对：`errors.py:57`；R 同步入口未确认 |
| PURPOSE_READ_ONLY | 422 | FAILED_PRECONDITION | 待核对：`errors.py:58`；R 同步入口未确认 |
| MODEL_NOT_CONFIGURED | 422 | FAILED_PRECONDITION | 是：`recognition.py:180-208`（调用路径须联测） |
| RECOGNITION_MODEL_UNAVAILABLE | 422 | FAILED_PRECONDITION | 是：`region_review.py:211-218` |
| SPLIT_MODEL_UNAVAILABLE | 422 | FAILED_PRECONDITION | 待核对：`errors.py:61`；R 同步入口未确认 |
| EMBEDDING_NAMESPACE_QUARANTINED | 503 | UNAVAILABLE | 待核对：`errors.py:62,134`；R 同步入口未确认 |
| TASK_NOT_RETRYABLE | 422 | FAILED_PRECONDITION | 是：`control.py:51-56`、`reprocessing.py:126-137` |
| DRAFT_NOT_PUBLISHABLE | 422 | FAILED_PRECONDITION | 待核对：`errors.py:64`；独立候选审核 B，非本表方法 |
| SPLIT_NOT_ALLOWED | 422 | FAILED_PRECONDITION | 任务/待核对：`errors.py:65`；R 同步入口未确认 |
| UNSUPPORTED_SPLIT_STRATEGY | 422 | INVALID_ARGUMENT | 任务/待核对：`errors.py:66`；R 同步入口未确认 |
| ZJW_CONTEXT_AMBIGUOUS | 422 | FAILED_PRECONDITION | 任务/待核对：`errors.py:67`；R 同步入口未确认 |
| ZJW_SPLIT_LOW_CONFIDENCE | 422 | FAILED_PRECONDITION | 任务/待核对：`errors.py:68`；R 同步入口未确认 |
| RATE_LIMITED | 429 | RESOURCE_EXHAUSTED | 待核对：`errors.py:71`；R 同步入口未确认 |
| UPSTREAM_ERROR | 502 | UNAVAILABLE | 任务/待核对：`errors.py:74`；R 同步入口未确认 |
| OUTPUT_TRUNCATED | 502 | DATA_LOSS | 任务/待核对：`errors.py:75`；R 同步入口未确认 |
| INTERNAL_ERROR | 500 | INTERNAL | 是：`imports.py:219-226,280-287` |
| STORAGE_CLEANUP_FAILED | 500 | INTERNAL | 是：`submission.py:408-415` |
| LLM_SCHEMA_INVALID | 500 | INTERNAL | 任务/待核对：`errors.py:80`；R 同步入口未确认 |
| ZJW_COLLECT_FAILED | 500 | INTERNAL | 任务/待核对：`errors.py:81`；批次 worker 结果，不等于提交失败 |
| ZJW_PARSE_FAILED | 500 | INTERNAL | 任务/待核对：`errors.py:82`；批次 worker 结果 |
| ZJW_ASSET_FAILED | 500 | INTERNAL | 任务/待核对：`errors.py:83`；批次 worker 结果 |
| ZJW_RENDER_FAILED | 500 | INTERNAL | 任务/待核对：`errors.py:84`；批次 worker 结果 |
| ZJW_SPLIT_FAILED | 500 | INTERNAL | 任务/待核对：`errors.py:85`；批次 worker 结果 |
| ZJW_DRAFT_FAILED | 500 | INTERNAL | 任务/待核对：`errors.py:86`；批次 worker 结果 |
| LLM_SERVICE_UNAVAILABLE | 503 | UNAVAILABLE | 任务/待核对：`errors.py:89`；R 同步入口未确认 |
| OCR_SERVICE_UNAVAILABLE | 503 | UNAVAILABLE | 任务/待核对：`errors.py:90`；R 同步入口未确认 |
| ZJW_MINERU_FAILED | 503 | UNAVAILABLE | 任务/待核对：`errors.py:91`；批次 worker 结果 |
| CONFIG_UNAVAILABLE | 503 | UNAVAILABLE | 待核对：`errors.py:92`；R 同步入口未确认 |
| DIAGNOSTIC_DEPENDENCY_UNAVAILABLE | 503 | UNAVAILABLE | 待核对：`errors.py:93`；R 同步入口未确认 |
| CALL_TELEMETRY_UNAVAILABLE | 503 | UNAVAILABLE | 待核对：`errors.py:94`；R 同步入口未确认 |
| SPLIT_DEPENDENCY_UNAVAILABLE | 503 | UNAVAILABLE | 任务/待核对：`errors.py:95,122`；R 同步入口未确认 |
| PARSE_TIMEOUT | 504 | DEADLINE_EXCEEDED | 任务/待核对：`errors.py:98`；R 同步入口未确认 |
| UPSTREAM_TIMEOUT | 504 | DEADLINE_EXCEEDED | 任务/待核对：`errors.py:99`；R 同步入口未确认 |

错误路径（目标契约，未运行 RPC）：Python `BusinessError` 转成版本化业务 `code/message/details` 后，Java 必须**校验详情**再按原 HTTP 状态构造 `{ "error": { "code":…, "message":…, "request_id":…[, "details":…] } }`；transport code 仅分类，不代替业务 code。无合法业务详情的 `UNAVAILABLE`、`DEADLINE_EXCEEDED`、`CANCELLED` 或损坏详情都是 transport 失败，不得伪造成功。目标新增网关错误 `RPC_UNAVAILABLE`（503）、`RPC_TIMEOUT`（504）、`RPC_CANCELLED`（503）、`RPC_PROTOCOL_ERROR`（502），只附安全固定 message/request_id，不转发内部地址/metadata；两端接入时先纳入共同错误契约及 HTTP 样本，再允许 Java 模式接流量。这些**不是现有 Python `ErrorCode` 值**。框架请求 422 错误体另按 HTTP 样本验收。

## 超时、重试、任务与版本

- 每类 deadline/响应限额见方法表；所有 read 的有限重试须在整个 HTTP 请求预算内、仅对 `UNAVAILABLE`/断连等瞬时故障、不可跨越身份/版本快照误回旧结果。`SaveImportRegions`、`ConfirmImportRegions`、批次/上传/重试/reprocess/删除等即使 gRPC 断开、超时也不自动重放；读回已知 job/batch、预期修订或使用**另行设计并持久去重的幂等键**确认结果。现有本地 PDF SHA256 重复检测仍会建立 skip batch/job（`submission.py:137-192,408-427`），不是重发安全的幂等键；ZJW `create_zjw_batch` 每次新建批次（`:606-660`）；retry 递增计数（`control.py:74-83`）。连接关闭/HTTP 客户端放弃不等于取消后台任务；只经 `CancelImportJob`、`CancelZjwDiscovery` 显式控制，前端同源 polling URL 持续可用（`imports.py:142-157,307-397,400-418`）。流上传在**提交前**失败清理暂存；提交后的派发失败/未确认通过任务 ID/状态核查而非重复提交（`imports.py:227-229,266-288`）。
- RPC 包 `mathagent.python_capabilities.v1`、服务 `PythonCapabilitiesV1` 与 HTTP `/api/v1` 独立版本化；共享 `.proto` 为唯一生成源。目标生成组合固定为 Java `grpc-java/protoc-gen-grpc-java 1.73.0`、`protobuf-java/protoc 4.31.1`，Python 3.14 侧 `grpcio/grpcio-tools 1.80.0`、`protobuf 6.31.1`；当前仅 scratch 单消息 wire/代码生成通过，尚未入应用锁。兼容新增字段优先，删字段 reserve 名/号，破坏性 presence/错误/方法语义变更必须双方同升并用旧新交叉样本与回切验证；Alembic revision 单独登记，不充当 RPC 版本。

## 待实现与待核对

- **未实现产物**：`contracts/python_capabilities/v1/python_capabilities.proto`、Python gRPC 入口与共用服务适配、Java R 客户端与 A 静态文件安全读取、双端代码生成/依赖、身份/内部监听、错误映射及断连/回切测试。此清单不是可调用接口；A 静态文件不可因 RPC 草案跳过 Java 实现。
- **后续实施验收**：真实 HTTP 的时间/null/默认值和 FastAPI 422 错误体、v2 区域投影大小、响应限额/deadline、R 同步错误调用链、共享 storage 安全读取、RPC 断连清理及上述网关错误码均需两端固定样本核验。至少覆盖普通/管理员/越权、超时提交不重发、截断上传清理、无效 PDF、过期 revision、错误详情还原与越界路径；未完成不得切 Java 模式。
