# 共享题库 V1 运行闭环验收 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use `superpowers:subagent-driven-development` for an approved large Goal, or `superpowers:executing-plans` for inline execution.

**Goal:** 在运行、模型和受限导入计划均通过后，以真实但低频的外部服务验证共享题库主链，并留下可复核的质量与发布证据。

**Architecture:** 自动化门禁先验证 Compose、代码和敏感信息边界；人工确认后才创建一次受限真实组卷网 batch。外部限制或模型失败时停止本次验收，记录脱敏事实，不通过重试掩盖失败。GitHub credential helper 已修复，本计划只验证普通 push 前提，不重复实现 helper。

**Tech Stack:** Docker Compose v5、systemd user service、pytest、Vitest、Playwright、curl、PostgreSQL、GitHub CLI。

**Approved Spec:** [`../specs/2026-07-14-question-bank-v1-operational-closure-design.md`](../specs/2026-07-14-question-bank-v1-operational-closure-design.md)

## Global Constraints

- 依赖以下计划已完成：`runtime-compose`、`wsl-operations`、`runtime-model`、`zjw-bounded-import`。
- 外部验收最多扫描两页、最多接收三张新试卷，列表与详情访问间隔为 10--20 秒；遇到限制、验证码、登录、429 或超时立即停止。
- 不向 Git、报告、截图或终端输出写入密钥、Authorization、Cookie、完整第三方响应或 `.env.runtime` 内容。
- 只有经过用户授权后才执行真实外站创建 batch、真实模型调用或 GitHub push。

---

### Task 1: 验证稳定运行、开发覆盖与 WSL 恢复

**Spec:** 第 3.2、3.3、3.4、9.1、9.2 节。

**Outcome:** 稳定模式、显式热加载模式、容器重启、systemd 用户服务和局域网入口均有可复核健康证据。

**Files:**
- Modify: `docs/reports/集成测试记录.md`

**Interfaces:**
- 使用 `./scripts/dev-services.sh start|dev|stop|status` 与 `systemctl --user` 作为唯一操作入口。
- 健康端点为后端 `/api/v1/health`、前端页面和前端同源 `/api/v1/health`。

**Acceptance behavior:**
- 稳定模式中数据库、Redis、后端、Celery、前端健康；迁移和模型初始化一次性服务以成功状态结束。
- 重启应用容器不改变迁移记录或数据库数据；切换到开发模式后可恢复稳定模式。
- systemd 启用且不删除卷，局域网地址可以访问前端入口。

**Focused verification:**
- `docker compose --env-file .env.runtime -f compose.yml ps` 与健康请求。
- `./scripts/dev-services.sh dev` 后验证叠加 Compose 状态，再恢复 `start`。
- `systemctl --user is-enabled math-agent-compose.service` 与用户服务状态。

**Commit:** `git commit -m "测试：记录共享题库运行环境验收"`

### Task 2: 执行一次受限真实导入闭环

**Spec:** 第 5.2、6、9.2 节。

**Outcome:** 一次真实批次在限制内完成可观测的导入链路，或在外部限制出现时以脱敏证据安全停止。

**Files:**
- Modify: `docs/reports/集成测试记录.md`

**Interfaces:**
- 使用临时 `Qwen/Qwen3-Embedding-8B` 1024 维 binding 与 `POST /api/v1/imports/zjw-batches`。
- batch、job、paper、question 通过现有查询 API、前端页面和 PostgreSQL 只读查询验证。

**Acceptance behavior:**
- 先验证 `.env.runtime` 仅为未跟踪文件、模型连接成功且 active binding 维度为 1024。
- 真实 batch 固定两页、三张、10--20 秒；至少一张成功时，记录标准 PDF、Markdown、候选题、Embedding、路由和正式题关系。
- 外部失败时不再次提交 batch；报告记录 batch id、扫描页数、脱敏 reason 和停止位置，不制造数据补齐验收等级。

**Focused verification:**
- 先执行只读配置、数据库和前端健康检查。
- 经授权后执行一次 batch，轮询其状态并查询最终数据及四个前端页面。
- 检查报告不含敏感值或第三方原始响应。

**Commit:** `git commit -m "测试：记录共享题库真实导入闭环"`

### Task 3: 完成质量门禁、综合审查和普通发布

**Spec:** 第 8、9.1、10、11 节。

**Outcome:** 代码、Compose、安全扫描和当前分支关系均具备最新证据；仅在快进安全时普通推送 `main`。

**Files:**
- Modify only for V1 blocker fixes in their owning files.

**Interfaces:**
- 后端门禁：`ruff check app/`、`python -m pytest tests/`、`alembic upgrade head`。
- 前端门禁：`npm run lint`、`npm test`、`npm run build`、共享题库 Playwright E2E。
- 发布前提：`origin/main` 是本地 `main` 祖先，工作树不含密钥、数据产物或意外变更。

**Acceptance behavior:**
- Compose 稳定与开发配置均可解析；敏感信息扫描与 tracked-file 检查无命中。
- 只进行一次覆盖当前范围的综合审查；V1 blocker 回到所属实现批次修复并做定向复核，非阻塞加固写入 backlog。
- 分支无分叉时使用普通 push；分叉、认证失败或安全扫描失败均停止，不 rebase、不 force push。

**Focused verification:**
- 依照 CI 分别运行后端、前端、Compose 与敏感信息门禁。
- `git diff --check`、`git status --short --branch`、`git merge-base --is-ancestor origin/main main`。
- 使用最新命令输出完成 `verification-before-completion`，再执行一次综合审查。

**Commit:** 阻塞修复各自独立提交；验收报告提交后才执行普通 push。
