# ADR-0005: 多 Agent 协作架构（Supervisor + 权限分层 subagent）

**日期**: 2026-07-01
**状态**: 已替代（被 [ADR-0006](0006-收敛到-trellis-主线.md) 替代，2026-07-09）
**决策者**: danfan + Claude Code

> **替代说明（2026-07-09）**：本 ADR 描述的自定义多 Agent 模块（explorer / implementer / test-runner / code-reviewer / security-reviewer）已整体废弃，开发主线收敛到 Trellis。安全审查能力迁入 `.trellis/spec/backend/security-guidelines.md` 由 `trellis-check` 承接。本文保留为历史记录，不再生效。详见 ADR-0006。

## 背景

项目同时用 Claude Code 与 Codex 两套 AI 工具开发。AI 自主改代码带来两类风险：

1. **写冲突 / 越权** —— 多个 agent 同时改同一处、或探索类 agent 顺手改代码，导致改动不可控、互相覆盖。
2. **破坏性操作** —— `rm -rf`、`git reset --hard`、`git push --force`、改 `.env` / 依赖锁、回滚迁移等，一旦误触代价高且难恢复。

需要一套**跨两个工具共享**、且不依赖 agent "自觉"的协作约束。

## 决策

采用 **Supervisor + SubAgent** 架构，规则事实源写在 `AGENTS.md`「多 Agent 协作规范」一节，两个工具各自落地：

- **角色与权限边界**：Supervisor（主会话，唯一裁决）+ explorer / implementer / test-runner / code-reviewer / security-reviewer 五个专项角色。
- **三条铁律**：写权限单点（只有 implementer 能写）、裁决权单点（子 agent 只交 evidence）、只读角色物理无写权（靠配置而非口头）。
- **落地**：
  - Claude Code：`.claude/agents/*.md`（frontmatter 限定 tools，只读角色不给 Edit/Write）+ `.claude/settings.json` PreToolUse hook 硬拦危险操作。
  - Codex：`.codex/config.toml` 用 `sandbox_mode`（read-only / workspace-write）从内核层物理隔离写权限 + `.codex/hooks/quality-gate.ps1` 跑确定性门禁。
- **质量门禁**：与 `.github/workflows/ci.yml` 一致，作为"最终一致性靠工程事实"的 Validator。

## 备选方案

### 方案 A：只靠 prompt / CLAUDE.md 约束（软约束）
- **优点**：零配置，改一行字即可。
- **缺点**：prompt 是软约束，agent 会忽略或被绕过；越权和破坏性操作仍可能发生。无法满足"物理隔离写权"。

### 方案 B：Supervisor + 权限分层 subagent + 硬护栏（选中）
- **优点**：写权限单点物理隔离；危险操作被 hook / sandbox 内核层拦截；规则跨 Claude + Codex 共享一份事实源，不分裂成两套标准。
- **缺点**：配置成本较高（agent 定义 + hook 脚本 + sandbox profile）；hook 子串匹配需要小心误伤（见 L-0004）。

### 方案 C：完整分布式任务系统（Task Registry + Lease Lock + Idempotency Key）
- **优点**：理论上最严谨，能防重复执行、保证幂等。
- **缺点**：当前单人 + 两工具的开发规模下过度工程。先落地权限边界与硬护栏，待真正出现并行写需求（多 worktree）再引入。

## 决策依据

- **软约束不可靠**：核心诉求是"不靠 agent 自觉"，必须用 hook（Claude）/ sandbox（Codex）做硬约束。
- **一份事实源**：两个工具规则若各写各的会分裂，因此统一收敛到 `AGENTS.md`，`.claude/` 与 `.codex/` 只是落地实现。
- **门禁复用 CI**：避免"开发门禁"和"CI 门禁"两套标准，直接对齐 `ci.yml`。
- **规模匹配**：当前不需要完整分布式任务账本，按需演进。

## 影响

- **积极影响**：探索类 agent 物理无法改代码；危险命令 / 敏感文件写入被拦；两工具行为一致；改完自动跑对应门禁。
- **消极影响**：新增配置文件需随规则演进维护；hook 脚本必须保持纯 ASCII（见 L-0003）。
- **风险**：hook 子串匹配可能误伤含危险词的正常命令（已通过剥离引号文本缓解，见 L-0004）；sandbox 在某些需要联网的场景需显式放行。

## 实施计划

1. ✅ `AGENTS.md` 补「多 Agent 协作规范」（角色 / 铁律 / 默认流程 / 门禁 / 幂等）。
2. ✅ `CLAUDE.md` 写 Supervisor 主控规则，引用 AGENTS.md。
3. ✅ `.claude/agents/` 五个 subagent（工具白名单按读写分层）。
4. ✅ `.claude/settings.json` + `hooks/block-dangerous.ps1` 硬护栏，7 例验证通过。
5. ✅ `.codex/config.toml` + `agents/` + `hooks/quality-gate.ps1`。
6. ✅ 教训沉淀进 `docs/教训账本.md`（L-0003、L-0004）。

## 后续评估

- 出现"多 agent 并行改代码"的真实需求时，引入 git worktree 物理隔离 + 方案 C 的 task_key 去重。
- 运行一段时间后回看 hook 拦截记录，调整误伤 / 漏拦的规则。
