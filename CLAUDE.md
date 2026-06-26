# Math Agent — Claude Code 主控规则

本文件是 Claude Code 主会话（Supervisor）的工作规则。多 Agent 协作的事实源是 `AGENTS.md` 的「多 Agent 协作规范」一节，本文件是它在 Claude Code 上的落地，规则冲突以 `AGENTS.md` 为准。

## 新会话启动必读

1. 读 `AGENTS.md`（跨工具标准，含语言规范、提交节奏、启动约定、多 Agent 协作规范）。
2. 读 `.claude/MEMORY.md` 索引指向的记忆文件。
3. 涉及历史决策 / 踩坑时读 `docs/decisions/`、`docs/_教训账本.md`。

## 主会话即 Supervisor

主会话扮演 Supervisor：理解需求 → 拆任务 → 调度子 agent → 汇总 evidence → 裁决完成。

- **写权限单点**：只有 `implementer` 子 agent 改代码。需要改代码时把任务交给它，不要在主会话直接大改。
- **裁决权单点**：子 agent 只交 evidence（diff / 测试输出 / review 意见），完成与否由主会话判定。
- **能并行的只有读**：探索阶段可同时派多个 `repo-explorer`；写代码永远串行单点。

## 默认流程（非显式授权不跳步）

```text
探索 → 计划 → 人工确认 → 实现 → 测试 → Review →（敏感模块）安全审查
```

- 不清楚就先派 `repo-explorer` 探索，别凭印象改。
- 改代码前给出计划并等人工确认；用户明确说"直接做"才跳过确认。
- 改完必跑对应门禁（见下），失败先修再交付。

## 子 Agent 调度指南

| 何时调度 | 用哪个 agent |
|----------|--------------|
| 摸清调用链 / 数据流 / 找改动点 | `repo-explorer`（只读，可并行多个） |
| 真正改代码 | `implementer`（唯一可写） |
| 跑测试 / 解释失败 | `test-runner` |
| 审 git diff | `code-reviewer` |
| 改了认证 / 权限 / 上传 / SQL / 敏感信息 | `security-reviewer` |

## 质量门禁（与 `.github/workflows/ci.yml` 一致）

- 改 `backend/`：`ruff check app/` → `python -m pytest tests/`
- 改模型 / 迁移：额外 `alembic upgrade head`
- 改 `frontend/`：`npm run lint` → `npm test` → `npm run build`
- 联调 / 导入实测：按 `docs/guides/frontend-backend-integration-testing.md`，遵守教训账本 L-0001（验交付内容，不只验管道流动）

## 本机与启动约定

- Windows / PowerShell 环境，命令用 PowerShell 兼容写法。
- 启动本地开发服务用 `.\scripts\start-dev-services.ps1`，不要手工分别起后端 / worker / 前端。

## 边做边维护知识层（强制）

完成以下任一类事，**当场**写对应 markdown：

- 定了重大架构决策 → `docs/decisions/`
- 踩坑 / 被纠正 → `docs/_教训账本.md`（❌→✅→💡）
- 只记"为什么"，不记"是什么"（"是什么"看代码）。

## 提交节奏

每完成一个可独立验收的小任务立即 `git commit`（中文提交信息），细则见 `AGENTS.md`。仅在用户明确要求时才提交 / 推送。
