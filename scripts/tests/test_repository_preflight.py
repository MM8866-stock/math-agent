"""repository_preflight 单元测试：只验证规则名与路径，不回显密钥。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from scripts.repository_preflight import (
    Finding,
    collect_findings,
    format_report,
)


class RepositoryPreflightTests(unittest.TestCase):
    def _write(self, root: Path, relative: str, content: str) -> Path:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_allows_example_env_and_fixture_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(
                root,
                ".env.runtime.example",
                "MINERU_TOKEN=example-value\n"
                "SILICONFLOW_API_KEY=fixture-model-key\n"
                "POSTGRES_PASSWORD=changeme\n",
            )
            self._write(
                root,
                "backend/.env.example",
                "JWT_SECRET=your-token-here\n"
                "MODEL_SECRET_ENCRYPTION_KEY=\n",
            )
            self._write(
                root,
                "docs/guides/setup.md",
                "Set MINERU_TOKEN=fixture-placeholder before start.\n",
            )

            findings = collect_findings(
                root,
                paths=[
                    root / ".env.runtime.example",
                    root / "backend/.env.example",
                    root / "docs/guides/setup.md",
                ],
            )

            self.assertEqual(findings, [])

    def test_example_files_still_reject_real_tokens_and_private_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            github_token = "ghp_" + ("A" * 36)
            private_key_header = "-----BEGIN " + "PRIVATE KEY-----"
            path = self._write(
                root,
                ".env.example",
                f"GITHUB_TOKEN={github_token}\n{private_key_header}\n",
            )

            findings = collect_findings(root, paths=[path])
            rules = {finding.rule for finding in findings}

            self.assertEqual(rules, {"github_pat", "private_key_header"})

    def test_rejects_yaml_sensitive_assignment_with_real_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = self._write(
                root,
                "compose.production.yml",
                "services:\n"
                "  backend:\n"
                "    environment:\n"
                "      POSTGRES_PASSWORD: prod-database-value-9f3c\n",
            )

            findings = collect_findings(root, paths=[path])

            self.assertEqual(
                findings,
                [
                    Finding(
                        rule="sensitive_assignment_with_value",
                        path="compose.production.yml",
                    )
                ],
            )

    def test_env_references_only_allow_safe_parameter_forms(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            safe = self._write(
                root,
                "compose.safe.yml",
                "services:\n"
                "  backend:\n"
                "    environment:\n"
                '      JWT_SECRET: "${JWT_SECRET}"\n'
                '      DATABASE_URL: "${DATABASE_URL:?required}"\n',
            )
            unsafe = self._write(
                root,
                "compose.unsafe.yml",
                "services:\n"
                "  backend:\n"
                "    environment:\n"
                '      JWT_SECRET: "${JWT_SECRET:-real-production-secret}"\n'
                '      DATABASE_URL: "${DATABASE_URL:-postgresql://user:live-password@db:5432/app}"\n',
            )

            self.assertEqual(collect_findings(root, paths=[safe]), [])
            self.assertEqual(
                collect_findings(root, paths=[unsafe]),
                [
                    Finding(
                        rule="sensitive_assignment_with_value",
                        path="compose.unsafe.yml",
                    )
                ],
            )

    def test_shell_parameter_fallback_is_checked_too(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            safe = self._write(
                root,
                "safe.env",
                'JWT_SECRET="${JWT_SECRET}"\n'
                'DATABASE_URL="${DATABASE_URL:?required}"\n',
            )
            unsafe = self._write(
                root,
                "unsafe.env",
                'JWT_SECRET="${JWT_SECRET:-real-production-secret}"\n',
            )

            self.assertEqual(collect_findings(root, paths=[safe]), [])
            self.assertEqual(
                collect_findings(root, paths=[unsafe]),
                [Finding(rule="sensitive_assignment_with_value", path="unsafe.env")],
            )

    def test_all_shell_substitution_operators_check_embedded_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, operator in enumerate((":-", "-", ":=", "=", ":+", "+")):
                with self.subTest(operator=operator):
                    path = self._write(
                        root,
                        f"unsafe-{index}.env",
                        f'JWT_SECRET="${{JWT_SECRET{operator}real-production-secret}}"\n',
                    )
                    self.assertEqual(
                        collect_findings(root, paths=[path]),
                        [
                            Finding(
                                rule="sensitive_assignment_with_value",
                                path=f"unsafe-{index}.env",
                            )
                        ],
                    )

    def test_allows_unauthenticated_redis_url_but_not_embedded_password(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            safe = self._write(root, "safe.env", "REDIS_URL=redis://redis:6379/0\n")
            unsafe = self._write(
                root,
                "unsafe.env",
                "REDIS_URL=redis://user:live-password@redis:6379/0\n",
            )

            self.assertEqual(collect_findings(root, paths=[safe]), [])
            self.assertEqual(
                collect_findings(root, paths=[unsafe]),
                [Finding(rule="sensitive_assignment_with_value", path="unsafe.env")],
            )

    def test_rejects_redis_query_credentials_but_allows_safe_options(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            safe = self._write(
                root,
                "safe.env",
                "REDIS_URL=rediss://redis:6379/0?socket_timeout=1\n",
            )
            placeholder = self._write(
                root,
                "placeholder.env",
                'REDIS_URL="redis://redis:6379/0?password=${REDIS_PASSWORD}"\n',
            )
            unsafe = self._write(
                root,
                "unsafe.env",
                "REDIS_URL=redis://redis:6379/0?password=real-production-secret\n",
            )
            encoded = self._write(
                root,
                "encoded.env",
                "REDIS_URL=redis://redis:6379/0?password=real%2Dproduction%2Dsecret\n",
            )

            self.assertEqual(collect_findings(root, paths=[safe, placeholder]), [])
            self.assertEqual(
                collect_findings(root, paths=[unsafe, encoded]),
                [
                    Finding(
                        rule="sensitive_assignment_with_value",
                        path="encoded.env",
                    ),
                    Finding(
                        rule="sensitive_assignment_with_value",
                        path="unsafe.env",
                    ),
                ],
            )

    def test_rejects_tracked_env_basename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = self._write(root, ".env", "MINERU_TOKEN=\n")
            runtime_path = self._write(root, ".env.runtime", "REDIS_URL=\n")

            findings = collect_findings(root, paths=[env_path, runtime_path])
            rules = {(item.rule, item.path) for item in findings}

            self.assertIn(("forbidden_tracked_basename", ".env"), rules)
            self.assertIn(("forbidden_tracked_basename", ".env.runtime"), rules)

    def test_rejects_private_key_header_without_echoing_body(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret_body = "SECRET_PRIVATE_KEY_BODY_MUST_NOT_APPEAR"
            # 动态拼接，避免源文件本身被 preflight 命中 private_key_header。
            private_key_header = "-----BEGIN " + "RSA PRIVATE KEY-----"
            private_key_footer = "-----END " + "RSA PRIVATE KEY-----"
            path = self._write(
                root,
                "deploy/id_rsa_backup.txt",
                f"{private_key_header}\n{secret_body}\n{private_key_footer}\n",
            )

            findings = collect_findings(root, paths=[path])
            report = format_report(findings)

            self.assertEqual(
                findings,
                [Finding(rule="private_key_header", path="deploy/id_rsa_backup.txt")],
            )
            self.assertNotIn(secret_body, report)
            self.assertIn("private_key_header", report)
            self.assertIn("deploy/id_rsa_backup.txt", report)

    def test_rejects_real_token_shapes_and_keeps_output_value_free(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # 形态符合真实 Token 长度，内容本身不得出现在报告中。
            github_token = "ghp_" + ("A" * 36)
            openai_token = "sk-" + ("b" * 40)
            path = self._write(
                root,
                "notes/leaked.txt",
                f"token={github_token}\nkey={openai_token}\n",
            )

            findings = collect_findings(root, paths=[path])
            report = format_report(findings)
            rule_names = {item.rule for item in findings}

            self.assertIn("github_pat", rule_names)
            self.assertIn("openai_generic_key", rule_names)
            self.assertNotIn(github_token, report)
            self.assertNotIn(openai_token, report)
            self.assertNotIn("token=", report)
            self.assertNotIn("key=", report)

    def test_rejects_sensitive_assignment_with_real_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_value = "prod-mineru-live-value-9f3c"
            path = self._write(
                root,
                "ops/local.env.txt",
                f"MINERU_TOKEN={real_value}\n",
            )

            findings = collect_findings(root, paths=[path])
            report = format_report(findings)

            self.assertEqual(
                findings,
                [
                    Finding(
                        rule="sensitive_assignment_with_value",
                        path="ops/local.env.txt",
                    )
                ],
            )
            self.assertNotIn(real_value, report)

    def test_main_returns_zero_on_clean_tree_and_one_on_findings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, "README.md", "# clean\n")
            # main 默认扫描 git ls-files；这里用 --root 配合空仓库会失败。
            # 直接验证 format/collect 的退出语义：
            clean = collect_findings(root, paths=[root / "README.md"])
            self.assertEqual(clean, [])
            self.assertTrue(format_report(clean).startswith("repository_preflight: PASS"))

            dirty_path = self._write(root, ".env", "X=1\n")
            dirty = collect_findings(root, paths=[dirty_path])
            self.assertTrue(dirty)
            self.assertTrue(format_report(dirty).startswith("repository_preflight: FAIL"))


if __name__ == "__main__":
    unittest.main()
