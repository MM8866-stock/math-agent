# 共享题库 Mac 原生运行时 Embedding 初始化 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在 Mac 原生 Python 3.14 环境中，为非生产空库安全创建并激活临时硅基流动题目向量绑定，同时保持已有 active binding 优先和显式密钥替换。

**Architecture:** 原生 CLI 复用现有 provider/revision/binding、连接探测、审计和激活服务，不直接写表。模型初始化是显式、幂等的应用操作；Docker 只提供回环 PostgreSQL/Redis，不新增 configure-model Compose 服务或应用依赖图。

**Tech Stack:** Python 3.14, FastAPI, SQLAlchemy 2, PostgreSQL 16 + pgvector, Fernet, pytest.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 依赖 Mac 原生环境计划和 `backend/.env`；数据库通过 `127.0.0.1:5432` 访问，模型 CLI 不由 Compose、Dockerfile 或 LaunchAgent 实现。
- 仅当 `ENV != production`、没有 active `question_embedding` binding 且 API key 非空时允许 bootstrap。
- 已有 active binding 时必须零写入、零网络调用、零密钥替换；失败不得覆盖现有 provider/binding/revision/key。
- 临时 provider 名固定“本地临时硅基流动”，模型固定 `Qwen/Qwen3-Embedding-8B`，维度固定 1024；只有显式替换命令可更新它的 key。
- API key、Fernet key、数据库 URL 和原始 provider 异常不得进入 CLI、审计、测试快照、日志或报告。

---

### Task 1: 实现数据库优先的临时模型 CLI

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 5、8 节。

**Outcome:** 原生 CLI 可保留已有 active binding，或在空库中创建、探测、测试并激活 1024 维临时 binding；替换临时 key 使用独立显式命令。

**Files:**
- Create: `backend/app/services/settings/runtime_model.py`
- Create: `backend/app/cli.py`
- Create: `backend/tests/test_runtime_model_config.py`
- Modify: `backend/app/config.py`
- Modify: `backend/tests/test_settings_api.py`
- Modify: `backend/.env.example`

**Interfaces:**
- `RuntimeModelResult` 与 `configure_runtime_embedding(db, *, api_key, api_url, actor, gateway)` 返回 action/provider_id/binding_id/dimension/changed，不含秘密。
- `replace_temporary_provider_key(db, *, api_key, actor, gateway)` 只更新固定名称临时 provider；不存在时返回稳定业务错误。
- `python -m app.cli model-status` 只读返回 `active|bootstrap-required|rebuild-required|configuration-error`；`configure-model` 与 `configure-model --replace-temporary-key` 成功只输出 action/binding id/dimension，失败输出稳定错误码并非零退出。
- Settings 新增 `SILICONFLOW_API_KEY`/`SILICONFLOW_API_URL`；CLI 从 `backend/.env` 读取，使用固定系统 Identity 记录审计。

**Acceptance behavior:**
- 已有 active binding 时不调用 gateway、不创建 revision/审计；空库复用现有 service 创建 enabled provider、ready/active binding，维度 1024。
- production、空 key、非 HTTPS provider、探测/激活失败保持数据库一致且脱敏。
- 若存在正式题但无 active binding，返回明确的 rebuild-required 状态，不假装激活。

**Implementation notes:**
- 不绕过 DNS/public-address、Fernet、版本冲突或 binding 状态机；空库激活不排队重建。

**Focused verification:**
- RED: `cd backend && python -m pytest tests/test_runtime_model_config.py -q` — expected failure: service/CLI absent.
- GREEN: `cd backend && python -m pytest tests/test_runtime_model_config.py tests/test_settings_api.py tests/test_api_auth.py -q` — expected: PASS with fake gateway.
- Batch check: `cd backend && python -m app.cli model-status --help && python -m app.cli configure-model --help` — expected: explicit read-only status/configure/replacement semantics, no secret read/output.

**Commit:**

`git commit -m "模型：初始化 Mac 原生临时向量绑定"`

### Task 2: 接入原生环境 Doctor 与操作文档

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 5、8 节；[Mac 原生环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 6、8 节。

**Outcome:** Doctor 能区分 active、bootstrap-required、rebuild-required 和配置失败；操作人员可显式重跑模型 CLI，而无需重启 db/redis 或应用。

**Files:**
- Modify: `scripts/native_dev.py`
- Modify: `scripts/tests/test_native_dev.py`
- Modify: `docs/guides/前后端联调测试指南.md`
- Modify: `docs/guides/macOS部署指南.md`

**Interfaces:**
- Doctor 只调用脱敏的 `python -m app.cli model-status`，不执行网络探测/写入。
- 操作文档在原生 venv 中显式运行 configure/replace，密钥替换不会成为 `start`/bootstrap 的隐式副作用。

**Acceptance behavior:**
- 缺 key 或 bootstrap-required 不阻止无关页面启动，但导入前置检查明确失败；已有 active binding 可重启所有本机进程而零写入。
- 重跑 configure 不停止 PostgreSQL/Redis/前端，不删除卷或替换 key。

**Focused verification:**
- RED: `python3 -m unittest scripts.tests.test_native_dev -v` — expected failure: model readiness check absent.
- GREEN: `python3 -m unittest scripts.tests.test_native_dev -v && (cd backend && python -m pytest tests/test_runtime_model_config.py -q)` — expected: PASS.
- Batch check: `./scripts/dev-services.sh doctor` — expected: one redacted model readiness category.

**Commit:**

`git commit -m "运行：接入原生模型就绪检查"`
