"""云端工作流（ci.yml 与 interview-p0-e2e.yml）拓扑、语法与 Fail-Closed 闸门离线契约测试。"""

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

try:
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parents[2]
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"
P0_E2E_WORKFLOW = ROOT / ".github/workflows/interview-p0-e2e.yml"


@unittest.skipUnless(yaml is not None, "需要 PyYAML 解析工作流 YAML（backend/.venv 已提供）")
class CloudWorkflowContractTest(unittest.TestCase):
    def test_ci_workflow_topology_and_shell_syntax(self) -> None:
        workflow = yaml.load(CI_WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        # Phoenix 自动部署强依赖工作流名称保持为 CI。
        self.assertEqual(workflow["name"], "CI")
        jobs = workflow["jobs"]
        expected_jobs = {
            "plan",
            "backend-l2",
            "backend-l3-plan",
            "backend-l3-shard",
            "backend-l3-report",
            "frontend-quality-and-build",
            "frontend-unit",
            "ci-gate",
        }
        self.assertEqual(set(jobs), expected_jobs)

        # L3 必须走 3 路并行分片，前端单测必须走 2 路并行分片。
        self.assertEqual(jobs["backend-l3-shard"]["strategy"]["matrix"]["shard"], ["0", "1", "2"])
        self.assertEqual(jobs["frontend-unit"]["strategy"]["matrix"]["shard"], ["1/2", "2/2"])

        # ci-gate 必须汇总全部上游关键轨道。
        self.assertEqual(
            set(jobs["ci-gate"]["needs"]),
            {"plan", "backend-l2", "backend-l3-report", "frontend-quality-and-build", "frontend-unit"},
        )

        for job_name, job in jobs.items():
            for step in job.get("steps", []):
                if "run" in step:
                    with self.subTest(job=job_name, step=step.get("name", "unnamed")):
                        subprocess.run(
                            ["/bin/bash", "-n"],
                            input=step["run"],
                            text=True,
                            check=True,
                        )

    def test_ci_gate_fails_closed_on_failed_cancelled_or_skipped_required_tracks(self) -> None:
        workflow = yaml.load(CI_WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        gate_script = workflow["jobs"]["ci-gate"]["steps"][0]["run"]

        def run_gate(env_overrides: dict[str, str]) -> int:
            with tempfile.TemporaryDirectory() as tmp:
                summary_file = Path(tmp) / "summary.md"
                base_env = {
                    "PATH": "/usr/bin:/bin",
                    "GITHUB_STEP_SUMMARY": str(summary_file),
                    "PLAN_RES": "success",
                    "EFFECTIVE_TIER": "l2",
                    "RUN_BACKEND": "true",
                    "RUN_FRONTEND": "true",
                    "BACKEND_L2_RES": "success",
                    "BACKEND_L3_RES": "skipped",
                    "FE_BUILD_RES": "success",
                    "FE_UNIT_RES": "success",
                }
                base_env.update(env_overrides)
                res = subprocess.run(
                    ["/bin/bash", "-euo", "pipefail", "-c", gate_script],
                    env=base_env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                return res.returncode

        # 常规双端 L2 全绿 -> 放行
        self.assertEqual(run_gate({}), 0)
        # 纯文档改动（双端均计划跳过，plan 成功）-> 放行
        self.assertEqual(
            run_gate(
                {
                    "EFFECTIVE_TIER": "skip",
                    "RUN_BACKEND": "false",
                    "RUN_FRONTEND": "false",
                    "BACKEND_L2_RES": "skipped",
                    "FE_BUILD_RES": "skipped",
                    "FE_UNIT_RES": "skipped",
                }
            ),
            0,
        )
        # L3 全量三路汇总成功 -> 放行
        self.assertEqual(
            run_gate(
                {
                    "EFFECTIVE_TIER": "l3",
                    "BACKEND_L2_RES": "skipped",
                    "BACKEND_L3_RES": "success",
                }
            ),
            0,
        )
        # 任意必跑轨道失败、取消或异常跳过 -> 必须拒绝放行（防止触发 Phoenix 自动部署）
        self.assertNotEqual(run_gate({"PLAN_RES": "failure"}), 0)
        self.assertNotEqual(run_gate({"BACKEND_L2_RES": "failure"}), 0)
        self.assertNotEqual(run_gate({"BACKEND_L2_RES": "skipped"}), 0)
        self.assertNotEqual(run_gate({"EFFECTIVE_TIER": "l3", "BACKEND_L3_RES": "cancelled"}), 0)
        self.assertNotEqual(run_gate({"FE_UNIT_RES": "failure"}), 0)
        self.assertNotEqual(run_gate({"FE_BUILD_RES": "cancelled"}), 0)

    def test_interview_p0_e2e_has_nightly_schedule_and_valid_shell_syntax(self) -> None:
        workflow = yaml.load(P0_E2E_WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        triggers = workflow["on"]
        self.assertIn("schedule", triggers)
        self.assertIn("workflow_dispatch", triggers)
        jobs = workflow["jobs"]
        self.assertIn("resolve-images", jobs)
        self.assertIn("owned-e2e", jobs)
        self.assertEqual(jobs["owned-e2e"]["needs"], "resolve-images")

        for job_name, job in jobs.items():
            for step in job.get("steps", []):
                if "run" in step:
                    with self.subTest(job=job_name, step=step.get("name", "unnamed")):
                        subprocess.run(
                            ["/bin/bash", "-n"],
                            input=step["run"],
                            text=True,
                            check=True,
                        )


if __name__ == "__main__":
    unittest.main()
