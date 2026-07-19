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

Mac 原生开发环境设计已批准，五份当前实施计划已提交并经只读 Reviewer 修正执行
闭环。环境 Task 1 至 Task 3 已完成；当前进入 Task 4：把 storage 命名卷以只读源、
幂等校验的方式导出到 `backend/storage`，保留源卷并在冲突时停止。

隔离分支为 `codex/mac-runtime-v1`。既有六服务容器栈仍作为迁移期间的可回退集成
环境保留；三个命名卷未删除或重建。Task 2 的原生依赖已完成实机 bootstrap，现有
五个容器仍健康运行；Task 3 只完成配置展开与只读 doctor/status，尚未执行真实
Compose 生命周期切换。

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
- 后端基线：Linux Python 3.11、Node、init 环境中 Ruff 通过，670 项 pytest
  全部通过，Alembic 升级到 `0019`。
- 前端基线：Node 20 下 34 项 Vitest 全部通过，lint 与 production build 通过。
- 原生 Mac 全量后端验证已有 619 项通过；剩余失败定位为计划 Task 5 负责的
  `/proc/self/fd` 与进程组 `EPERM` 语义。相同 Python 3.14 锁图在 Linux/ARM64 上
  670 项全过，证明 Task 1 依赖图本身没有回归。

## 活跃 Agent 及职责

- `/root`：Goal 控制与当前环境批次唯一写者；仅写隔离 worktree。

## 当前真实问题

当前没有设计决策阻塞。Task 4 必须把 `math-agent-storage-data` 作为只读源，只向空的
`backend/storage` 或已验证一致的目标导出；冲突、符号链接、源变化或摘要不一致都必须
停止，不能删除源卷或覆盖本机业务文件。PostgreSQL/Redis 两个卷只做 inspect，不参与
导出。Docker Desktop 的 root-owned CLI 链接仍指向旧 AppTranslocation；当前继续使用
临时无凭据 Docker 配置验证，不修改 Keychain。

## 唯一下一步

先修改 `test_runtime_storage.py`、`test_native_dev.py` 与 `test_service_scripts.py` 并确认
RED，固定只读源卷导出、空目标/已一致幂等、冲突停止、符号链接拒绝、摘要校验和
`no_data|export_required|ready|conflict` doctor 状态；测试不读取或打印真实 storage 内容。

## 后续事项

- 真实模型调用、真实组卷网 batch 与 GitHub push 均在执行前另行取得授权。
- 当前全应用 Compose、三个命名卷和 `.env.runtime` 在原生迁移完成前不得删除。
- 原生迁移必须先生成 `backend/.env`、安全导出 storage、准备三套项目依赖，再停止
  8000/3000 容器进程；失败时恢复旧集成栈，不重建数据库或删除卷。
- 同源 API、临时 Embedding、受限导入与最终验收计划在环境计划之后按最新拓扑复核，
  仅修改因环境职责变化而失效的接口，不扩大既有业务范围。
