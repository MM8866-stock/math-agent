# Mac Docker Compose 运行指南

本指南是 Math Agent 在当前 Apple Silicon Mac 上的运行事实源。稳定模式、开发
模式和登录恢复均以 Docker Desktop 为运行时；脚本不会安装、重置或修改 Docker
Desktop，也不会绕过 macOS 权限或首次许可。

## 1. 前置条件

1. 安装并启动 Docker Desktop，完成首次许可与特权授权。
2. 安装 Python 3.11+，供 `scripts/runtime_env.py` 初始化运行配置；应用依赖仍全部
   运行在容器内。
3. 在仓库根目录确认 `python3 --version`、`docker version` 与
   `docker compose version` 成功。
4. 允许 Docker Desktop 访问仓库所在目录。仓库位于 `~/Documents` 时，需要在
   macOS“系统设置 → 隐私与安全性 → 文件与文件夹”中允许 Docker 访问 Documents；
   Docker Desktop 的文件共享设置也必须包含该路径。
5. 准备仅保存在本机的 `backend/.env`。真实 MinerU 或模型调用所需 Token 可稍后
   补充；环境健康启动本身不调用外部模型或组卷网站点。

脚本等待 Docker Desktop 的时间默认上限为 180 秒。Docker 未就绪时会尝试通过
`open -gja Docker` 请求启动应用，但不会代替操作人员点击许可或系统授权。

## 2. 运行配置

`start` 与 `dev` 会调用以下安全初始化逻辑：

```bash
python3 scripts/runtime_env.py init \
  --runtime .env.runtime \
  --source backend/.env
```

`.env.runtime` 是 Compose 的唯一秘密输入，已被 Git 与 Docker 构建上下文忽略，
权限固定为 `0600`。初始化只补齐缺失键，不覆盖已有值；终端仅显示键名和状态，
不会显示 Token、数据库密码或连接串。

可执行以下命令核对权限和忽略规则，不要打印文件内容：

```bash
stat -f '%Lp' .env.runtime
git check-ignore .env.runtime
```

## 3. 服务命令

所有命令都在仓库根目录执行：

```bash
./scripts/dev-services.sh start
./scripts/dev-services.sh dev
./scripts/dev-services.sh status
./scripts/dev-services.sh logs
./scripts/dev-services.sh stop
```

- `start`：构建并启动稳定镜像。
- `dev`：叠加 `compose.dev.yml`，启用 FastAPI reload、Next.js dev 和 Celery
  Python 源码变更重启。
- `status`：读取六个固定服务的状态。
- `logs`：跟随最近 200 行 Compose 日志；日志可能包含业务输入，不要提交到 Git。
- `stop`：移除容器与孤儿容器，但不删除命名卷或 `backend/storage`。

固定服务为 `db`、`redis`、`migrate`、`backend`、`celery` 和 `frontend`。
`migrate` 成功退出属于正常状态，其余五个长期服务应为健康运行状态。

默认访问地址：

- 前端：<http://127.0.0.1:3000>
- 后端健康检查：<http://127.0.0.1:8000/api/v1/health>
- PostgreSQL：`127.0.0.1:5432`
- Redis：`127.0.0.1:6379`

## 4. 局域网前端

默认所有发布端口只绑定 `127.0.0.1`。确需从可信局域网访问前端时，可显式执行：

```bash
MATH_AGENT_FRONTEND_BIND_ADDRESS=0.0.0.0 \
  ./scripts/dev-services.sh start
```

该设置只开放前端 `3000`，后端 `8000` 仍绑定本机。当前开发环境使用管理员旁路，
因此能访问该前端的局域网用户将拥有管理员能力；不要在不可信网络开启此选项。

## 5. LaunchAgent 登录恢复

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

单元固定为 `com.math-agent.compose`，登录时调用当前仓库绝对路径下的
`dev-services.sh start`。标准输出与错误写入：

```text
~/Library/Logs/math-agent/compose.out.log
~/Library/Logs/math-agent/compose.err.log
```

Docker 未就绪时启动脚本会有界失败；LaunchAgent 以 30 秒节流重试。Compose
成功启动后 LaunchAgent 进程退出，容器恢复由 `restart: unless-stopped` 管理。

## 6. 数据保留与升级

PostgreSQL 和 Redis 分别使用 `math-agent-postgres-data` 与
`math-agent-redis-data` 命名卷，后端与 Celery 共享本机 `backend/storage`。
常规停止只使用 `./scripts/dev-services.sh stop`；不要执行 `down -v`。

拉取代码后再次执行 `start` 或 `dev` 会重新构建变更镜像，并在应用服务启动前
运行 `alembic upgrade head`。`.env.runtime` 已有值与数据卷保持不变。

## 7. 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| 容器停在 `created`，仓库目录无法挂载 | 为 Docker Desktop 授予 Documents/仓库目录访问权限，然后重试。 |
| 拉取公共镜像时出现 Keychain `-25293` | 解锁当前 Mac 用户会话并重新运行；不要把凭据写进仓库。 |
| `Docker Desktop 未在 180 秒内就绪` | 打开 Docker Desktop，完成许可或系统授权，再执行原命令。 |
| `migrate` 非零退出 | 用 `./scripts/dev-services.sh logs` 查看迁移错误；不要删除卷规避迁移。 |
| 端口已被占用 | 停止来源明确的占用服务；不要复用来源不明的数据库或应用进程。 |
| `.env.runtime` 初始化失败 | 确认 `backend/.env` 存在且仓库目录可写；脚本不会显示原始秘密值。 |
