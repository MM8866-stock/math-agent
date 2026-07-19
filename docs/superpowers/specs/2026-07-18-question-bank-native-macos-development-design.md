# 共享题库 Mac 原生开发环境设计

> **状态：已批准（2026-07-19）。**
> **成熟度：V1 可用。**
> **替代范围：** 本设计替代
> [`2026-07-17-question-bank-macos-environment-design.md`](2026-07-17-question-bank-macos-environment-design.md)
> 和
> [`2026-07-17-question-bank-portable-container-runtime-design.md`](2026-07-17-question-bank-portable-container-runtime-design.md)
> 的日常开发环境、依赖归属、LaunchAgent 和主运行路径。既有全应用镜像与 Compose
> 能力保留为可选集成/交付工具，不再定义 Mac 日常开发方式。

## 1. 目标与边界

Mac 日常开发使用宿主共享的语言运行时、项目本地生成的依赖目录和 Docker 中的
PostgreSQL/Redis。FastAPI、Celery、Next.js 与 ZJW Playwright 脚本直接在 Mac 上运行，
使源码、日志、断点、热更新和依赖目录都遵循常规项目布局。

本设计必须交付：

1. Python 3.14、Node 24 LTS 和 Playwright 1.60.0 的项目基线及一致性检查。
2. `backend/.venv`、`frontend/node_modules` 与 `scripts/zjw/node_modules` 的项目本地、
   可重复安装流程。
3. 只启动 PostgreSQL 16 + pgvector 与 Redis 7 的默认 Compose 路径。
4. `backend/.env`、`backend/storage` 与现有 Docker 数据的无损迁移和明确职责。
5. 一次聚合的 bootstrap/doctor，先报告完整前置条件，再进行项目本地安装。
6. 当前 Linux 专属文件描述符和进程组代码的 macOS 兼容设计与回归测试。

本设计不自动安装或修改 Homebrew、系统 Python、系统 Node、Docker Desktop、macOS
隐私权限或 Keychain；这些属于共享开发机能力。它也不执行真实 MinerU、模型、组卷网
或 GitHub push，不改变已批准的同源 API、Embedding 和受限导入业务范围。

## 2. 已验证事实与版本决策

当前 Mac 提供 Python 3.14.6、Node 26.5.0、npm 11.17.0、Docker 29.6.1 和 Compose
5.3.0。仓库旧 CI 使用 Python 3.11 与 Node 20，旧 Dockerfile 也以 Node 20 和 Debian
Python 3.11 为基线；它们是历史兼容证据，不再作为新环境的长期版本理由。

已完成的只读/临时验证证明：

- Python 3.14 能为当前后端全部直接依赖解析兼容发行版，关键原生包均提供 Apple
  Silicon wheel。
- Python 3.14 临时环境的全量后端测试已有 619 项通过；首次运行中数据库契约因未注入
  现有 Docker 凭据而报错，补齐配置后两个数据库契约文件的 33 项测试全部通过。
- 失败输出中其余确定性根因集中在 `/proc/self/fd` 与 macOS 进程组权限语义，属于平台
  兼容问题，不是 Python 3.14 解释器或 wheel 缺失；实施后仍须重跑完整套件确认归零。
- Node 24.18.0 下前端 34 项 Vitest 全部通过，Next.js 16.2.6 production build 通过。
- Node 26 虽可完成 Next.js build，但 6 项测试因其全局 `localStorage` 与 jsdom 环境冲突
  而失败；它不是本期基线。
- 前端本地 Playwright 为 1.60.0。ZJW 未安装项目依赖时，裸 `npm exec playwright`
  会临时解析到 1.61.1，证明执行前必须完成本地 `npm ci`，且不能依赖全局 CLI。

因此版本契约固定为：

| 领域 | 项目基线 | 契约强度 |
| --- | --- | --- |
| Python | `3.14.x` | 固定主次版本，允许补丁升级 |
| Node.js | `24.x` LTS | 固定主版本，允许 LTS 补丁升级 |
| npm | Node 24 配套的 `11.x` | 固定主版本，lockfile v3 |
| Playwright | `1.60.0` | 两个 Node 项目均精确固定 |
| PostgreSQL | 16 + pgvector | Docker 镜像与既有卷不变 |
| Redis | 7 | Docker 镜像与既有卷不变 |

根目录 `.python-version` 写入 `3.14`，`.nvmrc` 写入 `24`。两个 `package.json` 声明
`engines.node = "24.x"` 与兼容 npm 11；前端 `@playwright/test` 和 ZJW `playwright`
都写成无 `^`、无 `~` 的 `1.60.0`。CI、可选应用镜像和 doctor 使用同一基线，不能
出现“本机 3.14/24，CI 或镜像仍为 3.11/20”的双重标准。

## 3. 环境职责与目录归属

### 3.1 Mac 共享能力

以下能力可以服务多个项目，不复制进仓库：

- Python 3.14 解释器；
- Node 24、npm 11；
- Docker Desktop 与 Docker Compose；
- `libmagic` 等本机系统库；
- Playwright 浏览器缓存 `~/Library/Caches/ms-playwright`。

项目只声明和检查它们的兼容版本。项目脚本不得修改 Homebrew 全局配置、npm 全局
registry、pip 全局配置、Docker daemon 镜像源或用户凭据。

实施计划必须把共享环境作为第一个独立批次：先一次审计 Python、Node/npm、Docker、
`libmagic` 和浏览器缓存，再在明确的宿主安装步骤中补齐全部缺项，最后统一复检。不得
先进入 `.venv` 或 `node_modules` 安装，再在后续阶段逐项暴露共享前置。当前已满足的
Python 3.14 与 Docker 直接复用；Node 24 的安装/激活属于该共享批次，不由项目运行
脚本在后台完成。

### 3.2 项目本地生成依赖

依赖必须与拥有它的清单相邻：

```text
backend/
  requirements.in
  requirements.txt
  .venv/
frontend/
  package.json
  package-lock.json
  node_modules/
scripts/zjw/
  package.json
  package-lock.json
  node_modules/
```

`backend/.venv` 必须由 Mac Python 3.14 创建。两个 `node_modules` 必须由 Mac Node 24
分别执行 `npm ci` 生成。来自 WSL/Linux 的 `.venv`、Next SWC、Playwright 驱动或其他
原生模块一律视为可再生的不兼容产物，不复制、不复用，也不提交 Git。

后端直接依赖从当前 `requirements.txt` 移入 `requirements.in`；使用 `pip-compile`
生成的 `requirements.txt` 精确固定完整传递依赖图，继续作为 `pip install -r`、CI 和
镜像的统一输入。锁文件头记录生成命令、Python 版本和 pip-tools 版本；更新依赖是显式
维护动作，日常 bootstrap 不安装 pip-tools，也不擅自升级版本。

### 3.3 运行配置与数据

`backend/.env` 是 Mac 原生 FastAPI、Celery、Alembic、测试以及默认基础设施 Compose
的共同本机配置，权限为 `0600` 且被 Git 忽略。它包含 `POSTGRES_*` 和使用
`127.0.0.1` 的数据库/Redis URL；模型、MinerU、JWT 和 Fernet 配置继续由现有 Pydantic
Settings 读取。默认 Compose 通过 `env_file` 将同一文件中的 `POSTGRES_*` 注入数据库，
不把秘密写进 YAML。`backend/.env.example` 只保存键名、安全开发默认值和注释，不含
真实秘密。

`.env.runtime` 降级为可选全应用 Compose 的集成配置。它与 `backend/.env` 的网络地址
不同，不能混作同一文件；环境迁移只在目标键缺失时从现有 `.env.runtime` 安全生成
本机 URL 和批准的秘密键，绝不覆盖已有 `backend/.env`，也不在输出中显示值。
如果已有 `backend/.env` 的 PostgreSQL 凭据与现有命名卷不一致，doctor 报告冲突并
停止，不自动改数据库密码或覆盖任一文件；当前无 `backend/.env` 的工作树以现有
`.env.runtime` 和命名卷为源生成匹配配置。

Mac 原生应用产物使用 `backend/storage`。当前 `math-agent-storage-data` 命名卷中的
已有文件必须通过显式、幂等的导出流程迁回：只向空目标或已验证一致的目标复制，比较
文件数与总字节数，保留源卷，遇到冲突立即停止。PostgreSQL 与 Redis 继续原地使用
现有命名卷；任何常规命令都不得执行 `down -v` 或删除业务数据。

## 4. 日常运行拓扑

默认 `compose.yml` 只定义 `db` 与 `redis`：

```text
Docker Desktop
  PostgreSQL 16 + pgvector -> 127.0.0.1:5432
  Redis 7                  -> 127.0.0.1:6379

Mac 原生进程
  FastAPI                  -> 127.0.0.1:8000
  Celery worker + beat     -> PostgreSQL / Redis
  Next.js                  -> 127.0.0.1:3000
  ZJW Playwright scripts   -> 项目本地 Playwright + 共享 Chromium 缓存
```

`db` 与 `redis` 保留健康检查、回环绑定、命名卷和 `restart: unless-stopped`。Docker
Desktop 使用自身的“登录时启动”能力；不再安装访问仓库路径的应用 LaunchAgent。实际
验证已证明 `~/Documents` 下的 LaunchAgent 会被 macOS TCC 拒绝，继续包装 launchd
只会形成不可恢复的 `Operation not permitted` 重试。

FastAPI、Celery 和 Next.js 按 README/联调指南在独立终端启动。仓库不新增一键启动
全部开发服务的常驻管理器；环境辅助脚本只拥有 bootstrap、doctor、基础设施启动/停止
和状态检查，不隐藏应用进程及其日志。

### 4.1 从当前容器栈切换

切换必须作为一个可回退批次执行：

1. 记录三个命名卷、Alembic head、现有容器健康状态和回环端口。
2. 从现有 `.env.runtime` 生成或校验 `backend/.env`，不输出任何值。
3. 将 storage 命名卷安全导出到 `backend/storage` 并完成数量/字节校验；源卷保持。
4. 在不停止健康容器的情况下完成 Python/Node 项目依赖 bootstrap 和静态测试。
5. 仅停止 `backend`、`celery`、`frontend` 与一次性 `migrate` 容器，保留数据库、Redis
   及三个命名卷；确认 8000/3000 已释放。
6. 使用默认基础设施 Compose 接管现有 db/redis，再由原生 Alembic、FastAPI、Celery
   和 Next.js 完成健康验收。

任一原生服务验收失败时，停止已启动的原生进程并重新启动旧集成栈；因为配置源、
storage 源卷和数据库/Redis 卷均保留，回退不得依赖重新导入数据或重建数据库。

## 5. 可选全应用 Compose

既有六服务容器栈不删除，改名或收敛为明确的 `compose.integration.yml`；Compose
Watch 覆盖只与该文件配套。它用于：

- Linux/容器交付验证；
- CI 或发布前的镜像构建；
- 复现容器网络与生产式启动顺序；
- 宿主工具链损坏时的诊断备用路径。

集成栈继续使用 `.env.runtime` 和三个命名卷，但不能覆盖、移动或删除 Mac 原生
`backend/.env`、`.venv`、`node_modules` 或 `backend/storage`。文档必须把它标为可选
集成模式，不能再写成 Mac 推荐开发路径。旧全应用 `dev-services.sh` 的命令语义和
LaunchAgent 安装器须从默认文档移除；`dev-services.sh` 只保留原生环境与默认
db/redis 基础设施职责，可选全应用入口必须以 `integration` 命名，避免误导。

## 6. Bootstrap 与 Doctor

环境入口分为两个明确动作：

1. `doctor` 只读检查并一次报告所有问题；不因首个缺项提前退出。
2. `bootstrap` 在 doctor 的共享前置检查通过后，只创建或更新项目本地生成依赖，
   然后再次运行 doctor。

doctor 至少检查：

- Python 为 3.14.x，Node 为 24.x，npm 为 11.x；
- Docker CLI、Compose 与 Engine 可用；
- `libmagic` 可由后端加载；
- `.venv` 的解释器路径、版本和平台为当前 Mac；
- 两个 `node_modules` 与 lockfile 一致，Next SWC 架构为当前 Darwin/arm64；
- 两个本地 Playwright 包实际版本均为 1.60.0；
- Chromium revision 与 Playwright 1.60.0 匹配，共享缓存可读；
- `backend/.env` 存在、权限正确、必要键完整，但不显示值；
- PostgreSQL/Redis 健康、端口为回环绑定；
- 本地 storage 与旧命名卷处于“无需迁移、待导出、已一致或冲突”中的明确状态。

bootstrap 先完成所有共享前置检查，再按 Python、前端、ZJW 三个依赖域安装。安装使用
临时兄弟目录并在 smoke check 成功后替换生成目录，避免失败时破坏上一套有效依赖。
不兼容的 WSL/Linux 生成目录可由 bootstrap 重建，但只处理 Git 已忽略的 `.venv` 和
`node_modules`，绝不触碰源文件、`.env`、storage 或数据卷。

Playwright 安装固定从 `scripts/zjw` 或 `frontend` 的本地包执行，不允许裸调用可能
联网解析最新版的 `npm exec playwright`。浏览器下载使用共享缓存；国内 npm/PyPI
registry 只作为命令参数或项目级配置，不能篡改用户全局配置。

## 7. macOS 代码兼容

原生后端当前有两类确定性阻塞，必须与环境迁移一起修复：

### 7.1 文件描述符路径

`backend/app` 多处硬编码 `/proc/self/fd/<fd>`，而 macOS 没有 `/proc`。实现应集中为
单一文件描述符适配模块：Linux 优先使用 `/proc/self/fd`，macOS 使用经过实测的
`/dev/fd`；调用前后都用 `fstat` 校验同一常规文件、大小和 inode，保持现有防
TOCTOU 语义。任何库若不能可靠读取 `/dev/fd`，则通过复制后的 fd/受控流接口处理，
不能退回可被路径替换的原始文件名。

所有 PyMuPDF 检查、MinerU 文件提交、标准 PDF 验证和 ZJW 渲染共用该接口，不允许
各自再次拼接平台路径。测试必须在 Darwin 与 Linux CI 上覆盖合法 fd、关闭 fd、空
文件、替换路径和校验失败。

### 7.2 进程组

macOS 对 `killpg(pgid, 0)` 可能以 `EPERM` 表示进程组存在但当前探测不获许可。适配
逻辑把 `EPERM` 视为“存在”，把 `ESRCH` 视为“不存在”，其他错误继续抛出；终止顺序
保持 SIGTERM、有界等待、SIGKILL。测试必须证明超时、取消和父进程先退出时不会遗留
Chromium/Node 子进程。

这些修改只消除平台假设，不改变上传校验、文件大小限制、路径净化、导入状态机或
错误码。文件上传与第三方依赖变更继续执行项目安全检查，日志和测试不得泄露文件正文、
Token、数据库连接串或环境值。

## 8. 验证与完成定义

环境批次完成必须同时满足：

1. 新 worktree 在一次共享前置检查后，可由 bootstrap 完整生成三个项目依赖域；没有
   逐步暴露的隐藏前置条件。
2. Python 3.14、Node 24、npm 11 和 Playwright 1.60.0 在本机、CI 与可选应用镜像中
   一致，Python/Node 依赖由锁文件重复安装得到相同版本。
3. PostgreSQL 与 Redis 默认 Compose 健康，现有命名卷创建时间、Alembic head 和数据
   保持；停止/恢复不删除卷。
4. FastAPI、Celery worker + beat、Next.js 和 ZJW 脚本在 Mac 原生运行；API 健康、
   前端 build、Celery ping 和 Playwright Chromium smoke 全部通过。
5. 后端全量 pytest、Ruff、Alembic，前端 lint/Vitest/build 和环境脚本测试通过；Darwin
   不再因 `/proc/self/fd` 或进程组探测失败。
6. storage 从命名卷导出时源卷保留，目标文件数和总字节数一致；冲突状态不会自动覆盖。
7. README、Mac 指南和联调指南只把原生应用 + Docker 基础设施写成日常主路径；全应用
   Compose 明确标为可选集成路径，LaunchAgent 不再作为完成条件。
8. `.env`、`.env.runtime`、Token、连接串、完整容器环境和本地数据均不进入 Git、测试
   输出或验收报告。

完成环境设计实施后，主 Goal 才继续同源 API、临时 Embedding、受限组卷网导入和最终
验收。真实外部调用与 GitHub push 仍需沿用原有显式授权边界。
