# 共享题库 V1 Mac Goal 账本

## 目标

按最新批准方向完成 Mac 本机共享题库 V1：日常开发使用 Mac 原生 FastAPI、Celery、
Next.js 与项目本地依赖，Docker Desktop 只提供 PostgreSQL/Redis；随后完成同源 API、
数据库优先的临时 Embedding、受限组卷网导入和最终验收。真实外部调用与 GitHub push
仍只在用户届时明确授权后执行。

当前环境事实源为
`docs/superpowers/specs/2026-07-18-question-bank-native-macos-development-design.md`；
2026-07-17 的全应用 Compose 与 LaunchAgent 环境设计/计划已与最新方向冲突，只作为
历史和可选集成资产追溯，不能继续作为日常环境实施入口。

## 当前里程碑

本地验收门禁与发布准备已完成：新增 `repository_preflight`、scripts/前端/后端聚焦与
全量自动化门禁通过（测试环境需 `AUTH_BYPASS_FOR_TEST=0` 并从 Settings 注入
`POSTGRES_*`）。真实模型、真实组卷网仍待授权；用户已授权当前分支普通 push。

Mac 原生开发环境 Task 1 至 Task 6 已完成独立验收：日常路径固定为 Mac 原生
FastAPI/Celery/Next.js、项目本地依赖和 Docker PostgreSQL/Redis；六服务 Compose
只保留为显式 integration/回退路径，仓库 LaunchAgent 已退出当前方案。

同源 API 里程碑（计划 Task 1）已完成并提交 `47dad3f`：浏览器统一走 Next.js 同源
`/api/v1` rewrite，内部后端目标只在 server 侧构建期读取。

数据库优先临时 Embedding bootstrap 里程碑（两个 Task）已完成并提交 `6a8c3e8`、
`74bb508`：新增 runtime_model 服务与首个 app/cli，doctor 接入脱敏 model-status 四态
检查，联调/部署指南补充显式 configure-model 操作。

受限组卷网导入里程碑（三个 Task）已完成并提交 `c553018`、`bae0c62`、`611bfcd`：
批次策略冻结到 batch/审计；发现 worker 两页/三张上限与提交后派发；标准 PDF 阶段
按 job 快照限速详情，401/403/429/超时/登录验证码 HTML 映射为不可重试错误并暂停
父 batch。全部测试注入 fetch/sleeper/随机等待，未请求真实组卷网。

隔离分支为 `codex/mac-runtime-v1`。三个命名卷未删除或重建，默认 `db,redis` 健康，
Alembic 为 `0019_provider_revisions (head)`，storage 为 `ready`。

## 已完成提交与验证

- `4f1de0a` 冻结基线：Docker Client/Server 29.6.1、Compose v5.3.0 可用。
- `eac0439`：建立本 Goal 账本。
- `d196a59`：运行配置 6 项单元测试、Ruff、实际初始化、`0600` 与忽略规则
  验证通过。
- `4c8254e`：稳定 Compose、后端/前端 Dockerfile 与契约测试；两个镜像均构建为
  `linux/arm64`，后端依赖 smoke、6 项 Compose 契约和 25 项鉴权回归通过。
- `dd03187`：开发覆盖、生命周期脚本、LaunchAgent 与 Mac 指南；20 项脚本测试、
  Ruff、Bash 3.2 语法、稳定/开发 Compose 展开、plist 和 ARM64 开发镜像通过。
- `65f1ea5`：容器化运行配置与聚合 doctor；相关环境/脚本测试通过。
- `ec7163d`：镜像内统一 `/workspace` 布局、三个数据卷和 Compose Watch；39 项环境
  测试、两份 Compose 配置、镜像构建、健康栈、Alembic `0019`、Watch 同步/删除和
  回环端口验证通过。
- `369859b`：写入 Python 3.14、Node 24 LTS、Playwright 1.60.0、项目本地依赖、
  Docker 基础设施与 macOS 文件描述符/进程组兼容的新设计；旧环境设计已标为历史。
- `722df5d`：按批准设计重写五份 Mac 原生实施计划并更新索引/账本。
- `a00dc40`：补齐 `init-env`、宿主 Node 24、失败传播、原生进程顺序与模型状态契约。
- `6483470`：关闭稳定 venv、秘密迁移、Next 构建期 rewrite、冷启动顺序、命令边界、
  发布检查和 Goal 恢复状态七项计划阻塞；原 Reviewer 逐项复核通过。
- `e0ebd1d`：固定 Python 3.14、Node 24/npm 11、Playwright 1.60.0、Python/Node 锁图、
  CI 与集成镜像基线。13 项工具链/Compose 契约、Python 3.14 锁安装、Linux/ARM64
  Ruff 与 670 项 pytest、Node 24 lint/34 项 Vitest/build、两个镜像版本 smoke 和 Mac
  Chromium 启动均通过。
- `62c3b16`：建立显式 `init-env`、有限超时的聚合 doctor、稳定锁哈希
  venv 与两个 Node 依赖域的统一原子 bootstrap，并补齐 Settings/鉴权配置契约。62 项
  scripts 回归、29 项鉴权、Ruff、Linux/ARM64 Python 3.14 下 674 项 pytest，以及 Mac
  实机 bootstrap/20 项 doctor 全部通过；三个卷创建时间和五个健康容器状态未变化。
- Task 2 只读初审定位的子进程超时、损坏锁聚合、`init-env` 动作提示与无源幂等问题
  均以聚焦 RED/GREEN 修复；额外覆盖部分 venv 创建失败后的清理与旧依赖保留。
- 环境 Task 3（本提交）：默认 Compose 精确收敛为 `db,redis`，原六服务与 Watch
  迁入 integration 文件；默认生命周期按服务限定且不使用 `--remove-orphans`，旧仓库
  LaunchAgent 入口删除。13 项 Compose/脚本契约、54 项 scripts 回归、Ruff、Bash
  语法、两份真实 Compose 展开、默认 20 项 doctor/status 与 integration 7 项 doctor
  均通过；验证过程未调用 `up/down/stop`，现有容器与卷未变。
- 环境 Task 4（本提交）：新增基于路径与内容摘要的 volume-to-host 显式导出、原生
  marker、四态 doctor 和默认 `start` 门禁；源卷只读挂载，目标使用当前 Mac 用户，
  发布不覆盖复制期间出现的本机文件。41 项聚焦测试与 64 项 scripts 回归、Ruff、
  Bash 语法、两份 Compose 展开、秘密扫描及 Docker bind fixture 通过；真实导出连续
  两次返回 `already_exported files=0 bytes=0`，doctor 20/20 且 storage 为 `ready`。
  三个卷创建时间、五个健康容器、`.env.runtime` 哈希和 `0600` 权限保持，数据库内
  Alembic 仍为 `0019_provider_revisions`；未调用 `up/down/stop`。
- 环境 Task 5（本提交）：新增统一 `file_descriptors` 适配，Darwin 使用 `/dev/fd`、
  Linux 使用 `/proc/self/fd`，调用前后校验普通文件的 device/inode/size；文件上传、
  MinerU、标准 PDF、ZJW Renderer 均移除分散平台路径，进程组探测固定 `EPERM=True`、
  `ESRCH=False` 并回收已退出 leader。Mac 串行受影响测试 98 项、Linux/ARM64 fd/
  Renderer 15 项、全 app Ruff、编译检查和服务路径扫描通过；实际 timeout/cancel
  子树无残留。全量 pytest 曾有 664 项通过，但其余运行受现有测试库 fixture 并发
  `TRUNCATE` 锁竞争影响，未把该不稳定门禁计为 Task 5 通过。
- 环境 Task 6（本提交）：Alembic 默认入口改为安全读取项目 Settings，同时保留显式
  测试 URL；Mac 原生 Uvicorn、Celery worker + beat、Next.js 与 Chromium smoke
  通过，integration 六服务回退和恢复默认 `db,redis` 通过。scripts 66 项、后端按
  文件隔离串行的 683 项 pytest、Ruff、前端 lint/34 项 Vitest/build、Compose 展开与
  Doctor 20/20 通过；三卷创建时间、两份 env 哈希、Alembic head 和 storage 摘要保持。
  README、AGENTS、三份活动指南和历史计划状态已对齐当前原生入口；验收未提交真实
  外部请求或执行 GitHub push。
- 后端基线：Linux Python 3.11、Node、init 环境中 Ruff 通过，670 项 pytest
  全部通过，Alembic 升级到 `0019`。
- 前端基线：Node 20 下 34 项 Vitest 全部通过，lint 与 production build 通过。
- `386f6a5`：加固 Mac 原生文件与进程语义并补平台 CI（承接上个会话未提交的
  Task 5/6 后续硬化）。MinerU 上传改用可重复 fd `content_factory` 重试从偏移 0
  重读、`iter_fd_chunks` 快照读取、`paper_renderer` 进程组 `finally` 兜底清理、
  `runtime_storage` 发布身份幂等、`native_dev` 收紧连接串/凭据校验、`dev-services
  start` 追加 native doctor 门禁、新增 macOS CI 作业。72 项后端受影响测试、58 项
  scripts 契约、backend/scripts Ruff 全过。
- `47dad3f`：同源 API Task 1。新增 `frontend/src/lib/api/runtime.ts`（浏览器固定
  `/api/v1`、server-only 归一化后端目标），`next.config.ts` server-only rewrite，
  axios client 改同源基址，vitest jsdom URL 固定 `localhost:3000`，八个测试文件与
  e2e mock 迁移到同源入口，`Dockerfile` builder 接受 `BACKEND_INTERNAL_URL` build
  arg，`compose.integration` 将后端内部目标改为 build arg，补 runtime-routing 单测
  与 compose 契约断言。runtime-routing RED→GREEN，Node 24 下 39 项 Vitest、lint、
  production build、compose 契约 5 项全过；`.next` server routes-manifest 含
  `http://127.0.0.1:8000/api/v1`，浏览器 `.next/static` 无 `backend:8000`/
  `127.0.0.1:8000`/`NEXT_PUBLIC_API_BASE_URL`。
- 原生 Mac 全量后端验证已有 619 项通过；剩余失败定位为计划 Task 5 负责的
  `/proc/self/fd` 与进程组 `EPERM` 语义。相同 Python 3.14 锁图在 Linux/ARM64 上
  670 项全过，证明 Task 1 依赖图本身没有回归。
- `c553018`：受限导入 Task 1。`ZjwBatchRequest` 冻结两页/三张/10–20 秒策略，
  `create_zjw_batch` 持久化 limits 与 source_request_policy，审计 evidence 与
  payload 快照一致；越界与未知字段 422。
- `bae0c62`：受限导入 Task 2。发现 worker 从 batch 快照恢复策略，最多两页/三张
  新试卷；事务成功后才派发 `created_job_ids`；403/429/限制页/超时/重复页暂停且
  不自动恢复。
- `611bfcd`：受限导入 Task 3。`prepare_standard_pdf` 注入 sleeper/random_wait，
  仅首次抓取 source HTML 前按 job 快照等待；复用缓存 HTML 不等待不联网；401/
  403/429/超时/登录验证码 HTML 映射为 `ZJW_ACCESS_RESTRICTED`（retryable=false）
  并暂停父 batch、递增 restricted_count、写脱敏审计。聚焦验证：
  `tests/test_prepare_pdf_stage.py` + `tests/test_zjw_collector.py` +
  `tests/test_security.py` 共 59 项通过，Ruff 通过；未请求真实组卷网。
- 本地验收（本提交）：新增 `repository_preflight`；scripts 84、preflight PASS、
  Compose config PASS、前端 lint/39 Vitest/build PASS、后端 Ruff、聚焦 112、全量
  **714 pytest** 通过（`AUTH_BYPASS_FOR_TEST=0` + Settings 注入 `POSTGRES_*`）；
  修复 embedding snapshot 对 `_persist_zjw_paper` 新返回值的断言。未做真实模型/
  组卷网；用户授权普通 push。

## 活跃 Agent 及职责

- `/root`：Goal 控制与当前环境批次唯一写者；仅写隔离 worktree。

## 当前真实问题

本地门禁已通过。真实模型与真实组卷网仍需授权。本会话 doctor 因 Docker CLI 套接字
权限无法完整 PASS，但 PostgreSQL/Redis 端口监听与 Settings 连接可用；Playwright
e2e 受本机网络/浏览器探测限制未作为证据。

前端本机验证的两个环境约束（非代码缺陷，需照此执行）：

- 本机默认 `node` 为 v26，会触发内置实验性 `localStorage` 覆盖 jsdom，导致
  Vitest 报 `localStorage undefined`。前端 lint/test/build 必须用符合 `.node-version`
  的 Node 24：`export PATH="/opt/homebrew/opt/node@24/bin:$PATH"`。
- Playwright e2e 在本沙箱无法启动：`os.networkInterfaces()` 触发
  `uv_interface_addresses returned Unknown system error 1`，`next dev` 无法监听；
  改用 standalone production server（`HOSTNAME=127.0.0.1 node .next/standalone/
  server.js`）可服务页面，但 Playwright 的 host-platform 探测仍错误解析为
  `mac-x64`，找不到已装的 `mac-arm64` 浏览器。e2e 只能在具备正常网络/浏览器的机器
  或 CI 上执行；同源行为已由构建产物、routes-manifest、静态 chunk 扫描和 39 项
  Vitest 覆盖验证。

## 唯一下一步

本地提交已完成（`a8d5a98`）。普通 push 因本会话无 GitHub HTTPS 凭据且 SSH
公钥未授权失败；请在本机终端执行：

`git -C .worktrees/mac-runtime-v1 push -u origin codex/mac-runtime-v1`

（禁止 force）。成功后若需合并 main 或真实模型/组卷网验收，再另取指令。

## 后续事项

- 真实模型调用、真实组卷网 batch 均在执行前另行取得授权。
- 可选全应用 Compose、三个命名卷和 `.env.runtime` 继续保留；任何常规命令都不得
  `down -v`、删除卷或输出秘密。
- 后端全量 pytest 在 Mac 上需要串行隔离 `questionbank_test` 的清理事务；并发后台
  fixture 会造成 `TRUNCATE` deadlock；继续使用按测试文件隔离的串行门禁，不得连接
  或清理 `questionbank` 业务库。迁移契约测试需注入与 Settings 一致的 `POSTGRES_*`。
- 同源 API、临时 Embedding、受限导入与最终验收按五份当前计划顺序执行，只修改因
  环境职责变化而失效的接口，不扩大既有业务范围。
