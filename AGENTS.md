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

## Superpowers 启用策略

- Superpowers 在本仓库按需启用；插件的自动触发提示只作为建议，不作为硬门禁。
- 需求明确、范围较小的任务可以直接完成。存在需求不确定性、多个阶段、跨会话恢复或明确协作收益时，Agent 可以主动建议或询问是否使用 Superpowers，不设置固定门槛。
- 建议时简要说明适用的 skill 或流程、具体收益和额外成本，由用户决定。用户不启用时继续直接完成，任务范围不变时不反复询问。
- 用户明确指定某个 Superpowers skill、同意启用，或要求继续已有 Superpowers 设计、计划或 Goal 时，视为已经启用。
- 启用后完整遵循当前 Superpowers skill；本仓库不重复定义 brainstorming、planning、TDD、Review、验证、分支收尾或 Multi-agent 方法。

## 子 Agent 模型策略

- 主 Agent 根据子任务性质选择具体模型；项目级默认值只是兜底，不是固定模型矩阵。
- 有界的只读搜索、文件定位、清单整理和简单摘要优先使用 `gpt-5.6-luna`。
- 需要语义理解、依赖追踪或跨文件综合分析时使用 `gpt-5.6-terra`。
- 只有架构判断、复杂调试或关键审查确有需要时才使用 `gpt-5.6-sol`。
- 子 Agent 的推理强度不得超过 `medium`，不得显式设置为 `high`、`xhigh`、`max` 或 `ultra`。
- Agent 的职责和上下文保持稳定时维持现有模型；只有证据表明能力不足时，才在自然任务边界升级。

## 仓库事实

- 默认使用简体中文进行代码审查、评审回复、提交信息、变更总结和 Pull Request 说明。
- 未启用 Superpowers 的直接执行也按逻辑批次提交，不提交未完成或未验证的中间态。
- 工程规范入口为 `docs/engineering/standards/README.md`；涉及认证、权限、文件上传、SQL 或敏感信息时额外读取 `docs/engineering/standards/backend/security-guidelines.md`。
- 最终质量门禁以 `.github/workflows/ci.yml` 为准；联调或导入实测遵循 `docs/guides/前后端联调测试指南.md`。
- Mac 日常开发使用宿主 Python 3.14、Node 24 与项目本地依赖；
  `scripts/dev-services.sh` 只管理环境和 Docker PostgreSQL/Redis，宿主应用由 `scripts/app-services.sh` 后台管理（前台调试时可改为在独立终端手工运行）。
  可选全应用容器入口为
  `scripts/integration-services.sh`，细节见
  `docs/guides/Mac-Docker-Compose运行指南.md`。仓库不安装 LaunchAgent，也不负责
  Homebrew、Docker Desktop 许可或 macOS 系统权限。
- `.trellis/` 仅用于历史追溯，不再作为活动事实源。
