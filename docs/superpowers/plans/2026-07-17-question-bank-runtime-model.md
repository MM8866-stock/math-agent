# 共享题库运行时 Embedding 初始化 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在非生产空库中安全创建并激活临时硅基流动题目向量绑定，同时让已有 active binding 始终优先且密钥替换保持显式。

**Architecture:** 新运行时服务复用现有 ModelProvider、ModelProviderRevision、ModelBinding、连接探测、审计和激活服务，不直接写表。CLI 仅编排数据库优先的 bootstrap；Compose 的一次性 configure-model 服务随后调用该 CLI，避免把基础环境启动和第三方模型探测混为同一环境批次。

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy 2, PostgreSQL, Fernet, existing model settings services, Docker Compose, pytest.

**Approved Spec:** [2026-07-17-question-bank-v1-macos-operational-closure-design.md](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)

## Global Constraints

- 依赖 Mac 环境基线计划已提供 .env.runtime、migrate、db、redis、backend、celery 和 frontend；本计划不得重定义 Dockerfile、卷、端口、LaunchAgent 或运行密钥初始化。
- 仅当 ENV 不等于 production、没有 active question_embedding binding 且 SILICONFLOW_API_KEY 非空时允许 bootstrap。
- 已有 active binding 时必须零写入、零网络调用、零密钥替换；失败不得覆盖已有 provider、binding、revision 或其密钥。
- 临时 provider 显示名固定为 本地临时硅基流动，模型固定为 Qwen/Qwen3-Embedding-8B，维度固定为 1024；密钥替换只允许该命名 provider。
- API key、Fernet key、数据库 URL 和 provider 原始异常不得进入 CLI、Compose、审计、测试快照、日志或报告。

---

### Task 1: 实现数据库优先的临时模型 bootstrap CLI

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 5、8 节。

**Outcome:** 操作人员可显式执行一次配置命令，安全保留现有 active binding，或创建、探测、测试并激活 1024 维临时 binding；替换临时 provider 密钥必须使用单独的显式参数。

**Files:**
- Create: backend/app/services/settings/runtime_model.py
- Create: backend/app/cli.py
- Create: backend/tests/test_runtime_model_config.py
- Modify: backend/app/config.py
- Modify: backend/tests/test_settings_api.py

**Interfaces:**
- runtime_model.py 导出 RuntimeModelResult 和 configure_runtime_embedding(db, *, api_key, api_url, actor, gateway)；结果包含 action、provider_id、binding_id、dimension 和 changed，但不含任何秘密字段。
- runtime_model.py 导出 replace_temporary_provider_key(db, *, api_key, actor, gateway)，只查找并更新显示名为 本地临时硅基流动 的 provider；找不到该 provider 时返回稳定业务错误。
- backend/app/cli.py 支持 python -m app.cli configure-model 和 python -m app.cli configure-model --replace-temporary-key，成功只输出 action、binding id 和 dimension；失败输出稳定错误码并返回非零。
- Settings 新增 SILICONFLOW_API_KEY 和 SILICONFLOW_API_URL，默认 API URL 为硅基流动兼容 OpenAI 的 HTTPS 地址；运行时 service 用固定系统 Identity 记录审计，不能依赖 HTTP 请求身份。

**Acceptance behavior:**
- 已有 active question_embedding binding 时 CLI 成功退出但不调用 gateway、不创建 revision、不更新审计。
- 空库时 service 复用 create_model_provider、create_question_embedding_draft、test_model_binding 和现有激活路径，创建 enabled provider、ready binding 与 active binding；返回维度必须为 1024。
- production、空 key、非 HTTPS provider、探测失败或激活失败都保持数据库一致并给出脱敏失败结果；只有 --replace-temporary-key 可创建该临时 provider 的新 revision。

**Implementation notes:**
- provider、draft、test、activation 的每一步均使用现有版本和审计语义；不要绕开 provider DNS/public-address 校验、Fernet 加密或 binding 状态机。
- 空库激活不应排队重建任务；若意外存在正式题但没有 active binding，沿用现有重建服务并由 CLI 返回明确的未完成状态，而不是假装已激活。

**Focused verification:**
- RED: cd backend && python -m pytest tests/test_runtime_model_config.py -q — expected failure: runtime service and CLI are absent.
- GREEN: cd backend && python -m pytest tests/test_runtime_model_config.py tests/test_settings_api.py tests/test_api_auth.py -q — expected: PASS with fake gateway coverage for existing binding, empty database, production refusal and explicit replacement.
- Batch check: cd backend && python -m app.cli configure-model --help — expected: command exposes only configure-model and explicit replacement semantics without reading a real secret.

**Commit:**

git commit -m "模型：初始化临时硅基流动题目向量"

### Task 2: 将模型 bootstrap 接入 Compose 生命周期

**Spec:** [Mac 本机运行闭环设计](../specs/2026-07-17-question-bank-v1-macos-operational-closure-design.md)，第 4.1、5、8 节。

**Outcome:** 基础环境完成迁移后可运行一次 configure-model；backend 和 celery 只有在模型配置成功或已存在 active binding 时才开始处理导入，操作人员也可显式重新运行该一次性服务。

**Files:**
- Modify: compose.yml
- Modify: scripts/dev-services.sh
- Modify: scripts/tests/test_compose_contract.py
- Modify: scripts/tests/test_service_scripts.py
- Modify: docs/guides/Mac-Docker-Compose运行指南.md
- Modify: docs/guides/前后端联调测试指南.md

**Interfaces:**
- compose.yml 新增一次性 configure-model 服务，依赖 migrate 成功，以 python -m app.cli configure-model 作为命令；它读取环境基线提供的 SILICONFLOW_API_KEY、MODEL_SECRET_ENCRYPTION_KEY、数据库和 Redis 配置。
- backend 与 celery 的依赖图在 configure-model 成功后继续启动；frontend 仍只依赖 backend 健康。已有 active binding 使 configure-model 幂等成功。
- scripts/dev-services.sh 新增 configure-model 子命令，使用同一 .env.runtime 和 Compose 项目运行一次性服务，不重建镜像、不删除卷、不替换 key。

**Acceptance behavior:**
- 缺少模型 key、production bootstrap 或连接测试失败时 configure-model 非零退出，backend/celery 不应错误地宣称导入就绪；已有 active binding 则稳定栈可正常恢复。
- 显式 configure-model 可在不重启 db、redis、frontend 或删除卷的情况下重跑；密钥替换仍必须由 CLI 的 --replace-temporary-key 明确触发，不成为 start 的隐式副作用。
- Compose 和脚本契约测试同时验证服务依赖、命令白名单和无秘密输出。

**Implementation notes:**
- 本任务只向环境层增加应用已定义的 configure-model 接口；不要将 provider bootstrap 逻辑搬入 Compose shell、Dockerfile 或 LaunchAgent。

**Focused verification:**
- RED: python -m unittest discover -s scripts/tests -p 'test_compose_contract.py' -v — expected failure: configure-model service is absent from the dependency graph.
- GREEN: python -m unittest discover -s scripts/tests -p 'test_compose_contract.py' -v; python -m unittest discover -s scripts/tests -p 'test_service_scripts.py' -v — expected: PASS.
- Batch check: docker compose --env-file .env.runtime -f compose.yml config --quiet; ./scripts/dev-services.sh configure-model; ./scripts/dev-services.sh status — expected: configuration result is explicit and services preserve volumes.

**Commit:**

git commit -m "运行：接入临时模型初始化服务"
