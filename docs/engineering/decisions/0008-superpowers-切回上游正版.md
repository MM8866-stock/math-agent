# ADR-0008: Superpowers 从 GPT-5.6 Ultra Fork 切回上游正版 v6.3.0

**日期**: 2026-09-14  
**状态**: 已替代（被 [ADR-0009](0009-停用-trellis-与-superpowers-约束.md) 替代，2026-09-21）  
**收窄**: ADR-0007（主线仍是 Superpowers，仅「用哪一份 superpowers」被本 ADR 收窄）  
**替代**: 2026-07-15 Ultra Fork 路线（设计 `docs/superpowers/specs/2026-07-15-superpowers-ultra-fork-design.md`、计划 `docs/superpowers/plans/2026-07-15-superpowers-ultra-fork.md`；两份文档已随 ADR-0009 删除）

## 背景

ADR-0007 确立 Superpowers 为唯一开发主线。2026-07-15/16，项目基于上游 `obra/superpowers` `v6.1.1`（`d884ae04`）建立自有 Fork「GPT-5.6 Ultra Fork」，fork 版本 `6.1.1-ultra.1`，仓库 `MM8866-stock/superpowers`，改写 brainstorming / writing-plans / SDD 以适配 GPT-5.6 Ultra 的长周期工程执行。

**2026-08-28 该 Fork 已被追平上游并继续加 Ultra 语义**：本地克隆 `/Users/mac/Documents/project/superpowers` 当前版本 `6.3.0-ultra.1`，HEAD `05e914e merge: integrate upstream v6.3.0 semantically`，含 `v6.3.0` tag，remote 同时配置 `origin`（fork）与 `upstream`（`obra/superpowers`）。

因此，**Fork 与官方正版处于同一上游世代（v6.3.0）**，二者的差异只在 Ultra 语义改写，不是版本代差。

真正的问题不在版本，而在**落地**：这条 Fork 路线从未在本机任何宿主中真正启用。2026-09-14 实测证据：

- **Claude Code**：`~/.claude/plugins/installed_plugins.json` 为 `{"version": 2, "plugins": {}}`，空。
- **WorkBuddy AI**：`~/.workbuddy-ai/plugins/installed_plugins.json` 无 superpowers 记录，`~/.workbuddy-ai/settings.json` 的 `enabledPlugins` 也没有。
- **Codex**：`codex plugin marketplace list` 只注册了 `openai-primary-runtime`、`openai-bundled`、`openai-curated` 三个市场，**没有** `superpowers-dev`；`~/.codex/config.toml` 中没有任何 `[plugins."superpowers@…"]` 条目。官方正版 `superpowers@openai-curated-remote` `v6.3.0` 状态为 **not installed**。仅存两份**孤儿缓存**：`~/.codex/plugins/cache/superpowers-dev/superpowers/6.3.0-ultra.1`（2026-08-30 写入）与 `superpowers-zh-dev/superpowers/6.1.1-ultra.1`（2026-07-17 写入，中文译本），对应市场均已不在注册表中，且无 `.in_use` 标记。
- 项目 `.claude/settings.json` 中的 `"superpowers@superpowers-dev": true` 是**悬空引用**——`superpowers-dev` 市场在任何宿主都未注册，该条目实际没有启用任何东西。
- WorkBuddy 官方市场 `codebuddy-plugins-official` 内置的 superpowers 为 `v4.0.3`（2025-12-26），**比 Fork 的 6.3.0-ultra.1 落后两个大版本**；且上游 `v6.3.0` 不含 WorkBuddy 所需的 `.codebuddy-plugin/` 清单。

即：文档描述的工作流与机器实际状态长期不一致（文档漂移），Fork 的维护投入没有换来任何实际可用的插件。

## 决策

自 2026-09-14 起，**放弃 Ultra Fork 作为活动主线，改用上游正版 `obra/superpowers` `v6.3.0`，并在宿主中实际安装并强制启用**。

- **Claude Code**：走官方 CLI 安装——市场 `superpowers-marketplace`（`obra/superpowers-marketplace`），插件 `superpowers@superpowers-marketplace` `v6.3.0`，scope 为 project，状态 enabled。
- **WorkBuddy AI**：该宿主无插件 CLI，以本地目录市场 `superpowers-upstream` 镜像上游 `v6.3.0` 后手工注册，插件 ID `superpowers@superpowers-upstream`，写入 `enabledPlugins` 强制启用。
- 删除项目 `.claude/settings.json` 中指向失效市场的 `superpowers@superpowers-dev` 条目。
- **Codex 本次未改动**：保持未启用状态，理由与后续处置见「Codex 的处置」。

## 备选方案

### 方案 A：使用 WorkBuddy 官方市场内置的 v4.0.3

- **优点**：应用原生可管理，最稳定，无需手工维护镜像。
- **缺点**：`v4.0.3` 比 Fork 的 `6.3.0-ultra.1` 落后两个大版本，属**降级**而非更新；同样丢失 Ultra 适配。
- **结论**：未采纳。

### 方案 B：继续维护 Ultra Fork（`6.3.0-ultra.1`）

- **优点**：保留针对 GPT-5.6 Ultra 改写的 brainstorming / writing-plans / SDD 语义，且与上游同代，不落后版本。
- **缺点**：需持续跟进上游、维护 fork 仓库与发布链路；而**它在三个宿主中从未被启用过**，实际收益为零。收益不是"未来可能没有"，而是"至今没有"。
- **结论**：未采纳。**但这是本 ADR 中最可逆的一条**——fork 仍在本地与远端可用，随时可重新启用。

### 方案 C（采纳）：上游正版 v6.3.0 + 实际启用

- **优点**：上游持续维护、许可与署名清晰（MIT / Jesse Vincent）；Claude Code 与 Codex 都有官方渠道可安装、可升级；避免自维护 fork 的跟进成本。
- **缺点**：**丢失 Fork 中针对 GPT-5.6 Ultra 的流程改写**，SDD 与 writing-plans 回到上游默认语义——即 Ultra Fork 设计文档第 1 节列出的那些痛点。
- **风险**：WorkBuddy 侧为手工注册，见下文。

## 影响

### 积极影响

- Claude Code 与 WorkBuddy AI 的插件状态从「悬空引用 + 未安装」变为「已安装 + 已启用」，文档与事实重新对齐。
- 脱离自维护 fork 的跟进成本，并可用官方 CLI 持续升级（`claude plugin update superpowers@superpowers-marketplace`）。
- 代码审查等流程回到上游经过更广泛验证的默认语义。

### 代价与风险

- **流程语义回退，且这是同代互换而非升级**：Fork 与官方同为 v6.3.0 世代，本次切换没有获得任何版本收益，只获得了「可维护性」和「实际可用」，代价是 Ultra 语义。Ultra Fork 设计文档第 1 节列出的长任务痛点重新生效——每 Task fresh Agent 重复读上下文、每 Task 审查交接过多、计划微任务化、Reviewer 越界提生产级边界、长任务墙钟时间偏高等。当前依靠 `AGENTS.md` 的按需启用策略与人工判断缓解，没有 fork 级改写兜底。
- **WorkBuddy 侧为手工注册**：缓存目录缺 `.in_use` 标记，可能被应用的「在用清扫」机制（`plugins/.last_inuse_sweep`、缓存目录中的 `.in_use/` 与 `.orphaned_at`）回收。若插件消失，重跑注册脚本即可恢复。
- **Hook 兼容性未做端到端验证**：上游 `hooks/hooks.json` 使用 `${CLAUDE_PLUGIN_ROOT}` 变量。判断依据仅为「官方市场内置版同样使用该变量」，属推断而非实测。
- **本地改动需在升级时重复**：上游 `v6.3.0` 不含 `.codebuddy-plugin/`，镜像时补了该清单并剥离其它宿主清单目录。每次升级都要重做这一步。

## Codex 的处置

Codex 是本项目实际使用的第三个宿主（`.codex/config.toml` 配了 `multi_agent` 与四个子 Agent，`AGENTS.md` 有子 Agent 模型策略），因此本 ADR 必须显式交代其状态，不能默认它「和另外两个一样」。

**当前状态：未启用。** 具体是「装了但没启用」还是「没装」需要区分：

- 官方正版 `superpowers@openai-curated-remote` `v6.3.0` 在 Codex 的远程目录里**可见但未安装**。
- 两份 Fork 缓存（`superpowers-dev/6.3.0-ultra.1`、`superpowers-zh-dev/6.1.1-ultra.1`）是**历史残留**：市场注册已消失，配置里无启用项，属孤儿目录。

**本次不改动的理由**：用户在 2026-09-14 的授权范围是两个宿主（Claude Code + WorkBuddy AI）；Codex 侧的启用会引入第三个宿主的行为差异，且 Codex 已有 `AGENTS.md` 的子 Agent 策略在管，不宜顺手改。

**可选后续**（未执行，需用户决定）：

1. `codex plugin add superpowers@openai-curated-remote` —— 装官方正版，三宿主语义统一；
2. 重新注册 `superpowers-dev` 市场并启用 Fork —— 保留 Ultra 语义，仅 Codex 使用；
3. 清理两份孤儿缓存，保持 Codex 无 superpowers。

## 受影响的文档

以下文档记录的是 Fork 路线，不再代表活动工作流。其中前两份已随 ADR-0009（2026-09-21）从仓库删除，内容可在本 ADR 之前的 Git 历史中追溯：

- `docs/superpowers/specs/2026-07-15-superpowers-ultra-fork-design.md`
- `docs/superpowers/plans/2026-07-15-superpowers-ultra-fork.md`
- `docs/engineering/decisions/0007-迁移到-superpowers-开发主线.md`——主线选择本身仍有效，仅「使用哪一份 superpowers」被本 ADR 收窄。

## 实施记录（2026-09-14）

| 宿主 | 安装方式 | 插件 ID | 版本 | 范围 | 状态 |
|---|---|---|---|---|---|
| Claude Code | `claude plugin install`（官方 CLI） | `superpowers@superpowers-marketplace` | 6.3.0 | project | enabled |
| WorkBuddy AI | 本地目录市场镜像 + 手工注册 | `superpowers@superpowers-upstream` | 6.3.0 | user | 已注册，待重启验证 |
| Codex | — | — | — | — | **未启用**（本次不改动） |

- 上游版本核实：`v6.3.0`，commit `b36e0829c6d0140e93cfef2ca599b1b07d4a7797`。
- Fork 版本核实：`6.3.0-ultra.1`，HEAD `05e914e`，本地克隆 `/Users/mac/Documents/project/superpowers`。
- 备份：`~/.workbuddy-ai/backups/superpowers-20260914-160818/`。
- 注册脚本与说明：`~/.workbuddy-ai/scripts/superpowers-upstream/`（`register.py`、`README.md`）。
- 技能数 14，SessionStart Hook × 1，上游源码未做修改。

## 后续评估

若在后续连续两个完整功能任务中，上游默认流程（每 Task fresh Agent + 每 Task 审查）重新造成明显的上下文重复与墙钟浪费，则本决策需要复审。候选方向：

1. 重新启用已有 Fork（`6.3.0-ultra.1`，与上游同代，无需升级基线）——成本最低；
2. 以 `AGENTS.md` 的按需启用策略加人工批处理粒度，替代 fork 级改写；
3. 只对 `subagent-driven-development` 与 `writing-plans` 做最小补丁，其余保持上游原样。

## 回滚

- **Claude Code**：`claude plugin uninstall superpowers@superpowers-marketplace -s project`，再从 `~/.claude/plugins/known_marketplaces.json` 移除 `superpowers-marketplace`。
- **WorkBuddy AI**：从 `~/.workbuddy-ai/backups/superpowers-20260914-160818/` 还原三个注册表文件（`settings.json`、`installed_plugins.json`、`known_marketplaces.json`）并重启应用。
- 两者回滚均不影响 Fork 仓库 `MM8866-stock/superpowers` 与本文档目录下的历史记录。
