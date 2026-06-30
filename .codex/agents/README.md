# Codex 子 Agent 角色定义

本目录是 `AGENTS.md`「多 Agent 协作规范」在 Codex 上的角色落地。每个角色对应 `.codex/config.toml` 里的一个 profile，用 `codex --profile <name>` 切换。权限靠 **sandbox_mode** 物理隔离，不靠口头约束。

| 角色文件 | profile | sandbox | 可写? |
|----------|---------|---------|-------|
| `explorer.md` | `explorer` | read-only | 否 |
| `implementer.md` | `implementer` | workspace-write | **是（唯一）** |
| `test-runner.md` | `test-runner` | read-only | 否 |
| `code-reviewer.md` | `code-reviewer` | read-only | 否 |
| `security-reviewer.md` | `security-reviewer` | read-only | 否 |

铁律（见 `AGENTS.md`）：
1. 写权限单点——同一时刻只有 implementer 能写。需并行改代码用不同 git worktree 物理隔离。
2. 裁决权单点——子 agent 只交 evidence，完成与否由主 thread（Supervisor）裁决。
3. 只读角色物理无写权——靠 `sandbox_mode = "read-only"`，内核层面拦写。
