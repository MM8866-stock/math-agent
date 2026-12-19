"""Local preflight checks. This suite never contacts a database or a model."""

import contextlib
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_interview_samples.py"
_SPEC = importlib.util.spec_from_file_location("evaluate_interview_samples_cli", SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_CLI_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_CLI_MODULE)


class EvaluationPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.pdf = self.root / "sample.pdf"
        self.pdf.write_bytes(b"%PDF-1.4\nsynthetic-test-only\n")
        self.manifest = self.root / "manifest.json"
        self.out = self.root / "never-created"
        self.data = {"version": 1, "samples": [{
            "id": "synthetic-test", "file": "sample.pdf",
            "sha256": hashlib.sha256(self.pdf.read_bytes()).hexdigest(),
            "pages": 1, "question_count": 1, "category": "test",
            "source": "Synthetic test", "license": "unverified", "expected": "One example",
        }]}
        self.save()

    def save(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def invoke(self, *extra, subprocess_mode: bool = False):
        argv = ["--manifest", str(self.manifest), "--output-dir", str(self.out), *extra]
        if subprocess_mode:
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), *argv],
                text=True, capture_output=True, check=False,
            )
            return completed.returncode, json.loads(completed.stdout)
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            rc = int(_CLI_MODULE.main(argv))
        return rc, json.loads(out_buf.getvalue())

    def test_valid_preflight_is_read_only_and_not_a_quality_claim(self):
        code, result = self.invoke("--dry-run", subprocess_mode=True)
        self.assertEqual(code, 0)
        self.assertEqual(result["sample_count"], 1)
        self.assertEqual(result["declared_question_count"], 1)
        self.assertFalse(result["real_evaluation_ready"])
        self.assertFalse(result["targets"]["met"])
        self.assertFalse(result["output_dir_checked"])
        self.assertFalse(self.out.exists())

    def test_non_dry_run_fails_before_reading_even_if_payment_flags_present(self):
        self.manifest.unlink()
        code, result = self.invoke("--allow-paid-calls", "--max-cost-cny", "10")
        self.assertNotEqual(code, 0)
        self.assertIn("non-dry-run", result["error"])
        self.assertFalse(self.out.exists())

    def test_rejects_changed_pdf_and_invalid_question_count(self):
        self.pdf.write_bytes(b"changed")
        code, _ = self.invoke("--dry-run")
        self.assertNotEqual(code, 0)
        self.pdf.write_bytes(b"%PDF-1.4\nsynthetic-test-only\n")
        self.data["samples"][0]["question_count"] = True
        self.save()
        code, _ = self.invoke("--dry-run")
        self.assertNotEqual(code, 0)

    def test_rejects_non_pdf_bytes_even_with_matching_hash(self):
        for content in (b"", b"<html>Download unavailable</html>", b"prefix\n%PDF-1.4\n"):
            with self.subTest(content=content):
                self.pdf.write_bytes(content)
                self.data["samples"][0]["sha256"] = hashlib.sha256(content).hexdigest()
                self.save()
                code, result = self.invoke("--dry-run")
                self.assertEqual(code, 1)
                self.assertEqual(result["error"], "manifest.samples[0].file: expected PDF signature at byte zero")
                self.assertFalse(self.out.exists())

    def test_rejects_traversal_and_symlink_even_when_target_is_inside(self):
        self.data["samples"][0]["file"] = "../sample.pdf"
        self.save()
        code, _ = self.invoke("--dry-run")
        self.assertNotEqual(code, 0)
        link = self.root / "link.pdf"
        link.symlink_to(self.pdf)
        self.data["samples"][0]["file"] = link.name
        self.save()
        code, _ = self.invoke("--dry-run")
        self.assertNotEqual(code, 0)

    def test_rejects_relabelled_copies_that_would_inflate_quality_targets(self):
        original = self.data["samples"][0]
        original["question_count"] = 8
        for index in range(1, 8):
            copy = self.root / f"copy-{index}.pdf"
            copy.write_bytes(self.pdf.read_bytes())
            self.data["samples"].append(dict(
                original, id=f"copy-{index}", file=copy.name, sha256=original["sha256"].upper(),
            ))
        self.save()

        code, result = self.invoke("--dry-run")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"], "manifest.samples[1].sha256: duplicate PDF content")
        self.assertFalse(self.out.exists())

    def test_distinct_pdf_digests_only_establish_declared_targets(self):
        original = self.data["samples"].pop()
        for index in range(8):
            pdf = self.root / f"distinct-{index}.pdf"
            content = b"%PDF-1.4\nsynthetic-test-only\n" + bytes([index])
            pdf.write_bytes(content)
            self.data["samples"].append(dict(
                original, id=f"distinct-{index}", file=pdf.name,
                sha256=hashlib.sha256(content).hexdigest(), question_count=8,
            ))
        self.save()

        code, result = self.invoke("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(result["sample_count"], 8)
        self.assertEqual(result["declared_question_count"], 64)
        self.assertTrue(result["targets"]["met"])
        self.assertFalse(result["real_evaluation_ready"])

    def test_rejects_duplicate_json_keys_and_ids(self):
        self.manifest.write_text('{"version":1,"version":1,"samples":[]}', encoding="utf-8")
        code, _ = self.invoke("--dry-run")
        self.assertNotEqual(code, 0)
        self.data["samples"].append(dict(self.data["samples"][0]))
        self.save()
        code, _ = self.invoke("--dry-run")
        self.assertNotEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
