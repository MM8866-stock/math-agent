# Math Agent 项目协作说明

## Superpowers 启用策略

- Superpowers 在本仓库按需启用；插件的自动触发提示只作为建议，不作为硬门禁。
- 需求明确、范围较小的任务可以直接完成。存在需求不确定性、多个阶段、跨会话恢复或明确协作收益时，Agent 可以主动建议或询问是否使用 Superpowers，不设置固定门槛。
- 建议时简要说明适用的 skill 或流程、具体收益和额外成本，由用户决定。用户不启用时继续直接完成，任务范围不变时不反复询问。
- 用户明确指定某个 Superpowers skill、同意启用，或要求继续已有 Superpowers 设计、计划或 Goal 时，视为已经启用。
- 启用后完整遵循当前 Superpowers skill；本仓库不重复定义 brainstorming、planning、TDD、Review、验证、分支收尾或 Multi-agent 方法。

## 仓库事实

- 默认使用简体中文进行代码审查、评审回复、提交信息、变更总结和 Pull Request 说明。
- 未启用 Superpowers 的直接执行也按逻辑批次提交，不提交未完成或未验证的中间态。
- 工程规范入口为 `docs/engineering/standards/README.md`；涉及认证、权限、文件上传、SQL 或敏感信息时额外读取 `docs/engineering/standards/backend/security-guidelines.md`。
- 最终质量门禁以 `.github/workflows/ci.yml` 为准；联调或导入实测遵循 `docs/guides/前后端联调测试指南.md`。
- Mac 日常开发使用宿主 Python 3.14、Node 24 与项目本地依赖；
  `scripts/dev-services.sh` 只管理环境和 Docker PostgreSQL/Redis。
  需要一键拉起全栈时使用 `scripts/start-all-services.sh`
  （基础设施 + API + Celery + 前端，日志与 pid 在 `.runtime/`）；
  也可继续在独立终端手工跑应用。可选全应用容器入口为
  `scripts/integration-services.sh`，细节见
  `docs/guides/Mac-Docker-Compose运行指南.md`。仓库不安装 LaunchAgent，也不负责
  Homebrew、Docker Desktop 许可或 macOS 系统权限。
- `.trellis/` 仅用于历史追溯，不再作为活动事实源。
