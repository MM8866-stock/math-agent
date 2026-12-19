"""离线评分工具的无数据库契约测试；仅使用合成数据及临时目录。"""

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "interview_score_offline.py"
_SPEC = importlib.util.spec_from_file_location("interview_score_offline_cli", SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_CLI_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_CLI_MODULE)
FIELDS = {"stem": "correct", "options": "unknown", "answer": "incorrect", "explanation": "unknown", "figures": "unknown"}


def inputs():
    manifest = {"version": 1, "samples": [{"id": "s1", "question_count": 2}, {"id": "s2", "question_count": 1}]}
    expected = {"version": 1, "samples": [
        {"id": "s1", "questions": [{"id": "q1", "stem": "one", "answer": "a"}, {"id": "q2", "stem": "two"}]},
        {"id": "s2", "questions": [{"id": "q3", "stem": "three"}]},
    ]}
    review = {"version": 1, "samples": [
        {"id": "s1", "reviewed": True, "duration_seconds": 2, "cost_cny": None, "recognized": [
            {"id": "r1", "question_id": "q1", "fields": dict(FIELDS)},
            {"id": "r2", "question_id": None, "fields": {}},
        ]},
        {"id": "s2", "reviewed": False, "duration_seconds": None, "cost_cny": 0, "recognized": []},
    ]}
    return manifest, expected, review


class OfflineScoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="interview-score-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paths = {name: self.root / f"{name}.json" for name in ("manifest", "expected", "review", "output")}

    def write_inputs(self, documents):
        for name, value in zip(("manifest", "expected", "review"), documents, strict=True):
            self.paths[name].write_text(json.dumps(value), encoding="utf-8")

    def run_cli(self, *, subprocess_mode: bool = False):
        cli_args = [str(SCRIPT)]
        for name, path in self.paths.items():
            cli_args.extend([f"--{name}", str(path)])
        if subprocess_mode:
            return subprocess.run(
                [sys.executable, *cli_args],
                capture_output=True,
                text=True,
                check=False,
            )
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with (
            patch.object(sys, "argv", cli_args),
            contextlib.redirect_stdout(out_buf),
            contextlib.redirect_stderr(err_buf),
        ):
            try:
                rc = int(_CLI_MODULE.main())
            except SystemExit as exc:
                rc = 0 if exc.code is None else (exc.code if isinstance(exc.code, int) else 1)
        return subprocess.CompletedProcess(
            args=[sys.executable, *cli_args],
            returncode=rc,
            stdout=out_buf.getvalue(),
            stderr=err_buf.getvalue(),
        )

    def test_counts_unknowns_and_input_hashes(self):
        self.write_inputs(inputs())
        result = self.run_cli(subprocess_mode=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(self.paths["output"].read_text(encoding="utf-8"))
        self.assertEqual(output["segmentation"], {"tp": 1, "fp": 1, "fn": 2, "precision": 0.5, "recall": 1 / 3})
        self.assertEqual(output["fields"]["stem"], {"correct": 1, "incorrect": 0, "unknown": 2,
                                                   "not_applicable": 0, "source_unassessed": 0})
        self.assertEqual(output["fields"]["answer"]["incorrect"], 1)
        self.assertEqual(output["fields"]["answer"]["not_applicable"], 2)
        self.assertEqual(output["human_reviewed_samples"], 1)
        self.assertEqual(output["duration_seconds"]["known_count"], 1)
        self.assertIsNone(output["duration_seconds"]["p95"])
        self.assertEqual(output["cost_cny"]["values"], [None, 0])
        for name in ("manifest", "expected", "review"):
            self.assertEqual(output["input_sha256"][name], hashlib.sha256(self.paths[name].read_bytes()).hexdigest())

    def test_source_not_assessed_is_distinct_from_absent_and_unjudged(self):
        manifest, expected, review = inputs()
        questions = expected["samples"][0]["questions"]
        questions[0]["unassessed_source_fields"] = ["figures"]
        questions[1]["unassessed_source_fields"] = ["figures"]
        questions[1]["options"] = ["from source"]
        self.write_inputs((manifest, expected, review))
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(self.paths["output"].read_text(encoding="utf-8"))
        self.assertEqual(output["fields"]["figures"]["source_unassessed"], 2)
        self.assertEqual(output["fields"]["figures"]["not_applicable"], 1)
        self.assertEqual(output["fields"]["options"]["unknown"], 1)
        for entry in output["samples"][0]["questions"]:
            self.assertEqual(entry["fields"]["figures"], "source_unassessed")
        self.assertEqual(output["segmentation"]["fn"], 2)

    def test_invalid_unassessed_source_fields_do_not_create_output(self):
        cases = ((None, "unknown"), ("figures", "unknown"), ([[]], "unknown"),
                 (["typo"], "unknown"), (["figures", "figures"], "unknown"),
                 (["answer"], "unknown"), (["figures"], "correct"))
        for index, (names, judgment) in enumerate(cases):
            with self.subTest(names=names, judgment=judgment):
                self.paths["output"] = self.root / f"invalid-unassessed-{index}.json"
                manifest, expected, review = inputs()
                expected["samples"][0]["questions"][0]["unassessed_source_fields"] = names
                review["samples"][0]["recognized"][0]["fields"]["figures"] = judgment
                self.write_inputs((manifest, expected, review))
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("unassessed", result.stderr)
                self.assertFalse(self.paths["output"].exists())

    def test_invalid_human_mapping_does_not_create_output(self):
        original = inputs()
        for case in ("duplicate", "cross_sample", "absent_field", "bad_fp", "nan", "bad_count"):
            with self.subTest(case=case):
                manifest, expected, review = copy.deepcopy(original)
                recognized = review["samples"][0]["recognized"]
                if case == "duplicate":
                    recognized.append({"id": "r3", "question_id": "q1", "fields": dict(FIELDS)})
                elif case == "cross_sample":
                    recognized[0]["question_id"] = "q3"
                elif case == "absent_field":
                    recognized[0]["fields"]["options"] = "correct"
                elif case == "bad_fp":
                    recognized[1]["fields"] = {"stem": "correct"}
                elif case == "nan":
                    review["samples"][0]["cost_cny"] = float("nan")
                else:
                    manifest["samples"][0]["question_count"] = 3
                self.write_inputs((manifest, expected, review))
                result = self.run_cli()
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.paths["output"].exists())

    def test_unobserved_output_is_not_an_observed_empty_result(self):
        manifest, expected, review = inputs()
        manifest["samples"].append({"id": "s3", "question_count": 1})
        expected["samples"].append({"id": "s3", "questions": [{"id": "q4", "stem": "four"}]})
        review["samples"][1]["recognition_observed"] = True
        review["samples"].append({"id": "s3", "reviewed": False, "recognition_observed": False,
                                  "recognized": [], "duration_seconds": 3, "cost_cny": None})
        self.write_inputs((manifest, expected, review))
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(self.paths["output"].read_text(encoding="utf-8"))
        self.assertEqual(output["segmentation"], {"tp": 1, "fp": 1, "fn": 2, "precision": 0.5, "recall": 1 / 3})
        self.assertEqual(output["recognition_coverage"], {"observed_samples": 2, "unobserved_samples": 1,
                                                          "observed_questions": 3, "unobserved_questions": 1})
        self.assertEqual(output["samples"][1]["fn"], 1)
        unobserved = output["samples"][2]
        self.assertIs(unobserved["recognition_observed"], False)
        self.assertEqual([unobserved[k] for k in ("tp", "fp", "fn")], [None, None, None])
        self.assertEqual(unobserved["questions"][0]["fields"]["stem"], "unknown")
        self.assertEqual(output["fields"]["stem"]["unknown"], 3)
        self.assertEqual(output["duration_seconds"]["values"], [2, None, 3])
        self.assertEqual(output["cost_cny"]["values"], [None, 0, None])

    def test_all_unobserved_has_no_precision_or_recall(self):
        manifest, expected, review = inputs()
        for sample in review["samples"]:
            sample.update(recognition_observed=False, recognized=[])
        self.write_inputs((manifest, expected, review))
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(self.paths["output"].read_text(encoding="utf-8"))
        self.assertEqual(output["segmentation"], {"tp": 0, "fp": 0, "fn": 0, "precision": None, "recall": None})
        self.assertEqual(output["recognition_coverage"]["unobserved_questions"], 3)

    def test_invalid_observation_status_is_rejected(self):
        for index, status in enumerate((False, None, 0, "false")):
            with self.subTest(status=status):
                self.paths["output"] = self.root / f"invalid-observation-{index}.json"
                manifest, expected, review = inputs()
                review["samples"][0]["recognition_observed"] = status
                self.write_inputs((manifest, expected, review))
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("recognition_observed", result.stderr)
                self.assertFalse(self.paths["output"].exists())

    def test_out_of_range_measurements_are_rejected_without_traceback(self):
        for index, (key, value) in enumerate((("duration_seconds", 10**400), ("cost_cny", 10**400),
                                              ("cost_cny", True), ("duration_seconds", -1))):
            with self.subTest(key=key, index=index):
                self.paths["output"] = self.root / f"invalid-measurement-{index}.json"
                manifest, expected, review = inputs()
                review["samples"][0][key] = value
                self.write_inputs((manifest, expected, review))
                result = self.run_cli()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"s1: {key}", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(self.paths["output"].exists())

    def test_even_median_stays_finite_when_inputs_are_finite(self):
        manifest, expected, review = inputs()
        low, high = 2.0**1023, 1.5 * 2.0**1023
        for sample, value in zip(review["samples"], (low, high), strict=True):
            sample["cost_cny"] = value
        self.write_inputs((manifest, expected, review))
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        cost = json.loads(self.paths["output"].read_text(encoding="utf-8"))["cost_cny"]
        self.assertEqual(cost["values"], [low, high])
        self.assertEqual(cost["median"], 1.25 * 2.0**1023)
        self.assertEqual(cost["known_count"], 2)

    def test_p95_requires_twenty_known_measurements(self):
        manifest = {"version": 1, "samples": []}
        expected = {"version": 1, "samples": []}
        review = {"version": 1, "samples": []}
        for number in range(1, 21):
            sample_id = f"s{number}"
            manifest["samples"].append({"id": sample_id, "question_count": 0})
            expected["samples"].append({"id": sample_id, "questions": []})
            review["samples"].append({"id": sample_id, "reviewed": False, "recognized": [],
                                      "duration_seconds": number, "cost_cny": None if number == 20 else number})
        self.write_inputs((manifest, expected, review))
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(self.paths["output"].read_text(encoding="utf-8"))
        self.assertEqual(output["duration_seconds"]["p95"], 19)
        self.assertIsNone(output["cost_cny"]["p95"])
        self.assertIsNone(output["segmentation"]["precision"])
        self.assertIsNone(output["segmentation"]["recall"])

    def test_duplicate_json_key_is_rejected(self):
        self.write_inputs(inputs())
        self.paths["review"].write_text('{"version":1,"version":1,"samples":[]}', encoding="utf-8")
        result = self.run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate JSON key", result.stderr)
        self.assertFalse(self.paths["output"].exists())

    def test_existing_output_is_never_overwritten(self):
        self.write_inputs(inputs())
        self.paths["output"].write_text("preserve", encoding="utf-8")
        self.assertNotEqual(self.run_cli().returncode, 0)
        self.assertEqual(self.paths["output"].read_text(encoding="utf-8"), "preserve")


if __name__ == "__main__":
    unittest.main()
