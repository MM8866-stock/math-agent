# 项目文档索引

本目录是项目文档中心。所有文档默认简体中文 Markdown；本索引只做目录地图，不重复各目录的规则说明。

## 目录结构

两级：顶层按用途分三类，第二层按文档类型分目录。

| 目录 | 内容 | 索引 |
|---|---|---|
| `guides/` | 使用、部署、联调与验证指南 | [README](guides/README.md) |
| `engineering/` | 长期事实源：工程规范、架构与模块参考、架构决策 | [工程索引](engineering/README.md) |
| ├─ `engineering/standards/` | 后端、前端、文档与安全规范 | [规范索引](engineering/standards/README.md) |
| ├─ `engineering/architecture/` | 架构总览、模块级实现参考与评审素材 | [README](engineering/architecture/README.md) |
| └─ `engineering/decisions/` | 架构决策记录（ADR） | [架构决策记录](engineering/decisions/架构决策记录.md) |
| `delivery/` | 一次性交付物：设计、计划、路线图、报告与审查 | [交付索引](delivery/README.md) |
| ├─ `delivery/specs/` | 功能设计与需求确认 | [设计索引](delivery/specs/README.md) |
| ├─ `delivery/plans/` | 实施计划、项目级路线图、运行目标账本 | [计划索引](delivery/plans/README.md) |
| └─ `delivery/reports/` | 实施、测试、排障、迁移、代码审查与分析报告 | [报告索引](delivery/reports/README.md) |
| `教训账本.md` | 已验证问题与规避规则（滚动记录） | — |

## 归档规则

- 命名、归档与索引规则的唯一事实源是[文档规范（docs-guidelines.md）](engineering/standards/docs-guidelines.md)；本文件只做目录地图，不逐文件登记。
- 2026-09-28 目录整理历程：[按类型归位](delivery/reports/2026-09-28-文档目录归位与命名统一.md) → [`superpowers/` 上移](delivery/reports/2026-09-28-文档目录第二次归位.md) → [`planning` 改名 `roadmap` 与工作树清理](delivery/reports/2026-09-28-目录改名与工作树清理.md) → [两级化与日期前置命名](delivery/reports/2026-09-28-文档结构两级化与日期前置命名.md)。

## 常见入口

- 部署与重启服务：[macOS部署指南](guides/macOS部署指南.md)。
- 前后端联调与交付质量验收：[前后端联调测试指南](guides/前后端联调测试指南.md)。
- 模型服务中心日常配置与运维：[使用手册](guides/模型服务中心使用手册.md)、[迁移与运维指南](guides/模型服务中心迁移与运维指南.md)。
- 代码目录与模块边界：[系统完整架构](engineering/architecture/系统完整架构.md)。
- 工程规范：[规范索引](engineering/standards/README.md)。
- 当前方向与阶段：[项目整体路线图](delivery/plans/2026-08-01-项目整体路线图-题库到讲义.md)。
- 历史教训与规避规则：[教训账本](教训账本.md)。
