# Java/Python HTTP 契约工具

已实现 step1–6 工具代码与套件编排。**2026-09-29 完成真实隔离环境构建、迁移、样本恢复、10 用例 record/selfcheck 与反例检出；用户批准全部候选（含 `$.updated_at` 动态时间规则）后，正式基线已保存，compare 为 9 PASS＋1 PASS_WITH_EXCEPTION，退出码 0，隔离环境已销毁。**目录沿用 `migration_parity` 历史名称，目标是长期维护两套后端的共同契约，不是替换 Python；Java 侧 HTTP 契约对照（compare）与模式切换尚未验收（截至 2026-10-08 仍成立：迁移工作树 `feat/java-dual-backend` 收尾起点为 `a286e331`（dirty），正式切换未执行）。Java 侧的隔离集成矩阵已在冻结版本上整矩阵复跑全绿（见[现阶段收尾与隔离验收](../../docs/delivery/reports/2026-10-08-Java现阶段收尾与隔离验收.md)），但那是 `test_environment.py` 的 IT runner，不是本工具的 HTTP compare。

- [实施总览](../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/README.md)
- [step1 测试先行计划](../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/step1-测试先行/README.md)
- [step2 格式与安全计划](../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/step2-格式与安全/README.md)
- [step3 请求与比较计划](../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/step3-请求与比较/README.md)
- [step4 工作流与基线计划](../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/step4-工作流与基线/README.md)
- [step5 隔离环境计划](../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/step5-隔离环境/README.md)
- [设计依据](../../docs/delivery/specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)
- [测试复用清单](tests/README.md)

## 已实现

- `tests/support.py`：`BASE_CASE`、每次深拷贝的 `case_document()`，以及绑定 `127.0.0.1` 临时端口、退出即关闭的 `serve(handler)`。
- `tests/test_support.py`：独立副本、HTTP 响应、正常与异常退出释放监听。
- `fixtures/build_pdf.py` 与 `fixtures/papers.json`：确定性单页 PDF、两张固定人工试卷；`env_seed.py` 在专属容器内向空库写入并独立查询实际行、控制字段及文件字节。
- [python-smoke.json](requests/python-smoke.json) 与 [scopes.json](requests/scopes.json)：十个首批用例和 `python-smoke-v1` 范围，`targets=[python]`、`claims_full_dual=false`。
- 版本化范围：[stage1-read.json](requests/stage1-read.json)（`stage1-read-v1`，三 A）、[stage1-rpc.json](requests/stage1-rpc.json)（`stage1-rpc-v1`，两 R，历史版本）、[stage1-rpc-v2.json](requests/stage1-rpc-v2.json)（`stage1-rpc-v2`，同两 R，期望字段含 `recognition_evaluation`，沿用 `stage1-rpc-v1` fixture）、[stage2-query.json](requests/stage2-query.json)（`stage2-query-v1`，九 case，fixture `questions-v1`）；全部 `targets=[python]`、`claims_full_dual=false`。`environment.py`/`java_environment.py` 的 fixture→suite 映射为登记集内逐字节相等的精确匹配，未登记 suite 仍拒绝。
- `tests/test_seed.py`、`tests/test_cases.py`：固定字节、xref、样本及用例一致性检查；十个用例也经过完整 schema 与规范化检查。
- [CI](../../.github/workflows/ci.yml)：setup-python 后、安装后端依赖前自动发现标准库测试，保留原有门禁。
- `model.py`：`HttpResponse`、`Issue`、`Limits` 和仅携带稳定错误码的 `ToolError`。
- `format.py`、`case.schema.json`：有界精确 JSON、有限本地 schema、控制字段闭合校验、短格式展开、变量/步骤/轮询配置检查；Decimal 不经过 float。
- `security.py`：固定验收身份的 HS256 JWT、秘密扫描与安全投影、同目录 0600 临时文件原子发布；排它写不覆盖，符号链接目标拒绝。
- `parity.py`、`cli.py`：静态帮助、安全错误出口与单用例 record/compare/selfcheck；先预检用例/基线/票据，再消费票据执行；参数错误不回显输入。
- `transport.py`：显式回环 origin 的同源 HTTP、JSON/form/multipart、请求/响应限额、单次绝对 deadline；不读代理环境、不跟随重定向、不重发请求。
- `compare.py`：路径选择、独立业务断言、四种快照模式、精确递归差异、逐字段例外及路径命中计数。
- `workflow.py`：类型保持的变量解析、capture/alias、显式写读链与有界状态轮询；先独立断言再生成快照。
- `evidence.py`、`runtime.py`：同目录有界 JSON、指纹/角色/有效期/准备号核对、排它 `.used` 消费；共享锁和带进程启动身份的 `.active` 阻止执行期重置，完成后保留消费记录。
- `records.py`：安全排它候选写入、approved/candidate 校验、逐步骤比较；[人工批准目录](recordings/approved/README.md)截至 2026-10-08 实际含 61 份已批准基线（顶层 10 份 `0035`，其余 51 份分属 `0036_question_figure_role` 及 `stage1-*`／`stage2-*` 版本目录）及审批依据。
- `environment.py`、`compose.parity.yml`、`prepare_environment.sh`：独立 Compose、随机 project/环境 ID、0600 专用凭据文件、完整资源 ID 与双标签核验；支持逐用例恢复、读回证据和五分钟一次性票据。默认 Python runtime 仍不接受 Java；Java 使用显式 `init --target java` 的独立 v2 runtime，见下方 S1-02.5。
- `suite.py`、`run_suite.sh`：从固定 `requests/scopes.json` 装载范围，先核验目标/用例/基线，再按 target×case 逐次 prepare→单用例 CLI；仅向子进程注入 `runtime.env` 中的专用 JWT 键，记录独立的候选、报告和范围汇总；缺失/重复/额外 pair、SKIP、能力覆盖不足均退出 2，DIFF 退出 1，全部通过退出 0。`claims_full_dual` 恒为 false。

本地测试服务器仅验证工具夹具，不能算作真实 Python/Java 后端。

## 首批十个用例

以下是已准备的用例资产，**尚未向真实业务后端发送请求**；具体请求与预期只在 JSON 中维护。

| 用例 ID | 场景 |
|---|---|
| `A-health-001` | 匿名健康检查 |
| `A-auth-missing-001` | 受保护列表缺少令牌 |
| `A-auth-expired-001` | 受保护列表使用过期身份 |
| `B-admin-denied-001` | 普通用户被管理员批量删除入口拒绝 |
| `A-paper-detail-001` | 固定试卷详情、版本与空值 |
| `A-paper-null-001` | 无 PDF 试卷的来源空值 |
| `A-paper-list-empty-001` | 无导入历史样本的空列表 |
| `A-paper-not-found-001` | 不存在的试卷及缺失 details |
| `A-paper-pdf-001` | 固定 PDF 字节、长度与响应头 |
| `B-paper-edit-001` | 读取 → 编辑 → 读取 → 陈旧版本冲突 → 确认未改写 |

每个独立用例都声明 `fresh_fixture`；真实 Docker 执行已验证逐 case 恢复样本。正式 approved 基线来自人工批准的真实 HTTP 候选；`B-paper-edit-001` 的 `$.updated_at` 动态时间规则已随本批批准，后续规则变化仍需重新审阅。

## 运行本地工具测试

要求 Python 3.11+，在仓库根目录执行；本机使用共享环境，不新建 venv：

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
export PYTHONDONTWRITEBYTECODE=1
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

`-S` 禁用 site-packages。测试只使用标准库，不导入后端业务模块或数据库驱动，不读取 `.env`，不需要 Docker、PostgreSQL、Redis 或外部供应商；网络访问仅限自建回环测试服务。

## 格式与安全接口

```bash
# 静态帮助：不读取 .env、不访问 HTTP/Docker
"$PY" -S tools/migration_parity/parity.py --help
# 生成 schema 到 scratch，再与仓库产物逐字节对比
"$PY" -S -m tools.migration_parity.format --emit-schema > "$PI_SCRATCH_DIR/case.schema.json"
cmp "$PI_SCRATCH_DIR/case.schema.json" tools/migration_parity/case.schema.json
```

- `load_suite(raw)` 校验并返回副本，单请求展开为 `step_id="request"`；省略 `dependency_profile` 时补 `none-v1`。跨步骤变量必须先捕获后引用。
- JSON 上限为 4 MiB、64 层容器、128 字符数字、指数绝对值 64；拒绝重复键、非法 UTF-8、孤立代理字符与 NaN/Infinity。schema 的整数不接受 bool，接受数学上为整数的 JSON 数值。
- `case.schema.json` 由 `format.py` 生成，不单独手改；完整校验必须调用 `load_suite`，因为重复 ID、变量顺序等跨字段规则不全部写在 schema 中。
- `issue_token(identity, secret, now)` 只使用显式传入的至少 32 字节密钥；`admin`/`user` 有效期 300 秒，`none` 不生成令牌，`expired`/`invalid` 用于负例。不会读取日常配置。
- 内存中的 `Issue` / 响应内容不可直接输出。先调用 `safe_projection` 或 `safe_write_json`；返回 `SECRET_EXPOSURE` 表示泄露失败，不能当作通过或批准基线。二进制仅输出长度和哈希。
- 秘密集合须登记本次凭据；敏感键及 URL 查询参数另作扫描。登记秘密的 URL 编码最多解码匹配 3 轮，超出返回 `URL_ENCODING_LIMIT` 而不输出。`token_count` 等带完整 `token` 词片段的键当前也按敏感键处理，`max_tokens` / `total_tokens` 不受影响。

## 请求与比较接口

- `checked_url(origin, path, query)` 只接受 `http/https`、`127.0.0.1` 或 `[::1]`、显式端口；origin 不带尾斜线、userinfo、query 或 fragment，path 限于 `/api/v1`。不接受任意域名。
- `send(..., headers=..., fixture_root=..., limits=...)` 的可信 `headers` 可携带 Authorization；用例头不能覆盖控制头。存在 body 时 Content-Type/Content-Length 由传输层生成，调用方不要重复声明 Content-Type。
- query/form/multipart 的字符串原样保留，数字/布尔/null 使用规范 JSON 文本，数组按顺序重复键。multipart 使用固定边界，内容与边界冲突时拒绝；文件必须在 fixture_root 内且为常规文件，超限在发送前失败。
- `check_expect(response, expect, variables)` 不接受比较例外：状态、显式响应头、文件哈希/长度、json_paths 和 assertions 独立检查。`status_only` 也不能代替这一步；`load_suite` 只允许其用于有局限说明且指定错误码的错误响应。
- `select_path` 只支持 `$`、`.field`、`[index]`、`[*]`；通配仅针对数组。缺失返回空列表，null 是实际匹配。非标字段名在差异路径中以带引号形式展示，不扩展输入路径语法。
- `snapshot` 保留 `status/headers/body`，只选指定响应头（名称不区分大小写）；JSON 用精确 Decimal，text 严格 UTF-8 且不 trim，bytes 保存 SHA256/长度，status_only 的 value 为 null。
- ignore 仅豁免同类型叶值，仍检查容器形状、字段存在与数组长度；extra 只允许 actual 在声明 side 新增对象字段，不豁免已有字段差异或数组长度。规则按路径 token 匹配，相同、通配交集及祖先覆盖均拒绝。
- time 仅在声明路径按真实带时区时间归一 UTC，最多 6 位小数秒，不截断；iso8601 断言使用同一口径。numeric tolerance 是有界、有限、非负十进制字符串，按包含边界的绝对误差比较，计算精度 512。
- 快照的 `rule_hits` 按规则组记录 `{path,matches}`，表示该响应上的路径匹配数，**不是实际豁免次数或审批证据**；不参与业务比较。`compare_snapshot` 重算命中，两侧均零命中返回 `RULE_NO_MATCH`，缺失/类型问题仍失败。
- `compare_snapshot` 返回全部 `list[Issue]`，不在核心截断差异；CLI 最多显示 100 项，但保留完整 `issue_count` 与失败状态。非空 alias 由 workflow 先独立断言、验证捕获关系、替换已验证的声明路径，再移除已应用 alias 规则交给比较器。

## 工作流、环境与 CLI

- 每 case 重建变量表；path 只替换完整 `${name}` 段，逐标量编码，JSON 只替换精确 `{"$var":"name"}` 对象。含斜线、路径逃逸或编码绕过的最终路径仍被 transport 拒绝，解析编码成功不代表可发送。
- capture 必须唯一命中并通过类型检查；alias 先验证实际 UUID 与捕获对象一致，再仅在声明路径替换为 `{"logical_id":"变量名"}`。失败即停止后续步骤，不会用 alias 掩盖错误对象。
- 轮询逐次检查状态码与状态路径，允许快速状态未采到；声明的 required 必须观察到。未知状态、倒退、缺必达点及超时为 DIFF；连接/读取错误为 ERROR，保留错误前已完成步骤计数与轮询观测。完整断言与 capture 只在 until 终态执行；所有中间响应先扫描秘密。确认动作必须是显式下一步请求。
- 环境目录须含票据、同目录 evidence JSON 和 `current-prepare.json`。拒绝符号链接及特殊文件；证据哈希、case/target、准备号、最多 300 秒有效期、build/roles、`auth_bypass=false` 与指纹全部通过后，锁内创建 0600 `.used` 和 `.active`。消费后即使失败也不释放 `.used`，完成时记录 `.completed.json` 并清除 `.active`；异常退出须人工确认 `abandon-case`，不能自动回收。
- CLI 从 evidence JSON 的 `schema_heads` 与 `fixture_sha256` 构造 expected；`case_sha256` 为规范化单 case 的 canonical JSON SHA256。step5 的容器 readback 读取实际数据库与 PDF 字节，但模拟单测中的证据只验证机制，不能证明真实环境准备成功。
- `record` 写全新候选目录，`approval=null`，不覆盖、不自动批准。`compare` 仅接受人工 approved；`selfcheck` 可读 candidate，但 target 必须同侧。两者都核对 case、指纹、规则、limitations 和步骤身份；规则变化不能静默接受。
- 只读取显式 `PARITY_JWT_SECRET`，不回退 `.env`；受保护请求要求至少 32 字节，匿名 `none` 不强制密钥、不签发令牌，但已配置密钥仍提前登记以防响应回显。报告/候选写前经安全投影，原始响应在 bytes/hash/alias 丢弃内容前扫描；声明为 application/json 或 +json 的响应若无法严格解析，则 JSON_SCAN_FAILED/退出 2，不降级为安全文本。断言或泄露失败不生成候选。
- 状态出口：PASS/PASS_WITH_EXCEPTION → 0，DIFF → 1，ERROR/SKIP/INCONCLUSIVE 或空结果 → 2。单用例报告恒为 `claims_full_dual=false`，不能据此宣称完整双实现验收。
- 前置错误报告的 `case_id` 为 null，只有找到已通过格式校验的实际用例后才填入，避免回显误传参数。step_id 遵循 schema 的非空字符串，支持点号与中文，不用于文件名。

以下仅说明单用例接口；真实执行前须按下一节在授权的专属环境逐 case 取得新票据，**当前没有真实环境票据**，不要指向日常服务：

```bash
"$PY" -S tools/migration_parity/parity.py record --target python --case-id A-health-001 \
  --cases tools/migration_parity/requests/python-smoke.json \
  --environment "$RUN/<prepare-id>-environment.json" --out "$RUN/new-candidate" --report "$RUN/record-report.json"
# 每次执行均需重新准备票据；selfcheck 可读 candidate，compare 必须读 approved
"$PY" -S tools/migration_parity/parity.py selfcheck --target python --case-id A-health-001 \
  --cases tools/migration_parity/requests/python-smoke.json \
  --environment "$NEXT_RUN/<prepare-id>-environment.json" --baseline "$RUN/new-candidate"
```

`--report` 可选，父目录须存在、文件不可已存在；`--fixture-root` 默认指向工具 fixtures。不提供 `--update-baseline` 或 `--allow-version-drift`。未知开关退出 2。

## 固定范围套件（仅获授权的专属环境）

`tools/migration_parity/run_suite.sh record --runtime "$RUN" --scope python-smoke-v1 --out "$PI_SCRATCH_DIR/record-new"`；随后使用同一入口、全新输出目录执行 `selfcheck --baseline "$PI_SCRATCH_DIR/record-new/candidates"`，人工批准后才可用 `compare --baseline tools/migration_parity/recordings/approved`。三种模式均需 `--runtime`、`--scope`、`--out`；后两种另需 `--baseline`。`--out` 必须是 scratch 内不存在的目录；候选位于 `candidates/<case>.json`，报告位于 `reports/<target>/<case>.json`，汇总位于 `summary.json`。本批三种模式均已真实执行。

## 专属环境操作（仅在另行授权真实资源操作后）

以下命令已在用户授权的专属环境执行。`--runtime` 必须是 `PI_SCRATCH_DIR` 内全新的专用子目录；`init` 生成私有 `runtime.env`，不得复制/加载日常 `.env`。须显式设置稳定的本机 Unix socket `DOCKER_HOST`，不能依赖可切换的默认 Docker context，也不能同时设置 `DOCKER_CONTEXT`。`build` 及 `prepare-case` 会创建资源，下一次准备会删除该 project 的旧容器与测试卷；`destroy` 删除专属容器/网络/卷但保留 scratch 证据。归属异常或部分清理无法核验时拒绝继续，不手工绕过。

```bash
unset DOCKER_CONTEXT
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"  # 示例：先核实本机实际 socket 路径
RUN="$PI_SCRATCH_DIR/parity-run"  # 仅示意：必须是全新目录
tools/migration_parity/prepare_environment.sh init --runtime "$RUN"
tools/migration_parity/prepare_environment.sh build --runtime "$RUN"
tools/migration_parity/prepare_environment.sh prepare-case --runtime "$RUN" --target python \
  --cases tools/migration_parity/requests/python-smoke.json --case-id A-health-001
tools/migration_parity/prepare_environment.sh status --runtime "$RUN"
```

`prepare-case` 返回的 `ticket` 是 `--environment` 路径，5 分钟内仅可领取一次；领取时在原 runtime 锁内重验 state、完整资源集合、镜像、API 配置和固定回环 origin，复制票据目录不能形成新锁域。受保护请求须显式提供本专属环境的 `PARITY_JWT_SECRET`（例如 `export PARITY_JWT_SECRET="$(sed -n 's/^PARITY_JWT_SECRET=//p' "$RUN/runtime.env")"`；不得取日常密钥或打印凭据）；匿名用例不需要令牌。执行失败后重新准备；若进程异常退出遗留 `.active`，确认原进程已退出后再以准备号调用 `abandon-case --confirm-abandon`。不得对仍运行的 case 放弃；`destroy` 也受 `.active` 拦截。

专属 Compose 的 `api` 同时挂在 internal 默认网络与额外的非 internal `edge` 网络上：Docker 不允许仅处于 internal 网络的容器发布端口，缺少后者时容器 `NetworkSettings.Ports` 为空，`prepare-case` 会以 `API_NOT_READY` 失败（2026-09-29 真实执行时发现并修复）。`db`/`redis` 仍只在 internal 网络内互相访问。

改过 `compose.parity.yml` 后，旧 runtime 的 state 会因 `compose_sha256` 不符被判定 `INVALID_RUNTIME_STATE`，`destroy` 也会被拒绝；此时先把文件恢复到 state 记录的哈希再 `destroy`，或直接改为使用新的 runtime 目录。

## 验证状态

- 本地工具测试与静态检查的最终数字见[step5 实施记录](../../docs/delivery/reports/2026-09-28-双实现HTTP契约隔离环境实施记录.md)；step4 的 185 项及评审修复见[step4 实施记录](../../docs/delivery/reports/2026-09-28-双实现HTTP契约工作流与基线实施记录.md)。本地模拟不证明真实 Docker、数据库或业务 API。
- **`--baseline` 的两个坑（2026-10-06 实测）**：① 必须是**绝对路径**——
  `load_baseline` 内部按 `path.anchor` 逐段打开目录，相对路径的 anchor 是空串，
  于是任何相对写法都会以 `FILE_ACCESS_ERROR` 失败（README 上面那条示例就是相对路径，实际跑不通）。
  ② 指向的是**直接放用例 JSON 的那层**：顶层 10 份在 `recordings/approved/`，
  带 scope 的（如 `stage2-query-v1`）在 `recordings/approved/stage2-query-v1/`，
  传 `approved/` 去找 scope 用例同样报 `FILE_ACCESS_ERROR`。
- 真实隔离环境（2026-09-29）：`record` 与 `selfcheck` 各覆盖 10 个用例，结果均为 9 PASS＋1 PASS_WITH_EXCEPTION（`B-paper-edit-001` 仅声明 `$.updated_at` 动态时间规则）、0 DIFF／ERROR／SKIP；篡改候选后 selfcheck 判 DIFF 并定位到 `$.steps.request.body.value.status`；`prepare-case` 读回 schema head `0035_region_pipeline` 与固定 PDF 字节。原始证据在会话 scratch，环境已 `destroy`。
- CI：步骤已加入配置，远端 GitHub Actions 尚未运行。
- 真实 Python HTTP：顶层 `0035_region_pipeline` 10 份人工 approved 保留；`0036_question_figure_role` 的 10 份已审阅候选另行批准并保存在 `recordings/approved/0036_question_figure_role/`。两次隔离 compare 均为 9 PASS＋1 PASS_WITH_EXCEPTION、0 DIFF／ERROR／SKIP／INCONCLUSIVE；`0036` 的逐用例报告均绑定当前 head，见[续验记录](../../docs/delivery/reports/2026-09-29-阶段0版本与JPA隔离验证记录.md)。
- **基线已发布，但按当前仓库版本 compare 仍不通（2026-10-08 核对）**：`a35a606c`（2026-10-07）按用户「过期了就用最新的」指示发布了 7 个 scope 共 37 份重录基线（`stage2-query-v1` 9、`stage1-read-v1` 3、`stage2-edit-v1` 4、`stage2-review-read-v1` 17、`stage2-review-quarantine-v1` 1、`stage2-review-unbound-v1` 1、`stage1-rpc-v3` 2），全部 `schema_heads=[0037_model_usage_cost]`；`stage1-rpc-v1/v2` 期望已过期（`$.total` 2 对实际 3），保留为历史、由 `stage1-rpc-v3` 取代，不再发布。**这 37 份是发布记录，不等于当前 HEAD 的 Java parity compare 已通过**：仓库现行 Alembic head 已是 `0038_import_batch_items`（`main` 亦为 `0038`），`fingerprints` 逐字段严格比对且与 target 无关，因此这批基线对现行 head 会再次过期；`compare` 仍未在任何一侧跑通。后续若要 compare 通过，须按既有规则重录候选并**重新人工批准**（新基线不得由执行者自行批准）；本轮不重录、不自行批准。
- **Java HTTP 未验收（2026-10-08 仍成立）**：既有的 Java 逐 case compare 证据（`stage1-read-v1`／`stage1-rpc-v2`／`stage2-review-*`）都发生在 `0036`／`0037` 时期的基线之上，不能据此宣称当前 HEAD 的 Java parity compare 已通过。**注意区分**：Java 侧的隔离集成矩阵（`test_environment.py` 的 IT runner）已在冻结版本上全绿，那是 IT 运行结果，不是本工具的 HTTP 契约 compare。
- **工具全量测试本机基线（2026-10-08 复核）**：用共享环境（`PY="$(/Users/mac/.local/bin/penv --path)"`）并显式 `TMPDIR=/private/tmp`（避免 macOS 默认临时目录的符号链接触发 `O_NOFOLLOW` 拒绝；这不会设置 `PI_SCRATCH_DIR`）：`TMPDIR=/private/tmp "$PY" -S -m unittest discover -s tools/migration_parity/tests -t .` 在本机为 `Ran 584 tests`、**1 失败 + 1 错误（合计 2 个既有问题）**（`test_test_environment` 的跨进程租约断言期望 `TEST_ENV_LEASE` 实得 `TEST_ENV_IO`；`test_docker_environment` 的 `PI_SCRATCH_DIR` 未设置），与本次文档维护无关。**不声称全量工具绿**；相关收尾子集（`test_closeout_registration` 等 9 个文件）为 `Ran 117 tests … OK`（与先前 113 项检查属不同子集），详见[现阶段收尾与隔离验收](../../docs/delivery/reports/2026-10-08-Java现阶段收尾与隔离验收.md) §7。

## 当前未验收

Java 侧仅现有 `PaperEntity` 的真实库映射已验证；其余类型只有 JDBC/catalog 探针，gRPC 应用接入、双实现对比、C/R 异步任务与模式切换仍未验证。报告 `claims_full_dual=false`。隔离环境已销毁；再次执行需重新授权创建真实资源并 `init`／`build`／`prepare-case`。（2026-10-08 补：Java 侧 prepare 自 `40dbc654`、`7babb759` 起已可用，详见下方 S1-02.5；本文更早记录的「Java prepare 不可用」定位是历史。）

## S1-02 专属后端测试运行器（与 parity 环境分离）

统一入口现已接通真实 Docker adapter；仅 `backend-tests` 已交付。
Java IT、HTTP build/role 探针和 Java parity 接缝尚未交付，不能据此宣称 S1-02 完成。
以下命令会创建/执行/销毁专属资源，必须先取得资源操作授权。不得使用日常 runtime、DSN 或 `.env`。

```bash
PY="$(/Users/mac/.local/bin/penv --path)"
export TMPDIR="$PI_SCRATCH_DIR" PYTHONDONTWRITEBYTECODE=1
unset DOCKER_CONTEXT
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"
# TEST_RUN 指向 PI_SCRATCH_DIR 内一个尚不存在的唯一子目录
"$PY" -S -m tools.migration_parity.test_environment create --profile backend-tests --runtime "$TEST_RUN"
"$PY" -S -m tools.migration_parity.test_environment run --runtime "$TEST_RUN" -- python-test tests/test_api_auth.py tests/test_paper_api.py
# 既有 pytest 会清空自己的 public schema；恢复批准槽后再核 heads/check
"$PY" -S -m tools.migration_parity.test_environment run --runtime "$TEST_RUN" -- python-alembic upgrade head
"$PY" -S -m tools.migration_parity.test_environment run --runtime "$TEST_RUN" -- python-alembic heads
"$PY" -S -m tools.migration_parity.test_environment run --runtime "$TEST_RUN" -- python-alembic check
"$PY" -S -m tools.migration_parity.test_environment destroy --runtime "$TEST_RUN"
```

- `python-test` 只批准白名单内的 backend 相对文件（S1 五份 + S2-01.4 的 `tests/test_question_api.py`、`tests/test_review_text.py`、`tests/test_question_figure_references.py`，`tests/test_paper_api.py` 两组共用），可多选及使用有界 `-q/-k`；禁止通配、重复选择、collect-only、skip、shell、任意参数/环境覆盖。
- `python-lint` 仅 `ruff check app/`；`python-alembic` 仅上列三种选择，逐一核三个批准 DB 槽。
- `java-test` 只接受已登记类名的精确选择，且每个类只对应一个固定夹具：`PaperMappingIT`/`RequestContractIT`/`PaperQueriesIT` → `papers-read-v2`，`QuestionQueriesIT`/`QuestionReadIT` → `questions-v1`，RPC 两类 → `stage1-rpc-v1`。`create` 只建该 profile 的基础夹具（`backend-tests` → `papers-read-v2`，`rpc-tests` → `stage1-rpc-v1`）；`run` 用夹具自己的独立读回探测专属库，只有与所选 IT 不符时才按 owner 清空夹具拥有的表与 storage 后重种，匹配时一个字节都不写。混合两组夹具、未知类、通配符或错 profile 的选择在改动任何前态之前就拒绝。
- **应用账号与只读账号分离（2026-10-04）**：专属 `questionbank_java_test` 上有三个非 owner 账号。
  `test_java_app` 是生产等价的应用连接：`CONNECT` + schema `USAGE` + 全部 public 业务表 `SELECT`，
  迁移完成后**只**对行锁表 `public.questions` 补 `UPDATE`（对齐 Python `question_detail` 的
  `SELECT … FOR UPDATE`）；没有 `INSERT`/`DELETE`/`TRUNCATE`/序列/DDL，也没有列级写权限。
  `test_java_read` 保持纯只读，专供 IT 的验证连接、前后快照与零写读回。
  被 IT 测试的 Java 应用与 IT 内的两个 Python 参考进程（HTTP `test_java_reference.py`:18003、
  RPC `test_java_rpc.py`:18004）都用应用账号，`app._isolated_settings.arm(reference=True)`
  只接受 `test_java_app`。IT 自己的验证连接由 grant 的 `user`/`password`（只读）驱动，
  `IsolatedPostgres` 仍只连只读账号；grant 另带 `application_user`/`application_password`
  供 IT 内的参考进程使用。
  `create` 在迁移后显式授权并逐表读回：`run` 的 java preflight 必须同时给出 `read_only=true` 与
  `application_lock=true`，缺项即拒绝（`test_java_database.py`）。manifest 的
  `execution.application_user` 与 `databases.allowed_users` 各自精确绑定，缺失或互换都 fail-closed。
  2026-10-04 真实隔离读回：`QuestionQueriesIT` 4 项中 2 项通过（参考侧详情读 200、只读账号零写读回
  前后快照相等），`QuestionReadIT` 9 项与 `QuestionQueriesIT` 其余 2 项共 11 项失败全部落在
  Java 侧 18001（8×401、3×403），参考侧 18003 零失败、零 500；`PaperQueriesIT` 2/2、
  `PaperMappingIT`+`RequestContractIT` 37/37 全绿。
- 顶层 `--help` 无资源副作用；子命令或 runner 尾部 `--help` 不会把拒绝变成成功。成功输出脱敏 JSON；拒绝稳定安全 code、exit 2，不输出参数/路径/凭据。
- API `create_runtime/run_checked/destroy_runtime` 仍是显式注入接口；缺 adapter/executor 拒绝，不自动探测状态文件。CLI 使用独立 Docker journal，绝不把逻辑 v1 manifest 当作真实资源授权。
- 目录 flock、持久 active、精确 ID/双标签/网络/mounts inspect、三库新连接/Redis owner/storage ID 读回继续生效。正常失败先 fence 容器全部后代再释放 active；fence 失败保留 active，用 `recover --runtime "$TEST_RUN"` 显式恢复，恢复不会回滚 DB。
- 合法过期状态仅允许 cleanup-only 读回，不续期/执行测试。已知私有 `.pending` 仅丢弃、不提升；未知/恶意文件拒绝。清理精确删除本 runtime 容器/网络/卷，不 prune；镜像/缓存和私有 scratch 审计保留。

### 构建身份契约升级

新建 `docker-test-manifest.json` 使用 envelope **v3**，内嵌执行 contract **v2**；物理 bindings 和 `build_identity` 不与核心 v1 manifest 混读。contract v2 将旧 `compose_sha256` 明确改名为 `build_recipe_sha256`（真实 Dockerfile 字节 SHA-256），不声称此 adapter 使用 Compose；多余旧字段拒绝。

`build_identity` 闭合字段：

| 字段 | 含义 |
|---|---|
| `head` | 两次只读 Git HEAD 核对的真实 commit，不允许全零哨兵 |
| `dirty` / `dirty_sha256` | 仅 curated 输入相对该 HEAD 的新增/修改/删除；摘要覆盖路径、HEAD blob ID、当前内容摘要，空集合也有确定摘要 |
| `source_sha256` | 排序路径→文件内容 SHA-256 清单的规范 JSON 摘要 |
| `build_recipe_sha256` | 固定 Dockerfile 字节摘要 |
| `build_context_sha256` | 实际交给 Docker 的确定性 tar 字节摘要，包含源码、Dockerfile 和无秘密的身份/输入清单 |

curated 集合仅四目录 `backend/app`、`backend/tests`、`backend/alembic`、`tools/migration_parity` 中的 `*.py`（排除 `__pycache__`），以及 `backend/requirements-dev.txt`、`backend/alembic.ini`、`backend/pytest.ini`。不遍历整个仓库、不运行 git status/diff、不读取 Git blob 或日常 `.env`；文件有界读取、祖先/叶子 symlink 与非常规文件拒绝。tar mode 统一 0644，dirty 是上述**构建字节**的差异，不包含仅宿主权限变化，也不代表整个工作树干净。

构建前冻结全部输入到内存并双读核对；Docker build 返回后再次核 HEAD/输入/recipe/context，变化则在创建容器/卷/网络前拒绝，留下可精确 destroy 的 creating journal（已构建镜像/缓存保留）。后续 runtime 使用冻结镜像，不要求工作树永远不变。每次容器 worker 在配置初始化/数据连接前从只读镜像读回清单和全部 curated 字节，重算 source、recipe 及完整 tar/context 摘要；不能仅回显 manifest 证明 build 身份。

旧 Docker envelope v2 仅保留严格 cleanup/recover 兼容，不迁移、不生成真实 HEAD、不允许继续 run。旧镜像必须本来就支持 cleanup worker，否则仍拒绝，不强制接管。镜像 ID 是最终依赖环境身份：base image tag/apt 仓库并非可重复构建锁，相同源码摘要不承诺不同时间构建出相同 image ID。

## S1-02.5：Java 单目标准备接缝（非 HTTP baseline 验收）

`prepare_environment.sh init --runtime "$RUN" --target java` 创建独立 v2 parity RUN；随后同入口 `build`，再 `prepare-case --target java --cases tools/migration_parity/requests/python-smoke.json --case-id <ID>`。本块仅接受现有 `A-health-001`、`A-paper-list-empty-001`、`A-paper-detail-001` 的精确只读定义；不新建 `stage1-read.json`，不扩 fixture 或查询业务。S1-03 负责合法结果指针、三 A 完整查询样本、stage1-read 注册及人工批准后的单例 compare。

- Java RUN 与 `test_environment` TEST_RUN 的目录、实例、凭据、库名及标记均不同。固定库 `questionbank_parity`；Alembic/seed 用迁移 owner，`api` 用应用角色 `parity_java_app` 的可锁凭据，`python-rpc` 与容器内零写读回用只读角色 `parity_java_read`。pytest 不进入该库。
- **parity 的应用账号与只读账号分离（2026-10-04）**：`java_seed.provision` 同时建两个角色，各取自己的口令（`PARITY_READ_PASSWORD`/`PARITY_APP_PASSWORD`，`init` 时各自随机生成且必须不同）。`parity_java_app` 是生产等价的应用连接：`CONNECT` + schema `USAGE` + 全部 public 表 `SELECT`，**只**对行锁表 `public.questions` 补 `UPDATE`（对齐 Python `question_detail` 的 `SELECT … FOR UPDATE`）；没有 `INSERT`/`DELETE`/`TRUNCATE`、序列与列级写权限、DDL 或对象所有权。`parity_java_read` 保持纯只读，继续供 `python-rpc` 与容器内 `java_seed` 零写读回使用。
  围栏（`java_environment.py`）从私有 `runtime.env` 逐字核对两个角色的口令：api 容器必须是 `parity_java_app` 加应用口令、并另带只读口令供容器内读回，python-rpc 的 authority 必须是只读角色加只读口令；键集闭合，未知/缺失键、非十六进制口令、两个角色共用口令、api 收到 owner 凭据或额外键都拒绝。
  2026-10-04 真实 RUN 读回（runtime 已 destroy）：`parity_java_app` 以自身口令登录后 `BEGIN; SELECT id FROM questions LIMIT 1 FOR UPDATE; ROLLBACK;` 成功，`parity_java_read` 同一语句仍 `permission denied for table questions`；`api` 容器实际 `JAVA_DATABASE_USER=parity_java_app`、`python-rpc` 实际用只读角色，两个容器都通过新围栏。
  **身份闸门已解决（2026-10-06 复核）**：上面那条 `ISOLATED_IDENTITY_REFUSED` 已随
  `40dbc654` 修好——`RuntimeIdentityController` 与 `compose.parity-java.yml` 现在都认
  `parity_java_app`，两处一致。实测 `init --target java` → `build` → `prepare-case`
  全通：`papers-v1` 连续两次 prepare 均 OK，`questions-v1` 在全新 runtime 上首次 prepare 也 OK。
  **Java 侧 prepare 已可用。**
  **换 profile 的 prepare 失败（已修，`7babb759`）**：重置前的漂移检查
  `observe(state, resources, profile)` 用的是**本次要装的** profile，而库里还是**上一个**夹具，
  读回必然不匹配，于是同一 runtime 内第二次换 profile 的 prepare 必失败（报 `DOCKER_FAILED`）。
  Python 路径 `environment._prepare` 重置前只做 `_down`、没有这一步，所以只有 Java 侧会踩到。
  改为 `observe(..., check_fixture=False)`：重置前只做与夹具无关的身份/Redis/RPC 链路核对，
  新环境装好后仍由带夹具的完整读回把关。实测 papers-v1 → questions-v1 → questions-v1
  连续三次 prepare 全 OK（修复前第二次起必失败）。
  **仍然跑不通 compare（新定位，2026-10-06）**：修复后 Java 侧已能跑到核心比较，
  但报 `BUNDLE_CONTRACT_MISMATCH` —— 已批准的基线 `fingerprints.schema_heads` 钉的是
  `0036_question_figure_role`，而仓库现在是 `0037_model_usage_cost`（0037 于基线批准之后加入）。
  `fingerprints` 是逐字段严格比对的，且与 target 无关，**因此任何一侧的 compare 现在都过不了**，
  除非重新录制并**重新人工批准**基线——新基线不得由执行者自行批准。
  另：同一 scope 的 Python 侧 prepare 也报 `DOCKER_FAILED`，原因未定位。
  结论：Java 的 HTTP 契约对照在「基线重批」之前无法完成，`scopes.json` 维持 `targets=[python]`。
  **2026-10-08 现状更新**：此处「等待首次人工批准」的候选已由 `a35a606c` 发布为 7 scope／37 份 approved 基线（见「验证状态」）；但因仓库现行 head 已是 `0038_import_batch_items`，这批钉在 `0037` 的基线对现行 head 再次过期，Java compare 仍未通过。`scopes.json` 的 15 个 scope 仍全部 `targets=[python]`、`claims_full_dual=false`。
- `java_environment.py` 复用现有资源全量核验、runtime 锁、used/active、abandon/destroy。每次 prepare 重建专属 PG/Redis/storage；已存在目标的实际身份/权限漂移先拒绝，不通过重建掩盖。放弃已退出 case 会停止该 RUN 的 API，随后可重新准备。
- `compose.parity-java.yml` 使用固定 digest 的 PG/Redis、复用 curated JDK21/Maven3.9.9 Java Dockerfile；不把仓库根或 dotenv 发给 Docker。业务只发布宿主回环 18001；身份 listener 仍仅容器内回环 18002，日常默认关闭。
- 发票和消费前核验容器实际 image、网络/卷/只读 storage、启动参数、jar 字节/hash、jar 内 build、源码字节、fresh PG 权限/角色/schema，以及 HTTP 身份 DTO。物理 SELECT 所有 public 表和 storage 文件 hash；INSERT 必须 PostgreSQL `42501`。owner 的 seed readback 另核固定 fixture。
- Java 票据 build 额外要求 `jar_sha256`、`source_sha256`；未知/不匹配拒绝。复制票据、跨 target/origin/role、重复消费不提供授权。源码 Compose 更新使旧 Java RUN 仅能清理；runtime 私有 recipe 保持精确销毁可用。旧 Python v1 不升级、不借用 Java 身份。
- `suite.py`、`requests/scopes.json` 保持 `targets=[python]`，所有完整双目标声明仍为 false。此入口仅证明资源准备，不代表 compare、baseline 批准、S1-03 或整个 S1-02 完成。历史 approved 0035/0036 未修改。

验证命令：`"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v`；`backend/.venv/bin/ruff check tools/ backend/app/_isolated_settings.py`；JDK21/Maven3.9.9 默认 `backend-java` verify（不外连）。全新真实 RUN 的可重复验收脚本和实际结果保存在本次会话 scratch 报告中。
