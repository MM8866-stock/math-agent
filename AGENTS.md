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

## 开发协作规范

开发主线是 **Trellis**（见下方 TRELLIS 指令块与 `.trellis/`）。任务规划、探索、实现、检查、知识沉淀一律走 Trellis 的 Phase 流程与 `trellis-*` agent / skill。

> 历史说明：本项目早期自建过一套「Supervisor + explorer / implementer / test-runner / code-reviewer / security-reviewer」多 Agent 模块（`.claude/agents/`、`.codex/agents/`）。经评估其职责与 Trellis 全面重叠、造成冗余，已整体废弃并收敛到 Trellis，决策见 `docs/decisions/0006-收敛到-trellis-主线.md`（替代 ADR-0005）。

### 安全审查（Trellis 的补充）

Trellis 的 `trellis-check` 只覆盖 spec 合规 + lint/typecheck，不含安全审查。因此改动命中认证 / 权限 / 文件上传 / SQL / 敏感信息时，`trellis-check` 须额外对照 `.trellis/spec/backend/security-guidelines.md` 逐项核对（原 security-reviewer 的攻击面清单已迁入该 spec）。

### 质量门禁（最终一致性靠工程事实）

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
