# Mac 原生开发与 Docker 基础设施运行指南

> **与部署指南的分工**：日常宿主四进程（api、worker、beat、web）的快速启动、重启、日志排查与 Trace 定位请优先看[macOS 部署指南](macOS部署指南.md)；本文聚焦底层运行拓扑、环境文件（`backend/.env` 与 `.env.runtime`）职责、存储导出及可选六服务全应用 Compose（`integration-services.sh`）。

Math Agent 在 Mac 上默认由宿主运行 FastAPI、Celery、Next.js 和 ZJW Playwright，Docker Desktop 只提供 PostgreSQL 与 Redis。六服务 Compose 保留用于集成、交付和回退，但不承担日常源码开发。

## 1. 运行拓扑

```text
Docker Desktop
  PostgreSQL 16 + pgvector  -> 127.0.0.1:5432
  Redis 7                   -> 127.0.0.1:6379

Mac 原生进程
  FastAPI                   -> 127.0.0.1:8000
  Celery worker + beat      -> PostgreSQL / Redis
  Next.js                   -> 127.0.0.1:3000
  ZJW Playwright            -> 项目本地包 + 共享 Chromium 缓存
```

默认 `compose.yml` 的服务集合精确为 `db,redis`。完整容器拓扑位于
`compose.integration.yml`，Watch 覆盖位于 `compose.integration.dev.yml`。

## 2. 共享工具与项目依赖

Mac 共享能力分两档。最低要求（doctor 判 FAIL 的那条线）：

- Python `>=3.12`；
- Node.js `>=24` 与 npm `>=10`；Node 下界由本项目自定，比 Next.js 自身的 `engines.node: ">=20.9.0"` 更严——实测 Node 23 上前端测试套件有 69 个用例失败。

推荐基线（只提示，不拦）为 Python `3.14.x`、Node `24.x`、npm `11.x`。其余共享能力：

- Docker/Compose，或已有可访问的 PostgreSQL 16 + pgvector 与 Redis 7；
- `libmagic`；
- ZJW/E2E 使用的项目本地 Playwright `1.60.0` 与 Chromium revision `1223`。

项目本地生成依赖：

```text
backend/.venv
frontend/node_modules
scripts/zjw/node_modules
```

版本分别由 `backend/requirements-dev.txt`、两个 `package-lock.json` 和精确的
Playwright `1.60.0` 决定。WSL/Linux 生成的 `.venv`、SWC 或 Playwright 原生模块
不能复制到 Mac。浏览器缓存可以跨项目共享，`node_modules` 和 `.venv` 不共享。

仓库脚本不安装或升级 Homebrew，不修改用户 npm/pip registry、Docker daemon、
Keychain 或系统隐私权限。只要兼容的 Node.js/npm 已经在当前 shell 的 PATH 中即可；
`.nvmrc` 与 `.python-version` 仅用于选择推荐基线。

## 3. 配置职责

`backend/.env` 是原生 FastAPI、Celery、Alembic、测试和默认 db/redis Compose 的本机
配置，权限必须为 `0600`。数据库和 Redis URL 使用 `127.0.0.1`。该文件被 Git 与
Docker build context 忽略，不得打印或提交。

`.env.runtime` 只属于可选全应用 Compose。它使用容器网络主机名 `db`、`redis`，不能
与 `backend/.env` 混用。初始化只补缺失键，不覆盖已有配置：

```bash
./scripts/dev-services.sh init-env
stat -f '%Lp' backend/.env
git check-ignore backend/.env .env.runtime
```

如果现有 `.env.runtime` 可用，`init-env` 会保留批准的秘密键并生成本机 URL；输出只
报告键名和动作，不显示值。

环境文件遵循 dotenv 注释边界：`TOKEN=value#fragment` 和 `TOKEN=#fragment` 中的
`#` 属于值，只有未加引号且由空白分隔的 ` # comment` 才被删除。包含空白的值仍建议
加引号。已有空字符串会在源配置存在非空批准值时补齐；显式
`SILICONFLOW_API_KEY` 优先于兼容的 `LLM_ANALYZER_API_KEY`。

## 4. Storage 无损导出

原生应用使用 `backend/storage`。旧容器数据保留在
`math-agent-storage-data`，显式导出命令为：

```bash
./scripts/dev-services.sh export-storage
```

导出契约：

- 源卷只读挂载，不创建、删除或 chown 源卷；
- 目标使用当前 Mac 用户 UID/GID；
- 只接受空目标或摘要完全一致的目标；
- 比较路径、文件内容、文件数和总字节数；
- 拒绝符号链接、源变化、复制校验失败和并发目标冲突；
- 写入 `.math-agent-storage-export.json` 后重复执行幂等。

export marker 只证明“该目标曾从记录的旧卷快照导出”，不是原生 storage 的持续完整性
哈希。导出后应用新增、修改或删除普通文件属于正常行为；marker 仍须合法，旧源卷变化、
符号链接和不支持的目录项仍会失败。普通文件的应用写入与外部改写无法仅凭 marker
区分，因此本机目录权限、备份和操作审计仍是数据保护边界。

doctor 的 storage 状态为
`no_data|export_required|ready|conflict|tooling-unavailable`。只有 `no_data` 和
`ready` 能启动基础设施；Docker CLI/Engine 不可用时报告 `tooling-unavailable`，不得
通过删除目标或数据卷绕过 `conflict`。

## 5. Bootstrap 与 Doctor

首次准备：

```bash
./scripts/dev-services.sh init-env
./scripts/dev-services.sh bootstrap
```

`bootstrap` 先一次检查全部共享前置，再原子准备 Python、frontend、ZJW 三个依赖域。
同一工作树通过 `.runtime/native-bootstrap.lock` 互斥执行；超时命令会终止并回收完整
进程组。失败不会替换上一套有效依赖，也不会触碰 `.env`、storage 或数据卷。

只读检查：

```bash
./scripts/dev-services.sh doctor
```

doctor 聚合报告 Python/Node/npm、Docker、`libmagic`、venv/lock、SWC、Playwright、
Chromium、配置权限、数据库/Redis 端口与凭据和 storage 状态。版本三项按最低要求判
PASS/FAIL，标签为 `Python >=3.12（推荐 3.14）`、`Node >=24`、
`npm >=10（推荐 11）`，括号里的推荐基线不匹配不会判 FAIL。它不显示秘密，也不启动
应用进程。

## 6. 默认基础设施命令

所有命令在仓库根目录执行：

```bash
./scripts/dev-services.sh start
./scripts/dev-services.sh status
./scripts/dev-services.sh logs
./scripts/dev-services.sh stop
```

- `start`：只创建或启动 `db,redis`，先执行 storage 门禁；
- `status`：只读取 `db,redis`；
- `logs`：只跟随 PostgreSQL/Redis 最近 200 行；
- `stop`：只停止 `db,redis`，不删除容器或卷。

默认入口不接受 `dev`、`migrate-storage` 或 `integration-*` 通配命令，不启动 Uvicorn、
Celery 或 Next.js，也不使用 `--remove-orphans`。切换期间出现 stopped integration
orphan 提示属于预期，禁止用 volume 删除参数“清理”。

Docker Desktop 的登录启动由 Docker Desktop 自身负责。应用六进程由 `scripts/app-services.sh`
通过用户级 LaunchAgent（`com.local.mathagent-app.*`，`KeepAlive`）托管，脱离代理会话清理；
若遇 `~/Documents` TCC 限制，请检查系统“文件与文件夹”授权。

## 7. 原生应用命令

基础设施健康后，仅在 main 工作树部署宿主长驻服务；其他分支/工作树只负责开发，不启动服务，以免共享端口与 PostgreSQL/Redis 互相争用。权威步骤见 [macOS 部署指南](./macOS部署指南.md#部署与重启服务) 的“部署与重启服务”章节。
有新迁移时，在 `restart` 之前执行迁移；前端 `engines` 与 doctor 都要求 Node ≥24、npm ≥10：

```bash
export PATH="$(brew --prefix node@24)/bin:$PATH"
cd backend && .venv/bin/python -m alembic upgrade head && cd ..
./scripts/app-services.sh restart
./scripts/app-services.sh status
```

首次启动也可以将 `restart` 换成 `start`。脚本会启动 API、Celery worker、Celery beat 和 Next.js，日志写入 `.runtime/logs/`。
停止应用使用 `./scripts/app-services.sh stop`，跟踪日志使用
`./scripts/app-services.sh logs api worker beat web`。需要前台调试时，在四个独立终端分别运行四条命令，并统一使用
`python -m uvicorn` 和 `python -m celery`，避免复制或移动工作树后包装脚本的 shebang
仍指向旧路径。

ZJW 脚本从 `scripts/zjw/node_modules` 加载本地 Playwright，不允许裸
`npm exec playwright` 临时下载新版本。健康检查：

```bash
curl --fail http://127.0.0.1:8000/api/v1/health
curl --fail --head http://127.0.0.1:3000/imports
cd backend && .venv/bin/python -m celery -A app.tasks.celery_app inspect ping --timeout 5
```

## 8. 可选全应用 Compose 与回退

需要 Linux/容器交付、完整镜像构建或原生环境回退时使用独立入口：

```bash
./scripts/integration-services.sh doctor
./scripts/integration-services.sh start
./scripts/integration-services.sh status
./scripts/integration-services.sh logs
./scripts/integration-services.sh stop
```

开发 Watch 使用 `./scripts/integration-services.sh dev`，只匹配 integration 两份
Compose 文件。`stop` 执行不带 `-v` 的 `down`，会移除集成容器和网络，但保留三个
命名卷。默认入口与 integration 入口不能混用通配命令。

回退顺序：执行 `./scripts/app-services.sh stop` 停止四个应用进程（api、worker、beat、web）→ `./scripts/dev-services.sh stop` →
`integration-services.sh start`。恢复日常路径时执行
`integration-services.sh stop` → `dev-services.sh start`，再按第 7 节执行迁移和
`./scripts/app-services.sh restart`，并复核卷创建时间和
Alembic head。

## 9. 数据保护与升级

必须长期保留：

```text
math-agent-postgres-data
math-agent-redis-data
math-agent-storage-data
```

常规命令不得执行 `down -v`、`docker volume rm` 或重建上述卷。升级前后记录：

```bash
docker volume inspect math-agent-postgres-data math-agent-redis-data \
  math-agent-storage-data --format '{{.Name}} {{.CreatedAt}}'
cd backend && .venv/bin/python -m alembic current
```

后端测试使用派生库 `questionbank_test`，不得把 fixture `TRUNCATE` 指向
`questionbank`。本机全量测试若涉及后台线程，应按独立串行批次运行，避免测试库清理
事务互相死锁。

## 10. 常见问题

| 现象 | 处理 |
| --- | --- |
| Node 版本不满足前端 engines | 前端 `engines` 与 doctor 都要求 Node ≥24、npm ≥10；先执行 `export PATH="$(brew --prefix node@24)/bin:$PATH"`。注意 `engines` 本身只警告：仓库没有 `.npmrc`，`engine-strict` 缺省 false，`npm install` 只打印 `npm warn EBADENGINE` 并以 0 退出，不阻塞启动；真正拦住的是 doctor 的 `Node >=24` 检查（`dev-services.sh start` 末尾会跑它，FAIL 即返回非 0）。 |
| doctor 报 `export_required` | 执行一次 `dev-services.sh export-storage`；不要删除源卷。 |
| doctor 报 `conflict` | 停止并核对本机目标/marker；禁止自动覆盖。 |
| Docker Desktop 未就绪 | 打开 Docker Desktop，完成许可与目录授权后重试。 |
| 公共镜像出现 Keychain 错误 | 解锁当前用户会话；不要把凭据写入仓库。 |
| 8000/3000 被占用 | 先确认来源，再使用 `./scripts/app-services.sh stop` 或 `./scripts/integration-services.sh stop` 停止对应应用。 |
| Alembic 连接到默认凭据 | 从 `backend/` 运行项目 venv 的 Alembic，并确认 `backend/.env` 为 `0600`。 |
| pytest 出现 `TRUNCATE` deadlock | 确认使用 `questionbank_test`，关闭残留测试进程，按测试文件串行运行。 |
| 需要容器应用日志 | 使用 `integration-services.sh logs`，不要让默认入口管理应用日志。 |
