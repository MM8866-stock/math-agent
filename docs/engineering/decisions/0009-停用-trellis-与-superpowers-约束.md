# ADR-0009: 停用强制插件流程，按需使用 Superpowers 文档技能

**日期**: 2026-09-21
**最后修订**: 2026-09-25（按需恢复设计与计划能力，直接修订本 ADR）
**状态**: 已接受
**替代**: ADR-0005（多 Agent 协作架构）、ADR-0006（收敛到 Trellis 主线）、ADR-0007（迁移到 Superpowers 主线）、ADR-0008（Superpowers 切回上游正版 v6.3.0）

## 背景

2026-09-21 清理时，项目已不再依赖 Trellis 与 Superpowers 插件，但仓库里仍留着两类为它们服务的约束：

1. **插件流程约束** —— `AGENTS.md` 的「Superpowers 启用策略 / 可按需使用的 skill」、`docs/superpowers/**` 各实施计划开头的 `REQUIRED SUB-SKILL` 指令、`plans/README.md`「实施计划必须由 Superpowers writing-plans 生成」、`specs/README.md`「新功能必须使用 Superpowers brainstorming」、`docs/engineering/standards/README.md`「供 Superpowers 读取」、`AGENTS.md` 对 `.trellis/` 的说明。
2. **子 Agent 显式约束** —— `AGENTS.md`「子 Agent 模型策略」整节（模型矩阵 + 推理强度上限 medium）、`.claude/agents/` 与 `.codex/agents/` 各四个角色定义、`.codex/config.toml` 的 `multi_agent` 与 `default_subagent_model`/`default_subagent_reasoning_effort`、`docs/superpowers/` 里的轻量 Multi-agent 设计与 Goal 账本机制、`frontend/AGENTS.md`「所有 agent、子 agent 和并行 agent」措辞。

当时这些约束的前提（插件已安装并启用、固定角色实例、Goal 账本驱动恢复）都不再成立，继续保留只会让新会话按不存在的机制行事，属文档漂移。ADR-0008 已记录的事实可佐证：Fork 路线从未在任何宿主真正启用。

2026-09-25，用户明确要求按需恢复 Superpowers 的文档设计与计划能力，并要求修改本 ADR、不新增决策日志。本次保留去强制化的原则，只恢复可选文档工作流；下方 2026-09-21 的实施和宿主记录作为历史证据保留，不代表当前插件状态。

## 决策

**停用强制插件流程，仅按需使用 Superpowers 的设计与计划技能；不恢复 Trellis 或原有子 Agent 显式约束。**

- 默认仍按工程需要澄清范围、系统化排查和纵向交付；跨会话大改动先写计划，小修不强制生成成套文档。
- `brainstorming` 用于需要方案比较和需求澄清的中大型新功能，或用户点名的设计任务；`writing-plans` 用于已确认设计对应的实施计划。不自动恢复其他插件流程或执行代码。
- 调用前必须确认当前会话实际提供技能并读取真实说明，不能把目录存在或历史安装记录当作已加载。未提供时如实说明，并可按普通流程交付同类文档；用户要求必须使用插件时不能静默替代。
- 只在当前运行时与用户约束允许的范围内使用技能；遇到不兼容的强制步骤先说明，不假装完成完整技能流程。宿主的安装、启用、升级或卸载是独立操作，不由文档约定自动触发。
- 子 Agent 的使用与模型选择继续交给运行时和用户当前配置，不恢复固定角色模板、并发/嵌套上限、模型矩阵、推理等级或额外评审轮次。
- 新建独立功能设计统一归档到 `docs/superpowers/specs/`，对应实施计划到 `docs/superpowers/plans/`，实际实施、测试与分析报告到 `docs/reports/`；无论是否使用插件，同类新文档使用同一入口。
- 现有设计与计划仍是有效业务事实源，默认原位更新，不自动迁移或复制。`docs/design/` 保留模块参考与既有设计，`docs/planning/` 保留路线图和既有专题；迁移另行确认并更新引用。
- 2026-09-21 对 `.trellis/`、`.superpowers/` 忽略项及纯插件流程文件的处理保持不变，不恢复已删除的角色、Goal 账本模板或强制子技能指令。
- ADR-0005～0008 保留作为历史证据；本次在 ADR-0009 内修订当前决策，不新增 ADR 编号。

### 文档职责

| 文档 | 内容与边界 |
| --- | --- |
| 设计 | 目标、非目标、方案取舍、接口/状态、流程及验收条件；明确草案、待评审、已批准或已实施 |
| 实施计划 | 引用已确认设计，写明文件、接口、步骤、验证命令与提交边界，不大段复制设计或把计划当执行结果 |
| 实施/测试报告 | 记录实际改动、执行的检查、证据与未完成项，不把未运行测试写成通过 |

生成方式是可选工具，文档职责和事实准确性是工程约定。补图、修改条款、简单修复和更新报告不因此被升级成完整设计流程。

## 备选方案

### 方案 A：保留约束，只在文档里标注「已停用」

- **优点**：改动最小，历史可读性最好。
- **缺点**：约束条文仍在活动事实源里（`AGENTS.md`、角色定义、配置项会被工具直接读取并生效），标注不阻止它实际起作用。文档漂移不消除。

### 方案 B：删除整个 `docs/superpowers/` 目录

- **优点**：一次清干净，目录名不再误导。
- **缺点**：会连带删除题库 V1、模型服务中心等真实业务设计与计划，损失远大于收益。

### 方案 C（2026-09-21 采纳）：删除约束条文与纯流程文档，保留业务内容与历史 ADR

- **优点**：活动事实源里不再有失效机制；业务设计与决策历史完整保留。
- **缺点**：`docs/superpowers/` 目录名仍带插件名，与内容不完全匹配（重命名会牵动大量跨文档引用，本次不做）。

### 方案 D（2026-09-25 修订采纳）：仅按需恢复设计与计划技能

- **优点**：保留结构化设计和可执行计划的收益，不要求每次小改动经过完整插件流程；同类新文档有统一归档入口。
- **代价**：不同宿主的技能可用性仍需实查，不能仅靠仓库说明保证插件已启用；历史目录暂不批量迁移。

## 影响

### 积极影响

- 中大型设计可以按需使用文档技能；小改动继续直接交付，不强制调用插件或重复生成文件。
- 不恢复「三个子 Agent 上限」「推理强度不得超过 medium」「所有计划必须由 writing-plans 生成」等仓库级硬约束。
- 新设计、计划与实际报告分工明确，避免同一主题在多个目录出现可编辑的“最新版本”。

### 代价与风险

- **宿主可用性差异**：技能由当前会话提供，不能根据 2026-09-21 的安装表推断现在能调用；不可用时需如实说明。
- **历史目录重叠**：已有业务文档保留原位，新建独立设计与计划使用统一入口；未经确认不复制或搬迁历史文档。
- **目录名称不等于工具要求**：`docs/superpowers/` 继续作为文档归档路径，不能仅凭路径触发插件流程。

## 实施记录（2026-09-21）

分支 `chore/remove-trellis-superpowers-constraints`，从 `main`（`1ed5b96`）切出。

| 类别 | 处理 |
|---|---|
| `AGENTS.md` | 「开发方式」去插件化；删除「子 Agent 模型策略」整节；删除 `.trellis/` 条款 |
| `frontend/AGENTS.md` | 删除「所有 agent、子 agent 和并行 agent」措辞 |
| `.claude/agents/*.md`（4）、`.codex/agents/*.toml`（4） | 删除 |
| `.claude/settings.json` | 删除（内容只剩 superpowers 插件启用项） |
| `.codex/config.toml` | 删除 `[features] multi_agent` 与 `[agents]` 两节，仅保留 `project_doc_fallback_filenames` |
| `docs/superpowers/specs/2026-07-14-multi-agent-management-design.md`、`plans/2026-07-15-multi-agent-management.md` | 删除 |
| `docs/superpowers/specs/2026-07-15-superpowers-ultra-fork-design.md`、`plans/2026-07-15-superpowers-ultra-fork.md` | 删除 |
| `docs/superpowers/runs/README.md` | 删除（Goal 账本模板）；`2026-07-17-question-bank-v1-macos-goal.md` 保留为历史验证证据 |
| `docs/superpowers/plans/**`、`specs/README.md`、`plans/README.md` | 删除 `REQUIRED SUB-SKILL` 指令与插件强制措辞，README 回归纯索引 |
| `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md` | 删除 Agent 并发/复用/Review 条款，保留 V1 阻塞标准与测试分层 |
| `docs/engineering/standards/README.md` | 去掉「供 Superpowers 读取」与 `.trellis/spec/` 迁移说明 |
| `.claude/hooks/block-dangerous.ps1` | 已由早前的 `dev` 分支删除，本次无需处理 |
| `.trellis/`、`.superpowers/` | 保留在磁盘，不受 git 管理 |

## 宿主处置（2026-09-21 历史记录）

以下安装状态与备选处置仅是 2026-09-21 的记录，不代表当前宿主状态，也不是本次按需恢复时应执行的卸载步骤。2026-09-25 修订只涉及仓库约定，未修改任何宿主插件配置。

2026-09-21 实测：

| 宿主 | 插件 | 状态 |
|---|---|---|
| Claude Code | `superpowers@superpowers-marketplace` v6.3.0 | 仍记录在 `~/.claude/plugins/installed_plugins.json`，scope=project，`projectPath` 指向本仓库。项目级 `.claude/settings.json` 的 `enabledPlugins` 开关已随本次改动删除，但**用户级安装记录仍在** |
| WorkBuddy AI | `superpowers@superpowers-upstream` | `~/.workbuddy-ai/settings.json` 的 `enabledPlugins` 为 `true`，属用户级启用，不受仓库改动影响，**确定仍生效** |
| Codex | — | `~/.codex/config.toml` 无 `[plugins."superpowers@…"]` 条目，未启用；但 `~/.codex/plugins/cache/` 下仍有 `superpowers-dev`、`superpowers-zh-dev` 两份孤儿缓存 |

本地 fork 仓库 `/Users/mac/Documents/project/superpowers`（HEAD `05e914e`，`6.3.0-ultra.1`）仍在，未删除。

**未实测项**：项目级开关缺失后 Claude Code 是否仍加载该插件，需开一个该宿主的会话才能验证，本次未做。

**本次不卸载的理由**：卸载操作发生在仓库之外，会影响该宿主下的其他项目，超出本次授权范围。

**当时列出的可选后续**（未执行，需用户单独决定，不属于本次按需恢复）：

1. Claude Code：`claude plugin uninstall superpowers@superpowers-marketplace -s project`；
2. WorkBuddy AI：从 `~/.workbuddy-ai/settings.json` 的 `enabledPlugins` 移除 `superpowers@superpowers-upstream`；
3. Codex：清理两份孤儿缓存；
4. 全部保持现状——仓库不依赖插件，宿主里留着只是多出自动触发提示，不构成约束。

## 本次修订范围（2026-09-25）

- 在本 ADR 中调整当前决策，保留原文件名、编号及 2026-09-21 的实施记录；同步项目协作说明、文档目录说明和 ADR 索引。
- 不迁移既有技术方案、实施计划或报告，不修改业务代码，不恢复全局插件配置及已删除的强制流程文件。
- 当前 PI-Desktop 会话未列出可调用的 Superpowers skill，能力查询也未找到对应工具。因此此次恢复的是仓库的按需使用约定，不宣称已安装插件或实际运行 `brainstorming` / `writing-plans`。

## 文档归位记录（2026-09-28）

按用户明确要求执行一次文档归位，属决策中“迁移另行确认并更新引用”的例外，不改变本 ADR 的其他条款：

- `docs/planning/` 原有 14 篇按类型归位：8 篇计划迁入 `docs/superpowers/plans/`，4 篇专题设计与验收标准迁入 `docs/superpowers/specs/`，1 篇实施记录迁入 `docs/reports/`，项目整体路线图留在 `docs/planning/`。该目录现只保留路线图。
- 三个归档目录（`specs/`、`plans/`、`reports/`）的文件命名统一为 `主题-YYYY-MM-DD.md`，取代此前的 `YYYY-MM-DD-<topic>[-design].md`。
- 引用同步：分轮脚本改写共 183 处路径（相对链接、反引号裸路径、链接文字），另手工修正 1 处深度错误；同步本 ADR 之外的活跃事实源（`AGENTS.md`、根 `README.md`、三个目录 README、报告索引）。
- 有意不改写：ADR-0008、本 ADR 上方 2026-09-21 实施记录表里的旧路径，它们记录的是当时的动作。`docs/delivery/reports/planning/2026-06-17-文档规划整理摘要.md` 已于 2026-09-29 删除，不再作为保留旧路径的载体。
- 完整映射与验证证据见[文档目录归位与命名统一](../../delivery/archive/reports/2026-09-28-文档目录归位与命名统一.md)。

同日按用户确认执行第二次归位，同样属“迁移另行确认”的例外：

- `docs/superpowers/specs/`、`docs/superpowers/plans/`、`docs/superpowers/runs/` 上移为 `docs/specs/`、`docs/plans/`、`docs/runs/`，`docs/superpowers/` 目录不再存在。触发原因是本 ADR“方案 A”已知的缺点：目录名仍带插件名，与内容不匹配；内容与流程未变，设计与计划的按需使用约定不受影响。
- 引用同步：40 处链接目标与 25 处反引号路径／front matter 路径改写，含相对深度重算；不改写 ADR-0007、0008、本 ADR 上文与实施记录表，以及 `docs/delivery/reports/2026-09-28-文档目录归位与命名统一.md` 里的映射内容，它们记录的是当时的路径。
- 当前归档路径以[文档规范](../standards/docs-guidelines.md)为准。映射与验证见[文档目录第二次归位](../../delivery/archive/reports/2026-09-28-文档目录第二次归位.md)。

同日按用户确认追加两项整理（同样属“迁移另行确认”的例外）：

- `docs/planning/` 改名为 `docs/roadmap/`，因为它与实施计划目录 `docs/plans/` 只差几个字母、容易读错；目录内仍只放项目级路线图。
- 清理历史工作树：7 个已并入 `main` 的工作树（`dev`、`feat/*`、`codex/*`、`claude/*`）与 3 个未注册残留目录一并删除，两个带未提交改动的工作树先存储备份（`git stash` 与补丁）再删；`~/.codex/worktrees/crop-review-ui` 的 HEAD 未并入 `main`，保留未动。详见[目录改名与工作树清理](../../delivery/archive/reports/2026-09-28-目录改名与工作树清理.md)。

同日再按用户确认做第三次整理，同样属“迁移另行确认”的例外：

- 目录两级化：`docs/` 顶层由 11 个目录合并为 `guides/`、`engineering/`（`standards/`、`architecture/`、`decisions/`）、`delivery/`（`specs/`、`plans/`、`reports/`）三类；原 `design/` 按参考型并入 `engineering/architecture/`、按归档型并入 `delivery/specs/`，`reviews/` 并入 `delivery/reports/`，`roadmap/`、`runs/` 并入 `delivery/plans/`。
- 命名：归档型文件名由 `主题-YYYY-MM-DD.md` 改为 `YYYY-MM-DD-主题.md`（日期在前，便于排序），共 60 个文件；参考型、滚动记录、模板与 ADR 不变。
- 索引与规范同步：新增 `engineering/README.md`、`delivery/README.md` 两级导航，重写 `docs/README.md`，更新《文档规范》第 2、3、7 节。映射与验证见[文档结构两级化与日期前置命名](../../delivery/archive/reports/2026-09-28-文档结构两级化与日期前置命名.md)。

## 后续评估

后续按实际任务评价设计清晰度、计划可执行性和额外流程成本。若小改动被迫重复讨论、拆分无关文档或触发未要求的子代理流程，应收缩使用范围，不恢复整套历史机制。

更换宿主或准备实际使用技能时，核对当前技能是否提供并读取相应版本；不得将上面的历史安装记录当成已启用的证明。
