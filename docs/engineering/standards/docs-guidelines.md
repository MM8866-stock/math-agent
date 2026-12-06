# 文档规范

本文件是仓库文档规则的唯一事实源：[AGENTS.md](../../../AGENTS.md) 只保留入口与硬命令，各目录 README 只写该目录特有要求。规则与现存文档不一致时按规范执行；长期无价值的规则应删掉而不是留着。

## 1. 语言与基本形态

- 默认简体中文 Markdown（命令、路径、字段名与必要英文术语保留原文），UTF-8 编码，单个 `# 标题`（与文件名主题一致，不含日期和 `.md`）。
- 一篇文档只承担一件事：不把设计、计划和报告混写成一篇。

## 2. 归档位置与职责边界

顶层固定两级结构：`guides/`、`engineering/`、`delivery/`（另有 `docs/README.md` 与 `docs/教训账本.md`），不再新开顶层目录。

| 文档类型 | 位置 | 说明 |
|---|---|---|
| 功能设计与需求确认 | `docs/delivery/specs/` | 目标、非目标、方案取舍、接口/状态、验收条件 |
| 实施计划、路线图、目标账本 | `docs/delivery/plans/` | 引用已确认设计；文件、接口、步骤、验证命令、提交边界 |
| 实施、测试、排障、审查与分析报告 | `docs/delivery/reports/` | 近期验收、调研、归位记录与模板；分析放子目录 `analysis/`（不另建索引） |
| 已废弃、已替代、已冻结或已完结交付物 | `docs/delivery/archive/` | 下设 `specs/`、`plans/`、`reports/`；只读追溯，不作现行依据，不维护流水账索引 |
| 使用、部署、联调、运维指南 | `docs/guides/` | 操作型文档，写“怎么做”，只保留一份原地更新 |
| 长期工程规范与跨模块收敛约定 | `docs/engineering/standards/`、`docs/engineering/` | 规范集中于 `standards/`，跨模块边界放 `engineering/` 顶层 |
| 架构总览、模块参考与素材 | `docs/engineering/architecture/` | 描述当前系统；图片素材放 `architecture/assets/` |
| 架构决策记录（ADR） | `docs/engineering/decisions/` | 索引文件为《架构决策记录.md》（不放 README）；被替代后保留原文仅改状态 |
| 跨会话教训 | `docs/教训账本.md` | 已验证问题与规避规则，滚动追加 |

- 一份内容只有一个可编辑事实源：不把设计复制到计划或报告中，也不用“最新版”副本替代原位更新。
- 其它 git 工作树（`.worktrees/` 等）里的文档副本不参与引用同步，以 `main` 为准，用完即清理。

## 3. 命名与状态

| 类型 | 文件名规则 | 状态行要求 |
|---|---|---|
| 归档型（一次性设计、计划、报告） | `YYYY-MM-DD-主题.md`（日期前置） | 新增设计/计划必写一行状态（`草案` / `待用户评审` / `已批准` / `已实施`），状态变化在原文件更新 |
| 参考型（指南、规范、架构、模板、README） | 不带日期（模板以“模板”结尾） | 可不写 |
| 滚动记录（`教训账本.md` 等） | 不带日期，主题即用途 | 可不写 |
| ADR | `编号-标题.md`（正文 `# ADR-编号: 标题`） | `提议` / `已接受` / `已替代（被 ADR-xxxx 替代，YYYY-MM-DD）` / `已弃用` |
| 图片素材目录 | `assets/用途-YYYYMMDD/`，文件英文短横线小写 | — |

- 文件名定稿日期不随修订变化；2026-09-28 前的历史命名（如 `主题-YYYY-MM-DD.md`、`0005-multi-agent-collaboration-architecture.md`）按“历史记录不改写”保留原样。
- 整篇不再作为现行依据的设计、计划与早期过程报告用 `git mv` 迁入 `docs/delivery/archive/` 并同步更新相对链接与活跃索引。

## 4. 内容边界

| 类型 | 必须包含 | 不应包含 |
|---|---|---|
| 设计 | 目标、非目标、方案取舍、接口/状态/数据流、验收条件 | 实施日志、逐条命令记录 |
| 计划 | 依赖顺序、修改文件、接口约束、验证命令、验收条件、提交边界 | 大段复制的设计内容 |
| 报告 | 关联设计/计划、实际操作、验证结果、证据、未完成项 | 未运行的检查写成“通过”、把计划写成结果 |
| 指南 | 前置条件、步骤、判定口径、常见失败处理 | 一次性结论、临时数据 |

- 描述现状的文档（架构、规范、指南）写入路径、字段、接口和命令前必须对照当前源码核对（教训 L-0002）；数字与统计须可追溯来源。

## 5. 变更、归位与历史保护

- 文档默认原位维护，不自动搬迁；确需改名或搬迁时：**先取得用户确认 → 更新全部引用 → `git mv` 保留历史 → 在 `docs/delivery/reports/` 留归位记录**。
- 历史记录不改写：ADR 历史段、滚动日志与 `docs/delivery/archive/` 内的旧路径保持原样。

## 6. 自动化生成与门禁

文档结构、命名、编码、链接、`.md#L` 行号锚点、长期文档源码路径存在性、索引双向对账、条目长度（≤280 字符）与活跃目录弃用文档拦截，**全部由零依赖脚本机械强制**（详见 `scripts/check_docs.py`）：

1. **脚手架生成**（自动合规命名、头部与索引登记，`--dry-run` 预览）：
   ```bash
   python3 -S scripts/new_doc.py spec 主题 --summary "一句话范围与边界"
   python3 -S scripts/new_doc.py plan 主题 --summary "…" --related docs/delivery/specs/YYYY-MM-DD-设计.md
   python3 -S scripts/new_doc.py report|analysis 主题 --summary "…"
   python3 -S scripts/new_doc.py adr 主题
   ```
2. **本地提交前**：`.githooks/pre-commit` 在暂存区涉及 `docs/` 或 `*.md` 时自动运行 `scripts/check_docs.py` 与 `scripts/repository_preflight.py`（新克隆执行 `git config core.hooksPath .githooks`）。
3. **CI 门禁**：`.github/workflows/ci.yml` 运行脚本单测与全量 `python3 -S scripts/check_docs.py`（排查历史基线可用 `--no-baseline`）。

自动检查只覆盖结构与形式，不判断正文是否滞后于代码；涉及行为变更时仍须人工核对对应参考文档。

## 7. 临时产物与脱敏

- 临时脚本、备份与原始日志放会话 scratch，不写入 `docs/`；归档材料不得包含凭证、私钥、真实 Token 或私有原件（由 `scripts/repository_preflight.py` 拦截）。
- `.gitignore` 会静默忽略文件名含 `draft`、`temp`、`WIP`、`sensitive` 的文档及视频文件，正式文档不要使用这些命名。
