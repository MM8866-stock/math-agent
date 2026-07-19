# 共享题库 V1 Mac 原生运行闭环验收 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在原生环境、同源 API、模型和受限导入通过后，以受控真实外部服务验证 V1 主链，并留下可复核的 Mac 与 GitHub 发布证据。

**Architecture:** Docker 验收只覆盖 PostgreSQL/Redis；FastAPI、Celery、Next.js、迁移、模型 CLI 与 Playwright 均在 Mac 原生 Python 3.14/Node 24 环境运行。真实模型和组卷网各自单次授权，任何外部限制立即停止；最终仅在用户明确授权后普通 push。

**Tech Stack:** macOS, Python 3.14, Node.js 24, Playwright 1.60.0, Docker Desktop/Compose, PostgreSQL 16 + pgvector, Redis 7, pytest, Vitest, curl, Git.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 依赖五份当前计划中的环境、同源 API、模型与受限导入均完成并有最新提交/验证证据。
- 环境证据必须区分 Docker db/redis 与 Mac 原生 Alembic/FastAPI/Celery/Next.js/Playwright；不得用 Compose 状态替代应用进程证据。
- 真实模型、真实组卷网和 GitHub push 分别需要用户届时明确授权；未授权时只完成本地门禁与脱敏准备。
- 真实组卷网最多两页、三张新试卷、10--20 秒间隔；401/403/429、登录/验证码、超时、重复页或循环立即停止且不重试。
- 报告不记录 Token、Cookie、Authorization、连接串、环境值、完整外站正文或原始异常。

---

### Task 1: 验证原生同源与真实 1024 维模型

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 4、5、8 节。

**Outcome:** 原生前端同源 health/API 可用；在单次授权下已有 active binding 保持零写，或真实模型探测返回 1024 维并激活临时 binding。

**Files:**
- Create: `scripts/repository_preflight.py`
- Create: `scripts/tests/test_repository_preflight.py`
- Modify: `docs/reports/集成测试记录.md`

**Interfaces:**
- 基础证据包含版本、doctor、db/redis health、Alembic head、原生 API/前端/Celery 状态及 `/api/v1/health` 同源响应。
- 模型验收先查询数据库；已有 active binding 记录零变更证据，不调用第三方。仅 bootstrap-required 且用户授权时执行原生 CLI 真实探测。

**Acceptance behavior:**
- 浏览器请求只到 3000 同源；server-only 内部目标为回环后端，bundle 无秘密/内部地址。
- 模型维度精确 1024，provider/revision/binding/审计一致；失败不替换旧 active binding。

**Focused verification:**
- GREEN: `./scripts/dev-services.sh doctor && curl --fail http://127.0.0.1:8000/api/v1/health && curl --fail http://127.0.0.1:3000/api/v1/health` — expected: PASS.
- Authorized batch check: `cd backend && python -m app.cli configure-model` — expected: active/created with dimension 1024 or a redacted external failure.

**Commit:**

`git commit -m "测试：记录 Mac 原生同源与模型证据"`

### Task 2: 执行一次受限真实组卷网闭环

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 6、8 节。

**Outcome:** 在单次授权下从批准来源最多扫描两页、接收三张新试卷，形成至少一张正式题或以真实限制安全暂停，并记录 UI/数据库/审计证据。

**Files:**
- Modify: `docs/reports/集成测试记录.md`

**Interfaces:**
- 提交 payload 固定 2/3/10--20；记录 batch/job/paper/question 标识、最终计数和安全状态，不记录敏感 URL 查询/正文。
- 浏览器检查覆盖 1280x720 与 390x844、导入中心、试卷库、题库/审核中心、控制台和网络错误。

**Acceptance behavior:**
- 成功路径核对标准 PDF、候选/正式题、试卷题关系、向量快照、审核/审计；受限路径只访问到触发点并 paused。
- 不超预算、不自动重试、不绕过验证码/登录，不因外部失败伪造成功。

**Focused verification:**
- Preflight: `cd backend && python -m pytest tests/test_import_zjw_api.py tests/test_discovery_tasks.py tests/test_zjw_discovery.py tests/test_prepare_pdf_stage.py -q` — expected: PASS without real network.
- Authorized batch check: submit one approved batch and inspect API/database/UI — expected: bounded success or safe paused state.

**Commit:**

`git commit -m "测试：记录受限组卷网真实闭环"`

### Task 3: 执行最终门禁、审查与授权发布

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 7、8 节；[Mac 原生环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 8 节。

**Outcome:** 当前分支拥有最新代码、环境、数据保留、浏览器、安全和 Git 祖先关系证据；只在 HTTPS 凭据/快进关系正确且用户授权时普通 push。

**Files:**
- Modify: `docs/reports/集成测试记录.md`
- Modify: `docs/superpowers/runs/2026-07-17-question-bank-v1-macos-goal.md`

**Interfaces:**
- 后端门禁：锁定 Python 3.14 环境下 Ruff、全量 pytest、Alembic head。
- 前端门禁：Node 24/npm 11 下 lint、全量 Vitest、build、Playwright 1.60.0 E2E。
- 环境门禁：scripts 全测、默认/integration Compose config、doctor、原生服务 health、卷/storage 保留。
- 发布前只读检查：敏感文件、`git diff --check`、fetch、`origin/main` 祖先关系、`ls-remote`；push 必须另获授权且禁止 force。
- `repository_preflight.py` 拒绝跟踪 `.env`/`.env.runtime`、私钥、常见真实 Token 形态和包含值的敏感配置，输出只含规则名与路径，不回显匹配内容；fixture 测试覆盖允许的 example/假值和拒绝的真实形态。

**Acceptance behavior:**
- 任一失败回到所属批次修复并重新跑覆盖门禁；非阻塞加固进入 backlog，不伪装为完成。
- 最终 review 覆盖批准设计、提交范围、文件上传/秘密/SQL安全与证据完整性。

**Focused verification:**
- RED: `python3 -m unittest scripts.tests.test_repository_preflight -v` — expected failure: repository preflight is absent.
- GREEN: `python3 -m unittest scripts.tests.test_repository_preflight -v && python3 scripts/repository_preflight.py` — expected: PASS without secret values in output.
- GREEN: `cd backend && ruff check app && python -m pytest tests -q && alembic upgrade head` — expected: PASS.
- GREEN: `cd frontend && npm run lint && npm test && npm run build && npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts` — expected: PASS.
- Local batch check: `python3 -m unittest discover -s scripts/tests -p 'test_*.py' -v && python3 scripts/repository_preflight.py && docker compose --env-file backend/.env -f compose.yml config --quiet && docker compose --env-file .env.runtime -f compose.integration.yml -f compose.integration.dev.yml config --quiet && git diff --check` — expected: PASS before any network publish check.
- Authorized release check: `git fetch origin && git merge-base --is-ancestor origin/main HEAD && test "$(git ls-remote origin refs/heads/main | cut -f1)" = "$(git rev-parse origin/main)"` — expected: remote head matches fetched tracking head and current branch is a fast-forward descendant; ordinary push remains a separate explicitly authorized action.

**Commit:**

`git commit -m "测试：记录共享题库 V1 Mac 原生闭环"`
