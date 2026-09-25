# 设计文档

本目录是新建独立功能设计和需求确认的统一归档入口。目录名不代表必须使用 Superpowers，普通流程生成的同类设计也放在这里。

## 按需生成与维护

- 需要需求澄清、方案比较的中大型新功能，或用户明确点名时，可按需使用 `brainstorming`；小修、补图和修改既有条款直接更新原文，不强制新建设计。
- 调用技能前确认当前会话可用并读取真实说明；未调用时不得声称文档由插件生成。可用性与流程边界遵循[项目约定](../../../AGENTS.md)。
- 新文件使用 `YYYY-MM-DD-<topic>-design.md`；正文默认简体中文 Markdown，写明日期、状态、范围、关联文档及关键版本。`topic` 可用清晰的中文或英文，同一主题保持一致。
- 设计说明目标、非目标、方案取舍、必要的接口/状态/数据流以及验收条件；按需嵌入 Mermaid 流程图，不把实施日志混作设计结论。
- 更新已有设计时保持原文件名，在文内更新修订与状态，不因修改日期另建“最新版”副本。位于 `docs/design/` 或 `docs/planning/` 的既有专题默认原位维护，迁移另行确认并更新链接。
- 新增文档后更新本索引；实施计划链接到对应设计，避免复制大段内容形成多个事实源。

## 状态约定

- `草案`：来自初始需求或历史迁移，尚未完成需求梳理。
- `待用户评审`：已完成方案比较、设计整理和自审，等待用户确认文件。
- `已批准`：用户明确批准，可以进入实施计划。
- `已实施`：对应计划已完成并通过验证。

## 当前迁移文档

- [`2026-07-11-zjw-import-dedup-robustness-design.md`](2026-07-11-zjw-import-dedup-robustness-design.md)：方向索引，失败可观测性已完成。
- [`2026-07-11-zjw-refresh-auto-match-design.md`](2026-07-11-zjw-refresh-auto-match-design.md)：待补匹配决策和前端交互原型。
- [`2026-07-11-zjw-content-dedup-research-design.md`](2026-07-11-zjw-content-dedup-research-design.md)：待开展研究设计。

## 已批准运行设计

- [`2026-07-18-question-bank-native-macos-development-design.md`](2026-07-18-question-bank-native-macos-development-design.md)：已批准的 Mac 原生 FastAPI/Celery/Next.js、Python 3.14、Node 24、项目本地依赖与 Docker PostgreSQL/Redis 环境设计。
- [`2026-07-17-question-bank-v1-macos-operational-closure-design.md`](2026-07-17-question-bank-v1-macos-operational-closure-design.md)：已批准的同源 API、模型、受限真实导入与验收设计；环境章节已由 2026-07-18 原生开发设计替代。
- [`2026-07-17-question-bank-macos-environment-design.md`](2026-07-17-question-bank-macos-environment-design.md)：已替代的全应用 Compose + LaunchAgent Mac 设计，仅供历史追溯。
- [`2026-07-17-question-bank-portable-container-runtime-design.md`](2026-07-17-question-bank-portable-container-runtime-design.md)：已替代的平台无关全容器开发设计，仅供历史追溯与保留集成实现证据。
- [`2026-07-14-question-bank-v1-operational-closure-design.md`](2026-07-14-question-bank-v1-operational-closure-design.md)：已替代的 WSL 运行设计，仅供历史追溯。

需要独立设计的功能先完成设计确认，再编制实施计划。涉及前端页面时，设计应覆盖页面原型、控件事件、界面状态、反馈文案、API 映射和测试场景；不要求给一次补图或小修重新生成整套设计。
