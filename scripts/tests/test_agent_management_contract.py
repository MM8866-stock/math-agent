from __future__ import annotations

import tomllib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def read_text(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


class AgentManagementContractTests(unittest.TestCase):
    def test_small_work_is_direct_and_large_work_opts_into_goal_once(self) -> None:
        agents = read_text("AGENTS.md")
        for phrase in (
            "普通搜索、文档与配置、低风险单文件修改和低成本验证",
            "由 Supervisor 直接完成",
            "只有用户明确指定 Superpowers、Goal 或 SDD 时才启用对应流程",
            "不在逻辑批次之间重复确认",
            "一个 Goal 同一时刻只保留一个 Supervisor",
        ):
            self.assertIn(phrase, agents)

    def test_project_agent_budget_and_single_writer_are_bounded(self) -> None:
        agents = read_text("AGENTS.md")
        for phrase in (
            "日常使用一至两个子 Agent",
            "最多三个活跃子 Agent",
            "Supervisor 不计入该上限",
            "嵌套深度为一层",
            "运行时或 Ultra",
            "项目文件不指定模型",
            "上下文健康",
            "自然边界",
            "共享工作区坚持单写者",
            "独立 worktree、稳定契约和互不重叠的文件所有权",
            "一次等待超时或运行时间较长都不构成失败证据",
        ):
            self.assertIn(phrase, agents)

    def test_review_testing_and_v1_blockers_are_layered(self) -> None:
        agents = read_text("AGENTS.md")
        for phrase in (
            "每个里程碑至多一次综合 Review",
            "当前测试函数或文件",
            "逻辑批次运行模块级检查",
            "最终交付才运行完整质量门禁",
            "主流程无法运行或结果明显错误",
            "数据丢失、不可恢复覆盖、确定性脏数据或错误关联",
            "可直接利用的权限绕过、密钥泄露、SQL 注入、SSRF 或任意文件访问",
            "极端并发、未来规模、长期密钥退役、罕见外部异常、增强监控和运维便利性",
        ):
            self.assertIn(phrase, agents)

    def test_goal_ledger_contains_only_seven_recovery_facts(self) -> None:
        template = read_text("docs/superpowers/runs/README.md")
        self.assertEqual(
            [line.removeprefix("## ") for line in template.splitlines() if line.startswith("## ")],
            [
                "目标",
                "当前里程碑",
                "已完成提交与验证",
                "活跃 Agent 及职责",
                "当前真实问题",
                "唯一下一步",
                "后续事项",
            ],
        )
        for boundary in (
            "里程碑完成",
            "用户暂停",
            "上下文压缩",
            "任务或工具交接",
            "Goal 完成或取消",
        ):
            self.assertIn(boundary, template)

    def test_goal_protocol_has_no_claim_release_or_takeover_state_machine(self) -> None:
        active_protocol = "\n".join(
            read_text(path)
            for path in (
                "AGENTS.md",
                "docs/engineering/agent-management/README.md",
                "docs/superpowers/runs/README.md",
            )
        ).lower()
        for forbidden in (
            "unclaimed",
            "claimed_from_commit",
            "handoff_to",
            "首次领取",
            "释放提交",
            "领取提交",
            "claim commit",
            "automatic takeover",
            "自动接管",
            "git 作为锁",
            "git as a lock",
        ):
            self.assertNotIn(forbidden, active_protocol)

    def test_codex_inherits_user_model_and_bounds_agents(
        self,
    ) -> None:
        config = tomllib.loads(read_text(".codex/config.toml"))
        self.assertNotIn("model", config)
        self.assertNotIn("model_reasoning_effort", config)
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
            self.assertNotIn("model_reasoning_effort", agent)
            self.assertIn("可选", agent["description"])
            self.assertIn("复用", agent["description"])
            self.assertIn("AGENTS.md", agent["developer_instructions"])
            self.assertIn("不创建或调度子 Agent", agent["developer_instructions"])

    def test_claude_adapter_inherits_models_and_recovers_from_durable_facts(
        self,
    ) -> None:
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
            self.assertEqual(
                sum(line.startswith("model:") for line in agent.splitlines()),
                1,
            )
            self.assertIn("可选、可复用", agent)
            self.assertIn("不创建或调度子 Agent", agent)

        claude = read_text("CLAUDE.md")
        self.assertIn("Goal 启动与恢复", claude)
        self.assertIn("若已启用 Goal", claude)
        for durable_fact in (
            "已批准设计",
            "当前实施计划",
            "docs/superpowers/runs/",
            "`git status`",
            "最近提交",
            "只重建当前职责上下文",
            "不重做已有提交和验证覆盖的批次",
        ):
            self.assertIn(durable_fact, claude)
        for forbidden in (
            "首次领取",
            "释放提交",
            "领取提交",
            "动态模型路由",
            "model router",
        ):
            self.assertNotIn(forbidden, claude.lower())

    def test_cursor_rule_loads_common_protocol_without_assuming_native_agents(
        self,
    ) -> None:
        rule = read_text(".cursor/rules/multi-agent.mdc")
        self.assertTrue(rule.startswith("---\n"))
        self.assertRegex(rule, r"(?m)^alwaysApply: true$")
        self.assertRegex(rule, r'(?m)^globs: "\*\*/\*"$')
        self.assertIn("AGENTS.md", rule)
        self.assertIn("docs/superpowers/runs/", rule)
        self.assertIn("历史薄兼容", rule)
        self.assertIn("本期不实现动态调度", rule)
        self.assertIn("最多三个活跃子 Agent", rule)
        self.assertIn("共享工作区坚持单写者", rule)
        self.assertNotIn("释放提交", rule)
        self.assertNotIn("领取提交", rule)
        self.assertNotIn("Cursor 必须支持自定义子 Agent", rule)

    def test_active_question_bank_plans_use_lightweight_execution_overlays(
        self,
    ) -> None:
        execution_rules = read_text(
            "docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md"
        )
        operational_plan = read_text(
            "docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md"
        )
        self.assertIn(
            "后端 Task 7–13、前端 Task 1–9、联调、E2E 和最终门禁仍全部保留",
            execution_rules,
        )
        for scope_fact in ("Docker Compose", "硅基流动 Embedding", "组卷网两页导入闭环"):
            self.assertIn(scope_fact, operational_plan)
        for document in (execution_rules, operational_plan):
            for phrase in (
                "按需启用 Goal + SDD",
                "运行时选择模型和推理等级",
                "上下文健康时优先复用",
                "每个里程碑至多一次综合 Review",
                "最终交付才运行完整质量门禁",
            ):
                self.assertIn(phrase, document)
            self.assertIn("最多三个活跃子 Agent", document)
            self.assertNotIn("fresh Agent", document)
            self.assertNotIn("长期角色", document)
        self.assertNotIn("后端全量 pytest", execution_rules)
        self.assertNotIn("前端 lint、Vitest、build", execution_rules)

    def test_superpowers_indexes_list_approved_designs_and_plans(self) -> None:
        plans_index = read_text("docs/superpowers/plans/README.md")
        specs_index = read_text("docs/superpowers/specs/README.md")
        self.assertNotIn("暂时没有可执行计划", plans_index)
        for filename in (
            "2026-07-15-multi-agent-management.md",
            "2026-07-15-superpowers-ultra-fork.md",
        ):
            self.assertIn(filename, plans_index)
        for filename in (
            "2026-07-14-multi-agent-management-design.md",
            "2026-07-15-superpowers-ultra-fork-design.md",
        ):
            self.assertIn(filename, specs_index)
