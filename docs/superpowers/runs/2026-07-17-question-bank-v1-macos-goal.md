# 共享题库 V1 Mac Goal 账本

## 目标

按已批准的 Mac 环境与运行闭环设计，完成 Docker Desktop + LaunchAgent
环境基线、同源 API、数据库优先的临时 Embedding、受限组卷网导入和最终验收。
设计与计划入口见 `docs/superpowers/specs/2026-07-17-question-bank-*.md` 与
`docs/superpowers/plans/2026-07-17-question-bank-*.md`。

## 当前里程碑

Mac 环境基线 Task 2 暂停在 ARM64 镜像构建；冻结起点为 `4f1de0a`，
隔离分支为 `codex/mac-runtime-v1`。Task 2 的未提交实现保留在 worktree。

## 已完成提交与验证

- `4f1de0a` 冻结基线：Docker Client/Server 29.6.1、Compose v5.3.0 可用。
- `eac0439`：建立本 Goal 账本。
- `d196a59`：运行配置 6 项单元测试、Ruff、实际初始化、`0600` 与忽略规则
  验证通过。
- 后端基线：Linux Python 3.11、Node、init 环境中 Ruff 通过，670 项 pytest
  全部通过，Alembic 升级到 `0019`。
- 前端基线：Node 20 下 34 项 Vitest 全部通过，lint 与 production build 通过。

## 活跃 Agent 及职责

- `/root`：Goal 控制与当前环境批次唯一写者；仅写隔离 worktree。

## 当前真实问题

Mac 当前锁屏，Docker 的 Keychain helper 对公共镜像拉取返回 `-25293`，
因此 Task 2 无法完成 ARM64 构建。Docker Desktop 可挂载 `/tmp`，但挂载
`~/Documents` 会使容器停在 `created`；稳定栈与开发覆盖启动前还需要由
操作人员授权 Docker Desktop 访问 Documents，或批准把运行 worktree 移出
Documents。

## 唯一下一步

操作人员解锁 Mac 并解决 Docker Desktop 的 Documents 权限后，重新执行
Task 2 的 backend/frontend 镜像构建。

## 后续事项

- 真实模型调用、真实组卷网 batch 与 GitHub push 均在执行前另行取得授权。
- 在开发覆盖验收前解决 Docker Desktop 的 Documents 目录访问权限。
