# Claude Code 记忆系统使用指南

本指南定义 math-agent 项目中如何合理使用 claude-mem 记忆系统，确保项目知识的持久化、检索和有效利用。

## 🧠 记忆系统概述

claude-mem 是 Claude Code 的持久化记忆系统，位于 `.claude/memory/` 目录，用于跨会话保存项目知识、决策、反馈和参考资料。

### 核心价值

- **跨会话连续性**: 避免重复解释项目背景
- **决策追溯**: 记录"为什么这样做"的上下文
- **最佳实践积累**: 保存项目特有的工作方式
- **快速上下文恢复**: 新会话快速进入工作状态

### 存储位置

```
.claude/
├── memory/                    # 持久化记忆文件（每个记忆一个文件）
│   ├── project-structure.md
│   ├── api-conventions.md
│   ├── test-strategy.md
│   └── ...
└── MEMORY.md                  # 记忆索引（加载到每个会话）
```

## 📋 记忆分类体系

### 1. 项目记忆（type: project）

记录项目的**持续性**信息，不易从代码直接推断的知识。

#### 应该记录

✅ **架构决策原因**
```markdown
---
name: why-celery-for-parsing
description: 为什么选择 Celery 处理 MinerU 解析任务
metadata:
  type: project
---

我们选择 Celery 而非直接异步处理 MinerU 解析，因为：
1. 解析任务耗时长（5-30秒），需要可靠的任务队列
2. 需要支持任务重试和失败恢复
3. 未来可能需要分布式处理能力

**Why**: Celery 提供开箱即用的持久化、重试、监控能力
**How to apply**: 所有长时间运行（>5s）的后台任务都应通过 Celery 调度

相关记忆: [[mineru-api-integration]]
```

✅ **关键技术选型**
```markdown
---
name: docx-parsing-strategy
description: DOCX 文件的双路径解析策略
metadata:
  type: project
---

DOCX 文件优先走 MinerU 原生解析，失败时自动转 PDF 重试。

**Why**: MinerU 对 DOCX 的支持不稳定，但 PDF 转换后的解析成功率高
**How to apply**: 
- 第一次尝试使用 `file_type=docx`
- 捕获异常后调用 LibreOffice 转 PDF，再用 `file_type=pdf` 重试
- 在 Celery 任务中自动执行这个兜底流程

相关文档: docs/architecture/llm-pipeline.md
```

✅ **数据模型约定**
```markdown
---
name: draft-confidence-scoring
description: 草稿置信度评分的含义和阈值
metadata:
  type: project
---

草稿的 `confidence_score` 字段（0-100）表示题目结构完整性：
- **≥80**: 高置信，所有必需字段齐全且格式正确
- **50-79**: 中置信，主干字段存在但可能有格式问题
- **<50**: 低置信，缺失关键字段或结构混乱

**Why**: 帮助审核人员优先处理低质量题目
**How to apply**: 
- 审核页默认按置信度升序排列
- 考虑添加"仅显示低置信题"快速过滤器

计算逻辑见: `backend/app/pipeline/confidence.py`
```

✅ **业务规则**
```markdown
---
name: question-publish-rules
description: 题目从草稿到正式发布的规则
metadata:
  type: project
---

题目发布前必须满足：
1. `stem`（题干）非空
2. 如果是选择题，必须有 `options` 且至少 2 个选项
3. `correct_answer` 非空
4. 已绑定至少一个知识点（`topics` 非空）

**Why**: 确保正式题库的数据质量
**How to apply**: 
- 前端"发布"按钮应校验这些条件
- 后端 API `/question-drafts/{id}/publish` 强制校验
- 考虑在草稿卡片上显示"可发布"状态图标

验证逻辑见: `backend/app/api/question_drafts.py:publish_draft()`
```

#### 不应该记录

❌ **代码结构**（可直接读取）
- "项目使用 FastAPI 作为后端框架" → 读 `requirements.txt` 可知
- "前端使用 Next.js 14" → 读 `package.json` 可知

❌ **已合并的 bug 修复**（Git 历史已记录）
- "修复了上传进度条不显示的问题" → 看 commit 历史

❌ **临时的实验结果**（观测记录更合适）
- "测试了 3 种分词方案，最终选择 jieba" → 如果已确定，记录决策原因而非过程

### 2. 用户偏好记忆（type: user）

记录开发者的**工作风格和偏好**。

#### 应该记录

✅ **代码风格偏好**
```markdown
---
name: code-style-preferences
description: 项目代码风格约定
metadata:
  type: user
---

- Python 使用 Ruff 格式化，行长 100 字符
- TypeScript 使用 Prettier，单引号，无分号
- 函数注释使用中文，代码注释使用英文
- 复杂业务逻辑必须添加 docstring

**Why**: 保持代码库一致性
**How to apply**: 
- 提交前运行 `ruff format` 和 `npm run lint:fix`
- AI 生成代码时遵循这些规则
```

✅ **测试偏好**
```markdown
---
name: testing-conventions
description: 项目测试编写习惯
metadata:
  type: user
---

- 单元测试使用 pytest，每个 API 路由至少一个快乐路径测试
- E2E 测试使用 Playwright，覆盖核心用户流程
- 测试数据使用 Faker 生成，避免硬编码
- Mock 外部 API（如 MinerU）以提高测试速度

**How to apply**: 
- 新增 API 端点时同步添加测试
- 修复 bug 时先写复现测试
```

✅ **沟通偏好**
```markdown
---
name: ai-collaboration-style
description: 与 AI 协作的偏好方式
metadata:
  type: user
---

- 偏好先看实现计划再动手，避免盲目编码
- 代码审查报告应区分"必须修复"和"可选优化"
- 复杂功能分阶段实现，每阶段确认后再继续
- 生成文档使用中文，代码注释使用英文

**How to apply**: 
- 大型任务自动生成 /make-plan
- 审查报告使用 🔴 高 / 🟡 中 / 🟢 低 标记优先级
```

### 3. 反馈记忆（type: feedback）

记录开发者对 AI 工作的**纠正和改进建议**。

#### 应该记录

✅ **纠正性反馈**
```markdown
---
name: avoid-premature-optimization
description: 不要在 MVP 阶段过度优化
metadata:
  type: feedback
---

多次出现 AI 在实现简单功能时引入复杂的缓存、批处理等优化。

**Why**: MVP 阶段优先验证功能可行性，性能优化留待后续迭代
**How to apply**: 
- 除非明确要求，否则优先实现最简单可工作的版本
- 在代码注释中标记 "TODO: 优化点" 供后续改进
- 性能问题出现后再针对性优化

相关: [[mvp-first-principle]]
```

✅ **工作流改进**
```markdown
---
name: check-existing-tests-before-adding
description: 添加测试前先检查现有测试覆盖
metadata:
  type: feedback
---

曾多次出现重复添加相似测试用例的情况。

**Why**: 避免测试冗余，保持测试套件简洁
**How to apply**: 
1. 先运行 `pytest --collect-only` 查看现有测试
2. 搜索相关测试文件（如 `test_*upload*.py`）
3. 评估是否可以扩展现有测试而非新建
4. 如需新建，确保测试场景确实不同

相关工具: `pytest --collect-only`, `grep -r "def test_" tests/`
```

✅ **避免的模式**
```markdown
---
name: avoid-console-log-in-production
description: 不要在生产代码中使用 console.log
metadata:
  type: feedback
---

前端代码中多次出现 `console.log` 用于调试，但未在提交前清理。

**Why**: 污染浏览器控制台，泄露调试信息，影响性能
**How to apply**: 
- 使用 `logger.debug()` 替代，可通过环境变量控制
- 提交前运行 ESLint 规则 `no-console` 检查
- 必要的日志使用结构化日志库

相关配置: `frontend/.eslintrc.json`
```

### 4. 参考记忆（type: reference）

记录**外部资源指针**，避免重复搜索。

#### 应该记录

✅ **外部文档链接**
```markdown
---
name: mineru-api-docs
description: MinerU API 官方文档链接
metadata:
  type: reference
---

- **官方文档**: https://mineru.ai/docs/api
- **认证指南**: https://mineru.ai/docs/auth
- **Python SDK**: https://github.com/mineru/mineru-python
- **常见问题**: https://mineru.ai/faq

**备注**: Token 从 MinerU 控制台获取，有效期 90 天
```

✅ **第三方服务配置**
```markdown
---
name: postgresql-fts-setup
description: PostgreSQL 全文搜索配置参考
metadata:
  type: reference
---

我们使用 PostgreSQL 内置的全文搜索（FTS）功能。

**配置参考**:
- [官方文档](https://www.postgresql.org/docs/16/textsearch.html)
- [中文分词插件 zhparser](https://github.com/amutu/zhparser)

**当前配置**:
- 使用 `to_tsvector('chinese', text)` 处理中文
- GIN 索引字段: `stem`, `answer`, `explanation`
- 搜索语法: `question LIKE '%关键词%'` + `search_vector @@ to_tsquery('chinese', '关键词')`

**迁移文件**: `backend/alembic/versions/add_fts_index.py`
```

✅ **调试工具**
```markdown
---
name: debugging-tools
description: 项目常用调试工具清单
metadata:
  type: reference
---

- **后端 API 调试**: `curl` + `jq` 或 Postman
- **数据库查询**: `psql` CLI 或 DBeaver
- **Celery 任务监控**: Flower (`celery -A app.tasks.celery_app flower`)
- **前端调试**: React DevTools + Redux DevTools
- **日志查看**: `tail -f backend/logs/app.log`
- **性能分析**: `py-spy` (Python) + Chrome DevTools (Frontend)

**常用命令**:
```bash
# 查看 Celery 队列状态
celery -A app.tasks.celery_app inspect active

# 清空 Redis 队列
redis-cli FLUSHDB

# 查看数据库连接数
psql -c "SELECT count(*) FROM pg_stat_activity;"
```
```

## 🔄 记忆的生命周期

### 1. 创建记忆

#### 手动创建（推荐）

```bash
# 进入记忆目录
cd .claude/memory

# 创建新记忆文件
cat > project-new-feature.md <<EOF
---
name: new-feature-design
description: 新功能设计决策
metadata:
  type: project
---

[记忆内容]

**Why**: [原因]
**How to apply**: [如何应用]

相关: [[other-memory]]
EOF

# 更新索引
echo "- [新功能设计](project-new-feature.md) — 功能设计决策和实现指引" >> ../MEMORY.md
```

#### AI 辅助创建

直接对 AI 说：
```
请记住：我们的 API 响应格式统一为 {success, data, error}，
所有错误都应包含 error_code 和 message 字段。

这是项目约定，每次设计新 API 时都要遵守。
```

AI 会自动创建记忆文件并更新索引。

### 2. 检索记忆

#### 使用 mem-search 技能

```bash
# 搜索特定主题
/mem-search "API 响应格式"

# 搜索多个关键词
/mem-search "测试 + 策略"

# 搜索特定类型
/mem-search "type:feedback"
```

#### 查看记忆索引

```bash
cat .claude/MEMORY.md
```

#### 直接读取记忆文件

```bash
cat .claude/memory/api-conventions.md
```

### 3. 更新记忆

记忆文件是普通的 Markdown 文件，直接编辑即可：

```bash
code .claude/memory/api-conventions.md
```

**何时更新**:
- 架构决策变更
- 发现记忆内容过时
- 添加新的相关链接
- 补充实施细节

### 4. 归档记忆

过时但有历史价值的记忆移到 `archive/` 子目录：

```bash
mkdir -p .claude/memory/archive
mv .claude/memory/outdated-feature.md .claude/memory/archive/

# 从索引中移除或标记
sed -i '/outdated-feature/d' .claude/MEMORY.md
```

## 🎯 记忆使用最佳实践

### 原则 1: 记忆补充文档，不替代文档

| 内容类型 | 应使用 | 原因 |
|---------|--------|------|
| 公开的架构设计 | 📄 `docs/architecture/` | 需版本控制和团队共享 |
| 架构决策的**原因** | 🧠 记忆 | 难以从代码推断，需持久化 |
| API 完整规范 | 📄 `docs/design/api-design.md` | 需要详细文档 |
| API 设计**原则和约定** | 🧠 记忆 | 指导 AI 生成符合项目风格的代码 |
| 测试用例 | 💾 `tests/` 代码 | 可执行的验证 |
| 测试**策略和偏好** | 🧠 记忆 | 指导测试编写方向 |

### 原则 2: 记忆应简洁且可操作

❌ **不好的记忆**（过于笼统）:
```markdown
项目使用微服务架构，需要注意服务间通信。
```

✅ **好的记忆**（具体可操作）:
```markdown
服务间通信统一使用 RESTful API + JSON，避免使用 gRPC。

**Why**: 团队更熟悉 REST，调试工具更丰富
**How to apply**: 
- 新服务暴露 `/api/v1/` 前缀的 REST 端点
- 使用 `httpx.AsyncClient` 进行服务调用
- 超时设置 30 秒，失败后重试 3 次

示例: `backend/app/services/mineru_client.py`
```

### 原则 3: 使用链接建立记忆网络

通过 `[[记忆名称]]` 建立关联：

```markdown
---
name: upload-flow-optimization
description: 文件上传流程优化策略
---

上传大文件时使用分块上传，每块 5MB。

**相关记忆**:
- [[file-size-limits]] — 文件大小限制配置
- [[celery-task-timeout]] — Celery 任务超时设置
- [[storage-backend-choice]] — 为什么选择本地存储而非 S3

**相关文档**: docs/architecture/mvp-architecture.md#文件上传
```

### 原则 4: 定期审查和清理

**每月检查清单**:
- [ ] 是否有过时的记忆需要更新？
- [ ] 是否有重复的记忆可以合并？
- [ ] 是否有临时决策已经成为永久方案？
- [ ] 索引文件 `MEMORY.md` 是否准确？

### 原则 5: 记忆应包含"为什么"

技术决策的**原因**比决策本身更重要：

```markdown
# 错误示例（只说"做什么"）
使用 PostgreSQL 作为数据库。

# 正确示例（解释"为什么"）
选择 PostgreSQL 而非 MySQL，因为：
1. 内置全文搜索（FTS），避免引入 Elasticsearch
2. JSON 字段支持更好，适合存储 LLM 返回的结构化数据
3. 团队已有 PG 运维经验

**权衡**: PG 的全文搜索对中文支持需要额外配置 zhparser 插件。
```

## 🚀 快速上手检查清单

### 新项目首次使用记忆系统

- [ ] 创建 `.claude/memory/` 目录
- [ ] 创建 `.claude/MEMORY.md` 索引文件
- [ ] 添加项目架构核心记忆（3-5 个）
- [ ] 记录关键技术选型的原因
- [ ] 设置代码风格和测试偏好

### 日常开发使用记忆系统

- [ ] 遇到重要决策时，立即创建记忆
- [ ] AI 提出的方案不符合项目习惯时，提供反馈并记忆
- [ ] 每周回顾 `MEMORY.md`，确保记忆准确
- [ ] 发现重复回答相同问题时，检查是否应创建记忆

### 与 AI 协作使用记忆系统

- [ ] 会话开始时，AI 会自动加载 `MEMORY.md` 中的记忆
- [ ] 使用 `/mem-search` 查找历史决策
- [ ] 明确告诉 AI "请记住这个决策"以触发记忆创建
- [ ] 发现 AI 遗忘项目约定时，检查记忆是否存在并更新

## 🔗 相关资源

- **claude-mem 官方文档**: 查看 `/claude-mem:how-it-works` 技能
- **项目文档指南**: [DOCUMENTATION_GUIDE.md](./DOCUMENTATION_GUIDE.md)
- **观测系统**: 使用 `/timeline-report` 查看项目历史
- **记忆搜索技能**: `/mem-search` 命令

---

**最后更新**: 2026-06-17  
**维护者**: 项目团队 + Claude Code
