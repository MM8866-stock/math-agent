# 实施计划

本目录是新建独立功能实施计划的统一归档入口，保存经用户确认设计对应的计划。计划要求包含精确文件路径、接口、验证命令和提交边界。

## 按需生成与维护

- 已确认设计需要分步、跨会话实施时，可按需使用 `writing-plans`；它不是所有任务的必经步骤，小范围修复不强制新建计划。
- 调用前确认当前会话提供该技能并读取真实说明；未提供时如实说明，按[项目约定](../../../AGENTS.md)处理，不宣称已调用插件，也不自动触发实现子代理或代码执行。
- 新文件使用 `YYYY-MM-DD-<topic>.md`，与关联设计采用相同 `topic`；正文默认简体中文 Markdown，注明状态、设计链接及对应修订。
- 计划明确依赖顺序、修改文件、接口约束、验证命令、验收条件和提交边界。只列出计划执行的命令，不把它们写成已经运行或通过。
- 设计有实质变化时，先确认变更并同步计划；不要继续执行与设计冲突的旧步骤。生成计划本身不等于获得实施授权。
- 既有计划保持原位和文件名，不复制另一份“最新计划”；新增计划更新本索引。实际执行和验证证据放到 `docs/reports/`，计划可记录状态并链接报告。

## 当前工程计划

- 模型与 AI 服务中心（2026-09-07，第四版设计与计划同步编写、待最终书面确认，尚未执行）：
  - [2026-09-07-model-service-hub-foundation.md](2026-09-07-model-service-hub-foundation.md)：A1–A10，一致性、安全出站、持久预算与向量沙盒。
  - [2026-09-07-model-service-hub-llm.md](2026-09-07-model-service-hub-llm.md)：B1–B9，LLM 纳管、显式可选正式切题、生产预算与安全沙盒；默认规则、失败不自动切策略。
  - [2026-09-07-model-service-hub-observability.md](2026-09-07-model-service-hub-observability.md)：C1–C2，调用指标、保留期维护与审计大盘。

## 共享题库 V1 当前 Mac 本机计划（2026-07-19 原生环境重写）

- [2026-07-17-question-bank-macos-environment.md](2026-07-17-question-bank-macos-environment.md)：Python 3.14/Node 24、项目本地依赖、Docker PostgreSQL/Redis、无损迁移、macOS 兼容与独立原生环境验收。
- [2026-07-17-question-bank-same-origin-api.md](2026-07-17-question-bank-same-origin-api.md)：Mac 原生 Next.js 同源 API rewrite、客户端与浏览器测试迁移。
- [2026-07-17-question-bank-runtime-model.md](2026-07-17-question-bank-runtime-model.md)：数据库优先的原生临时 Embedding CLI 与就绪检查。
- [2026-07-17-question-bank-zjw-bounded-import.md](2026-07-17-question-bank-zjw-bounded-import.md)：原生 worker 的受限组卷网 batch 策略、有限发现、详情限速与暂停。
- [2026-07-17-question-bank-v1-operational-acceptance.md](2026-07-17-question-bank-v1-operational-acceptance.md)：原生服务、真实模型/导入闭环、质量门禁和授权发布证据。
- [2026-07-14-question-bank-v1-execution-rules.md](2026-07-14-question-bank-v1-execution-rules.md)：V1 阻塞标准、审查与测试分层覆盖规则。

## 已替代的运行计划

- [2026-07-17-question-bank-portable-container-runtime.md](2026-07-17-question-bank-portable-container-runtime.md)：已由 Mac 原生环境计划替代，仅保留可选集成实现证据与历史追溯。
- [2026-07-17-question-bank-runtime-compose.md](2026-07-17-question-bank-runtime-compose.md)：已由 Mac 环境基线与同源 API 计划替代，仅供历史追溯。
- [2026-07-17-question-bank-wsl-operations.md](2026-07-17-question-bank-wsl-operations.md)：已由 Mac 环境基线计划替代，仅供历史追溯。
- [2026-07-14-question-bank-v1-operational-closure.md](2026-07-14-question-bank-v1-operational-closure.md)：已迁移的历史总计划，仅供追溯。
- 2026-07-12-question-bank-*.md：题库基础、导入后端和控制台前端的既有实施计划。
