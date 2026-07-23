from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COMPOSE = REPO_ROOT / "compose.yml"
INTEGRATION_COMPOSE = REPO_ROOT / "compose.integration.yml"
INTEGRATION_DEV_COMPOSE = REPO_ROOT / "compose.integration.dev.yml"


def _command_text(service: dict[str, object]) -> str:
    command = service.get("command", "")
    if isinstance(command, list):
        return " ".join(str(part) for part in command)
    return str(command)


class ComposeContractTests(unittest.TestCase):
    def _compose_config(
        self,
        *,
        integration: bool = False,
        development: bool = False,
    ) -> dict[str, object]:
        files = [INTEGRATION_COMPOSE if integration else DEFAULT_COMPOSE]
        if development:
            files.append(INTEGRATION_DEV_COMPOSE)
        for compose_file in files:
            self.assertTrue(compose_file.is_file(), f"{compose_file.name} is missing")

        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ("runtime.env" if integration else "backend.env")
            fernet_key = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")
            database_host = "db" if integration else "127.0.0.1"
            redis_host = "redis" if integration else "127.0.0.1"
            env_file.write_text(
                "\n".join(
                    (
                        "POSTGRES_USER=postgres",
                        "POSTGRES_PASSWORD=test-password",
                        "POSTGRES_DB=questionbank",
                        f"DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:test-password@{database_host}:5432/questionbank",
                        f"DATABASE_URL_SYNC=postgresql+psycopg2://postgres:test-password@{database_host}:5432/questionbank",
                        f"REDIS_URL=redis://{redis_host}:6379/0",
                        "MINERU_TOKEN=test-mineru-token",
                        "SILICONFLOW_API_KEY=test-model-key",
                        f"MODEL_SECRET_ENCRYPTION_KEY={fernet_key}",
                        "MATH_AGENT_FRONTEND_BIND_ADDRESS=0.0.0.0",
                        "",
                    )
                ),
                encoding="utf-8",
            )
            command = ["docker", "compose", "--env-file", str(env_file)]
            for compose_file in files:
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

    def test_default_compose_is_infrastructure_only(self) -> None:
        config = self._compose_config()
        self.assertEqual(config["name"], "math-agent")
        services = config["services"]
        self.assertEqual(set(services), {"db", "redis"})
        self.assertEqual(set(config["volumes"]), {"postgres_data", "redis_data"})

        db = services["db"]
        redis = services["redis"]
        self.assertEqual(db["image"], "pgvector/pgvector:pg16")
        self.assertEqual(redis["image"], "redis:7")
        for service in (db, redis):
            self.assertEqual(service["pull_policy"], "missing")
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertIn("healthcheck", service)
            self.assertNotIn("build", service)
            self.assertNotIn("develop", service)
        for service, port in ((db, 5432), (redis, 6379)):
            self.assertEqual(len(service["ports"]), 1)
            self.assertEqual(service["ports"][0]["host_ip"], "127.0.0.1")
            self.assertEqual(service["ports"][0]["published"], str(port))
            self.assertEqual(service["ports"][0]["target"], port)
        self.assertEqual(db["environment"]["POSTGRES_USER"], "postgres")
        self.assertEqual(db["environment"]["POSTGRES_PASSWORD"], "test-password")
        self.assertEqual(db["environment"]["POSTGRES_DB"], "questionbank")
        self.assertNotIn("storage_data", config["volumes"])
        self.assertNotIn("8000", json.dumps(config))
        self.assertNotIn("3000", json.dumps(config))
        self.assertNotIn("Dockerfile", json.dumps(config))

    def test_integration_preserves_six_services_and_three_named_volumes(self) -> None:
        config = self._compose_config(integration=True)
        services = config["services"]
        self.assertEqual(config["name"], "math-agent")
        self.assertEqual(
            set(services),
            {"db", "redis", "migrate", "backend", "celery", "frontend"},
        )
        self.assertEqual(set(config["volumes"]), {"postgres_data", "redis_data", "storage_data"})
        self.assertTrue(config["volumes"]["storage_data"]["external"])
        self.assertIn("alembic upgrade head", _command_text(services["migrate"]))
        self.assertIn("--beat", _command_text(services["celery"]))
        self.assertIn("--pool=solo", _command_text(services["celery"]))
        celery_healthcheck = services["celery"]["healthcheck"]
        self.assertEqual(
            celery_healthcheck["test"],
            ["CMD", "python", "-m", "app.tasks.celery_healthcheck"],
        )
        self.assertNotIn("inspect ping", json.dumps(celery_healthcheck))
        self.assertNotIn("os.kill(1, 0)", json.dumps(celery_healthcheck))
        self.assertEqual(services["migrate"]["depends_on"]["db"]["condition"], "service_healthy")
        for name in ("backend", "celery"):
            self.assertEqual(services[name]["depends_on"]["migrate"]["condition"], "service_completed_successfully")
            self.assertEqual(services[name]["depends_on"]["redis"]["condition"], "service_healthy")
        self.assertEqual(services["frontend"]["depends_on"]["backend"]["condition"], "service_healthy")
        frontend = services["frontend"]
        self.assertEqual(
            frontend["build"]["args"]["BACKEND_INTERNAL_URL"], "http://backend:8000"
        )
        self.assertNotIn("BACKEND_INTERNAL_URL", frontend.get("environment", {}))
        for name, port in (("db", 5432), ("redis", 6379), ("backend", 8000), ("frontend", 3000)):
            self.assertEqual(services[name]["ports"][0]["host_ip"], "127.0.0.1")
            self.assertEqual(services[name]["ports"][0]["target"], port)
        self.assertFalse(any("develop" in service for service in services.values()))

    def test_integration_development_watch_is_separate(self) -> None:
        self.assertFalse((REPO_ROOT / "compose.dev.yml").exists())
        config = self._compose_config(integration=True, development=True)
        services = config["services"]
        self.assertEqual(services["frontend"]["image"], "math-agent-frontend-dev:local")
        self.assertIn("npm run dev", _command_text(services["frontend"]))
        self.assertEqual(
            services["frontend"]["environment"]["BACKEND_INTERNAL_URL"],
            "http://backend:8000",
        )
        self.assertIn("--reload", _command_text(services["backend"]))
        self.assertIn("--beat", _command_text(services["celery"]))
        self.assertIn("--pool=solo", _command_text(services["celery"]))
        for name in ("backend", "celery"):
            volumes = services[name]["volumes"]
            self.assertEqual(len(volumes), 1)
            self.assertEqual(volumes[0]["source"], "storage_data")
            watch = services[name]["develop"]["watch"]
            self.assertTrue(any(item["path"].endswith("/backend/app") for item in watch))
            self.assertTrue(any(item["path"].endswith("/scripts/zjw") for item in watch))
            self.assertTrue(any(item["action"] == "rebuild" for item in watch))
        self.assertNotIn("volumes", services["frontend"])
        frontend_watch = services["frontend"]["develop"]["watch"]
        self.assertTrue(any(item["path"].endswith("/frontend/src") for item in frontend_watch))
        self.assertTrue(any(item["action"] == "rebuild" for item in frontend_watch))

    def test_default_and_integration_reuse_postgres_and_redis_volume_names(self) -> None:
        default = self._compose_config()
        integration = self._compose_config(integration=True)
        for name in ("postgres_data", "redis_data"):
            self.assertEqual(default["volumes"][name]["name"], integration["volumes"][name]["name"])
        self.assertEqual(integration["volumes"]["storage_data"]["name"], "math-agent-storage-data")

    def test_integration_images_and_dockerignore_cover_runtime_dependencies(self) -> None:
        backend_dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
        frontend_dockerfile = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
        next_config = (REPO_ROOT / "frontend" / "next.config.ts").read_text(encoding="utf-8")
        for required in (
            "node:24-bookworm-slim", "python:3.14-slim-bookworm", "python -m venv",
            "libmagic1", "fonts-noto-cjk", "requirements.txt", "scripts/zjw/package",
            "npm ci", "playwright install chromium", "/workspace/backend/.venv",
            "WORKDIR /workspace/scripts/zjw", "USER mathagent",
        ):
            self.assertIn(required, backend_dockerfile)
        self.assertNotIn("chown -R mathagent:mathagent /workspace", backend_dockerfile)
        self.assertIn("chown mathagent:mathagent /workspace/backend/storage", backend_dockerfile)
        for required in (
            "node:24-bookworm-slim", "npm ci", "WORKDIR /workspace/frontend",
            "FROM dependencies AS development", "npm run build", ".next/standalone",
            ".next/static", "USER nextjs", 'CMD ["node", "server.js"]',
            "ARG BACKEND_INTERNAL_URL=http://127.0.0.1:8000",
        ):
            self.assertIn(required, frontend_dockerfile)
        self.assertRegex(next_config, re.compile(r"output:\s*[\"']standalone[\"']"))
        self.assertRegex(next_config, re.compile(r"async rewrites\(\)"))
        ignored = {
            line.strip()
            for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertTrue(
            {
                ".git", ".worktrees", ".env.runtime*", "backend/.env", "backend/storage",
                "backend/.venv", "frontend/node_modules", "frontend/.next", "**/__pycache__",
                ".pytest_cache", "playwright-report", "test-results",
            }.issubset(ignored)
        )


if __name__ == "__main__":
    unittest.main()
