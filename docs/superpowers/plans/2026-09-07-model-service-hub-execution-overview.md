# 模型与 AI 服务中心：实施总览

> **程序状态：** 原分支 A/B/C 实施与隔离验收已完成；保留分支与工作树，未合并、推送或部署
>
> **最后同步：** 2026-09-13
>
> **更新规则：** 本文只记录已经提交且有验证证据的完成状态。未提交的工作树改动可以标为“进行中”，但绝不等同于 Task 完成；最终完成必须以对应提交、Focused verification 和集成验证为准。

## 1. 唯一导航入口与事实层级

本文件是模型服务中心的项目级导航、依赖图和执行状态入口，不替代详细设计或逐 Task 契约。

1. [重构设计规格](../specs/2026-09-07-model-service-hub-redesign.md) 是需求、架构和安全语义的事实源。
2. 本总览是跨阶段状态、闸门和并行边界的事实源。
3. [A 计划：一致性、安全与向量沙盒](2026-09-07-model-service-hub-foundation.md)、[B 计划：LLM 纳管与正式切题](2026-09-07-model-service-hub-llm.md)、[C 计划：调用监控与审计](2026-09-07-model-service-hub-observability.md) 是精确文件、接口、测试和提交边界的事实源。
4. Git 提交与 CI/Focused verification 输出决定一个 Task 能否标记为“已验证”；`.superpowers/sdd/` 的 ledger 仅用于当前执行上下文，不作为可共享的完成证据。

## 2. 当前可验证状态

| 范围 | 状态 | 可追溯证据 / 当前闸门 |
| --- | --- | --- |
| 设计与计划 | 已批准 | 用户已确认“规则 / LLM 显式可选、默认规则、失败不静默切换”，对应规格及 A/B/C 计划已提交。 |
| A1 用途控制与显式配置来源 | 已验证 | `80b0841` 及 `cc313bb`、`5e3ec4e` 修复；隔离 PostgreSQL focused/integration 验证记录见 2026-09-10 集成报告。 |
| A2 模型快照引用与旧向量回收 | 已验证 | `390221e`、`a007cd1`、`9b3943d`；真实双连接清理竞争、旧 worker fencing 与分批恢复均已验证。 |
| A3 跨版本发布与可靠重建切换 | 已验证 | `8c216a3`、`3baf23c`；隔离 PostgreSQL 的发布并发、切换、outbox、迁移与刷新路径共 94 passed，包含 P2 deadline 与 P5 三次重做边界，`ruff check app/` 通过。 |
| A4 安全出站与部署目标登记 | 已验证 | `578d121`；公网/受限内网分流、每次 DNS 固定、TLS Host/SNI、禁止重定向与目标撤销均由隔离聚焦测试覆盖；当前合并基线复验（含 embedding repository）276 passed，`ruff check app/` 通过。 |
| A5 诊断并发与持久预算 | 已验证 | `02a8207`、`bbfca27`；真实 PostgreSQL/Redis DB 14 覆盖账本原子性、发送 CAS、unknown 结算、许可/频率及 API 服务接线，并以 0030 持久租约证据安全回收未 dispatch 的过期预留；A5 聚焦 17 passed，当前 A4/A5/A6 受影响回归 303 passed。 |
| A6 调用元数据与隐私审计底座 | 已验证 | `e33d8d9`；0029 建立无正文的 append-only 调用尝试记录、网关分类和受控维护角色围栏；在 A5 补充的 `0030_diagnostic_reserved_lease` 当前迁移 head 上，隔离 PostgreSQL 联合回归 373 passed，静态检查、迁移 head 与差异检查通过。 |
| A7 服务商发现与降级选择闭环 | 已验证（构建环境例外见证据） | `a6c7f4f`；隔离 PostgreSQL 的 A4–A7 受影响回归 265 passed，前端发现页与既有设置页 20 passed、lint 通过，webpack 生产构建及 96 个客户端资源隔离校验通过。工作树的默认 Turbopack `npm run build` 受外部 `node_modules` 符号链接限制，不能据此声称默认构建已通过。 |
| A8 向量相似度沙盒 | 已验证（构建环境例外见证据） | `46b8cba`；固定 binding/revision 与策略快照、生产文本预处理、8192 保守输入单位、15 秒全链路 deadline、诊断账本/租约和无正文遥测均有隔离回归。A8/A5/A7 受影响后端回归 275 passed，前端全量 100 passed、lint 通过，webpack 生产构建及 96 个客户端资源隔离校验通过；默认 Turbopack 的 worktree 符号链接例外仍同 A7。 |
| A9 迁移、回退与出站预检入口 | 已验证 | `af0f6fd`；只读预检在 0024 预扫描严格 revision/control 回填证据，在当前 head 校验控制、revision/引用与回退阻断；默认不联网，显式网络模式仅 DNS/TLS 无 HTTP。隔离聚焦 89 passed、受影响回归 335 passed，ruff、Alembic head 与 CLI help 均通过。 |
| A10 底座联合验收与 CI 接线 | 已验证（构建环境例外见证据） | `0305f4f`；受控 loopback fake provider 的真实 FastAPI/PG/Redis/浏览器链路覆盖模板、发现、草稿、动态阈值试算、普通用户 403、上游失败、Redis 限额和窄屏。后端全量 1086 passed，前端 102 passed、lint 与 webpack production build/96 个资源隔离检查通过；新 CI step 清空外部端点/凭据并保留原有 jobs。默认 Turbopack worktree 符号链接例外仍同 A7。 |
| B1 LLM 绑定、快照与有界缓存 | 已验证（构建环境例外见证据） | `9195cbb`；0031 建立非递归 analyzer 备用与非向量虚拟 namespace，管理员草稿/真实 probe/CAS 激活、最长 2 秒用途缓存、无密钥任务快照及双绑定引用均已覆盖。后端完整隔离回归 1127 passed、`ruff check app tests` 通过；前端 lint、102 个单测、webpack production build/96 个客户端资源隔离检查通过。`8b7301d` 让模型中心 E2E 仅由隔离运行时注入临时 Fernet key，仓库预检和 Compose 合同均通过。默认 Turbopack worktree 符号链接例外仍同 A7。 |
| B2 单一 LLM 执行器与受控故障降级 | 已验证 | `9a79820`；纳管调用统一经过独立短会话准入、A5 逻辑许可和逐实际出站预算、有限重试、受控 analyzer 备用与 revision/操作熔断；客户端不再自行重试，2xx 畸形响应亦按安全分类留存遥测。隔离后端全量 1168 passed，真实 PostgreSQL/Redis 的执行器诊断适配回归 19 passed，`ruff check app tests` 与差异检查通过。 |
| B3 无副作用的结构化切题 API | 已验证（主 Agent 直接复核） | `f78fa2d` 实现，`fbe06fa`/`dc5e8af` 修复三项 P2。2026-09-11 用户明确不使用子 Agent、直接完成全部任务；主 Agent 核对三项修复及反例，重新运行 B3 聚焦 87 passed。此前受影响回归 293 passed、全量 1258 passed 仍对应相同代码基线；这是直接复核，不宣称独立子 Agent 复查通过。 |
| B4 全景用途矩阵与安全 LLM 预览 | 已验证（主 Agent 直接复核） | `7e056e6`：用途矩阵、LLM 主备草稿/测试/CAS、向量 CAS、无持久正文的沙盒、安全 Markdown→MathML→DOMPurify、只读 MinerU。前端全量 122 passed，后端受影响 212 passed，双端 lint、默认 Turbopack build / 86 个客户端资源隔离检查通过；此前依赖符号链接构建例外在本批解除。详见 2026-09-10 集成报告的 2026-09-12 记录。 |
| B5 正式导入策略与批次快照 | 已验证（主 Agent 直接复核） | 本批提交：显式 rule/llm、费用与 generation 校验、批次/子任务固定快照、重试不改策略、脱敏策略摘要。引用生命周期与删除统一锁序，真实双连接复现并修复死锁，修复标准 PDF FK 与活动发现批次误删。受影响 107 passed，后端全量 1275 passed / 350.93 秒，ruff 通过，无新增迁移；正式切题执行仍等待 B6–B9。 |
| B6 生产许可与累计预算 | 已验证（主 Agent 直接复核） | 本批提交：0032 独立持久账本、Redis 2许可/单任务串行、主库并发兜底；重试/备用/跨日/unknown/崩溃不重置额度。全量1298 passed / 234.53秒，无skip；ruff、仓库预检、5项Compose合同通过。预检最低版本同步0032。 |
| B7 分窗、检查点与原子候选 | 已验证（主 Agent 直接复核） | 本批提交：0033检查点、确定性core/visible/hash、起点归属、全卷唯一答案关联、一次扩展前向可见范围replan、原子候选/取消fencing与人工审核；后端全量1324 passed / 341.28秒，无skip，ruff及迁移元数据通过。执行器以真实PG/Redis+假网关验证两个worker事件循环累计记账。 |
| B8 策略、进度与来源审核UI | 已验证（主 Agent 直接复核） | 本批提交：PDF/ZJW/reprocess费用与generation确认、重开默认rule、真实窗口进度/花费/fallback、重复上传实际旧策略、分页原文证据与受控本地图。前端全量131 passed / 23.52秒，后端相关51 passed / 37.23秒，双lint/默认build/88资产隔离通过。 |
| B9 正式切题联合验收 | 已验证（主 Agent 直接复核） | 本批提交：两类loopback假服务、真API/worker/PG/Redis、PDF/ZJW与人工入库、自然预算耗尽/撤销/401/取消/截断、最终DOM与原规则回归。修复人工审批意图幂等错误；后端1345、前端132，模型E2E4、原E2E12、代理1、平台合同102通过；默认build/88资产、双lint、预检通过。部署开关仍默认关闭。 |
| C1 指标与保留期 | 已验证（主 Agent 直接复核） | `f3e3eab`：0034终态与日汇总、受限窗口/签名游标、unknown/estimated、原始p95、独立角色/队列增量维护与防重。全量1375 passed / 279.95秒，队列收尾后37项通过；受影响262通过，迁移/权限/EXPLAIN/非空拒退有证据。没有预造输入/输出用量。 |
| C2 监控页面与交付 | 已验证（主 Agent 直接复核） | `5c243cd`：15秒轮询/60秒退避、KPI、签名游标流水、只读任务弹窗、LLM配置历史与准确中文状态；`0afce4a`修复准入期间取消被误写失败，保护旧token和预算。最终后端1378、前端143、模型E2E5、原双端E2E12、代理1、平台合同102通过；默认build/87资产、双lint与预检通过。实测周期15053ms；原分支常驻隔离预览已核对，不使用main验收结果。 |

### 最终交接（2026-09-13）

- 分支 `worktree-model-service-hub`，工作树 `.claude/worktrees/model-service-hub` 保留；本轮全程无子Agent。
- 预览入口 `http://127.0.0.1:3000/settings/models`，点击“监控与审计”；API/worker/前端cwd已确认是该工作树。
- 预览使用 `questionbank_e2e`、Redis14/15及本地假模型/OCR夹具，独立Terminal维持运行，不随测试退出。
- 主目录用户改动不合并、不覆盖；不推送、不部署，不调用真实收费模型。生产数据库迁移和真实供应商验证不属于本次隔离交付结论。
- 命令结果、取消回归、页面截图、JSON报告和预览日志见 [集成报告的2026-09-13记录](../../reports/analysis/2026-09-10-model-service-hub-integration.md)。

## 3. 依赖图与并行轨道

```text
Gate 0: A1（唯一写入主线；迁移/CAS/兼容读取必须 GREEN）
├─ 一致性/向量轨道：A2 → A3 ────────────────────────┐
└─ 安全/诊断轨道：A4 → A5 → A6 → A7 ─────────────────┤
       A2 + A4 + A5 + A6 → A8 ───────────────────────┤
所有 A1–A8 → A9 → A10 → B1 → B2 → B3
                                      ├─ B4（前端）
                                      └─ B5（导入策略） → B6 → B7 → B8 → B9 → C1 → C2
```

### 阶段闸门

| 闸门 | 允许开始 | 不可绕过的条件 |
| --- | --- | --- |
| Gate 0 | A1 | A1 是 ORM、用途控制、revision 与设置 API 的唯一写入主线；后续实现不得用临时兼容层绕过其 fail-closed 语义。 |
| Wave 1 | A2→A3 与 A4→A5→A6→A7 | 仅在 A1 已 GREEN 后分两条独立 worktree 轨道执行。A3 依赖 A2；A5/A6/A7 在安全轨道内保持串行。 |
| 汇合 | A8、A9、A10 | A8 至少依赖 A2、A4–A6，且必须先整合 A3/A7 对共享 API 的修改；A9 要求 A1–A8 同一基线通过；A10 是底座的联合验收。 |
| LLM | B1–B9 | B1 等待 A10；B1→B2→B3 串行。B4 与 B5 只在 B1–B3 的 HTTP/DTO 契约冻结后并行；B6→B7→B8→B9 串行。 |
| 监控 | C1→C2 | C1 等待 A6/B9，C2 等待 C1 的指标口径、索引和权限验证。 |

## 4. 并行执行与集成规则

- 每条写入轨道使用独立 worktree、分支和明确文件所有权；不在共享目录并发修改 ORM、迁移、`api/settings.py`、`model_hub.py` 或 `config.py`。
- `model_binding.py`、`model_bindings.py`、`model_hub.py`、`config.py`、`api/settings.py`、`models/__init__.py` 与 Alembic 序列是高冲突边界。每波只由指定集成人处理 rebase、冲突和最终验证。
- 默认 PostgreSQL fixture 共用 `questionbank_test`，因此迁移、schema 重建及真实并发事务测试必须串行运行。只有新增并验证白名单的每轨专用测试库后，才允许物理并行。Redis 测试只使用受限 DB 14、随机前缀与 owner token，禁止 `FLUSHDB`。
- 每个 Task 先通过自己的 Focused verification，合入后再在集成基线运行相关测试、`ruff`、Alembic 检查及所需前端门禁。测试跳过、删减对方断言或降低 fail-closed 语义均不能作为冲突解决方式。

## 5. 状态维护约定

每次任务达到可验证状态时，在同一提交或紧随其后的纯文档提交中更新本表：Task 编号、提交 SHA、执行命令与结果、已知阻断项、下一道闸门。历史计划仍保留在目录中追溯，但当前执行者应从本总览进入，不应从历史文件推断模型服务中心的实时状态。
