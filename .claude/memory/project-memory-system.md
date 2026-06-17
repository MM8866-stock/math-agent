---
name: project-memory-system
description: claude-mem 记忆系统的使用规范和最佳实践
metadata:
  type: project
---

项目使用 claude-mem 作为持久化记忆系统，位于 `.claude/memory/` 目录。

## 记忆分类

### 1. project（项目记忆）
记录项目的持续性信息，不易从代码直接推断：
- 架构决策的**原因**
- 关键技术选型的**权衡**
- 数据模型约定和业务规则
- 长期的技术债务和待优化项

### 2. user（用户偏好）
记录开发者的工作风格：
- 代码风格偏好（格式化、命名规范）
- 测试编写习惯
- 沟通偏好（详细 vs 简洁）

### 3. feedback（反馈记忆）
记录对 AI 工作的纠正：
- "不要在 MVP 阶段过度优化"
- "添加测试前先检查现有测试"
- "避免的代码模式"

### 4. reference（参考资源）
记录外部资源指针：
- 第三方 API 文档链接
- 调试工具清单
- 配置参考

## 记忆文件格式

```markdown
---
name: kebab-case-slug
description: 一句话描述（用于搜索匹配）
metadata:
  type: project | user | feedback | reference
---

[记忆内容]

**Why**: [为什么重要]
**How to apply**: [如何应用]

相关: [[other-memory-name]]
```

## 何时创建记忆

✅ **应该创建**:
- 做出重大技术决策
- AI 多次犯相同错误（反馈记忆）
- 发现项目特有约定
- 发现有用外部资源

❌ **不应该创建**:
- 代码结构（直接读代码即可）
- 已合并的 bug 修复（git 历史已记录）
- 临时实验结果（用观测记录）

## 使用方式

### 创建记忆
```bash
# 方法 1: 直接告诉 AI
> 记住：我们的 API 响应格式统一为 {success, data, error}

# 方法 2: 手动创建文件
code .claude/memory/api-response-format.md
echo "- [API 响应格式](api-response-format.md) — API 设计约定" >> .claude/MEMORY.md
```

### 检索记忆
```bash
/mem-search "API 设计"
cat .claude/MEMORY.md
```

**Why**: 记忆系统补充文档，记录"为什么这样做"的上下文，帮助 AI 和新成员快速理解项目

**How to apply**:
- 重大决策后立即创建记忆
- 记忆应简洁且可操作
- 使用 [[链接]] 建立记忆网络
- 每月审查和清理过时记忆

**相关文档**: 
- [[project-documentation-structure]] - 文档组织结构
- `docs/MEMORY_SYSTEM_GUIDE.md` - 完整使用指南
- `docs/guides/ai-collaboration.md` - AI 协作指南
