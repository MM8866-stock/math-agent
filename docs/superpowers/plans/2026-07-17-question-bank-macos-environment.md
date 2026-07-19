# 共享题库 Mac 原生开发环境 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 将当前六服务全容器开发栈无损迁移为 Mac 原生 FastAPI/Celery/Next.js、项目本地依赖和 Docker PostgreSQL/Redis，并保留可回退的全应用集成栈。

**Architecture:** 宿主共享 Python 3.14、Node 24/npm 11、Docker Desktop 和 Playwright 浏览器缓存；项目拥有 `backend/.venv` 与两个 `node_modules`。默认 `compose.yml` 只管理数据库和 Redis，原六服务栈改为 `compose.integration.yml`；配置与 storage 先迁移并校验，随后才停止应用容器切换原生进程。

**Tech Stack:** macOS, Python 3.14, pip-tools, Node.js 24 LTS, npm 11, Playwright 1.60.0, Docker Desktop, Docker Compose v5, PostgreSQL 16 + pgvector, Redis 7, Bash, Python unittest/pytest.

**Approved Spec:** [2026-07-18-question-bank-native-macos-development-design.md](../specs/2026-07-18-question-bank-native-macos-development-design.md)

## Global Constraints

- Python 固定 `3.14.x`，Node 固定 `24.x`，npm 固定 `11.x`，两个 Node 项目的 Playwright 精确固定 `1.60.0`；CI 与可选集成镜像使用同一基线。
- 不删除或重建 `math-agent-postgres-data`、`math-agent-redis-data`、`math-agent-storage-data`，不执行 `down -v`；迁移期间原六服务栈是回退路径。
- `backend/.env`、`.env.runtime`、数据库 URL、Token、Fernet/JWT 密钥、容器完整环境和 storage 内容不得进入 Git、测试快照、命令输出或报告。
- 默认只绑定 `127.0.0.1`；原生应用由独立终端运行，环境脚本不得成为隐藏的一键应用进程管理器。
- 旧 `.venv/node_modules` 只按 Git 已忽略的生成产物处理；不得删除源码、配置、storage、数据库卷或用户未跟踪 `.codex/hooks*`。
- 仓库 LaunchAgent 不再作为应用恢复入口；Docker Desktop 登录启动负责 Engine，可选集成入口必须显式使用 `integration` 命名。

---

### Task 1: 固定工具链与依赖图

**Spec:** [Mac 原生开发环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 2、3.1、3.2、8 节。

**Outcome:** 先在一个共享前置步骤中审计并补齐本机 Python 3.14、Node 24/npm 11、Docker、libmagic 与 Playwright 浏览器缓存，再让仓库、CI 和可选镜像使用同一版本与可重复依赖图。

**Files:**
- Create: `.python-version`
- Create: `.nvmrc`
- Create: `backend/requirements.in`
- Create: `backend/requirements-dev.in`
- Create: `backend/requirements-dev.txt`
- Create: `scripts/tests/test_toolchain_contract.py`
- Modify: `backend/requirements.txt`
- Modify: `frontend/package.json`
- Modify: `frontend/package-lock.json`
- Modify: `scripts/zjw/package.json`
- Modify: `scripts/zjw/package-lock.json`
- Modify: `backend/Dockerfile`
- Modify: `frontend/Dockerfile`
- Modify: `compose.yml`
- Modify: `scripts/tests/test_compose_contract.py`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- `.python-version` 声明 `3.14`，`.nvmrc` 声明 `24`；两个 `package.json` 声明 `engines.node=24.x`、`engines.npm=11.x`。
- `requirements.in` 只列运行时直接依赖；`requirements-dev.in` 通过 `-r requirements.in` 增加 pytest、pytest-asyncio 与 Ruff。`pip-compile` 在 Python 3.14 下分别生成精确固定的 `requirements.txt` 与 `requirements-dev.txt`，生成头记录命令和工具版本。
- 前端 `@playwright/test` 与 ZJW `playwright` 均为精确 `1.60.0`；lockfile 顶层声明与解析版本一致。
- 可选集成镜像使用 Python 3.14 与 Node 24 多架构基础镜像；CI 使用 Python 3.14、Node 24、`npm ci` 和锁定的后端开发依赖。

**Acceptance behavior:**
- 任何 Python 3.11/Node 20 基线、`^1.60.0` 或未固定 Python 传递依赖都会使契约测试失败。
- Python 3.14 Apple Silicon 和 Linux 均能安装锁文件；Node 24 可执行前端 lint/Vitest/build，ZJW 本地 CLI 报告 1.60.0。
- 生成锁文件不写入 index URL、凭据或本机绝对路径。

**Implementation notes:**
- pip-tools 只用于显式更新锁文件，不加入运行时锁；日常 bootstrap 只消费锁文件。
- Dockerfile 仍只属于集成路径，但版本不能与原生/CI形成双重基线。
- 共享前置先一次运行 `python3.14 -V`、`node -v`、`npm -v`、`docker version`、`docker compose version`、`file --version` 和浏览器缓存检查，再统一补齐缺项。当前 Homebrew Mac 的 Node 24 补齐步骤为 `brew install node@24`，随后在当前 shell 执行 `export PATH="$(brew --prefix node@24)/bin:$PATH"`；已有 nvm/mise 时可用其等价共享安装。项目脚本不得后台执行这些宿主修改。

**Focused verification:**
- RED: `python3 -m unittest scripts.tests.test_toolchain_contract -v` — expected failure: version declarations, exact locks and Python 3.14/Node 24 image contracts are absent.
- GREEN: `python3 -m unittest scripts.tests.test_toolchain_contract -v` — expected: PASS.
- Host check: `test "$(python3.14 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" = 3.14 && test "$(node -p 'process.versions.node.split(".")[0]')" = 24 && test "$(npm --version | cut -d. -f1)" = 11 && docker info >/dev/null && docker compose version >/dev/null` — expected: PASS before project dependency installation.
- Batch check: `LOCK_CHECK_VENV="$(mktemp -d)/venv" && python3.14 -m venv "$LOCK_CHECK_VENV" && "$LOCK_CHECK_VENV/bin/python" -m pip install --dry-run -r backend/requirements-dev.txt && (cd frontend && npm ci && npm run lint && npm test && npm run build) && (cd scripts/zjw && npm ci && npm exec -- playwright --version)` — expected: PASS and Playwright `1.60.0` without modifying Homebrew Python.

**Commit:**

`git commit -m "环境：固定 Python 3.14 与 Node 24 基线"`

### Task 2: 提供原生配置、Bootstrap 与聚合 Doctor

**Spec:** [Mac 原生开发环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 3、6、8 节。

**Outcome:** 操作人员可先一次获得全部共享/项目依赖问题，通过独立 `init-env` 原子生成或补齐 `backend/.env`，再由 bootstrap 只生成 `backend/.venv` 和两个 `node_modules`；任一步失败都不破坏上一套有效配置或依赖。

**Files:**
- Create: `scripts/native_dev.py`
- Create: `scripts/native-env.sh`
- Create: `scripts/tests/test_native_dev.py`
- Modify: `scripts/runtime_env.py`
- Modify: `scripts/tests/test_runtime_env.py`
- Modify: `scripts/tests/test_service_scripts.py`
- Modify: `.gitignore`
- Modify: `backend/.env.example`
- Modify: `backend/app/config.py`
- Modify: `backend/app/api/dependencies.py`
- Modify: `backend/tests/test_api_auth.py`

**Interfaces:**
- `runtime_env.py` 新增 `initialize_native_env(target_path, runtime_source_path)`；只补缺失键，保留已有秘密，将 `POSTGRES_*` 生成的数据库 URL 和 Redis URL 规范化为 `127.0.0.1`。从 `.env.runtime` 保留 `MINERU_TOKEN`、`SILICONFLOW_API_KEY`、`MODEL_SECRET_ENCRYPTION_KEY` 原名，并在目标缺失时额外映射 `SILICONFLOW_API_KEY -> LLM_ANALYZER_API_KEY`，原子写入 `0600`。
- `native_dev.py init-env` 是唯一配置写入口，调用 `initialize_native_env(backend/.env, .env.runtime)`；它不安装依赖、不启动容器，且可重复执行。
- `Settings` 明确声明生成文件中的 `POSTGRES_USER/POSTGRES_PASSWORD/POSTGRES_DB/AUTH_BYPASS_FOR_TEST`；鉴权旁路先读取显式进程环境覆盖，未覆盖时使用 Settings 从 `backend/.env` 读取的严格字符串值，且仍只接受 `1`、在 production 永不启用。
- `native_dev.py doctor` 聚合 Python/Node/npm、Docker/Compose/Engine、libmagic、三套依赖平台与 lock 一致性、Playwright/Chromium、`backend/.env`、回环端口和 storage 状态；全部检查结束后统一返回成功/失败，输出不含值。
- `native_dev.py bootstrap` 只在共享前置与 `backend/.env` 状态通过后生成三套依赖。Python 实际 venv 创建在稳定的 `backend/.venvs/<requirements-dev-lock-sha256>`，smoke 成功后以原子 symlink 把 `backend/.venv` 切到该目录，避免重命名破坏 console-script shebang；两个 Node 项目在同文件系统 staging 目录完成 `npm ci`/smoke 后原子替换 `node_modules`。任何失败都保留旧目标，且 bootstrap 绝不创建或修改 `.env`。
- `native-env.sh` 本任务只公开 `doctor|init-env|bootstrap`，旧全栈 `dev-services.sh` 在 Task 3 拆分前保持原样作为回退入口；不存在尚未实现的 `export-storage` 或 `integration-*` 通配命令。

**Acceptance behavior:**
- Python/Node/Docker/libmagic/浏览器任意多项缺失时 doctor 一次列全；doctor 不创建、删除或修改依赖、配置、容器和卷。
- WSL/Linux `.venv` 或 SWC/Playwright 原生模块被识别为不兼容生成产物；bootstrap 只在新安装 smoke 成功后替换。
- 已有 `backend/.env` 值保持，容器 host `db`/`redis` 被安全转换为回环地址；输出和 Git 差异不含 fixture 秘密。
- 缺少 `backend/.env` 时 doctor 报告 `init-env` 动作但不代为写入；bootstrap 明确拒绝并保持所有依赖目录不变。
- 使用生成的完整 fixture `.env` 构造 Settings 不产生 extra-field 错误；从该文件启动的 FastAPI/Celery 能连接回环服务，开发旁路生效而 production 与 `0/false` 仍拒绝。

**Implementation notes:**
- shell 入口先检查能否找到 Python 3.14，再调用 Python helper；不要在项目脚本中执行 Homebrew、nvm 或全局 registry 修改。
- `AUTH_BYPASS_FOR_TEST=1` 作为本机非生产 V1 的显式开发配置写入示例/目标；production 安全测试继续证明旁路不可用。

**Focused verification:**
- RED: `python3 -m unittest scripts.tests.test_native_dev scripts.tests.test_runtime_env scripts.tests.test_service_scripts -v` — expected failure: native env/doctor/bootstrap contracts are absent.
- GREEN: `python3 -m unittest scripts.tests.test_native_dev scripts.tests.test_runtime_env scripts.tests.test_service_scripts -v && (cd backend && .venv/bin/python -m pytest tests/test_api_auth.py -q)` — expected: PASS with fake runners and no fixture secret output.
- Batch check: `./scripts/native-env.sh init-env && ./scripts/native-env.sh bootstrap && ./scripts/native-env.sh doctor && test "$(stat -f '%Lp' backend/.env)" = 600 && backend/.venv/bin/python -V && backend/.venv/bin/celery --version && frontend/node_modules/.bin/playwright --version && scripts/zjw/node_modules/.bin/playwright --version` — expected: relocatable entrypoints use Python 3.14.x and both Playwright CLIs report `1.60.0`.

**Commit:**

`git commit -m "环境：建立 Mac 原生 Bootstrap 与 Doctor"`

### Task 3: 拆分基础设施与可选集成 Compose

**Spec:** [Mac 原生开发环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 4、5、6 节。

**Outcome:** 默认 Compose 只启动 PostgreSQL/Redis 并原地复用现有卷；原六服务栈和 Watch 以明确的 integration 文件/入口保留，仓库 LaunchAgent 不再进入默认路径。

**Files:**
- Create: `compose.integration.yml` (from current six-service `compose.yml`)
- Create: `compose.integration.dev.yml` (from current `compose.dev.yml`)
- Create: `scripts/integration-services.sh` (from current full-stack lifecycle)
- Modify: `compose.yml`
- Delete: `compose.dev.yml`
- Delete: `scripts/install-macos-launch-agent.sh`
- Modify: `scripts/dev-services.sh`
- Modify: `scripts/native-env.sh`
- Modify: `scripts/tests/test_compose_contract.py`
- Modify: `scripts/tests/test_service_scripts.py`

**Interfaces:**
- 默认 `compose.yml` 服务集合精确为 `db,redis`，读取 `backend/.env` 的 PostgreSQL 凭据，绑定 `127.0.0.1:5432/6379`，使用现有命名卷、健康检查和 `restart: unless-stopped`。
- `compose.integration.yml` 保留 migrate/backend/celery/frontend、storage 卷、健康依赖与非 root 镜像；`compose.integration.dev.yml` 只为该栈提供 Watch。
- `integration-services.sh` 只接受 `doctor|start|dev|stop|status|logs`，使用 `.env.runtime`；默认脚本不调用它、不删除卷。
- `dev-services.sh` 只接受 `doctor|init-env|bootstrap|start|stop|status|logs`；前三项转给 `native-env.sh`，其余只管理默认 db/redis，不启动应用进程。
- Docker Desktop 登录启动由 Docker Desktop 自身负责；不安装访问仓库路径的 LaunchAgent。

**Acceptance behavior:**
- 默认 Compose 展开不含应用服务、应用端口、Dockerfile build、storage volume 或 Compose Watch；integration 展开仍保持六服务与三个卷。
- 默认 stop 不带 `-v`，不停止/删除来源不明的集成应用容器；integration stop 也保留卷。
- 所有发布端口为回环地址；服务重启前后两个数据卷的创建时间不变。

**Implementation notes:**
- 迁移文件时保持 Compose project name 与卷名，避免创建平行数据库。
- 旧 LaunchAgent 已实际因 Documents TCC 返回 126；删除默认安装器不影响当前容器或卷。

**Focused verification:**
- RED: `python3 -m unittest scripts.tests.test_compose_contract scripts.tests.test_service_scripts -v` — expected failure: default topology still contains six services and LaunchAgent/full-stack commands.
- GREEN: `python3 -m unittest scripts.tests.test_compose_contract scripts.tests.test_service_scripts -v` — expected: PASS for infra and integration contracts.
- Batch check: `docker compose --env-file backend/.env -f compose.yml config --quiet && docker compose --env-file .env.runtime -f compose.integration.yml -f compose.integration.dev.yml config --quiet` — expected: both configurations valid without exposing secrets.

**Commit:**

`git commit -m "环境：拆分原生基础设施与集成 Compose"`

### Task 4: 无损迁回配置与 Storage

**Spec:** [Mac 原生开发环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 3.3、4.1、6、8 节。

**Outcome:** 当前 `.env.runtime` 与 storage 命名卷可安全迁回 `backend/.env` 和 `backend/storage`；源配置/卷保留，重复执行幂等，冲突停止。

**Files:**
- Modify: `scripts/runtime_storage.py`
- Modify: `scripts/native_dev.py`
- Modify: `scripts/dev-services.sh`
- Modify: `scripts/tests/test_runtime_storage.py`
- Modify: `scripts/tests/test_native_dev.py`
- Modify: `scripts/tests/test_service_scripts.py`

**Interfaces:**
- `runtime_storage.py export_storage(source, target)` 忽略旧方向 marker 本身但校验业务文件摘要；目标为空时复制并写原生导出 marker，目标已有相同摘要时返回 `already_exported`，不同则抛出 `storage_target_conflict`。
- `dev-services.sh export-storage` 以只读方式挂载 `math-agent-storage-data` 为源，以当前用户可写的 `backend/storage` 为目标；不 chown 到容器 UID、不删除源卷。
- Task 4 才把 `export-storage` 加入 `dev-services.sh` 的白名单；`integration-services.sh` 始终是独立入口，不使用 `integration-*` 通配分派。
- doctor 报告 `no_data|export_required|ready|conflict`；`start` 在配置或 storage 冲突时停止，不隐式覆盖。

**Acceptance behavior:**
- 文件数与总字节数在导出前后相同；符号链接、保留 marker、源变化、目标冲突和校验失败均停止且不删源/目标业务文件。
- 当前三个卷创建时间、PostgreSQL Alembic `0019` 和数据库内容在导出/重复导出后保持。
- `.env.runtime` 原样保留；`backend/.env` 权限为 `0600` 且数据库凭据能连接现有卷。

**Implementation notes:**
- 真实导出前记录卷 inspect 与摘要；测试只用 fixture 卷/目录，不能读取或打印真实内容。

**Focused verification:**
- RED: `python3 -m unittest scripts.tests.test_runtime_storage scripts.tests.test_native_dev scripts.tests.test_service_scripts -v` — expected failure: volume-to-host export and ready/conflict states are absent.
- GREEN: `python3 -m unittest scripts.tests.test_runtime_storage scripts.tests.test_native_dev scripts.tests.test_service_scripts -v` — expected: PASS.
- Batch check: `./scripts/dev-services.sh export-storage && ./scripts/dev-services.sh doctor && test "$(stat -f '%Lp' backend/.env)" = 600 && docker volume inspect math-agent-postgres-data math-agent-redis-data math-agent-storage-data` — expected: ready, `0600`, all source volumes retained.

**Commit:**

`git commit -m "环境：无损迁回本机配置与 Storage"`

### Task 5: 修复 macOS 文件描述符与进程组兼容

**Spec:** [Mac 原生开发环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 7、8 节。

**Outcome:** 上传检查、MinerU 提交、标准 PDF 验证与 ZJW 渲染在 Darwin/Linux 都使用同一安全 fd 适配；超时/取消能清理完整 Node/Chromium 进程组。

**Files:**
- Create: `backend/app/utils/file_descriptors.py`
- Create: `backend/tests/test_file_descriptors.py`
- Modify: `backend/app/services/imports/files.py`
- Modify: `backend/app/services/imports/stages/mineru.py`
- Modify: `backend/app/services/imports/stages/prepare_pdf.py`
- Modify: `backend/app/services/zjw/paper_renderer.py`
- Modify: `backend/tests/test_import_file_api.py`
- Modify: `backend/tests/test_import_mineru_stage.py`
- Modify: `backend/tests/test_prepare_pdf_stage.py`
- Modify: `backend/tests/test_zjw_paper_renderer.py`

**Interfaces:**
- `file_descriptors.py` 导出 `fd_path(file_fd) -> Path`、`validate_regular_fd(file_fd)` 与受控读取 helper；Linux 使用 `/proc/self/fd`，Darwin 使用 `/dev/fd`，两者在调用前后以 `fstat` 验证同一常规文件/inode/size。
- 所有现有 `/proc/self/fd` 拼接由该模块替代；不退回用户可替换的原始路径。
- `_process_group_exists` 把 `errno.EPERM` 解释为存在、`errno.ESRCH` 解释为不存在，其他错误继续抛出；终止顺序仍为 SIGTERM、有界等待、SIGKILL。

**Acceptance behavior:**
- Darwin/Linux 均覆盖合法、关闭、非普通、空、调用中替换的 fd；现有 MIME/magic/PDF 完整性与 TOCTOU 防护不弱化。
- 超时、取消、父进程先退出和 EPERM 探测后无遗留子进程；稳定业务错误码不改变。
- 文件正文、绝对 storage 路径和外站响应不进入错误或测试输出。

**Implementation notes:**
- 此批次触发文件上传安全检查；不得改变大小上限、路径净化或 SSRF 行为。

**Focused verification:**
- RED: `cd backend && python -m pytest tests/test_file_descriptors.py tests/test_zjw_paper_renderer.py -q` — expected failure: centralized Darwin fd adapter and EPERM semantics are absent.
- GREEN: `cd backend && python -m pytest tests/test_file_descriptors.py tests/test_import_file_api.py tests/test_import_mineru_stage.py tests/test_prepare_pdf_stage.py tests/test_zjw_paper_renderer.py -q` — expected: PASS on Mac.
- Batch check: `cd backend && ruff check app/utils/file_descriptors.py app/services/imports/files.py app/services/imports/stages/mineru.py app/services/imports/stages/prepare_pdf.py app/services/zjw/paper_renderer.py` — expected: PASS.

**Commit:**

`git commit -m "后端：兼容 Mac 文件描述符与进程组"`

### Task 6: 切换原生进程并独立验收环境

**Spec:** [Mac 原生开发环境设计](../specs/2026-07-18-question-bank-native-macos-development-design.md)，第 4、4.1、5、8 节。

**Outcome:** Mac 使用基础设施 Compose 与四类原生进程完成健康、停止/恢复、数据保留和回退验收；README/指南不再把全应用容器或仓库 LaunchAgent 写成主路径。

**Files:**
- Modify: `AGENTS.md`
- Modify: `README.md`
- Modify: `docs/guides/macOS部署指南.md`
- Modify: `docs/guides/Mac-Docker-Compose运行指南.md`
- Modify: `docs/guides/前后端联调测试指南.md`
- Modify: `docs/reports/集成测试记录.md`
- Modify: `docs/superpowers/runs/2026-07-17-question-bank-v1-macos-goal.md`

**Interfaces:**
- 文档固定四个显式原生命令：`python -m alembic upgrade head`、Uvicorn `127.0.0.1:8000`、Celery worker + beat（macOS `--pool=solo`）、Next.js `127.0.0.1:3000`；ZJW 使用项目本地 Playwright。
- 默认生命周期只通过 `dev-services.sh` 管理 db/redis 和依赖环境；应用日志留在各自终端。可选 integration 入口单独说明。
- 验收报告记录脱敏版本、doctor、服务 PID/端口、Celery ping、Alembic、卷创建时间、storage 摘要与回退演练，不记录环境值或完整日志。

**Acceptance behavior:**
- 在停止旧 backend/celery/frontend 容器前，配置、storage、依赖和静态测试均已通过；切换后 API、Celery、前端和 Playwright Chromium smoke 成功。
- 默认回环端口只有 db 5432、Redis 6379、原生 API 8000、原生前端 3000；重启 Docker Desktop/基础设施后数据库与 Redis 数据保持。
- 原生验收失败时可停止原生进程并通过 integration 入口恢复旧六服务栈，数据库和三个卷不重建。

**Implementation notes:**
- 本任务不调用真实模型或组卷网；它只证明本机环境与现有应用可运行。

**Focused verification:**
- GREEN: `python3 -m unittest discover -s scripts/tests -p 'test_*.py' -v && (cd backend && .venv/bin/ruff check app && .venv/bin/python -m pytest tests -q) && (cd frontend && npm run lint && npm test && npm run build)` — expected: PASS.
- Infrastructure setup: first execute `./scripts/dev-services.sh start && ./scripts/dev-services.sh doctor`, then run `cd backend && .venv/bin/python -m alembic upgrade head`.
- Native process setup: keep `cd backend && .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`, `cd backend && .venv/bin/celery -A app.tasks.celery_app worker --beat --pool=solo`, and `cd frontend && npm run dev -- --hostname 127.0.0.1 --port 3000` visible in three independent terminals.
- GREEN: after the three native processes are running, execute `curl --fail http://127.0.0.1:8000/api/v1/health && curl --fail --head http://127.0.0.1:3000/ && (cd backend && .venv/bin/celery -A app.tasks.celery_app inspect ping --timeout 5)` — expected: infrastructure and native processes healthy.
- Batch check: after stopping the three native terminals with Ctrl-C, execute `VOLUMES_BEFORE="$(docker volume inspect math-agent-postgres-data math-agent-redis-data math-agent-storage-data --format '{{.Name}} {{.CreatedAt}}')" && HEAD_BEFORE="$(cd backend && .venv/bin/alembic current)" && ./scripts/dev-services.sh stop && ./scripts/integration-services.sh start && curl --fail http://127.0.0.1:8000/api/v1/health && curl --fail --head http://127.0.0.1:3000/ && ./scripts/integration-services.sh stop && ./scripts/dev-services.sh start && test "$VOLUMES_BEFORE" = "$(docker volume inspect math-agent-postgres-data math-agent-redis-data math-agent-storage-data --format '{{.Name}} {{.CreatedAt}}')" && test "$HEAD_BEFORE" = "$(cd backend && .venv/bin/alembic current)"` — expected: unchanged volume identities/Alembic head and reversible integration fallback without `down -v`.

**Commit:**

`git commit -m "测试：验收 Mac 原生开发环境"`
