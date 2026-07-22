from __future__ import annotations

import base64
from dataclasses import FrozenInstanceError
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import quote

import scripts.runtime_env as runtime_env_module
from scripts.runtime_env import RuntimeEnvResult, initialize_runtime_env


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "runtime_env.py"
EXPECTED_KEYS = (
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "DATABASE_URL_ASYNC",
    "DATABASE_URL_SYNC",
    "REDIS_URL",
    "MINERU_TOKEN",
    "SILICONFLOW_API_KEY",
    "MODEL_SECRET_ENCRYPTION_KEY",
)
NATIVE_EXPECTED_KEYS = (
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "DATABASE_URL_ASYNC",
    "DATABASE_URL_SYNC",
    "REDIS_URL",
    "AUTH_BYPASS_FOR_TEST",
    "MINERU_TOKEN",
    "SILICONFLOW_API_KEY",
    "LLM_ANALYZER_API_KEY",
    "MODEL_SECRET_ENCRYPTION_KEY",
)


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        key, raw_value = line.split("=", 1)
        lexer = shlex.shlex(raw_value, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = "#"
        parts = list(lexer)
        values[key.strip()] = parts[0] if parts else ""
    return values


class RuntimeEnvTests(unittest.TestCase):
    def test_dotenv_parser_preserves_bare_hash_and_strips_real_comments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "source.env"
            env_file.write_text(
                "BARE=token#fragment\n"
                "LEADING_HASH=#fragment\n"
                "COMMENTED=token # local comment\n"
                "LEADING_COMMENT= # local comment\n"
                "QUOTED='token # fragment'\n"
                "ESCAPED=token\\ #fragment\n",
                encoding="utf-8",
            )

            values = runtime_env_module._read_env_file(env_file)

            self.assertEqual(values["BARE"], "token#fragment")
            self.assertEqual(values["LEADING_HASH"], "#fragment")
            self.assertEqual(values["COMMENTED"], "token")
            self.assertEqual(values["LEADING_COMMENT"], "")
            self.assertEqual(values["QUOTED"], "token # fragment")
            self.assertEqual(values["ESCAPED"], "token #fragment")

    def test_initializes_new_runtime_file_with_safe_container_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            source.write_text(
                "\n".join(
                    (
                        "# local source",
                        'export MINERU_TOKEN="fixture-mineru # secret"',
                        "LLM_ANALYZER_API_KEY='fixture silicon secret'",
                        "LLM_API_KEY=ignored-shared-secret",
                    )
                ),
                encoding="utf-8",
            )

            result = initialize_runtime_env(runtime, source)

            self.assertIsInstance(result, RuntimeEnvResult)
            self.assertEqual(result.runtime_path, runtime)
            self.assertTrue(result.created)
            self.assertEqual(result.initialized_keys, EXPECTED_KEYS)
            with self.assertRaises(FrozenInstanceError):
                result.created = False  # type: ignore[misc]

            values = _read_env(runtime)
            self.assertEqual(tuple(values), EXPECTED_KEYS)
            self.assertEqual(values["POSTGRES_USER"], "postgres")
            self.assertEqual(values["POSTGRES_DB"], "questionbank")
            self.assertGreaterEqual(len(values["POSTGRES_PASSWORD"]), 32)
            self.assertEqual(values["MINERU_TOKEN"], "fixture-mineru # secret")
            self.assertEqual(values["SILICONFLOW_API_KEY"], "fixture silicon secret")
            self.assertNotIn("LLM_API_KEY", values)
            self.assertEqual(values["REDIS_URL"], "redis://redis:6379/0")

            encoded_password = quote(values["POSTGRES_PASSWORD"], safe="")
            self.assertEqual(
                values["DATABASE_URL_ASYNC"],
                "postgresql+asyncpg://postgres:"
                f"{encoded_password}@db:5432/questionbank",
            )
            self.assertEqual(
                values["DATABASE_URL_SYNC"],
                "postgresql+psycopg2://postgres:"
                f"{encoded_password}@db:5432/questionbank",
            )
            decoded_key = base64.urlsafe_b64decode(
                values["MODEL_SECRET_ENCRYPTION_KEY"].encode("ascii")
            )
            self.assertEqual(len(decoded_key), 32)
            self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o600)

    def test_prefers_explicit_siliconflow_key_over_analyzer_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            source.write_text(
                "SILICONFLOW_API_KEY=preferred-model-key\n"
                "LLM_ANALYZER_API_KEY=fallback-model-key\n",
                encoding="utf-8",
            )

            initialize_runtime_env(runtime, source)

            self.assertEqual(
                runtime_env_module._read_env_file(runtime)["SILICONFLOW_API_KEY"],
                "preferred-model-key",
            )

    def test_backfills_blank_values_when_a_nonempty_source_is_available(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            source.write_text(
                "MINERU_TOKEN=source-mineru\n"
                "SILICONFLOW_API_KEY=source-model\n",
                encoding="utf-8",
            )
            runtime.write_text(
                "POSTGRES_USER=\n"
                "POSTGRES_PASSWORD=\n"
                "POSTGRES_DB=\n"
                "MINERU_TOKEN=\n"
                "SILICONFLOW_API_KEY=\n"
                "MODEL_SECRET_ENCRYPTION_KEY=\n",
                encoding="utf-8",
            )

            result = initialize_runtime_env(runtime, source)
            values = runtime_env_module._read_env_file(runtime)

            self.assertEqual(values["POSTGRES_USER"], "postgres")
            self.assertTrue(values["POSTGRES_PASSWORD"])
            self.assertEqual(values["POSTGRES_DB"], "questionbank")
            self.assertEqual(values["MINERU_TOKEN"], "source-mineru")
            self.assertEqual(values["SILICONFLOW_API_KEY"], "source-model")
            self.assertTrue(values["MODEL_SECRET_ENCRYPTION_KEY"])
            self.assertIn("SILICONFLOW_API_KEY", result.initialized_keys)

    def test_preserves_existing_values_and_only_fills_missing_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            source.write_text(
                "MINERU_TOKEN=new-mineru-secret\n"
                "LLM_ANALYZER_API_KEY=new-model-secret\n",
                encoding="utf-8",
            )
            existing_key = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")
            runtime.write_text(
                "\n".join(
                    (
                        "POSTGRES_USER=existing_user",
                        "POSTGRES_PASSWORD='p@ss word:/?'",
                        "POSTGRES_DB=existing_db",
                        "MINERU_TOKEN=existing-mineru-secret",
                        "SILICONFLOW_API_KEY=existing-model-secret",
                        f"MODEL_SECRET_ENCRYPTION_KEY={existing_key}",
                        "UNRELATED_LOCAL_VALUE='keep me'",
                        "",
                    )
                ),
                encoding="utf-8",
            )
            runtime.chmod(0o644)

            result = initialize_runtime_env(runtime, source)

            self.assertFalse(result.created)
            self.assertEqual(
                result.initialized_keys,
                ("DATABASE_URL_ASYNC", "DATABASE_URL_SYNC", "REDIS_URL"),
            )
            values = _read_env(runtime)
            self.assertEqual(values["POSTGRES_PASSWORD"], "p@ss word:/?")
            self.assertEqual(values["MINERU_TOKEN"], "existing-mineru-secret")
            self.assertEqual(values["SILICONFLOW_API_KEY"], "existing-model-secret")
            self.assertEqual(values["MODEL_SECRET_ENCRYPTION_KEY"], existing_key)
            self.assertEqual(values["UNRELATED_LOCAL_VALUE"], "keep me")
            encoded_password = quote("p@ss word:/?", safe="")
            self.assertEqual(
                values["DATABASE_URL_ASYNC"],
                "postgresql+asyncpg://existing_user:"
                f"{encoded_password}@db:5432/existing_db",
            )
            self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o600)

            first_bytes = runtime.read_bytes()
            second_result = initialize_runtime_env(runtime, source)
            self.assertEqual(second_result.initialized_keys, ())
            self.assertEqual(runtime.read_bytes(), first_bytes)

    def test_reuses_complete_runtime_when_source_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            source.write_text(
                "MINERU_TOKEN=fixture-mineru-secret\n"
                "LLM_ANALYZER_API_KEY=fixture-model-secret\n",
                encoding="utf-8",
            )
            initialize_runtime_env(runtime, source)
            original = runtime.read_bytes()
            source.unlink()
            runtime.chmod(0o644)

            try:
                result = initialize_runtime_env(runtime, source)
            except FileNotFoundError:
                self.fail("a complete runtime must not require the source file")

            self.assertFalse(result.created)
            self.assertEqual(result.initialized_keys, ())
            self.assertEqual(runtime.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o600)

    def test_initializes_without_source_using_blank_external_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / ".env.runtime"

            try:
                result = initialize_runtime_env(runtime, None)
            except TypeError:
                self.fail("runtime initialization must accept an absent source")

            self.assertTrue(result.created)
            self.assertEqual(result.initialized_keys, EXPECTED_KEYS)
            values = _read_env(runtime)
            self.assertEqual(values["MINERU_TOKEN"], "")
            self.assertEqual(values["SILICONFLOW_API_KEY"], "")
            self.assertGreaterEqual(len(values["POSTGRES_PASSWORD"]), 32)
            self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o600)

    def test_initializes_native_env_from_runtime_with_loopback_urls(self) -> None:
        native_initializer = getattr(
            runtime_env_module,
            "initialize_native_env",
            None,
        )
        self.assertIsNotNone(
            native_initializer,
            "initialize_native_env is missing",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / ".env.runtime"
            target = root / "backend.env"
            runtime.write_text(
                "POSTGRES_USER=runtime_user\n"
                "POSTGRES_PASSWORD='runtime password:/?'\n"
                "POSTGRES_DB=runtime_db\n"
                "DATABASE_URL_ASYNC=postgresql+asyncpg://ignored@db:5432/ignored\n"
                "DATABASE_URL_SYNC=postgresql+psycopg2://ignored@db:5432/ignored\n"
                "REDIS_URL=redis://redis:6379/0\n"
                "MINERU_TOKEN=fixture-mineru-native\n"
                "SILICONFLOW_API_KEY=fixture-silicon-native\n"
                "MODEL_SECRET_ENCRYPTION_KEY=fixture-fernet-native\n"
                "UNAPPROVED_RUNTIME_SECRET=must-not-migrate\n",
                encoding="utf-8",
            )

            result = native_initializer(target, runtime)

            self.assertIsInstance(result, RuntimeEnvResult)
            self.assertEqual(result.runtime_path, target)
            self.assertTrue(result.created)
            values = _read_env(target)
            self.assertEqual(tuple(values), NATIVE_EXPECTED_KEYS)
            self.assertEqual(values["POSTGRES_USER"], "runtime_user")
            self.assertEqual(values["POSTGRES_PASSWORD"], "runtime password:/?")
            self.assertEqual(values["POSTGRES_DB"], "runtime_db")
            encoded_password = quote("runtime password:/?", safe="")
            self.assertEqual(
                values["DATABASE_URL_ASYNC"],
                "postgresql+asyncpg://runtime_user:"
                f"{encoded_password}@127.0.0.1:5432/runtime_db",
            )
            self.assertEqual(
                values["DATABASE_URL_SYNC"],
                "postgresql+psycopg2://runtime_user:"
                f"{encoded_password}@127.0.0.1:5432/runtime_db",
            )
            self.assertEqual(values["REDIS_URL"], "redis://127.0.0.1:6379/0")
            self.assertEqual(values["AUTH_BYPASS_FOR_TEST"], "1")
            self.assertEqual(values["MINERU_TOKEN"], "fixture-mineru-native")
            self.assertEqual(
                values["SILICONFLOW_API_KEY"],
                "fixture-silicon-native",
            )
            self.assertEqual(
                values["LLM_ANALYZER_API_KEY"],
                "fixture-silicon-native",
            )
            self.assertEqual(
                values["MODEL_SECRET_ENCRYPTION_KEY"],
                "fixture-fernet-native",
            )
            self.assertNotIn("UNAPPROVED_RUNTIME_SECRET", values)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_native_env_preserves_values_and_only_normalizes_container_hosts(self) -> None:
        native_initializer = getattr(
            runtime_env_module,
            "initialize_native_env",
            None,
        )
        self.assertIsNotNone(
            native_initializer,
            "initialize_native_env is missing",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / ".env.runtime"
            target = root / "backend.env"
            runtime.write_text(
                "POSTGRES_USER=runtime_user\n"
                "POSTGRES_PASSWORD=runtime_password\n"
                "POSTGRES_DB=runtime_db\n"
                "MINERU_TOKEN=runtime-mineru\n"
                "SILICONFLOW_API_KEY=runtime-silicon\n"
                "MODEL_SECRET_ENCRYPTION_KEY=runtime-fernet\n",
                encoding="utf-8",
            )
            target.write_text(
                "POSTGRES_USER=existing_user\n"
                "POSTGRES_PASSWORD='existing password'\n"
                "POSTGRES_DB=existing_db\n"
                "DATABASE_URL_ASYNC=postgresql+asyncpg://existing_user:existing%20password@db:5432/existing_db\n"
                "DATABASE_URL_SYNC=postgresql+psycopg2://existing_user:existing%20password@db:5432/existing_db\n"
                "REDIS_URL=redis://redis:6379/0\n"
                "AUTH_BYPASS_FOR_TEST=0\n"
                "MINERU_TOKEN=existing-mineru\n"
                "SILICONFLOW_API_KEY=existing-silicon\n"
                "LLM_ANALYZER_API_KEY=existing-analyzer\n"
                "MODEL_SECRET_ENCRYPTION_KEY=existing-fernet\n"
                "UNRELATED_LOCAL_VALUE='keep me'\n",
                encoding="utf-8",
            )
            target.chmod(0o644)

            native_initializer(target, runtime)

            values = _read_env(target)
            self.assertEqual(values["POSTGRES_USER"], "existing_user")
            self.assertEqual(values["POSTGRES_PASSWORD"], "existing password")
            self.assertEqual(values["POSTGRES_DB"], "existing_db")
            self.assertEqual(
                values["DATABASE_URL_ASYNC"],
                "postgresql+asyncpg://existing_user:existing%20password"
                "@127.0.0.1:5432/existing_db",
            )
            self.assertEqual(
                values["DATABASE_URL_SYNC"],
                "postgresql+psycopg2://existing_user:existing%20password"
                "@127.0.0.1:5432/existing_db",
            )
            self.assertEqual(values["REDIS_URL"], "redis://127.0.0.1:6379/0")
            self.assertEqual(values["AUTH_BYPASS_FOR_TEST"], "0")
            self.assertEqual(values["MINERU_TOKEN"], "existing-mineru")
            self.assertEqual(values["SILICONFLOW_API_KEY"], "existing-silicon")
            self.assertEqual(
                values["LLM_ANALYZER_API_KEY"],
                "existing-analyzer",
            )
            self.assertEqual(
                values["MODEL_SECRET_ENCRYPTION_KEY"],
                "existing-fernet",
            )
            self.assertEqual(values["UNRELATED_LOCAL_VALUE"], "keep me")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_native_env_replaces_blank_model_aliases_from_runtime(self) -> None:
        native_initializer = runtime_env_module.initialize_native_env
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / ".env.runtime"
            target = root / "backend.env"
            runtime.write_text(
                "SILICONFLOW_API_KEY=runtime-model-key\n",
                encoding="utf-8",
            )
            target.write_text(
                "SILICONFLOW_API_KEY=\nLLM_ANALYZER_API_KEY=\n",
                encoding="utf-8",
            )

            native_initializer(target, runtime)
            values = runtime_env_module._read_env_file(target)

            self.assertEqual(values["SILICONFLOW_API_KEY"], "runtime-model-key")
            self.assertEqual(values["LLM_ANALYZER_API_KEY"], "runtime-model-key")

    def test_native_env_requires_an_explicit_missing_runtime_source(self) -> None:
        native_initializer = getattr(
            runtime_env_module,
            "initialize_native_env",
            None,
        )
        self.assertIsNotNone(native_initializer)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "backend.env"
            missing_source = root / ".env.runtime"
            original = b"MINERU_TOKEN=keep-existing\n"
            target.write_bytes(original)

            with self.assertRaises(FileNotFoundError):
                native_initializer(target, missing_source)

            self.assertEqual(target.read_bytes(), original)

    def test_complete_native_env_is_reusable_after_runtime_source_is_removed(self) -> None:
        native_initializer = getattr(
            runtime_env_module,
            "initialize_native_env",
            None,
        )
        self.assertIsNotNone(native_initializer)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / ".env.runtime"
            target = root / "backend.env"
            runtime.write_text(
                "POSTGRES_USER=runtime_user\n"
                "POSTGRES_PASSWORD=runtime_password\n"
                "POSTGRES_DB=runtime_db\n"
                "REDIS_URL=redis://redis:6379/0\n"
                "MINERU_TOKEN=fixture-mineru\n"
                "SILICONFLOW_API_KEY=fixture-silicon\n"
                "MODEL_SECRET_ENCRYPTION_KEY=fixture-fernet\n",
                encoding="utf-8",
            )
            native_initializer(target, runtime)
            original = target.read_bytes()
            runtime.unlink()
            target.chmod(0o644)

            result = native_initializer(target, runtime)

            self.assertFalse(result.created)
            self.assertEqual(result.initialized_keys, ())
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_failed_atomic_replace_keeps_original_and_removes_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            source.write_text("MINERU_TOKEN=fixture-secret\n", encoding="utf-8")
            original = b"POSTGRES_USER=keep-this-file\n"
            runtime.write_bytes(original)

            with mock.patch(
                "scripts.runtime_env.os.replace",
                side_effect=OSError("replace failed"),
            ):
                with self.assertRaises(OSError):
                    initialize_runtime_env(runtime, source)

            self.assertEqual(runtime.read_bytes(), original)
            self.assertEqual(list(root.glob(f".{runtime.name}.*")), [])

    def test_cli_reports_key_names_without_exposing_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backend.env"
            runtime = root / ".env.runtime"
            secrets = ("fixture-mineru-secret", "fixture-model-secret")
            source.write_text(
                f"MINERU_TOKEN={secrets[0]}\n"
                f"LLM_ANALYZER_API_KEY={secrets[1]}\n",
                encoding="utf-8",
            )

            completed = subprocess.run(
                (
                    sys.executable,
                    str(SCRIPT_PATH),
                    "init",
                    "--runtime",
                    str(runtime),
                    "--source",
                    str(source),
                ),
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("POSTGRES_PASSWORD", completed.stdout)
            self.assertIn("SILICONFLOW_API_KEY", completed.stdout)
            combined_output = completed.stdout + completed.stderr
            for secret in secrets:
                self.assertNotIn(secret, combined_output)

    def test_cli_accepts_an_absent_optional_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / ".env.runtime"

            completed = subprocess.run(
                (
                    sys.executable,
                    str(SCRIPT_PATH),
                    "init",
                    "--runtime",
                    str(runtime),
                ),
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(set(_read_env(runtime)), set(EXPECTED_KEYS))
            self.assertNotIn("secret", completed.stdout + completed.stderr)

    def test_cli_fails_safely_for_missing_source_or_unwritable_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing_source = root / "missing.env"
            runtime = root / ".env.runtime"

            missing = subprocess.run(
                (
                    sys.executable,
                    str(SCRIPT_PATH),
                    "init",
                    "--runtime",
                    str(runtime),
                    "--source",
                    str(missing_source),
                ),
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(missing.returncode, 0)

            fixture_secret = "fixture-secret-that-must-not-leak"
            source = root / "backend.env"
            source.write_text(f"MINERU_TOKEN={fixture_secret}\n", encoding="utf-8")
            invalid_target = root / "missing-parent" / ".env.runtime"
            unwritable = subprocess.run(
                (
                    sys.executable,
                    str(SCRIPT_PATH),
                    "init",
                    "--runtime",
                    str(invalid_target),
                    "--source",
                    str(source),
                ),
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(unwritable.returncode, 0)
            self.assertNotIn(
                fixture_secret,
                unwritable.stdout + unwritable.stderr,
            )

    def test_example_and_ignore_rules_cover_runtime_files(self) -> None:
        example = REPO_ROOT / ".env.runtime.example"
        self.assertEqual(set(_read_env(example)), set(EXPECTED_KEYS))

        ignored_runtime = subprocess.run(
            ("git", "check-ignore", "--quiet", ".env.runtime"),
            cwd=REPO_ROOT,
            check=False,
        )
        ignored_variant = subprocess.run(
            ("git", "check-ignore", "--quiet", ".env.runtime.local"),
            cwd=REPO_ROOT,
            check=False,
        )
        tracked_example = subprocess.run(
            ("git", "check-ignore", "--quiet", ".env.runtime.example"),
            cwd=REPO_ROOT,
            check=False,
        )
        self.assertEqual(ignored_runtime.returncode, 0)
        self.assertEqual(ignored_variant.returncode, 0)
        self.assertNotEqual(tracked_example.returncode, 0)


if __name__ == "__main__":
    unittest.main()
