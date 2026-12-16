"""三级分层回归路由与自动标记契约测试（纯逻辑，不依赖 PostgreSQL）。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from tests.tier_router import (
    PRIMARY_TIERS,
    classify_test_item,
    find_ci_l2_db_files,
    find_impacted_test_files,
    main as tier_router_main,
    plan_regression,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_classify_test_item_enforces_mutually_exclusive_tiers():
    assert classify_test_item("tests/test_security.py", ()) == ("unit", False)
    assert classify_test_item("tests/test_settings_api.py", ("clean_business_tables",)) == ("db", False)
    assert classify_test_item("tests/test_ai_review_engine.py", ("setup_database",)) == ("db", True)
    assert classify_test_item("tests/test_migration_0041_contract.py", ("temporary_migration_database",)) == (
        "migration",
        False,
    )
    assert classify_test_item("tests/test_e2e_storage_guard_offline.py", ()) == ("offline_e2e", True)
    assert classify_test_item("tests/test_owned_migration_history_offline.py", ()) == ("offline_e2e", False)
    assert classify_test_item("tests/test_interview_score_offline.py", ()) == ("offline_e2e", False)

    # 显式单主标记优先生效；冲突主标记直接快速失败。
    assert classify_test_item("tests/test_custom.py", ("setup_database",), existing_markers=("unit",)) == (
        "unit",
        False,
    )
    with pytest.raises(ValueError, match="互斥主分层"):
        classify_test_item("tests/test_custom.py", (), existing_markers=("unit", "db"))


def test_plan_regression_skips_backend_on_frontend_or_docs_only_changes():
    fe_and_docs = plan_regression(
        tier="auto",
        changed_files=["frontend/src/app/page.tsx", "docs/README.md"],
        repo_root=REPO_ROOT,
    )
    assert fe_and_docs.effective_tier == "skip"
    assert fe_and_docs.run_backend is False
    assert fe_and_docs.run_frontend is True
    assert not (
        fe_and_docs.run_unit
        or fe_and_docs.run_db
        or fe_and_docs.run_offline_e2e
        or fe_and_docs.run_migration
    )

    docs_only = plan_regression(
        tier="auto",
        changed_files=["AGENTS.md", ".codex/config.toml"],
        repo_root=REPO_ROOT,
    )
    assert docs_only.effective_tier == "skip"
    assert docs_only.run_backend is False
    assert docs_only.run_frontend is False


def test_plan_regression_skips_frontend_on_pure_backend_changes_but_keeps_shared_e2e():
    be_only = plan_regression(
        tier="auto",
        changed_files=["backend/app/services/questions/queries.py"],
        repo_root=REPO_ROOT,
    )
    assert be_only.run_backend is True
    assert be_only.run_frontend is False

    shared_zjw = plan_regression(
        tier="auto",
        changed_files=["scripts/zjw/render-paper.mjs"],
        repo_root=REPO_ROOT,
    )
    assert shared_zjw.run_backend is True
    assert shared_zjw.run_frontend is True

    explicit_l3 = plan_regression(
        tier="l3",
        changed_files=["backend/app/services/questions/queries.py"],
        repo_root=REPO_ROOT,
    )
    assert explicit_l3.run_backend is True
    assert explicit_l3.run_frontend is True


def test_plan_regression_l2_runs_core_and_dynamic_impacted_db_suites():
    plan = plan_regression(
        tier="l2",
        changed_files=["backend/app/services/questions/queries.py"],
        repo_root=REPO_ROOT,
    )
    assert plan.effective_tier == "l2"
    assert plan.run_backend is True
    assert plan.run_unit is True
    assert plan.run_db is True
    assert plan.run_offline_e2e is False
    assert plan.run_migration is False
    assert plan.pytest_mark_expr == "unit or db"
    assert plan.escalation_reasons == ()
    assert "tests/test_question_api.py" in plan.ci_l2_db_files
    assert "tests/test_security.py" in plan.ci_l2_db_files


@pytest.mark.parametrize(
    ("changed_path", "expected_test_file"),
    [
        ("backend/app/api/papers.py", "tests/test_paper_api.py"),
        ("backend/app/services/papers/queries.py", "tests/test_paper_api.py"),
        ("backend/app/api/questions.py", "tests/test_question_api.py"),
        ("backend/app/services/questions/publishing.py", "tests/test_question_api.py"),
        ("backend/app/api/reviews.py", "tests/test_ai_review_engine.py"),
        ("backend/app/services/imports/submission.py", "tests/test_import_file_api.py"),
        ("backend/app/services/settings/usage_accounting.py", "tests/test_settings_api.py"),
    ],
)
def test_ci_l2_db_files_seals_business_domain_blind_spots(changed_path: str, expected_test_file: str):
    """验证云端 L2 在改动常规业务接口与服务时动态并入对应业务集成测试，消除硬编码白名单漏检。"""
    l2_files = find_ci_l2_db_files([changed_path], repo_root=REPO_ROOT)
    assert expected_test_file in l2_files


def test_plan_regression_l2_dynamically_adds_migration_and_offline_e2e():
    mig_plan = plan_regression(
        tier="l2",
        changed_files=["backend/alembic/versions/0068_solution_generation_role.py"],
        repo_root=REPO_ROOT,
    )
    assert mig_plan.effective_tier == "l2"
    assert mig_plan.run_migration is True
    assert mig_plan.run_offline_e2e is False
    assert mig_plan.pytest_mark_expr == "unit or db or migration"

    offline_plan = plan_regression(
        tier="l2",
        changed_files=["backend/app/services/imports/files.py"],
        repo_root=REPO_ROOT,
    )
    assert offline_plan.effective_tier == "l2"
    assert offline_plan.run_offline_e2e is True
    assert offline_plan.run_migration is False
    assert offline_plan.pytest_mark_expr == "unit or db or offline_e2e"

    both_plan = plan_regression(
        tier="l2",
        changed_files=[
            "backend/app/models/paper.py",
            "scripts/e2e_backend.py",
        ],
        repo_root=REPO_ROOT,
    )
    assert both_plan.effective_tier == "l3"
    assert both_plan.run_migration is True
    assert both_plan.run_offline_e2e is True
    assert both_plan.pytest_mark_expr == ""
    assert both_plan.require_completeness_verify is True


@pytest.mark.parametrize(
    "core_path",
    [
        "backend/app/config.py",
        "backend/app/database.py",
        "backend/app/main.py",
        "backend/app/api/dependencies.py",
        "backend/app/utils/security.py",
        "backend/tests/conftest.py",
        "backend/tests/db_guard.py",
        ".github/workflows/ci.yml",
        "backend/requirements.txt",
    ],
)
def test_plan_regression_escalates_shared_core_changes_to_l3(core_path: str):
    plan = plan_regression(tier="auto", changed_files=[core_path], repo_root=REPO_ROOT)
    assert plan.effective_tier == "l3"
    assert plan.run_backend is True
    assert plan.run_unit and plan.run_db and plan.run_offline_e2e and plan.run_migration
    assert plan.pytest_mark_expr == ""
    assert plan.require_completeness_verify is True
    assert any(core_path in reason for reason in plan.escalation_reasons)


def test_plan_regression_l1_targets_impacted_files_and_falls_back_to_unit():
    impacted = find_impacted_test_files(
        ["backend/app/services/zjw/cookie_renew.py"],
        repo_root=REPO_ROOT,
    )
    assert "tests/test_zjw_cookie_session.py" in impacted

    targeted = plan_regression(
        tier="l1",
        changed_files=["backend/app/services/zjw/cookie_renew.py"],
        repo_root=REPO_ROOT,
    )
    assert targeted.effective_tier == "l1"
    assert "tests/test_zjw_cookie_session.py" in targeted.targeted_files
    assert targeted.pytest_mark_expr == ""

    default_l1 = plan_regression(tier="l1", changed_files=[], repo_root=REPO_ROOT)
    assert default_l1.effective_tier == "l1"
    assert default_l1.targeted_files == ()
    assert default_l1.pytest_mark_expr == "unit"
    assert default_l1.run_unit is True and default_l1.run_db is False


def test_ast_cache_invalidates_when_test_file_content_changes(tmp_path: Path):
    fake_repo = tmp_path / "repo"
    (fake_repo / "backend" / "app").mkdir(parents=True)
    (fake_repo / "backend" / "tests").mkdir(parents=True)
    (fake_repo / "backend" / "app" / "alpha.py").write_text("X = 1\n", encoding="utf-8")
    (fake_repo / "backend" / "app" / "beta.py").write_text("Y = 2\n", encoding="utf-8")
    test_file = fake_repo / "backend" / "tests" / "test_sample.py"
    test_file.write_text("import app.alpha\n", encoding="utf-8")

    assert find_impacted_test_files(["backend/app/alpha.py"], repo_root=fake_repo) == ("tests/test_sample.py",)
    assert find_impacted_test_files(["backend/app/beta.py"], repo_root=fake_repo) == ()

    test_file.write_text("import app.beta  # updated\n", encoding="utf-8")
    assert find_impacted_test_files(["backend/app/beta.py"], repo_root=fake_repo) == ("tests/test_sample.py",)


def test_tier_router_cli_and_github_output(tmp_path: Path, capsys):
    gh_out = tmp_path / "github_output.txt"
    rc = tier_router_main(
        [
            "--tier",
            "l2",
            "--changed-files",
            "backend/app/services/questions/queries.py",
            "--repo-root",
            str(REPO_ROOT),
            "--github-output",
            str(gh_out),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["effective_tier"] == "l2"
    assert payload["pytest_mark_expr"] == "unit or db"
    assert payload["run_frontend"] is False
    kv = dict(line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines() if line)
    assert kv["effective_tier"] == "l2"
    assert kv["run_backend"] == "true"
    assert kv["run_frontend"] == "false"
    assert kv["run_unit"] == "true"
    assert kv["run_db"] == "true"
    assert kv["run_offline_e2e"] == "false"
    assert kv["run_migration"] == "false"
    assert "tests/test_question_api.py" in kv["ci_l2_db_files"].split()


def test_pytest_tryfirst_auto_markers_partition_selected_modules():
    """验证 conftest 的 tryfirst 钩子在 pytest -m 过滤前生效，且四大分层精确互斥。"""
    sample_files = [
        "tests/test_tier_router.py",
        "tests/test_db_guard.py",
        "tests/test_migration_0041_contract.py",
        "tests/test_e2e_database_guard_offline.py",
    ]
    base_cmd = [
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
    ]

    def collect_nodeids(extra_args: list[str]) -> list[str]:
        proc = subprocess.run(
            [*base_cmd, *extra_args, *sample_files],
            cwd=BACKEND_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return [
            line.strip()
            for line in proc.stdout.splitlines()
            if "::" in line and line.strip().startswith("tests/")
        ]

    all_nodes = collect_nodeids([])
    assert len(all_nodes) > 0
    by_tier = {tier: set(collect_nodeids(["-m", tier])) for tier in PRIMARY_TIERS}
    for tier in PRIMARY_TIERS:
        assert by_tier[tier], f"样本集中 {tier} 分层不应为空"

    # 精确互斥且无遗漏
    union_nodes: set[str] = set()
    for tier, nodes in by_tier.items():
        assert union_nodes.isdisjoint(nodes), f"{tier} 与其他主分层存在重叠"
        union_nodes |= nodes
    assert union_nodes == set(all_nodes)


def test_backend_tests_shell_entrypoint_dry_run():
    """验证 scripts/backend-tests.sh 在 L1/L2/L3/skip 四种路径下的 dry-run 路由行为。"""
    script = REPO_ROOT / "scripts" / "backend-tests.sh"
    assert script.is_file()

    skip_res = subprocess.run(
        ["bash", str(script), "auto", "--changed-file", "docs/README.md", "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert skip_res.returncode == 0, skip_res.stdout + skip_res.stderr
    assert "effective=skip" in skip_res.stdout

    l2_res = subprocess.run(
        [
            "bash",
            str(script),
            "l2",
            "--changed-file",
            "backend/app/services/questions/queries.py",
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert l2_res.returncode == 0, l2_res.stdout + l2_res.stderr
    assert "effective=l2" in l2_res.stdout
    assert "unit\\ or\\ db" in l2_res.stdout or "unit or db" in l2_res.stdout

    l3_res = subprocess.run(
        [
            "bash",
            str(script),
            "auto",
            "--changed-file",
            "backend/app/config.py",
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert l3_res.returncode == 0, l3_res.stdout + l3_res.stderr
    assert "effective=l3" in l3_res.stdout
    assert "completeness-verify: enabled" in l3_res.stdout
