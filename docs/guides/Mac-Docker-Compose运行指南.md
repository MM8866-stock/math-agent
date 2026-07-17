# Mac Docker Compose 运行指南

本指南说明 Math Agent 的平台无关容器环境在 Mac 上如何运行。核心
`compose.yml`、`compose.dev.yml`、Dockerfile 和 `.env.runtime` 不包含 Mac 设备、
CPU 架构或用户目录假设；Docker Desktop 是 Mac 运行时，LaunchAgent 只是可选的
登录恢复适配层。

## 1. 前置条件

1. 安装并启动 Docker Desktop，完成首次许可与特权授权。
2. 确认 `docker version` 与 `docker compose version` 成功。宿主不需要安装 Python、
   Node.js、PostgreSQL、Redis、Playwright、`libmagic` 或项目包。
3. 允许 Docker Desktop 访问仓库目录。仓库位于 `~/Documents` 时，在 macOS
   “系统设置 -> 隐私与安全性 -> 文件与文件夹”中允许 Docker 访问 Documents，
   并确认 Docker Desktop 文件共享覆盖该目录。

脚本等待 Docker Engine 的默认上限为 180 秒。Engine 未就绪时，Mac 适配逻辑会
通过 `open -gja Docker` 请求启动 Docker Desktop，但不会绕过 GUI 许可或系统权限。

## 2. 项目归属的运行环境

镜像内保持与仓库一致的目录边界：

```text
/workspace/backend/.venv
/workspace/frontend/node_modules
/workspace/scripts/zjw/node_modules
```

这些依赖分别由 `backend/requirements.txt`、`frontend/package-lock.json` 和
`scripts/zjw/package-lock.json` 构建。宿主 `.venv`、`.next` 与 `node_modules` 不进入
构建上下文，也不挂载到容器。稳定与开发模式使用相同的 backend/ZJW 依赖。

基础镜像和包源是非秘密构建参数，可按网络环境覆盖；默认 npm 与 PyPI 使用当前国内
镜像，已有本地镜像优先使用，缺失时才拉取。项目不会修改 `~/.docker/config.json`。

## 3. 运行配置与预检

`start` 和 `dev` 先构建轻量 runtime-tools 镜像，再创建或复用仓库根目录的
`.env.runtime`。该文件是 Compose 的唯一配置输入，权限为 `0600`，已被 Git 和
Docker 构建上下文忽略。首次初始化会生成数据库、Redis 和加密所需配置，外部 Token
保持为空；已有值不会被覆盖。

`backend/.env` 不是启动前置。若它存在，初始化器只迁移受支持的旧 Token 字段；若要
指定其他旧配置文件，可设置 `MATH_AGENT_SOURCE_ENV_FILE`。不要打印运行文件内容：

```bash
stat -f '%Lp' .env.runtime
git check-ignore .env.runtime
```

`start` 和 `dev` 会自动执行聚合预检。环境已初始化后也可单独运行：

```bash
./scripts/dev-services.sh doctor
```

doctor 一次检查 Docker CLI、Compose、Engine、runtime-tools、运行配置权限、storage
迁移状态、稳定和开发 Compose 契约，完成全部检查后统一返回。它不创建或删除应用
容器和数据卷，输出不包含 Token、密码、连接串或完整容器环境。

## 4. Storage 初始化与旧数据迁移

应用 storage 使用外部命名卷 `math-agent-storage-data`。空的旧目录会在首次
`start/dev` 中自动初始化卷和 UID/GID；如果旧 `backend/storage` 非空，doctor 会阻止
服务启动，必须先显式执行：

```bash
./scripts/dev-services.sh migrate-storage
```

迁移仅在目标卷为空时复制，拒绝符号链接和未知非空目标，完成后校验文件数与总字节数
并写入幂等标记。源目录不会被删除。迁移完成后，业务运行产生的新文件可以正常变化；
标记只保证旧迁移源没有被悄悄替换。

## 5. 服务命令

所有命令都在仓库根目录执行：

```bash
./scripts/dev-services.sh start
./scripts/dev-services.sh dev
./scripts/dev-services.sh status
./scripts/dev-services.sh logs
./scripts/dev-services.sh stop
```

- `start`：构建并启动稳定镜像。
- `dev`：先在后台启动开发栈，再在当前终端前台运行 `docker compose watch --no-up`。
- `status`：读取六个固定服务的状态。
- `logs`：跟随最近 200 行 Compose 日志；日志可能包含业务输入，不要提交到 Git。
- `stop`：移除容器与孤儿容器，不删除三个数据卷。

固定服务为 `db`、`redis`、`migrate`、`backend`、`celery` 和 `frontend`。
`migrate` 成功退出属于正常状态，其余五个长期服务应为 healthy。

开发模式不使用源码 bind mount 或依赖卷。Compose Watch 按职责同步：

- backend app：同步后由 Uvicorn reload 加载；依赖清单变化时重建。
- Celery：backend 或 ZJW 源码变化后同步并重启。
- ZJW：同步脚本源码；package manifest/lockfile 变化时重建。
- frontend：同步 `frontend/src`；package manifest、lockfile 或顶层构建配置变化时重建。

运行 `dev` 的终端必须保持打开。Ctrl-C 只结束 Watch，不停止容器；随后可执行
`status`、重新运行 `dev`，或用统一的 `stop` 停止服务。LaunchAgent 永远只调用稳定
`start`，不会运行 Watch。

默认访问地址：

- 前端：<http://127.0.0.1:3000>
- 后端健康检查：<http://127.0.0.1:8000/api/v1/health>
- PostgreSQL：`127.0.0.1:5432`
- Redis：`127.0.0.1:6379`

## 6. 局域网前端

默认所有发布端口只绑定 `127.0.0.1`。确需从可信局域网访问前端时，可显式执行：

```bash
MATH_AGENT_FRONTEND_BIND_ADDRESS=0.0.0.0 \
  ./scripts/dev-services.sh start
```

该设置只开放前端 `3000`，后端 `8000` 仍绑定本机。当前开发环境使用管理员旁路，
因此能访问该前端的局域网用户将拥有管理员能力；不要在不可信网络开启此选项。

## 7. LaunchAgent 登录恢复

安装前先检查生成的 plist：

```bash
./scripts/install-macos-launch-agent.sh --print-plist | plutil -lint -
```

管理用户级 LaunchAgent：

```bash
./scripts/install-macos-launch-agent.sh install
./scripts/install-macos-launch-agent.sh status
./scripts/install-macos-launch-agent.sh restart
./scripts/install-macos-launch-agent.sh uninstall
```

单元名为 `com.math-agent.compose`，登录时只调用当前仓库绝对路径下的
`dev-services.sh start`。它不传入秘密，不安装项目依赖，也不执行源码同步。日志位于：

```text
~/Library/Logs/math-agent/compose.out.log
~/Library/Logs/math-agent/compose.err.log
```

## 8. 数据保留与升级

稳定状态只使用三个业务数据卷：

```text
math-agent-postgres-data
math-agent-redis-data
math-agent-storage-data
```

拉取代码后再次执行 `start` 或 `dev` 会按锁文件重建变更镜像，并在应用服务启动前
运行 `alembic upgrade head`。`.env.runtime` 已有值和三个数据卷保持不变。常规操作
只使用 `stop`，不得执行 `down -v`。旧的 frontend/ZJW 依赖卷不再使用，确认新镜像
运行无误后才可由操作人员显式清理。

## 9. 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| 容器停在 `created`，仓库目录不可访问 | 为 Docker Desktop 授予 Documents/仓库目录访问权限，然后重试。 |
| 拉取公共镜像时出现 Keychain `-25293` | 解锁当前 Mac 用户会话并重新运行；不要把凭据写进仓库。 |
| `Docker Desktop 未在 180 秒内就绪` | 打开 Docker Desktop，完成许可或系统授权，再执行原命令。 |
| doctor 的 `runtime storage` 失败 | 非空旧目录先运行 `migrate-storage`；未知非空目标必须人工核对，不要删除卷绕过。 |
| `cannot take exclusive lock` | 另一个 Compose Watch 仍在运行；回到原终端 Ctrl-C，确认进程退出后重试。 |
| `migrate` 服务非零退出 | 用 `logs` 查看 Alembic 错误；不要删除 PostgreSQL 卷规避迁移。 |
| 端口已被占用 | 停止来源明确的占用服务；不要复用来源不明的数据库或应用进程。 |
| `.env.runtime` 初始化失败 | 确认仓库目录可写且 Docker 可访问；显式指定旧配置时还需确认该文件存在。 |
