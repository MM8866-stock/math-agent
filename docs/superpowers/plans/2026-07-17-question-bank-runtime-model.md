# 共享题库运行时 Embedding 初始化 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use `superpowers:subagent-driven-development` for an approved large Goal, or `superpowers:executing-plans` for inline execution.

**Goal:** 在开发环境没有生效题目向量绑定时，安全初始化可验证的硅基流动 Embedding 配置；已有数据库配置始终优先。

**Architecture:** 复用现有模型服务、密钥加密、revision、binding 测试和审计层，不直接写表。Compose 通过一次性 `configure-model` 服务在迁移后执行初始化；常规启动不会覆盖已有绑定或自动替换密钥。

**Tech Stack:** FastAPI、SQLAlchemy 2、Fernet、现有模型服务层、Docker Compose、pytest。

**Approved Spec:** [`../specs/2026-07-14-question-bank-v1-operational-closure-design.md`](../specs/2026-07-14-question-bank-v1-operational-closure-design.md)

## Global Constraints

- 依赖 `2026-07-17-question-bank-runtime-compose.md` 的 `.env.runtime` 与基础 Compose 契约。
- 仅当 `ENV != production`、数据库没有 active `question_embedding` binding 且 `SILICONFLOW_API_KEY` 非空时创建临时配置。
- 不得在 CLI、审计、异常、测试快照或 Compose 输出中暴露 API key、Fernet key 或数据库 URL。
- 密钥替换只能作用于名称为“本地临时硅基流动”的服务商，绝不批量更新管理员服务商。

---

### Task 1: 实现数据库优先的临时 Embedding 配置

**Spec:** 第 5.2 节“开发环境临时 Embedding 初始化”。

**Outcome:** 运行时可保留已有 active binding，或安全创建、连接测试并激活 `Qwen/Qwen3-Embedding-8B` 的 1024 维临时 binding；密钥轮换是显式操作。

**Files:**
- Create: `backend/app/services/settings/runtime_model.py`
- Create: `backend/app/cli.py`
- Create: `backend/tests/test_runtime_model_config.py`
- Modify: `backend/app/config.py`
- Modify: `compose.yml`

**Interfaces:**
- `configure_temporary_embedding(db, api_key, gateway=None) -> RuntimeModelResult` 返回数据库配置保留或临时 binding 激活状态。
- `replace_temporary_provider_key(db, api_key, gateway=None) -> RuntimeModelResult` 只更新命名临时服务商。
- CLI 支持 `python -m app.cli configure-model` 与 `python -m app.cli configure-model --replace-temporary-key`。
- Compose 增加一次性 `configure-model` 服务；它位于 `migrate` 之后，导入相关应用服务在其成功后启动。

**Acceptance behavior:**
- 已有 active binding 时不联网、不改数据；空库时使用现有服务层完成 provider、draft、连接测试、binding 激活和审计。
- 生产环境拒绝临时 bootstrap；密钥缺失时返回稳定、脱敏错误。
- `--replace-temporary-key` 创建正常的 revision，不影响其他 provider 或其 binding。

**Focused verification:**
- RED: `cd backend && python -m pytest tests/test_runtime_model_config.py -q`，预期 runtime service 不存在。
- GREEN: `cd backend && python -m pytest tests/test_runtime_model_config.py tests/test_settings_api.py -q`。
- Batch check: `docker compose --env-file .env.runtime -f compose.yml config --quiet`，并在空库及已有 binding 的隔离环境中运行 CLI。

**Commit:** `git commit -m "模型：初始化临时硅基流动题目向量配置"`
