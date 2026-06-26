# 规划文档索引

本文档追踪所有功能规划和迭代计划的状态。

## 功能规划列表

| 日期 | 功能 | 文档 | 状态 | 优先级 | 负责人 |
|------|------|------|------|--------|--------|
| 2026-06-16 | 前端增强计划 | [frontend-enhancement-plan-2026-06-16.md](./frontend-enhancement-plan-2026-06-16.md) | ✅ 已完成 | P1 | AI + 团队 |
| 2026-06-18 | 导入流程三段式拆分 | [split-import-pipeline-2026-06-18.md](./split-import-pipeline-2026-06-18.md) | 🔄 计划中 | P1 | AI + 团队 |
| 2026-06-18 | 本地开发与远端部署分离 | [remote-local-dev-deployment-plan-2026-06-18.md](./remote-local-dev-deployment-plan-2026-06-18.md) | 🔄 计划中 | P1 | AI + 团队 |
| 2026-06-19 | 批量导入工作台与断点续跑 | [batch-import-workbench-plan-2026-06-19.md](./batch-import-workbench-plan-2026-06-19.md) | 🟡 规划中 | P0 | AI + 团队 |
| 2026-06-26 | 代码结构阶段优化 | [code-structure-optimization-plan-2026-06-26.md](./code-structure-optimization-plan-2026-06-26.md) | 🟢 进行中 | P1 | AI + 团队 |

## 进行中的计划

- 🔄 [导入流程三段式拆分](./split-import-pipeline-2026-06-18.md)（2026-06-18）：把单任务 `parse_file_pipeline` 拆成 MinerU 解析 / 切题 / 分类三个独立 Celery 任务，支持阶段重试。
- 🔄 [本地开发与远端部署分离](./remote-local-dev-deployment-plan-2026-06-18.md)（2026-06-18）：把源码开发与服务器运行态拆开，统一数据库、Redis 和中间产物到服务器侧。
- 🟡 [批量导入工作台与断点续跑](./batch-import-workbench-plan-2026-06-19.md)（2026-06-19）：把导入页升级为批次化工作台，支持 100 文件批量操作、状态保持和断点续跑。
- 🟢 [代码结构阶段优化](./code-structure-optimization-plan-2026-06-26.md)（2026-06-26）：已完成阶段 0 到阶段 3，导入任务已拆到 `import_pipeline/`，分类服务已拆到 `classification/`，文件和草稿 API 业务已下沉到服务层，下一步拆切题流水线。

## 计划中的功能

- 待添加

## 已完成的功能

- ✅ 前端用户体验增强（2026-06-16）

## 如何添加新计划

1. 使用 `/make-plan` 技能生成计划文档
2. 按照 [文档管理指南](../DOCUMENTATION_GUIDE.md) 命名和存放
3. 在本索引中添加条目
4. 开始实施后更新状态

## 相关资源

- [文档管理指南](../DOCUMENTATION_GUIDE.md) - 计划文档模板
- [架构决策记录](../decisions/) - 重大技术决策
- [代码审查报告](../reviews/) - 实施质量检查

---

**最后更新**: 2026-06-26
