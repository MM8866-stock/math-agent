# Math Agent — Claude Code 主控规则

本项目开发主线是 **Superpowers**。跨工具通用要求以 `AGENTS.md` 为准，本文件只说明 Claude Code 会话需要优先加载的项目资料。

## 新会话启动必读

1. 读取 `AGENTS.md`，确认 Superpowers 流程、语言、提交和质量门禁。
2. 读取 `docs/engineering/standards/README.md`，再按改动范围加载后端或前端规范。
3. 涉及历史决策或踩坑时读取 `docs/decisions/` 与 `docs/教训账本.md`。
4. 若任务已有 Superpowers 设计或计划，读取 `docs/superpowers/specs/` 与 `docs/superpowers/plans/` 中对应文件。
5. 若已启用 Goal，读取 `docs/superpowers/runs/` 中对应 Project Goal 账本。

## 开发流程

- 新功能、行为变化和页面设计先使用 Superpowers `brainstorming`，在用户批准设计前不得实现。
- 前端任务必须提供原型、交互事件、状态和 API 映射，具体要求见 `AGENTS.md`。
- 设计批准后使用 `writing-plans`，实现时按任务特点选择 `subagent-driven-development` 或 `executing-plans`。
- 功能和 bug 修复默认走 `test-driven-development`。
- 完成前执行 `verification-before-completion`，提交或合并前执行代码审查。

## Goal 启动与恢复

- 普通任务直接完成；大型任务只询问一次是否启用 Goal + SDD，没有已批准设计和当前实施计划时不得进入实现。
- 若已启用 Goal，新会话或跨工具恢复时依次读取已批准设计、当前实施计划、`docs/superpowers/runs/` 中对应 Goal 账本、`git status` 和最近提交。
- 已有实现上下文健康时优先复用；不可复用时只重建当前职责上下文，不重做已有提交和验证覆盖的批次。
- `.claude/agents/` 仅提供可选职责模板；日常使用一至两个、最多三个活跃子 Agent，子 Agent 不再派生 Agent。
- 具体模型继承当前 Claude Code 会话配置，项目不增加额外路由规则。
- Claude Code Agent 不可用时由当前 Supervisor 直接接管，不把工具故障标记为项目阻塞。

## 工程与安全规范

- 后端规范：`docs/engineering/standards/backend/index.md`
- 前端规范：`docs/engineering/standards/frontend/index.md`
- 跨层指南：`docs/engineering/standards/guides/index.md`
- 安全清单：`docs/engineering/standards/backend/security-guidelines.md`

质量门禁和本地服务启动方式以 `AGENTS.md` 为准。

## 历史说明

`.trellis/` 是 2026-07-11 以前的任务、工作流和会话档案，仅在追溯历史时读取。不要运行 Trellis task、hook、agent 或 skill，也不要把新的设计、计划或规范写回 `.trellis/`。
