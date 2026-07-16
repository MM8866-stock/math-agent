# 共享题库 V1 Mac 本机运行闭环验收 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在环境、同源 API、模型和受限导入均通过后，以受控真实外部服务验证共享题库 V1 主链，并留下可复核的 Mac 与 GitHub 发布证据。

**Architecture:** 环境基线先独立完成并记录 Docker Desktop 与 LaunchAgent 证据。应用验收随后验证同源前端、真实 1024 维 Embedding 和一次受限组卷网 batch；外部限制或模型失败立即停止当前验收。最终门禁使用 CI 同等命令和 Mac HTTPS 凭据链，只有用户明确授权时才普通 push。

**Tech Stack:** macOS, Docker Desktop, Docker Compose v5, launchd, pytest, Vitest, Playwright, curl, PostgreSQL, Git, macOS Keychain or GitHub CLI.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 依赖以下计划均已完成且有最新验证证据：question-bank-macos-environment、question-bank-same-origin-api、question-bank-runtime-model、question-bank-zjw-bounded-import。
- 环境启动、停止、卷保留和 LaunchAgent 验收不在本计划重复实现；本计划只引用环境基线报告，避免外部服务波动污染环境结论。
- 真实组卷网验收最多扫描两页、最多接收三张新试卷，列表与详情请求等待范围为 10 至 20 秒；限制、验证码、登录、429、超时或循环出现后立即停止且不自动重试。
- 不向 Git、报告、截图、终端输出或审计写入 .env.runtime 内容、Token、Authorization、Cookie、数据库 URL、完整第三方响应或敏感查询参数。
- 真实模型调用、真实外站创建 batch 和 GitHub push 都需要操作时的用户明确授权；认证失败、分叉、安全扫描失败或质量门禁失败时停止，不 rebase、不 force push。

---

### Task 1: 记录同源 API 与真实模型 bootstrap 验收

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 4、5、8 节。

**Outcome:** Mac 本机前端经同源 API 工作，真实硅基流动返回 1024 维向量，或以脱敏事实记录安全停止；已有 active binding 的保留行为同样有证据。

**Files:**
- Modify: docs/reports/集成测试记录.md

**Interfaces:**
- 报告新增带日期的 Mac 应用 smoke 记录，包含前端地址、同源 /api/v1/health、BACKEND_INTERNAL_URL 解析结果、active binding id、model name、dimension、provider 状态和失败类别；不记录秘密值。
- 通过 scripts/dev-services.sh status 与前端同源 health 作为服务入口；模型初始化只通过 scripts/dev-services.sh configure-model 或等价一次性 Compose 服务执行。

**Acceptance behavior:**
- 浏览器入口 http://127.0.0.1:3000 的 /api/v1/health 成功响应，浏览器正常流程不直连 8000；后端 8000 仅作为本机诊断端点。
- 空库 bootstrap 成功时产生 1024 维 active question_embedding binding；已有 active binding 时配置命令不联网、不改数据；真实 provider 失败时不替换已有 binding。
- 报告明确标记真实模型调用已获授权、通过、失败或未执行，区分模型配置失败与环境启动失败。

**Implementation notes:**
- 在执行真实模型调用前先运行所有本地只读健康检查；若用户未授权外部调用，只记录未覆盖原因，不尝试以 fixture 冒充真实验收。

**Focused verification:**
- GREEN: ./scripts/dev-services.sh status; curl --fail http://127.0.0.1:3000/api/v1/health; curl --fail http://127.0.0.1:8000/api/v1/health — expected: same-origin and diagnostic health checks succeed.
- Batch check: after explicit authorization, ./scripts/dev-services.sh configure-model; docker compose --env-file .env.runtime -f compose.yml ps — expected: configure-model result and active services are recorded without secret output.

**Commit:**

git commit -m "测试：记录 Mac 同源与模型验收"

### Task 2: 执行一次受限真实组卷网导入闭环

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 6、8 节。

**Outcome:** 一次真实验收 batch 在两页、三张和 10 至 20 秒范围内形成可观测导入链，或在真实外部限制下以脱敏、不可自动重试的证据安全停止。

**Files:**
- Modify: docs/reports/集成测试记录.md

**Interfaces:**
- 验收来源固定为 https://zujuan.xkw.com/gzsx/shijuan/jdcs/a310000y2026，调用 POST /api/v1/imports/zjw-batches 时显式传入 max_pages=2、max_new_papers=3、request_interval_min_seconds=10、request_interval_max_seconds=20。
- 通过 batch 查询、导入 job 查询、试卷与题目页面及只读数据库状态验证结果；报告只记录脱敏 batch id、页数、计数、稳定错误码和已形成的资源关系。

**Acceptance behavior:**
- 成功路径至少有一张正式题时，报告记录标准 PDF、Markdown、候选题、Embedding、审核路由和正式题关系，且所有数量不超过 batch 快照。
- 403、429、登录、验证码、超时、循环或详情限制出现时，不创建第二个 batch、不自动恢复，报告记录停止位置、扫描页数和安全 reason。
- 桌面 1280x720 与窄屏 390x844 均检查导入卡片、状态、错误展示和关键网络请求；外站限制不能被 UI 误显示为成功。

**Implementation notes:**
- 真实外站请求是单次受控操作；重跑前必须取得新的用户授权，即使上一次因外部限制而结束。

**Focused verification:**
- GREEN: cd backend && python -m pytest tests/test_import_zjw_api.py tests/test_discovery_tasks.py tests/test_prepare_pdf_stage.py -q — expected: deterministic policy and pause tests pass before external access.
- Batch check: after explicit authorization, submit one batch, poll GET /api/v1/imports/batches/{batch_id}, inspect resulting jobs and pages, then append the redacted result to docs/reports/集成测试记录.md — expected: one bounded terminal result with no sensitive payload.

**Commit:**

git commit -m "测试：记录受限组卷网真实导入"

### Task 3: 执行质量门禁、审查与 Mac GitHub 发布

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 7、8 节。

**Outcome:** 当前分支拥有最新的代码、Compose、安全、浏览器与 Git 祖先关系证据；仅在 HTTPS 凭据和快进关系均正确时普通推送 main。

**Files:**
- Modify: docs/reports/集成测试记录.md

**Interfaces:**
- 后端门禁为 ruff check app/、python -m pytest tests/、alembic upgrade head；前端门禁为 npm run lint、npm test、npm run build、npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts。
- 环境门禁为运行配置、稳定与开发 Compose config、scripts 测试、Docker 状态和 LaunchAgent 状态；发布前提为 git fetch origin、git merge-base --is-ancestor origin/main main 和 git ls-remote origin refs/heads/main。
- Mac HTTPS 认证只使用已存在的 Keychain 凭据，或由操作人员交互执行 gh auth login --git-protocol https；项目脚本不得保存 token 或调用 gh.exe。

**Acceptance behavior:**
- 质量门禁、Git diff 检查、忽略规则和敏感文件检查均有当前命令输出；任何失败都记录实际失败类别并停止发布。
- V1 blocker 回到所属实现批次修复并重新执行该批次定向验证；非阻塞加固写入现有 hardening backlog，不阻塞证据报告。
- verification-before-completion 与一次覆盖当前改动范围的代码审查完成后，才在用户明确授权下执行普通 git push；禁止 force push。

**Implementation notes:**
- 不把未跟踪的个人 .codex/hooks 文件视为本次计划变更；发布前只检查本次提交范围与已跟踪秘密边界。

**Focused verification:**
- GREEN: cd backend && ruff check app/ && python -m pytest tests/ && alembic upgrade head — expected: PASS.
- GREEN: cd frontend && npm run lint && npm test && npm run build && npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts — expected: PASS.
- Batch check: docker compose --env-file .env.runtime -f compose.yml config --quiet; docker compose --env-file .env.runtime -f compose.yml -f compose.dev.yml config --quiet; git diff --check; git fetch origin; git merge-base --is-ancestor origin/main main; git ls-remote origin refs/heads/main — expected: all pass before an authorized normal push.

**Commit:**

git commit -m "测试：记录共享题库 V1 运行闭环"
