# Java 后端（双实现保留批次 · 已冻结）

> **当前冻结口径**：本目录已停止演进并冻结为历史参考；**后续功能开发、接口契约变更与缺陷修复不再修改 `backend-java/`**，日常与生产仅维护 Python 主后端（`backend/`）与 Next.js 前端（`frontend/`）。历史隔离验收基线见 [现阶段收尾与隔离验收](../docs/delivery/archive/reports/2026-10-08-Java现阶段收尾与隔离验收.md)。

本目录是 Java 侧后端的实现代码，覆盖从只读试卷首批到保留业务批次的多个切片，**不是已正式切换的日常后端**：主后端仍是 Python，Java 侧只经隔离环境验收，尚未执行正式切换，也未作为日常服务启动。基线：**JDK 21、Maven 3.9.9、Spring Boot parent 3.5.6**；Spring MVC、Spring Data JPA/Hibernate、Spring Security/OAuth2 JOSE、Jackson、JUnit/Mockito 的版本由 Boot BOM 管理。构建入口是 only-script Maven Wrapper（`mvnw`、`mvnw.cmd`、`.mvn/wrapper/maven-wrapper.properties`），不提交 wrapper jar；`distributionUrl` 指向官方 Maven 3.9.9 的 HTTPS zip，`distributionSha256Sum` 是对照官方 SHA-512 后独立计算的 SHA-256。本轮收尾与 V6 全新隔离验收的现行结论、计数与源码指纹统一见[现阶段收尾与隔离验收](../docs/delivery/archive/reports/2026-10-08-Java现阶段收尾与隔离验收.md)，本文只引用、不重复过程计数。

## 阅读顺序与 Python 对照

1. `pom.xml` → `src/main/resources/application.yml` → `src/main/java/com/mathagent/backend/BackendApplication.java`：独立入口、依赖、只读配置。
2. `src/main/java/com/mathagent/backend/security/SecurityConfig.java` → `JwtIdentity.java` → `BearerFilter.java` → `InvalidTokenException.java`：对照 `backend/app/api/dependencies.py`、`backend/app/utils/security.py` 的 Bearer 和 JWT。
3. `api/` 下的控制器按业务域对照 Python 侧同名模块：`PaperController`（`backend/app/api/papers.py`）、`QuestionController`（`backend/app/api/questions.py`）、`ReviewController`/`ReviewPolicyController`（`backend/app/api/reviews.py`）、`ModelProviderController`/`ModelBindingController`/`ModelUsageController`（`backend/app/api/settings*.py`）、`ImportReadController`/`ImportWriteController`/`AssetController`（`backend/app/api/imports.py`）；错误形状对照 `backend/app/utils/errors.py`、`ErrorResponses.java`、`ApiErrors.java`。
4. `application/PaperService.java` → `persistence/PaperFilters.java` → `PaperQueries.java` → `PaperEntity.java` → `api/PaperDto.java`：对照 `backend/app/services/papers/queries.py` 的 `list_papers`、`paper_detail`、`serialize_paper`、`source_citation`，以及 `backend/app/models/paper.py`、`paper_question.py`；schema 来源为 Alembic 版本（现行为 `0038_import_batch_items`）。
5. `src/test/java/.../security/JwtIdentityTest.java` → `security/SecurityChainTest.java` → 各 `*HttpTest`/`*DtoTest`/`*QueriesTest` → `api/RequestContractTest.java` → `architecture/LayerBoundaryTest.java`：无数据库测试。`RequestContractTest` 是 MockMvc，不是真实 HTTP，也不能代替 PostgreSQL / JPA / 时间序列化验收。
6. `integration/python/PythonCapabilitiesClient.java` → `PythonCapabilitiesConfig.java` → `RpcCallContext.java` → `RpcErrorMapper.java` → `RpcFailure.java` → `RpcProjection.java` → `api/ImportReadController.java`/`ImportWriteController.java`：gRPC 客户端、调用上下文与错误适配；契约见 `contracts/python_capabilities/v1/python_capabilities.proto`（当前 **16 个方法**），对照 `backend/app/rpc/{imports,batches,server,codec,errors}.py` 与 `backend/tests/test_rpc_*.py`。测试为 `integration/python/{PythonCapabilitiesTest,PythonCapabilitiesIT,RpcAuthIT,RpcPresenceTest,RpcTestServer,RpcTestSupport}.java`；`PythonCapabilitiesTest`、`RpcPresenceTest` 是无外部资源测试，两个 `*IT` 只在隔离 runner 内运行。

## 当前公开路由与边界

Java 侧已映射保留批次的前端 HTTP 入口，覆盖（非完整清单，按业务域归纳）：匿名 `GET /api/v1/health`；试卷列表/详情/编辑/题目/处理历史/审计与批量删除；题目列表/详情/编辑/删除/试卷关联/审计/相似与重复候选；审核列表、批量操作、候选编辑/批准/驳回/关联；审核策略读写与恢复默认；模型提供方列表/试探测/发现/新建/更新/删除/停用/连接测试、模型定价、模型绑定列表/草稿/启停/激活、模型用量任务与总览；导入任务的只读列表/详情、写入（提交组卷网批次、取消/重试/重处理/删除、批次发现与执行控制、识别选项、原页预览）与资产读取（PDF、题图、bundle 文件）。

- 路径与方法的覆盖口径、前端调用模板数与暂缓管线由切换就绪核对维护（其现行事实已并入[现阶段收尾与隔离验收](../docs/delivery/archive/reports/2026-10-08-Java现阶段收尾与隔离验收.md)）；只读映射核对不等于运行验收。
- **gRPC 接入的 R 链路是“Python 专属已接入”**：两个只读导入入口经 gRPC 转给 Python 侧，由 Python 独立鉴权后再查原库，结果与业务错误详情以 Python 为准，Java 侧只做请求映射与错误适配；这不是 A/B/C 双实现。
- **其它未注册的路径与方法默认拒绝**；没有 Python HTTP 代理，没有模式切换，正式切换未执行。数据库结构仅由 Alembic 维护。

## 显式运行配置（未连接真实数据库）

- `JAVA_DATABASE_URL`：PostgreSQL JDBC URL，必须显式提供（不要指向日常库）。
- `JAVA_DATABASE_USER` / `JAVA_DATABASE_PASSWORD`：显式数据库账号及密码；不设置默认值。隔离 IT 用生产等价的应用账号（`test_java_app`：全部业务表 `SELECT`，行锁表 `questions` 另有 `UPDATE`，无 `INSERT`/`DELETE`/DDL）；IT 自身的验证连接仍用只读账号 `test_java_read`，两者不可互换（`RuntimeIdentityController` 只接受该组合）。
- `JWT_SECRET`：与 Python 隔离环境一致的 HS256 HMAC 密钥，UTF-8 长度至少 32 字节，缺失或过弱时拒绝启动；没有固定运行密钥、测试鉴权旁路或从日常 `.env` 读配置。隔离环境凭据留在环境注入系统，不提交源码。
- 固定监听 `127.0.0.1:18001`；`ddl-auto: none`、`sql.init.mode: never`、`open-in-view: false`。写权限由数据库账号权限保证（应用账号只在行锁表上有 `UPDATE`），Hibernate `@Immutable` 与 `readOnly` 事务不替代数据库授权。

## 已验证范围与待验收项

- 早期无数据库 `verify` 曾为 14 项通过、BUILD SUCCESS（未连 PostgreSQL、未起 Java HTTP、未跑共同 HTTP 契约）；此后隔离 PostgreSQL 上的映射/分页/排序/聚合、只读样本的 Java/Python 固定样本逐 case compare、两 R 的真实 gRPC 身份与错误映射均已读回。冻结版本的**完整隔离矩阵 V6 全绿**，现行计数、IT 类构成与构建身份见[现阶段收尾与隔离验收](../docs/delivery/archive/reports/2026-10-08-Java现阶段收尾与隔离验收.md) §3–§6，本文不重复。
- **Java IT 与 fixtures**：`-Ppostgres-it` 的 `PaperMappingIT`/`RequestContractIT`/`PaperQueriesIT` 走 `papers-read-v2`，题目/关联读组走 `questions-v1`，编辑/审核/资产/模型等各组各绑定其唯一前态夹具（登记见 `tools/migration_parity/test_env_policy.py` 的 `FIXTURES`）；两个 RPC 集成类 `PythonCapabilitiesIT`/`RpcAuthIT` 走 `-Ppostgres-it,rpc-it`，各自单独装夹具（`stage3-rpc-batches-v1` / `stage1-rpc-v1`），**不可混选**。两组 IT 只能经 `tools/migration_parity/test_environment.py` 的隔离 runner 调用（`-Dit.test` 精确白名单，只接受已登记类名），不在宿主直连数据库或 Docker。
- **共同 HTTP 契约（Java 侧）**：`stage1-read-v1`、`stage1-rpc-v2`、`stage2-review-*` 等曾在人工批准基线上逐 case compare（`status=PASS`、`issue_count=0`），但那是 `0036`／`0037` 时期的历史；**当前 HEAD 的 Java parity compare 尚未通过**（已发布基线钉在 `0037`，现行 head 为 `0038`，`fingerprints` 逐字段严格比对）。`scopes.json` 15 个 scope 仍全部 `targets=["python"]`、`claims_full_dual=false`。
- **隔离编排**：`tools/migration_parity/compose.parity-java.yml` 用只读 `python-rpc` 服务并以 `PYTHON_RPC_TARGET` 指向它；宿主 `backend/.venv` 未安装 gRPC 依赖，日常进程不导入 `app.rpc`。
- **错误分支未冻结项**：FastAPI 参数错误原生 `{"detail":[...]}`（不是业务 `error`）；分页 `page=0`、`page=abc`、`page_size=101` 的 `type/loc/msg/input/ctx` 按当时源码探针冻结，`input` 保持原始查询字符串，但**这些 422 样本尚未经真实 HTTP 批准**。重复 Query 取最后一个值且不拒绝。超出 Java `int` 的 `page`（例如 `2147483648`，Python 为 200）以及 UUID 的完整 pydantic `msg/ctx` 仍未冻结。
- Python `decode_jwt_token` 目前已用 `options={"require":["exp"]}`，与 Java 同样拒绝缺失 exp。Java 不暴露 PyJWT 库错误字符串，而返回固定安全消息；时间声明无宽限，签名限 HS256。`user_id` 不从 `sub` 补读；Java 对 user_id 只接受规范带连字符 UUID（Python `uuid.UUID` 接受的其它合法文本形态待对比）；`role` 缺失默认 user、显式 null 非法。
- Python `error_response` 从 `request.state.request_id` 读取字符串；Java 错误统一返回 `request_id: null`，不信任请求头或任意自由文本。Python 未预期异常为默认 ASGI 错误，Java 在 MVC 边界固定 `500 INTERNAL_ERROR`，两者不同；不支持路径及方法默认拒绝，其状态与 Python 的 404/405 不保证一致。
- PostgreSQL 的 `timestamptz` / Jackson 时间表现、Native SQL `ILIKE ... ESCAPE`、JPA 映射与 Python JSON 时间逐项对比仍待真实库及 HTTP 样本检验。不能把无数据库的 SQL 构造测试当作 PostgreSQL 集成测试。

## 2026-10-10 配置解耦切片（未上线）

- 新增管理员 `GET /api/v1/settings/process-policies`、`GET/PATCH /api/v1/settings/process-policies/{purpose}`。流程表由 Python Alembic 初始化；Java 不建表、不补种，GET 不执行写入或模型调用。缺初始化返回 503。
- PATCH 请求为 `{version, parameters}`，局部合并、保留其他字段；陈旧版本 409，非法/只读参数冲突 422。更新采用与 Python 一致的每用途咨询锁、退休当前版本、追加新版本及审计；相同值不增加版本，初始化来源保留。
- 流程设置覆盖 Python 的九个对话用途（含 `metadata_analyze`、`metadata_review`），但**不代表这两个用途的 Java 模型绑定生命周期或执行管线已迁移**。原模型绑定列表的八个用途及顺序不变，Python 专属运行链路仍由 Python 执行。
- 新建对话模型绑定只保存身份引用与必要 `api_path`；显式业务参数以 422 引导流程 API，不再混入模型能力或业务默认值。历史响应按用途补全兼容字段（定位缺失输入预算为 200000），不写回旧绑定，也不把这些兼容字段当作独立流程策略。
- 本切片的 `ProcessPolicyServiceTest`、`ProcessPolicyQueriesTest`、`ProcessPolicyHttpTest`、`ModelBindingDraftTest` 与 `BindingParametersTest` 不连接数据库；MVC 测试仅替换查询层，不是实际 HTTP/PostgreSQL 验收。`ModelBindingDraftIT` 已补断言但仍须通过正式隔离 runner 单独运行，不能把编译或无数据库测试视为 IT 通过。
