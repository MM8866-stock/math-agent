# ZJW 导入去重与容错增强

> **迁移状态：待 Superpowers brainstorming 重新确认。**  
> 来源：`.trellis/tasks/07-08-zjw-import-dedup-robustness/prd.md`。本文保留原需求基线，但不代表设计已经按 Superpowers 流程批准。

## Goal

统筹组卷网（ZJW）导入链路在「已归档任务 07-05-zjw-single-question-mineru-import」真实 E2E 中暴露的三类去重与容错短板，作为父任务统一推进，三个子任务可独立验收。

本文作为该方向的设计索引，只负责界定三个子项目的边界、依赖顺序和共享事实基线，不直接对应一次代码实现计划。

## 背景（真实证据基线）

来源：归档任务真实 E2E 批次 `65a36c50-ee31-419f-94d0-ea063d0e6840`，3 张真实试卷。

- 卷2 出现 `20 link / 19 draft`：切题命中 20 道题，其中 1 道在 `_build_draft` 阶段切片失败，走 `ZJW_DRAFT_FAILED` 分支，link 标 `failed` 留档但未生成草稿，split_run 标 `partial`，批次未告警。
- 现状经代码查证确认：
  - 失败题为「静默数据缺口」，批次层无告警，且 `_build_draft` 失败分支零单测覆盖。
  - refresh 后新草稿与旧正式题「无自动关联机制」，更新既有题完全依赖调用方手动传入 `question_id`（`publish-to-question` 路径）。
  - 题目内容查重仅有发布层 `content_hash` 精确硬拦截（OCR 场景下几乎失效）+ 草稿层 `stem_hash`/`content_hash` 提示（不阻断），无归一化、无相似度、无语义查重。

## 子项目

| 子任务 | 方向 | 类型 | 依赖 |
|---|---|---|---|
| 失败题可观测性 | 隐患 A：失败题可观测性 + 失败分支测试 | 已完成 | 无 |
| refresh 自动匹配旧正式题 | 隐患 B：refresh 自动匹配旧正式题 | 待设计确认 | 无（与 A 不耦合） |
| 内容查重能力研究 | 方向 C：内容查重能力研究 | 待研究 | 建议排在 A、B 之后 |

## Requirements

- 各子项目的需求与验收标准写在各自 Superpowers 设计文档中，不在本索引重复。
- 推进优先级：A（风险最实、代价最小）→ B（防重复题入库）→ C（长期能力）。
- C 是研究任务，产出方案文档与可行性评估，可能再裂出实现子任务；不在本轮直接开实现。
- 子任务间依赖必须写在各子任务 `prd.md`，不靠父子树结构隐含。

## Acceptance Criteria

- [x] 子项目 A 已验收完成（失败题批次层可见 + 失败分支单测通过）。
- [ ] 子任务 B 已验收完成（refresh 自动匹配旧正式题，减少人工指定出错）。
- [ ] 子任务 C 已产出内容查重方案文档与可行性结论。
- [ ] 三个子任务全部完成后，由本父任务裁决整体交付。

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
- 父任务为轻量协调任务，PRD-only 即可，不需要 design/implement 分片。
