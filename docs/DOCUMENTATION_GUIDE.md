# 文档管理指南

本文档定义 math-agent 项目中所有文档（特别是 AI 生成文档）的组织规则和最佳实践。

## 📂 目录结构

```
docs/
├── architecture/        # 架构设计文档
├── design/             # 详细设计文档
├── planning/           # 规划和计划（AI 生成）
├── reviews/            # 代码审查报告（AI 生成）
├── decisions/          # 架构决策记录（ADR）
├── reports/            # 各类分析报告（AI 生成）
├── guides/             # 使用和开发指南
└── screenshots/        # 项目级截图和示意图
```

## 🤖 AI 生成文档规范

### 1. 命名规则

| 文档类型 | 命名格式 | 示例 | 存放位置 |
|---------|---------|------|---------|
| **计划文档** | `{feature}-plan-{YYYY-MM-DD}.md` | `upload-optimization-plan-2026-06-17.md` | `docs/planning/feature-plans/` |
| **审查报告** | `review-{topic}-{YYYY-MM-DD}.md` | `review-security-fixes-2026-06-17.md` | `docs/reviews/` |
| **分析报告** | `analysis-{topic}-{YYYY-MM-DD}.md` | `analysis-performance-bottleneck-2026-06-17.md` | `docs/reports/analysis/` |
| **架构决策** | `{序号}-{简短标题}.md` | `0003-use-postgresql-fts.md` | `docs/decisions/` |
| **迁移报告** | `{system}-migration-{YYYY-MM-DD}.md` | `memory-migration-2026-06-17.md` | `docs/reports/{category}/` |
| **测试报告** | `test-{scope}-{YYYY-MM-DD}.md` | `test-e2e-upload-flow-2026-06-17.md` | `docs/reports/testing/` |

### 2. 文档模板

#### 计划文档模板

```markdown
# {功能名称} 实现计划

**创建时间**: YYYY-MM-DD  
**状态**: 🟡 规划中 / 🟢 进行中 / ✅ 已完成  
**优先级**: P0 / P1 / P2 / P3  
**预计工期**: X 天

## 背景与目标

[简述为什么需要这个功能，要解决什么问题]

## 技术方案

### 方案概述
[总体技术路线]

### 架构设计
[关键组件、数据流、接口设计]

### 实现步骤
1. 步骤一
2. 步骤二
...

## 风险与依赖

- **技术风险**: [列出可能的技术难点]
- **依赖项**: [需要的外部服务、库、团队配合]

## 测试计划

- 单元测试
- 集成测试
- E2E 测试

## 交付物

- [ ] 功能代码
- [ ] 单元测试
- [ ] API 文档
- [ ] 使用指南

## 变更记录

| 日期 | 变更内容 | 负责人 |
|------|---------|--------|
| YYYY-MM-DD | 初始版本 | AI |
```

#### 审查报告模板

```markdown
# 代码审查报告: {主题}

**审查日期**: YYYY-MM-DD  
**审查范围**: [具体的文件、模块或 PR]  
**审查者**: AI (Claude Code)  
**严重级别统计**: 🔴 高: X | 🟡 中: Y | 🟢 低: Z

## 审查摘要

[总体评价，主要发现，建议优先处理的问题]

## 问题清单

### 🔴 高优先级问题

#### 1. [问题标题]
- **位置**: `file.py:123`
- **问题描述**: [详细说明]
- **风险**: [潜在影响]
- **建议**: [修复方案]

### 🟡 中优先级问题

#### 2. [问题标题]
...

### 🟢 低优先级问题 / 优化建议

#### 3. [问题标题]
...

## 最佳实践建议

[通用的代码质量改进建议]

## 后续行动

- [ ] 修复所有高优先级问题
- [ ] 评估中优先级问题
- [ ] 更新相关文档
- [ ] 添加测试覆盖

## 附录

### 审查清单
- [x] 安全性
- [x] 性能
- [x] 可维护性
- [x] 测试覆盖
- [x] 文档完整性
```

#### 架构决策记录（ADR）模板

```markdown
# ADR-{序号}: {简短标题}

**日期**: YYYY-MM-DD  
**状态**: 提议 / 已接受 / 已弃用 / 已替代  
**决策者**: [团队/个人]

## 背景

[描述需要做出决策的技术或业务背景]

## 决策

[我们决定采用什么方案]

## 备选方案

### 方案 A
- **优点**: ...
- **缺点**: ...

### 方案 B
- **优点**: ...
- **缺点**: ...

## 决策依据

[为什么选择这个方案，主要考量因素]

## 影响

- **积极影响**: [列出好处]
- **消极影响**: [列出代价]
- **风险**: [潜在风险]

## 实施计划

1. [步骤一]
2. [步骤二]

## 后续评估

[预计何时、如何评估这个决策的效果]
```

### 3. 文档元数据

所有 AI 生成文档应在文件头部包含元数据：

```markdown
---
generated_by: Claude Code (claude-opus-4-8)
generated_at: 2026-06-17T03:00:00+08:00
session_id: {session_id}
task_type: code_review | planning | analysis | design
related_files:
  - backend/app/api/files.py
  - frontend/src/app/page.tsx
tags:
  - security
  - upload-flow
  - backend
version: 1.0
status: draft | review | approved | archived
---
```

### 4. 索引文件维护

每个子目录应维护一个索引文件（如 `PLANNING_INDEX.md`），方便快速查找：

```markdown
# 规划文档索引

| 日期 | 功能 | 文档 | 状态 | 优先级 |
|------|------|------|------|--------|
| 2026-06-17 | 上传优化 | [upload-optimization-plan-2026-06-17.md](./feature-plans/upload-optimization-plan-2026-06-17.md) | 🟢 进行中 | P0 |
| 2026-06-16 | 前端增强 | [frontend-enhancement-plan.md](./feature-plans/frontend-enhancement-plan.md) | ✅ 已完成 | P1 |
```

## 📝 文档生命周期

### 1. 创建阶段
- AI 根据任务类型选择合适的模板和存放位置
- 填写完整的元数据
- 在索引文件中添加条目

### 2. 审查阶段
- 开发者审查 AI 生成的文档
- 更新状态为 `review`
- 提出修改意见

### 3. 归档阶段
- 已过时或被替代的文档移到 `archive/` 子目录
- 更新状态为 `archived`
- 在索引中标记为已归档

## 🔍 搜索与检索

### 使用 claude-mem 记忆系统

AI 可以通过 claude-mem 快速检索历史文档：

```
# 搜索相关计划
/mem-search "上传功能 计划"

# 搜索审查报告
/mem-search "security review 2026-06"

# 查找架构决策
/mem-search "ADR PostgreSQL"
```

### 使用 Git 历史

```bash
# 查找某个功能的相关文档变更
git log --all --full-history -- "docs/planning/*upload*"

# 查看文档作者
git log --format="%H %an %s" docs/
```

## 🚫 文档版本控制

### 应纳入 Git 的文档

- ✅ 所有架构和设计文档
- ✅ 已审查通过的计划文档
- ✅ 代码审查报告（脱敏后）
- ✅ 架构决策记录（ADR）
- ✅ 使用指南和开发文档
- ✅ 索引文件

### 不应纳入 Git 的文档

- ❌ 包含敏感信息的审查报告（API keys、密码等）
- ❌ 临时分析报告（可在 claude-mem 中检索）
- ❌ 个人笔记和草稿
- ❌ 过大的截图和视频（考虑使用 Git LFS）

### .gitignore 规则

```gitignore
# 临时文档
docs/**/*draft*.md
docs/**/*temp*.md

# 敏感报告
docs/reviews/*sensitive*.md

# 大文件
docs/**/*.mp4
docs/**/*.mov
```

## 🔄 文档同步机制

### 代码变更 → 文档更新

当重要代码变更时，应同步更新：
1. **API 变更** → 更新 `docs/design/api-design.md` 和 API 注释
2. **架构调整** → 创建新的 ADR 或更新架构文档
3. **功能完成** → 更新计划文档状态为 ✅

### 文档审查触发器

建议在 CI/CD 中添加文档检查：
- PR 中新增超过 100 行代码，应包含或更新相关文档
- 修改 API 路由，应更新 API 文档
- 新增配置项，应更新配置指南

## 📊 文档质量指标

定期（每月）评估：
- **完整性**: 重要功能是否有配套文档？
- **准确性**: 文档是否与代码实现一致？
- **时效性**: 文档更新日期是否过旧？
- **可读性**: 新团队成员能否快速上手？

## 🤝 协作规范

### 人类 + AI 协作

1. **规划阶段**: AI 生成初版计划 → 人类审查调整 → 确认后纳入 Git
2. **实现阶段**: 人类编码 → AI 生成审查报告 → 人类修复问题
3. **总结阶段**: AI 生成实施报告 → 人类添加经验教训

### 文档所有权

- **架构文档**: 团队共同维护
- **AI 生成报告**: AI 创建，人类审查
- **指南文档**: 指定负责人定期更新
- **ADR**: 由提议者维护，团队审查

## 📚 相关资源

- [Markdown 语法指南](https://www.markdownguide.org/)
- [ADR 最佳实践](https://adr.github.io/)
- [Technical Writing Guidelines](https://developers.google.com/tech-writing)
