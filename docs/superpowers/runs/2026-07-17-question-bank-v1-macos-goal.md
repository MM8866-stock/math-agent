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

Mac 原生开发环境设计已在 `369859b` 落盘，并已由用户批准。五份当前实施计划已在
本工作树按该设计重写；旧计划继续保留为历史追溯，不能作为执行入口。下一批从环境
Task 1 的工具链契约 RED/GREEN 开始，之后按六个环境批次顺序推进。

隔离分支为 `codex/mac-runtime-v1`。既有六服务容器栈仍健康可用，并作为迁移期间的
可回退集成环境保留；当前工作树在本账本修改前无未提交变更。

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
- 后端基线：Linux Python 3.11、Node、init 环境中 Ruff 通过，670 项 pytest
  全部通过，Alembic 升级到 `0019`。
- 前端基线：Node 20 下 34 项 Vitest 全部通过，lint 与 production build 通过。
- 新版本候选证据：Python 3.14 能解析全部后端依赖，临时环境已有 619 项测试通过，
  数据库契约在正确凭据下 33 项通过；Node 24.18.0 下 34 项 Vitest 与 production
  build 通过。剩余原生 Mac 阻塞定位为 `/proc/self/fd` 与进程组权限语义。

## 活跃 Agent 及职责

- `/root`：Goal 控制与当前环境批次唯一写者；仅写隔离 worktree。
- `/root/plan_review`：只读审查当前五份计划与批准设计的一致性、链接和历史入口；不修改文件。

## 当前真实问题

当前没有新的设计阻塞。工作树中的五份计划重写仍待提交；环境实现尚未开始。既有
原生迁移阻塞（`/proc/self/fd` 与 macOS 进程组 `EPERM` 语义）已明确归入环境 Task 5，
不是继续执行旧 LaunchAgent 或全应用 Compose 的理由。Docker Desktop、容器、三个命名
卷和回退栈必须继续保留。

## 唯一下一步

提交当前五份已批准的 Mac 原生实施计划；提交后先为环境 Task 1 编写
`scripts/tests/test_toolchain_contract.py`，运行并记录预期 RED，再实现版本声明与锁定
依赖图并完成该批次验证。

## 后续事项

- 真实模型调用、真实组卷网 batch 与 GitHub push 均在执行前另行取得授权。
- 当前全应用 Compose、三个命名卷和 `.env.runtime` 在原生迁移完成前不得删除。
- 原生迁移必须先生成 `backend/.env`、安全导出 storage、准备三套项目依赖，再停止
  8000/3000 容器进程；失败时恢复旧集成栈，不重建数据库或删除卷。
- 同源 API、临时 Embedding、受限导入与最终验收计划在环境计划之后按最新拓扑复核，
  仅修改因环境职责变化而失效的接口，不扩大既有业务范围。
