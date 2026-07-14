# Math Agent Multi-agent 操作手册

## 1. 事实源与适用范围

跨工具公共协议位于仓库根 `AGENTS.md`，本手册只解释实际操作。Project Goal 状态位于 `docs/superpowers/runs/`，Codex、Claude Code 和 Cursor 的项目目录只做薄适配。

本机制只管理开发 Agent。组卷网采集、MinerU、Embedding、Celery 和审核流程继续由业务任务系统管理。

## 2. 四种角色

| 角色 | 权限 | 派发条件 | 返回证据 |
|---|---|---|---|
| `backend_implementer` | 任务范围内读写 | 后端多文件或连续逻辑批次 | 中文提交、改动文件、定向测试、遗留问题 |
| `frontend_implementer` | 任务范围内读写 | 前端多文件、页面或连续交互批次 | 中文提交、交互变化、定向测试、遗留问题 |
| `repo_explorer` | 只读 | 大型、独立、读密集探索 | 路径行号、调用链、事实、未知点 |
| `milestone_reviewer` | 只读 | 里程碑提交和验证证据已经冻结 | 当前阻塞、后续加固、无问题 |

所有角色都不得创建或调度子 Agent，不得推送、合并或宣布 Goal 完成。Supervisor 是唯一调度者和完成裁决者。

## 3. 派发判断

- 文档、配置、普通搜索、单文件低风险修改由 Supervisor 完成。
- 后端或前端多文件逻辑批次派发对应长期 Implementer。
- 大量日志、历史文档或独立调用链探索派发 `repo_explorer`。
- 里程碑冻结后至多派发一次 `milestone_reviewer`。
- 派发前必须检查 Goal 账本；相同 `task_key` 处于执行中、待审查、修复中或已完成时不得重复派发。
- 日常使用一至两个子 Agent，最多三个活跃子 Agent，Supervisor 另计；容量不是派发目标。

共享工作区默认单写者。两个实现者只有在独立 worktree、文件所有权不重叠且依赖契约已经冻结时才可并行写入。

## 4. 最小上下文包

首次创建或跨里程碑续派 Agent 时，只发送：

```text
角色契约
goal_key 与 task_key
设计和计划的相关章节
Goal 账本摘要
起始提交与 worktree
允许和禁止修改范围
定向测试与提交边界
固定返回格式
```

禁止注入完整聊天历史、全仓库 diff、所有设计文档或与任务无关的日志。Goal 内续派只补充增量变化。

## 5. Agent 生命周期与故障回退

1. 首次需要角色时创建。
2. 当前逻辑批次完成后保留上下文，在 Goal 内续派复用。
3. Goal 完成或取消后关闭全部子 Agent。
4. Agent 不可用时恢复一次。
5. 目标不存在时重建同角色一次，只传账本、diff 和验证证据。
6. 仍失败时 Supervisor 立即接管。

不得高频轮询、要求重启客户端或仅因 Agent 工具故障把 Goal 标记为真实阻塞。

## 6. Supervisor 首次领取与两阶段交接

### 6.1 首次领取

新 Goal 不存在原 Supervisor 和释放提交，必须使用独立首次领取路径：

1. 创建 Goal 账本，设置 `status: 待启动`、`supervisor.status: unclaimed`、`tool: null`，并先提交账本。
2. 候选 Supervisor 确认没有执行中任务、`runtime_id` 为空且 HEAD 包含账本创建提交。
3. 写入 `active`、当前工具、`runtime_id`、`claimed_at`，并将账本创建提交记录为 `claimed_from_commit`。
4. 创建首次领取提交：

```bash
git commit -m "协作：<tool> 首次领取 <goal_key>"
```

首次领取提交成功后才能派发 Agent 或修改业务代码，不要求 `handoff_to` 或释放提交。

### 6.2 释放

1. 原 Supervisor 停止派发并进入 `releasing`。
2. 等待或停止写入 Agent，确认没有 Agent 继续写共享工作区。
3. 记录 `task_key`、worktree、提交、测试、脏文件和唯一 `next_action`。
4. 状态改为 `released`，写明 `handoff_to`。
5. 创建释放提交：

```bash
git commit -m "协作：释放 <goal_key>"
```

跨设备或不同克隆时，必须先推送释放提交。

### 6.3 交接领取

1. 新工具确认 Goal 状态为 `released`。
2. 确认 `handoff_to` 是当前工具或 `any`。
3. 确认 HEAD 包含释放提交且没有更新的领取提交。
4. 核对任务、Agent、worktree、脏文件和唯一 `next_action`。
5. 写入 `active`、`runtime_id`、`claimed_at` 与 `claimed_from_commit`。
6. 创建领取提交：

```bash
git commit -m "协作：<tool> 领取 <goal_key>"
```

领取提交成功后才能派发 Agent 或修改业务代码。跨设备时应先推送领取提交。

## 7. 同工具恢复与异常接管

同一有效会话直接继续，普通活动时间跟随下一个任务提交更新。

旧会话失联时：

1. 检查进程、Agent、worktree、分支和脏文件。
2. 确认没有旧写入者仍在工作。
3. 获得用户或明确恢复命令批准。
4. 记录 `previous_supervisor`、`takeover_reason`、恢复提交和 `next_action`。
5. 创建独立恢复或接管提交。

旧 Supervisor 恢复后发现已经被接管时必须停止。Git 提交只提供轻量乐观锁；出现非快进或 HEAD 变化时重新读取账本，不自动重复领取。

## 8. 测试与 Review

- 开发循环只运行当前测试函数或文件。
- 小任务提交运行计划指定的定向测试和直接检查。
- 里程碑运行相关模块验证并进行一次综合 Review。
- 最终交付按 `AGENTS.md` 与 CI 运行完整门禁。
- 修复后只复核原问题；V1 blocker 以 `AGENTS.md` 为准。

Reviewer 只输出“当前阻塞 / 后续加固 / 无问题”，不扩展已批准需求。

## 9. 工具能力降级

- 缺少长期 Agent 时，在逻辑批次边界从 Goal 账本恢复，不按小步骤重复创建 Agent。
- 缺少物理只读权限时，由 Supervisor 承担 Explorer 或 Reviewer。
- 缺少自动唤醒时，由人工或外部自动化读取账本恢复。
- 子 Agent 完全不可用时，由 Supervisor 执行同一计划。

能力差异不得改变功能、验证、安全或完成标准。
