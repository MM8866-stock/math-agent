# 项目文档索引

本目录是项目文档中心，默认使用简体中文 Markdown。先看下面的「怎么用」选目录；命名、归档与校验规则统一见[文档规范](engineering/standards/docs-guidelines.md)。

## 目录结构

两级：顶层按用途分三类，第二层按文档类型分目录。

| 目录 | 内容 | 索引 |
|---|---|---|
| `guides/` | 使用、部署、联调与验证指南 | [README](guides/README.md) |
| `engineering/` | 长期事实源：工程规范、架构参考与架构决策 | [工程索引](engineering/README.md) |
| ├─ `engineering/standards/` | 后端、前端、配置解耦与文档规范 | [规范索引](engineering/standards/README.md) |
| ├─ `engineering/architecture/` | 架构总览、长期模块参考与设计素材 | [README](engineering/architecture/README.md) |
| └─ `engineering/decisions/` | 架构决策记录（ADR） | [架构决策记录](engineering/decisions/架构决策记录.md) |
| `delivery/` | 交付物：现行主线设计、活跃计划、近期验收与历史归档 | [交付索引](delivery/README.md) |
| ├─ `delivery/specs/` | 现行主线功能设计（Spec） | [设计索引](delivery/specs/README.md) |
| ├─ `delivery/plans/` | 现行项目路线图与仍在推进的实施计划 | [计划索引](delivery/plans/README.md) |
| ├─ `delivery/reports/` | 近期验收、专题调研、滚动记录与复用模板 | [报告索引](delivery/reports/README.md) |
| └─ `delivery/archive/` | 已废弃、已替代、已完结或已冻结的历史交付物（只读追溯） | [归档说明](delivery/archive/README.md) |
| `教训账本.md` | 已验证问题与规避规则（滚动记录） | — |

## 怎么用

| 目的 | 打开 | 不要当成现行说明 |
|---|---|---|
| 部署、重启、联调、按当前方式操作 | [`guides/`](guides/README.md) | `delivery/` 里的计划、设计和历史报告 |
| 看系统现在的结构，或写代码要守的规则 | [`engineering/`](engineering/README.md) | 设计里尚未落地的目标 |
| 继续一项还没做完的功能 | [`delivery/plans/`](delivery/plans/README.md) 与它关联的现行 [`delivery/specs/`](delivery/specs/README.md) | `delivery/archive/` 里的已废弃/已替代方案 |
| 核对近期某次改动做了什么、测过什么 | [`delivery/reports/`](delivery/reports/README.md) | `delivery/archive/` 里的早期过程记录 |

- 手册只留一份：步骤变了直接改 `guides/` 原文，不另存“最新手册”。
- 活跃目录只留现行主线：过时、已替代、已冻结或已彻底完结的历史设计与计划定期用 `git mv` 迁入 `delivery/archive/`，并更新引用保持 0 断链。
- ADR 即使被替代也留在 `engineering/decisions/`，只改状态，不删除。
- 每次改动文档后运行 `python3 -S scripts/check_docs.py` 校验链接、索引、命名与路径。

## 常见入口

- 部署与重启服务：[macOS 部署指南](guides/macOS部署指南.md)、[本机日志平台使用指南](guides/本机日志平台使用指南.md)。
- 前后端联调与验证：[前后端联调测试指南](guides/前后端联调测试指南.md)、[组卷网导入验证指南](guides/组卷网导入验证指南.md)。
- 模型服务中心日常配置与运维：[使用手册](guides/模型服务中心使用手册.md)、[迁移与运维指南](guides/模型服务中心迁移与运维指南.md)。
- 代码目录与模块边界：[系统完整架构](engineering/architecture/系统完整架构.md)。
- 工程规范与架构决策：[规范索引](engineering/standards/README.md)、[架构决策记录](engineering/decisions/架构决策记录.md)。
- 当前方向与阶段：[项目当前阶段路线图](delivery/plans/2026-12-05-项目当前阶段路线图.md)。
- 历史教训与规避规则：[教训账本](教训账本.md)。
- 历史清理与归位记录：[2026-12-05 文档大清理与归档目录建立记录](delivery/reports/2026-12-05-文档大清理与归档目录建立记录.md)。
