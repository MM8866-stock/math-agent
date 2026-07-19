from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "compose.yml"
LONG_RUNNING_SERVICES = ("db", "redis", "backend", "celery", "frontend")


def _command_text(service: dict[str, object]) -> str:
    command = service.get("command", "")
    if isinstance(command, list):
        return " ".join(str(part) for part in command)
    return str(command)


class ComposeContractTests(unittest.TestCase):
    def _compose_config(
        self,
        bind_address: str = "127.0.0.1",
        *,
        development: bool = False,
    ) -> dict[str, object]:
        self.assertTrue(COMPOSE_FILE.is_file(), "compose.yml is missing")
        compose_files = (COMPOSE_FILE,)
        if development:
            development_file = REPO_ROOT / "compose.dev.yml"
            self.assertTrue(
                development_file.is_file(),
                "compose.dev.yml is missing",
            )
            compose_files = (*compose_files, development_file)
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "runtime.env"
            fernet_key = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")
            env_file.write_text(
                "\n".join(
                    (
                        "POSTGRES_USER=postgres",
                        "POSTGRES_PASSWORD=test-password",
                        "POSTGRES_DB=questionbank",
                        "DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:test-password@db:5432/questionbank",
                        "DATABASE_URL_SYNC=postgresql+psycopg2://postgres:test-password@db:5432/questionbank",
                        "REDIS_URL=redis://redis:6379/0",
                        "MINERU_TOKEN=test-mineru-token",
                        "SILICONFLOW_API_KEY=test-model-key",
                        f"MODEL_SECRET_ENCRYPTION_KEY={fernet_key}",
                        f"MATH_AGENT_FRONTEND_BIND_ADDRESS={bind_address}",
                        "",
                    )
                ),
                encoding="utf-8",
            )
            command = ["docker", "compose", "--env-file", str(env_file)]
            for compose_file in compose_files:
                command.extend(("-f", str(compose_file)))
            command.extend(("config", "--format", "json"))
            completed = subprocess.run(
                command,
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_defines_stable_service_topology_and_health_dependencies(self) -> None:
        config = self._compose_config()
        self.assertEqual(config["name"], "math-agent")
        services = config["services"]
        self.assertEqual(
            set(services),
            {"db", "redis", "migrate", "backend", "celery", "frontend"},
        )

        for service_name in LONG_RUNNING_SERVICES:
            service = services[service_name]
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertIn("healthcheck", service)
        self.assertNotEqual(services["migrate"].get("restart"), "unless-stopped")

        self.assertEqual(services["db"]["image"], "pgvector/pgvector:pg16")
        self.assertEqual(services["redis"]["image"], "redis:7")
        self.assertIn("alembic upgrade head", _command_text(services["migrate"]))
        celery_command = _command_text(services["celery"])
        self.assertIn("worker", celery_command)
        self.assertIn("--beat", celery_command)

        self.assertEqual(
            services["migrate"]["depends_on"]["db"]["condition"],
            "service_healthy",
        )
        for service_name in ("backend", "celery"):
            dependencies = services[service_name]["depends_on"]
            self.assertEqual(
                dependencies["migrate"]["condition"],
                "service_completed_successfully",
            )
            self.assertEqual(dependencies["redis"]["condition"], "service_healthy")
        self.assertEqual(
            services["frontend"]["depends_on"]["backend"]["condition"],
            "service_healthy",
        )

    def test_prefers_local_images_before_pulling(self) -> None:
        config = self._compose_config()
        for service_name, service in config["services"].items():
            if "image" in service:
                self.assertEqual(
                    service["pull_policy"],
                    "missing",
                    service_name,
                )

    def test_limits_published_ports_and_frontend_bind_override(self) -> None:
        local_config = self._compose_config()
        local_services = local_config["services"]
        expected_ports = {
            "db": 5432,
            "redis": 6379,
            "backend": 8000,
            "frontend": 3000,
        }
        for service_name, target in expected_ports.items():
            ports = local_services[service_name]["ports"]
            self.assertEqual(len(ports), 1)
            self.assertEqual(ports[0]["target"], target)
            self.assertEqual(ports[0]["published"], str(target))
            self.assertEqual(ports[0]["host_ip"], "127.0.0.1")
        self.assertNotIn("ports", local_services["migrate"])
        self.assertNotIn("ports", local_services["celery"])

        lan_config = self._compose_config("0.0.0.0")
        lan_services = lan_config["services"]
        self.assertEqual(lan_services["frontend"]["ports"][0]["host_ip"], "0.0.0.0")
        self.assertEqual(lan_services["backend"]["ports"][0]["host_ip"], "127.0.0.1")

    def test_uses_named_data_volumes_for_all_runtime_state(self) -> None:
        config = self._compose_config()
        services = config["services"]
        self.assertEqual(
            set(config["volumes"]),
            {"postgres_data", "redis_data", "storage_data"},
        )
        self.assertTrue(config["volumes"]["storage_data"]["external"])

        db_volume = services["db"]["volumes"][0]
        redis_volume = services["redis"]["volumes"][0]
        self.assertEqual(db_volume["type"], "volume")
        self.assertEqual(db_volume["target"], "/var/lib/postgresql/data")
        self.assertEqual(redis_volume["type"], "volume")
        self.assertEqual(redis_volume["target"], "/data")

        for service_name in ("backend", "celery"):
            storage = next(
                volume
                for volume in services[service_name]["volumes"]
                if volume["target"] == "/workspace/backend/storage"
            )
            self.assertEqual(storage["type"], "volume")
            self.assertEqual(storage["source"], "storage_data")

    def test_passes_only_runtime_contract_to_application_services(self) -> None:
        config = self._compose_config()
        services = config["services"]
        required_runtime_keys = {
            "DATABASE_URL_ASYNC",
            "DATABASE_URL_SYNC",
            "REDIS_URL",
            "MINERU_TOKEN",
            "SILICONFLOW_API_KEY",
            "MODEL_SECRET_ENCRYPTION_KEY",
            "ENV",
            "AUTH_BYPASS_FOR_TEST",
            "STORAGE_ROOT",
        }
        for service_name in ("backend", "celery"):
            environment = services[service_name]["environment"]
            self.assertTrue(required_runtime_keys.issubset(environment))
            self.assertEqual(environment["ENV"], "development")
            self.assertEqual(environment["AUTH_BYPASS_FOR_TEST"], "1")
            self.assertEqual(environment["STORAGE_ROOT"], "/workspace/backend/storage")

        migrate_environment = services["migrate"]["environment"]
        self.assertIn("DATABASE_URL_SYNC", migrate_environment)
        self.assertEqual(
            services["frontend"]["environment"]["BACKEND_INTERNAL_URL"],
            "http://backend:8000",
        )

    def test_dockerfiles_and_standalone_config_cover_runtime_dependencies(self) -> None:
        backend_dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(
            encoding="utf-8"
        )
        frontend_dockerfile = (REPO_ROOT / "frontend" / "Dockerfile").read_text(
            encoding="utf-8"
        )
        next_config = (REPO_ROOT / "frontend" / "next.config.ts").read_text(
            encoding="utf-8"
        )

        for required in (
            "node:24-bookworm-slim",
            "python:3.14-slim-bookworm",
            "python -m venv",
            "libmagic1",
            "fonts-noto-cjk",
            "requirements.txt",
            "scripts/zjw/package",
            "npm ci",
            "playwright install chromium",
            "/workspace/backend/.venv",
            "WORKDIR /workspace/scripts/zjw",
            "USER mathagent",
        ):
            self.assertIn(required, backend_dockerfile)
        self.assertNotIn(
            "chown -R mathagent:mathagent /workspace",
            backend_dockerfile,
        )
        self.assertIn(
            "chown mathagent:mathagent /workspace/backend/storage",
            backend_dockerfile,
        )
        self.assertIn(
            "COPY --chown=10001:10001 scripts/zjw/ ./",
            backend_dockerfile,
        )
        self.assertIn(
            "COPY --chown=10001:10001 backend/ ./",
            backend_dockerfile,
        )

        for required in (
            "node:24-bookworm-slim",
            "npm ci",
            "WORKDIR /workspace/frontend",
            "FROM dependencies AS development",
            "npm run build",
            ".next/standalone",
            ".next/static",
            "USER nextjs",
            'CMD ["node", "server.js"]',
        ):
            self.assertIn(required, frontend_dockerfile)
        self.assertIn("COPY --chown=node:node frontend/ ./", frontend_dockerfile)
        self.assertIn("mkdir -p .next", frontend_dockerfile)
        self.assertNotIn(
            "chown -R node:node /workspace/frontend",
            frontend_dockerfile,
        )
        self.assertRegex(next_config, re.compile(r"output:\s*[\"']standalone[\"']"))

    def test_dockerignore_excludes_secrets_worktrees_data_and_caches(self) -> None:
        ignored = {
            line.strip()
            for line in (REPO_ROOT / ".dockerignore")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        required_patterns = {
            ".git",
            ".worktrees",
            ".env.runtime*",
            "backend/.env",
            "backend/storage",
            "backend/.venv",
            "frontend/node_modules",
            "frontend/.next",
            "**/__pycache__",
            ".pytest_cache",
            "playwright-report",
            "test-results",
        }
        self.assertTrue(required_patterns.issubset(ignored))

    def test_development_override_mounts_only_application_sources(self) -> None:
        config = self._compose_config(development=True)
        services = config["services"]
        self.assertEqual(
            set(services),
            {"db", "redis", "migrate", "backend", "celery", "frontend"},
        )

        backend_command = _command_text(services["backend"])
        self.assertIn("uvicorn", backend_command)
        self.assertIn("--reload", backend_command)

        celery_command = _command_text(services["celery"])
        self.assertIn("celery", celery_command)
        self.assertIn("--beat", celery_command)

        frontend = services["frontend"]
        self.assertEqual(frontend["image"], "math-agent-frontend-dev:local")
        self.assertEqual(frontend["build"]["target"], "development")
        self.assertIn("npm run dev", _command_text(frontend))

        for service_name in ("backend", "celery"):
            volumes = services[service_name]["volumes"]
            self.assertEqual(len(volumes), 1)
            self.assertEqual(volumes[0]["source"], "storage_data")
            self.assertEqual(volumes[0]["target"], "/workspace/backend/storage")
            watch = services[service_name]["develop"]["watch"]
            self.assertTrue(any(item["path"].endswith("/backend/app") for item in watch))
            self.assertTrue(any(item["path"].endswith("/scripts/zjw") for item in watch))
            self.assertTrue(any(item["action"] == "rebuild" for item in watch))

        self.assertNotIn("volumes", frontend)
        frontend_watch = frontend["develop"]["watch"]
        self.assertTrue(any(item["path"].endswith("/frontend/src") for item in frontend_watch))
        self.assertTrue(any(item["action"] == "rebuild" for item in frontend_watch))

        self.assertEqual(
            set(config["volumes"]),
            {"postgres_data", "redis_data", "storage_data"},
        )

        self.assertEqual(
            services["db"]["volumes"][0]["source"],
            "postgres_data",
        )
        self.assertEqual(
            services["redis"]["volumes"][0]["source"],
            "redis_data",
        )
        self.assertEqual(services["backend"]["ports"][0]["host_ip"], "127.0.0.1")
        self.assertEqual(services["frontend"]["ports"][0]["host_ip"], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
