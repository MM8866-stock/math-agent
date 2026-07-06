"""Tests for explicit ZJW Node script runtime files."""

import json
from pathlib import Path

from app.services.zjw.collector import load_collector_report
from app.services.zjw.import_orchestrator import ZjwPlaywrightCollectorRunner
from app.services.zjw.paper_renderer import ZjwPlaywrightPaperRunner
from app.services.zjw.previewer import ZjwPlaywrightPreviewRunner


SCRIPT_DIR = Path(__file__).parents[2] / "scripts" / "zjw"
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def test_zjw_scripts_have_explicit_playwright_runtime_lockfile():
    package = json.loads((SCRIPT_DIR / "package.json").read_text(encoding="utf-8"))
    lockfile = json.loads((SCRIPT_DIR / "package-lock.json").read_text(encoding="utf-8"))

    assert package["dependencies"]["playwright"] == "1.60.0"
    assert lockfile["packages"][""]["dependencies"]["playwright"] == "1.60.0"
    assert (SCRIPT_DIR / "collector.mjs").exists()
    assert (SCRIPT_DIR / "render-paper.mjs").exists()
    assert (SCRIPT_DIR / "render-preview.mjs").exists()


def test_default_zjw_playwright_runners_use_absolute_repo_script_paths(monkeypatch):
    monkeypatch.chdir(Path(__file__).parents[1])

    runners = [
        ZjwPlaywrightCollectorRunner(),
        ZjwPlaywrightPaperRunner(),
        ZjwPlaywrightPreviewRunner(),
    ]

    for runner in runners:
        assert runner.script_path.is_absolute()
        assert runner.script_path.exists()
        assert runner.script_path.parent == SCRIPT_DIR


def test_fake_collector_report_matches_backend_contract():
    report = load_collector_report(FIXTURE_DIR / "collector" / "export-report.json")

    assert report.network_access is False
    assert report.discovered_detail_urls
    assert {item.status for item in report.inputs} >= {"discovered", "blocked"}
