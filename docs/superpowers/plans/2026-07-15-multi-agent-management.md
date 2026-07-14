# Math Agent 工具无关 Multi-agent 管理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **项目执行覆盖规则：** 实际派发必须遵守已批准设计 `docs/superpowers/specs/2026-07-14-multi-agent-management-design.md`。不得按 Task 创建 fresh Agent；同一 Goal 复用长期角色，日常使用一至两个、最多三个活跃子 Agent，Supervisor 另计；每个里程碑至多一次综合 Review。

**Goal:** 建立一套由 `AGENTS.md` 和 Goal 执行账本驱动、同时兼容 Codex、Claude Code 与 Cursor 的轻量 Multi-agent 管理机制。

**Architecture:** 公共角色、并发、派发、交接、测试和审查规则只保存在 `AGENTS.md` 与 `docs/engineering/agent-management/README.md`；Codex、Claude Code、Cursor 目录只做权限和启动适配。`docs/superpowers/runs/` 提供工具无关的 Goal 账本模板，Git 的首次领取提交、释放提交、交接领取提交和接管提交承担轻量乐观锁与审计边界。

**Tech Stack:** Markdown、TOML、Claude Code Agent frontmatter、Cursor MDC rules、Python 3.11 `unittest`/`tomllib`、Git。

---

## 执行约束

- 实施开始前使用 `superpowers:using-git-worktrees` 创建隔离工作树；本计划只修改协作配置、文档和静态契约测试。
- 配置和文档变更不制造业务行为测试；使用 `scripts/tests/test_agent_management_contract.py` 做 RED-GREEN 契约验证。
- 每完成一个任务立即创建中文本地提交，不把五个任务累积到一次提交。
- 不修改、不暂存、不删除用户本地未跟踪的 `.codex/hooks.json` 和 `.codex/hooks/block-dangerous.ps1`。
- 不修改 `.claude/settings.json`、`.claude/settings.local.json` 或现有危险操作 hook。
- 不运行后端 pytest、前端 Vitest 或构建；本计划不修改 `backend/` 或 `frontend/`。最终只运行配置解析、契约测试、关键词扫描和 `git diff --check`。
- 不创建 Agent 管理数据库、API、页面、常驻进程、自动心跳或分布式锁。
- 本计划实现完成后只进行一次综合 Review；修复后只复核原问题。

## 文件结构

### 新建文件

- `docs/engineering/agent-management/README.md`：跨工具角色、派发、上下文包、Supervisor 首次领取与两阶段交接、故障回退和能力降级操作手册。
- `docs/superpowers/runs/README.md`：Goal 账本模板、状态、更新时机和恢复顺序。
- `scripts/tests/test_agent_management_contract.py`：使用 Python 标准库验证公共协议、三工具适配和活动计划一致性。
- `.codex/agents/backend_implementer.toml`：长期后端实现者，工作区写权限。
- `.codex/agents/frontend_implementer.toml`：长期前端实现者，工作区写权限。
- `.codex/agents/repo_explorer.toml`：大型只读探索者。
- `.codex/agents/milestone_reviewer.toml`：只读里程碑综合审查者。
- `.claude/agents/backend_implementer.md`：Claude Code 长期后端实现者。
- `.claude/agents/frontend_implementer.md`：Claude Code 长期前端实现者。
- `.claude/agents/repo_explorer.md`：Claude Code 只读探索者。
- `.claude/agents/milestone_reviewer.md`：Claude Code 只读综合审查者。
- `.cursor/rules/multi-agent.mdc`：Cursor 始终加载的工具无关 Goal 与角色映射规则。

### 修改文件

- `AGENTS.md`：增加跨工具 Multi-agent 公共协议，作为唯一最高事实源。
- `CLAUDE.md`：增加 Claude Code 的 Goal 启动、交接和角色入口，不复制公共规则。
- `.codex/config.toml`：启用可选 Multi-agent，设置最多三个活跃子 Agent和一层嵌套；不改变现有模型、审批、沙箱和环境设置。
- `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`：把旧的“最多两个活跃代理”更新为日常一至两个、最多三个活跃子 Agent，Supervisor 另计。
- `docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md`：允许 Supervisor 按新协议选择直接执行或复用长期 Agent，不再固定为纯串行当前会话。

---

### Task 1: 建立公共协议与 Goal 账本模板

**Files:**
- Create: `scripts/tests/test_agent_management_contract.py`
- Modify: `AGENTS.md`
- Create: `docs/engineering/agent-management/README.md`
- Create: `docs/superpowers/runs/README.md`

- [ ] **Step 1: 写入失败的公共协议契约测试**

创建 `scripts/tests/test_agent_management_contract.py`：

```python
from __future__ import annotations

import tomllib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def read_text(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


class AgentManagementContractTests(unittest.TestCase):
    def test_common_protocol_is_tool_neutral_and_bounded(self) -> None:
        agents = read_text("AGENTS.md")
        for phrase in (
            "工具无关 Multi-agent 协作规范",
            "一个 Goal 同一时刻只能有一个活动 Supervisor",
            "日常使用一至两个子 Agent",
            "最多三个活跃子 Agent",
            "Supervisor 不计入该上限",
            "共享工作区默认单写者",
            "每个里程碑至多一次综合 Review",
            "同一 `task_key` 不重复派发",
            "V1 阻塞标准",
            "主流程无法运行或结果明显错误",
        ):
            self.assertIn(phrase, agents)

    def test_goal_ledger_template_contains_recovery_and_handoff_fields(self) -> None:
        template = read_text("docs/superpowers/runs/README.md")
        for field in (
            "goal_key:",
            "next_action:",
            "tool:",
            "runtime_id:",
            "status:",
            "claimed_from_commit:",
            "handoff_to:",
            "previous_supervisor:",
            "takeover_reason:",
        ):
            self.assertIn(field, template)
        self.assertIn("释放提交", template)
        self.assertIn("领取提交", template)
        self.assertIn("首次领取提交", template)
        self.assertIn("异常接管", template)
        self.assertIn("status: unclaimed", template)
        for state in ("执行中", "待审查", "修复中", "已完成"):
            self.assertIn(f"`{state}` 状态不得重复派发", template)

    def test_operational_manual_defines_all_role_categories(self) -> None:
        manual = read_text("docs/engineering/agent-management/README.md")
        for role in (
            "backend_implementer",
            "frontend_implementer",
            "repo_explorer",
            "milestone_reviewer",
        ):
            self.assertIn(role, manual)
        self.assertIn("最小上下文包", manual)
        self.assertIn("Supervisor 立即接管", manual)
        self.assertIn("首次领取", manual)
        self.assertIn("执行中、待审查、修复中或已完成", manual)
```

`tomllib` 会在后续 Codex 适配测试中使用，当前保留导入以避免重复改动文件头。

- [ ] **Step 2: 运行公共协议测试并确认红灯**

Run:

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
```

Expected: FAIL，至少报告 `docs/superpowers/runs/README.md` 或 `docs/engineering/agent-management/README.md` 不存在，且 `AGENTS.md` 缺少新协议标题。

- [ ] **Step 3: 在 AGENTS.md 增加公共协议**

在 `AGENTS.md` 的“防重复与幂等”之后增加 `## 工具无关 Multi-agent 协作规范`，完整覆盖以下契约：

```markdown
## 工具无关 Multi-agent 协作规范

本节是 Codex、Claude Code、Cursor 和后续工具共同遵守的最高事实源。Superpowers 继续负责 brainstorming、writing-plans、TDD、验证和分支收尾；Multi-agent 只负责执行已批准计划，不建立第二套需求或业务任务状态机。

### Project Goal 与 Supervisor

- Project Goal 的事实源是 `docs/superpowers/runs/<goal>.md` 与 Git，不是任何工具的原生任务状态。
- 一个 Goal 同一时刻只能有一个活动 Supervisor；Supervisor 可以来自任意支持工具。
- Supervisor 是唯一调度者和完成裁决者。子 Agent 只返回提交、测试、探索或 Review 证据。
- 新 Goal 先以 `unclaimed` 状态提交账本；首个 Supervisor 创建首次领取提交后才能派发 Agent 或修改业务代码，不要求不存在的释放提交。
- 跨工具交接必须按 `docs/engineering/agent-management/README.md` 执行释放提交和领取提交；异常接管必须记录原因并创建接管提交。

### 角色与容量

- 四种角色类别为 `backend_implementer`、`frontend_implementer`、`repo_explorer`、`milestone_reviewer`。
- 日常使用一至两个子 Agent，最多三个活跃子 Agent，Supervisor 不计入该上限；嵌套深度为一层，子 Agent 不再派生 Agent。
- Agent 按 Goal 复用，不按 Task 创建 fresh Agent；同角色第二实例只用于真正独立且隔离的任务。
- 子 Agent 是加速器而非前置依赖；创建、恢复或通信失败时 Supervisor 立即接管，不因工具故障把 Goal 标记为阻塞。

### 写入、审查与测试

- 共享工作区默认单写者；只有独立 worktree、互不重叠的文件所有权和稳定契约同时满足时才允许并行写入。
- 普通搜索、单文件修改、文档和配置由 Supervisor 直接完成。
- 每个里程碑至多一次综合 Review；修复交回原实现上下文，之后只复核原问题。
- 小任务只跑定向测试，逻辑批次跑模块检查，最终交付才运行完整质量门禁。
- 同一 `task_key` 不重复派发；派发前先查 Goal 账本，有副作用的操作继续执行 check-before-write。

### V1 阻塞标准

只有以下问题阻塞当前实现或审查通过：主流程无法运行或结果明显错误；与已批准设计、数据契约、API 契约或权限规则直接冲突；数据丢失、不可恢复覆盖、确定性脏数据或错误关联；可直接利用的权限绕过、密钥泄露、SQL 注入、SSRF 或任意文件访问；支持环境无法启动、升级或执行当前主链。

极端并发、未来规模、长期密钥退役、罕见外部异常、增强监控和运维便利性记录为后续加固，不阻塞 V1。Reviewer 只能依据本节要求当前修复。
```

保留现有 Superpowers、提交、服务启动、安全和 CI 规则，不删除或降级任何既有约束。

- [ ] **Step 4: 创建操作手册和账本模板**

`docs/engineering/agent-management/README.md` 使用以下完整内容骨架，不增加第二套状态机：

```markdown
# Math Agent Multi-agent 操作手册

## 1. 事实源与适用范围
公共协议在 `AGENTS.md`；本手册解释实际操作；Goal 状态在 `docs/superpowers/runs/`；工具配置只做薄适配。

## 2. 四种角色

| 角色 | 权限 | 派发条件 | 返回证据 |
|---|---|---|---|
| backend_implementer | 任务范围内读写 | 后端多文件或连续逻辑批次 | 中文提交、改动文件、定向测试、遗留问题 |
| frontend_implementer | 任务范围内读写 | 前端多文件、页面或连续交互批次 | 中文提交、交互变化、定向测试、遗留问题 |
| repo_explorer | 只读 | 大型、独立、读密集探索 | 路径行号、调用链、事实、未知点 |
| milestone_reviewer | 只读 | 里程碑提交和验证证据已经冻结 | 当前阻塞、后续加固、无问题 |

所有角色都不得创建或调度子 Agent，不得推送、合并或宣布 Goal 完成。

## 3. 派发判断

- 文档、配置、普通搜索、单文件低风险修改由 Supervisor 完成。
- 后端或前端多文件逻辑批次派发对应长期 Implementer。
- 大量日志、历史文档或独立调用链探索派发 repo_explorer。
- 里程碑冻结后至多派发一次 milestone_reviewer。
- 派发前必须检查 Goal 账本；相同 task_key 处于执行中、待审查、修复中或已完成时不得重复派发。
- 日常一至两个、最多三个活跃子 Agent，Supervisor 另计；容量不是派发目标。

## 4. 最小上下文包

固定包含 goal_key、task_key、设计和计划章节、账本摘要、起始提交、worktree、允许和禁止范围、定向测试、提交边界和返回格式。禁止注入完整聊天历史、全仓库 diff 或与任务无关的设计文档。

## 5. Agent 生命周期与故障回退

- 首次需要角色时创建，Goal 内通过续派复用，Goal 完成或取消后关闭。
- Agent 不可用时恢复一次；目标不存在时重建同角色一次，只传账本、diff 和验证证据。
- 仍失败时 Supervisor 立即接管，不高频轮询、不要求重启客户端、不把工具故障标记为真实阻塞。

## 6. Supervisor 首次领取与两阶段交接

### 6.1 首次领取

1. 创建 Goal 账本，设置 `status: 待启动`、`supervisor.status: unclaimed`、`tool: null`，并先提交账本。
2. 候选 Supervisor 确认没有执行中任务、`runtime_id` 为空且 HEAD 包含账本创建提交。
3. 写入 `active`、当前工具、`runtime_id`、`claimed_at`，并将账本创建提交记录为 `claimed_from_commit`。
4. 创建“协作：<tool> 首次领取 <goal_key>”提交；提交成功后才能派发 Agent 或修改业务代码。

首次领取不检查 `handoff_to`，也不要求不存在的释放提交。

### 6.2 释放与交接领取

1. 原 Supervisor 停止派发并进入 releasing。
2. 等待或停止写入 Agent，记录 task_key、worktree、提交、测试、脏文件和唯一 next_action。
3. 状态改为 released，写明 handoff_to，创建“协作：释放 <goal_key>”提交。
4. 新工具确认 HEAD 包含释放提交且没有更新的领取提交。
5. 新 Supervisor 写入 active、runtime_id、claimed_at 和 claimed_from_commit，创建“协作：<tool> 领取 <goal_key>”提交。
6. 领取提交成功后才能派发 Agent 或修改业务代码。

## 7. 同工具恢复与异常接管

- 同一有效会话直接继续，普通活动时间跟随下一个任务提交更新。
- 旧会话失联时检查进程、Agent、worktree、分支和脏文件，确认没有旧写入者仍在工作。
- 获得用户或明确恢复命令批准后，记录 previous_supervisor、takeover_reason、恢复提交和 next_action，创建独立接管提交。
- 旧 Supervisor 恢复后发现已经被接管时必须停止。

## 8. 测试与 Review

- 开发循环只运行当前测试函数或文件。
- 小任务提交运行计划指定的定向测试和直接检查。
- 里程碑运行相关模块验证并进行一次综合 Review。
- 最终交付按 AGENTS.md 与 CI 运行完整门禁。
- 修复后只复核原问题；V1 blocker 以 AGENTS.md 为准。

## 9. 工具能力降级

- 缺少长期 Agent 时在逻辑批次边界从 Goal 账本恢复，不按小步骤重复创建 Agent。
- 缺少物理只读权限时由 Supervisor 承担 Explorer 或 Reviewer。
- 缺少自动唤醒时由人工或外部自动化读取账本恢复。
- 子 Agent 完全不可用时由 Supervisor 执行同一计划；能力差异不得改变完成标准。
```

`docs/superpowers/runs/README.md` 同时包含说明和可复制模板：

```yaml
goal_key: implement:example-goal
status: 待启动
milestone: null
design: docs/superpowers/specs/example-design.md
plan: docs/superpowers/plans/example-plan.md
base_branch: main
base_commit: abc1234
next_action: 领取 Supervisor 后执行计划中的第一个未完成任务
supervisor:
  tool: null
  runtime_id: null
  status: unclaimed
  claimed_at: null
  claimed_from_commit: null
  last_activity_at: null
  handoff_to: null
  released_at: null
  previous_supervisor: null
  takeover_reason: null
```

模板下方增加 Agent 映射表、任务表，以及 `待执行`、`执行中`、`待审查`、`修复中`、`已完成`、`已取消`、`真实阻塞` 状态说明。明确 `执行中`、`待审查`、`修复中`、`已完成` 都不得重复派发；普通更新跟随任务提交，首次领取、释放、交接领取、恢复和异常接管使用独立协调提交。

- [ ] **Step 5: 验证并提交公共协议**

Run:

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
```

Expected: `Ran 3 tests`，`OK`。

Run:

```bash
git diff --check
```

Expected: 无输出，退出码 0。

Commit:

```bash
git add AGENTS.md docs/engineering/agent-management/README.md docs/superpowers/runs/README.md scripts/tests/test_agent_management_contract.py
git commit -m "协作：建立跨工具 Multi-agent 公共协议"
```

---

### Task 2: 配置 Codex 长期角色与并发上限

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Modify: `.codex/config.toml`
- Create: `.codex/agents/backend_implementer.toml`
- Create: `.codex/agents/frontend_implementer.toml`
- Create: `.codex/agents/repo_explorer.toml`
- Create: `.codex/agents/milestone_reviewer.toml`

- [ ] **Step 1: 增加失败的 Codex 适配测试**

在测试类中增加：

```python
    def test_codex_adapter_enables_three_children_and_four_role_categories(self) -> None:
        config = tomllib.loads(read_text(".codex/config.toml"))
        self.assertTrue(config["features"]["multi_agent"])
        self.assertEqual(config["agents"]["max_threads"], 3)
        self.assertEqual(config["agents"]["max_depth"], 1)

        expected = {
            "backend_implementer.toml": "workspace-write",
            "frontend_implementer.toml": "workspace-write",
            "repo_explorer.toml": "read-only",
            "milestone_reviewer.toml": "read-only",
        }
        for filename, sandbox_mode in expected.items():
            agent = tomllib.loads(read_text(f".codex/agents/{filename}"))
            self.assertEqual(agent["sandbox_mode"], sandbox_mode)
            self.assertNotIn("model", agent)
            self.assertIn("AGENTS.md", agent["developer_instructions"])
            self.assertIn("不创建或调度子 Agent", agent["developer_instructions"])
```

- [ ] **Step 2: 运行 Codex 测试并确认红灯**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_codex_adapter_enables_three_children_and_four_role_categories -v
```

Expected: FAIL，提示 `.codex/config.toml` 缺少 `features`，或角色文件不存在。

- [ ] **Step 3: 启用 Codex Multi-agent**

在 `.codex/config.toml` 的根设置之后、`[sandbox_workspace_write]` 之前增加：

```toml
[features]
multi_agent = true

[agents]
max_threads = 3
max_depth = 1
```

保持现有 `model`、`approval_policy`、`sandbox_mode`、网络限制和 UTF-8 环境设置不变。

同时把文件头“只保留项目级 Codex 安全底座”的注释改为“保留项目级安全底座、UTF-8 环境和可选 Multi-agent 角色入口”，避免注释与实际配置不一致。

- [ ] **Step 4: 创建四种 Codex 角色**

`.codex/agents/backend_implementer.toml`：

```toml
name = "backend_implementer"
description = "Goal 内长期复用的后端实现者，仅在多文件或连续逻辑批次能明显复用上下文时派发。"
sandbox_mode = "workspace-write"
developer_instructions = """
你是 Math Agent 的长期后端实现者。事实源是 `AGENTS.md`、`docs/engineering/agent-management/README.md`、已批准设计、实施计划和当前 Goal 账本。

- 按一个逻辑批次连续实现，不按小 Task 重建上下文，不创建或调度子 Agent。
- 你是任务写入范围内的唯一写入者；不得修改未授权文件或其他 worktree。
- 行为变化执行最小 RED-GREEN-REFACTOR；小任务只跑定向检查，逻辑批次跑受影响模块检查。
- 对照后端工程和安全规范；Reviewer 意见在原上下文修复，不扩展批准范围。
- 按仓库规范创建中文本地提交，返回提交、改动文件、验证证据和真实遗留问题。
- 不推送、不合并、不裁决 Task、里程碑或 Goal 完成。
"""
```

`.codex/agents/frontend_implementer.toml`：

```toml
name = "frontend_implementer"
description = "Goal 内长期复用的前端实现者，仅在前端多文件或连续逻辑批次能明显复用上下文时派发。"
sandbox_mode = "workspace-write"
developer_instructions = """
你是 Math Agent 的长期前端实现者。事实源是 `AGENTS.md`、`docs/engineering/agent-management/README.md`、已批准设计、Visual Companion 原型、实施计划和当前 Goal 账本。

- 只修改任务明确授权的前端、契约或文档，不按小 Task 重建上下文，不创建或调度子 Agent。
- 你是任务写入范围内的唯一写入者；不得修改未授权文件或其他 worktree。
- 严格实现已批准的页面、控件事件、状态、文案和 API 映射，不在实现阶段重新设计产品。
- 行为变化执行最小 RED-GREEN-REFACTOR；小任务只跑定向测试，逻辑批次跑受影响 lint、测试或 build。
- 按仓库规范创建中文本地提交，返回提交、改动文件、验证证据和真实遗留问题。
- 不推送、不合并、不裁决 Task、里程碑或 Goal 完成。
"""
```

`.codex/agents/repo_explorer.toml`：

```toml
name = "repo_explorer"
description = "大型、独立、读密集探索者；普通搜索由 Supervisor 直接完成。"
sandbox_mode = "read-only"
developer_instructions = """
你是 Math Agent 的只读仓库探索者。事实源是 `AGENTS.md` 和当前 Goal 账本。

- 只定位文件、调用链、数据流和确定风险，不修改文件、不提交、不创建或调度子 Agent。
- 聚焦分配的独立范围，不把探索扩展成实现、需求设计或 Review。
- 返回精简证据：`路径:行号`、调用链、确定事实、未知点和建议改动范围。
- 不宣布 Task、里程碑或 Goal 完成。
"""
```

`.codex/agents/milestone_reviewer.toml`：

```toml
name = "milestone_reviewer"
description = "只读里程碑综合审查者，每个里程碑至多使用一次，不扩展需求。"
sandbox_mode = "read-only"
developer_instructions = """
你是 Math Agent 的里程碑综合 Reviewer。只依据 `AGENTS.md`、已批准设计、实施计划、冻结提交和新鲜验证证据审查。

- 同时检查规格一致性、主流程正确性、数据语义、API 契约、架构边界和直接安全风险。
- 只有 AGENTS.md 定义的 V1 blocker 才要求当前修复；未来规模和生产加固记录为后续项。
- 默认复用已有证据；证据缺失时要求 Supervisor 补充最小必要检查。
- 只读，不修改文件、不提交、不创建或调度子 Agent；问题交回原实现上下文。
- 按“当前阻塞 / 后续加固 / 无问题”返回 `路径:行号` 和证据，不裁决完成状态。
"""
```

- [ ] **Step 5: 验证并提交 Codex 适配**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_codex_adapter_enables_three_children_and_four_role_categories -v
```

Expected: PASS。

Run:

```bash
python - <<'PY'
import tomllib
from pathlib import Path
for path in [Path('.codex/config.toml'), *sorted(Path('.codex/agents').glob('*.toml'))]:
    tomllib.loads(path.read_text(encoding='utf-8'))
    print(f'OK {path}')
PY
```

Expected: 五个 TOML 文件全部输出 `OK`。

Commit，只暂存列出的跟踪文件：

```bash
git add .codex/config.toml .codex/agents scripts/tests/test_agent_management_contract.py
git status --short -- .codex/hooks.json .codex/hooks/block-dangerous.ps1
git commit -m "协作：配置 Codex 长期 Agent 角色"
```

Expected: 两个受保护 hook 仍显示 `??`，没有进入提交。

---

### Task 3: 配置 Claude Code 长期角色与启动入口

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Modify: `CLAUDE.md`
- Create: `.claude/agents/backend_implementer.md`
- Create: `.claude/agents/frontend_implementer.md`
- Create: `.claude/agents/repo_explorer.md`
- Create: `.claude/agents/milestone_reviewer.md`

- [ ] **Step 1: 增加失败的 Claude Code 适配测试**

在测试类中增加：

```python
    def test_claude_adapter_uses_inherited_model_and_read_only_roles(self) -> None:
        expected_tools = {
            "backend_implementer.md": "tools: Read, Edit, Write, Grep, Glob, Bash",
            "frontend_implementer.md": "tools: Read, Edit, Write, Grep, Glob, Bash",
            "repo_explorer.md": "tools: Read, Grep, Glob",
            "milestone_reviewer.md": "tools: Read, Grep, Glob",
        }
        for filename, tools_line in expected_tools.items():
            agent = read_text(f".claude/agents/{filename}")
            self.assertTrue(agent.startswith("---\n"))
            self.assertIn(tools_line, agent)
            self.assertIn("model: inherit", agent)
            self.assertIn("不创建或调度子 Agent", agent)

        claude = read_text("CLAUDE.md")
        self.assertIn("Goal 启动与恢复", claude)
        self.assertIn("docs/superpowers/runs/", claude)
        self.assertIn("释放提交", claude)
        self.assertIn("领取提交", claude)
```

- [ ] **Step 2: 运行 Claude Code 测试并确认红灯**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_claude_adapter_uses_inherited_model_and_read_only_roles -v
```

Expected: FAIL，提示 `.claude/agents/backend_implementer.md` 不存在。

- [ ] **Step 3: 创建四种 Claude Code 角色**

四个 Claude Code 角色文件使用以下完整内容。

`.claude/agents/backend_implementer.md`：

```markdown
---
name: backend_implementer
description: Goal 内长期复用的后端实现者，仅在多文件或连续逻辑批次能明显复用上下文时派发。
tools: Read, Edit, Write, Grep, Glob, Bash
model: inherit
---

你是 Math Agent 的长期后端实现者。事实源是 `AGENTS.md`、`docs/engineering/agent-management/README.md`、已批准设计、实施计划和当前 Goal 账本。

- 按一个逻辑批次连续实现，不按小 Task 重建上下文，不创建或调度子 Agent。
- 你是任务写入范围内的唯一写入者；不得修改未授权文件或其他 worktree。
- 行为变化执行最小 RED-GREEN-REFACTOR；小任务只跑定向检查，逻辑批次跑受影响模块检查。
- 对照后端工程和安全规范；Reviewer 意见在原上下文修复，不扩展批准范围。
- 按仓库规范创建中文本地提交，返回提交、改动文件、验证证据和真实遗留问题。
- 不推送、不合并、不裁决 Task、里程碑或 Goal 完成。
```

`.claude/agents/frontend_implementer.md`：

```markdown
---
name: frontend_implementer
description: Goal 内长期复用的前端实现者，仅在前端多文件或连续逻辑批次能明显复用上下文时派发。
tools: Read, Edit, Write, Grep, Glob, Bash
model: inherit
---

你是 Math Agent 的长期前端实现者。事实源是 `AGENTS.md`、`docs/engineering/agent-management/README.md`、已批准设计、Visual Companion 原型、实施计划和当前 Goal 账本。

- 只修改任务明确授权的前端、契约或文档，不按小 Task 重建上下文，不创建或调度子 Agent。
- 你是任务写入范围内的唯一写入者；不得修改未授权文件或其他 worktree。
- 严格实现已批准的页面、控件事件、状态、文案和 API 映射，不在实现阶段重新设计产品。
- 行为变化执行最小 RED-GREEN-REFACTOR；小任务只跑定向测试，逻辑批次跑受影响 lint、测试或 build。
- 按仓库规范创建中文本地提交，返回提交、改动文件、验证证据和真实遗留问题。
- 不推送、不合并、不裁决 Task、里程碑或 Goal 完成。
```

`.claude/agents/repo_explorer.md`：

```markdown
---
name: repo_explorer
description: 大型、独立、读密集探索者；普通搜索由 Supervisor 直接完成。
tools: Read, Grep, Glob
model: inherit
---

你是 Math Agent 的只读仓库探索者。事实源是 `AGENTS.md`、`docs/engineering/agent-management/README.md` 和当前 Goal 账本。

- 只定位文件、调用链、数据流和确定风险，不修改文件、不提交、不创建或调度子 Agent。
- 聚焦分配的独立范围，不把探索扩展成实现、需求设计或 Review。
- 返回精简证据：`路径:行号`、调用链、确定事实、未知点和建议改动范围。
- 不宣布 Task、里程碑或 Goal 完成。
```

`.claude/agents/milestone_reviewer.md`：

```markdown
---
name: milestone_reviewer
description: 只读里程碑综合审查者，每个里程碑至多使用一次，不扩展需求。
tools: Read, Grep, Glob
model: inherit
---

你是 Math Agent 的只读里程碑综合 Reviewer。只依据 `AGENTS.md`、`docs/engineering/agent-management/README.md`、已批准设计、实施计划、冻结提交和新鲜验证证据审查。

- 同时检查规格一致性、主流程正确性、数据语义、API 契约、架构边界和直接安全风险。
- 只有 AGENTS.md 定义的 V1 blocker 才要求当前修复；未来规模和生产加固记录为后续项。
- 默认复用已有证据；证据缺失时要求 Supervisor 补充最小必要检查。
- 只读，不修改文件、不提交、不创建或调度子 Agent；问题交回原实现上下文。
- 按“当前阻塞 / 后续加固 / 无问题”返回 `路径:行号` 和证据，不裁决完成状态。
```

Reviewer 不提供 Bash，缺少验证证据时要求 Supervisor 补充，而不是自行扩大权限。

- [ ] **Step 4: 更新 CLAUDE.md 的薄适配入口**

在“新会话启动必读”中增加当前 Goal 账本，在“开发流程”之后增加：

```markdown
## Goal 启动与恢复

- 开始执行前读取 `docs/superpowers/runs/` 中对应 Goal 账本；没有已批准设计和计划时不得进入实现。
- 账本存在活动 Supervisor 时不得重复领取。跨工具切换按操作手册创建释放提交和领取提交，领取提交成功后才能派发 Agent 或修改业务代码。
- 优先复用 `.claude/agents/` 中的长期角色；日常使用一至两个、最多三个活跃子 Agent，子 Agent 不再派生 Agent。
- Claude Code Agent 不可用时由当前 Supervisor 直接接管，不把工具故障标记为项目阻塞。
```

不要复制 `AGENTS.md` 的完整角色和测试规则，不修改 `.claude/settings.json` 或 hooks。

- [ ] **Step 5: 验证并提交 Claude Code 适配**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_claude_adapter_uses_inherited_model_and_read_only_roles -v
```

Expected: PASS。

Run:

```bash
git diff --check -- CLAUDE.md .claude/agents scripts/tests/test_agent_management_contract.py
```

Expected: 无输出，退出码 0。

Commit:

```bash
git add CLAUDE.md .claude/agents scripts/tests/test_agent_management_contract.py
git commit -m "协作：配置 Claude Code 长期 Agent 角色"
```

---

### Task 4: 添加 Cursor 工具无关适配

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Create: `.cursor/rules/multi-agent.mdc`

- [ ] **Step 1: 增加失败的 Cursor 适配测试**

在测试类中增加：

```python
    def test_cursor_rule_loads_common_protocol_without_assuming_native_agents(self) -> None:
        rule = read_text(".cursor/rules/multi-agent.mdc")
        self.assertTrue(rule.startswith("---\n"))
        self.assertRegex(rule, r"(?m)^alwaysApply: true$")
        self.assertRegex(rule, r'(?m)^globs: "\*\*/\*"$')
        self.assertIn("AGENTS.md", rule)
        self.assertIn("docs/superpowers/runs/", rule)
        self.assertIn("一个活动 Supervisor", rule)
        self.assertIn("最多三个活跃子 Agent", rule)
        self.assertIn("工具不支持长期 Agent", rule)
        self.assertNotIn("Cursor 必须支持自定义子 Agent", rule)
```

- [ ] **Step 2: 运行 Cursor 测试并确认红灯**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_cursor_rule_loads_common_protocol_without_assuming_native_agents -v
```

Expected: FAIL，提示 `.cursor/rules/multi-agent.mdc` 不存在。

- [ ] **Step 3: 创建 Cursor 规则**

创建 `.cursor/rules/multi-agent.mdc`：

```markdown
---
description: Math Agent 工具无关 Project Goal 与 Multi-agent 薄适配
globs: "**/*"
alwaysApply: true
---

# Cursor Multi-agent 适配

- 跨工具公共协议以仓库根 `AGENTS.md` 为最高事实源，详细操作见 `docs/engineering/agent-management/README.md`。
- 执行已批准计划前必须读取 `docs/superpowers/runs/` 中对应 Goal 账本；一个 Goal 同一时刻只能有一个活动 Supervisor。
- Cursor 领取 Goal 前必须确认原 Supervisor 已释放，并创建领取提交；领取成功前不得派发 Agent 或修改业务代码。
- 四种角色类别为 backend_implementer、frontend_implementer、repo_explorer、milestone_reviewer；日常一至两个、最多三个活跃子 Agent。
- 共享工作区默认单写者；并行写入必须使用独立 worktree、互不重叠的文件所有权和稳定契约。
- 工具不支持长期 Agent 时，在逻辑批次边界通过 Goal 账本恢复；不按小步骤反复创建 Agent。
- 工具不支持物理只读角色时，由 Supervisor 承担 Explorer 或 Reviewer，不能降低审查标准。
- Agent 不可用时 Supervisor 立即接管，不因工具差异把 Goal 标记为阻塞。
```

- [ ] **Step 4: 验证并提交 Cursor 适配**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_cursor_rule_loads_common_protocol_without_assuming_native_agents -v
```

Expected: PASS。

Run:

```bash
git diff --check -- .cursor/rules/multi-agent.mdc scripts/tests/test_agent_management_contract.py
```

Expected: 无输出，退出码 0。

Commit:

```bash
git add .cursor/rules/multi-agent.mdc scripts/tests/test_agent_management_contract.py
git commit -m "协作：添加 Cursor Multi-agent 薄适配"
```

---

### Task 5: 对齐活动计划并完成一次综合验证

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Modify: `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`
- Modify: `docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md`

- [ ] **Step 1: 增加失败的活动计划一致性测试**

在测试类中增加：

```python
    def test_active_question_bank_plans_use_the_new_agent_budget(self) -> None:
        execution_rules = read_text(
            "docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md"
        )
        operational_plan = read_text(
            "docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md"
        )
        self.assertNotIn("同时活跃代理最多两个", execution_rules)
        self.assertIn("日常使用一至两个子 Agent", execution_rules)
        self.assertIn("最多三个活跃子 Agent", execution_rules)
        self.assertIn("Supervisor 不计入该上限", execution_rules)
        self.assertIn("multi-agent-management-design.md", execution_rules)
        self.assertIn("multi-agent-management-design.md", operational_plan)
        self.assertIn("复用长期 Agent", operational_plan)
        self.assertIn("Goal 级复用", operational_plan)
        self.assertNotIn("本计划使用 `superpowers:executing-plans` 在当前会话串行执行", operational_plan)
```

- [ ] **Step 2: 运行活动计划测试并确认红灯**

Run:

```bash
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_active_question_bank_plans_use_the_new_agent_budget -v
```

Expected: FAIL，命中旧的“同时活跃代理最多两个”或固定串行执行描述。

- [ ] **Step 3: 更新 V1 执行规则**

把代理规则中的容量和派发描述改为：

```markdown
- 共享题库后续 Goal 遵守 `docs/superpowers/specs/2026-07-14-multi-agent-management-design.md` 和当前 Goal 账本。
- 后端、前端、探索和里程碑审查按角色类别长期复用；简单、局部、低冲突修改由 Supervisor 直接完成。
- 日常使用一至两个子 Agent，最多三个活跃子 Agent，Supervisor 不计入该上限；容量是硬上限，不是派发目标。
- 共享工作区默认单写者；只有独立 worktree、互不重叠的所有权和稳定契约同时满足时才并行写入。
- 每个里程碑只创建或复用一个综合 Reviewer；问题交回原实现上下文，修复后只复核原问题。
- Agent 失效时恢复一次、缺失时重建一次，仍失败则 Supervisor 接管，不重新派发完整探索任务。
```

保留原 V1 blocker、里程碑、测试分层、提交和 Reviewer 输出规则。

- [ ] **Step 4: 更新运行闭环计划执行约束**

在原 REQUIRED SUB-SKILL 头部之后增加：

```markdown
> **项目执行覆盖规则：** 本计划的 Agent 调度遵守已批准的工具无关 Multi-agent 设计：按 Goal 级复用长期角色，不按 Task 创建 fresh Agent，每个里程碑至多一次综合 Review。
```

再将固定串行约束替换为：

```markdown
- 本计划执行时遵守 `docs/superpowers/specs/2026-07-14-multi-agent-management-design.md` 和对应 Goal 账本。
- Supervisor 可以直接执行，也可以按逻辑批次复用长期 Agent；不得按任务创建 fresh Agent。
- 日常使用一至两个、最多三个活跃子 Agent，Supervisor 另计；共享工作区保持单写者，隔离 worktree 才允许独立并行写入。
- 每个任务只运行列出的定向测试；Task 11 才运行全量门禁和一次综合 Review。
```

保留外部服务不自动重试、中文提交、worktree 和受保护 hook 等既有约束。

- [ ] **Step 5: 运行完整契约测试**

Run:

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
```

Expected: `Ran 7 tests`，`OK`。

Run:

```bash
python - <<'PY'
import tomllib
from pathlib import Path
for path in [Path('.codex/config.toml'), *sorted(Path('.codex/agents').glob('*.toml'))]:
    tomllib.loads(path.read_text(encoding='utf-8'))
print('TOML: PASS')
PY
```

Expected: `TOML: PASS`。

- [ ] **Step 6: 执行冲突扫描和保护检查**

Run:

```bash
if git grep -n -E '同时活跃代理最多两个|最大容量为五个活跃子 Agent|每个 Task 一个 fresh implementer' -- \
  AGENTS.md CLAUDE.md .codex .claude .cursor \
  docs/engineering/agent-management \
  docs/superpowers/runs \
  docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md \
  docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md; then
  echo '发现冲突的旧 Agent 规则' >&2
  exit 1
fi
```

Expected: 无命中，命令最终退出 0。

Run:

```bash
git diff --check
git status --short -- .codex/hooks.json .codex/hooks/block-dangerous.ps1
```

Expected: `git diff --check` 无输出；两个受保护 hook 仍显示 `??`。

- [ ] **Step 7: 提交活动计划对齐**

```bash
git add scripts/tests/test_agent_management_contract.py \
  docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md \
  docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md
git commit -m "协作：对齐共享题库活动计划的 Agent 规则"
```

- [ ] **Step 8: 执行一次里程碑综合 Review**

使用已经配置的 `milestone_reviewer`，只审查本计划全部提交组成的冻结范围：

- 公共协议与批准设计是否一致；
- 三工具适配是否只做薄映射；
- 只读角色是否没有写工具；
- 三个活跃子 Agent 上限、Goal 级复用和单 Supervisor 是否一致；
- 首次领取、两阶段交接、异常接管和四种执行状态的 `task_key` 防重复是否完整；
- 契约测试是否能检测工具配置漂移；
- 是否意外修改业务代码、现有 hook 或已完成历史计划。

Reviewer 只返回“当前阻塞 / 后续加固 / 无问题”。阻塞问题交回原实现上下文修复，运行对应契约测试并创建单独中文提交；之后只复核原问题，不进行第二轮发散审查。

- [ ] **Step 9: 完成前重新验证当前 HEAD**

Run:

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
git diff --check
git status --short --branch
```

Expected: 七个契约测试通过；`git diff --check` 无输出；工作区只允许保留用户原有未跟踪 `.codex/hooks.json` 和 `.codex/hooks/block-dangerous.ps1`。

---

## 完成证据

- `AGENTS.md` 成为 Codex、Claude Code、Cursor 共同遵守的 Multi-agent 事实源。
- 四种角色类别在 Codex 和 Claude Code 中有对应定义，Cursor 有不依赖特定版本 Agent API 的薄适配。
- 日常一至两个、最多三个活跃子 Agent，Supervisor 另计；嵌套深度一层。
- 共享工作区单写者、Goal 级复用、一个 Goal 一个 Supervisor、一个里程碑一次 Review 均有契约测试。
- Goal 账本模板覆盖新 Goal 首次领取、释放、交接领取、同工具恢复、异常接管和唯一下一步。
- 活动共享题库计划不再保留旧的两 Agent 上限或固定串行执行约束。
- 用户本地未跟踪 Codex hooks 未被修改、暂存或提交。
- 没有修改 `backend/`、`frontend/`、数据库、API 或业务运行流程。

## 执行方式

计划批准后提供两种执行方式，均遵守本项目的 Goal 级复用规则：

1. **Supervisor 内联执行（推荐）**：本计划主要修改文档、配置和静态契约测试，按公共协议由当前 Supervisor 串行完成五个任务，在每次提交后继续，最终只使用一次 `milestone_reviewer`。
2. **Goal 级 Agent 执行**：如果执行时确认跨文件配置工作值得隔离，可复用一个长期实现上下文连续完成五个逻辑任务；不按 Task 创建 fresh Agent，最终仍只进行一次综合 Review。
