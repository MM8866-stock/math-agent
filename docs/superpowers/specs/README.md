# Superpowers 设计文档

本目录是项目需求讨论和设计确认的事实源。

## 状态约定

- `草案`：来自初始需求或历史迁移，尚未完成 brainstorming。
- `待用户评审`：已完成方案比较、设计整理和自审，等待用户确认文件。
- `已批准`：用户明确批准，可以进入 `writing-plans`。
- `已执行中`：已批准且已有实现工作，但尚未完成对应计划和全部验证。
- `已实施`：对应计划已完成并通过验证。

## 当前已批准并执行中的设计

- [`2026-09-07-model-service-hub-redesign.md`](2026-09-07-model-service-hub-redesign.md)：模型与 AI 服务中心第四版重构规格，已批准并进入执行；跨阶段状态、并行闸门和验证证据见 [实施总览](../plans/2026-09-07-model-service-hub-execution-overview.md)。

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

## 已批准工程协作设计
- [`2026-07-14-multi-agent-management-design.md`](2026-07-14-multi-agent-management-design.md)：Math Agent 轻量 Multi-agent 项目差异层；对应实施计划位于 [`../plans/2026-07-15-multi-agent-management.md`](../plans/2026-07-15-multi-agent-management.md)。
- [`2026-07-15-superpowers-ultra-fork-design.md`](2026-07-15-superpowers-ultra-fork-design.md)：已实施的通用 Superpowers Ultra Fork；对应计划与延期处置位于 [`../plans/2026-07-15-superpowers-ultra-fork.md`](../plans/2026-07-15-superpowers-ultra-fork.md)。

新功能必须使用 Superpowers `brainstorming` 生成或更新设计文档。涉及前端时，必须满足 `AGENTS.md` 中的原型与交互设计门禁。
