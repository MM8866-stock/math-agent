"""scripts/check_cross_stack_contracts.py 的标准库单元测试。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from scripts import check_cross_stack_contracts as checker


def _write(root: Path, rel: str, content: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _build_valid_skeleton(root: Path) -> None:
    _write(
        root,
        "backend/app/utils/errors.py",
        "\n".join(
            [
                "import enum",
                "class ErrorCode(str, enum.Enum):",
                '    VALIDATION_ERROR = "VALIDATION_ERROR"',
                '    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"',
                "_ERROR_HTTP_STATUS = {",
                "    ErrorCode.VALIDATION_ERROR: 400,",
                "    ErrorCode.RESOURCE_NOT_FOUND: 404,",
                "}",
                "",
            ]
        ),
    )
    _write(
        root,
        "backend/app/services/imports/stages/layout.py",
        'STAGE_CODE = "REGION_LAYOUT_BUDGET"\n',
    )
    _write(
        root,
        "frontend/src/lib/view-models/errors.ts",
        "\n".join(
            [
                "const messages: Record<string, string> = {",
                "  VALIDATION_ERROR: '校验失败',",
                "  RESOURCE_NOT_FOUND: '未找到',",
                "}",
                "",
            ]
        ),
    )
    _write(
        root,
        "frontend/src/features/sample.ts",
        "\n".join(
            [
                "export function check(code: string) {",
                "  return code === 'VALIDATION_ERROR' || code === 'REGION_LAYOUT_BUDGET' || code === 'ERR_CANCELED'",
                "}",
                "",
            ]
        ),
    )
    _write(
        root,
        "backend/alembic/versions/0001_init.py",
        'revision = "0001"\ndown_revision = None\n',
    )
    _write(
        root,
        "backend/alembic/versions/0002_next.py",
        'revision = "0002"\ndown_revision = "0001"\n',
    )


class CrossStackContractTest(unittest.TestCase):
    def test_actual_repository_passes(self) -> None:
        findings = checker.check_contracts(checker.REPO_ROOT)
        self.assertEqual(findings, [])

    def test_valid_skeleton_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_valid_skeleton(root)
            self.assertEqual(checker.check_contracts(root), [])

    def test_detects_unknown_frontend_error_codes_and_multiple_alembic_heads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_valid_skeleton(root)
            _write(
                root,
                "frontend/src/lib/view-models/errors.ts",
                "\n".join(
                    [
                        "const messages: Record<string, string> = {",
                        "  NON_EXISTENT_BACKEND_CODE: '不存在的错误码',",
                        "}",
                        "",
                    ]
                ),
            )
            _write(
                root,
                "frontend/src/features/sample.ts",
                "export const bad = (error: { code?: string }) => error.code === 'GHOST_CODE'\n",
            )
            _write(
                root,
                "backend/alembic/versions/0003_fork.py",
                'revision = "0003"\ndown_revision = "0001"\n',
            )
            findings = checker.check_contracts(root)
            rules = {item.rule for item in findings}
            self.assertIn("unknown_fe_error_code", rules)
            self.assertIn("unknown_fe_compared_code", rules)
            self.assertIn("alembic_multiple_heads", rules)


if __name__ == "__main__":
    unittest.main()
