# Project Goal 执行账本

本目录保存进行中或可恢复 Goal 的轻量 Markdown 账本。账本与 Git 是跨 Codex、Claude Code、Cursor 的执行事实源；工具原生任务状态只用于当前会话调度。

## 使用规则

- 每个 Goal 创建一个 `YYYY-MM-DD-<goal-name>.md`。
- 只记录恢复执行需要的事实，不记录完整思考、每条命令或高频心跳。
- 普通状态更新跟随对应任务提交。
- Supervisor 的首次领取提交、释放提交、领取提交、同工具恢复和异常接管使用独立协调提交。
- 派发前先检查 `task_key`；处于执行中、待审查、修复中或已完成的任务不得重复派发。
- `next_action` 始终只保留一个可执行动作。

## 可复制模板

```yaml
goal_key: implement:example-goal
status: 待启动
milestone: null
design: docs/superpowers/specs/example-design.md
plan: docs/superpowers/plans/example-plan.md
base_branch: main
base_commit: abc1234
next_action: 领取 Supervisor 后执行计划中的第一个未完成任务
supervisor:
  tool: null
  runtime_id: null
  status: unclaimed
  claimed_at: null
  claimed_from_commit: null
  last_activity_at: null
  handoff_to: null
  released_at: null
  previous_supervisor: null
  takeover_reason: null
```

## Agent 映射

| 角色 | 工具 | 运行时 ID | 状态 | worktree | 当前 task_key |
|---|---|---|---|---|---|
| `backend_implementer` | null | null | 未创建 | null | null |
| `frontend_implementer` | null | null | 未创建 | null | null |
| `repo_explorer` | null | null | 未创建 | null | null |
| `milestone_reviewer` | null | null | 未创建 | null | null |

同一种角色存在第二个实例时增加新行并记录独立 worktree 或只读探索范围。所有活跃子 Agent 总数不得超过三个。

## 任务表

| task_key | 负责人 | 工具 | worktree | 写入范围 | 状态 | 提交 | 验证证据 |
|---|---|---|---|---|---|---|---|
| `implement:example:first` | Supervisor | null | null | `path/to/files` | 待执行 | null | null |

任务状态只使用：

- `待执行`：尚未领取；
- `执行中`：已经领取，禁止重复派发；
- `待审查`：实现和任务级验证已经完成；
- `修复中`：原实现上下文正在处理 Review blocker；
- `已完成`：Supervisor 已核对提交和证据；
- `已取消`：保留历史，不再执行；
- `真实阻塞`：Supervisor 也无法继续，且缺少用户决策、外部依赖或必要环境。

防重复规则：

- `执行中` 状态不得重复派发；
- `待审查` 状态不得重复派发；
- `修复中` 状态不得重复派发；
- `已完成` 状态不得重复派发。

## 首次领取与两阶段交接

### 首次领取提交

新 Goal 没有原 Supervisor 和释放提交。先用模板创建账本并以 `supervisor.status: unclaimed` 提交；候选 Supervisor 确认没有执行中任务，写入当前工具、`runtime_id`、`claimed_at`、`active`，并将账本创建提交记录为 `claimed_from_commit`，然后创建：

```bash
git commit -m "协作：<tool> 首次领取 <goal_key>"
```

首次领取提交成功前不得派发 Agent 或修改业务代码，不检查 `handoff_to`，也不要求释放提交。

### 释放提交

原 Supervisor 停止派发，确认没有写入 Agent 继续工作，记录任务、worktree、提交、测试、脏文件和唯一 `next_action`。然后将状态改为 `released`、设置 `handoff_to`，创建：

```bash
git commit -m "协作：释放 <goal_key>"
```

### 领取提交

新 Supervisor 确认 HEAD 包含释放提交且没有更新的领取提交，写入 `tool`、`runtime_id`、`claimed_at`、`claimed_from_commit` 和 `active`，创建：

```bash
git commit -m "协作：<tool> 领取 <goal_key>"
```

领取提交成功前不得派发 Agent 或修改业务代码。

### 同工具恢复

同一有效会话直接继续。原会话确认关闭但账本仍为 `active` 时，明确的“恢复 Goal”命令视为接管批准；记录旧运行时 ID、恢复原因和检查结果，并创建一次恢复协调提交。

### 异常接管

不按固定超时自动抢占。候选 Supervisor 必须检查进程、Agent、worktree、分支和脏文件，确认没有旧写入者，获得批准后记录 `previous_supervisor`、`takeover_reason`、恢复提交和唯一 `next_action`，再创建接管提交。

如果领取提交出现非快进、HEAD 变化或账本已经被其他工具改为 `active`，停止领取并重新读取账本，不自动重试。

## 恢复顺序

会话压缩、重启或工具切换后只读取：

1. 根 `AGENTS.md`；
2. 已批准设计；
3. 当前实施计划；
4. 当前 Goal 账本；
5. `git status` 和账本记录的最新提交。

这些信息不足时才进行定向探索，不重新扫描整个仓库。
