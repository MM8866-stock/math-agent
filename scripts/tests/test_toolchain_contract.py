from __future__ import annotations

import json
from pathlib import Path
import re
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]


def _non_comment_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


class ToolchainContractTests(unittest.TestCase):
    def test_declares_the_approved_host_toolchain(self) -> None:
        python_version = REPO_ROOT / ".python-version"
        nvmrc = REPO_ROOT / ".nvmrc"
        self.assertTrue(python_version.is_file(), ".python-version is missing")
        self.assertTrue(nvmrc.is_file(), ".nvmrc is missing")
        self.assertEqual(python_version.read_text().strip(), "3.14")
        self.assertEqual(nvmrc.read_text().strip(), "24")

        frontend = json.loads(
            (REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8")
        )
        zjw = json.loads(
            (REPO_ROOT / "scripts" / "zjw" / "package.json").read_text(
                encoding="utf-8"
            )
        )
        for manifest in (frontend, zjw):
            self.assertEqual(manifest["engines"]["node"], "24.x")
            self.assertEqual(manifest["engines"]["npm"], "11.x")
        self.assertEqual(frontend["devDependencies"]["@playwright/test"], "1.60.0")
        self.assertEqual(zjw["dependencies"]["playwright"], "1.60.0")

    def test_lockfiles_are_v3_and_resolve_exact_playwright(self) -> None:
        for relative in ("frontend/package-lock.json", "scripts/zjw/package-lock.json"):
            lock = json.loads((REPO_ROOT / relative).read_text(encoding="utf-8"))
            self.assertEqual(lock["lockfileVersion"], 3, relative)
            package_root = lock["packages"][""]
            self.assertIn("engines", package_root, relative)
            self.assertEqual(package_root["engines"]["node"], "24.x", relative)
            self.assertEqual(package_root["engines"]["npm"], "11.x", relative)

        frontend_lock = json.loads(
            (REPO_ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8")
        )
        zjw_lock = json.loads(
            (REPO_ROOT / "scripts" / "zjw" / "package-lock.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            frontend_lock["packages"]["node_modules/@playwright/test"]["version"],
            "1.60.0",
        )
        self.assertEqual(
            zjw_lock["packages"]["node_modules/playwright"]["version"], "1.60.0"
        )

    def test_python_inputs_and_locks_have_no_unpinned_runtime_requirements(self) -> None:
        requirements_in = REPO_ROOT / "backend" / "requirements.in"
        requirements_dev_in = REPO_ROOT / "backend" / "requirements-dev.in"
        requirements_lock = REPO_ROOT / "backend" / "requirements.txt"
        requirements_dev_lock = REPO_ROOT / "backend" / "requirements-dev.txt"
        for path in (
            requirements_in,
            requirements_dev_in,
            requirements_lock,
            requirements_dev_lock,
        ):
            self.assertTrue(path.is_file(), f"{path} is missing")
        self.assertIn("-r requirements.in", requirements_dev_in.read_text(encoding="utf-8"))

        for path in (requirements_lock, requirements_dev_lock):
            for line in _non_comment_lines(path):
                self.assertRegex(
                    line,
                    re.compile(r"^[A-Za-z0-9_.-]+(?:\[[^]]+\])?==[^=\s]+$"),
                    str(path),
                )
                self.assertNotIn("/", line, str(path))
                self.assertNotIn("--index-url", line, str(path))

    def test_ci_and_optional_images_use_the_same_major_baseline(self) -> None:
        ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python-version: '3.14'", ci)
        self.assertIn("node-version: '24'", ci)
        self.assertIn("requirements-dev.txt", ci)

        backend_dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(
            encoding="utf-8"
        )
        frontend_dockerfile = (REPO_ROOT / "frontend" / "Dockerfile").read_text(
            encoding="utf-8"
        )
        for dockerfile in (backend_dockerfile, frontend_dockerfile):
            self.assertRegex(dockerfile, re.compile(r"node:24[^\s]*"))
        self.assertRegex(backend_dockerfile, re.compile(r"python:3\.14[^\s]*"))
        self.assertIn("requirements.txt", backend_dockerfile)

    def test_backend_image_uses_configurable_domestic_package_mirrors(self) -> None:
        backend_dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(
            encoding="utf-8"
        )
        compose = (REPO_ROOT / "compose.integration.yml").read_text(encoding="utf-8")

        self.assertIn(
            "ARG DEBIAN_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian",
            backend_dockerfile,
        )
        self.assertIn(
            "ARG DEBIAN_SECURITY_MIRROR="
            "https://mirrors.tuna.tsinghua.edu.cn/debian-security",
            backend_dockerfile,
        )
        self.assertIn("DEBIAN_MIRROR:", compose)
        self.assertIn("DEBIAN_SECURITY_MIRROR:", compose)

    def test_alembic_default_url_uses_project_settings_without_overriding_explicit_urls(
        self,
    ) -> None:
        alembic_env = (REPO_ROOT / "backend" / "alembic" / "env.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("from app.config import settings", alembic_env)
        self.assertIn("runtime_database_url = settings.DATABASE_URL_SYNC", alembic_env)
        self.assertIn(
            'config.get_main_option("sqlalchemy.url") == default_database_url',
            alembic_env,
        )
        self.assertNotIn('os.getenv("DATABASE_URL_SYNC")', alembic_env)

    def test_celery_beat_schedule_is_ignored_as_a_native_runtime_artifact(self) -> None:
        gitignore = _non_comment_lines(REPO_ROOT / ".gitignore")

        self.assertIn("backend/celerybeat-schedule*", gitignore)

    def test_ci_runs_platform_fd_and_process_group_regressions_on_macos(self) -> None:
        ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )

        self.assertRegex(ci, re.compile(r"runs-on:\s*macos"))
        self.assertIn("tests/test_file_descriptors.py", ci)
        self.assertIn("tests/test_mineru_client.py", ci)
        self.assertIn("tests/test_zjw_paper_renderer.py", ci)
        self.assertIn("scripts.tests.test_native_dev", ci)
        self.assertIn("scripts.tests.test_start_all_services", ci)
        self.assertIn("python -m unittest scripts.tests.test_compose_contract -v", ci)
        self.assertIn("python scripts/repository_preflight.py", ci)


if __name__ == "__main__":
    unittest.main()
