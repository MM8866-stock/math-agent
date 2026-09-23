# Math Agent 项目协作说明

## 部署与重启服务（先看这里）

宿主四进程（api、worker、beat、web）由 `scripts/app-services.sh` 后台管理，`restart` 只重启应用进程、不跑数据库迁移。

想要部署服务，推荐以下命令：

```bash
export PATH="$(brew --prefix node@24)/bin:$PATH"   # 推荐基线 Node 24（最低 20.9.0）
./scripts/dev-services.sh start                    # PostgreSQL/Redis，幂等
cd backend && .venv/bin/python -m alembic upgrade head && cd ..   # 有新迁移时必须
./scripts/app-services.sh restart                  # 应用四进程
./scripts/app-services.sh status                   # 部署后确认
```

- 验证：`curl --fail http://127.0.0.1:8000/api/v1/health` 返回 `{"status":"ok"}`，`curl --fail -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3000/imports` 返回 200。
- 日志在 `.runtime/logs/<服务>.log`；单服务重启与常见失败排查见 `docs/guides/macOS部署指南.md` 的「部署与重启服务」。


## 开发方式

- 默认快速迭代：一次会话交付一个能实际点开使用的纵向切片，从界面直通数据库，不拆子任务。
- 开工前先对齐范围：需求不清时先问清目标与边界，不靠猜测直接动手。
- 确实卡住时用系统化排查：先定位根因再改，不做反复的局部试错。
- 跨会话的大改动先写下计划（文件、接口、验证命令、提交边界），便于中断后恢复。
- 用户明确要求某种流程或要求继续已有计划时，按其要求执行。

## 仓库事实

- 默认使用简体中文进行代码审查、评审回复、提交信息、变更总结和 Pull Request 说明。
- 按逻辑批次提交，不提交未完成的中间态。
- 工程规范入口为 `docs/engineering/standards/README.md`；涉及认证、权限、文件上传、SQL 或敏感信息时额外读取 `docs/engineering/standards/backend/security-guidelines.md`。
- CI 门禁见 `.github/workflows/ci.yml`；
  联调或导入实测遵循 `docs/guides/前后端联调测试指南.md`。

- 开发工作树默认只写代码并做类型检查与 lint，不起服务。确实需要在开发工作树手工试用时，先在主
  工作树 `./scripts/app-services.sh stop`，用完再回主工作树重新部署，避免两套服务共用同一套
  PostgreSQL / Redis。
  可选全应用容器入口为 `scripts/integration-services.sh`，细节见
  `docs/guides/Mac-Docker-Compose运行指南.md`。仓库不安装 LaunchAgent，也不负责
  Homebrew、Docker Desktop 许可或 macOS 系统权限。

## 前端开发补充约定

- Next.js 的 API、约定和目录结构会随版本变化。编写前端代码前，先阅读 `frontend/node_modules/next/dist/docs/` 中与改动相关的指南，并遵循其中的弃用提示。
- 在 frontend 目录及其子目录工作时，每完成一个可独立验收的小任务，必须立即提交一次本地 `git commit`，再继续下一个小任务；除非用户明确豁免，否则遵循本文件的其他协作和提交约定。
