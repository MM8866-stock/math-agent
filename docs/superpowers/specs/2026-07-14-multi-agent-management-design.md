# Math Agent 工具无关的 Multi-agent 管理设计

**日期：** 2026-07-14（2026-07-15 补充模型调度设计）

**状态：** 已完成设计确认，待用户最终评审

**适用范围：** Math Agent 仓库中的 Codex、Claude Code、Cursor 及后续兼容工具

**参考实现：** `/home/meng/projects/FinsightTrader/docs/superpowers/specs/2026-07-14-lightweight-multi-agent-workflow-design.md`

## 1. 背景

Math Agent 已经以 Superpowers 作为需求讨论、设计、实施计划、TDD、审查和完成验证的开发主线，但此前的长任务暴露出明显的执行成本问题：

- 一个 Goal 内按小任务重复创建子 Agent，导致相同代码、设计和历史决策被多次读取；
- 前端、后端、探索、规格审查、质量审查和修复角色被过度拆分，产生大量交接与等待；
- 每个小任务重复运行大测试集和多轮审查，墙钟时间远高于实际实现时间；
- 子 Agent 或调度工具失效时，主会话反复尝试恢复，甚至把工具故障误判为项目阻塞；
- 上下文压缩、会话切换或工具切换后，没有一份稳定、简洁的执行事实源，容易重新探索仓库或重复派发任务；
- Codex、Claude Code 和 Cursor 各自有不同的 Agent、任务和自动化能力，若分别维护完整流程，规则会快速漂移。

本设计参考 FinsightTrader 2026-07-14 的最新轻量 Multi-agent 工作流，但根据 Math Agent 的既有决策做出关键调整：

1. FinsightTrader 将 Superpowers 降为按需工具箱；Math Agent 继续遵守 ADR-0007，以 Superpowers 作为开发主线。
2. FinsightTrader 主要面向 Codex 与 Claude Code；Math Agent 的公共协议必须同时兼容 Codex、Claude Code 和 Cursor，且不指定默认主力工具。
3. FinsightTrader 依赖工具自身的 Agent 生命周期；Math Agent 增加工具无关的 Goal 执行账本，以支持跨会话、跨工具恢复。
4. Math Agent 选择完整四角色结构和最多三个活跃子 Agent 的容量，Supervisor 不计入该上限；日常目标为一至两个子 Agent，同时仍坚持默认单写者、按需创建和里程碑综合审查，避免重新演变为无序并行。

## 2. 已核对的项目事实

截至设计日期，仓库现状如下：

- `AGENTS.md` 和 `docs/decisions/0007-迁移到-superpowers-开发主线.md` 明确 Superpowers 是唯一开发主线。
- `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md` 已经规定长期复用实现上下文、里程碑综合审查和分层测试，但仍采用“最多两个活跃代理”的旧上限。
- `.codex/config.toml` 当前没有启用项目级四角色 Multi-agent 配置。
- `.claude/agents/` 当前不存在；`CLAUDE.md` 已经要求先读取 `AGENTS.md`。
- `.cursor/` 当前不存在。
- ADR-0005 的旧五角色架构已被替代，只能作为历史参考；本设计不是恢复 ADR-0005，而是在 ADR-0007 下重新定义轻量、可恢复、跨工具的执行层。
- `.codex/hooks.json` 与 `.codex/hooks/block-dangerous.ps1` 是用户本地未跟踪文件，后续实施不得修改、删除或提交。

因此，本设计需要新增的是“已批准计划如何被多个工具和 Agent 稳定执行”，而不是再建立一套需求、计划或业务任务状态机。

## 3. 目标

本设计必须满足：

1. Codex、Claude Code、Cursor 中任意一个都可以担任当前 Goal 的 Supervisor。
2. 一个 Goal 同一时刻只能有一个活动 Supervisor。
3. 使用后端实现者、前端实现者、仓库探索者和里程碑审查者四种稳定角色类别。
4. Agent 在一个 Goal 内持续复用，不按 Task 重建。
5. 最大容量为三个活跃子 Agent，Supervisor 不计入该上限；最多可以同时存在四个执行参与者，日常目标为一至两个子 Agent，嵌套深度为一层。
6. 子 Agent 是加速器而非前置依赖；不可用时 Supervisor 必须接管。
7. 共享工作区默认单写者，只有隔离 worktree 才允许独立任务并行写入。
8. 每个里程碑至多一次综合审查，不拆成规格、质量、安全多个 Reviewer。
9. 小任务运行定向测试，完整门禁只在里程碑或最终交付边界执行。
10. 通过轻量执行账本和 Git 支持上下文压缩、会话重启、工具切换和 Agent 重建。
11. 同一 `task_key` 在所有工具之间保持唯一，不重复派发。
12. 公共规则只有一份事实源，工具目录只保存薄适配。
13. Supervisor 在用户当前模型和推理等级上限内按任务质量优先调度子 Agent，不由项目配置覆盖用户选择。

## 4. 非目标

本期不做：

- 不把组卷网采集、MinerU、Embedding、Celery worker 或审核流程包装成开发 Agent；
- 不建设 Agent 管理数据库、API、Web 管理后台或常驻协调服务；
- 不实现自动分布式锁、跨设备心跳或基于固定超时的 Supervisor 自动抢占；
- 不要求 Codex、Claude Code 和 Cursor 具备完全相同的原生能力；
- 不改变已经批准的业务功能、数据模型、导入流程或运行架构；
- 不重写已经完成的历史设计和实施计划；
- 不在项目配置或角色文件中预设 Supervisor、厂商、模型或推理等级；
- 不建设模型路由服务、评分引擎、模型配置数据库或多套模型角色文件；
- 不进入本设计的实施计划或代码实现阶段。

由于本期不包含前端页面或交互界面，不需要 Visual Companion 原型。若后续决定建设 Agent 管理页面，必须作为独立功能重新进行 brainstorming，并补齐页面、控件、状态和 API 契约。

## 5. 方案比较与决策

### 5.1 方案一：Supervisor + 单个通用执行者

优点是角色最少、配置简单。缺点是前后端上下文混在一起，长 Goal 中容易积累无关信息，也无法清晰隔离前端与后端写入范围。

### 5.2 方案二：Supervisor + 前后端长期执行者

优点是实现上下文清晰、并发和管理成本较低。缺点是大型只读探索和里程碑独立审查仍由 Supervisor 承担，不利于隔离大量日志、历史代码和审查噪声。

### 5.3 方案三：Supervisor + 四个专业角色

角色类别包括后端实现者、前端实现者、仓库探索者和里程碑审查者。该方案能力最完整，但如果把三个活跃子 Agent 的上限误当成启动目标，仍可能重新出现 Agent 数量膨胀。

**已确认选择方案三。** 通过“按需创建、Goal 级复用、默认单写者、一个里程碑一次审查、Supervisor 立即回退”控制复杂度。三个活跃子 Agent 是硬上限，日常只使用一至两个，不以填满容量为目标。

## 6. 总体架构

```mermaid
flowchart TD
    S["Supervisor<br/>唯一调度与完成裁决"]
    B["backend_implementer<br/>长期后端上下文"]
    F["frontend_implementer<br/>长期前端上下文"]
    E["repo_explorer<br/>大型只读探索"]
    R["milestone_reviewer<br/>里程碑综合审查"]

    S --> B
    S --> F
    S --> E
    S --> R
```

公共执行流程：

```text
批准的设计与实施计划
→ 创建或恢复 Project Goal 账本
→ 唯一 Supervisor 领取 Goal
→ Supervisor 判断是否值得派发
→ Supervisor 或长期 Implementer 完成逻辑批次
→ 定向或模块级验证
→ 里程碑冻结
→ 一次综合 Review
→ 原实现者修复并复核原问题
→ 最终完整门禁
→ Supervisor 裁决完成并释放 Goal
```

任何工具或 Agent 路径失效时，流程退化为：

```text
Supervisor 实现
→ 分层验证
→ Supervisor 按同一清单综合复核
→ 完整门禁
```

退化只减少并行与上下文隔离收益，不降低功能、测试和安全标准。

## 7. Project Goal 与工具运行时的关系

`Project Goal` 是本项目定义的工具无关执行单元，不等同于 Codex Goal、Claude Code Task 或 Cursor Background Agent。

| 层级 | 职责 | 是否为事实源 |
|---|---|---|
| Project Goal 账本 | 目标、任务、负责人、提交、验证、下一步 | 是 |
| Git | 代码、提交、分支、worktree 和审计历史 | 是 |
| Codex Goal / Agent | 当前 Codex 会话中的调度与自动化 | 否 |
| Claude Code Task / Subagent | 当前 Claude Code 会话中的执行映射 | 否 |
| Cursor Agent | 当前 Cursor 会话中的执行映射 | 否 |

任意工具都可以创建、恢复和完成 Project Goal。工具原生状态与账本不一致时，以 Git 事实核对并修正账本，再继续执行。不得用某个工具的原生“已完成”直接替代项目完成裁决。

## 8. 角色与权限

### 8.1 Supervisor

Supervisor 是唯一调度者和完成裁决者，负责：

- 维护设计、计划和 Goal 执行账本；
- 领取和释放 Supervisor 占用；
- 判断是否派发或由自己直接实现；
- 在用户当前模型和推理等级上限内选择子 Agent 档位；
- 定义 `task_key`、写入范围、验收证据和提交边界；
- 集成 worktree 提交、解决冲突并更新任务状态；
- 判断 Review 意见是否为当前 V1 blocker；
- 运行最终门禁并裁决 Task、里程碑和 Goal 状态。

Supervisor 可以直接完成简单任务，也可以在 Agent 不可用或派发收益不足时完成复杂实现。

### 8.2 backend_implementer

后端实现者负责一个逻辑批次或一个里程碑中的连续后端任务：

- 在一个 Goal 内持续复用上下文；
- 按批准设计和计划实现后端行为；
- 对行为变化保留最小 RED-GREEN-REFACTOR；
- 运行当前批次需要的定向或模块测试；
- 按仓库规范创建中文本地提交；
- 返回提交、改动范围、验证结果和真实遗留问题。

它不得调度子 Agent、推送远端、合并主分支或宣布任务完成。

### 8.3 frontend_implementer

前端实现者遵循与后端实现者相同的生命周期和提交规则，负责前端页面、组件、交互、状态和 API 映射。涉及页面设计时必须以已批准的 Visual Companion 原型和交互契约为输入，不得在实现阶段重新发明产品方案。

### 8.4 repo_explorer

仓库探索者是只读角色，只在以下情况使用：

- 存在大型、独立、读密集的代码范围；
- 需要消化大量日志、历史文档或调用链，可能污染主上下文；
- 独立探索确实可以缩短等待时间。

普通 `rg`、单文件阅读和小范围定位由 Supervisor 完成。Explorer 只返回路径、行号、调用链、确定事实和未知点，不修改文件。

### 8.5 milestone_reviewer

里程碑审查者是只读综合 Reviewer，每个里程碑至多使用一次，同时检查：

- 已批准设计和计划的一致性；
- 主流程正确性和数据语义；
- 前后端 API 与状态映射；
- 架构边界；
- 验证证据是否匹配冻结提交；
- 数据丢失、污染和直接安全风险。

Reviewer 不提出未批准的新功能，不扩大威胁模型，不裁决完成状态。问题交回原实现者修复，之后只复核原问题。

## 9. 并发与单写者规则

最大容量为三个活跃子 Agent，Supervisor 不计入该上限，因此最多可以同时存在一个 Supervisor 和三个子 Agent；日常目标为一至两个子 Agent。后端实现者、前端实现者、仓库探索者和里程碑审查者是四种角色类别，不是四个固定实例槽位；嵌套深度固定为一层。工具实际容量更低时按更低上限运行，不视为阻塞。

并发规则：

1. 子 Agent 不在 Goal 开始时按容量一次性创建，而是在首次需要对应角色时创建。
2. 一个实现 Agent 写共享工作区时，Supervisor 和 Explorer 只能做不重叠的只读工作。
3. Reviewer 只审冻结的提交范围；审查期间该范围不得继续写入。
4. 前后端同时写入必须位于独立 worktree，任务互不依赖，文件范围不重叠，并在账本中明确所有权。
5. 数据模型、迁移、API 契约、共享类型或公共配置变化时，依赖方不得并行猜测契约。
6. Agent 不得修改其他 Agent 的 worktree，也不得处理其他分支的合并冲突。
7. 所有 worktree 集成和冲突裁决由 Supervisor 完成。
8. 默认每种角色复用一个长期实例；只有两个任务真正独立、写入范围或只读探索范围明确隔离时，才允许同一角色存在第二个实例，且所有活跃子 Agent 总数不得超过三个。

普通串行任务不创建 worktree。只有并行收益明确超过创建、同步和合并成本时才使用隔离工作树。

## 10. 派发规则

以下任务默认由 Supervisor 直接完成：

- 文档、配置和状态查询；
- 普通搜索和单文件阅读；
- 单文件、低风险、低上下文成本的修改；
- Agent 创建或续派成本高于直接完成的任务。

以下任务可以派发：

- 后端或前端多文件逻辑批次；
- 同一实现者连续完成多个紧密相关任务能明显复用上下文；
- 大型独立只读探索；
- 冻结里程碑的一次综合审查。

每次派发必须提供：

```text
task_key
goal_key
所属里程碑
批准设计和实施计划位置
起始提交与 worktree
允许修改的文件或目录
禁止修改的范围
依赖的契约版本
定向测试与验收证据
提交边界
返回格式
```

派发前必须先查执行账本。同一 `task_key` 已处于“执行中”“待审查”“修复中”或“已完成”时，不得再次派发。

### 10.1 质量优先的模型与推理等级调度

模型调度是 Supervisor 派发时执行的轻量规则，不新增服务、脚本、数据库或独立调度 Agent。Supervisor 只在创建或安全重建 Agent 时选择档位；Agent 创建后保持模型和推理等级不变，普通续派不重复决策。

用户在当前 Codex 会话、CLI 或个人配置中实际生效的模型和推理等级是绝对上限。模型上限与推理等级上限分别计算：

- 当前模型是 Terra 时，子 Agent 不得使用 Sol；
- 当前模型是 Sol 时，子 Agent 可以使用 Terra 或 Sol；
- 当前推理等级是 `xhigh` 时，子 Agent 不得使用 `max`；
- 当前推理等级是 `max` 时，`max` 只是允许上限，不是默认档位；
- 项目 `.codex/config.toml` 不设置 `model` 或 `model_reasoning_effort`，避免项目层覆盖用户直观选择；
- 无法可靠确认父会话上限时，不传模型或推理等级覆盖参数，直接继承。

Codex 中的建议档位使用一张固定短矩阵：

| 任务特征 | 建议档位 | 典型任务 |
|---|---|---|
| 只读、确定、低风险 | `Terra high` | 文件定位、调用链搜索、文档整理、状态核对 |
| 范围明确的低风险实现 | `Terra xhigh` | 单模块修改、机械重构、明确测试、普通配置和文档 |
| 跨模块或明显不确定 | `Sol xhigh` | 前后端契约、复杂调试、导入流程、异步任务、多个模块联动 |
| 高风险或完成裁决 | `Sol max` | 数据模型与迁移、批量删除、权限与安全、不可逆操作、架构决策、里程碑 Review |

文件数量不是唯一标准。单文件任务只要涉及权限、数据删除或核心契约，也使用高风险建议档；只读任务涉及安全调查、复杂故障或高度不确定性时，至少建议 `Sol xhigh`。无法准确分类时选择更高建议档，不先用弱模型试错。

实际模型和推理等级分别取建议值与用户上限的交集，不会因为用户上限较高而把普通任务反向升档：

```text
effective_model = min(recommended_model, user_model_ceiling)
effective_effort = min(recommended_effort, user_effort_ceiling)
```

| 用户当前设置 | 任务建议 | 实际使用 |
|---|---|---|
| `Sol max` | `Terra high` | `Terra high` |
| `Sol max` | `Sol max` | `Sol max` |
| `Sol xhigh` | `Sol max` | `Sol xhigh` |
| `Terra xhigh` | `Sol max` | `Terra xhigh` |
| `Terra high` | `Terra xhigh` | `Terra high` |

正常建议不主动选择 `low`、`medium` 或 `ultra`。如果用户上限本身是 `low` 或 `medium`，它们可以作为裁剪后的实际档位；`ultra` 只有当前用户上限允许，并且用户明确指定或已有 `Sol max` 失败证据时才可使用。建议档位超过用户上限时，按建议值与上限的交集继续执行，不暂停任务，并记录 `constraint_reason: user_ceiling`。

已有 Agent 后续遇到超出其档位的任务时，Supervisor 根据上下文价值二选一：自身档位满足实际要求时直接接管；否则在当前写入已经提交、验证或可安全取消的边界关闭原 Agent，再按实际允许档重建。不得让同一任务的新旧写入 Agent 同时工作，也不得在未完成写入中途直接替换。

Goal 账本只在 Agent 创建或重建时记录实际 `model`、`reasoning_effort` 和可选 `constraint_reason`。普通续派只引用 Agent 与 `task_key`，不记录推荐档位、评分过程或完整判断理由。

## 11. Agent 生命周期与故障回退

Agent 以 Goal 为生命周期：

1. 首次需要某角色时创建一次。
2. 完成当前逻辑批次后保持可续派状态。
3. 后续相关任务复用原 Agent，只补充增量上下文。
4. Goal 完成或取消后关闭全部子 Agent，释放并发容量。

统一故障回退：

1. Agent 存在且可用时续派一次。
2. Agent 被关闭时尝试恢复一次。
3. Agent 不存在时允许重建同角色一次，只提供账本、当前 diff、必要设计和验证证据。
4. 合法恢复或重建仍失败时，Supervisor 立即接管。
5. 不进行连续入口审计，不高频轮询，不要求用户重启客户端。
6. Agent 工具故障本身不能让 Goal 进入“真实阻塞”。

等待 Agent 时使用较长等待或等待多个 Agent 中任一完成，禁止为了展示进度高频查询状态。

## 12. Goal 执行账本

每个 Goal 使用一个轻量 Markdown 文件：

```text
docs/superpowers/runs/YYYY-MM-DD-<goal-name>.md
```

建议的头部结构：

```yaml
goal_key: implement:question-bank-v1
status: 执行中
milestone: 后端导入闭环
design: docs/superpowers/specs/example-design.md
plan: docs/superpowers/plans/example-plan.md
base_branch: main
base_commit: abc1234
next_action: 续派后端实现者完成导入控制 API
supervisor:
  tool: claude-code
  runtime_id: optional
  status: active
  claimed_at: 2026-07-14T20:00:00+08:00
  claimed_from_commit: ledger-creation-or-release-commit
  last_activity_at: 2026-07-14T20:35:00+08:00
  handoff_to: null
  released_at: null
  previous_supervisor: null
  takeover_reason: null
```

账本还包含 Agent 映射和任务表。Agent 映射只增加实际模型、推理等级和可选约束原因，不保存模型评分过程：

| 角色 | 工具 | 运行时 ID | 模型 | 推理等级 | 约束原因 | 状态 | worktree | 当前 task_key |
|---|---|---|---|---|---|---|---|---|

| task_key | 负责人 | 工具 | worktree | 写入范围 | 状态 | 提交 | 验证证据 |
|---|---|---|---|---|---|---|---|

任务状态只使用：

- `待执行`
- `执行中`
- `待审查`
- `修复中`
- `已完成`
- `已取消`
- `真实阻塞`

账本不记录完整思考过程、每条命令或高频心跳。只在任务领取、交接、提交、阻塞、里程碑审查和完成时更新，普通状态变化跟随对应小任务提交，不单独制造大量状态提交。Supervisor 的首次领取、释放、交接领取和异常接管是互斥边界，必须创建独立协调提交，属于必要审计证据。

## 13. 跨工具 Supervisor 占用与交接

一个 Goal 同一时刻只能有一个活动 Supervisor。Supervisor 可以是 Codex、Claude Code、Cursor 或后续工具。

### 13.1 新 Goal 首次领取

新 Goal 没有原 Supervisor 和释放提交，使用独立首次领取路径：

1. 先创建 Goal 账本，设置 `status: 待启动`、`supervisor.status: unclaimed`、`tool: null`，并提交账本；
2. 候选 Supervisor 确认没有执行中任务、`runtime_id` 为空且 HEAD 包含账本创建提交；
3. 写入 `active`、当前工具、运行时 ID 和领取时间，并将账本创建提交记录为 `claimed_from_commit`；
4. 创建 `协作：<tool> 首次领取 <goal_key>` 协调提交；
5. 首次领取提交成功后才能派发 Agent 或修改业务代码。

首次领取不检查 `handoff_to`，也不要求不存在的释放提交。

### 13.2 正常交接：释放阶段

假设当前 Supervisor 从 Claude Code 切换到 Cursor。原 Supervisor 先在本地把状态改为 `releasing`，但不为该中间状态单独提交，然后执行：

1. 停止派发新任务；
2. 等待当前写入 Agent 到达可提交或可安全停止的边界；
3. 停止无法继续的 Agent，确认没有 Agent 仍在写共享工作区；
4. 记录所有进行中的 `task_key`、Agent、worktree、分支、最新提交、测试证据和未提交文件；
5. 写入唯一 `next_action`；
6. 将 Supervisor 状态改为 `released`，并把 `handoff_to` 设置为目标工具。

释放状态示例：

```yaml
supervisor:
  tool: claude-code
  runtime_id: session-123
  status: released
  handoff_to: cursor
  released_at: 2026-07-14T21:00:00+08:00
next_action: 继续 Task 6 的 discovery worker 定向测试
```

原 Supervisor 创建独立释放提交：

```bash
git commit -m "协作：释放 <goal_key>"
```

如果两个工具位于不同设备或不同克隆，原 Supervisor 必须先推送释放提交；目标工具必须获取该提交后才能领取。`handoff_to` 默认写明确工具，只有用户明确要求任意工具接管时才允许写 `any`。

### 13.3 正常交接：领取阶段

新 Supervisor 必须：

1. 读取 `AGENTS.md`、设计、计划、账本和 Git 状态；
2. 确认账本状态为 `released`；
3. 确认 `handoff_to` 是当前工具或 `any`；
4. 确认当前 HEAD 包含释放提交，且没有更新的领取提交；
5. 核对正在执行的 `task_key`、Agent、worktree 和未提交改动；
6. 确认 `next_action` 唯一且可执行；
7. 写入新工具、运行时 ID、领取时间，并把释放提交记录为 `claimed_from_commit`。

领取状态示例：

```yaml
supervisor:
  tool: cursor
  runtime_id: cursor-session-456
  status: active
  claimed_from_commit: abc1234
  claimed_at: 2026-07-14T21:05:00+08:00
  handoff_to: null
```

新 Supervisor 创建独立领取提交：

```bash
git commit -m "协作：Cursor 领取 <goal_key>"
```

领取提交成功后才能派发 Agent 或修改业务代码。跨设备时应先推送领取提交，使其他工具能够看到新的活动 Supervisor。

### 13.4 Agent 上下文处理

- 同一工具且原 Agent 仍可用时，可以根据账本续派；
- 跨工具时，原 Agent ID 和运行时上下文不可继承，按需重建当前工具中的角色实例；
- 已完成的 `task_key` 不重建、不重复派发；
- 未完成任务只传递账本、当前 diff、提交、文件范围和测试结果，不传递完整聊天记录。

### 13.5 同工具恢复

同一 Supervisor 会话仍然有效时，不需要释放和重新领取，普通活动时间跟随下一个任务提交更新。若账本仍为 `active`，但原会话已经确认关闭，用户在同一工具中明确执行“恢复 Goal”即视为接管批准；新会话记录原运行时 ID、恢复原因和检查结果，创建一次恢复协调提交后继续。

### 13.6 异常失联与接管

不根据固定超时自动抢占。若原工具异常退出而账本仍为 `active`，候选 Supervisor 必须：

1. 检查原工具进程、Agent 状态、worktree、分支和未提交改动；
2. 确认没有原 Agent 仍在写入；
3. 获得用户或明确恢复命令的接管批准；
4. 记录 `previous_supervisor`、`takeover_reason`、恢复到的提交、保留的脏文件和唯一下一步；
5. 创建一次独立接管提交；
6. 提交成功后才能继续业务修改或派发 Agent。

接管状态示例：

```yaml
supervisor:
  tool: cursor
  status: active
  previous_supervisor: claude-code
  takeover_reason: claude-code-session-lost
  claimed_at: 2026-07-14T21:20:00+08:00
```

原 Supervisor 后续恢复时必须先读取最新账本；发现已经被接管后立即停止，不得继续旧任务。

### 13.7 并发领取冲突

`claimed_from_commit` 把领取动作绑定到具体释放提交，Git 提交承担轻量乐观锁作用。若领取提交出现非快进、HEAD 变化或账本已经被其他工具改为 `active`，当前工具必须停止并重新读取账本，不得自动重复领取。

该机制不是强分布式锁。如果多个工具无视账本和 Git 同时工作，仍可能冲突；当前个人项目不为此增加数据库、心跳服务或锁服务器。

## 14. 上下文包与通信契约

新 Agent 默认不继承完整聊天历史，也不接收整个仓库说明。首次创建或跨里程碑续派时，使用最小上下文包：

```text
角色契约
goal_key 与 task_key
设计文档及相关章节
实施计划及当前任务
执行账本摘要
起始提交与 worktree
允许和禁止修改范围
已有验证证据
明确交付格式
```

返回格式：

- Implementer：提交哈希、改动文件、行为变化、测试命令与结果、真实遗留问题；
- Explorer：`路径:行号`、调用链、确定事实、未知点和建议改动范围；
- Reviewer：冻结提交范围、当前阻塞、后续加固和证据位置；
- Supervisor：只把已验证事实写入账本，不保存 Agent 的完整推理。

禁止：

- 高频轮询 Agent 状态；
- 向多个 Agent 重复发送相同任务；
- 每轮重新注入完整聊天、所有设计或全仓库 diff；
- 子 Agent 重新进行需求 brainstorming；
- 实现 Agent 因普通实现细节频繁暂停等待用户。

只有改变功能范围、数据语义、API 契约、权限规则或验收标准的问题才返回 Supervisor 裁决。

## 15. 上下文压缩与恢复

会话压缩、工具重启、Agent 重建或工具切换后，固定只读取：

1. 根 `AGENTS.md`；
2. 已批准设计；
3. 当前实施计划；
4. 当前 Goal 账本；
5. `git status` 和账本记录的最新提交。

只有这些信息不足以确定下一步时，才做定向代码探索。禁止把“恢复上下文”理解成重新扫描整个仓库。

若账本和 Git 不一致，以 Git 事实为依据：先核对未提交改动、提交范围和测试证据，再修正账本。不得在状态不清楚时直接重新派发相同 `task_key`。

## 16. 测试分层

### 16.1 开发循环

- 行为变化运行当前测试函数或测试文件；
- 保留最小 RED-GREEN-REFACTOR；
- 纯文档、配置和无行为机械修改不制造无意义 RED。

### 16.2 小任务提交

- 运行计划指定的定向测试；
- 运行直接受影响的 lint、类型、契约或安全检查；
- 记录命令、提交哈希、结果和时间。

### 16.3 里程碑

- 运行相关模块集成测试和对应质量检查；
- 冻结提交范围；
- 进行一次综合 Review；
- Reviewer 默认复用已有新鲜证据，不机械重复完整门禁。

### 16.4 Goal 最终交付

Supervisor 按 `AGENTS.md` 和 CI 执行一次完整门禁：

- 后端：Ruff、全量 pytest；模型或迁移变化额外执行 Alembic upgrade；
- 前端：lint、Vitest、build；
- 联调和导入：按 `docs/guides/前后端联调测试指南.md` 执行；
- 直接安全风险按 `docs/engineering/standards/backend/security-guidelines.md` 核对。

代码变化后只失效受影响范围的验证证据，不机械重跑所有测试。

## 17. Review 节奏与 V1 阻塞标准

每个里程碑至多一次综合 Review。Review 结果分类为：

- `当前阻塞`
- `后续加固`
- `无问题`

只有以下问题阻塞当前 V1：

1. 主流程无法运行或结果明显错误；
2. 与批准设计、数据契约、API 契约或权限规则直接冲突；
3. 数据丢失、不可恢复覆盖、确定性脏数据或错误关联；
4. 可直接利用的权限绕过、密钥泄露、SQL 注入、SSRF 或任意文件访问；
5. 支持环境无法启动、升级或执行当前主链。

极端并发、未来规模、长期密钥退役、罕见外部异常、增强监控和运维便利性默认记录为后续加固，不阻塞 V1。

阻塞问题由原实现上下文修复；Reviewer 只复核原问题，不重新发散审查，也不创建 fresh fix Agent。

## 18. Goal 生命周期

Goal 状态：

```text
待启动 → 执行中 → 待审查 → 已完成
             ↘ 已暂停
             ↘ 等待用户
             ↘ 真实阻塞
             ↘ 已取消
```

### 18.1 启动或恢复

- 读取公共协议、设计、计划、账本和 Git；
- 领取唯一 Supervisor；
- 核对 Agent、worktree、未提交改动和执行中的 `task_key`；
- 只执行账本中的唯一下一步。

### 18.2 暂停

- 停止新派发；
- 让当前写入 Agent 到达安全边界，必要时中止；
- 可独立验证的改动正常提交，不强行为半成品创建提交；
- 记录未提交文件、测试状态和恢复入口；
- 关闭不需要的 Agent 并释放 Supervisor。

### 18.3 取消

- 停止全部 Agent；
- 将未完成任务标记为 `已取消`；
- 保留已有提交、worktree 和审计记录；
- 不自动删除分支、worktree 或未提交改动。

### 18.4 完成

- 所有批准任务达到完成状态；
- 里程碑审查问题已经关闭；
- 最终门禁证据与当前提交匹配；
- 账本记录最终提交和后续加固项；
- 关闭全部 Agent并释放 Supervisor；
- 再按用户要求合并或推送。

## 19. 单一事实源与工具适配

| 层级 | 内容 | 事实源 |
|---|---|---|
| 公共协议 | 角色、并发、派发、用户模型上限、账本、审查、测试、交接 | `AGENTS.md` |
| 长期说明 | 角色契约、模型短矩阵、上下文包、返回格式、能力映射 | `docs/engineering/agent-management/README.md` |
| Goal 状态 | 当前负责人、任务、提交、验证和下一步 | `docs/superpowers/runs/*.md` |
| Codex 适配 | Agent 定义、并发深度、沙箱权限，不设置项目模型默认值 | `.codex/` |
| Claude Code 适配 | 启动指引、角色定义、工具白名单 | `CLAUDE.md`、`.claude/agents/` |
| Cursor 适配 | 项目规则和角色提示映射 | `.cursor/rules/` 或当前版本支持的 Agent 配置 |

适配文件只说明：如何加载公共协议、如何映射四个角色、如何落实权限。不得复制整套流程或模型矩阵。

Codex 官方配置优先级中，项目 `.codex/config.toml` 高于用户 `~/.codex/config.toml`。因此项目文件不得设置 `model` 或 `model_reasoning_effort`，并应删除历史遗留的 `model = "gpt-5-codex"`，避免项目默认值覆盖用户在 Codex 中设置的直观上限。四个 `.codex/agents/*.toml` 角色文件同样不固定模型或推理等级；省略这些字段时继承父会话，Supervisor 只有在能够确认上限时才通过运行时派发参数向下选择。参考 Codex 官方 [Config basics](https://learn.chatgpt.com/docs/config-file/config-basic) 与 [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)。

Claude Code 的角色继续使用 `model: inherit`，Cursor 继续继承当前会话。若工具不能读取当前模型上限或不能按 Agent 覆盖模型，只继承，不创建模型角色变体。该能力降级保留用户上限和质量标准，不视为阻塞。

模型选择与现有 Multi-agent 调用正交：角色名称、`task_key`、长期复用、最大线程数、单写者、worktree 和 Review 节奏都不改变；运行时模型参数只是 Agent 首次创建或安全重建时的可选输入，不改变已有 Agent，也不引入新的派发入口。当前 Codex 角色文件已经省略模型字段，Claude Code 已使用 `model: inherit`，因此不会与既有角色调用产生配置覆盖冲突。

复杂度控制为：`AGENTS.md` 只保存用户上限等四条硬规则，操作手册只保存一张四档矩阵，Goal 账本只增加三个实际字段，工具目录不复制矩阵、不增加模型角色副本。该设计没有运行时组件或额外状态机，复杂度低于在角色文件中固定模型、按档位复制角色或建设评分路由器的方案。

能力降级规则：

- 支持沙箱或工具白名单时，Explorer 和 Reviewer 物理只读；
- 只支持通用 Agent 时，将公共角色契约随任务发送；
- 不支持子 Agent 时，由 Supervisor 承担对应角色；
- 不支持长期 Agent 时，按逻辑批次从账本恢复，不退化成每个小步骤创建 Agent；
- 不支持自动唤醒时，人工或外部自动化读取账本恢复；
- 角色默认继承当前工具和会话的模型配置；能够确认上限的工具只允许按公共短矩阵向下选择。

## 20. 与 Superpowers 的关系

Math Agent 不照搬 FinsightTrader 禁用部分 Superpowers skill 的做法。继续保留：

- `brainstorming`：新增功能和行为变化的需求澄清与设计确认；
- `writing-plans`：设计批准后的文件级实施计划；
- `test-driven-development`：行为变化的最小 TDD；
- `systematic-debugging`：真实缺陷和测试失败排查；
- `receiving-code-review`：严谨核验审查意见；
- `verification-before-completion`：完成声明前的新鲜证据；
- `using-git-worktrees`：需要隔离并行写入时使用；
- 分支收尾能力：整个 Goal 交付时使用。

实施阶段如果 Superpowers 默认流程要求“每 Task fresh Agent”“每 Task 双 Reviewer”或“小任务全量门禁”，以本项目的 Goal 级复用、里程碑综合 Review 和分层测试规则为项目约束。无法适配时由 Supervisor 串行执行已批准计划，而不是增加更多 Agent。

## 21. 建议的仓库落点

后续实施预计落点如下，但本节不是实施计划：

```text
AGENTS.md
CLAUDE.md
docs/engineering/agent-management/README.md
docs/superpowers/runs/README.md
docs/superpowers/runs/<goal>.md
.codex/agents/{backend,frontend,explorer,reviewer}.toml
.codex/config.toml
.claude/agents/{backend,frontend,explorer,reviewer}.md
.cursor/rules/multi-agent.mdc
```

实施边界：

- `AGENTS.md` 是公共协议最高事实源；
- `agent-management/README.md` 保存可复用的详细角色与通信契约；
- `runs/README.md` 保存账本模板和恢复说明；
- 三个工具目录只做薄适配；
- `.codex/config.toml` 只保留并发、嵌套、沙箱和环境设置，不保存模型或推理等级；
- Codex 角色文件不固定模型，Claude Code 与 Cursor 保持继承，不创建 Sol/Terra 角色副本；
- ADR-0007 继续有效；ADR-0005、Trellis 和历史计划保持只读；
- 只修订仍会继续执行的活动计划；
- 当前 V1 执行规则中的“最多两个活跃 Agent”需在实施时与本设计的“日常一至两个、最多三个活跃子 Agent，Supervisor 另计”对齐，同时保留“并发是上限而非目标”；
- 不修改、不暂存、不删除 `.codex/hooks.json` 和 `.codex/hooks/block-dangerous.ps1`；
- 不修改业务代码、数据库、API 或现有数据流程。

## 22. 验收场景

### 场景一：Codex 启动后端逻辑批次

Codex 领取 Supervisor，创建后端实现者，派发唯一 `task_key`。实现者完成提交和定向测试，账本记录结果。后续相关后端任务续派同一个 Agent，不新建实现者。

### 场景二：切换到 Claude Code

Codex 停止派发、记录状态并释放 Supervisor。Claude Code 读取账本和 Git，领取 Goal；无法复用 Codex Agent ID 时，根据账本创建自己的后端实现者，不重新探索整个仓库，也不重复已完成的 `task_key`。

### 场景三：前后端独立并行

Supervisor 确认任务无共享契约变化，为前后端建立独立 worktree，记录文件所有权。两个实现者分别提交，Supervisor 集成。若出现 API 契约冲突，暂停依赖方并统一裁决。

### 场景四：Agent 工具失效

续派失败后尝试恢复一次；目标不存在时重建一次；仍失败则 Supervisor 接管。Goal 保持执行中，不因工具故障进入真实阻塞。

### 场景五：里程碑审查

Supervisor 冻结提交范围并运行模块验证，Reviewer 只审该范围和已有证据。发现 blocker 后交回原实现者，修复后只复核原问题，不开启第二轮发散审查。

### 场景六：上下文压缩恢复

新会话只读取公共协议、设计、计划、账本和 Git 状态，直接执行唯一下一步。缺少信息时只做定向探索，不全仓重读。

### 场景七：Cursor 不支持等价长期 Agent

Cursor 仍可领取 Supervisor，按公共角色契约使用当前可用 Agent；若无法长期续派，则在逻辑批次边界从账本恢复。能力差异不改变项目状态和验收标准。

### 场景八：暂停或取消

Supervisor 停止新派发，在安全边界停止当前写入，记录提交、未提交文件、测试和下一步。暂停时释放占用以便后续恢复；取消时保留 worktree 和审计记录，不自动删除。

### 场景九：用户模型上限裁剪

用户当前设置为 `Sol xhigh` 时，高风险任务虽然建议 `Sol max`，实际只能创建 `Sol xhigh` Agent；用户设置为 `Terra xhigh` 时，任何任务都不得创建 Sol Agent。Supervisor 按建议值与用户上限的交集继续执行并记录 `constraint_reason: user_ceiling`。若无法确认当前上限，则不传模型覆盖参数，子 Agent 继承父会话。

## 23. 最终验收标准

设计实施完成后必须满足：

1. Codex、Claude Code 和 Cursor 都从同一个公共协议和 Goal 账本恢复任务。
2. 四种角色类别职责一致，日常一至两个、最多三个活跃子 Agent，Supervisor 另计，嵌套深度一层。
3. Agent 按需创建并在 Goal 内复用，不按 Task 创建 fresh Agent。
4. Explorer 与 Reviewer 在工具支持时物理只读。
5. 共享工作区保持单写者，隔离 worktree 才允许独立并行写入。
6. 同一 `task_key` 不会跨工具重复派发。
7. 一个 Goal 同一时刻只有一个 Supervisor。
8. 工具切换有明确释放、领取和异常接管流程。
9. 上下文恢复不要求重新扫描整个仓库。
10. 每个里程碑至多一次综合 Review，修复后只复核原问题。
11. 小任务定向测试、里程碑模块验证和最终完整门禁边界一致。
12. Agent 不可用时 Supervisor 可以接管，不触发重复审计或错误阻塞。
13. 项目 `.codex/config.toml` 和角色文件不设置模型或推理等级，不覆盖用户当前设置。
14. Supervisor 只在能够确认用户上限时按短矩阵向下调度，任何子 Agent 都不能超过当前模型或推理等级上限。
15. Agent 创建后保持档位；模型能力不足时只允许由满足实际要求的 Supervisor 接管，或在安全边界重建。
16. Goal 账本只记录实际模型、推理等级和可选约束原因，不保存评分过程或重复决策。
17. 不引入业务代码、数据库、API、管理页面、模型路由服务或常驻协调服务。
18. 用户本地未跟踪的 Codex hooks 保持不变。

## 24. 已确认决策摘要

- 只管理开发 Agent，不管理业务运行任务；
- 采用 Supervisor 加四种子 Agent 角色的完整结构；
- 日常使用一至两个子 Agent，最大容量为三个活跃子 Agent，Supervisor 另计，嵌套深度一层；
- 默认单写者，独立 worktree 才允许并行写；
- Agent 按 Goal 保留；
- 每个 Goal 使用轻量执行账本；
- 每个里程碑一次综合 Review；
- Project Goal 完全工具无关；
- Codex、Claude Code、Cursor 均可担任 Supervisor；
- 每个 Goal 同一时刻只能有一个活动 Supervisor；
- 用户当前模型和推理等级是子 Agent 的绝对上限，项目配置不得覆盖；
- Codex 只在可确认上限时按 Terra/Sol 短矩阵向下选择，Claude Code 与 Cursor 保持继承；
- Agent 创建后保持档位，特殊难题由合格 Supervisor 接管或在安全边界重建；
- 模型审计仅记录实际模型、推理等级和可选约束原因；
- 不建设管理后台或数据库；
- 在用户明确批准本设计文档前，不进入 writing-plans 或实现阶段。
