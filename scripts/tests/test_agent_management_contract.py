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
        self.assertIn("异常接管", template)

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
