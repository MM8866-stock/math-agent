# Math Agent 项目文档中心

欢迎来到 Math Agent 项目文档中心。本目录包含所有架构设计、实现细节、规划文档和最佳实践指南。

## 📚 文档导航

### 🏗️ [架构设计](./architecture/)
系统架构和核心设计文档
- [MVP 系统架构](./architecture/mvp-architecture.md)
- [LLM 流水线架构](./architecture/llm-pipeline.md)
- [代码结构重构后目录说明与模块边界](./architecture/code-structure-after-refactor-2026-06-26.md)

### 🔧 [详细设计](./design/)
模块详细设计和实现方案
- [MVP 实现设计](./design/mvp-implementation.md)

### 📋 [规划文档](./planning/)
功能规划和迭代计划
- [前端增强计划 (2026-06-16)](./planning/frontend-enhancement-plan-2026-06-16.md)
- [导入流程三段式拆分计划 (2026-06-18)](./planning/split-import-pipeline-2026-06-18.md)
- [本地开发与远端部署分离计划 (2026-06-18)](./planning/remote-local-dev-deployment-plan-2026-06-18.md)
- [批量导入工作台与断点续跑计划 (2026-06-19)](./planning/batch-import-workbench-plan-2026-06-19.md)
- [代码结构阶段优化计划 (2026-06-26)](./planning/code-structure-optimization-plan-2026-06-26.md)

### 🔍 [代码审查](./reviews/)
代码审查报告和修复记录
- [代码修复审查 (2026-06-16)](./reviews/review-code-fixes-2026-06-16.md)

### ⚖️ [架构决策](./decisions/)
架构决策记录（ADR - Architecture Decision Records）

> 该目录用于记录重大技术决策及其背景、原因和影响。目前为空，待添加。

### 📊 [报告](./reports/)
各类分析报告和迁移报告
- [代码结构优化阶段 0 基线与边界清单 (2026-06-26)](./reports/analysis/code-structure-optimization-stage0-baseline-2026-06-26.md)
- [记忆系统迁移](./reports/memory-migration/)
  - [记忆迁移报告 (2026-06-17)](./reports/memory-migration/memory-migration-2026-06-17.md)
  - [Mem0 导出记录](./reports/memory-migration/mem0-export.md)
- [前端上传交互排障记录 (2026-06-18)](./reports/frontend-upload-debug-2026-06-18.md)

### 📖 [指南](./guides/)
使用指南和最佳实践
- [文档管理指南](./DOCUMENTATION_GUIDE.md) - AI 生成文档的路径规则和命名规范
- [记忆系统使用指南](./MEMORY_SYSTEM_GUIDE.md) - claude-mem 记忆系统的使用最佳实践

## 🚀 快速开始

### 新成员上手
1. 阅读根目录 [README.md](../README.md) 了解项目概览
2. 查看 [代码结构重构后目录说明与模块边界](./architecture/code-structure-after-refactor-2026-06-26.md) 了解当前目录职责
3. 查看 `architecture/` 目录了解系统架构
4. 阅读 [文档管理指南](./DOCUMENTATION_GUIDE.md) 了解文档组织方式

### 开始开发
1. 跟随根目录 README 设置开发环境
2. 查看 `planning/` 目录了解当前迭代计划
3. 阅读 [记忆系统使用指南](./MEMORY_SYSTEM_GUIDE.md) 学习如何与 AI 协作

### 进行代码审查
1. 参考 `reviews/` 目录中的历史审查报告
2. 使用 `/code-review` 技能生成新的审查报告
3. 按照 [文档管理指南](./DOCUMENTATION_GUIDE.md) 存放审查结果

## 📝 文档贡献

### 添加新文档

请遵循 [文档管理指南](./DOCUMENTATION_GUIDE.md) 中的规范：
- **命名规则**: 使用清晰的命名格式（如 `{feature}-plan-{date}.md`）
- **元数据**: 在文档头部添加必要的元数据
- **索引更新**: 更新对应目录的索引文件

### 更新现有文档

- 在文档末尾添加"变更记录"部分
- 更新文档头部的"最后更新"日期
- 使用 Git 提交说明记录变更原因

### AI 生成文档

AI (Claude Code) 生成的文档会自动遵循以下规范：
- 使用标准模板和命名格式
- 包含生成元数据
- 存放到正确的目录
- 更新索引文件

详见 [文档管理指南](./DOCUMENTATION_GUIDE.md)。

## 🔗 相关资源

- **项目仓库**: [math-agent](../)
- **前端文档**: [frontend/docs/](../frontend/docs/)
- **后端 API 文档**: 通过 FastAPI `/docs` 端点访问
- **Claude 记忆系统**: `.claude/memory/` 目录

## 📊 文档统计

| 类型 | 数量 | 最后更新 |
|------|------|---------|
| 架构设计 | 3 | 2026-06-27 |
| 详细设计 | 1 | 2026-06-17 |
| 规划文档 | 6 | 2026-06-26 |
| 代码审查 | 2 | 2026-06-16 |
| 架构决策 | 0 | - |
| 分析报告 | 6 | 2026-06-26 |
| 使用指南 | 2 | 2026-06-17 |

---

**维护**: 本文档由项目团队和 Claude Code 共同维护  
**最后更新**: 2026-06-27
