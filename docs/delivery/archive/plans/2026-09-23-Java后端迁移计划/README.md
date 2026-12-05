# Java 主后端后续实施入口

- **修订日期**：2026-10-08（本轮为文档整合，无新业务复测；源码基准 `5dc6748a`、V6 隔离结论不变）。
- **范围唯一来源**：[Java 主后端单次切换计划](../2026-09-23-Java后端迁移计划.md)。本文件承载已完成与剩余依赖、当前实现入口与必要契约、流程与验证命令；总计划只管目标、分工、保留与暂缓、单次切换边界。
- **当前进度事实源**：[现阶段收尾与隔离验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md)。验收计数、SHA、V2→V6 过程表只在该报告维护，本文件与总计划不复制。
- **切换点**：前端 `next.config.ts` 的 rewrite 目标 `BACKEND_INTERNAL_URL` 指向 Java(18001)。这是**接线参数**，不是「完整上线只改一个变量」——切换是部署动作（停旧服务、起 Java），也不承诺无损随时回滚（见总计划 §5）。**`worker`/`beat` 必须继续运行**——组卷网发现与逐题 LLM 这些保留的 R 能力仍由 Python Celery 执行，Java 不消费这些任务。
- **文档导航**：本目录下 [阶段4 未来窗口实施计划](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md)（J4 现行步骤）、[阶段0-清单](阶段0-清单/README.md)（技术参考：接口/结构/任务/版本/样本，8 份原位保留；其中 01/04/06 的清单表是**历史设计口径**，现行范围以本文件为准）。

## 0. 本轮边界与历史导航

用户最新指令取代此前「只修文档」的限制：**先完成现阶段收尾，后续 main 合并完成后再更新基线**。

- 当前收尾在迁移实现起点推进：补保留批次 HTTP/RPC 缺口、修复已证实的回归，验证模型成功路径、用量窗口/分桶与已授权维护任务，并在专属隔离资源复验现有矩阵。**冻结版本现阶段收尾已完成**：V5 登记矩阵与补取消成功后的 V6 完整复验均全绿，源码已本地提交 `5dc6748a`；见[现阶段收尾与隔离验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md)。这不等于 main 后续整合、新基线或正式切换完成。
- **本轮不追逐或合并 main 的新增提交**，不迁移新元数据/识别/UI 能力，不把这些新功能纳入当前已验收声明。main 领先本工作树的提交数只是 2026-10-08 快照，不是现行结论，也不构成整合授权。
- **基线暂缓**：不重录候选、不修改或批准 `approved/*.json`；旧 `0037` 对 `0038` 的版本差异如实保留。待 main 后续合并完成、整体版本与范围固定后，再更新并按既有审批规则处理基线。
- 日常数据库、Redis、文件存储不作为破坏性测试资源；不修日常 Redis AOF，不启停日常服务，**正式切换与目标环境演练本轮不执行**。已有一次切换授权保留，不能据此提前切入尚未完成合并的版本。
- 真实登录身份验收继续暂缓；不要求真实模型单价；真实外部站点/模型调用仍遵守既有授权边界。本地替身、跨期夹具与隔离维护角色可用于当前收尾，不产生真实外部计费。

**历史导航**：旧的阶段1、阶段2、阶段3、阶段5 四份独立计划已按本次整合将适用事实并入本文件（各自独有契约见 §4），原文按 manifest 移除，不再作为可编辑事实源。旧「阶段1/2/3 全范围放行、阶段5 长期双维护」条款不覆盖现行范围。阶段4 计划压缩为未来窗口实施计划（见本目录同名文件），仍原位保留。

## 1. 当前应当做什么

**冻结版本的三个收尾切片与隔离复验已完成；当前只整合文档，基线和正式切换等待后续版本固定。** 后续按[阶段4现行计划](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md)推进：

| J4 工作项 | 状态 |
|---|---|
| 备份与恢复验证 | **已完成**：在专属隔离 runtime 上执行，迁移版本与关键表计数一致，见[原始输出](../../reports/evidence/2026-10-06-J4-备份恢复验证/backup-restore.txt) |
| 保留业务隔离集成矩阵 | **已完成（冻结版本）**：整矩阵复跑全绿，35 步全 rc0；计数与构建身份见[现阶段收尾与隔离验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md) |
| 前端切换机制 | **已实测（仅接线层面）**：`BACKEND_INTERNAL_URL=http://127.0.0.1:18001 npm run build` 产出的 rewrite 指向 Java，客户端 bundle 不含该地址；并修好只查 Python 默认目标的泄漏守卫 |
| 停机演练 | 隔离资源上已做一版；目标环境真实停机未执行——**且当前不具备条件**：跑着的 uvicorn/next-server 不归 `app-services.sh` 管（pid 文件是旧的），stop 停不掉、start 会抢已占端口，需先核对归属，见[操作说明](../../reports/2026-10-06-J4-切换操作说明（待执行）.md) §2.3 |
| 部署步骤与操作说明 | 已起草：[J4 切换操作说明（待执行）](../../reports/2026-10-06-J4-切换操作说明（待执行）.md) |
| 正式切换 | **未执行**，已获一次性授权，待停机窗口；本轮仍称「冻结版本现阶段收尾通过」，不等于整体目标完成（main 稳定后整合与新基线仍待做） |

切换本身是部署参数（`BACKEND_INTERNAL_URL` 指向 Java），不是前端代码改动。

### 1.1 三个保留阶段的已完成与剩余依赖

| 阶段 | 已完成（实现与隔离证据） | 剩余依赖 |
|---|---|---|
| J2：保留业务收口 | 题库/试卷管理、适用候选审核。J2-1 核查、J2-2 资产/删除收口、J2-3 组卷网候选写路径均有隔离证据（`PaperDeletionIT`、`ZjwCandidateReviewIT`、`CandidateReviewIT` 等，计数见[收尾验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md)） | **S2-09 七 scope 汇总 compare 未做**（需人工批准基线）；`reviews-09` source-comparison 的完整区域材料包仍留待扩展 |
| J3：模型与组卷网闭环 | Java 管理配置/用量费用，组卷网逐题经 Python 执行并由 Java 审核入库。J3-1 17 条路由全部交付（另有 Fernet、出站准入/解析、受控出站传输三块前置）；J3-2 4 条路由交付；J3-3 计划点名的 RPC 入口全部交付、五个验收缺口关闭；合并后新增 5 条保留批次入口已接入 Java/RPC | 五条 HTTP 出站成功路径与 `today`/`7d`/`30d`/月分桶已由 `ModelProviderSuccessIT`、`ModelUsageWindowsIT` 覆盖（`activate` 为独立状态切换，由 `ModelBindingActivationIT` 覆盖）；**目标环境维护角色的真实执行仍待做**；`stage2-models*` 的 parity 基线仍待人工批准 |
| J4：集成验收与一次切换 | 备份恢复验证通过、部署步骤已起草、前端切换机制实测、隔离集成矩阵冻结版本全绿 | **目标环境停机演练与正式切换未执行**；main 稳定后整合与新基线仍待做 |

原「阶段5 长期双维护」计划已并入本文件 §5，不再是第四个必做阶段。远期功能不拆实施任务，不预建基础设施。

### 1.2 当前实现入口（源码事实源）

| 能力组 | Java 实现入口（现行） | Python 对照（事实源） |
|---|---|---|
| 试卷/题目查询、编辑、删除 | `backend-java/.../api/{PaperController,QuestionController}.java`、`application/{PaperService,PaperEditService,QuestionQueryService,QuestionEditService,QuestionDeletionService,PaperDeletionService}.java` | `backend/app/services/papers/`、`backend/app/services/questions/` |
| 审核读取/写入、批量、策略 | `application/{ReviewQueryService,CandidateReviewService,BatchReviewService,ReviewPolicyService}.java`、`domain/ReviewVisibility.java` | `backend/app/api/reviews.py`、`backend/app/services/questions/{review,source_review,publishing}.py`、`backend/app/services/settings/review_policy.py` |
| 静态资产安全读取 | `application/AssetAccessService.java`、`integration/storage/{AuthorizedAsset,OpenedAsset,AuthorizedAssetReader}.java`、`api/AssetController.java` | `backend/app/api/{papers,question_figures,reviews,imports}.py` 的既有读取分支 |
| 模型中心（提供方/绑定/定价/用量） | `application/{ModelProvider*,ModelBinding*,ModelPrice,ModelUsage}Service.java`、`integration/`（Fernet、受控出站） | `backend/app/services/settings/{model_providers,model_bindings,secrets,model_usage}.py`、`backend/app/clients/provider_gateway.py` |
| 导入读/写与批次 | `api/{ImportReadController,ImportWriteController}.java`、`integration/python/{PythonCapabilitiesClient,RpcErrorMapper,RpcCallContext}.java` | `backend/app/services/imports/{queries,control,reprocessing,deletion,submission}.py`、`backend/app/services/zjw/` |

隔离 IT 类按能力分散在 `backend-java/src/test/java/com/mathagent/backend/{api,application,integration}/`；runner 白名单与夹具映射由 `tools/migration_parity/test_java_contract.py` 登记，未登记的新 IT 不会被运行。

### 1.3 前端 `/imports` 调用的覆盖情况

以 `frontend/src/lib/api/imports.ts` 的 **HTTP 方法 + 请求模板** 为口径，共 **26 处调用模板**：Java 已有映射 **18**，暂缓管线 **7**，既有死调用 **1**。

| 分类 | 数量 | 说明 |
|---|---:|---|
| Java 已有映射 | 18 | 导入列表/详情/取消/重试/重处理/删除、批次提交/详情/取消发现/列表/开始/继续/取消执行、条目重试、识别选项、原页预览、已有区域预览、bundle 资产读取 |
| 已暂缓管线 | 7 | 上传 1；区域 GET/PUT/确认/重开 4；识别实验读取/评价写入 2。不补范围外未完成工作 |
| 既有死调用 | 1 | `GET /imports/split-options`；Python 也没有对应路由，不作为迁移新增缺口 |

新增 5 条在 Python 与前端已存在，**现已接入 Java**：`ImportReadController` 的 `GET /imports/batches`、`ImportWriteController` 的 `start`/`resume`/`cancel-execution`/`batch-items/{item_id}/retry`。它们属保留的组卷网两阶段批次链路，运行层覆盖见[现阶段收尾与隔离验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md)。逐条源码映射核对依据属历史过程，已随旧核对单整合移除，不再单列。

### 1.4 已固定的排查入口（后续复用，别再从头摸）

- **RPC 502 三个来源**：`RpcErrorMapper.map` 的 catch（会打印）、`PythonCapabilitiesClient.call` 的通用 catch（会打印）、以及 **transport 兜底分支（什么都不打印）**。三处都没有堆栈，就说明是「Python 侧未捕获异常 + 无 trailer」→ Java 落到兜底分支。Python RPC 服务的完整 traceback 在 `rpc-faults/rpc-<fault>.log`。
- **fail-closed 白名单三处必须同步**：`app/rpc/errors.py` 的 `SAFE_READ_MESSAGES`、`RpcErrorMapper.SAFE_MESSAGES`、`test_java_contract.SAFE_MESSAGES`；动态文案（如 `Discovery is already terminal: <status>`）走终态前缀规则。被拒文案的 `RPC_MESSAGE_REJECTED` 打印已常驻 `errors.py`，`Docker.call` 的失败诊断也已常驻。
- **只读/写入会话的分类看实现是否取锁**，不是有没有改数据：`SELECT ... FOR UPDATE` 在只读事务里会被 PostgreSQL 直接拒绝（`GetRecognitionOptions` 就因此移入写入会话）。
- **IT 类不能按「同一夹具」随意合并成一次 run**：一次 run 只装一次夹具，而 `QuestionDeletionIT` 会删掉 Q1、`PaperEditIT` 会改试卷标题，同一次 run 里后跑的 `QuestionReadIT`/`QuestionQueriesIT` 仍按原夹具断言 → 红。**按实际可共存的 IT 集分组**，会破坏夹具的类单独跑；这是测试分组约束，不是产品缺陷。
- **隔离 runtime 运维陷阱**：每次 `create` 按源码内容构建新镜像（约 1.7 GB/个），攒满会写满 Docker 磁盘，表现为 `pg` 容器 `initdb: No space left on device`，而 runner 只报 `TEST_DOCKER_PG_NOT_READY`。处置：删除**未被任何容器占用**的 `mathagent-s1-test:*` 镜像，不 `docker system prune`、不动卷。

## 2. 复用已有交付，不重做、不冒充新验收

| 既有工作 | 新范围处理 |
|---|---|
| Java 基座、鉴权/JPA/错误、两个 R 读 RPC | 复用；历史阶段1验收记录已并入本文件与[收尾验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md)，不再单列报告 |
| 查询、审核读取、编辑及已有基线 | 已完成且验证通过的实现保留，包括已有相似查询，不主动停用；保留代码不等于承诺切换后完整可用 |
| 普通候选、批量审核、策略 | 保留已有实现和局部隔离证据；补保留业务缺口与组卷网候选契约验证，仅实际解耦时补无向量场景，不把旧绿灯冒充新范围完成 |
| 单题删除、试卷批删与历史结果删除 | 复用；引用保护随 J2 交付 |
| 模型中心、用量与费用、组卷网 RPC | 逐切片实现已交付并有隔离证据；适用边界见 §1.1、§1.2 |
| 标准 PDF/题图/候选图与区域材料工作 | 静态资产与区域材料已有成果均保留，只暂停范围外未完成工作；未提交改动由原会话交接，不删除或混入本次提交 |
| 旧 A26/B12 全覆盖与四项向量异步依赖 | 替换为 J2 的保留业务验收；不再等待向量刷新和全部区域入口 |
| 旧 S3/S4/S5 全范围 | 以本文件与阶段4为准；不要求 C24/六任务/R18、双向切换和长期双维护全部完成 |

当前源码比阶段0的 80 接口清单多出识别实验、来源图、用量与定价等入口。**80 入口是历史基准，不是当前完成率**；各入口的完成度、本期支持范围及真实阻塞以 §1.2 与[收尾验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md)为准，不另造第二份永久清单，也不用端点比例作为业务完成率。

## 3. 执行与提交规则

1. 一次推进一个能独立验收的切片，依次写断言、实现、复测、检查最终 diff、记录实际证据并提交，不长期堆“代码完成但未对照”的半成品。
2. 正式范围只引用总计划；新增产品选择、费用策略或数据语义不能由实现者猜测。下一切片开始时才补齐它需要的精确契约，不重新铺开整套大计划。对已完成且验证通过的部分仅复用证据及必要回归，不重复实现；每项依赖修改须列具体失败证据和最小影响范围，无阻塞不改代码。不统一停用暂缓功能，也不承诺其切换后完整可用。
3. 旧基线不直接改写为新行为。新范围引起的必要契约变化记录原因；相关新候选基线须人工审阅批准，暂停能力不用补齐 parity。
4. 权限/持久化/费用/复杂并发实际改动按项目约定最多一轮范围明确的独立评审；修复具体问题后复测，不因阶段名称增加评审轮数。
5. 证据放 `docs/delivery/reports/`，原始日志和临时脚本放会话 scratch；报告写明 revision、夹具、命令、计数、未运行层级。
6. 不改日常 `.env`，不使用日常 PostgreSQL/Redis/storage 跑破坏性样本，不 prune；不提交并行会话的业务代码/夹具。
7. 此次文档整合不授权新增业务实现或提前部署；后续实施按已确认范围推进，正式切换另落实具体窗口。代码交付所要求的主工作树正常重启不等于 Java 切换。

## 4. 必要契约（不随旧计划删除而丢失）

以下是从被整合的四份旧阶段计划中抽取的**现行适用契约**；它们是复用/实施时必须遵守的接口、数据模型与固定样本事实，与本文件共存续。

### 4.1 RPC 协议与方法边界

- **协议实际 16 个方法**（`contracts/python_capabilities/v1/python_capabilities.proto`，唯一生成源；包 `mathagent.python_capabilities.v1`、服务 `PythonCapabilitiesV1`）。阶段0-清单 04 的 18 方法是**历史设计**（17 导入 + 1 动态裁图），不是现行待办；**已停止的旧 R18/C24 卡不得充当现行任务清单**。
- 16 方法：读取入口 `ListImportJobs`、`GetImportJob`、`GetImportBatch`、`GetRecognitionOptions`、`GetImportPagePreview`；写入入口 `SubmitZjwBatch`、`CancelImportDiscovery`、`CancelImportJob`、`RetryImportJob`、`ReprocessImportJob`、`DeleteImportJob`；批次入口 `ListImportBatches`、`StartImportBatch`、`ResumeImportBatch`、`CancelImportBatchExecution`、`RetryImportBatchItem`。这是业务入口分类，不是事务分类；`GetRecognitionOptions` 因内部取行锁使用写入会话，完整会话归属以[契约 README](../../../../../contracts/python_capabilities/v1/README.md)为准。
- **身份**：Java 在 gRPC metadata 传**原始 `Bearer <JWT>`**，Python 独立验签、算法白名单、过期与对象权限；禁止用 user_id/role 替代 JWT，禁止 `AUTH_BYPASS_FOR_TEST` 用于验收。
- **presence**：proto3 标量有“缺失”语义时用 `optional`，可为 null 再用 `oneof`；重复字段/map 用包裹 message 表示缺失与空集合。`missing`/`null`/`false`/`0`/空集合必须与缺省区分（如 `exam_year=0`、`auto_paginate=false`、`page_reviewed` 的 null/bool/整数数组、`bundle_hashes` 的 missing/null/map）；集合保序，JSON `null` 不得写成字符串 `"null"`。
- **网关错误码**（非现有 Python `ErrorCode`）：`RPC_UNAVAILABLE`/503、`RPC_TIMEOUT`/504、`RPC_CANCELLED`/503、`RPC_PROTOCOL_ERROR`/502；只附安全固定 message/request_id，不转发内部地址/metadata。业务 code 按阶段0-清单 04 的 57 行表还原原 HTTP 状态；缺失 details 不强加 `null`。
- **不自动重放**：所有写入、删除、上传、控制方法即使 gRPC 断开/超时也不自动重放；连接关闭/客户端放弃不等于取消后台任务，只经 `CancelImportJob`/`CancelImportDiscovery` 显式控制。现有 PDF SHA 去重不是幂等键。
- **限额**：非文件响应 2 MiB、区域详情 8 MiB、流式每块 ≤ 1 MiB、上传总量 ≤ `min(MAX_FILE_SIZE_MB, 100 MiB)`；`MAX_ASSET_BYTES=8 MiB` 不是所有源 PDF 上限。超限返回非 OK，不截断为成功。
- 完整历史设计（18 方法消息草案、错误映射 57 行表、文件/日志口径）见[阶段0-清单 04](阶段0-清单/04-RPC契约与错误映射.md)（**历史设计口径**）；**现行协议以 proto 文件 + 本 §4.1 的 16 方法为准**。

### 4.2 组卷网候选 bundle 复用契约（原阶段2 独有，勿丢）

Java 审核读路径要能处理组卷网候选，复用下列事实（对照 `backend/app/services/zjw/question_llm.py` 与 `backend/app/services/questions/source_review.py`）：

- **bundle 形状**：`job.stage_outputs.zjw_questions.questions[question_key].bundle` 含 `source_type='zjw_question'`、`question_key`、`question_no`、`answer_state`、`solution_state`、`figure_assets`、`parts`；且 `bundle_hash == zjw_bundle_hash(bundle)`。
- **`zjw_bundle_hash`**（`question_llm.py:283-292`）是这些字段的规范 JSON 摘要：`source_type`/`question_key`/`question_no`/`answer_state`/`solution_state`/`figure_assets`（各取 `{figure_id, source_part_id, sha256, kind}`）、`parts`（各取 `{image_sha256, part_id, role}`）；有 `figure_contract` 时并入。
- **片段与 MinerU 不同**：`_part()`（`:295-296`）产出 `{part_id, role, page_no: None, rect: None, image_sha256, kind}` —— `page_no`/`rect` 必须为 **None**；`role` 限 `{question, shared, answer, solution, answer_solution}`；`kind` 为 `question_render`（role=question）或 `answer_render`。候选侧 `split_evidence` 需 `materials.image_sha256` 等于 `[part.image_sha256 …]`，否则 `load_current_bundle` 的 zjw 分支（`source_review.py:389-403`）直接判冲突。
- **`read_zjw_part_bytes`**（`question_llm.py:570-597`）按 `part.image_artifact_id` 取 `processing_artifacts` 行，要求 `artifact_type == 'zjw_question_image'`（配图是 `question_figure`）、`import_job_id == job.id`，且其 `metadata` 的 **`question_key` / `part_id` / `bundle_hash` 三字段**与 bundle 一致；再核 `sha256(实读字节) == part.image_sha256 == artifact.checksum == file.sha256`，并要 PNG 魔数。**夹具必须为每个片段建一行文件 + 一行 `zjw_question_image` 产物**，产物 metadata 带那三个字段——只写 bundle 不建产物会在这里失败。
- **不得复用 MinerU 夹具冒充**：`source_review.py:64-67` 把 ZJW 归入 mineru 类候选，但两者 bundle 结构与校验链不同。

### 4.3 ModelProviderResponse 与模型接口契约（原阶段3 独有，勿丢）

- **`ModelProviderResponse` 字段**（`backend/app/schemas/settings.py:380-397`）：`id`、`name`、`provider_type`、`api_url`、`enabled`、`has_api_key`、`key_mask`、`connection_status`（可空）、`last_connection_tested_at`（可空）、`version`、`created_at`、`updated_at`、`api_style`、`models`、`header_names`、`header_masks`。
- **密钥不回传**：响应**不含明文密钥**，只给 `key_mask`、`has_api_key` 与 `header_masks`；这是 J3-1 验收里「密钥不回传」那条的落点。嵌套 `ModelProviderModelResponse`（`:212-219`）另加只在响应出现的 `input_price`/`output_price`/`price_updated_at`（改价走专用接口，服务商更新不接受这两个字段）。
- **Fernet 是前置不是验收项**：连只读的 `GET /settings/model-providers` 都绕不开解密（`to_provider_response` 先 `decrypt_provider_headers`）。格式为 `version(0x80) ‖ timestamp(8) ‖ IV(16) ‖ ciphertext ‖ HMAC(32)`、全部 base64url，密钥为 base64url 的 32 字节（前 16 签名、后 16 加密）；密钥轮换先当前键、`InvalidToken` 时依次试历史键并标 `needs_rotation=True`；掩码规则与 Python `mask_secret` 一致；失败语义为 `ModelSecretConfigurationError` / `ModelSecretDecryptionError`。
- **新增接口响应/错误/状态契约**：`GET /settings/model-providers` 按 `created_at,id` 升序；`DELETE .../{id}` 与 `POST .../disable` 的 204/200 与版本/引用保护；`POST /settings/model-providers/probe` **不落库**；`POST .../{id}/test` 返回 `{status, latency_ms, tested_at, version, probe_kind, purpose, model_name, failure_reason}`（**不是** provider 响应）；`PATCH .../{id}` 探测失败**早返回且不应用拟改字段**（「测试失败不覆盖有效配置」）。完整逐条 6/7 步契约已在整合前记录于旧阶段3 §J3-1，现行以 `backend/app/services/settings/model_providers.py` 源码与 `ModelProvider*IT` 为准。
- **出站边界现状（2026-10-08 更正）**：模型服务公网/https:443 限制已由 `a91a29db` 按用户指示移除（`ProviderTargets.normalizePublicUrl`/`ProviderTargetResolver` 与 Python `provider_targets.py` 同步），**组卷网 `safe_http` 路径未改**；HTTPS 标准信任库与主机名校验保留，自签证书仍过不了。不要再按旧「必须 https、端口只能 443、拒 localhost/私网」口径当现行硬限制。

### 4.4 运行模式与任务角色（技术参考，非本期必做）

- 单套 Java 主 API + Python R 执行进程；**不建设双主业务入口、运行时 owner/epoch、自动接管或随时回切**。目标队列 `python-r`/`python-c`，指标维护在 `model-metrics-maintenance`；Java 模式 Python worker 只消费 `python-r`，Java 不消费 Celery。
- 现行端口：前端同源 8000（Python 现用、Java 建设期 18001）、Python gRPC 回环 18002、web 3000。切换由部署动作替换 8000 的监听者；前端 `BACKEND_INTERNAL_URL` 构建期生效，改环境变量后重启不算切换。
- 服务脚本现状：`scripts/app-services.sh` 只有 `start|stop|restart|status|logs` 与 `api worker beat web`，**无模式参数**；`restart` 不等于 Java 切换。旧阶段0-清单 06 的共享模式控制表/回切流程**停止执行**，不再作为待办。

### 4.5 版本与隔离样本（技术参考）

- 版本锁定：JDK 21、Maven 3.9.9、Spring Boot 3.5.6 / Hibernate 6.6、Java gRPC 1.73.0 / protobuf 4.31.1、Python 3.14 侧 grpcio/grpcio-tools 1.80.0 / protobuf 6.31.1。完整矩阵与核实方式见[阶段0-清单 05](阶段0-清单/05-版本矩阵与验证计划.md)。
- 隔离口径：专属 Compose、随机 project/环境 ID、0600 专用凭据、`questionbank_parity` 独立库与卷、回环 18000、`AUTH_BYPASS_FOR_TEST=0`；`init → build → prepare-case → 执行 → status → destroy`，一次性票据 5 分钟；反例故意改动必须判 DIFF，`claims_full_dual=false` 恒成立。命令正文以 [工具 README](../../../../../tools/migration_parity/README.md) 为准。

## 5. 本期结束与后续维护边界（原阶段5 适用内容）

- J4 完成一次正式切换并取得保留业务证据后，本期结束。保留必要的操作指南、实际测试记录和普通回归检查，不再追加「双端共同功能演练」「双向兼容矩阵」「长期双实现全量覆盖」作为交付条件。
- 切换后默认维护方式：Java 为主维护保留的 A/B/C；Python 维护保留的 R 及其内部依赖。新功能不再默认写两遍。Alembic、gRPC 和共享业务数据的必要兼容继续维护，但不是承诺旧 Python 主后端永久可回切。
- 已完成且验证通过的实现保留，不重做、不主动停用；部分完成的保留成果，范围外剩余部分不补齐。已有测试/parity 按需要复用，不为暂缓项补全新门禁，也不删除历史证据制造通过；保留代码不等于承诺切换后完整可用。
- 计划改写不授权卸载 Python、删除原件、删表、清向量或清理其他会话工作树。
- **后置事项：需要时再立项**。相似检索/向量、暂缓识别管线的未完成部分，以及自动接管/回切、独立元数据分支的新增建设，按后续实际需要单独确认；不将其已有成果视为待删除或必须关闭。这里不预建控制表、RPC、任务、兼容层或详细任务列表，也不把它们当作 J2/J3/J4 的隐藏依赖；仅真实阻塞按总计划做最小处理。

## 6. 共用验证入口（将来实施时执行）

以下均是待运行的验证命令，不是本次文档改写的通过记录。先按[工具 README](../../../../../tools/migration_parity/README.md)和[联调指南](../../../../guides/前后端联调测试指南.md)准备专属环境；新 IT 必须先在 runner 登记真实类/夹具，不能依赖零计数成功。

```bash
# 迁移工作树根目录；Python 共享环境按本机 penv 约定，不新建 venv。
export TMPDIR="$PI_SCRATCH_DIR"
export PYTHONDONTWRITEBYTECODE=1
PY="$("$HOME/.local/bin/penv" --path)"
unset DOCKER_CONTEXT
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"

(cd backend-java && ./mvnw -B -ntp verify)
"$PY" -S -m unittest discover -s tools/migration_parity/tests -v
(cd frontend && npm run lint && npx tsc --noEmit && npm run test && npm run build)
```

- 真实 PG/RPC 用 `tools/migration_parity/test_environment.py` 的专属 runtime 与切片实际 IT 类执行；模板见[阶段4计划](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md)，不直接对日常 DSN 运行。
- HTTP 对照复用 `tools/migration_parity/run_suite.sh` / `tools/migration_parity/parity.py`；按保留用例先 record/selfcheck，批准后 compare。已有只声明 Python target 的 scope 不能假称整套 Java suite 已通过。
- 真组卷网站点、私有 Cookie 和付费模型另获授权；先用固定来源样本/本机模型替身取得确定性链路证据，最终外部实测单独记录。
- 前端改动前读当前安装 Next.js 的对应指南；每个可独立验收的前端切片遵循项目本地提交要求。
