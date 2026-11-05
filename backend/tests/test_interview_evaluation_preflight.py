"""Local preflight checks. This suite never contacts a database or a model."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_interview_samples.py"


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

    def invoke(self, *extra):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--manifest", str(self.manifest), "--output-dir", str(self.out), *extra],
            text=True, capture_output=True, check=False,
        )
        return completed.returncode, json.loads(completed.stdout)

    def test_valid_preflight_is_read_only_and_not_a_quality_claim(self):
        code, result = self.invoke("--dry-run")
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
