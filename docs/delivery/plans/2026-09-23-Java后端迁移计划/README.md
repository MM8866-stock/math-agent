# Java 主后端后续实施入口

- **修订日期**：2026-10-06。
- **状态**：**J2 已完成**（唯一例外：HTTP 契约对照 parity compare 待基线重批，见 §1.1）；
  **J3 已完成**（J3-1 **17/17**、J3-2 **4/4** 条路由，
  J3-3 计划点名的 RPC 入口全部交付，前端调用的路由已全部覆盖，五个验收缺口全部关闭）；
  **J4 进行中** —— 备份恢复验证与保留业务隔离集成矩阵已在专属隔离资源执行通过，
  目标环境的停机演练与正式切换尚未执行。
- **切换点**：只有 `BACKEND_INTERNAL_URL` 一个变量（前端 rewrite 目标），回滚就是改回去。
  **`worker`/`beat` 必须继续运行** —— 组卷网发现与逐题 LLM 这些保留的 R 能力仍由 Python Celery 执行，
  Java 不消费这些任务。
- **范围唯一来源**：[Java 主后端单次切换计划](../2026-09-23-Java后端迁移计划.md)。原职责不变，组卷网逐题 LLM 保留；向量/自动去重、不稳定识别管线和未接入旧模块仅暂停范围外未完成工作，已有成果保留。
- **核对基准**：迁移工作树 `feat/java-dual-backend`，本轮核对到 `f1949e8e`。实施前重新读取 HEAD/diff
  与实际验证证据，不以本页覆盖并行进度。

## 1. 当前应当做什么

**下一步是 J4**，按[阶段4现行计划](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md)推进：

| J4 工作项 | 状态 |
|---|---|
| 备份与恢复验证 | **已完成**：在专属隔离 runtime 上执行，迁移版本与关键表计数一致，见[原始输出](../../reports/evidence/2026-10-06-J4-备份恢复验证/backup-restore.txt) |
| 保留业务隔离集成矩阵 | **已完成**：25 次 run、249 条用例全绿（24 次 `backend-tests` + RPC 组 40 条），见[J4-1 报告](../../reports/2026-10-06-J4-1-隔离集成矩阵.md) |
| 前端切换机制 | **已实测**：`BACKEND_INTERNAL_URL=http://127.0.0.1:18001 npm run build` 产出的 rewrite 指向 Java，客户端 bundle 不含该地址；并修好只查 Python 默认目标的泄漏守卫 |
| 停机演练 | 隔离资源上已做一版；目标环境真实停机未执行——**且当前不具备条件**：跑着的 uvicorn/next-server 不归 `app-services.sh` 管（pid 文件是旧的），stop 停不掉、start 会抢已占端口，需先核对归属，见操作说明 §2.3 |
| 部署步骤与操作说明 | 已起草：[J4 切换操作说明（待执行）](../../reports/2026-10-06-J4-切换操作说明（待执行）.md) |
| 正式切换 | **未执行**，需窗口授权 |

切换本身是部署参数（`BACKEND_INTERNAL_URL` 指向 Java），不是前端代码改动。

### 1.1 J3 交付与已关闭的验收缺口

五个验收缺口全部关闭并有隔离证据；隔离 `rpc-tests` **40/40**，`mvn verify` 全绿。

| 缺口 | 证据 |
|---|---|
| 取消发现的 409 终态分支 | [J3-3d](../../reports/2026-10-06-J3-3d-取消发现终态分支隔离验收.md) |
| 成功删除 | [J3-3i](../../reports/2026-10-06-J3-3i-成功删除验收记录.md) |
| 成功重试 | [J3-3j](../../reports/2026-10-06-J3-3j-成功重试验收记录.md) |
| 原页预览成功渲染 | [J3-3k](../../reports/2026-10-06-J3-3k-原页预览成功渲染验收记录.md) |
| 成功重处理 | [J3-3l](../../reports/2026-10-06-J3-3l-成功重处理验收记录.md) |

**仍未验收**：J3-1 的 6 条出站路由（`PATCH`/`probe`/`discover-models`/`{id}/test`/
`GET {id}/models`/`activate` 对话分支）只验到失败路径。**2026-10-06 把「本地替身」这条路走到底后确认它不可行**，
门槛比原先记的更硬：

1. `ProviderTargets.normalizePublicUrl` 要求 **https** 且端口**只能是 443 或不写**
   （`parsed.port() != null && parsed.port() != 443` 直接拒）；
2. 出站客户端用 `SSLContext.getDefault()`，走标准信任库与主机名校验 —— 自签证书过不了；
3. 隔离 runtime 的容器是**非 root（uid 10001）、CapDrop ALL、只读根文件系统**，
   **绑不了 443**（<1024 需要特权），容器安全基线本身也不允许放宽。

三条合起来意味着：本地起的替身无论怎么摆都过不了准入。**成功路径必须有真实的外部
https:443 端点（且证书被 JVM 信任）**，即计划里说的「真实外部提供方」，**需另行授权**。
在拿到授权之前不得声称这些路由已验收；失败路径覆盖的正是真正的风险面（SSRF 守卫、
DNS 解析、连接、响应判定），另有 `PinnedHttpsClientTest` 等单测覆盖客户端的成功收发。

J3-2 的 `today`/`7d`/`30d` 相对窗口与按月分桶仍未验（夹具时间戳写死，需要跨 60 天的夹具；**执行者可自建，不算授权项**）。

**完整的待授权/待拍板清单**（9 项，逐条回仓库取证）见[切换就绪核对单](../../reports/2026-10-06-切换就绪核对-前端调用与Java路由覆盖.md) §当前的就绪状态——除上面两条外还包括：迁移分支与 main 已分叉（main 领先 54 个提交、schema head 是 `0038_import_batch_items`，一旦集成按 0037 批的基线立刻作废）、H1～H3 元数据分支是否纳入（与 main 的 0038 同挂 0037，合并会双 head）、真实登录身份验收（本机 `AUTH_BYPASS_FOR_TEST=1`，403 路径无法验证）、保留期维护任务的真实 DELETE（需维护库角色）、开发库遗留的测试单价与 append-only 明细。此处不重复。

**Java 侧 HTTP 契约对照（parity compare）仍未跑通**：工具 README 记的那个身份闸门阻塞已过期
（随 `40dbc654` 修好），本轮实测发现并修掉了另一个真实缺陷——同一 runtime 换夹具 profile 的
prepare 必失败（`7babb759`，修复后连续三次换 profile 的 prepare 全 OK）。但对照本身仍过不了：
已批准基线的 `fingerprints.schema_heads` 钉在 `0036_question_figure_role`，仓库已是
`0037_model_usage_cost`，该字段逐字段严格比对且与 target 无关，所以任何一侧的 compare 都过不了。
**重新录制候选后必须人工批准新基线**，不能由执行者自行批准。**候选已按当前 HEAD 录好**（9 个 scope 共 37 份，全部在 `0037_model_usage_cost` 上；两个 rpc scope 的 `PREPARE_FAILED` 已定位并修好，其过期用例已按仓库既定做法新建 `stage1-rpc-v3` 处理——不动 v1/v2 与历史基线，录得 2 PASS / 0 DIFF），人工那一步只剩「审阅 + 改 `state`/`approval`」。详见
[Java 侧 HTTP 契约对照阻塞排查](../../reports/2026-10-06-Java侧HTTP契约对照阻塞排查.md)。

### 1.2 前端 `/imports` 调用的覆盖情况（2026-10-06 重新核对）

`frontend/src/lib/api/imports.ts` 有 **19** 条 `/imports…` 调用，Java 覆盖 **13** 条，
**7 条**属于范围外或死调用：

| | 路由 |
|---|---|
| Java 覆盖（13） | `/imports`、`/imports/{jobId}`（含 DELETE）、`cancel`、`retry`、`reprocess`、`pages/{pageNo}/preview`、`batches/{batchId}`、`batches/{batchId}/cancel-discovery`、`recognition-options`、`zjw-batches`、`regions/{questionKey}/preview`、`bundles/{questionKey}/{resource}`（`resource` ∈ `pdf` / `figures/{id}` / `images/{id}`） |
| 范围外（6） | `/imports/file`（上传）、`/imports/{jobId}/regions`、`regions/confirm`、`regions/reopen`、`recognition-evaluation`、`recognition-evaluation/{questionKey}/evaluation` |
| 死调用（1） | `/imports/split-options` —— **Python 也没有这条路由**，属既有死调用，不是缺口 |

范围外 6 条全部落在已暂缓的识别/区域管线（见范围表 B 组），不是本期交付缺口。

### 1.3 已固定的排查入口（后续复用，别再从头摸）

- **RPC 502 三个来源**：`RpcErrorMapper.map` 的 catch（会打印）、`PythonCapabilitiesClient.call`
  的通用 catch（会打印）、以及 **transport 兜底分支（什么都不打印）**。三处都没有堆栈，
  就说明是「Python 侧未捕获异常 + 无 trailer」→ Java 落到兜底分支。
  Python RPC 服务的完整 traceback 在 `rpc-faults/rpc-<fault>.log`。
- **fail-closed 白名单三处必须同步**：`app/rpc/errors.py` 的 `SAFE_READ_MESSAGES`、
  `RpcErrorMapper.SAFE_MESSAGES`、`test_java_contract.SAFE_MESSAGES`；
  动态文案（如 `Discovery is already terminal: <status>`）走终态前缀规则。
  被拒文案的 `RPC_MESSAGE_REJECTED` 打印已常驻 `errors.py`，`Docker.call` 的失败诊断也已常驻。
- **只读/写入会话的分类看实现是否取锁**，不是有没有改数据：`SELECT ... FOR UPDATE`
  在只读事务里会被 PostgreSQL 直接拒绝（`GetRecognitionOptions` 就因此移入写入会话）。
- **IT 类不能按「同一夹具」随意合并成一次 run**：一次 run 只装一次夹具，
  而 `QuestionDeletionIT` 会删掉 Q1、`PaperEditIT` 会改试卷标题，
  同一次 run 里后跑的 `QuestionReadIT`/`QuestionQueriesIT` 仍按原夹具断言 → 红。
  实测读类 7/9 与 3/4 红、写类全绿，逐类单跑全绿。**按实际可共存的 IT 集分组**，
  会破坏夹具的类单独跑；这是测试分组约束，不是产品缺陷。
- **隔离 runtime 运维陷阱**：每次 `create` 按源码内容构建新镜像（约 1.7 GB/个），攒满会写满
  Docker 磁盘，表现为 `pg` 容器 `initdb: No space left on device`，而 runner 只报
  `TEST_DOCKER_PG_NOT_READY`。处置：删除**未被任何容器占用**的 `mathagent-s1-test:*` 镜像，
  不 `docker system prune`、不动卷。

后续仅保留三个阶段：

| 阶段 | 可使用的交付 | 依赖与当前状态 | 计划 |
|---|---|---|---|
| J2：保留业务收口 | 题库/试卷管理、适用候选审核 | **已完成**：J2-1 核查、J2-2 资产/删除收口、J2-3 组卷网候选写路径，均有隔离证据 | [阶段2现行步骤](2026-09-29-阶段2-查询管理与审核实施计划.md) |
| J3：模型与组卷网闭环 | Java 管理配置/用量费用，组卷网逐题经 Python 执行并由 Java 审核入库 | **已完成**：J3-1 **17/17**、J3-2 **4/4** 条路由全部交付（另有 Fernet、SSRF 准入/解析、出站传输三块前置）；J3-3 计划点名的 RPC 入口全部交付，五个验收缺口全部关闭 | [阶段3重写计划](2026-09-29-阶段3-模型中心与任务隔离实施计划.md) |
| J4：集成验收与一次切换 | 保留业务在 Java 主入口可用，完成隔离停机演练，再经授权实际切换 | **进行中**：备份恢复验证已通过；隔离集成矩阵、停机演练、部署步骤与正式切换未执行 | [阶段4重写计划](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md) |

[阶段5文件](2026-09-29-阶段5-长期双维护实施计划.md)现仅维护本期结束条件与后置事项，**不是第四个必做阶段**。远期功能不拆实施任务，不预建基础设施。

## 2. 复用已有交付，不重做、不冒充新验收

| 既有工作 | 新范围处理 |
|---|---|
| S1-01～S1-06 Java 基座、鉴权/JPA/错误、两个 R 读 RPC | 复用；[阶段1报告](../../reports/2026-10-04-S1-06阶段1门槛与交接验证.md)是历史证据 |
| S2-01 查询、S2-02 审核读取、S2-03 编辑及已有基线 | 已完成且验证通过的实现保留，包括已有相似查询，不主动停用；[S2-01](../../reports/2026-10-04-S2-01题目与试卷关联读验证.md)、[S2-02.5](../../reports/2026-10-05-S2-02-05审核读取流程对照与批准基线验证.md)、[S2-03](../../reports/2026-10-05-S2-03正式题版本化编辑实施记录.md)；保留代码不等于承诺切换后完整可用 |
| S2-04 普通候选、S2-05 批量审核、S2-06 策略 | 保留已有实现和局部隔离证据；补保留业务缺口与组卷网候选契约验证，仅实际解耦时补无向量场景，不把旧绿灯冒充新范围完成 |
| S2-07 单题删除 | 复用；试卷删除与引用保护仍需收口 |
| J2-1 成果核对与阻塞核查 | 结论见[J2-1 报告](../../reports/2026-10-05-J2-1成果核对与阻塞核查.md)与[四张 C 依赖卡](../../reports/2026-10-05-阶段2到阶段3的四张C依赖卡.md) |
| J2-2 资产读取与试卷删除收口 | 证据 `evidence/2026-10-05-J2-2-{asset-reads,candidate-review-cache,paper-deletion}/` |
| J2-3 组卷网候选写路径 | 证据 `evidence/2026-10-05-J2-3-zjw-candidate{,-red}/`；MinerU 候选仍按范围拒绝 |
| J3-1a～n 模型中心 | 逐切片报告 `reports/2026-10-0{5,6}-J3-1{a..n}-*.md`（Fernet 前置、提供方与绑定共 17 条路由） |
| J3-2a～c 用量与费用 | `reports/2026-10-06-J3-2{a,b,c}-*.md`（定价、用量任务明细、用量总览与任务明细） |
| J3-3a～h 组卷网 RPC | `reports/2026-10-06-J3-3{a..h}-*.md`；证据 `evidence/2026-10-06-J3-3{a..h}-*/` |
| S2-08 标准 PDF/题图/候选图与区域材料工作 | 静态资产与区域材料已有成果均保留，只暂停范围外未完成工作；未提交改动由原会话交接，不删除或混入本次提交 |
| 旧 S2-09 A26/B12 全覆盖与四项向量异步依赖 | 替换为 J2 的保留业务验收；不再等待向量刷新和全部区域入口 |
| 旧 S3/S4/S5 | 以重写文件为准；不要求 C24/六任务/R18、双向切换和长期双维护全部完成 |

当前源码比阶段0的 80 接口清单多出识别实验、来源图、用量与定价等入口。J2-1 在原[接口清单](阶段0-清单/01-接口盘点与双实现归属.md)核对相关入口，分别记录完成度、本期支持范围及真实阻塞；不另造第二份永久清单，不用端点比例作为业务完成率。

## 3. 执行与提交规则

1. 一次推进一个能独立验收的切片，依次写断言、实现、复测、检查最终 diff、记录实际证据并提交，不长期堆“代码完成但未对照”的半成品。
2. 正式范围只引用总计划；新增产品选择、费用策略或数据语义不能由实现者猜测。下一切片开始时才补齐它需要的精确契约，不重新铺开整套大计划。
   对已完成且验证通过的部分仅复用证据及必要回归，不重复实现；每项依赖修改须列具体失败证据和最小影响范围，无阻塞不改代码。不统一停用暂缓功能，也不承诺其切换后完整可用。
3. 旧基线不直接改写为新行为。新范围引起的必要契约变化记录原因；相关新候选基线须人工审阅批准，暂停能力不用补齐 parity。
4. 权限/持久化/费用/复杂并发实际改动按项目约定最多一轮范围明确的独立评审；修复具体问题后复测，不因阶段名称增加评审轮数。
5. 证据放 `docs/delivery/reports/`，原始日志和临时脚本放会话 scratch；报告写明 revision、夹具、命令、计数、未运行层级。
6. 不改日常 `.env`，不使用日常 PostgreSQL/Redis/storage 跑破坏性样本，不 prune；不提交并行会话的业务代码/夹具。
7. 本次仅改计划；后续业务实现与正式切换分开授权。代码交付所要求的主工作树正常重启不等于 Java 切换。

## 4. 共用验证入口（将来实施时执行）

以下均是待运行的验证命令，不是本次文档改写的通过记录。先按[工具 README](../../../../tools/migration_parity/README.md)和[联调指南](../../../guides/前后端联调测试指南.md)准备专属环境；新 IT 必须先在 runner 登记真实类/夹具，不能依赖零计数成功。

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

- 真实 PG/RPC 用 `tools/migration_parity/test_environment.py` 的专属 runtime 与切片实际 IT 类执行；模板见各阶段，不直接对日常 DSN 运行。
- HTTP 对照复用 `tools/migration_parity/run_suite.sh` / `tools/migration_parity/parity.py`；按保留用例先 record/selfcheck，批准后 compare。已有只声明 Python target 的 scope 不能假称整套 Java suite 已通过。
- 真组卷网站点、私有 Cookie 和付费模型另获授权；先用固定来源样本/本机模型替身取得确定性链路证据，最终外部实测单独记录。
- 前端改动前读当前安装 Next.js 的对应指南；每个可独立验收的前端切片遵循项目本地提交要求。

## 5. 本次计划改写的历史导航

[阶段0清单](阶段0-清单/README.md)保留 schema、接口、协议与样本参考；[阶段1计划](2026-09-29-阶段1-Java基座与最小RPC实施计划.md)保留已交付过程。它们的旧“全范围、运行模式、后续阶段”条款不能覆盖新总计划。阶段2～5的旧正文折叠为历史参考，保留适用的契约和交付记录；执行仅以折叠区之前的现行 J2/J3/J4 步骤为准，不执行旧任务勾选和旧放行条件。
