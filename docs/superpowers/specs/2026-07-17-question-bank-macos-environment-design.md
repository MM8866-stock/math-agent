# 共享题库 Mac 环境基线设计

> **状态：已替代（2026-07-18）。**
> **替代设计：**
> [`2026-07-18-question-bank-native-macos-development-design.md`](2026-07-18-question-bank-native-macos-development-design.md)
> 已将 Mac 日常开发改为原生应用进程、项目本地依赖与 Docker 基础设施。本文件仅供
> 追溯最初的全应用 Compose + LaunchAgent 方案。
> **从属关系：** 本设计是 [`2026-07-17-question-bank-v1-macos-operational-closure-design.md`](2026-07-17-question-bank-v1-macos-operational-closure-design.md) 的独立环境前置，不包含应用业务行为改动。

## 1. 目标与范围

在当前 Apple Silicon Mac 上建立可重复、可停止、可恢复的 Docker Desktop 运行基线，使仓库当前的后端、Celery 和前端能够以现有 API 与业务行为健康启动。

本设计包含：

1. Docker Desktop/Compose 就绪检查和 ARM64 镜像构建。
2. 受保护的 `.env.runtime` 初始化、Docker 构建忽略规则和项目命名卷。
3. 稳定 Compose、显式开发覆盖、非破坏性服务生命周期脚本。
4. macOS LaunchAgent 恢复稳定栈、用户日志和本机/显式局域网访问说明。

本设计不包含：

- `backend/app/**`、`frontend/src/**`、数据库迁移、API/schema 或导入 pipeline 的业务改动；
- 同源 `/api/v1` rewrite、Embedding provider bootstrap、组卷网批次策略或真实外部导入；
- Docker Desktop 安装、许可接受、特权授权或 Mac GitHub 登录自动化；这些是操作人员的本机前置条件。

## 2. 已确认环境与前置条件

- macOS 26.5.2、Apple Silicon `arm64`。
- Docker Desktop 4.82.0、Docker Client/Server 29.6.1、Compose v5.3.0 已可用；ARM64 `hello-world` 容器已成功运行。
- 操作人员拥有 Docker Desktop 当前用户会话；首次 GUI 授权由 Docker Desktop 自身处理。
- `backend/.env` 仅作为本机秘密来源，绝不进入镜像、Git 或报告。

环境脚本开始前必须执行 `docker version` 与 `docker compose version`。任一命令失败时，只报告 Docker Desktop 未就绪并停止，不尝试安装、重置或修改 Docker Desktop 设置。

## 3. Compose 与运行配置

### 3.1 运行密钥

根目录 `.env.runtime` 由脚本原子生成，权限为 `0600`。它只保存 PostgreSQL 用户/密码/库名、MinerU Token、硅基流动 Key 和 Fernet 主密钥；已有值保持不变，缺失值才生成或从 `backend/.env` 复制。示例文件纳入 Git，实际运行文件及其变体被忽略。

在 macOS 上权限验证固定使用 `stat -f '%Lp' .env.runtime`。脚本输出只能列出初始化的键名，不能输出值、连接串、原始异常或环境文件内容。

### 3.2 稳定栈

`compose.yml` 定义 `db`、`redis`、`migrate`、`backend`、`celery` 和 `frontend`。它只提供运行现有应用所需的数据库、消息队列、迁移和 HTTP 服务；`configure-model`、同源 rewrite 和外站策略由后续应用计划接入。

所有可长期运行服务使用健康检查和 `restart: unless-stopped`。`migrate` 为一次性服务，应用服务等待它成功后启动。PostgreSQL 与 Redis 使用项目命名卷；`stop`、LaunchAgent 和任何脚本不得执行 `down -v`。

Dockerfile 使用支持 ARM64 的基础镜像；后端镜像包含项目当前运行所需的 Python、Node、Playwright Chromium、中文字体和 `libmagic`，前端镜像可构建 Next.js standalone 产物。`.dockerignore` 排除 Git、工作树、秘密、存储、依赖缓存、测试产物和前端构建产物。

### 3.3 默认网络边界

`db`、`redis`、`backend` 和 `frontend` 默认映射到 `127.0.0.1`。这使当前固定管理员旁路只在本机可访问；环境基线不改变现有鉴权代码。

环境脚本允许操作人员显式设置 `MATH_AGENT_FRONTEND_BIND_ADDRESS=0.0.0.0`，仅将前端 `3000` 暴露到可信局域网。该设置不会暴露后端端口，并在命令输出和指南中警告：启用后局域网访问者可获得当前开发环境的管理员权限。默认值始终为 `127.0.0.1`。

## 4. 服务生命周期与 macOS LaunchAgent

`scripts/dev-services.sh` 是环境层唯一的 Compose 入口，提供：

- `start`：等待 Docker Desktop 就绪，再以稳定 Compose `up -d --build` 启动。
- `dev`：在稳定文件上叠加 `compose.dev.yml`，启用后端 reload、前端开发服务器和 Celery 源码变更重启。
- `stop`：停止应用与孤儿容器但保留命名卷。
- `status` 与 `logs`：只读取服务状态或跟随脱敏日志。

`compose.dev.yml` 只覆盖应用容器的源代码挂载和开发命令，不能改变数据库/Redis 卷、端口安全边界或稳定依赖关系。

`scripts/install-macos-launch-agent.sh` 生成并安装 `~/Library/LaunchAgents/com.math-agent.compose.plist`。LaunchAgent 在登录时调用稳定 `start`；脚本先以 `open -gja Docker` 请求 Docker Desktop 启动，再在固定上限内轮询 `docker info`。Docker 未就绪时非零退出，LaunchAgent 仅以 `KeepAlive.SuccessfulExit=false` 和受限 `ThrottleInterval` 重试；成功的 Compose 启动后退出，容器恢复交由 Docker restart policy。

安装、状态、重启和卸载分别使用 `launchctl bootstrap gui/<uid>`、`print`、`kickstart` 与 `bootout`。LaunchAgent 标准输出与错误写入用户 `~/Library/Logs/math-agent/`，不写入仓库。

## 5. 验收与安全边界

环境基线通过的条件为：

1. `docker version`、`docker compose version` 可用，且 ARM64 后端与前端镜像构建成功。
2. `.env.runtime` 被忽略、权限为 `0600`，脚本测试证明不会泄露秘密。
3. 稳定 Compose 配置可解析，数据库、Redis、迁移、后端、Celery 和前端健康启动。
4. `dev` 覆盖可启动并能恢复到稳定模式；停止和重启应用不删除卷或迁移记录。
5. LaunchAgent plist 通过 `plutil -lint`，Docker 未就绪时有界失败，Docker 就绪后恢复稳定栈。
6. 默认仅本机访问；显式局域网前端绑定不开放后端端口并显示管理员风险。
7. 运行指南记录启动、停止、日志、卷保留、Docker Desktop 前置条件和局域网边界。

环境实现的测试只覆盖脚本、Compose、镜像、权限、LaunchAgent 和健康检查。模型、同源前端、真实组卷网和 GitHub 发布在环境基线完成后按主 Mac 运行闭环设计进入各自的应用实施批次。
