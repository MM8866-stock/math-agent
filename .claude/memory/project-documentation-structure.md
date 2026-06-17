---
name: project-documentation-structure
description: 项目文档组织结构和 AI 生成文档规范
metadata:
  type: project
---

项目文档统一存放在 `docs/` 目录，按类型分类：

## 目录结构

- `docs/architecture/` - 架构设计文档
- `docs/design/` - 详细设计文档  
- `docs/planning/` - 功能规划和迭代计划（AI 生成）
- `docs/reviews/` - 代码审查报告（AI 生成）
- `docs/decisions/` - 架构决策记录（ADR）
- `docs/reports/` - 各类分析报告（AI 生成）
- `docs/guides/` - 使用指南和最佳实践
- `docs/screenshots/` - 项目级截图

## AI 生成文档命名规则

| 文档类型 | 命名格式 | 示例 |
|---------|---------|------|
| 计划文档 | `{feature}-plan-{YYYY-MM-DD}.md` | `upload-optimization-plan-2026-06-17.md` |
| 审查报告 | `review-{topic}-{YYYY-MM-DD}.md` | `review-security-fixes-2026-06-17.md` |
| 分析报告 | `analysis-{topic}-{YYYY-MM-DD}.md` | `analysis-performance-2026-06-17.md` |
| 架构决策 | `{序号}-{标题}.md` | `0003-use-postgresql-fts.md` |

**Why**: 统一的文档组织和命名规范方便检索和维护，特别是 AI 生成的大量文档

**How to apply**:
- AI 生成文档时自动使用对应的模板和命名格式
- 文档头部包含元数据（生成者、生成时间、任务类型）
- 每个子目录维护索引文件（如 `PLANNING_INDEX.md`）
- 文档应包含"为什么"的上下文，不只是"做什么"

**相关文档**: 
- [[project-documentation-guide]] - 完整的文档管理指南
- [[project-memory-system]] - 记忆系统使用指南

**相关文件**:
- `docs/DOCUMENTATION_GUIDE.md` - 详细规范
- `docs/README.md` - 文档中心导航
