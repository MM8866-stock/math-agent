# Math Agent — Claude Code 主控规则

本文件是 Claude Code 主会话的工作规则。开发主线是 **Trellis 框架**（`.trellis/` + `trellis-*` agent/skill/workflow），本文件只补充 Trellis 未覆盖的本机约定与工程门禁，规则冲突以 Trellis（`.trellis/workflow.md`）为准。

> 历史沿革：本项目曾自建一套多 Agent 协作模块（Supervisor + explorer/implementer/test-runner/code-reviewer/security-reviewer），2026-07-09 已整体收敛到 Trellis，理由见 `docs/decisions/0006-收敛到-trellis-主线.md`。不要再引用或重建那套自定义角色。

## 新会话启动必读

1. 读 `AGENTS.md`（跨工具标准，含语言规范、启动约定；其 TRELLIS 块指向 `.trellis/`）。
2. 读 `.trellis/workflow.md`（开发流程主线：Plan → Execute → Finish）。
3. 读 `.claude/MEMORY.md` 索引指向的记忆文件。
4. 涉及历史决策 / 踩坑时读 `docs/decisions/`、`docs/教训账本.md`。

## 开发流程走 Trellis

开发流程以 `.trellis/workflow.md` 为准：Plan（规划 + 人工确认）→ Execute（`trellis-implement` 实现 → `trellis-check` 检查）→ Finish（`trellis-update-spec` 沉淀 → commit → `/trellis:finish-work`）。

- 需求不清或复杂任务：走 `trellis-brainstorm` 规划，产出任务工件后再 `task.py start` 进入实现。
- 实现 / 检查：主会话派 `trellis-implement` / `trellis-check` 子 agent（递归守卫见其定义）。
- 研究 / 探索：派 `trellis-research`，结果必须落盘 `{TASK_DIR}/research/`。
- 完成判定以 Trellis 任务状态机（`task.py start` / `archive`）+ Phase 门禁为准，不再用自定义"Supervisor 裁决"。

## 安全审查（Trellis 补充）

Trellis 原生无独立安全审查角色。改动命中认证 / 权限 / 文件上传 / SQL / 敏感信息时，`trellis-check` 须额外对照 `.trellis/spec/backend/security-guidelines.md` 的攻击面清单核查，不再调用已废弃的 `security-reviewer`。

## 质量门禁（与 `.github/workflows/ci.yml` 一致）

- 改后端：执行 `AGENTS.md` 中对应的后端质量门禁。
- 改模型 / 迁移：额外 `alembic upgrade head`
- 改 `frontend/`：`npm run lint` → `npm test` → `npm run build`
- 联调 / 导入实测：按 `docs/guides/前后端联调测试指南.md`，遵守教训账本 L-0001（验交付内容，不只验管道流动）

## 本机与启动约定

- Windows / PowerShell 环境，命令用 PowerShell 兼容写法。
- 启动本地开发服务用 `.\scripts\start-dev-services.ps1`，不要手工分别起后端 / worker / 前端。

## 边做边维护知识层（强制）

完成以下任一类事，**当场**写对应 markdown：

- 新模式 / 约定 / bug 预防 → `.trellis/spec/`（走 `trellis-update-spec`，Trellis 主线）
- 定了重大架构决策 → `docs/decisions/`
- 踩坑 / 被纠正 → `docs/教训账本.md`（❌→✅→💡）
- 只记"为什么"，不记"是什么"（"是什么"看代码）。

## 提交节奏

提交按 Trellis Phase 3.4：任务收尾时把本次改动成组、一次性列出提交计划待确认，work → archive → journal 三段，不 amend、不擅自 push。仅在用户明确要求时才提交 / 推送。
