# 共享题库 Mac Docker Desktop 环境基线 Implementation Plan

> **For agentic workers:** Follow the approved spec and repository instructions. Use superpowers:subagent-driven-development for an approved large Goal, or superpowers:executing-plans for inline execution.

**Goal:** 在当前 Apple Silicon Mac 上建立可安全初始化、可停止、可恢复且可独立验收的 Docker Desktop 运行环境基线。

**Architecture:** 环境层只拥有运行密钥、镜像、Compose、开发覆盖、服务生命周期和 LaunchAgent。基础 Compose 启动数据库、Redis、迁移、现有 FastAPI、Celery 与 Next.js；同源 API rewrite、Embedding bootstrap 和真实组卷网行为由后续应用计划接入。

**Tech Stack:** macOS, Docker Desktop, Docker Compose v5, Docker multi-stage build, PostgreSQL 16 with pgvector, Redis 7, Bash, launchd, Python unittest.

**Approved Spec:** [2026-07-17-question-bank-macos-environment-design.md](../specs/2026-07-17-question-bank-macos-environment-design.md)

## Global Constraints

- 仅支持已验证的 Apple Silicon Mac Docker Desktop 环境；脚本只检查 Docker 可用性，不安装、重置或修改 Docker Desktop。
- 本计划拥有 .env.runtime、Dockerfile、Compose、开发覆盖、scripts/dev-services.sh、LaunchAgent 和运行文档；不得修改 backend/app/**、frontend/src/**、数据库迁移、API/schema、Embedding 逻辑或组卷网行为。
- .env.runtime、backend/.env、数据库 URL、Token、Fernet 主密钥、容器日志和报告均不得进入 Git、测试断言或终端输出。
- 默认端口必须绑定 127.0.0.1；只有 frontend:3000 可由 MATH_AGENT_FRONTEND_BIND_ADDRESS 显式改为 0.0.0.0，并且命令与指南必须提示管理员旁路风险。
- stop、LaunchAgent 和任何脚本不得使用 down -v，不删除命名卷、backend/storage 或已有迁移记录。
- 不修改、不暂存或删除 .codex/hooks.json 与 .codex/hooks/block-dangerous.ps1。

---

### Task 1: 安全初始化运行配置

**Spec:** [Mac 环境基线设计](../specs/2026-07-17-question-bank-macos-environment-design.md)，第 2、3.1、5 节。

**Outcome:** 操作人员可从 backend/.env 创建或补齐权限为 0600 的根目录 .env.runtime；已有值保持不变，命令输出只列出键名和结果状态。

**Files:**
- Create: .env.runtime.example
- Create: scripts/runtime_env.py
- Create: scripts/tests/test_runtime_env.py
- Modify: .gitignore

**Interfaces:**
- scripts/runtime_env.py 定义不可变 RuntimeEnvResult，包含 runtime_path、created 和 initialized_keys；initialize_runtime_env(runtime_path: Path, source_path: Path) 返回该结果。
- CLI 契约为 python scripts/runtime_env.py init --runtime .env.runtime --source backend/.env；缺少源文件、无法写入或生成失败时返回非零状态且不显示秘密值。
- 仅从 backend/.env 复制 MINERU_TOKEN 与 LLM_ANALYZER_API_KEY，后者写为 SILICONFLOW_API_KEY；仅在缺失时生成 PostgreSQL 密码和 MODEL_SECRET_ENCRYPTION_KEY，并生成容器可用的数据库与 Redis 连接配置。
- .env.runtime.example 只保留键名和安全占位值；.gitignore 忽略 .env.runtime 及其本机变体，但显式保留示例文件。

**Acceptance behavior:**
- 写入先落到同目录临时文件，再原子替换目标；新建和替换后的权限均为 0600，macOS 验证固定使用 stat -f '%Lp'。
- 解析 backend/.env 时支持注释、空行、可选 export 和引号值；已存在的有效运行值永不覆盖。
- 测试 fixture 使用假值，断言 CLI stdout、stderr、异常和 Git 差异均不含假值。

**Implementation notes:**
- 运行配置是 Compose 的唯一秘密输入；Docker build context 不读取它，脚本也不得将其内容回显给调用方。
- 生成的 PostgreSQL 密码必须在构造连接 URL 前正确编码，避免特殊字符破坏容器内 SQLAlchemy 连接串。

**Focused verification:**
- RED: python -m unittest discover -s scripts/tests -p 'test_runtime_env.py' -v — expected failure: runtime initializer is absent.
- GREEN: python -m unittest discover -s scripts/tests -p 'test_runtime_env.py' -v — expected: PASS with no fixture secret in output.
- Batch check: python scripts/runtime_env.py init --runtime .env.runtime --source backend/.env; stat -f '%Lp' .env.runtime; git check-ignore .env.runtime — expected: 0600 and ignored.

**Commit:**

git commit -m "运行：安全初始化 Mac Compose 配置"

### Task 2: 构建稳定 Docker Compose 栈

**Spec:** [Mac 环境基线设计](../specs/2026-07-17-question-bank-macos-environment-design.md)，第 3.2、3.3、5 节。

**Outcome:** 基础 Compose 可在 Mac Docker Desktop 中构建 ARM64 后端和前端镜像，并以受限端口、健康检查、依赖顺序和持久化卷启动现有应用。

**Files:**
- Create: .dockerignore
- Create: backend/Dockerfile
- Create: frontend/Dockerfile
- Create: compose.yml
- Create: scripts/tests/test_compose_contract.py
- Modify: frontend/next.config.ts

**Interfaces:**
- compose.yml 固定服务名为 db、redis、migrate、backend、celery、frontend；db 和 redis 使用项目命名卷，backend 与 celery 共享受忽略的 backend/storage 持久化目录。
- migrate 等待 db 健康后运行 alembic upgrade head 并退出；backend、celery 和 frontend 只在迁移成功、必要依赖健康后启动。configure-model 不属于此基础栈。
- db、redis、backend 和 frontend 默认发布到 127.0.0.1 的 5432、6379、8000、3000；frontend 端口的绑定地址从 MATH_AGENT_FRONTEND_BIND_ADDRESS 读取，缺省为 127.0.0.1。
- backend 和 celery 使用容器内 db、redis 地址；frontend 接收 BACKEND_INTERNAL_URL=http://backend:8000。frontend/next.config.ts 在本任务只启用 Next.js standalone 输出，不添加同源 rewrite。

**Acceptance behavior:**
- 长期服务均有健康检查和 restart: unless-stopped；migrate 是一次性服务且不使用 restart policy。
- 后端镜像包含 Python、Node、Playwright Chromium、中文字体和 libmagic 所需运行依赖；前端镜像从 standalone 产物运行且不携带开发依赖。
- .dockerignore 排除 Git、工作树、秘密、backend/storage、Node/Python 依赖缓存、测试产物和前端构建产物，构建上下文不包含本机数据。
- 默认环境不改变现有 AUTH_BYPASS_FOR_TEST 行为；现有 backend/tests/test_api_auth.py 继续证明 production 环境拒绝旁路。

**Implementation notes:**
- Compose 契约测试通过 docker compose config --format json 读取展开配置，不以 YAML 文本匹配代替服务、端口、卷、依赖和健康检查断言。
- Celery 服务须同时运行现有 worker 与 beat 调度，使当前 discovery/storage 的周期性任务在稳定模式仍可执行；不得额外引入未在设计中定义的服务。

**Focused verification:**
- RED: python -m unittest discover -s scripts/tests -p 'test_compose_contract.py' -v — expected failure: Compose and Dockerfile contracts are absent.
- GREEN: python -m unittest discover -s scripts/tests -p 'test_compose_contract.py' -v; cd backend && python -m pytest tests/test_api_auth.py -q — expected: PASS.
- Batch check: docker compose --env-file .env.runtime -f compose.yml config --quiet; docker compose --env-file .env.runtime -f compose.yml build backend frontend — expected: config parses and ARM64 images build.

**Commit:**

git commit -m "运行：建立 Mac 稳定 Compose 栈"

### Task 3: 提供生命周期命令、开发覆盖与 LaunchAgent

**Spec:** [Mac 环境基线设计](../specs/2026-07-17-question-bank-macos-environment-design.md)，第 4、5 节。

**Outcome:** Mac 操作人员可通过一个服务入口启动稳定或开发模式、保留数据地停止服务，并让用户级 LaunchAgent 在 Docker Desktop 就绪后恢复稳定栈。

**Files:**
- Create: compose.dev.yml
- Create: scripts/dev-services.sh
- Create: scripts/install-macos-launch-agent.sh
- Create: scripts/tests/test_service_scripts.py
- Create: docs/guides/Mac-Docker-Compose运行指南.md
- Modify: AGENTS.md
- Modify: README.md
- Modify: docs/guides/macOS部署指南.md
- Modify: docs/guides/前后端联调测试指南.md
- Modify: scripts/tests/test_compose_contract.py

**Interfaces:**
- scripts/dev-services.sh 只公开 start、dev、stop、status、logs。start 和 dev 先运行运行配置初始化并有界等待 docker info，随后分别启动稳定 Compose 或叠加 compose.dev.yml；status 和 logs 不修改状态。
- stop 使用不带卷删除的 Compose 停止路径并移除孤儿容器；dev 覆盖只挂载应用源码并切换 FastAPI reload、Next.js dev 和 Celery 源码变更重启，不能改变 db/redis 卷、端口边界或稳定依赖关系。
- scripts/install-macos-launch-agent.sh 公开 install、status、restart、uninstall 和 --print-plist；目标单元固定为 com.math-agent.compose.plist，写入 ~/Library/LaunchAgents，日志写入 ~/Library/Logs/math-agent。
- LaunchAgent 的 ProgramArguments 调用仓库绝对路径下的 dev-services.sh start，RunAtLoad 触发启动，KeepAlive.SuccessfulExit=false 与有限 ThrottleInterval 只重试 Docker 未就绪失败；安装器使用 launchctl bootstrap gui/<uid>、print、kickstart 和 bootout。

**Acceptance behavior:**
- LaunchAgent 可以通过 open -gja Docker 请求 Docker Desktop 启动，但绝不绕过其 GUI 许可或特权授权；Docker 在上限时间内未就绪时脚本非零退出且不删除卷。
- 默认前端、后端、Redis 和 PostgreSQL 均只接受本机访问。启用 MATH_AGENT_FRONTEND_BIND_ADDRESS=0.0.0.0 时，命令输出与指南明确提示局域网访问者拥有当前开发环境管理员权限，后端端口仍不开放。
- README、Mac 部署指南、联调指南与 AGENTS.md 改为引用新的 Compose 入口，不再指示使用 WSL、systemd 或多终端手工常驻服务作为 Mac 主路径。

**Implementation notes:**
- LaunchAgent 环境必须显式提供 Docker Desktop 可解析的 PATH，脚本不能依赖交互式 shell 初始化文件。
- 单元测试覆盖命令白名单、Docker 未就绪有界失败、禁止 down -v、稳定/开发 Compose 选择以及 --print-plist；真实 launchctl 安装仅在本机手工验收执行。

**Focused verification:**
- RED: python -m unittest discover -s scripts/tests -p 'test_service_scripts.py' -v — expected failure: lifecycle and LaunchAgent scripts are absent.
- GREEN: python -m unittest discover -s scripts/tests -p 'test_service_scripts.py' -v; bash -n scripts/dev-services.sh; bash -n scripts/install-macos-launch-agent.sh — expected: PASS.
- Batch check: docker compose --env-file .env.runtime -f compose.yml -f compose.dev.yml config --quiet; ./scripts/install-macos-launch-agent.sh --print-plist | plutil -lint -; ./scripts/dev-services.sh start; ./scripts/dev-services.sh status — expected: valid override, plist and stable stack.

**Commit:**

git commit -m "运行：补齐 Mac Compose 生命周期与 LaunchAgent"

### Task 4: 记录独立环境验收证据

**Spec:** [Mac 环境基线设计](../specs/2026-07-17-question-bank-macos-environment-design.md)，第 5 节。

**Outcome:** 环境层在不调用真实模型或外站导入的前提下，拥有可复核的 Mac 本机启动、停止、恢复、数据保留和网络边界证据。

**Files:**
- Modify: docs/reports/集成测试记录.md

**Interfaces:**
- 新增带日期的 Mac 环境基线记录，固定包含 Docker 与 Compose 版本、镜像构建摘要、健康端点结果、卷保留验证、LaunchAgent 状态、端口绑定和未覆盖项。
- 报告只记录脱敏命令结果、服务名、状态码和卷保留结论；不记录 .env.runtime 内容、Token、连接串、完整日志或第三方响应正文。

**Acceptance behavior:**
- 稳定栈启动后 db、redis、migrate、backend、celery、frontend 的状态符合 Compose 契约；停止和重启后迁移记录与命名卷保持。
- 开发覆盖可启动并恢复到稳定模式；LaunchAgent 在 Docker Desktop 可用后能恢复稳定栈，Docker 未就绪时留下有界失败证据。
- 默认端口绑定只在 127.0.0.1；局域网前端绑定仅在显式开启时验证，且报告记录风险提示已显示。

**Implementation notes:**
- 本批次不验证同源 API rewrite、Embedding、组卷网、GitHub 认证或普通 push；这些属于后续应用验收，避免环境成功被外部服务波动误判为失败。

**Focused verification:**
- GREEN: docker version; docker compose version; ./scripts/dev-services.sh start; ./scripts/dev-services.sh status; curl --fail http://127.0.0.1:8000/api/v1/health; curl --fail --head http://127.0.0.1:3000/ — expected: all commands succeed.
- Batch check: ./scripts/dev-services.sh stop; ./scripts/dev-services.sh start; docker compose --env-file .env.runtime -f compose.yml ps; stat -f '%Lp' .env.runtime; launchctl print gui/$(id -u)/com.math-agent.compose — expected: data retained, mode 0600 and LaunchAgent visible after installation.

**Commit:**

git commit -m "测试：记录 Mac 环境基线验收"
