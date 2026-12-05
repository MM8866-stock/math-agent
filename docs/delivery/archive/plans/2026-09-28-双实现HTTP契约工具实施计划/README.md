# 双实现 HTTP 契约工具实施计划

> **执行说明**：本文是该工具实施与规范的**单份现行总览**。历史上按 step1–step6 分批推进，六份分批计划与其过程报告已并入本文，不再单列；后续每次只选定一个可独立验收的任务，完成后可停止。实施前确认执行范围/方式；不自动提交。

**Goal / 目标：** 交付可长期使用的 HTTP 契约对比工具、安全隔离的验收环境，以及不调用外部服务的真实 Python 接口验收，供 Java 实现复用。

**Architecture / 架构：** 标准库测试夹具、固定样本、用例和测试 CI 先行；HTTP 核心负责格式、JWT、有限 HTTP、断言、比较、工作流和安全报告；外部 Compose 编排器负责逐用例恢复 PostgreSQL/Redis/storage 并生成环境证据。共同契约和审阅后的基线是标准，Java 未实现时明确只验证 Python 范围。

**Tech Stack / 技术栈：** Python 3.11+、`unittest`、`decimal`、`http.client`、HS256、Docker Compose；复用仓库 `backend/Dockerfile`、Python 依赖锁、Alembic，以及 `pgvector/pgvector:pg16`、`redis:7`。本计划不选定 JDK 或实现 Spring/gRPC。

**Spec / 设计依据：** [HTTP 契约对比工具设计](../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)（2026-09-28 修订）；上游范围见[双实现建设与维护总计划](../2026-09-23-Java后端迁移计划.md)第 3、7、8 节。

**日期：** 2026-09-28。**状态（2026-10-08 更新）：** 工具代码、真实 Python record/selfcheck、反例检出、人工批准与 approved compare 均已完成；Python 冒烟范围 compare 为 9 PASS＋1 PASS_WITH_EXCEPTION，隔离环境已销毁。后续 Java 侧已按批准基线逐 case compare，但仍非双实现验收。工具测试的**现行计数与源码证据统一见[现阶段收尾与隔离验收](../../reports/2026-10-08-Java现阶段收尾与隔离验收.md) §6–§7**，本文只引用、不重复过程计数。整个阶段 0 的 JPA 类型映射等缺口仍待补齐，不因工具闭环通过而放行。

## Global Constraints / 全局约束

以下要求继承设计；各任务只按用户批准范围实施，代码示例不代表已经运行或验收通过。

- “Python 3.11+，只使用标准库；不导入后端业务模块或数据库驱动”——适用于 HTTP 核心及其自测。容器内的环境准备使用后端锁中已有的 `psycopg2`，不算给核心增加依赖。
- “不使用 `AUTH_BYPASS_FOR_TEST`”——测试部署显式设置 `AUTH_BYPASS_FOR_TEST=0`，HS256 密钥不少于 32 字节，只使用新生成的测试凭据。
- “核心一次执行一个独立用例或工作流，由 `--case-id` 指定”——套件编排器每次先恢复再调用，不跨用例继承写入。
- “固定样本、用例与审阅后的预期响应入 Git”——候选、凭据、运行报告、Compose 临时配置及原始日志放会话 scratch；不复制真实题库。
- “不提供自动接受差异的 `--update-baseline`”——`record` 永不覆盖 approved，`compare` 不写基线。
- “缺失与 `null` 不等”“数组顺序敏感”“文本/题干/LaTeX 严格比较”——不统一 trim，不把 Decimal 转 float，不忽略全部时间、ID 或向量。
- HTTP 对比不能证明 Java 独立实现。分别统计 `dual` 和 `delegated_python`，不能把本地测试服务器标成真实 Java。
- 本计划不修改业务 HTTP、数据库模型、Alembic 历史、日常启动脚本、前端或真实配置；发现业务契约缺陷应单列，不在工具实现中顺手改变。
- 本地通用 Python 脚本使用共享环境，不新建 venv；容器后端沿用已有 Dockerfile 的服务环境。宿主裸 `python3` 不保证满足 3.11。
- 单元测试默认不依赖 Docker、网络供应商或后端包；Docker 实测只在授权的隔离验收中运行，不能把日常 `compose.yml` / `compose.integration.yml` 当作隔离环境。
- 所有提交命令都是实施阶段的逻辑边界示例；只有用户明确允许提交后执行。禁止 `git add .`，保留无关用户改动。

## Review Focus / 独立测试计划

测试优先级、复用边界、五个重点失败场景和测试文件归属统一见[测试复用清单](../../../../../tools/migration_parity/tests/README.md)。资产检查、工具机制测试、真实 Python 验收与 Java 验收是不同证据等级，分别记录；模拟资源测试不能代替 Docker/数据库/业务 HTTP 运行。新增实现必须先写失败测试再实现，不提前提交整套无法导入的红灯测试。

五个重点失败场景：秘密泄露（格式/安全与工作流基线）、慢响应/重定向/重复 POST（请求与比较）、错误或重用环境票据（工作流与基线）、动态 ID/必达检查点（工作流与基线）、误操作日常资源（隔离环境）。它们不能因资产测试通过而登记为已验证。

## 1. 本计划的独立交付范围

这是总计划阶段 0 中的“工具与验收环境”子项目，不是全部后端双实现的逐接口实施计划。

| 本次详细实现 | 本次不实现 |
|---|---|
| 完整工具机制：JSON/text/bytes/status、精确断言、差异规则、工作流、动态 ID、轮询、候选/基线/报告 | Spring Boot/JPA、gRPC 业务入口、模式切换和 Java worker |
| 隔离环境创建/恢复/证据核验；首批健康、鉴权、试卷详情/空列表/编辑/版本冲突/PDF 用例 | 全量 A/B/C/R 业务样本、向量/导入的真实异步验收、真实供应商联调 |
| 标准库工具自测与本地可控 HTTP 服务；显式授权后的真实 Python 冒烟 | 用本地模拟服务冒充第二套 Java 实现，或声明整个阶段 0 已完成 |

后续独立计划按依赖编制：Java/gRPC 最小基座 → A/B 业务切片 → C 任务与共享资源 → R 完整接入与模式切换。本计划的固定格式、报告和环境边界供这些计划消费；原总计划仍是范围唯一事实源。

## 2. 已核实的代码事实

| 文件与位置 | 事实及本计划使用方式 |
|---|---|
| `backend/app/main.py:20-56` | `GET /api/v1/health` 返回 `{"status":"ok"}`，无启动期外部调用流程 |
| `backend/app/api/dependencies.py:98-146`、`utils/security.py:136-184` | JWT 使用 `user_id`、`role`、`exp`；缺失/过期为 `INVALID_TOKEN`，管理员限制为 `PERMISSION_DENIED` |
| `backend/app/api/papers.py:30-169`、`schemas/papers.py:8-26` | PATCH 接收 `version`，不叫 `expected_version`；管理员删除入口可用于普通用户拒绝场景 |
| `backend/app/services/papers/queries.py:53-54,198-238` | 列表只包含 `current_result_job_id` 非空的试卷；没有导入历史的人工试卷可查详情，但不出现在列表中 |
| `backend/app/services/papers/editing.py:9-30` | 版本冲突消息为 `Paper version conflict`；写入会追加审计并 flush，不派发外部模型任务 |
| `backend/app/utils/errors.py:228-266` | `request_id` 可以为 `null`；`details` 在无值时不出现，不得替服务统一补成 `null` |
| `backend/app/config.py:159-162`、`backend/alembic/env.py:13-18` | settings 会读 CWD 的 `.env`；迁移使用 `DATABASE_URL_SYNC`。隔离容器显式配置，不能挂载日常 `.env` |
| `compose.integration.yml:1,15,26-27,57,135-137` | 复用日常 project/资源并开启旁路；不得 include 它作为测试环境 |
| `backend/Dockerfile:33-59` | 工作目录 `/workspace/backend`，带现有依赖、Alembic 与非 root 用户；复用构建，不新增宿主环境 |
| `.github/workflows/ci.yml:43-61` | 可在已有 Python 设置后增加纯标准库测试，不删除 Ruff/Alembic 检查 |

## 3. 文件结构与职责

下表为工具代码的现行文件结构（未写全路径者位于 `tools/migration_parity/`）。各文件在其引入任务完成红绿闭环后即长期维护；不再按“首次创建批次”分栏。

| 文件 | 单一职责 |
|---|---|
| `tools/__init__.py`、`__init__.py`、`tests/__init__.py`、`fixtures/__init__.py` | 标准库测试包 |
| `tests/support.py`、`tests/test_support.py`、`tests/README.md` | 独立夹具与复用/测试清单 |
| `fixtures/build_pdf.py`、`fixtures/papers.json`、`tests/test_seed.py` | 确定性样本；扩充参数化 SQL/读回测试 |
| `requests/python-smoke.json`、`requests/scopes.json`、`tests/test_cases.py` | 十个首批用例/范围；严格 schema 测试 |
| `.github/workflows/ci.yml` | 标准库测试自动发现步骤，不新增 Docker 验收作业 |
| `model.py`、`format.py`、`case.schema.json` | 公共类型、严格 JSON/用例格式 |
| `parity.py`、`cli.py` | 入口/help；单用例执行 |
| `security.py` | HS256、秘密登记、安全输出 |
| `transport.py`、`compare.py` | 有界同源 HTTP 与精确断言/比较 |
| `workflow.py`、`evidence.py`、`records.py` | 工作流、票据、候选/基线；含执行期互斥 |
| `recordings/approved/README.md` | 人工基线审阅规则，不自动生成批准结果 |
| `environment.py`、`prepare_environment.sh`、`compose.parity.yml`、`env_seed.py` | 独立资源编排、参数化入库和实际读回 |
| `runtime.py`、`tests/test_runtime.py` | 共享锁、控制文件与执行期进程身份 |
| `suite.py`、`run_suite.sh` | 逐用例准备/执行与范围汇总 |
| `tests/test_format.py`、`test_security.py`、`test_http.py`、`test_compare.py`、`test_workflow.py`、`test_records.py`、`test_cli.py`、`test_environment.py`、`test_suite.py` | 各模块先测试后实现，不预建依赖缺失的整套红灯测试 |
| `README.md` | 随实现更新能力、命令、限制和未完成项 |

不修改 `backend/app/`、原 Compose、Dockerfile、模型、Alembic、前端或已有服务脚本。生成的测试 PDF/证据落在环境 scratch；approved 只在审阅后提交。

## 4. 跨任务公共契约

### 4.1 类型与函数

公共接口的参数名和返回类型以下表为准；实现不得让邻接模块猜测或自行改名。

| 文件 | 接口 |
|---|---|
| `tests/support.py`、`fixtures/build_pdf.py` | `BASE_CASE`；`case_document() -> dict`；`serve(handler)` 上下文管理器；`build_pdf() -> bytes` |
| `model.py` | `ToolError(code: str)`；`HttpResponse(status: int, headers: dict[str,str], body: bytes)`；`Issue(code: str, path: str, expected: object = None, actual: object = None)`；`Limits(timeout_s: float = 10.0, max_request_bytes: int = 8388608, max_response_bytes: int = 8388608)` |
| `format.py` | `loads_strict(raw: bytes) -> object`；`canonical_bytes(value: object) -> bytes`；`load_suite(raw: bytes) -> dict`；`normalize_case(case: dict) -> dict`；`validate_schema(value: object, schema: dict) -> None` |
| `security.py` | `issue_token(identity: str, secret: bytes, now: int) -> str | None`；`safe_projection(value: object, secrets: set[str]) -> tuple[object,list[Issue]]`；`safe_write_json(path: Path, value: object, secrets: set[str], *, exclusive: bool) -> list[Issue]` |
| `transport.py` | `send(origin: str, request: dict, *, headers: dict[str,str], fixture_root: Path, limits: Limits) -> HttpResponse`；`checked_url(origin: str, path: str, query: dict) -> str` |
| `compare.py` | `select_path(value: object, path: str) -> list[tuple[str,object]]`；`check_expect(response: HttpResponse, expect: dict, variables: dict) -> list[Issue]`；`snapshot(response: HttpResponse, compare: dict) -> dict`；`compare_snapshot(expected: dict, actual: dict, rules: dict, target: str) -> list[Issue]` |
| `workflow.py` | `resolve_request(request: dict, variables: dict) -> dict`；`execute_case(case: dict, send_request: Callable[[dict],HttpResponse], *, monotonic: Callable[[],float], sleep: Callable[[float],None]) -> dict` |
| `evidence.py` | `claim_environment(path: Path, *, target: str, case_id: str, expected: dict, now: int) -> dict`；`finish_environment(path: Path) -> None` |
| `records.py` | `save_candidate(root: Path, bundle: dict, secrets: set[str]) -> Path`；`load_baseline(root: Path, case_id: str, *, approved_only: bool) -> dict`；`compare_bundle(baseline: dict, actual: dict, target: str) -> list[Issue]` |
| `cli.py` | `main(argv: list[str] | None = None) -> int` |
| `environment.py` | `compose_argv(state: dict, *args: str) -> list[str]`；`assert_owned(state: dict, resources: list[dict]) -> None`；CLI `prepare-case --runtime DIR --target python --cases FILE --case-id ID`；`main(argv: list[str] | None = None) -> int` |
| `runtime.py` | `runtime_lock(directory: Path)` 上下文管理器；`read_control` / `write_control` / `remove_control`；`read_active` / `ensure_inactive` / `process_identity` |
| `env_seed.py` | `seed(connection, storage: Path, fixture: dict) -> dict`；`readback(connection, storage: Path, fixture: dict) -> dict`；`main(argv: list[str] | None = None) -> int` |
| `suite.py` | `summarize(scope: dict, reports: list[dict]) -> tuple[dict,int]`；`run_scope(scope: dict, *, prepare: Callable, run: Callable) -> tuple[dict,int]`；`main(argv: list[str] | None = None) -> int` |

`HttpResponse` 不包含 Authorization。`Issue` 在内存里可含待比较业务值，但不得直接 `print`、`repr` 或写文件，必须经过安全出口。`execute_case` 返回包含 responses 列表、observations 列表、issues 列表、variables 字典的对象；基线只比较步骤的最终响应，轮询观测另存为证据。

### 4.2 格式版本 1

按设计短格式保持兼容，`normalize_case` 将单请求转成一个 `step_id="request"` 的步骤。未知控制字段一律拒绝；业务 JSON body 的键不作工具字段校验。

| 对象 | 必填 | 可选及规则 |
|---|---|---|
| suite | `schema_version=1`、`contract_revision`、`fixture_set`、`cases` | `dependency_profile` 默认 `none-v1`；case ID 不重复 |
| case | `case_id`、`capability_ids`、`unit`（A/B/C/R）、`coverage_class`、`description`、`isolation=fresh_fixture`、`limitations` | `request/expect/compare` 短格式或 `steps` 二选一；steps 至少一个 |
| step | `step_id`、`request`、`expect`、`compare` | `capture`、`poll`；ID 在 case 内唯一 |
| request | `method`、`path`、`query`、`headers`、`identity` | `body`：`{"json": value}`、`{"form": object}`、`{"multipart":{"fields":object,"files":[{"field","path","filename","content_type"}]}}` 三选一 |
| expect | `status`（100–599 的整数，bool 不算整数） | `json_paths` 精确值映射；`assertions` 为 `{path, op, value?}`，op 限定 exists/absent/type/uuid/iso8601/length/eq/eq_var；`headers` 为预期头映射；`bytes_sha256` 为 64 位小写十六进制，`bytes_length` 为非负整数 |
| compare | `mode`、`header_names`、`ignore_paths`、`allow_extra_paths` | `time_paths`、`numeric_tolerances`、`alias_paths` |
| ignore | `path`、`reason`、`approval` | 仅忽略值，不忽略缺失、类型变化；必须非零命中 |
| extra | `path`、`side`（python/java/both）、`reason`、`approval`、`exit_condition` | 仅允许 actual 相对基线新增，不能删除基线字段 |
| tolerance | `path`、`absolute`（非负十进制字符串）、`reason`、`approval` | 默认绝对误差 0，不隐含相对误差 |
| capture | 变量名映射 `{path,type}` | type 限定 uuid/string/integer；必须唯一匹配；不能覆盖已捕获变量 |
| poll | `state_paths`、`order`、`required`、`until`、`interval_ms`、`timeout_ms` | state 是由 state_paths 投影的数组；`order` 给出合法顺序，允许跳过未必达快状态，不允许倒退；required 必须实际观测 |

时间规则元素为 `{path,reason,approval}`，仅把合法带时区 ISO8601 解析为 UTC，不能丢弃精度。alias 规则元素为 `{path,variable}`，先验证实际值等于该次运行捕获值，再映射为逻辑 ID；不能把任意 UUID 都替换成同一别名。

变量引用：JSON 中 `{"$var":"name"}` 保持原类型；path 中 `${name}` 只替换一个经 URL 编码的标量路径段。名称用 `[A-Za-z][A-Za-z0-9_]{0,63}`，未定义变量、重复捕获和非法路径报 `ToolError`，发请求之前失败。

### 4.3 统一限额与运行命令

- 用例/环境/基线 JSON 最大 4 MiB，最大嵌套 64 层；数字字面量最多 128 字符、指数绝对值最多 64，拒绝重复 JSON 键、NaN/Infinity 和非 UTF-8。
- HTTP 请求体/响应体默认各 8 MiB；每请求绝对 deadline 10 秒；轮询每步默认由用例显式声明，上限 120 秒、间隔至少 10 ms。后续大文件业务用例扩限须显式修改用例/环境限制。
- diff 每用例最多显示 100 处，另记完整计数及 `truncated=true`；达到展示上限仍是失败，不默默丢弃剩余错误。
- 开始任一实施任务前，在仓库根目录初始化解释器与临时目录，再运行指定测试：

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

`-S` 证明核心/自测不依赖 site-packages。CI 使用已有 setup-python 的 Python 3.14，标准库步骤自动发现新增测试；不在宿主安装依赖或创建 venv。

## 5. 数据源注册与 fixtures（依实际源码）

工具的环境准备对 **fixture 集**与 **suite 文件**做闭集登记，未登记即拒绝；登记口径以 `environment.py` / `java_environment.py` 的当前源码为准：

- `SEED_PROFILES` 为受支持的非默认 fixture 集白名单（`papers-read-v2`、`stage1-rpc-v1`、`questions-v1`、`stage2-edit-v1`、`stage2-policy-v1`、`stage2-assets-v1`、`stage2-delete-v1`、`stage2-zjw-review-v1`、`stage2-review-read-v1`、`stage2-review-quarantine-v1`、`stage2-review-unbound-v1`、`stage2-review-write-v1`）；默认集仍是 `papers-v1`（`fixtures/papers.json`）。
- `REGISTERED_SUITES` 为“fixture 集 → 允许的 suite 文件”的逐字节等价映射，例如 `papers-read-v2` 只接受 `stage1-read.json`，`stage1-rpc-v1` 接受 `stage1-rpc.json`／`stage1-rpc-v2.json`／`stage1-rpc-v3.json`（同一前态的新契约版本并列登记），`questions-v1` 接受 `stage2-query.json`。同一前态的新契约版本并列登记，未登记 suite 仍拒绝。
- `dependency_profile` 固定为 `none-v1`；`requests/scopes.json` 的 15 个 scope 仍**全部** `targets=["python"]`、`claims_full_dual=false`。
- 工具侧 IT runner（`test_environment` 的 `test_env_policy`）维护 `FIXTURES`（每个 IT 类对应唯一固定夹具）与 `PROFILE_OF_FIXTURE`（夹具所属 `backend-tests` / `rpc-tests` profile），错配在改动任何前态前拒绝。

## 6. 设计覆盖与整体完成条件

| 设计要求 | 承接模块 / 证据 |
|---|---|
| §1–3 共同契约、独立断言、record/compare/selfcheck、审阅 | 格式/安全、请求/比较、工作流/基线、套件；selfcheck 只证明选定条件下可重复 |
| §4 分类/schema/写入/上传/动态变量 | 格式、请求/比较、工作流；dual 与 delegated_python 分开 |
| §5 类型/空值/数组/文本/数字/时间/二进制/例外 | 比较器；具体差异路径的正反例 |
| §6 隔离、逐用例恢复、真实 schema/样本指纹 | 隔离环境、套件；不采用日常 Compose/配置 |
| §7 HS256/专用凭据/落盘前脱敏/同源 | 安全、请求/比较、工作流；未知异常也不回显秘密 |
| §8 异步观测/必达检查点/动态 ID/写后状态 | 工作流；真实 C/R 用例随后续业务计划补齐 |
| §9 覆盖边界 | 用例/范围；`python-smoke-v1` 不等于全量 A/B/C/R |
| §10 报告/退出码 | 工作流/基线、套件；missing/skip/environment error 不算成功 |
| §11 交付物与衔接 | 各模块；Java/gRPC 另行 spec → plan，不混入本子项目 |
| §12 正反例/安全/恢复/审批 | 各模块单测 + 授权后的 Python 隔离实测 |

整体完成须同时满足：

1. 核心/自测在 -S 环境运行，无后端 import/数据库驱动/供应商调用。
2. 四种比较模式、上传、工作流、轮询及安全失败场景有通过的正反例。
3. 清理/恢复受专属 marker、ID、label 和进行中用例检查保护，不操作日常资源。
4. 十个真实 Python case 从相同样本重复运行，JWT、版本冲突和文件断言生效。
5. 基线审阅后才能 approved；Java、全量 C/R、模式切换不属于本次完成声明。

## 7. 历史批准边界与恢复

- **工具与 Python 基线闭环已完成**。真实 record/selfcheck、人工审批、compare 与资源销毁均有执行证据；仅限 `python-smoke-v1`。
- **基线必须人工批准**：`record` 写出的候选 `approval=null`；`compare` 只接受人工 `approved`。执行者不得自行批准新基线。已发布基线与各批审批范围见[人工批准目录](../../../../../tools/migration_parity/recordings/approved/README.md)。
- **发布 ≠ 现行 compare 通过**：已发布基线钉在 `0037_model_usage_cost`，仓库现行 Alembic head 是 `0038_import_batch_items`；`fingerprints` 逐字段严格比对且与 target 无关，故任一侧在当前 head 上仍过不了，需另行重录并**重新人工批准**。
- **历史批准不可回溯改写**：`stage1-rpc-v1/v2` 保留为历史，由 `stage1-rpc-v3` 取代，不再发布；不把旧基线直接改写为新行为。
- **恢复口径**：跨会话先读本总览与[工具说明](../../../../../tools/migration_parity/README.md)，不重读已并入的历史步骤；模块接口改动更新 §4 对应签名，不另建“最新版”；业务目标变化才回到 spec 确认。
- 正式 approved 基线已保存；Java/C/R/模式切换未验收，阶段 0 的其他验证要求未因工具通过而豁免。本工具是独立工程，长期保留其设计与规范，不因迁移结束而删除。
