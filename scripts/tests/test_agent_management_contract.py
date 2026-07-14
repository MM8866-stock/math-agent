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

    def test_codex_adapter_enables_three_children_and_four_role_categories(
        self,
    ) -> None:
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

    def test_cursor_rule_loads_common_protocol_without_assuming_native_agents(
        self,
    ) -> None:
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
        self.assertNotIn(
            "本计划使用 `superpowers:executing-plans` 在当前会话串行执行",
            operational_plan,
        )
