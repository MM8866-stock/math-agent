# Math Agent 项目协作说明

## 部署与重启服务（先看这里）

宿主四进程（api、worker、beat、web）由 `scripts/app-services.sh` 后台管理，`restart` 只重启应用进程、不跑数据库迁移；脚本按自身所在目录推导代码位置，在哪个工作树执行就部署哪个工作树的代码。

```bash
export PATH="$(brew --prefix node@24)/bin:$PATH"   # 前端需要 Node 24
./scripts/dev-services.sh start                    # PostgreSQL/Redis，幂等
cd backend && .venv/bin/python -m alembic upgrade head && cd ..   # 有新迁移时必须
./scripts/app-services.sh restart                  # 应用四进程
./scripts/app-services.sh status                   # 部署后确认
```

- 验证：`curl --fail http://127.0.0.1:8000/api/v1/health` 返回 `{"status":"ok"}`，`http://127.0.0.1:3000/imports` 返回 200。
- 日志在 `.runtime/logs/<服务>.log`；单服务重启与常见失败排查见 `docs/guides/macOS部署指南.md` 的「部署与重启服务」。

## 开发方式

- 默认快速迭代：一次会话交付一个能实际点开使用的纵向切片，从界面直通数据库，不拆子任务。
- 默认不写测试、不跑测试。`dev` 分支已移除全部自动化测试，验证方式是类型检查、lint 与手工试用。
- 默认不使用 TDD 与子 Agent 驱动开发（test-driven-development、subagent-driven-development、
  dispatching-parallel-agents、using-git-worktrees、requesting-code-review），也不主动建议启用。
- 仍可按需使用的 Superpowers skill：brainstorming（开工前对齐范围）、
  systematic-debugging（确实卡住时）、writing-plans（跨会话的大改动）。
- 用户明确指定某个 skill、同意启用，或要求继续已有计划时视为启用，此时完整遵循该 skill。

## 子 Agent 模型策略

- 主 Agent 根据子任务性质选择具体模型；项目级默认值只是兜底，不是固定模型矩阵。
- 有界的只读搜索、文件定位、清单整理和简单摘要优先使用 `gpt-5.6-luna`。
- 需要语义理解、依赖追踪或跨文件综合分析时使用 `gpt-5.6-terra`。
- 只有架构判断、复杂调试或关键审查确有需要时才使用 `gpt-5.6-sol`。
- 子 Agent 的推理强度不得超过 `medium`，不得显式设置为 `high`、`xhigh`、`max` 或 `ultra`。
- Agent 的职责和上下文保持稳定时维持现有模型；只有证据表明能力不足时，才在自然任务边界升级。

## 仓库事实

- 默认使用简体中文进行代码审查、评审回复、提交信息、变更总结和 Pull Request 说明。
- 按逻辑批次提交，不提交未完成的中间态。
- 工程规范入口为 `docs/engineering/standards/README.md`；涉及认证、权限、文件上传、SQL 或敏感信息时额外读取 `docs/engineering/standards/backend/security-guidelines.md`。
- CI 门禁见 `.github/workflows/ci.yml`（`dev` 分支只保留 lint、Alembic 迁移校验与前端 build，无测试门禁）；
  联调或导入实测遵循 `docs/guides/前后端联调测试指南.md`。
- 环境不做不必要的硬性限制，能跑起来即可：Python 3.12+；Node.js 使用 Next.js 支持的
  20.19–20.x、22.12–22.x 或 24+，npm 使用对应版本。PostgreSQL 与 Redis 用 Docker、
  Homebrew 或已有实例都行，连接信息以 `backend/.env` 为准。`scripts/dev-services.sh`、
  `scripts/native-env.sh` 与 `scripts/app-services.sh` 都是便捷入口而非唯一路径；版本诊断
  失败时可以根据具体原因直接手工启动服务与应用。
  可选全应用容器入口为 `scripts/integration-services.sh`，细节见
  `docs/guides/Mac-Docker-Compose运行指南.md`。仓库不安装 LaunchAgent，也不负责
  Homebrew、Docker Desktop 许可或 macOS 系统权限。
- `.trellis/` 仅用于历史追溯，不再作为活动事实源。
