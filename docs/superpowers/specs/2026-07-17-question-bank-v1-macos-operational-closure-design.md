# 共享题库 V1 Mac 本机运行闭环设计

> **状态：已批准（2026-07-17）。**
> **替代：** `2026-07-14-question-bank-v1-operational-closure-design.md` 中所有 WSL、systemd 和 Windows GitHub CLI 运行假设。

## 1. 目标与交付成熟度

本设计将共享题库 V1 的运行目标从 `meng-wsl` 改为当前 Apple Silicon Mac。交付成熟度仍为 **V1 可用**：优先让本机能够稳定启动、完成一次受限真实导入并留下可复核证据；不把高可用、跨机器部署、长期监控或大规模容量治理重新提升为当前阻塞项。

本期必须完成：

1. 使用 Docker Desktop 在 Mac 本机持久运行 PostgreSQL、Redis、FastAPI、Celery 和 Next.js。
2. 使用 macOS `launchd` 在用户登录和 Docker Desktop 就绪后恢复稳定 Compose 栈。
3. 继续使用非生产固定管理员身份、受保护的运行密钥和数据库优先的临时硅基流动 Embedding 配置。
4. 从真实组卷网列表页完成一次两页、最多三张新试卷的低频受限导入验收。
5. 使用 Mac 本机 GitHub HTTPS 凭据链完成普通 Git 同步，不依赖 WSL、`gh.exe` 或 Windows Keyring。

答案解析生成、难度评估、知识点补全、RAG、其他来源适配、旧环境数据迁移、跨机器部署、生产监控和长期密钥轮换仍不属于本期范围。

## 2. 已核对的 Mac 环境

- 系统为 macOS 26.5.2，架构为 `arm64`。
- Docker Desktop 4.82.0 已安装并启动；Docker Client/Server 为 29.6.1，Compose 为 v5.3.0，已成功运行 ARM64 `hello-world` 容器。
- Docker Engine 可用 10 CPU 和约 7.75 GiB 内存，使用 `aarch64` Linux VM。
- `launchctl` 可用；本机没有 `systemd`、`loginctl`、`hostname -I` 或 WSL 用户服务。
- Mac 当前没有 `gh`，Git `origin` 保持 HTTPS；macOS Keychain 或显式 GitHub CLI 登录是后续普通 push 的前提。
- 当前仓库尚无 Compose 文件、Dockerfile、`.env.runtime`、运行服务脚本或 Mac LaunchAgent 安装器。

Docker Desktop 的首次安装、许可接受和特权组件授权已由本机 GUI 完成；后续实现只检查 `docker version` 与 `docker compose version`，不在项目脚本中重新安装 Docker Desktop。

## 3. Mac 运行架构

### 3.1 基础 Compose 栈

基础 `compose.yml` 使用 Apple Silicon 可用的多架构镜像和项目构建镜像，服务为：

| 服务 | 责任 | Mac 端口与持久化 |
| --- | --- | --- |
| `db` | PostgreSQL 16 + pgvector | 默认仅 `127.0.0.1:5432`，命名卷 `pgdata` |
| `redis` | Celery broker/result backend | 默认仅 `127.0.0.1:6379`，命名卷 `redisdata` |
| `migrate` | 一次性 `alembic upgrade head` | 等待 `db` 健康后退出 |
| `configure-model` | 一次性临时 Embedding 初始化 | 等待迁移成功后退出 |
| `backend` | FastAPI | 默认仅 `127.0.0.1:8000`，挂载 `backend/storage` |
| `celery` | 导入与模型任务 | 不暴露端口，挂载 `backend/storage` |
| `frontend` | Next.js standalone | 默认 `127.0.0.1:3000` |

数据库、Redis、后端、Celery 和前端都有健康检查。后端与 Celery 等待迁移、Redis 和模型初始化；`restart: unless-stopped` 负责 Docker Desktop 重启后的容器恢复。后端镜像必须在 ARM64 上构建并包含 Node、Playwright Chromium、中文字体和 `libmagic` 运行依赖。

### 3.2 地址与局域网边界

浏览器默认访问 `http://127.0.0.1:3000`，前端默认 API 基址为 `/api/v1`，由 Next.js 服务端转发到 Compose 内网 `backend:8000`。后端 `8000` 只供本机健康检查和调试，不作为浏览器正常入口。

开发环境的固定管理员旁路意味着默认端口必须绑定回环地址。需要从同一可信局域网访问时，操作人员可显式设置仅用于 `frontend` 的 `MATH_AGENT_FRONTEND_BIND_ADDRESS=0.0.0.0`，再通过 Mac 当前有效网络接口 IP 访问 `:3000`。该选项必须在启动输出和运行指南中标记为“局域网内任意访问者拥有管理员权限”；不开放后端端口，也不把该设置作为默认值。

### 3.3 稳定模式、开发覆盖与 LaunchAgent

`scripts/dev-services.sh` 是唯一服务入口：

- `start`：确保运行配置存在，等待 Docker Desktop 可用，然后以基础 Compose 启动稳定模式。
- `dev`：叠加 `compose.dev.yml`，只改变后端热加载、前端 `next dev` 和 Celery 源码变更重启。
- `stop`：停止项目容器和孤儿容器，但绝不使用 `down -v`。
- `status`、`logs` 与 `configure-model`：只读取状态、跟随服务日志或显式执行模型配置。

`scripts/install-macos-launch-agent.sh` 在 `~/Library/LaunchAgents/com.math-agent.compose.plist` 写入用户级 LaunchAgent。LaunchAgent 在用户登录时以 `RunAtLoad` 执行稳定启动；若 Docker Desktop 尚未就绪，脚本最多等待固定时长后以非零退出，`KeepAlive.SuccessfulExit=false` 与 `ThrottleInterval` 允许 launchd 有界重试。成功执行 `docker compose up -d` 后进程退出，由 Compose restart policy 维持容器。

安装器使用 `launchctl bootstrap gui/<uid>`、`kickstart`、`print` 与 `bootout` 管理单元；日志写入用户 Library Logs，禁止写入仓库或运行密钥。它可以在启动前通过 `open -gja Docker` 请求 Docker Desktop 启动，但不得绕过 Docker Desktop 的用户许可或特权授权界面。

## 4. 本地身份、密钥与模型

个人开发环境继续使用现有 `AUTH_BYPASS_FOR_TEST=1` 旁路，且只在 `ENV != production` 时生效。`backend/tests/test_api_auth.py` 继续证明 production 环境无法启用旁路。

`.env.runtime` 位于仓库根目录，模式为 `0600`，由 `scripts/runtime_env.py` 从现有 `backend/.env` 补齐或生成：

- `MINERU_TOKEN` 从同名源字段复制；
- `SILICONFLOW_API_KEY` 从 `LLM_ANALYZER_API_KEY` 复制；
- PostgreSQL 密码和 Fernet 主密钥只在缺失时生成；
- 已存在的运行值永不自动覆盖；
- 脚本、日志、异常、审计、报告和 Git 都不得输出秘密值。

macOS 权限验证使用 `stat -f '%Lp' .env.runtime`，不使用 GNU `stat -c`。模型初始化继续复用现有 provider、revision、binding、连接测试和审计服务：已有 active `question_embedding` binding 时保持不变；空库且非生产环境时才创建 `Qwen/Qwen3-Embedding-8B` 的 1024 维临时 binding。密钥替换必须是显式 CLI 操作，且只作用于命名临时服务商。

## 5. 受限真实组卷网导入

真实验收来源、业务限额和暂停规则保持不变：

- 从 `https://zujuan.xkw.com/gzsx/shijuan/jdcs/a310000y2026` 开始；
- 每个验收 batch 最多扫描 2 页、最多接收 3 张新试卷；
- 列表与详情请求在 10--20 秒之间随机等待；
- 403、429、登录/验证码限制页、超时、重复页面或下一页循环立即暂停 batch，不进行自动重试。

页数、新试卷预算和访问间隔必须写入 `ImportBatch.input_payload` 与审计证据。worker 只在数据库提交后派发新导入 job，并把不可变来源访问策略写入每个 job。标准 PDF 阶段只有首次抓取来源 HTML 时等待；复用已保存 HTML 不等待、不访问外站。错误、审计和验收报告不得保存 Cookie、Authorization、敏感 URL 查询或原始响应正文。

## 6. Mac GitHub 同步

项目 `origin` 继续使用 HTTPS。普通 `fetch` 或 `push` 前，操作人员必须在 Mac 终端完成以下任一受支持认证路径：

1. 安装 GitHub CLI 并执行交互式 `gh auth login --git-protocol https`，让 Git 使用 macOS Keychain；或
2. 在 Keychain 中已有可用的 HTTPS Git 凭据时直接验证 `git ls-remote origin refs/heads/main`。

项目脚本不保存 token、不调用 WSL 的 `gh.exe`，也不把凭据写入 `.env.runtime`。发布前必须 fetch、确认 `origin/main` 是本地 `main` 的祖先、检查敏感文件和质量门禁，再普通 push；分叉、认证失败或扫描失败时停止，禁止 force push。

## 7. 测试、验收与完成定义

自动化验证包含：

- Docker Compose 配置解析、ARM64 镜像构建、依赖顺序和健康检查；
- 稳定模式、开发覆盖、容器重启与命名卷保持；
- LaunchAgent plist 语法、安装器命令和 Docker 未就绪时的有界重试；
- 非生产管理员旁路、生产拒绝旁路、运行密钥权限和无秘密输出；
- 临时 Embedding 的数据库优先、1024 维验证和显式密钥替换；
- 组卷网批次限制、等待注入、两页/三张停止、限流暂停与安全错误映射；
- 后端 Ruff/pytest/Alembic、前端 lint/Vitest/build/共享题库 Playwright E2E。

手工验收包含：

1. `docker version`、`docker compose version` 和稳定 Compose 栈均健康。
2. Mac 本机前端、同源 API、容器重启与数据保持正常；显式局域网绑定仅在需要时测试。
3. LaunchAgent 在 Docker Desktop 可用后恢复稳定栈，不删除卷。
4. 真实硅基流动返回 1024 维向量；受限组卷网 batch 成功形成至少一张正式题，或以真实外部限制安全暂停。
5. `docs/reports/集成测试记录.md` 记录脱敏证据、未覆盖项和外部失败事实。
6. Mac GitHub 认证、全量质量门禁和普通 push 均有最新成功证据。

本设计完成后，旧 WSL 实施计划不再作为执行入口；须基于本设计重新生成 macOS 的逻辑批次实施计划。生产登录、公开网络暴露、跨机器部署、长期监控和高级密钥轮换继续记入后续加固，不阻塞 V1 本机闭环。
