# 共享题库 WSL 运行运维 Implementation Plan

> **状态：已被 [Mac 环境基线计划](2026-07-17-question-bank-macos-environment.md) 替代，仅供历史追溯。**

> **For agentic workers:** Follow the approved spec and repository instructions. Use `superpowers:subagent-driven-development` for an approved large Goal, or `superpowers:executing-plans` for inline execution.

**Goal:** 在已建立 Compose 运行基线后，提供显式开发模式、非破坏性服务生命周期命令和 WSL 用户级自动恢复。

**Architecture:** `compose.dev.yml` 只覆盖应用容器的源码挂载和开发命令；统一 shell 脚本封装稳定与开发 Compose 调用；systemd 用户单元只调用稳定模式，并将容器生命周期留给 Compose 管理。

**Tech Stack:** Docker Compose v5、Bash、systemd user service、Python `unittest`。

**Approved Spec:** [`../specs/2026-07-14-question-bank-v1-operational-closure-design.md`](../specs/2026-07-14-question-bank-v1-operational-closure-design.md)

## Global Constraints

- 依赖 `2026-07-17-question-bank-runtime-compose.md` 已完成并通过其 Compose 契约测试。
- `stop`、systemd `ExecStop` 和任何验收命令不得使用 `down -v` 或删除旧环境数据。
- 稳定模式必须是默认模式；热加载只能由显式 `dev` 命令启用。
- 仅记录服务状态、端口和脱敏错误，不在文档或日志中输出 `.env.runtime` 内容。

---

### Task 1: 提供开发覆盖与服务生命周期命令

**Spec:** 第 3.2 节“稳定与热加载模式”。

**Outcome:** 操作人员可通过一组可验证命令启动稳定模式或开发模式、查看状态和日志，并在停止后保留持久化数据。

**Files:**
- Create: `compose.dev.yml`
- Create: `scripts/dev-services.sh`
- Create: `scripts/tests/test_service_scripts.py`
- Modify: `scripts/tests/test_compose_contract.py`

**Interfaces:**
- `./scripts/dev-services.sh` 支持 `start`、`dev`、`stop`、`status`、`logs` 和 `configure-model`。
- `start` 只使用 `compose.yml`；`dev` 叠加 `compose.dev.yml`；二者均先确保 `.env.runtime` 存在。
- 开发覆盖将 FastAPI 切到 `--reload`、Next.js 切到 `next dev`，并使 Celery 在源码变更后重启。

**Acceptance behavior:**
- `stop` 删除应用容器与孤儿容器但不删除命名卷。
- `logs` 默认聚焦后端、Celery 与前端，并允许传入服务名。
- Compose 契约测试验证稳定和开发模式均可解析，且开发覆盖不改变数据库或 Redis 的持久化定义。

**Focused verification:**
- RED: `python -m unittest scripts/tests/test_service_scripts.py -v`，预期脚本和覆盖文件缺失。
- GREEN: `python -m unittest scripts/tests/test_service_scripts.py scripts/tests/test_compose_contract.py -v`。
- Batch check: `bash -n scripts/dev-services.sh`，并分别运行稳定与开发 Compose 的 `config --quiet`。

**Commit:** `git commit -m "运行：提供 Compose 生命周期与开发覆盖"`

### Task 2: 安装 WSL 自动恢复并固化运行文档

**Spec:** 第 3.3、3.4 节“WSL 自动恢复、前后端地址”。

**Outcome:** WSL 用户服务可恢复稳定 Compose 栈，操作人员能从文档完成运行、日志、模型密钥替换和局域网访问排查。

**Files:**
- Create: `scripts/install-wsl-service.sh`
- Create: `docs/guides/WSL-Compose运行指南.md`
- Modify: `scripts/tests/test_service_scripts.py`
- Modify: `README.md`
- Modify: `docs/guides/前后端联调测试指南.md`

**Interfaces:**
- 安装器支持 `--print-unit`，并生成 `math-agent-compose.service`；`ExecStart` 调用 `dev-services.sh start`，`ExecStop` 调用 `dev-services.sh stop`。
- systemd 单元使用 `Restart=on-failure`；安装器显式启用用户 linger。
- 指南以 `start/dev/stop/status/logs/configure-model`、`journalctl --user` 和 `http://<WSL-IP>:3000` 为稳定操作入口。

**Acceptance behavior:**
- 脚本先生成并校验单元，再原子写入用户 systemd 目录；不要求重启 Windows 主机。
- 文档区分稳定模式和热加载模式，说明数据卷保留、密钥权限、旧容器不自动清理与局域网访问边界。
- 运行验证能证明应用容器重启后迁移记录和数据卷保持不变。

**Focused verification:**
- GREEN: `python -m unittest scripts/tests/test_service_scripts.py -v` 与 `bash -n scripts/install-wsl-service.sh`。
- Batch check: 在 WSL 执行 `./scripts/install-wsl-service.sh --print-unit`、安装器、`systemctl --user is-enabled math-agent-compose.service` 和稳定模式 health check。
- Documentation check: 校验 README 与联调指南链接均指向新指南。

**Commit:** `git commit -m "运行：补齐 WSL Compose 自动恢复与指南"`
