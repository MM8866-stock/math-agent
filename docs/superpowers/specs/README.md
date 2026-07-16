# Superpowers 设计文档

本目录是项目需求讨论和设计确认的事实源。

## 状态约定

- `草案`：来自初始需求或历史迁移，尚未完成 brainstorming。
- `待用户评审`：已完成方案比较、设计整理和自审，等待用户确认文件。
- `已批准`：用户明确批准，可以进入 `writing-plans`。
- `已实施`：对应计划已完成并通过验证。

## 当前迁移文档

- [`2026-07-11-zjw-import-dedup-robustness-design.md`](2026-07-11-zjw-import-dedup-robustness-design.md)：方向索引，失败可观测性已完成。
- [`2026-07-11-zjw-refresh-auto-match-design.md`](2026-07-11-zjw-refresh-auto-match-design.md)：待补匹配决策和前端交互原型。
- [`2026-07-11-zjw-content-dedup-research-design.md`](2026-07-11-zjw-content-dedup-research-design.md)：待开展研究设计。

## 已批准运行设计

- [`2026-07-17-question-bank-macos-environment-design.md`](2026-07-17-question-bank-macos-environment-design.md)：已批准的 Mac Docker Desktop、Compose、LaunchAgent、运行密钥与运维环境基线；不修改应用业务代码。
- [`2026-07-17-question-bank-v1-macos-operational-closure-design.md`](2026-07-17-question-bank-v1-macos-operational-closure-design.md)：已批准的 Mac 应用接入、模型、受限真实导入与验收设计；依赖 Mac 环境基线完成后再生成实施计划。
- [`2026-07-14-question-bank-v1-operational-closure-design.md`](2026-07-14-question-bank-v1-operational-closure-design.md)：已替代的 WSL 运行设计，仅供历史追溯。

## 已批准工程协作设计
- [`2026-07-14-multi-agent-management-design.md`](2026-07-14-multi-agent-management-design.md)：Math Agent 轻量 Multi-agent 项目差异层；对应实施计划位于 [`../plans/2026-07-15-multi-agent-management.md`](../plans/2026-07-15-multi-agent-management.md)。
- [`2026-07-15-superpowers-ultra-fork-design.md`](2026-07-15-superpowers-ultra-fork-design.md)：已实施的通用 Superpowers Ultra Fork；对应计划与延期处置位于 [`../plans/2026-07-15-superpowers-ultra-fork.md`](../plans/2026-07-15-superpowers-ultra-fork.md)。

新功能必须使用 Superpowers `brainstorming` 生成或更新设计文档。涉及前端时，必须满足 `AGENTS.md` 中的原型与交互设计门禁。
