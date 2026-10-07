# 双实现 HTTP 契约工具实施计划

> **执行说明**：本文已由单份长计划改为分批总览；具体步骤分别在下方六份计划中维护。每次只选定一批或其中一个可独立验收任务，完成后可停止，不要求一次会话完成全部。实施前确认执行范围/方式；不自动提交。

**Goal / 目标：** 交付可长期使用的 HTTP 契约对比工具、安全隔离的验收环境，以及不调用外部服务的首批真实 Python 接口验收，供后续 Java 实现复用。

**Architecture / 架构：** 先交付标准库测试夹具、固定样本、用例和测试 CI，再分批实现 HTTP 核心及独立环境编排器。核心负责格式、JWT、有限 HTTP、断言、比较、工作流和安全报告；外部 Compose 编排器负责逐用例恢复 PostgreSQL/Redis/storage 并生成环境证据。共同契约和审阅后的基线是标准，Java 未实现时明确只验证 Python 范围。

**Tech Stack / 技术栈：** Python 3.11+、`unittest`、`decimal`、`http.client`、HS256、Docker Compose；复用仓库 `backend/Dockerfile`、Python 依赖锁、Alembic，以及 `pgvector/pgvector:pg16`、`redis:7`。本计划不选定 JDK 或实现 Spring/gRPC。

**Spec / 设计依据：** [HTTP 契约对比工具设计](../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)（2026-09-28 修订）；上游范围见[双实现建设与维护总计划](../2026-09-23-Java后端迁移计划.md)第 3、7、8 节。

**日期：** 2026-09-28。**状态（2026-10-04 更新）：** 第 1–6 批工具代码、真实 Python record/selfcheck、反例检出、人工批准与 approved compare 已完成；compare 为 9 PASS＋1 PASS_WITH_EXCEPTION，隔离环境已销毁。工具 unittest 最新读回 472 项通过；远端 CI 未验收。后续 Java 侧已按批准基线逐 case compare（`stage1-read-v1`/`stage1-rpc-v2`/`stage2-query-v1`，见 [S1-06 报告](../../reports/2026-10-04-S1-06阶段1门槛与交接验证.md)、[S2-01 报告](../../reports/2026-10-04-S2-01题目与试卷关联读验证.md)），但仍非双实现验收。完整证据见[阶段 0 实施记录](../../reports/2026-09-29-阶段0清单与契约套件编排实施记录.md)；整个阶段 0 的 JPA 类型映射等缺口仍待补齐，不因工具闭环通过而放行。

## Global Constraints / 全局约束

以下要求继承设计；各批只按用户批准范围实施，代码示例不代表已经运行或验收通过。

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

测试优先级、复用边界、五个重点失败场景和测试文件归属统一见[测试先行计划](step1-测试先行/README.md)。第 1 批先使测试资产可独立运行并接入 CI；第 2–6 批各自先写失败测试再实现，不能把全部测试延后，也不提前提交整套无法导入的红灯测试。
资产检查、工具机制测试、真实 Python 验收与 Java 验收是不同证据等级，分别记录；step5 的模拟资源测试不能代替 Docker/数据库/业务 HTTP 运行。

---

## 1. 本计划的独立交付范围

这是总计划阶段 0 中的“工具与验收环境”子项目，不是全部后端双实现的逐接口实施计划。

| 本次详细实现 | 本次不实现 |
|---|---|
| 完整工具机制：JSON/text/bytes/status、精确断言、差异规则、工作流、动态 ID、轮询、候选/基线/报告 | Spring Boot/JPA、gRPC 业务入口、模式切换和 Java worker |
| 隔离环境创建/恢复/证据核验；首批健康、鉴权、试卷详情/空列表/编辑/版本冲突/PDF 用例 | 全量 A/B/C/R 业务样本、向量/导入的真实异步验收、真实供应商联调 |
| 标准库工具自测与本地可控 HTTP 服务；显式授权后的真实 Python 冒烟 | 用本地模拟服务冒充第二套 Java 实现，或声明整个阶段 0 已完成 |

后续独立计划按依赖编制：Java/gRPC 最小基座 → A/B 业务切片 → C 任务与共享资源 → R 完整接入与模式切换。本计划的固定格式、报告和环境边界供这些计划消费；原总计划仍是范围唯一事实源。

### 1.1 六批执行顺序与停止点

| 顺序 | 独立计划 | 本批交付 / 可停止的位置 | 前置 |
|---|---|---|---|
| 1（已完成） | [测试先行](step1-测试先行/README.md) | Python 测试复用清单、独立夹具、固定 PDF/数据、十个用例、标准库 CI 步骤；本地资产检查通过，无业务服务依赖 | 无工具实现前置 |
| 2（已实现） | [格式与安全](step2-格式与安全/README.md) | 严格 schema/公共类型/help/JWT/安全输出；本地工具测试通过，不代表 HTTP 执行或真实鉴权验收 | 第 1 批 |
| 3（已实现） | [请求与比较](step3-请求与比较/README.md) | 有界 HTTP/上传、四种比较模式与独立断言；本地回环与内存响应检查通过，CLI 衔接由第 4 批完成 | 第 1–2 批 |
| 4（已实现） | [工作流与基线](step4-工作流与基线/README.md) | 动态变量/轮询/票据/候选与单用例 CLI；仅工具级闭环，单次评审缺陷已修复并回归 | 第 1–3 批 |
| 5（代码与 Python 隔离准备已验证） | [隔离环境](step5-隔离环境/README.md) | 专属 Compose/样本入库/读回/逐用例恢复/执行期保护；真实执行证据见实施记录 | 第 1–4 批 |
| 6 | [Python 验收](step6-Python验收/README.md) | 套件编排、十个真实用例、重复性、基线审阅与 compare | 第 1–5 批；实测需环境验收通过 |

第 1 批内部也可按 T1（夹具）、T2（样本）、T3（用例与 CI）分别交付。后续批次通常包含两个原任务；每个任务都有自己的红绿测试与停止点，不按文档页数要求一次完成。

第一轮真实 Python 验收仍在第 6 批：测试用例已优先准备，不代表在隔离环境出现前就访问日常数据库。第 5 批缺运行授权时可先完成单测/静态检查，但真实恢复不得登记通过。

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

下表区分各文件的首次创建批次：第 1–6 批代码已创建（CI 为第 1 批修改项）；第 5–6 批的真实资源验收已按授权完成，见状态行。详细文件列表在各批次正文维护。

| 文件（未写全路径者位于 `tools/migration_parity/`） | 单一职责 | 首次创建批次 |
|---|---|---|
| `tools/__init__.py`、`__init__.py`、`tests/__init__.py`、`fixtures/__init__.py` | 标准库测试包 | 1 |
| `tests/support.py`、`tests/test_support.py`、`tests/README.md` | 独立夹具与复用/测试清单 | 1 |
| `fixtures/build_pdf.py`、`fixtures/papers.json`、`tests/test_seed.py` | 确定性样本；第 5 批已扩充参数化 SQL/读回测试 | 1 |
| `requests/python-smoke.json`、`requests/scopes.json`、`tests/test_cases.py` | 十个首批用例/范围；第 2 批增加严格 schema 测试 | 1 |
| `.github/workflows/ci.yml` | 标准库测试自动发现步骤，不新增 Docker 验收作业 | 1 |
| `model.py`、`format.py`、`case.schema.json` | 公共类型、严格 JSON/用例格式 | 2 |
| `parity.py`、`cli.py` | 入口/help；第 4 批接通单用例执行 | 2 |
| `security.py` | HS256、秘密登记、安全输出 | 2 |
| `transport.py`、`compare.py` | 有界同源 HTTP 与精确断言/比较 | 3 |
| `workflow.py`、`evidence.py`、`records.py` | 工作流、票据、候选/基线；第 5 批已补执行期互斥 | 4 |
| `recordings/approved/README.md` | 人工基线审阅规则，不自动生成批准结果 | 4 |
| `environment.py`、`prepare_environment.sh`、`compose.parity.yml`、`env_seed.py` | 独立资源编排、参数化入库和实际读回 | 5 |
| `runtime.py`、`tests/test_runtime.py` | 共享锁、控制文件与执行期进程身份 | 5 |
| `suite.py`、`run_suite.sh` | 逐用例准备/执行与范围汇总 | 6 |
| `tests/test_format.py`、`test_security.py`、`test_http.py`、`test_compare.py`、`test_workflow.py`、`test_records.py`、`test_cli.py`、`test_environment.py`、`test_suite.py` | 各模块先测试后实现，不预建依赖缺失的整套红灯测试 | 2–6，见独立测试清单 |
| `README.md` | 随对应批次更新能力、命令、限制和未完成项 | 1 起滚动维护 |

不修改 `backend/app/`、原 Compose、Dockerfile、模型、Alembic、前端或已有服务脚本。生成的测试 PDF/证据落在环境 scratch；approved 只在审阅后提交。

## 4. 跨任务公共契约

### 4.1 类型与函数

公共接口的参数名和返回类型以下表为准；各分批计划引用本节，不再复制另一份签名定义。第 1–6 批代码已实现，单用例 CLI 已接通；接口变更不得让邻接批次猜测或自行改名。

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

`HttpResponse` 不包含 Authorization。`Issue` 在内存里可含待比较业务值，但不得直接 `print`、`repr` 或写文件，必须经过任务 2 的安全出口。`execute_case` 返回包含 responses 列表、observations 列表、issues 列表、variables 字典的对象；基线只比较步骤的最终响应，轮询观测另存为证据。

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
- 开始任一实施任务前，在仓库根目录初始化解释器与临时目录，再运行该批次指定的测试：

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

`-S` 证明核心/自测不依赖 site-packages；第 1 批的纯资产检查不需要后续模块存在。CI 使用已有 setup-python 的 Python 3.14，标准库步骤在第 1 批加入，随后自动发现新增测试；不在宿主安装依赖或创建 venv。

## 5. 原任务到新批次的对照

不再在本总览维护逐步代码；以下对照确保拆分没有删除工作或制造两份事实源。

| 原任务 | 新位置与变化 |
|---|---|
| Task 1 格式/包入口 | 包与测试夹具前移到第 1 批 T1；格式/类型/help 在第 2 批 Task 1 |
| Task 2 JWT/安全 | 第 2 批 Task 2 |
| Task 3 HTTP | serve 前移到第 1 批 T1；执行器在第 3 批 Task 3 |
| Task 4 断言/比较 | 第 3 批 Task 4 |
| Task 5 工作流 | 第 4 批 Task 5 |
| Task 6 票据/基线/CLI | 第 4 批 Task 6；实际环境与执行期保护仍在第 5 批 |
| Task 7 Compose | 第 5 批 Task 7 |
| Task 8 样本/读回/恢复 | PDF 与数据定义前移到第 1 批 T2；入库/读回/恢复在第 5 批 Task 8 |
| Task 9 首批用例 | 准备前移到第 1 批 T3；严格 schema 在第 2 批；真实执行并入第 6 批 |
| Task 10 套件/CI/验收 | CI 前移到第 1 批 T3；套件、录制、审阅、比较在第 6 批 Task 10 |

## 6. 设计覆盖与整体完成条件

| 设计要求 | 承接批次 / 证据 |
|---|---|
| §1–3 共同契约、独立断言、record/compare/selfcheck、审阅 | 1/3/4/6；selfcheck 只证明选定条件下可重复 |
| §4 分类/schema/写入/上传/动态变量 | 1/2/3/4；dual 与 delegated_python 分开 |
| §5 类型/空值/数组/文本/数字/时间/二进制/例外 | 3；具体差异路径的正反例 |
| §6 隔离、逐用例恢复、真实 schema/样本指纹 | 5/6；不采用日常 Compose/配置 |
| §7 HS256/专用凭据/落盘前脱敏/同源 | 2/3/4；未知异常也不回显秘密 |
| §8 异步观测/必达检查点/动态 ID/写后状态 | 4；真实 C/R 用例随后续业务计划补齐 |
| §9 覆盖边界 | 1/6；python-smoke-v1 不等于全量 A/B/C/R |
| §10 报告/退出码 | 4/6；missing/skip/environment error 不算成功 |
| §11 交付物与衔接 | 1–6；Java/gRPC 另行 spec → plan，不混入本子项目 |
| §12 正反例/安全/恢复/审批 | 各批单测 + 授权后的 Python 隔离实测 |

整体完成须同时满足：

1. 核心/自测在 -S 环境运行，无后端 import/数据库驱动/供应商调用。
2. 四种比较模式、上传、工作流、轮询及安全失败场景有通过的正反例。
3. 清理/恢复受专属 marker、ID、label 和进行中用例检查保护，不操作日常资源。
4. 十个真实 Python case 从相同样本重复运行，JWT、版本冲突和文件断言生效。
5. 基线审阅后才能 approved；Java、全量 C/R、模式切换不属于本次完成声明。

## 7. 分批交接与恢复

- **第 1–6 批工具与 Python 基线闭环已完成**。真实 record/selfcheck、人工审批、compare 与资源销毁均有执行证据；仅限 `python-smoke-v1`。
- 每次结束记录已完成任务、实际测试命令/结果、未完成项与下一批入口；跨会话先读本总览和当前批次，不重读全部分批计划。
- 模块接口改动更新本总览对应签名和受影响批次，不另建“最新版”；业务目标变化才回到 spec 确认，不因机械拆分重复写 spec。
- 真实环境运行与基线审批分别有停点；缺授权/待审批时保留准确状态，不造成功证据。
- 正式 approved 基线已保存；Java/C/R/模式切换未验收，阶段 0 的其他验证要求未因工具通过而豁免。本轮未暂存或 git commit。
