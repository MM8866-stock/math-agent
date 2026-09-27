# 项目文档索引

本目录是项目文档中心。所有文档默认简体中文 Markdown；本索引只做导航，不重复各目录的规则说明。

## 目录职责

| 目录 | 内容 | 索引 |
|---|---|---|
| `architecture/` | 系统架构总览、目录与模块边界、专题流水线方案 | [README](architecture/README.md) |
| `decisions/` | 架构决策记录（ADR），编号式文件名 | [架构决策记录](decisions/架构决策记录.md) |
| `design/` | 模块参考与既有设计（含交互稿素材） | [README](design/README.md) |
| `engineering/` | 长期有效的工程规范与收敛约定 | [规范索引](engineering/standards/README.md) |
| `guides/` | 使用、部署、联调与验证指南 | [README](guides/README.md) |
| `planning/` | 项目级路线图 | [README](planning/README.md) |
| `reports/` | 实施、测试、排障、迁移与分析报告 | [报告索引](reports/README.md) |
| `reviews/` | 代码审查与修复记录 | — |
| `superpowers/` | 设计（`specs/`）与实施计划（`plans/`）归档，插件按需使用 | [设计索引](superpowers/specs/README.md)、[计划索引](superpowers/plans/README.md) |
| `教训账本.md` | 已验证问题与规避规则（滚动记录） | — |

## 归档规则

- 归档型文档（报告、审查、实施记录、专题设计/方案、目标账本等一次性产物）文件名用 `主题-YYYY-MM-DD.md`。
- 参考型文档（指南、手册、规范、架构总览、实现细节参考、滚动记录、模板、README）不带日期，长期原位维护。
- 架构决策记录用 `ADR-编号-标题.md`。
- 完整规则见 [AGENTS.md](../AGENTS.md)；文档目录的按类型归位与命名统一过程见[文档目录归位与命名统一-2026-09-28.md](reports/文档目录归位与命名统一-2026-09-28.md)。

## 常见入口

- 部署与重启服务：[macOS部署指南](guides/macOS部署指南.md)。
- 前后端联调与交付质量验收：[前后端联调测试指南](guides/前后端联调测试指南.md)。
- 模型服务中心日常配置与运维：[使用手册](guides/模型服务中心使用手册.md)、[迁移与运维指南](guides/模型服务中心迁移与运维指南.md)。
- 代码目录与模块边界：[系统完整架构](architecture/系统完整架构.md)。
- 工程规范：[规范索引](engineering/standards/README.md)。
- 当前方向与阶段：[项目整体路线图](planning/项目整体路线图-题库到讲义-2026-08-01.md)。
