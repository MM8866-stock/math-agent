# Math Agent - Claude Code 适配说明

- 跨工具项目规则以根目录 `AGENTS.md` 为唯一事实源。
- `.claude/agents/` 只映射可选角色与工具权限，不定义工作流。
- Agent 模型继承当前 Claude Code 会话配置，项目不增加额外模型路由。
- 工作方法由用户选择和当前启用的 Superpowers skill 决定。
