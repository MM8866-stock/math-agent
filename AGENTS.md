# 仓库协作语言规范

- 默认使用简体中文进行代码审查、评审回复、变更总结和交付说明。
- 创建或更新 Pull Request 时，标题和正文必须使用简体中文。
- 如需引用英文技术名词、接口名、文件名、命令或错误信息，可以保留原文，但解释应使用简体中文。
- 若外部平台或工具自动生成英文内容，提交前应改写为简体中文。

## Git 提交节奏规范

- 默认要求：每完成一个可独立验收的小任务，必须立即提交一次本地 `git commit`，再继续下一个小任务。
- 小任务包括但不限于：单个 bug 修复、一次局部重构、一组配套测试补齐、一次文档或配置更新。
- 除非用户明确要求暂不提交、合并多个小任务后再提交，或当前工作仍处于不可验证的中间态，否则不要把多个小任务累计到一次提交中。
- 提交信息应清晰说明本次小任务的变更目的；如无其他要求，默认使用简体中文。
- 本规范对在本仓库中工作的所有 agent、子 agent 和并行 agent 均生效。

## 开发服务启动约定

- 需要启动本仓库本地开发服务时，默认优先使用项目根目录脚本：`.\scripts\start-dev-services.ps1`
- 该脚本会检查 PostgreSQL (`5432`) 和 Redis (`6379`) 是否已就绪，执行 `alembic upgrade head`，并按需启动或复用：
  - FastAPI 后端：`http://127.0.0.1:8000/api/v1/health`
  - Celery worker
  - Next.js 前端：`http://127.0.0.1:3000`
- 除非用户明确要求手动分步启动或需要特殊启动参数，否则 agent 不应再分别手工启动后端、worker、前端。
- 运行摘要默认写入：`C:\WINDOWS\TEMP\math-agent-dev-services\service-summary.json`
- 做前后端联调、导入三阶段实测、上传控件或任务状态排查时，必须参考：`docs/guides/前后端联调测试指南.md`

## 多 Agent 协作规范（跨工具共享规则）

本节是 Claude Code（`.claude/`）和 Codex（`.codex/`）共同遵循的事实源。两个工具各自的 agent / hook 配置只是本节规则的落地实现，规则冲突时以本节为准。

### 角色与权限边界（最重要）

| 角色 | 权限 | 职责 |
|------|------|------|
| **Supervisor**（主会话 / 主 thread） | 调度 + 裁决 | 理解需求、拆任务、调度子 agent、汇总 evidence、**唯一**裁决任务是否完成 |
| **explorer** | 只读 | 并行探索代码、调用链、数据流、风险点；不改任何文件 |
| **implementer** | 读写 | **唯一**允许改代码的角色；改完必须自跑对应门禁 |
| **test-runner** | 只读 + 执行 | 跑 pytest / vitest / playwright，解释失败；不改业务代码 |
| **code-reviewer** | 只读 | 审 `git diff`，对照教训账本与代码风格 |
| **security-reviewer** | 只读 | 查认证、权限、SQL 注入、文件上传、敏感信息泄露 |

**铁律**：
1. **写权限单点**——同一时刻只有 implementer 改代码。多个 agent 可并行*读*，但不能并行*写*。需并行改代码时用不同 git worktree 物理隔离。
2. **裁决权单点**——子 agent 只提交局部结果和 evidence（diff / 测试输出 / review 意见），不能自己宣布"任务完成"。最终状态由 Supervisor 裁决。
3. **只读角色物理无写权**——explorer / reviewer / security-reviewer 的工具白名单里不含 Edit/Write，靠配置而非口头约束。

### 默认开发流程

```text
探索 → 计划 → 人工确认 → 实现 → 测试 → Review →（涉及敏感模块再）安全审查
```

- 改代码前先探索清楚再计划；非显式授权不要跳过"人工确认"直接动手。
- 改完代码必须由 implementer 或 test-runner 跑对应质量门禁，全过才算交付候选。

### 质量门禁（最终一致性靠工程事实，不靠 agent 互相说服）

门禁命令与 `.github/workflows/ci.yml` 保持一致，避免两套标准：

- 改 `backend/`：`ruff check app/` → `python -m pytest tests/`
- 改模型 / 迁移：额外 `alembic upgrade head`
- 改 `frontend/`：`npm run lint` → `npm test`（vitest run）→ `npm run build`
- 联调 / 导入实测：按 `docs/guides/前后端联调测试指南.md`，并遵守教训账本 L-0001（验交付内容而非管道流动）

### 防重复与幂等

- 同一 `task_key`（如 `implement:fix-xxx:<commit>`、`review:current-diff:<commit>`）视为同一任务，不重复派发。
- 有副作用的操作（建 PR、发通知、部署、写库、插 middleware/配置）先 check-before-write，避免重复创建。

<!-- TRELLIS:START -->
# Trellis Instructions

These instructions are for AI assistants working in this project.

This project is managed by Trellis. The working knowledge you need lives under `.trellis/`:

- `.trellis/workflow.md` — development phases, when to create tasks, skill routing
- `.trellis/spec/` — package- and layer-scoped coding guidelines (read before writing code in a given layer)
- `.trellis/workspace/` — per-developer journals and session traces
- `.trellis/tasks/` — active and archived tasks (PRDs, research, jsonl context)

If a Trellis command is available on your platform (e.g. `/trellis:finish-work`, `/trellis:continue`), prefer it over manual steps. Not every platform exposes every command.

If you're using Codex or another agent-capable tool, additional project-scoped helpers may live in:
- `.agents/skills/` — reusable Trellis skills
- `.codex/agents/` — optional custom subagents

Managed by Trellis. Edits outside this block are preserved; edits inside may be overwritten by a future `trellis update`.

<!-- TRELLIS:END -->
