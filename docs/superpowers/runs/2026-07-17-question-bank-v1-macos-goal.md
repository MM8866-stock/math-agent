# 共享题库 V1 Mac Goal 账本

## 目标

按已批准的 Mac 环境与运行闭环设计，完成 Docker Desktop + LaunchAgent
环境基线、同源 API、数据库优先的临时 Embedding、受限组卷网导入和最终验收。
设计与计划入口见 `docs/superpowers/specs/2026-07-17-question-bank-*.md` 与
`docs/superpowers/plans/2026-07-17-question-bank-*.md`。

## 当前里程碑

Mac 环境基线 Task 4 暂停在 Docker Desktop 的 Documents 文件共享授权；冻结
起点为 `4f1de0a`，隔离分支为 `codex/mac-runtime-v1`。Task 2 与 Task 3 已按
逻辑批次提交，worktree 当前无未提交实现。

## 已完成提交与验证

- `4f1de0a` 冻结基线：Docker Client/Server 29.6.1、Compose v5.3.0 可用。
- `eac0439`：建立本 Goal 账本。
- `d196a59`：运行配置 6 项单元测试、Ruff、实际初始化、`0600` 与忽略规则
  验证通过。
- `4c8254e`：稳定 Compose、后端/前端 Dockerfile 与契约测试；两个镜像均构建为
  `linux/arm64`，后端依赖 smoke、6 项 Compose 契约和 25 项鉴权回归通过。
- `dd03187`：开发覆盖、生命周期脚本、LaunchAgent 与 Mac 指南；20 项脚本测试、
  Ruff、Bash 3.2 语法、稳定/开发 Compose 展开、plist 和 ARM64 开发镜像通过。
- 后端基线：Linux Python 3.11、Node、init 环境中 Ruff 通过，670 项 pytest
  全部通过，Alembic 升级到 `0019`。
- 前端基线：Node 20 下 34 项 Vitest 全部通过，lint 与 production build 通过。

## 活跃 Agent 及职责

- `/root`：Goal 控制与当前环境批次唯一写者；仅写隔离 worktree。

## 当前真实问题

Docker Desktop 引擎可用，ARM64 镜像已经构建；但 Docker 创建
`~/Documents/project/MathAgent/.worktrees/mac-runtime-v1` 的 bind mount 会阻塞，
而 `/tmp` 挂载正常。Computer Use 只读检查确认 Mac 当前处于锁定状态，无法进入
Docker Desktop 或系统隐私设置；TCC 数据库也按 macOS 权限边界拒绝终端读取。
稳定栈、开发覆盖与 LaunchAgent 的实际启动验收必须等待操作人员解锁并授权
Docker Desktop 访问 Documents，或明确批准把运行 worktree 移出 Documents。

## 唯一下一步

操作人员解锁 Mac，并在 macOS 隐私设置与 Docker Desktop 文件共享中允许访问
Documents；随后先用有界 bind-mount 探针复核，再执行 Task 4 的稳定栈、开发覆盖、
停止恢复、卷保留与 LaunchAgent 验收。

## 后续事项

- 真实模型调用、真实组卷网 batch 与 GitHub push 均在执行前另行取得授权。
- Task 4 尚未验证稳定/开发栈启动、卷保留与 LaunchAgent 实际恢复。
