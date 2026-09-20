# ADR-0009: 停用 Trellis 与 Superpowers 插件约束，删除子 Agent 显式约束

**日期**: 2026-09-21
**状态**: 已接受
**替代**: ADR-0005（多 Agent 协作架构）、ADR-0006（收敛到 Trellis 主线）、ADR-0007（迁移到 Superpowers 主线）、ADR-0008（Superpowers 切回上游正版 v6.3.0）

## 背景

项目已不再使用 Trellis 与 Superpowers 插件，但仓库里仍留着两类为它们服务的约束：

1. **插件流程约束** —— `AGENTS.md` 的「Superpowers 启用策略 / 可按需使用的 skill」、`docs/superpowers/**` 各实施计划开头的 `REQUIRED SUB-SKILL` 指令、`plans/README.md`「实施计划必须由 Superpowers writing-plans 生成」、`specs/README.md`「新功能必须使用 Superpowers brainstorming」、`docs/engineering/standards/README.md`「供 Superpowers 读取」、`AGENTS.md` 对 `.trellis/` 的说明。
2. **子 Agent 显式约束** —— `AGENTS.md`「子 Agent 模型策略」整节（模型矩阵 + 推理强度上限 medium）、`.claude/agents/` 与 `.codex/agents/` 各四个角色定义、`.codex/config.toml` 的 `multi_agent` 与 `default_subagent_model`/`default_subagent_reasoning_effort`、`docs/superpowers/` 里的轻量 Multi-agent 设计与 Goal 账本机制、`frontend/AGENTS.md`「所有 agent、子 agent 和并行 agent」措辞。

这些约束的前提（插件已安装并启用、固定角色实例、Goal 账本驱动恢复）都不再成立，继续保留只会让新会话按不存在的机制行事，属文档漂移。ADR-0008 已记录的事实可佐证：Fork 路线从未在任何宿主真正启用。

## 决策

**删除上述两类约束，不再在仓库内定义任何插件流程与子 Agent 调度规则。**

- 协作说明只保留与工具无关的工程习惯：开工前对齐范围、卡住时系统化排查、跨会话大改动先写计划。
- 子 Agent 的使用与模型选择完全交给运行时和用户当前配置，仓库不设角色模板、并发上限、嵌套深度、模型矩阵或推理强度上限。
- `docs/superpowers/` 目录保留：其中题库 V1、模型服务中心、组卷网导入等设计与计划是真实业务事实源，与插件无关。仅删除纯插件流程文档（轻量 Multi-agent 设计与计划、Ultra Fork 设计与计划、Goal 账本模板）。
- `.trellis/`（120 个文件）与 `.superpowers/` 均未受 git 管理且已在 `.gitignore` 中，按用户要求保留在磁盘，仅删除仓库文档对它们的引用。`.gitignore`/`.dockerignore` 的忽略项保留，避免这些目录重新进入版本控制。
- ADR-0005～0008 保留原文不动，作为决策链历史证据；本 ADR 为其终点。

## 备选方案

### 方案 A：保留约束，只在文档里标注「已停用」

- **优点**：改动最小，历史可读性最好。
- **缺点**：约束条文仍在活动事实源里（`AGENTS.md`、角色定义、配置项会被工具直接读取并生效），标注不阻止它实际起作用。文档漂移不消除。

### 方案 B：删除整个 `docs/superpowers/` 目录

- **优点**：一次清干净，目录名不再误导。
- **缺点**：会连带删除题库 V1、模型服务中心等真实业务设计与计划，损失远大于收益。

### 方案 C（采纳）：删除约束条文与纯流程文档，保留业务内容与历史 ADR

- **优点**：活动事实源里不再有失效机制；业务设计与决策历史完整保留。
- **缺点**：`docs/superpowers/` 目录名仍带插件名，与内容不完全匹配（重命名会牵动大量跨文档引用，本次不做）。

## 影响

### 积极影响

- 新会话不会再看到「三个子 Agent 上限」「推理强度不得超过 medium」「必须用 writing-plans 生成计划」等无法落地的要求。
- `.codex/config.toml` 不再固定子 agent 模型与推理等级，运行时选择不被项目级默认值覆盖。
- 协作说明从「插件流程手册」回到「项目工程事实」，`AGENTS.md` 由 52 行降到 41 行。

### 代价与风险

- **失去成文的协作边界**：并发上限、单写者、独立 worktree、里程碑一次 Review 这些规则不再有文字依据，多 agent 并行写同一工作区的冲突防护退回到运行时与人工判断。若之后确实出现并行写冲突，需要重新写一条最小约定，而不是恢复整套机制。
- **`.trellis/` 失去说明**：该目录仍在磁盘上，但 `AGENTS.md` 不再说明它是历史档案。它已被 `.gitignore` 忽略，不会出现在受控文件列表中；误读风险由此缓解而非消除。
- **目录名与内容不一致**：`docs/superpowers/` 里已不含插件流程文档，但名字仍是插件名。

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

## 宿主处置

本次改动只涉及仓库内容。三个宿主的插件安装状态不在本次授权范围内，但必须显式交代——否则会出现与 ADR-0008 相反方向的漂移：**仓库已声明不再使用，机器上仍在加载**。

2026-09-21 实测：

| 宿主 | 插件 | 状态 |
|---|---|---|
| Claude Code | `superpowers@superpowers-marketplace` v6.3.0 | 仍记录在 `~/.claude/plugins/installed_plugins.json`，scope=project，`projectPath` 指向本仓库。项目级 `.claude/settings.json` 的 `enabledPlugins` 开关已随本次改动删除，但**用户级安装记录仍在** |
| WorkBuddy AI | `superpowers@superpowers-upstream` | `~/.workbuddy-ai/settings.json` 的 `enabledPlugins` 为 `true`，属用户级启用，不受仓库改动影响，**确定仍生效** |
| Codex | — | `~/.codex/config.toml` 无 `[plugins."superpowers@…"]` 条目，未启用；但 `~/.codex/plugins/cache/` 下仍有 `superpowers-dev`、`superpowers-zh-dev` 两份孤儿缓存 |

本地 fork 仓库 `/Users/mac/Documents/project/superpowers`（HEAD `05e914e`，`6.3.0-ultra.1`）仍在，未删除。

**未实测项**：项目级开关缺失后 Claude Code 是否仍加载该插件，需开一个该宿主的会话才能验证，本次未做。

**本次不卸载的理由**：卸载操作发生在仓库之外，会影响该宿主下的其他项目，超出本次授权范围。

**可选后续**（未执行，需用户决定）：

1. Claude Code：`claude plugin uninstall superpowers@superpowers-marketplace -s project`；
2. WorkBuddy AI：从 `~/.workbuddy-ai/settings.json` 的 `enabledPlugins` 移除 `superpowers@superpowers-upstream`；
3. Codex：清理两份孤儿缓存；
4. 全部保持现状——仓库不依赖插件，宿主里留着只是多出自动触发提示，不构成约束。

## 后续评估

若之后出现多 agent 并行写同一工作区导致的实际冲突或返工，再按当时的真实需要补一条最小约定（单写者或独立 worktree），不恢复本次删除的整套角色、并发与账本机制。

宿主侧若始终不卸载，需接受「仓库不要求、工具仍提示」的长期并存；该并存不影响仓库内容的正确性，但每次换宿主时应按上节表格重新核对实际状态，不以本文记录的时点状态为准。
