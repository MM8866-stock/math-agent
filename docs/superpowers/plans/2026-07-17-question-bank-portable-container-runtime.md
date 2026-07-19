# 共享题库平台无关容器运行环境 Implementation Plan

> **状态：已由 Mac 原生环境计划替代，仅供历史追溯。** 本计划中的全应用 Compose
> 资产仍可作为可选集成实现证据，但“宿主只需 Docker”、`compose.dev.yml`、默认
> `dev-services.sh dev`、`migrate-storage` 与仓库 LaunchAgent 不再是当前执行入口。

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for this approved Goal.

**Goal:** 建立依赖归属项目、宿主只需 Docker、稳定与开发模式一致且由 Mac launchd 可选恢复的平台无关运行环境。

**Architecture:** 核心镜像在 `/workspace` 保持 backend、frontend 与 scripts/zjw 的项目边界，运行配置由轻量 runtime-tools 容器生成，数据只进入明确命名卷。稳定模式使用健康依赖拓扑，开发模式使用 Compose Watch 同步源码，不再用源码 bind mount 叠加依赖卷；Mac launchd 只调用平台无关的稳定入口。

**Tech Stack:** Docker Engine/Desktop, Docker Compose v5, multi-arch Docker images, Bash, Python 3.11 runtime-tools container, PostgreSQL 16 with pgvector, Redis 7, Next.js 16, FastAPI, Celery, Compose Watch, launchd.

**Approved Spec:** [2026-07-17-question-bank-portable-container-runtime-design.md](../specs/2026-07-17-question-bank-portable-container-runtime-design.md)

## Global Constraints

- 核心运行不得依赖宿主 Python、Node、npm、Playwright、绝对路径、CPU 架构或 Mac/WSL 网络信息。
- `.env.runtime` 是 Compose 唯一配置输入；`backend/.env` 仅可作为显式、可选的旧配置迁移源。
- 不输出 `.env.runtime` 内容、连接串、Token、容器完整环境或第三方响应；测试只能使用 fixture 值。
- 数据卷、旧 `backend/storage` 和现有未跟踪 `.codex/hooks*` 不得删除、暂存或覆盖。
- 稳定/开发脚本不得使用 `down -v`；镜像采用本地优先的 `pull_policy: missing`。
- 当前 worktree 中尚未提交的环境试验改动由 Task 1 至 Task 3 按本计划重新收敛，不单独保留临时方案。

---

### Task 1: 容器化运行配置与聚合预检

**Spec:** [平台无关容器运行环境设计](../specs/2026-07-17-question-bank-portable-container-runtime-design.md)，第 2、5、7、9 节。

**Outcome:** 全新或已有 worktree 可只依赖 Docker 创建/复用 `.env.runtime`，并在任何状态变更前一次获得完整、脱敏的运行前置检查结果。

**Files:**
- Create: `scripts/runtime-tools.Dockerfile`
- Modify: `scripts/runtime_env.py`
- Modify: `scripts/dev-services.sh`
- Modify: `.env.runtime.example`
- Modify: `scripts/tests/test_runtime_env.py`
- Modify: `scripts/tests/test_service_scripts.py`
- Modify: `.dockerignore`

**Interfaces:**
- `math-agent-runtime-tools:local` 只包含 Python 标准库与运行工具；`dev-services.sh` 通过项目目录挂载调用它，POSIX 环境映射当前 uid/gid。
- `runtime_env.py init --runtime PATH [--source PATH]` 的 source 改为可选；无 source 时生成结构性配置并将外部 Token 初始化为空，已有有效值不覆盖。
- `dev-services.sh` 公开 `doctor`，聚合 Docker CLI、Compose、Engine、运行文件权限/键集合、稳定与开发 Compose 展开和回环端口契约；所有检查执行完后统一返回成功或失败。旧存储迁移状态在 Task 2 定义迁移接口后接入。
- `start` 与 `dev` 先构建/调用 runtime-tools 初始化配置，再调用同一 doctor；`status`、`logs` 和 `stop` 保持无状态或非破坏语义。

**Acceptance behavior:**
- 宿主 PATH 中没有 Python 和 Node 时，runtime-tools 仍可创建权限为 `0600` 的完整运行文件。
- 完整 `.env.runtime` 在 source 不存在时幂等成功；显式 source 只导入 `MINERU_TOKEN` 与映射后的 `SILICONFLOW_API_KEY`。
- doctor 同时报告全部检查项，不打印秘密，不因第一项失败提前退出，也不创建/删除应用容器或数据卷。
- Docker 不可用、Compose 配置无效、运行文件权限错误或旧存储待迁移时返回非零，并保留可操作的稳定错误类别。

**Focused verification:**
- RED: `python -m unittest scripts.tests.test_runtime_env scripts.tests.test_service_scripts -v` — expected failure: optional source, runtime-tools execution and aggregate doctor contracts are absent.
- GREEN: `python -m unittest scripts.tests.test_runtime_env scripts.tests.test_service_scripts -v` — expected: PASS with no fixture secret in output.
- Batch check: `docker build -f scripts/runtime-tools.Dockerfile -t math-agent-runtime-tools:local . && ./scripts/dev-services.sh doctor` — expected: runtime-tools builds for the current platform and doctor emits one complete redacted report.

**Commit:**

`git commit -m "运行：容器化配置与环境预检"`

### Task 2: 统一项目归属镜像、稳定 Compose 与存储迁移

**Spec:** [平台无关容器运行环境设计](../specs/2026-07-17-question-bank-portable-container-runtime-design.md)，第 3、4、7、9 节。

**Outcome:** backend、frontend 与 ZJW 依赖分别跟随项目清单构建，稳定栈只使用项目命名数据卷，并安全迁移现有本机 artifact 数据。

**Files:**
- Modify: `backend/Dockerfile`
- Modify: `frontend/Dockerfile`
- Modify: `compose.yml`
- Create: `scripts/runtime_storage.py`
- Create: `scripts/tests/test_runtime_storage.py`
- Modify: `scripts/runtime-tools.Dockerfile`
- Modify: `scripts/dev-services.sh`
- Modify: `scripts/tests/test_compose_contract.py`
- Modify: `.dockerignore`

**Interfaces:**
- 后端镜像使用 `/workspace/backend/.venv` 与 `/workspace/scripts/zjw/node_modules`；前端镜像使用 `/workspace/frontend/node_modules`，不定义共享 `/app/node_modules`。
- Dockerfile 的基础镜像、PyPI 与 npm registry 均可由非秘密 build arg 覆盖；默认标签必须支持多架构，Compose 不固定 platform。
- `compose.yml` 保持六个服务和现有健康依赖，新增 `math-agent-storage-data` 命名卷并挂载到 backend/celery 的 `/workspace/backend/storage`；PostgreSQL 与 Redis 现有卷名保持。
- `runtime_storage.py migrate SOURCE TARGET` 只向空目标复制，完成后记录并校验文件数与总字节数；已匹配的迁移幂等成功，非空冲突目标失败且不删除源。
- `dev-services.sh migrate-storage` 构建 runtime-tools，创建目标命名卷，并在隔离容器中执行显式迁移；doctor 可区分无需迁移、待迁移、已迁移和冲突。
- Task 1 的 doctor 在本任务扩展存储迁移检查，并使 start/dev 在待迁移或冲突状态下停止。

**Acceptance behavior:**
- 镜像内三个依赖域分别位于自己的项目目录，宿主 `.venv` 与 `node_modules` 不进入构建上下文或运行容器。
- 现有 backend/storage 非空时必须先迁移；目标卷非空但没有匹配证据时 start/dev 停止，不能静默切换到不一致数据。
- 迁移后源目录原样保留，目标文件数和总字节数一致；stop/start 不改变三个数据卷创建时间和 Alembic 版本。
- 本地已有镜像不访问仓库；缺失镜像才通过可配置引用拉取，项目不修改 `~/.docker/config.json`。

**Focused verification:**
- RED: `python -m unittest scripts.tests.test_runtime_storage scripts.tests.test_compose_contract -v` — expected failure: project-owned paths, storage volume and safe migration are absent.
- GREEN: `python -m unittest scripts.tests.test_runtime_storage scripts.tests.test_compose_contract -v` — expected: PASS for empty, migrated, idempotent and conflict cases.
- Batch check: `docker compose --env-file .env.runtime -f compose.yml config --quiet && docker compose --env-file .env.runtime -f compose.yml build backend frontend && ./scripts/dev-services.sh migrate-storage` — expected: multi-arch-compatible images build and legacy storage is preserved or safely reported as already migrated.

**Commit:**

`git commit -m "运行：统一容器布局与数据卷"`

### Task 3: 用 Compose Watch 完成平台无关开发模式

**Spec:** [平台无关容器运行环境设计](../specs/2026-07-17-question-bank-portable-container-runtime-design.md)，第 6、8、9 节。

**Outcome:** 第一次与后续进入开发模式均直接使用镜像依赖，通过 Compose Watch 更新源码，不创建或复用任何依赖卷。

**Files:**
- Modify: `frontend/Dockerfile`
- Modify: `compose.dev.yml`
- Modify: `scripts/dev-services.sh`
- Modify: `scripts/tests/test_compose_contract.py`
- Modify: `scripts/tests/test_service_scripts.py`
- Modify: `docs/guides/Mac-Docker-Compose运行指南.md`
- Modify: `README.md`
- Modify: `docs/guides/前后端联调测试指南.md`

**Interfaces:**
- frontend Dockerfile 提供 `development` target，包含 frontend 源码和项目内 node_modules；后端开发继续使用同一 backend image。
- `compose.dev.yml` 只覆盖开发命令和 `develop.watch`，不定义 source bind、frontend node_modules 或 ZJW node_modules 卷。
- Watch 对 backend 使用 sync + Uvicorn reload，对 celery 使用 sync+restart，对 ZJW 脚本使用 sync，对 frontend/src 使用 sync；requirements、package manifests、lockfiles 与顶层构建配置使用 rebuild。
- `dev-services.sh dev` 先 detached 构建/启动开发栈，再以前台 `docker compose watch --no-up` 运行；退出 watcher 不删除容器或数据，`stop` 统一停止。

**Acceptance behavior:**
- 空开发缓存状态首次启动不会发生 Docker copy-up、并发 mkdir 或依赖卷竞争；Compose 展开只包含三个业务数据卷。
- backend、Celery、ZJW 与 frontend 源码变化分别触发预期同步/重启；依赖清单变化触发镜像重建而不是继续使用陈旧卷。
- 稳定 start 不包含 Watch；LaunchAgent 仍只调用 start。Mac 专用脚本不进入核心 Compose，其他平台可直接使用相同 compose 文件。
- 文档不再要求宿主 Python/Node 或复制 node_modules，明确 dev watcher 前台生命周期和 runtime-tools 初始化方式。

**Focused verification:**
- RED: `python -m unittest scripts.tests.test_compose_contract scripts.tests.test_service_scripts -v` — expected failure: Watch-only source flow and dependency-volume removal are absent.
- GREEN: `python -m unittest scripts.tests.test_compose_contract scripts.tests.test_service_scripts -v` — expected: PASS.
- Batch check: `docker compose --env-file .env.runtime -f compose.yml -f compose.dev.yml config --quiet; ./scripts/dev-services.sh dev` — expected: all long-running services become healthy, Watch stays active, one backend and one frontend source edit are observed, and Ctrl-C leaves data intact.

**Commit:**

`git commit -m "开发：切换 Compose Watch 源码同步"`

### Task 4: 完成环境闭环、Mac 适配与证据

**Spec:** [平台无关容器运行环境设计](../specs/2026-07-17-question-bank-portable-container-runtime-design.md)，第 8、10 节。

**Outcome:** 核心环境拥有当前分支的完整自动化与实际运行证据，Mac LaunchAgent 可恢复稳定栈且不会改变平台无关核心。

**Files:**
- Modify: `scripts/install-macos-launch-agent.sh`
- Modify: `scripts/tests/test_service_scripts.py`
- Modify: `docs/guides/Mac-Docker-Compose运行指南.md`
- Modify: `docs/guides/macOS部署指南.md`
- Modify: `docs/reports/集成测试记录.md`
- Modify: `docs/superpowers/runs/2026-07-17-question-bank-v1-macos-goal.md`

**Interfaces:**
- LaunchAgent 只设置 Docker/Compose 可用 PATH 并调用当前 worktree 的 `dev-services.sh start`；不包含 Python、Node、源码同步或 secret 参数。
- 集成报告记录 Docker/Compose 版本、镜像平台、doctor 摘要、稳定/开发健康、Watch 行为、卷保留、端口绑定、LaunchAgent 状态和未覆盖项，不记录秘密或完整日志。
- Goal 账本冻结环境里程碑提交范围、验证证据、当前 Agent、下一应用里程碑和真实外部调用授权边界。

**Acceptance behavior:**
- doctor、22+ 环境测试、Bash 语法、两份 Compose 配置、镜像构建、稳定/开发切换和健康检查全部通过。
- stop/start 后 Alembic 仍为 `0019_provider_revisions`，PostgreSQL、Redis、storage 三个命名卷保持；端口仅为批准的回环绑定。
- 安装、status、restart 和卸载/重装 LaunchAgent 不删除容器或卷；登录恢复最终运行稳定镜像而非 Watch。
- 一次环境里程碑综合审查只检查批准设计、数据安全、平台耦合和证据充分性；阻塞修复后只复核报告问题。

**Focused verification:**
- GREEN: `python -m unittest discover -s scripts/tests -p 'test_*.py' -v; bash -n scripts/dev-services.sh; bash -n scripts/install-macos-launch-agent.sh` — expected: PASS.
- GREEN: `./scripts/dev-services.sh doctor; ./scripts/dev-services.sh stop; ./scripts/dev-services.sh start; ./scripts/dev-services.sh status; curl --fail http://127.0.0.1:8000/api/v1/health` — expected: stable recovery and health PASS.
- Batch check: `./scripts/install-macos-launch-agent.sh install; ./scripts/install-macos-launch-agent.sh restart; launchctl print gui/$(id -u)/com.math-agent.compose; git diff --check` — expected: LaunchAgent visible, stable stack healthy, data retained and Git diff clean.

**Commit:**

`git commit -m "测试：记录平台无关环境闭环"`
