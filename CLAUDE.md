# Math Agent - Claude Code 适配说明

跨工具协作政策以根目录 `AGENTS.md` 为唯一事实源。本文件只说明 Claude Code 的加载顺序和能力边界，不另设 Superpowers、Goal、测试或审查流程。

## 新会话加载顺序

1. 读取 `AGENTS.md`。
2. 按改动范围读取 `docs/engineering/standards/README.md` 及后端、前端或跨层规范。
3. 涉及历史决策或已知教训时读取 `docs/decisions/` 与 `docs/教训账本.md`。
4. 继续已有任务时读取对应的已批准设计、实施计划和最近提交。
5. 已启用 Multi-agent 或 Goal 时，再读取 `docs/engineering/agent-management/README.md` 与对应的 `docs/superpowers/runs/<goal>.md`。

## Claude Code 能力边界

- `.claude/agents/` 只提供可选职责模板，不自动创建固定队伍。
- Agent 模型继承当前 Claude Code 会话配置，项目不增加额外模型路由。
- 子 Agent 不再派生 Agent，也不推送、合并或宣布任务完成。
- 已有实现上下文健康时优先复用；不可复用时只重建当前职责上下文，不重做已有提交和验证覆盖的批次。
- Claude Code Agent 不可用时由当前 Supervisor 继续，不把工具故障标记为项目阻塞。

## 历史说明

`.trellis/` 是 2026-07-11 以前的任务、工作流和会话档案，仅在追溯历史时读取。不要运行 Trellis task、hook、agent 或 skill，也不要把新的设计、计划或规范写回 `.trellis/`。
