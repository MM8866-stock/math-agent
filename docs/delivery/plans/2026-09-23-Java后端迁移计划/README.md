# Java/Python 双实现分阶段实施入口

- **日期**：2026-09-29。
- **状态（2026-10-05 滚动更新）**：阶段 0 已放行；**阶段 1（S1-01～S1-06）验收完成并放行阶段 2**；**阶段 2 的 S2-01、S2-02（含 S2-02.5）验收完成**，S2-03 的试卷与题目两个切片均已取得隔离红/绿证据（S2-03.5 parity 未运行），S2-04～S2-09 与阶段 3～5 未开工。仍不切日常 Java 模式。
- **上位依据**：[Java/Python 双实现建设与维护总计划](../2026-09-23-Java后端迁移计划.md)。本目录细化文件、任务、接口和验收，不能修改总计划已确认的长期共存、A/B/C 独立实现、R 委托与 Alembic 唯一 DDL 边界。

## 1. 阅读顺序与文件索引

| 阶段 | 实施文档 | 任务数 | 本阶段可验收交付 |
|---|---|---:|---|
| 0 | [七份清单与放行依据](阶段0-清单/README.md) | 已有七项产物 | 能力、schema、配置/任务、RPC、版本、运行角色、隔离样本；不是双端运行验收 |
| 1 | [Java 基座与最小 RPC](2026-09-29-阶段1-Java基座与最小RPC实施计划.md) | 6 | 可重复构建、Java隔离目标、A三入口、两个R只读RPC及身份/错误 |
| 2 | [查询、管理与审核](2026-09-29-阶段2-查询管理与审核实施计划.md) | 9 | A26/B12完整同步能力、JPA写入、审核/删除语义、十个已有资产读取入口 |
| 3 | [模型中心与任务隔离](2026-09-29-阶段3-模型中心与任务隔离实施计划.md) | 11 | C24、六类C任务、共享预算/密文、B→C闭环、R/C围栏与模式控制面 |
| 4 | [RPC 完整接入与模式切换](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md) | 10 | R18完整接入、三条导入管线、同一前端、隔离双向切换/失败恢复 |
| 5 | [长期双维护](2026-09-29-阶段5-长期双维护实施计划.md) | 6 | 覆盖门禁、CI分层、基线审批、兼容矩阵和一次受控维护演练 |

合计 **42 个实施任务**。每份文档均包含前置依赖、现有/拟建文件、输入输出、测试先行步骤、失败恢复、验证命令、提交边界与验收条件。代码块是未来设计/测试骨架，不是本轮创建的可运行代码。

阅读顺序：总计划 → 阶段0相关清单 → 当前阶段全文 → 所依赖的前阶段接口 → 对应源码与测试。不能只读一条任务标题后按猜测实施。

## 2. 依赖与放行

```text
阶段0建设门槛
    ↓
阶段1：构建/身份/隔离目标/最小RPC
    ↓
阶段2：A/B同步能力 ─── 四项异步依赖账 ──┐
    ↓                                   │
阶段3：C实现/持久意图/共同围栏 ←──────────┘
    ↓  回验B→C→A；交付唯一模式控制面
阶段4：R18/前端/双向切换/故障恢复
    ↓
阶段5：持续门禁与维护演练
```

- 阶段 2 可以在明确登记未闭环副作用后进入阶段 3；questions-03、reviews-04/05/02 的异步最终验收由阶段 3 回补。这不是在阶段 2 宣称完整业务已经可用。
- 阶段 3 的共享控制结构、锁顺序及 outbox 内部语义是本次**待评审的兼容变更方案**，不是阶段 0 已有 schema；实施前核准，以最新唯一 Alembic head 生成迁移，不预占 revision。
- 阶段 4 只消费阶段 3 的模式控制面，不再造第二个 owner/epoch 数据源。目标进程就绪与业务准入分开，恢复流程不得通过跳过围栏取得“成功”。
- 阶段 5 的无资源检查可以提前准备，但完整维护演练依赖前四阶段实测结果；CI 配置不替代真实运行证据。
- 当前仍保持 Python 日常模式。每阶段建设通过、隔离验收通过、日常部署获授权是三个不同结论。

### 2.1 42 任务执行总表（只作导航）

表中依赖是**直接交付依赖**，传递依赖不重复列；`阶段0`指原清单的建设放行。按箭头推进，无反向开工依赖：S3回验S2、S3-09补齐S3-05的向量激活均是后续验收，不让早期任务等待后期任务才写测试。各任务详情在§1阶段链接的同号标题；本表不另存HTTP归属、字段或错误定义。

验收层级：V0＝静态/覆盖；V1＝无外部资源单测与生成/构建；V2＝授权真实PG/Redis/应用RPC/独立读回；V3＝批准样本逐目标HTTP compare；V4＝授权跨进程故障/模式/真实依赖及UI。列出的层级是**应交付上限及必要层**，不是本轮完成结果。当前状态：S1-01～S1-06、S2-01 为“验收完成”，S2-02 为“实施中（S2-02.1 完成）”，其余统一为“待评审／未执行”，历史探针不勾选业务任务。

| 任务 | 直接依赖 | 开工条件（除通用冻结/授权） | 交付／交接证据 | 验收层级 | 当前状态 |
|---|---|---|---|---|---|
| S1-01 | 阶段0 | 工具链可读、已批准样本可静态使用 | Wrapper校验、错误/身份fixture、真实单测计数 | V0/V1 | 验收完成（S1-06，2026-10-04） |
| S1-02 | S1-01 | 资源runner方案核准；IT另授权 | 私有manifest、DB/容器/角色读回、错目标拒绝 | V1/V2 | 验收完成（S1-06，2026-10-04） |
| S1-03 | S1-02 | 只读账号及合法结果指针fixture | 三A的JPA、独立行读回、stage1-read | V1/V2/V3 | 验收完成（S1-06，2026-10-04） |
| S1-04 | S1-01、S1-02 | proto候选锁/认证提取范围冻结 | 双端生成、presence、共用decode_identity及四码前端展示/红绿提交 | V1/V2 | 验收完成（S1-06，2026-10-04） |
| S1-05 | S1-03、S1-04 | 真实隔离Python RPC可启动 | 两R链路/权限/deadline及stage1-rpc | V1/V2/V3 | 验收完成（S1-06，2026-10-04；契约已升至stage1-rpc-v2） |
| S1-06 | S1-05 | 前五任务证据完整 | 三A/两R覆盖、反例与未验类型交接 | V0～V3 | 验收完成（2026-10-04，放行阶段2） |
| S2-01 | S1-06 | 共享实体/投影冻结 | 七A、seed/readback helper、共同Python基线选择 | V1/V2/V3 | 验收完成（2026-10-04） |
| S2-02 | S2-01 | 可见性/active namespace样本 | 五A、私有材料拒绝/向量排序 | V1/V2/V3 | 验收完成（2026-10-05）：.1～.4、.6 完成（红灯转绿：IT 20/20、参考组 66/66）；.5 解除 parity 镜像阻塞后 19 个用例完成 record/selfcheck/人工批准/compare，Python 17+1+1 PASS、Java 逐 case 17+1+1 PASS（issue_count=0）；S2-03 落定后按当前字节复跑 Java 侧 17+1+1 仍全 PASS（`source_sha256=7f08193cc748…`） |
| S2-03 | S2-02 | 三态patch/锁序确认 | 两B同步事务、旧向量失效、S3依赖卡 | V1/V2/V3 | 验收完成（2026-10-05）：试卷切片 `4216a0b` 与题目切片均取得隔离红/绿证据（QuestionEditIT 12/12，红 7/8 业务失败）；经独立评审修复 6 处契约差异；S2-03.5 的 `stage2-edit-v1` record/selfcheck/人工批准/compare 全 0 DIFF/ERROR 并发布基线 |
| S2-04 | S2-03 | 单项批准/材料证据冻结 | 四B原子服务、权限/回滚、缺向量事实 | V1/V2/V3 | 实施中（2026-10-05）：legacy 路径（编辑/批准/重复关联/驳回）实现并取得隔离红/绿证据（CandidateReviewIT 8/8，报告在 `docs/delivery/reports/evidence/2026-10-05-S2-04-IT-failsafe/`）；**MinerU 路径未实现**（按 DRAFT_NOT_PUBLISHABLE 显式拒绝，不静默降级）；S2-04.5 parity 未运行 |
| S2-05 | S2-04 | 单项服务不自行commit | 全批审核原子证据、成功待刷新ID | V1/V2/V3 | 实施中（2026-10-05）：Java 实现与隔离红/绿证据齐（BatchReviewIT 5/5，报告在 `docs/delivery/reports/evidence/2026-10-05-S2-05-IT-failsafe/`）；S2-05.5 parity 未运行 |
| S2-06 | S2-01、S2-03 | 默认值/共同advisory锁核实 | 三策略入口、单current/跨语言读回 | V1/V2/V3 | 实施中（2026-10-05）：Java 实现、夹具与 ReviewPolicyIT 已交付，隔离红/绿证据齐（6/6）；S2-06.5 parity 未运行 |
| S2-07 | S2-03、S2-04 | 删除引用与逐项提交语义核实 | 三B删除、部分提交/保留文件读回 | V1/V2/V3 | 待评审／未执行 |
| S2-08 | S2-02 | 对象授权/十入口响应策略冻结 | 十A安全句柄、macOS文件/竞态证据 | V1/V2/V3 | 待评审／未执行 |
| S2-09 | S2-05、S2-06、S2-07、S2-08 | 七scope＋stage1-read可执行 | A26/B12并集、四张B→C未闭环卡 | V0～V3 | 待评审／未执行 |
| S3-01 | S2-09 | 24C原路由/副作用冻结 | C语料/假端口、真实IT夹具与批准候选 | V1/V2 | 待评审／未执行 |
| S3-02 | S3-01 | 共享结构/锁序/outbox方案先核准 | 唯一迁移、双端控制/guard、恢复CAS | V1/V2 | 待评审／未执行 |
| S3-03 | S3-01 | 假密钥/本机mock及加密选型审查 | Fernet双向、网络拒绝/脱敏 | V1/V2 | 待评审／未执行 |
| S3-04 | S3-02、S3-03 | provider预读/测试/提交语义冻结 | 九C provider HTTP及revision/audit证据 | V1/V2/V3 | 待评审／未执行 |
| S3-05 | S3-02、S3-04 | purpose/config_hash/引用规则冻结 | 九绑定入口同步链；向量激活交S3-09 | V1/V2/V3 | 待评审／未执行 |
| S3-06 | S3-02、S3-03 | 共享诊断协议/Redis另授权 | 跨端预算许可、attempt/outcome不超卖 | V1/V2/V4 | 待评审／未执行 |
| S3-07 | S3-02、S2-09 | 四B真实调用点/失效事实可回接 | MANDATORY port、业务/intent同提交、202语义 | V1/V2/V3 | 待评审／未执行 |
| S3-08 | S3-03、S3-05、S3-07 | 共同R/B/C锁序已核准 | 三刷新任务、R/C/B迟到零写/新向量 | V1/V2/V4 | 待评审／未执行 |
| S3-09 | S3-05、S3-07、S3-08 | outbox共同语义核准 | 两重建任务/四HTTP、原子active及崩溃恢复 | V1/V2/V3/V4 | 待评审／未执行 |
| S3-10 | S3-02、S3-06 | 真维护角色最小授权获准 | 聚合/留存/权限/双维护不重计 | V1/V2/V4 | 待评审／未执行 |
| S3-11 | S3-04、S3-06、S3-09、S3-10 | 六C/五R全入口围栏齐备 | 四B→C→A回验、24C compare、S4控制面交接 | V0～V4 | 待评审／未执行 |
| S4-01 | S3-11、S1-04 | 当前HTTP/阶段1descriptor冻结 | 18方法字段矩阵/旧新wire，无静态A RPC | V1/V2 | 待评审／未执行 |
| S4-02 | S4-01、S1-05 | 共享校验/错误映射样本可用 | 三入口身份/两读/57code映射、共用前端错误回归与session证据 | V1/V2 | 待评审／未执行 |
| S4-03 | S4-02 | 文件上限/提交边界冻结 | 有界PDF流、断连前后独立读回 | V1/V2 | 待评审／未执行 |
| S4-04 | S4-02 | R派发/控制服务已接围栏 | 五控制RPC、retry/reprocess/delete零重放 | V1/V2 | 待评审／未执行 |
| S4-05 | S4-02 | 发现请求/选项/CAS冻结 | 四RPC、派发失败批次保留/URL拒绝 | V1/V2 | 待评审／未执行 |
| S4-06 | S4-02 | region两分支/产物样本冻结 | 五RPC、PNG全帧、revision/token/暂停证据 | V1/V2 | 待评审／未执行 |
| S4-07 | S4-06、S2-08 | 补图完整事务/资产授权可复用 | 补图RPC→Java A读图、共享文件不误删 | V1/V2 | 待评审／未执行 |
| S4-08 | S3-11、S4-04、S4-05、S4-06 | 控制面恢复/进程证据接口齐备 | checkpoint故障/旧消息/失租恢复矩阵 | V1/V2/V4 | 待评审／未执行 |
| S4-09 | S4-08 | CLI兼容/生产rewrite冻结 | 可信PID/status/退出码、固定8000构建 | V1/V2/V4 | 待评审／未执行 |
| S4-10 | S4-03、S4-07、S4-09 | R18全链及L3各资源授权 | 三管线/前端/双向切换与真实依赖分层报告 | V0～V4 | 待评审／未执行 |
| S5-01 | S4-10 | 全入口/实际符号及scope齐备 | 派生implementation-map、漏项/代理拒绝 | V0/V1 | 待评审／未执行 |
| S5-02 | S5-01、S1-02、S4-10 | runner/模式profile可限定执行 | CI触发矩阵、当次manifest/零计数拒绝 | V1/V2/V3/V4 | 待评审／未执行 |
| S5-03 | S5-01 | 候选审批/规则摘要可绑定 | 故意DIFF→修复/批准→共同compare | V1/V3 | 待评审／未执行 |
| S5-04 | S5-02 | 支持/拒绝版本组合获批准 | schema/proto交叉矩阵、回切不downgrade | V1/V2/V4 | 待评审／未执行 |
| S5-05 | S5-03、S5-04 | 已批准role规则/专属样本 | 单case纵向维护、DB/向量/切换及审批 | V0～V4 | 待评审／未执行 |
| S5-06 | S5-05 | 真实证据包/限制齐备 | 原位指南/源码对照、脱敏交接及资源清理 | V0～V4 | 待评审／未执行 |

### 2.2 状态、完成与单切片handoff

- 状态仅由证据推进：待评审／未执行 → 已核准待开工 → 实施中 → 已完成某层待验（写明V层/阻塞） → 任务验收完成。失败写阻塞原因，不删原失败记录；未授权IT写未运行，不写skip通过。当前 S1-01～S1-06、S2-01、S2-02 已验收，S2-03 两个切片已取得隔离红/绿证据但 S2-03.5 parity 未运行，其余业务勾选仍未执行。
- “步骤完成”须有当前源码/fixture指纹、命令/退出码、非零测试计数或明确静态断言；红灯另有预期业务失败、绿灯另有同命令复测。配置缺失、生成器缺失不算行为红灯。任务完成须覆盖所有必要层、独立后态/失败后态、调用方和交接条件；阶段放行另按各计划，不等于日常部署获准。
- S1-01在无资源条件用已有批准样本/源码静态fixture取黄金错误，不依赖S1-02录制；S1-02交付后再用真实参考复核。S2四项B→C只验同步，最终闭环由S3-11回验；S3-05可交同步绑定和“待重建”证据，不宣称S3-09前active已完整验收。保留这些单向交接避免依赖环。
- 每个切片handoff必须包含：任务/步骤ID；核准范围和未决事项；HEAD＋所触dirty摘要；准确文件/符号及消耗/产出签名；fixture前态/动作/HTTP与code/独立SELECT后态（含失败）；schema/proto/build/role/epoch/token安全证据；红/绿/IT/compare命令与报告sha256/计数/批准ID；未运行层与资源授权范围；恢复入口/失败先查项；提交边界与他人改动保留情况。交付摘要引用原事实源，不复制第二份清单。

## 3. 跨阶段接口责任

本表只导航接口事实源，不维护另一份实现定义。

| 接缝 | 定义/所有者 | 使用方与禁止事项 |
|---|---|---|
| HTTP身份/错误、Wrapper、隔离测试runner | 阶段1 S1-01/02 | 阶段2～5复用；不得让测试默读日常DSN或全skip后通过 |
| `.proto`、Python身份解析、Java RPC客户端及配套前端错误展示 | 阶段1 S1-04/05；完整方法在阶段4 S4-01 | S1-04同步交前端映射/单测，S4-02共用展示回归、S4-03/04写结果未知提示、S4-10真实UI回验；唯一proto包/服务，integration/python客户端复用；A/B/C不能通过它整体代理 |
| `MutationResult`与B向量失效事实 | 阶段2 §3 | 阶段3接入同事务intent；禁止空壳“queued=true” |
| `EmbeddingRefreshPort.requestQuestion/requestCandidate` | 阶段3 §4.1 | 阶段2实际写服务回接；无事务拒绝，正文/审计/intent同提交 |
| `RuntimeModeControl`与`RuntimeFence` | 阶段3 §4.2～5 | 阶段4CLI协调、阶段5回归；单一DB权威、epoch/token围栏 |
| A资产授权/安全文件句柄 | 阶段2 S2-08 | 阶段4动态产物生成后的GET；不能返回任意路径即直接读取 |
| 模式CLI、进程身份、就绪与恢复 | 阶段4 §4.3、S4-08/09 | 阶段5按实际实现维护指南；本轮所有新命令不可运行 |
| scope/case/approved与结果汇总 | 现有parity＋阶段1/4环境扩展、阶段5门禁 | 固定样本逐目标恢复，明确直接/委托；全局claims_full_dual保持false |

## 4. 每个切片的执行清单

- [ ] 保存当次HEAD、相关工作区diff及受影响契约摘要；保留他人改动，不暂存整个目录。阶段清单的旧行号仅作定位线索。
- [ ] 阅读任务范围内的真实源码、调用方、测试与安全规范；确认本切片的依赖已经实际交付。
- [ ] 先写独立业务断言与失败样本，运行并确认因缺失行为失败；缺工具链/网络/数据库不是业务红灯。
- [ ] 实现最小完整切片，明确事务所有者、提交点、派发、文件清理、身份和错误；有未批准产品变化先确认，不默改共同契约。
- [ ] 运行无外部资源测试；经授权再做真实 PostgreSQL/RPC/HTTP/Redis/并发/文件或外部依赖验收。无授权只报告完成的层级。
- [ ] 检查case×target覆盖、独立数据读回和负例检出，人工审阅新基线/例外；不以两边都错却相同作为通过。
- [ ] 自查最终diff、需求覆盖、影响调用方；高影响实际改动按项目规则一轮独立评审，修复具体问题后复测，不循环扩张评审。
- [ ] 原位更新阶段清单/计划状态，实际证据记入当日 `docs/delivery/reports/` 并更新索引。未运行不勾选通过，不把报告原文复制成新事实源。
- [ ] 按可验收逻辑批次提交；前端实际修改遵守项目即时本地commit约定，本轮文档不触发前端提交。
- [ ] 主工作树重启项目要求的应用服务并验证status、health与`/imports`；销毁本次授权隔离资源，不改日常模式、不回滚正常业务数据。

## 5. 验证层级与资源授权

| 层级 | 允许得出的结论 | 不能替代 |
|---|---|---|
| 文档链接/源码路径/任务覆盖 | 计划结构完整、引用正确 | 代码生成、编译、运行正确 |
| 工具单测与Java/Python单测 | 当前测试断言通过 | 真实库事务、真实RPC、进程角色 |
| JPA/JDBC/PostgreSQL集成 | 对应实体/SQL/约束已实测 | 未引入实体、HTTP完整行为 |
| Python/Java HTTP compare | 指定scope/case/schema/fixture行为一致且独立断言成立 | 未覆盖接口、异步最终效果、人工UI |
| R/C任务和模式故障测试 | 对应角色、围栏、恢复场景已验证 | 真实供应商可用性或未来版本 |
| 三管线、真实依赖与前端验收 | 明确列出的真实流程可用 | 未测平台/配置以及未授权日常切换 |

**当前可用命令**仅以现有工具README和服务脚本为准。详细计划中的Wrapper、profiles、RPC、scope、模式与门禁命令只有对应任务实现后才可使用。

**当前环境入口（父agent本轮新登录shell再次核对）**：Homebrew JDK `21.0.12.1`，Maven `3.9.9` 安装于 `~/Tools/apache-maven-3.9.9`，`JAVA_HOME=/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home`；`mvn`可用。Wrapper、`postgres-it/rpc-it` profiles和模式命令仍拟建。未来启动构建shell可显式设 `export JAVA_HOME=/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home; export PATH="$JAVA_HOME/bin:$HOME/Tools/apache-maven-3.9.9/bin:$PATH"`，本轮不运行Maven。

历史Zulu21.0.7、独立wire/JPA探针与现有14项Java离线单测的证据边界仍由[05版本矩阵](阶段0-清单/05-版本矩阵与验证计划.md)原位维护；不因工具现在可读就推断gRPC生成、应用RPC或全实体映射通过。阶段0冻结的80入口（A26/B12/C24/R18）、11 Celery任务、37线性revision/唯一`0036_question_figure_role` head、36表仅作当时起点；实际建设重新冻结源码漂移、从最新唯一head迁移，不预占revision。

未来所有Docker命令显式设置：

```bash
unset DOCKER_CONTEXT
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"
```

这两行只固定端点，不授予资源操作许可。临时文件/报告原件放 `$PI_SCRATCH_DIR`。真实隔离资源创建、数据重置、故障注入、外部付费/采集调用、日常模式切换分别按当次授权执行；不读取/导出日常 `.env`、不清公共Redis、不修改真实题库做破坏性验证。

## 6. 文档状态与下一步

阶段0原清单继续原位滚动维护；本次没有复刻另一套归属清单或改写历史审批。阶段 1 已于 2026-10-04 完成并放行阶段 2；阶段 2 现由 S2-01、S2-02 验收完成（S2-02.5 于 2026-10-05 解除 parity 镜像阻塞并完成），S2-03 两个切片已取得隔离红/绿证据但 **S2-03.5 parity 未运行**，下一步按阶段 2 S2-04 继续；阶段 3 共享控制结构/锁顺序/outbox 兼容方案仍待评审。新功能/权限/预算计费等超出既有契约的选择不由实施者擅自决定。阶段3对当前未接入诊断预算的HTTP入口默认保持原行为，不把“内部服务已存在”误写成“所有路由已计费”。

文档完成不等于42个任务完成：当前 S1-01～S1-06、S2-01、S2-02 已验收，S2-03 两个切片已取得隔离红/绿证据（S2-03.5 parity 受阻），其余 checkbox 保持未执行，只有取得对应证据后才能更新。

### 6.0 S2-05 的续跑入口（2026-10-05）

S2-04 的 legacy 路径已绿灯，S2-05（批量审核全批原子性）未开工。

**Python 契约（已核实）**
```
POST /api/v1/reviews/batch
body: {action: "approve"|"reject"|"delete", items: [{id, version, question_version?, bundle_hash?, content_hash?}] (1..100), reason?: str<=4000}
resp: {"action": <action>, "processed": <n>}
```
`backend/app/api/reviews.py:94` 的 `batch_reviews`：
1. 重复 id → 400 `VALIDATION_ERROR`「Duplicate candidate IDs」
2. `action == "delete"` 且非管理员 → 403 `PERMISSION_DENIED`「Administrator permission required」
3. `reason = (body.reason or "").strip()`
4. **先按 `str(id)` 排序，对每一条做 `candidate_for_mutation` + `assert_version` + `linked_question(for_update=True)`**，
   再判定 `required`（status=review_required 且无关联正式题）或 `provisional`（status=approved 且关联题是 provisional）；
   两者都不是 → 409「Candidate is no longer awaiting review」；provisional 且 `item.question_version != question.version`
   → 409「Formal question version conflict」；`delete` 且非 required → 400「Only unpublished candidates can be deleted」。
   **任何一条失败整批回滚**，不出现部分成功。
5. 再逐条执行：approve →（legacy 候选先按 `_presentation` 修补未校验内容，空题干 → 400「Candidate stem is empty」）→
   `approve_candidate`；reject → `reject_candidate`；delete → 写 `review.deleted` 审计后删行。
6. 返回 `{action, processed: len(candidates)}`。

**下一步**
1. 在 `CandidateReviewService` 里把单条 approve/reject 的「已锁候选」执行体抽成私有方法，批量与单条共用。
2. 新建 `BatchReviewService`：先做第 4 步的全部校验（按 id 排序），再执行第 5 步；`delete` 需新增候选行 DELETE 授权。
3. 夹具与请求套件：`stage2-review-write-v1` 复用（scope 已注册），补 `B-review-batch-*` 用例；
   覆盖「第二项版本陈旧 → 409 且前项零变更」「重复 id → 400」「普通用户 delete → 403」。
4. `BatchReviewIT` 取红/绿；`test_java_contract.CLASSES` 登记新 IT 类。

### 6.1 S2-04 的续跑入口（2026-10-05）

S2-04.1 与 S2-04.2 已完成并提交，S2-04.3 的 Java 实现未开工。

**已完成**
- `fixtures/stage2-review-write.json`（由读取夹具派生，含 legacy 待审 / MinerU 初始 / 重解析 /
  已取消任务 / 历史结果 / 已取代 / 他人创建 / 重复关联 / 已批准九类候选），profile
  `stage2-review-write-v1` 已在全部 dispatch 表接线（提交 `dfd173e`、`4e50136`）。
- `requests/stage2-review-write.json` 11 个 case + scope（`reviews-04/05/07/08`，
  `targets=["python"]`，`claims_full_dual=false`）；工具测试 511 项全绿。
- `CandidateReviewIT` 8 项；**红灯已取**：8/8 失败、全部 403 `ACCESS_DENIED`
  （写方法未在 `SecurityConfig` 放行），原始报告在
  `docs/delivery/reports/evidence/2026-10-05-S2-04-IT-red/`（提交 `2220a02`）。

**夹具里的候选 ID（IT 与套件都用这些）**
| 别名 | ID 尾号 | 前态 |
|---|---|---|
| LEGACY | `…0101` | legacy 待审，无 MinerU 证据（走普通批准路径） |
| MINERU | `…0102` | MinerU 初始候选，创建者可见；`bundle_hash=1×64`、`content_hash=2×64`、`region_revision=bound=4` |
| LINKED | `…0108`→ 实际为 `…0110` | 已关联暂定正式题（关系 `7c…102` → 题 `3c…106`，provisional v1） |
| OTHER | `…0107` | 他人创建（`user` 得 403） |
| CANCELLED | `…0104` | 所属任务已取消（422 `DRAFT_NOT_PUBLISHABLE`） |
| 目标正式题 | `3c…101` | 重复关联目标 |

**四个 B 入口与请求体**
```
PATCH  /api/v1/question-candidates/{id}                 CandidatePatch（version + question_type/stem_text/options_json/answer_text/solution_text/formulas/figures）
POST   /api/v1/question-candidates/{id}/approve         ReviewAction（version, question_version?, bundle_hash?, content_hash?）
POST   /api/v1/question-candidates/{id}/link-duplicate  DuplicateLink（+ question_id）
POST   /api/v1/question-candidates/{id}/reject          RejectCandidate（+ reason，默认 "" 上限 4000）
```

**下一步**
1. 读 `backend/app/services/questions/review.py`（700 行）的
   `candidate_for_mutation`/`update_candidate`/`approve_candidate`/`link_duplicate`/`reject_candidate`/
   `append_review_audit` 与 `_copy_candidate_content`/`_approve_mineru_candidate`/`_link_mineru_duplicate`/
   `_reject_mineru_candidate`，以及 `publishing.py`(355) 与 `source_review.py`(1008) 的 hash/人工证据规则。
   已核实 `candidate_for_mutation` 的顺序：取候选 → 锁 `import_jobs` → `authorize_review_candidate`
   （未发布材料走 `assert_mineru_actor`，取消任务抛 422）→ 锁 `papers` → 历史结果抛 422 → 再取候选加锁。
   `assert_version` 的消息是 `Question candidate version conflict`。
2. 新建 `CandidateReviewService` / `domain/PublicationRules` / `persistence/PublicationRepository`，
   扩展 `ReviewController`/DTO，复用 `ReviewVisibility`。
3. `SecurityConfig` 放行 `PATCH`/`POST` 到 `/api/v1/question-candidates/**`（当前只放行 GET，
   这是红灯 403 的直接原因）。
4. 绿灯后按 §4 的清单提交，再补 S2-04.5 的 parity 对照。

### 6.2 S2-03.5 的受阻原因与恢复入口（2026-10-05）

- **受阻**：parity 工具把宿主端口 **18000** 写死在 `compose.parity.yml`，同一时刻只能有一套 parity runtime。
  当前另有一套 parity runtime（`mathagent-parity-817a688a7fc9`，非本会话创建）在运行并占用 18000，
  因此本会话的 parity runtime 无法启动 api 容器（`up -d --wait --no-deps api` 报
  `Bind for 127.0.0.1:18000 failed: port is already allocated`，工具层表现为 `DOCKER_FAILED` / `PREPARE_FAILED`）。
  本会话创建的 parity 资源已销毁，残留为 0。
- **已修并提交**（`3208042`）：`questions_seed.checked` 的 `loads_strict` Decimal 陷阱（会让 `stage2-edit-v1`
  在容器内直接 `INVALID_FIXTURE`）、`requests/stage2-edit.json` 的 `Content-Type` 触发 `CONTROL_HEADER`、
  `test_seed` 的旧身份断言。工具 507 项全绿。
- **已定位的契约差异**：`B-question-edit-001` 曾读到 `$.version=3`（期望 2）。根因是 Python
  `update_question` 里 `await db.execute(delete(QuestionEmbedding))` 的 autoflush 会把当时的脏列冲成
  UPDATE #1，而 `updated_by` 在其后才赋值、由 `flush()` 冲成 UPDATE #2，于是**内容编辑一次递增两个版本**；
  试卷编辑与非内容字段编辑仍只递增一次。修法是把 `updated_by` 赋值移到 DELETE 之前，使一次编辑只递增一次
  （`backend/app/services/questions/editing.py`，另补 `test_patch_content_edit_bumps_version_exactly_once`）。
  该修复当前在工作区未提交。
- **恢复入口**：等 18000 端口释放后，重建 python target 的 parity runtime →
  `run_suite.sh record --runtime "$RUN" --scope stage2-edit-v1` 应得 0 DIFF/ERROR →
  selfcheck → 人工批准 → compare → 发布 `recordings/approved/stage2-edit-v1/`。
