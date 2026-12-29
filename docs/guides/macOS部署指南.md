# macOS 部署指南

Math Agent 的 Mac 日常开发采用原生 FastAPI、Celery、Next.js 和项目本地依赖；
Docker Desktop 只运行 PostgreSQL 16 + pgvector 与 Redis 7。全应用 Compose 保留为
可选集成/交付路径，不是默认开发环境。

**部署只在仓库主工作树（分支 `main`）进行，其他分支和工作树只负责开发。** 要让开发分支的
改动生效，先在主工作树把它合并进 `main`，再重新部署，见「部署与重启服务」。

## 快速准备

最低要求是 Python 3.12、Node 24 和 npm 10（doctor 按这条线判 FAIL）；推荐基线是
Python 3.14 和 npm 11，CI 与 `.python-version`、`.nvmrc` 钉住这一档，本机不要求一致。
PostgreSQL/Redis 可由 Docker、Homebrew 或已有实例提供。Playwright 1.60.0 只在
ZJW/E2E 流程中需要。仓库不会自动修改 Homebrew、npm/pip 全局配置、Docker daemon、
Keychain 或 macOS 权限。

在主工作树根目录执行：

```bash
./scripts/dev-services.sh init-env
./scripts/dev-services.sh bootstrap
./scripts/dev-services.sh doctor
```

如果 doctor 报告 `storage status: export_required`，在启动基础设施前显式运行：

```bash
./scripts/dev-services.sh export-storage
```

导出以 `math-agent-storage-data` 为只读源，只写 `backend/storage`；重复执行幂等，
冲突时停止，源卷不会删除。

storage 为 `ready` 或 `no_data` 后启动基础设施并复检：

```bash
./scripts/dev-services.sh start
./scripts/dev-services.sh doctor
```

## 部署与重启服务

部署只在**仓库主工作树**（分支 `main`）进行，`git worktree list` 的第一行就是它，本机是
`/Users/mac/Documents/project/MathAgent`。其他分支和工作树只写代码：五个进程、PostgreSQL、
Redis 与 8000 / 3000 / 8100 端口全仓库共用一套，两个工作树同时起服务会让 worker 与 beat 重复消费任务。

英语分析由 `english-worker` 单并发消费 `english_nlp`，日志为 `.runtime/logs/english-worker.log`。通用 worker 只消费 `celery`。

宿主六进程（api、worker、english-worker、beat、web、portal）由 `scripts/app-services.sh` 通过 macOS 用户级 LaunchAgent（`com.local.mathagent-app.*`，开启 `KeepAlive` 与 `RunAtLoad`）托管。portal 是学生手机端，
见 [学生手机端使用指南](学生手机端使用指南.md)。脚本按自身所在目录
推导代码位置，所以必须在主工作树里执行；`status` 输出的「代码位置」就是它实际部署的那份代码。由 `launchd` 拉起后，服务使用干净的最小环境变量（置顶 Node 24），不继承 AI 代理会话的清理标记，并在单服务异常退出后自动拉起；`stop` 会执行 `launchctl bootout` 并移除对应 plist，不会误复活。

重新部署（改完代码后最常用的动作）：

```bash
cd /Users/mac/Documents/project/MathAgent           # 主工作树
export PATH="$(brew --prefix node@24)/bin:$PATH"    # 切到硬性下界 Node 24
./scripts/dev-services.sh start                     # 基础设施 PostgreSQL/Redis，幂等
cd backend && .venv/bin/python -m alembic upgrade head && cd ..
./scripts/app-services.sh restart                   # api、worker、english-worker、beat、web、portal 全部重启
./scripts/app-services.sh status                    # 确认进程与端口
```

要部署开发分支的改动，先在主工作树合并再部署，不要切到开发工作树去起服务：

```bash
cd /Users/mac/Documents/project/MathAgent
git merge dev                                       # 目标分支；有冲突先解决再继续
```

合并后按上面的流程重新部署，并用 `app-services.sh status` 确认「当前分支」与提交是预期的那一个。

`restart` 等于 `stop` + `start`：api、web 与 portal 等到端口进入监听，两个 worker 与 beat 等进程活过启动期；
退出码非 0 表示停止或启动有一步没走完（旧进程没退，或新进程没起来），按日志定位。只重启单个服务用
`./scripts/app-services.sh restart web`（服务名 `api worker english-worker beat web portal`）。

部署后验证：

```bash
curl --fail http://127.0.0.1:8000/api/v1/health                     # {"status":"ok"}
curl --fail -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3000/imports  # 200
curl --fail http://127.0.0.1:8100/healthz                            # {"status":"ok"}
cd backend && .venv/bin/python -m celery -A app.tasks.celery_app inspect ping --timeout 8
```

日志写入 `~/.local/state/mathagent-app/logs/<服务>.log`（因 macOS TCC 不允许 `launchd`
直接打开 `~/Documents` 下的 stdout/stderr 文件），跟踪用
`./scripts/app-services.sh logs api worker english-worker beat web portal`。需要前台调试时，把脚本里的六条命令
手工运行，并统一使用 `python -m uvicorn` / `python -m celery`，避免虚拟环境迁移后包装
脚本的 shebang 指向旧路径。

### 通过 trace 定位错误

Python API 为每个请求返回 `X-Trace-ID` 和同值的 `X-Request-ID` 响应头。调用方可传入
32 位非全零十六进制 `X-Trace-ID`；未提供时兼容 `X-Request-ID`，非法值会重新生成，
合法值统一转为小写。业务错误体包含 `error.trace_id` / `error.request_id`；FastAPI
校验错误和 HTTP 错误保留原 `detail`，在顶层补上这两个字段。

API、Celery 及其应用日志保留原文本格式，末尾增加
`[trace=<编号> task=<任务编号或-> stage=<阶段或->]`。例如拿到编号后可在本地查询：

```bash
rg -F 'trace=0123456789abcdef0123456789abcdef' .runtime/logs/api.log .runtime/logs/worker.log
```

导入批次/任务、元数据分析 run、单题重生成及向量工作保存各自的 trace；同任务重试、
续跑和重启恢复使用已保存编号，独立执行产生新编号。历史空值在实际恢复时按对象补值，
没有全量回填。查询任务的 HTTP 响应头标识本次查询，请使用任务详情返回的 `trace_id`
定位历史执行，而不是把查询请求编号当作任务编号。模型调用 attempt 和审计记录也保存
trace 供关联。需要本机图形化检索时使用独立的[本机日志平台](<本机日志平台使用指南.md>)；它只采启用后命中安全允许列表的摘要，不全量导入原始日志，不提供 span 追踪或前端 trace 展示。

### Worker 导入执行租约的重启恢复

导入阶段新领取的租约会记录 `attempt_owner`（本次 worker 启动的 UUID）。本机 POSIX
worker 在 `worker_init`、执行池 fork 前持有 `.runtime/worker-leases/<UUID>` 的独占
`flock`；fork 执行子进程继承该描述符，只有最后一个持有者退出后才可证明实例已退出。
不使用 `inspect` 无响应、PID 不存在或心跳超时作为清锁依据。当前支持本机 fork 执行池，
未继承实例身份的执行器保持无 owner 的保守行为，不承诺自动释放。

- `stop/restart worker` 在发 TERM 前记录唯一实例 UUID，主进程退出后继续等待该实例的
  生命周期锁释放，再定向恢复其导入租约。子进程未退出或凭据不可验证时保留租约并返回失败。
  API/web/beat 停止路径不调用恢复器。
- 新 worker ready 和周期导入对账都补偿本工作树中已有可信死亡凭据的实例，覆盖异常退出
  及停止时数据库暂不可用。其他活实例、其他主机、取消/终态/待人工审核任务不被重置。
- 恢复在任务行锁内重新检查当前阶段、owner 与 token，替换 token 后提交，再尽力派发。
  broker 不可用时保留可恢复数据库状态，后续对账重发；重复恢复不会重复改写租约。
- 已保存的识别结果、候选题、人工内容和调用次数不清空。旧 attempt 的一次复核 `claimed`
  由现有 `recover_claim` 转为 `outcome_unknown`，仍占用一次调用额度，不重发复核。
- **不要删除、覆盖、复制或放到共享盘/NFS 上使用 `.runtime/worker-leases`**；这些文件是
  本机生命周期凭据，不是可以在 worker 存活时清理的普通 pid 文件。凭据缺失、损坏或不是普通
  文件时保守不释放；探测采用非阻塞读取，避免异常 FIFO 卡住启动/停机。当前不自动清理历史实例文件。
- 无数据库迁移。首次升级前产生的历史无 owner 租约仍按原租约过期策略处理；指定旧任务
  如需提前恢复，须另外核实执行者确已退出并经明确授权定向操作，不能全库清锁。

### Java 主后端切换（**尚未执行**）

迁移期间仓库里还有第二套后端（`backend-java/`，Spring Boot，默认 `18001`）。
**同一套前端，切换点只有 `BACKEND_INTERNAL_URL` 一个变量** ——
`frontend/next.config.ts` 的 rewrite 把 `/api/v1/:path*` 整体转给它，改回该变量即回滚。
因此这不是前端代码改动，也不需要动数据面。

**两条不能违反的前提**：

1. **`worker` 与 `beat` 必须继续运行** —— 组卷网发现、逐题 LLM、导入流水线这些保留的
   R 能力由 Python Celery 执行，Java 不消费这些任务。停掉 worker/beat 会让 R 能力整体失效。
2. **两边连同一个 PostgreSQL / Redis / 文件存储**，不为切换另起一套数据面。

完整步骤、逐项验证清单与回滚见
[J4 切换操作说明](../delivery/archive/reports/2026-10-06-J4-切换操作说明（待执行）.md)。

> **状态**：该说明**一次都没有执行过**。备份恢复判据已在专属隔离资源上跑通，
> 但停机演练与正式切换尚未执行，需取得窗口授权后由人执行。
> 在正式执行前，本指南上面的流程（Python 后端）仍然是本机实际的部署方式。

### 部署常见失败

| 现象 | 处理 |
| --- | --- |
| 报 `依赖服务未就绪：PostgreSQL(5432)` / `Redis(6379)` | 先 `./scripts/dev-services.sh start`，并确认容器 healthy |
| web 起不来，日志里 Next.js 报 Node 版本过低，或 `node: command not found` | 当前 shell 的 Node 低于 24 或 PATH 里没有 node：`export PATH="$(brew --prefix node@24)/bin:$PATH"` 后重跑。仓库没有 `.npmrc`，`engine-strict` 缺省 false，`npm install` 遇到 engines 不匹配只打印 `npm warn EBADENGINE` 并以 0 退出，`npm run dev` 更不校验 engines，所以 engines 不匹配本身不会让 web 起不来；但 doctor 的 `Node >=24` 检查会判 FAIL |
| `docker: command not found` | Docker Desktop 未启动或 CLI 软链接失效；从 `/Applications` 启动 Docker Desktop，`docker info` 应通过 |
| 端口 8000 / 3000 被占用 | 主工作树部署前这两个端口应当是空的。先 `lsof -nP -iTCP:3000 -sTCP:LISTEN -t` 取 pid，再用 `ps -o command= -p <pid>` 与 `lsof -a -p <pid> -d cwd` 确认归属；归属某个开发工作树时，到那个工作树执行 `./scripts/app-services.sh stop`，不要在主工作树靠 `stop` 的端口兜底去杀（它只按端口回收、不校验归属） |
| 开发工作树里误起了服务 | 到该工作树 `./scripts/app-services.sh stop`，确认它的 `.runtime/pids` 已空，再回主工作树 `restart`；两套 worker/beat 并存期间可能已重复消费任务，顺手查 `.runtime/logs/worker.log` |
| `backend/.venv`、`frontend/node_modules` 缺失 | 先 `./scripts/native-env.sh bootstrap`；前端在 `frontend` 下 `npm install` |
| 改完代码行为没变 | api 带 `--reload` 会自愈，worker/beat 不会：至少 `./scripts/app-services.sh restart worker beat` |
| `dev-services.sh start` 返回非 0 但容器已 healthy | 该命令末尾会跑 `native-env.sh doctor`，任一项 FAIL 就返回非 0（例如 Node 低于 24）；按 doctor 输出逐项处理即可，不必重启容器 |

结束应用用 `./scripts/app-services.sh stop`；基础设施使用 `./scripts/dev-services.sh stop`，
不得执行 `docker compose down -v`。

## 初始化题目向量模型

`./scripts/dev-services.sh doctor` 会显示 `model readiness:` 类别。空库首次运行为
`bootstrap-required`，不阻塞无关页面，但导入前必须先在 `backend/.env` 填好
`SILICONFLOW_API_KEY`，再在后端原生 venv 中显式初始化：

```bash
cd backend
source .venv/bin/activate
python -m app.cli model-status                     # 只读查看状态
python -m app.cli configure-model                  # 空库创建并激活 1024 维临时绑定
python -m app.cli configure-model --replace-temporary-key  # 仅替换临时 provider 密钥
```

`configure-model` 幂等：已有 active 绑定时零写入零网络零密钥替换。重跑不会停止
PostgreSQL/Redis/前端，也不删除卷；密钥替换必须显式执行，绝不作为 `start` 或
bootstrap 的隐式副作用。若库中已有正式题却无 active 绑定，命令返回
`rebuild-required`，此时应走 `/settings/models` 的重建流程而非临时初始化。

## 登录启动与集成路径

Docker Engine 的登录启动由 Docker Desktop 自身设置。应用六进程由 `scripts/app-services.sh`
写入用户级 LaunchAgent（`~/Library/LaunchAgents/com.local.mathagent-app.<服务>.plist`），
托管日志位于 `~/.local/state/mathagent-app/logs/`，执行 `stop` 时卸载并删除对应 plist。
若某个运行时（例如 Homebrew `node@24`）访问 `~/Documents` 下的代码目录被 macOS TCC 拒绝
（日志出现 `EPERM` / `uv_cwd`），在“系统设置 → 隐私与安全性 → 完全磁盘访问权限”中授权对应
运行时二进制后重新执行 `restart` 即可。

需要验证完整容器交付拓扑时使用：

```bash
./scripts/integration-services.sh start
./scripts/integration-services.sh status
./scripts/integration-services.sh stop
```

完整配置、依赖归属、回退和排错见
[Mac 原生开发与 Docker 基础设施运行指南](./Mac-Docker-Compose运行指南.md)。真实
MinerU、模型和组卷网调用需要单独配置与授权，不属于环境启动检查。
