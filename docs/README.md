# 项目文档索引

本目录是项目文档中心。文档默认简体中文 Markdown。先看下面的「怎么用」选目录；命名和归档规则不在这里重复。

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

## 怎么用

项目还在开发。文档按用途放，不是对外产品文档站，没有 howto / reference / topics 这一层。

| 目的 | 打开 | 不要当成现行说明 |
|---|---|---|
| 部署、重启、联调、按当前方式操作 | [`guides/`](guides/README.md) | `delivery/` 里的计划、设计和报告 |
| 看系统现在的结构，或写代码要守的规则 | [`engineering/`](engineering/README.md) | 设计里尚未落地的目标 |
| 继续一项还没做完的功能 | [`delivery/plans/`](delivery/plans/README.md) 里仍然有效的计划，以及它链接的设计 | 已从目录删除的旧方案；正文只在 Git 历史 |
| 核对某次改动当时做了什么、测过什么 | [`delivery/reports/`](delivery/reports/README.md) | 报告里的旧路径；那是当时的记录 |

- 手册只留一份。步骤变了就改 `guides/` 里的原文，不另存一份“最新手册”。
- 做过的设计和计划留在 `delivery/`，方便下次接着做。整篇已经不作数的，从目录和索引删掉，用 Git 历史当档案，不留死链。仍有一部分有效的，留在原位，在文内写明哪一段被后来的文档替代。
- ADR 被替代后仍留在 `engineering/decisions/`，只改状态，不删除。
- 命名、状态和索引规则只写在[文档规范](engineering/standards/docs-guidelines.md)。

## 归档规则

- 命名、归档与索引规则的唯一事实源是[文档规范](engineering/standards/docs-guidelines.md)；本文件不逐文件登记。
- 2026-09-28 目录整理历程：[按类型归位](delivery/reports/2026-09-28-文档目录归位与命名统一.md) → [`superpowers/` 上移](delivery/reports/2026-09-28-文档目录第二次归位.md) → [`planning` 改名 `roadmap` 与工作树清理](delivery/reports/2026-09-28-目录改名与工作树清理.md) → [两级化与日期前置命名](delivery/reports/2026-09-28-文档结构两级化与日期前置命名.md)。

## 常见入口

- 部署与重启服务：[macOS部署指南](guides/macOS部署指南.md)。
- 前后端联调与交付质量验收：[前后端联调测试指南](guides/前后端联调测试指南.md)。
- 模型服务中心日常配置与运维：[使用手册](guides/模型服务中心使用手册.md)、[迁移与运维指南](guides/模型服务中心迁移与运维指南.md)。
- 代码目录与模块边界：[系统完整架构](engineering/architecture/系统完整架构.md)。
- 工程规范：[规范索引](engineering/standards/README.md)。
- 当前方向与阶段：[项目整体路线图](delivery/plans/2026-08-01-项目整体路线图-题库到讲义.md)。
- 历史教训与规避规则：[教训账本](教训账本.md)。
