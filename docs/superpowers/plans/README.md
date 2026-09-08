# Superpowers 实施计划

本目录保存经用户批准设计对应的实施计划。实施计划必须由 Superpowers writing-plans 生成，包含精确文件路径、接口、测试、验证命令和提交边界。设计未批准前，不得在此创建实施计划。

## 当前执行中的工程计划

- 模型与 AI 服务中心（2026-09-07，第四版设计已批准，执行中）：
  - [2026-09-07-model-service-hub-execution-overview.md](2026-09-07-model-service-hub-execution-overview.md)：项目级唯一导航入口，记录状态、提交证据、依赖闸门与并行轨道；未提交工作树改动不视为完成。
  - 对应 [设计规格](../specs/2026-09-07-model-service-hub-redesign.md)。
  - [2026-09-07-model-service-hub-foundation.md](2026-09-07-model-service-hub-foundation.md)：A1–A10，一致性、安全出站、持久预算与向量沙盒。
  - [2026-09-07-model-service-hub-llm.md](2026-09-07-model-service-hub-llm.md)：B1–B9，LLM 纳管、显式可选正式切题、生产预算与安全沙盒；默认规则、失败不自动切策略。
  - [2026-09-07-model-service-hub-observability.md](2026-09-07-model-service-hub-observability.md)：C1–C2，调用指标、保留期维护与审计大盘。
- [2026-07-15-multi-agent-management.md](2026-07-15-multi-agent-management.md)：Math Agent 轻量 Multi-agent 项目适配，对应已批准设计 [2026-07-14-multi-agent-management-design.md](../specs/2026-07-14-multi-agent-management-design.md)。
- [2026-07-15-superpowers-ultra-fork.md](2026-07-15-superpowers-ultra-fork.md)：已完成的通用 Superpowers Ultra Fork；三类环境验收由用户明确接受为非阻塞延期，对应设计为 [2026-07-15-superpowers-ultra-fork-design.md](../specs/2026-07-15-superpowers-ultra-fork-design.md)。

## 共享题库 V1 当前 Mac 本机计划（2026-07-19 原生环境重写）

- [2026-07-17-question-bank-macos-environment.md](2026-07-17-question-bank-macos-environment.md)：Python 3.14/Node 24、项目本地依赖、Docker PostgreSQL/Redis、无损迁移、macOS 兼容与独立原生环境验收。
- [2026-07-17-question-bank-same-origin-api.md](2026-07-17-question-bank-same-origin-api.md)：Mac 原生 Next.js 同源 API rewrite、客户端与浏览器测试迁移。
- [2026-07-17-question-bank-runtime-model.md](2026-07-17-question-bank-runtime-model.md)：数据库优先的原生临时 Embedding CLI 与就绪检查。
- [2026-07-17-question-bank-zjw-bounded-import.md](2026-07-17-question-bank-zjw-bounded-import.md)：原生 worker 的受限组卷网 batch 策略、有限发现、详情限速与暂停。
- [2026-07-17-question-bank-v1-operational-acceptance.md](2026-07-17-question-bank-v1-operational-acceptance.md)：原生服务、真实模型/导入闭环、质量门禁和授权发布证据。
- [2026-07-14-question-bank-v1-execution-rules.md](2026-07-14-question-bank-v1-execution-rules.md)：V1 阻塞标准、Agent、Review 与测试分层覆盖规则。

## 已替代的运行计划

- [2026-07-17-question-bank-portable-container-runtime.md](2026-07-17-question-bank-portable-container-runtime.md)：已由 Mac 原生环境计划替代，仅保留可选集成实现证据与历史追溯。
- [2026-07-17-question-bank-runtime-compose.md](2026-07-17-question-bank-runtime-compose.md)：已由 Mac 环境基线与同源 API 计划替代，仅供历史追溯。
- [2026-07-17-question-bank-wsl-operations.md](2026-07-17-question-bank-wsl-operations.md)：已由 Mac 环境基线计划替代，仅供历史追溯。
- [2026-07-14-question-bank-v1-operational-closure.md](2026-07-14-question-bank-v1-operational-closure.md)：已迁移的历史总计划，仅供追溯。
- 2026-07-12-question-bank-*.md：题库基础、导入后端和控制台前端的既有实施计划。
