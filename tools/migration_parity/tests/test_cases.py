"""检查首批用例资产的一致性；不是严格 schema 或真实 HTTP 验收。"""

import copy
import hashlib
import re
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from tools.migration_parity import environment, questions_seed
from tools.migration_parity.cli import exit_code
from tools.migration_parity.fixtures.build_pdf import build_pdf
from tools.migration_parity.format import canonical_bytes, load_suite
from tools.migration_parity.model import ToolError
from tools.migration_parity.records import compare_bundle, load_baseline
from tools.migration_parity.suite import expected_pairs, summarize

ROOT = Path(__file__).resolve().parents[1]


class CaseCatalogTests(unittest.TestCase):
    """python-smoke 用例目录与固定夹具的一致性回归。"""
    def setUp(self) -> None:
        """加载 smoke 套件与 papers 夹具。"""
        self.document = json.loads((ROOT / "requests/python-smoke.json").read_bytes())
        self.cases = self.document["cases"]
        self.by_id = {case["case_id"]: case for case in self.cases}
        self.fixture = json.loads((ROOT / "fixtures/papers.json").read_bytes())

    def test_initial_scope_is_explicit(self) -> None:
        """初始 scope 的用例 id 显式且固定。"""
        expected_ids = [
            "A-health-001",
            "A-auth-missing-001",
            "A-auth-expired-001",
            "B-admin-denied-001",
            "A-paper-detail-001",
            "A-paper-null-001",
            "A-paper-list-empty-001",
            "A-paper-not-found-001",
            "A-paper-pdf-001",
            "B-paper-edit-001",
        ]
        case_ids = [case["case_id"] for case in self.cases]
        self.assertEqual(case_ids, expected_ids)
        self.assertEqual(len(self.by_id), 10)
        self.assertEqual(self.document["schema_version"], 1)
        self.assertEqual(self.document["contract_revision"], "smoke-v1")
        self.assertEqual(self.document["fixture_set"], self.fixture["fixture_set"])
        self.assertEqual(self.document["dependency_profile"], "none-v1")

        scopes = json.loads((ROOT / "requests/scopes.json").read_bytes())
        self.assertEqual(set(scopes),
                         {"python-smoke-v1", "stage1-read-v1", "stage1-rpc-v1", "stage1-rpc-v2",
                          "stage1-rpc-v3",
                          "stage2-query-v1", "stage2-edit-v1", "stage2-policy-v1",
                          "stage2-review-read-v1",
                          "stage2-review-quarantine-v1", "stage2-review-unbound-v1",
                          "stage2-review-write-v1", "stage2-assets-v1",
                          "stage2-models-v1", "stage2-models-bindings-v1"})
        scope = scopes["python-smoke-v1"]
        self.assertEqual(scope["scope_id"], "python-smoke-v1")
        self.assertEqual(scope["targets"], ["python"])
        self.assertIs(scope["claims_full_dual"], False)
        self.assertEqual(scope["suite"], "python-smoke.json")
        self.assertEqual(scope["case_ids"], case_ids)
        self.assertEqual(
            set(scope["required_capabilities"]),
            {capability for case in self.cases for capability in case["capability_ids"]},
        )
        self.assertEqual(
            set(scope["required_capabilities"]),
            {"health", "auth", "paper-detail", "paper-list", "paper-file", "paper-edit"},
        )

    def test_requests_are_isolated_and_declare_identities_without_credentials(self) -> None:
        """每个用例隔离且只声明身份，不含凭据。"""
        identities = set()
        for case in self.cases:
            with self.subTest(case_id=case["case_id"]):
                self.assertEqual(case["coverage_class"], "dual")
                self.assertEqual(case["isolation"], "fresh_fixture")
                self.assertEqual(case["unit"], case["case_id"][0])
                self.assertEqual(case["limitations"], [])
                for step in case.get("steps", [case]):
                    request = step["request"]
                    self.assertTrue(request["path"].startswith("/api/v1/"))
                    self.assertEqual(request["query"], {})
                    self.assertEqual(request["headers"], {"Accept": "application/json"})
                    identities.add(request["identity"])
        self.assertEqual(identities, {"none", "expired", "user", "admin"})

    def test_health_and_auth_cases_preserve_the_declared_contract(self) -> None:
        """health 与鉴权用例保持声明的请求与期望契约。"""
        health = self.by_id["A-health-001"]
        self.assertEqual(health["request"]["path"], "/api/v1/health")
        self.assertEqual(health["request"]["identity"], "none")
        self.assertEqual(health["expect"], {"status": 200, "json_paths": {"$.status": "ok"}})
        expected = {
            "A-auth-missing-001": ("none", "GET", "/api/v1/papers", 401, "INVALID_TOKEN"),
            "A-auth-expired-001": ("expired", "GET", "/api/v1/papers", 401, "INVALID_TOKEN"),
            "B-admin-denied-001": (
                "user", "POST", "/api/v1/papers/batch-delete", 403, "PERMISSION_DENIED"
            ),
        }
        for case_id, (identity, method, path, status, code) in expected.items():
            with self.subTest(case_id=case_id):
                case = self.by_id[case_id]
                self.assertEqual(case["request"]["identity"], identity)
                self.assertEqual(case["request"]["method"], method)
                self.assertEqual(case["request"]["path"], path)
                self.assertEqual(case["expect"]["status"], status)
                self.assertEqual(case["expect"]["json_paths"]["$.error.code"], code)
        self.assertEqual(
            self.by_id["A-auth-expired-001"]["expect"]["json_paths"]["$.error.message"],
            "Token has expired",
        )
        self.assertEqual(
            self.by_id["B-admin-denied-001"]["request"]["body"]["json"],
            {"paper_ids": [self.fixture["papers"][0]["id"]]},
        )

    def test_paper_detail_null_and_empty_list_match_manual_fixtures(self) -> None:
        """论文详情、null 与空列表与手工夹具一致。"""
        first, second = self.fixture["papers"]
        detail = self.by_id["A-paper-detail-001"]
        self.assertEqual(detail["request"]["path"], f"/api/v1/papers/{first['id']}")
        self.assertEqual(detail["expect"]["status"], 200)
        self.assertEqual(
            detail["expect"]["json_paths"],
            {
                "$.id": first["id"],
                "$.paper_title": first["paper_title"],
                "$.version": 1,
                "$.grade": None,
                "$.question_count": 0,
                "$.current_result_job_id": None,
            },
        )
        null_case = self.by_id["A-paper-null-001"]
        self.assertIs(second["with_pdf"], False)
        self.assertEqual(null_case["request"]["path"], f"/api/v1/papers/{second['id']}")
        self.assertEqual(null_case["expect"]["status"], 200)
        self.assertEqual(
            null_case["expect"]["json_paths"],
            {"$.source_info.standard_file_id": None, "$.source_info.content_hash": None},
        )
        empty_list = self.by_id["A-paper-list-empty-001"]
        self.assertEqual(empty_list["request"]["path"], "/api/v1/papers")
        self.assertEqual(
            empty_list["expect"],
            {"status": 200, "json_paths": {"$.items": [], "$.total": 0, "$.page": 1, "$.page_size": 20}},
        )

    def test_not_found_targets_unseeded_id_and_keeps_details_absent(self) -> None:
        """未播种 id 的 404 用例保持详情字段缺失。"""
        case = self.by_id["A-paper-not-found-001"]
        missing_id = "20000000-0000-0000-0000-000000000099"
        self.assertNotIn(missing_id, {paper["id"] for paper in self.fixture["papers"]})
        self.assertEqual(case["request"]["path"], f"/api/v1/papers/{missing_id}")
        self.assertEqual(
            case["expect"],
            {
                "status": 404,
                "json_paths": {
                    "$.error.code": "RESOURCE_NOT_FOUND",
                    "$.error.message": "Paper not found",
                },
                "assertions": [{"path": "$.error.details", "op": "absent"}],
            },
        )

    def test_pdf_expectation_matches_the_fixed_bytes_and_paper(self) -> None:
        """PDF 期望与固定字节及对应论文一致。"""
        case = self.by_id["A-paper-pdf-001"]
        paper = self.fixture["papers"][0]
        self.assertIs(paper["with_pdf"], True)
        self.assertEqual(case["request"]["path"], f"/api/v1/papers/{paper['id']}/standard-pdf")
        pdf = build_pdf()
        self.assertEqual(case["expect"]["status"], 200)
        self.assertEqual(case["expect"]["bytes_sha256"], hashlib.sha256(pdf).hexdigest())
        self.assertEqual(case["expect"]["bytes_length"], len(pdf))
        self.assertEqual(case["expect"]["headers"], {"content-type": "application/pdf"})
        self.assertEqual(case["compare"]["mode"], "bytes")
        self.assertEqual(case["compare"]["header_names"], ["content-type", "content-disposition"])

    def test_edit_workflow_reads_back_success_and_rejected_stale_write(self) -> None:
        """编辑工作流的读回成功与陈旧写入被拒。"""
        steps = self.by_id["B-paper-edit-001"]["steps"]
        self.assertEqual(
            [step["step_id"] for step in steps],
            ["before", "patch", "read", "conflict", "unchanged"],
        )
        self.assertEqual(
            [step["request"]["method"] for step in steps],
            ["GET", "PATCH", "GET", "PATCH", "GET"],
        )
        paper_id = self.fixture["papers"][0]["id"]
        self.assertTrue(all(step["request"]["path"] == f"/api/v1/papers/{paper_id}" for step in steps))
        self.assertEqual(steps[0]["expect"]["json_paths"]["$.version"], 1)
        self.assertEqual(
            steps[0]["capture"], {"initial_version": {"path": "$.version", "type": "integer"}}
        )
        self.assertEqual(
            steps[1]["request"]["body"]["json"],
            {"version": {"$var": "initial_version"}, "paper_title": "契约样本甲-改"},
        )
        self.assertEqual(
            steps[3]["request"]["body"]["json"],
            {"version": {"$var": "initial_version"}, "paper_title": "不应写入"},
        )
        self.assertEqual(
            steps[3]["expect"],
            {"status": 409, "json_paths": {"$.error.code": "VERSION_CONFLICT", "$.error.message": "Paper version conflict"}},
        )
        for index in (1, 2, 4):
            with self.subTest(step_id=steps[index]["step_id"]):
                self.assertEqual(
                    steps[index]["expect"],
                    {
                        "status": 200,
                        "json_paths": {"$.id": paper_id, "$.version": 2, "$.paper_title": "契约样本甲-改"},
                        "assertions": [{"path": "$.updated_at", "op": "iso8601"}],
                    },
                )
                rules = steps[index]["compare"]["ignore_paths"]
                self.assertEqual([rule["path"] for rule in rules], ["$.updated_at"])
                self.assertTrue(rules[0]["reason"])
                self.assertTrue(rules[0]["approval"])


class CatalogSchemaTests(unittest.TestCase):
    """套件目录必须通过严格 schema。"""
    def test_smoke_suite_passes_strict_schema(self) -> None:
        """smoke 套件通过严格 schema 校验。"""
        document = load_suite((ROOT / "requests/python-smoke.json").read_bytes())
        self.assertEqual(len(document["cases"]), 10)
        self.assertTrue(all("steps" in case for case in document["cases"]))
        self.assertEqual(len(document["cases"][-1]["steps"]), 5)


class Stage1ThresholdTests(unittest.TestCase):
    """S1-06.2：阶段1门槛只认已注册的三个 A/两个 R，不继承顶层十份批准。"""

    def setUp(self) -> None:
        """加载 scopes 与三个已登记套件。"""
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.suites = {"stage1-read-v1": load_suite((requests / "stage1-read.json").read_bytes()),
                       "stage1-rpc-v1": load_suite((requests / "stage1-rpc.json").read_bytes()),
                       "python-smoke-v1": load_suite((requests / "python-smoke.json").read_bytes())}
        self.approved = ROOT / "recordings/approved"

    def pass_reports(self, scope_id: str) -> list[dict]:
        """按注册用例合成的通过报告；不代表任何真实 HTTP 结果。"""
        cases = {case["case_id"]: case for case in self.suites[scope_id]["cases"]}
        return [{"target": "python", "case_id": case_id, "status": "PASS",
                 "capability_ids": cases[case_id]["capability_ids"]}
                for case_id in self.scopes[scope_id]["case_ids"]]

    def test_stage1_scopes_are_exactly_three_a_and_two_r(self) -> None:
        """stage1 范围恰好是三个 A 与两个 R 用例。"""
        for scope_id, suite_name, unit, count in (("stage1-read-v1", "stage1-read.json", "A", 3),
                                                  ("stage1-rpc-v1", "stage1-rpc.json", "R", 2)):
            scope, suite = self.scopes[scope_id], self.suites[scope_id]
            with self.subTest(scope=scope_id):
                self.assertEqual(scope["suite"], suite_name)
                self.assertEqual(scope["targets"], ["python"])
                self.assertIs(scope["claims_full_dual"], False)
                self.assertEqual(len(scope["case_ids"]), count)
                self.assertEqual(scope["case_ids"], [case["case_id"] for case in suite["cases"]])
                self.assertEqual({case["unit"] for case in suite["cases"]}, {unit})
                self.assertTrue(all(case["case_id"].startswith(unit + "-") for case in suite["cases"]))
                self.assertEqual(set(scope["required_capabilities"]),
                                 {capability for case in suite["cases"] for capability in case["capability_ids"]})
                self.assertEqual(len(expected_pairs(scope)), count)
                summary, code = summarize(scope, self.pass_reports(scope_id))
                self.assertEqual((code, summary["counts"]["PASS"]), (0, count))
                self.assertEqual((summary["missing"], summary["extra"]), ([], []))
        # 顶层十份批准属于 python-smoke-v1：全量移给阶段1门槛必须失败。
        smoke = self.scopes["python-smoke-v1"]
        self.assertEqual(len(smoke["case_ids"]), 10)
        self.assertEqual(len(list(self.approved.glob("*.json"))), 10)
        read_ids = set(self.scopes["stage1-read-v1"]["case_ids"])
        self.assertEqual(read_ids & set(smoke["case_ids"]), {"A-health-001", "A-paper-detail-001"})
        self.assertEqual(read_ids - set(smoke["case_ids"]), {"A-paper-list-001"})
        self.assertFalse(set(self.scopes["stage1-rpc-v1"]["case_ids"]) & set(smoke["case_ids"]))
        summary, code = summarize(self.scopes["stage1-read-v1"], self.pass_reports("python-smoke-v1"))
        self.assertEqual(code, 2)
        self.assertEqual({item["case_id"] for item in summary["missing"]}, {"A-paper-list-001"})
        self.assertEqual(len(summary["extra"]), 8)

    def test_stage1_approved_baselines_bind_to_the_registered_cases(self) -> None:
        """已批准基线与登记的用例一一对应。"""
        for scope_id in ("stage1-read-v1", "stage1-rpc-v1"):
            scope, suite = self.scopes[scope_id], self.suites[scope_id]
            root = self.approved / scope_id
            self.assertEqual(sorted(path.name for path in root.glob("*.json")),
                             sorted(case["case_id"] + ".json" for case in suite["cases"]))
            self.assertEqual(sorted(scope["case_ids"]), sorted(case["case_id"] for case in suite["cases"]))
            for case in suite["cases"]:
                bundle = load_baseline(root, case["case_id"], approved_only=True)
                with self.subTest(scope=scope_id, case_id=case["case_id"]):
                    self.assertEqual(bundle["state"], "approved")
                    self.assertEqual(bundle["source_target"], "python")
                    self.assertEqual(bundle["fingerprints"]["contract_revision"], suite["contract_revision"])
                    self.assertEqual(bundle["fingerprints"]["fixture_set"], suite["fixture_set"])
                    self.assertEqual(bundle["fingerprints"]["case_sha256"],
                                     hashlib.sha256(canonical_bytes(case)).hexdigest())
                    self.assertEqual(bundle["applied_rules"],
                                     [{"step_id": step["step_id"], "compare": step["compare"]}
                                      for step in case["steps"]])
                    self.assertEqual(bundle["limitations"], case["limitations"])

    def test_removing_one_stage1_case_or_report_never_passes(self) -> None:
        """少一个用例或报告时永不通过。"""
        for scope_id in ("stage1-read-v1", "stage1-rpc-v1"):
            scope, reports = self.scopes[scope_id], self.pass_reports(scope_id)
            self.assertEqual(summarize(scope, reports)[1], 0)
            removed = scope["case_ids"][0]
            summary, code = summarize(dict(scope, case_ids=scope["case_ids"][1:]), reports)
            with self.subTest(scope=scope_id, removed=removed, kind="scope"):
                self.assertEqual(code, 2)
                self.assertEqual(summary["extra"], [{"target": "python", "case_id": removed}])
            summary, code = summarize(scope, reports[1:])
            with self.subTest(scope=scope_id, removed=removed, kind="report"):
                self.assertEqual(code, 2)
                self.assertEqual(summary["missing"], [{"target": "python", "case_id": removed}])
                self.assertEqual(summary["extra"], [])

    def test_tampered_approved_response_field_is_a_diff_not_a_pass(self) -> None:
        """篡改已批准响应字段应判为差异而非通过。"""
        def health(value):
            value["status"] = "down"

        def list_title(value):
            value["items"][0]["paper_title"] = "篡改标题"

        def detail_title(value):
            value["paper_title"] = "篡改标题"

        for scope_id, case_id, mutate in (("stage1-read-v1", "A-health-001", health),
                                          ("stage1-rpc-v1", "R-import-list-001", list_title),
                                          ("stage1-rpc-v1", "R-import-detail-001", detail_title)):
            root = self.approved / scope_id
            baseline = load_baseline(root, case_id, approved_only=True)
            actual = copy.deepcopy(baseline)
            actual.update(state="candidate", approval=None)
            mutate(actual["responses"][0]["snapshot"]["body"]["value"])
            issues = compare_bundle(baseline, actual, "python")
            with self.subTest(case_id=case_id):
                self.assertEqual([issue.code for issue in issues], ["VALUE_MISMATCH"])
                self.assertEqual(exit_code(["DIFF"]), 1)
            forged = copy.deepcopy(actual)
            forged["fingerprints"] = dict(baseline["fingerprints"], case_sha256="f" * 64)
            with self.subTest(case_id=case_id, forged="fingerprints"), self.assertRaises(ToolError):
                compare_bundle(baseline, forged, "python")


class Stage1RpcV2ContractTests(unittest.TestCase):
    """新契约版本 stage1-rpc-v2：沿用 v1 fixture 与用例，期望字段清单加入 recognition_evaluation。"""

    NEW_PATHS = {"R-import-list-001": ("$.items[0].recognition_evaluation",
                                       "$.items[1].recognition_evaluation"),
                 "R-import-detail-001": ("$.recognition_evaluation",)}

    def setUp(self) -> None:
        """加载 v1/v2 套件与其 scope。"""
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.v1 = load_suite((requests / "stage1-rpc.json").read_bytes())
        self.v2 = load_suite((requests / "stage1-rpc-v2.json").read_bytes())
        self.scope = self.scopes["stage1-rpc-v2"]
        self.cases = {case["case_id"]: case for case in self.v2["cases"]}
        self.v1_cases = {case["case_id"]: case for case in self.v1["cases"]}

    def test_scope_registers_the_same_two_cases_with_v1_capabilities(self) -> None:
        """v2 scope 登记同样两个用例并沿用 v1 能力。"""
        v1_scope = self.scopes["stage1-rpc-v1"]
        self.assertEqual(self.scope["scope_id"], "stage1-rpc-v2")
        self.assertEqual(self.scope["suite"], "stage1-rpc-v2.json")
        self.assertEqual(self.scope["targets"], ["python"])
        self.assertIs(self.scope["claims_full_dual"], False)
        self.assertEqual(self.scope["case_ids"], v1_scope["case_ids"])
        self.assertEqual(self.scope["required_capabilities"], v1_scope["required_capabilities"])
        self.assertEqual(self.scope["case_ids"], [case["case_id"] for case in self.v2["cases"]])
        self.assertEqual(expected_pairs(self.scope),
                         {("python", case_id) for case_id in self.scope["case_ids"]})
        # v1 注册项原样保留，继续指向不含新键的旧 suite。
        self.assertEqual(v1_scope["suite"], "stage1-rpc.json")
        self.assertEqual(v1_scope["scope_id"], "stage1-rpc-v1")

    def test_suite_reuses_the_v1_fixture_and_dependency_profile(self) -> None:
        """v2 套件复用 v1 的夹具与依赖 profile。"""
        self.assertEqual(self.v2["contract_revision"], "stage1-rpc-v2")
        self.assertEqual(self.v2["schema_version"], self.v1["schema_version"])
        self.assertEqual(self.v2["fixture_set"], self.v1["fixture_set"])
        self.assertEqual(self.v2["fixture_set"], "stage1-rpc-v1")
        self.assertEqual(self.v2["dependency_profile"], self.v1["dependency_profile"])
        fixture = json.loads((ROOT / "fixtures/stage1-rpc-v1.json").read_bytes())
        self.assertEqual(self.v2["fixture_set"], fixture["fixture_set"])
        self.assertIn(self.v2["fixture_set"], environment.SEED_PROFILES)

    def test_v2_differs_from_v1_only_in_revision_and_the_new_field(self) -> None:
        """逐字段对比：只允许 contract_revision 与新键出现，不放宽规则、不加忽略路径。"""
        expected = copy.deepcopy(self.v1)
        expected["contract_revision"] = "stage1-rpc-v2"
        for case in expected["cases"]:
            for path in self.NEW_PATHS[case["case_id"]]:
                case["steps"][0]["expect"]["json_paths"][path] = False
        self.assertEqual(canonical_bytes(self.v2),
                         canonical_bytes(load_suite(canonical_bytes(expected))))

    def test_every_case_declares_the_new_key_and_keeps_v1_expectations(self) -> None:
        """每个用例声明新键并保留 v1 的期望值。"""
        for case_id, paths in self.NEW_PATHS.items():
            case, before = self.cases[case_id], self.v1_cases[case_id]
            step, prior = case["steps"][0], before["steps"][0]
            with self.subTest(case_id=case_id):
                for path in paths:
                    self.assertIs(step["expect"]["json_paths"][path], False)
                without = {path: value for path, value in step["expect"]["json_paths"].items()
                           if path not in paths}
                self.assertEqual(without, prior["expect"]["json_paths"])
                self.assertEqual(step["expect"]["status"], prior["expect"]["status"])
                self.assertEqual(step["expect"]["assertions"], prior["expect"]["assertions"])
                self.assertEqual(step["request"], prior["request"])
                self.assertEqual(step["compare"], prior["compare"])
                self.assertEqual(step["compare"]["ignore_paths"], [])
                self.assertEqual(step["compare"]["allow_extra_paths"], [])
                self.assertEqual(case["capability_ids"], before["capability_ids"])
                self.assertEqual(case["limitations"], before["limitations"])
                self.assertEqual(case["coverage_class"], before["coverage_class"])
                self.assertEqual(case["isolation"], before["isolation"])

    def test_registered_suites_match_their_fixture_profile(self) -> None:
        """已登记套件与各自夹具 profile 对应一致。"""
        for profile, names in environment.REGISTERED_SUITES.items():
            self.assertIn(profile, environment.SEED_PROFILES)
            for name in names:
                suite = load_suite((ROOT / "requests" / name).read_bytes())
                with self.subTest(profile=profile, suite=name):
                    self.assertEqual(suite["fixture_set"], profile)
                    for case in suite["cases"]:
                        self.assertEqual(environment._prepared_case(ROOT / "requests" / name,
                                                                   case["case_id"]),
                                         (suite, case))
        self.assertEqual(environment.REGISTERED_SUITES["stage1-rpc-v1"],
                         ("stage1-rpc.json", "stage1-rpc-v2.json", "stage1-rpc-v3.json"))

    def test_only_registered_suite_bytes_are_accepted_for_a_fixture(self) -> None:
        """同一 fixture 集只接受登记文件；内容不同的新 suite 仍必须被拒（fail-closed）。"""
        suite, case = environment._prepared_case(ROOT / "requests/stage1-rpc-v2.json",
                                                "R-import-list-001")
        self.assertTrue(environment.registered_suite_matches(suite, case, "R-import-list-001"))
        # 用一个**尚未登记**的版本名验证 fail-closed；v3 已登记，故取 v4。
        forged = copy.deepcopy(self.v2)
        forged["contract_revision"] = "stage1-rpc-v4"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in environment.REGISTERED_SUITES["stage1-rpc-v1"]:
                (root / name).write_bytes((ROOT / "requests" / name).read_bytes())
            (root / "stage1-rpc-v4.json").write_bytes(canonical_bytes(forged))
            with patch.object(environment, "REQUESTS", root):
                other, other_case = environment._prepared_case(root / "stage1-rpc-v4.json",
                                                              "R-import-list-001")
                self.assertFalse(environment.registered_suite_matches(other, other_case,
                                                                     "R-import-list-001"))

    def test_v1_and_v2_suite_bytes_are_pinned(self) -> None:
        """v1 仍参与旧基线的 case_sha256：文件不得被本次新增改动。"""
        for name, digest in (("requests/stage1-rpc.json",
                              "4cc46b91fdddba97115748b788436486b41e74ffbc5bc37ff2cdcb85f90f2a94"),
                             ("requests/stage1-rpc-v2.json",
                              "048699d63929188f0cba91546125c5d6ec369fd3bdac2a8221d54563dfcefbb4")):
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), digest)


class Stage2QueryContractTests(unittest.TestCase):
    """S2-01.1：questions-v1 样本、stage2-query-v1 注册与逐 case 同一前态。"""

    def setUp(self) -> None:
        """加载 stage2-query 的 scope、套件与 questions 夹具。"""
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.suite = load_suite((requests / "stage2-query.json").read_bytes())
        self.scope = self.scopes["stage2-query-v1"]
        self.fixture = json.loads((ROOT / "fixtures" / "questions.json").read_bytes())

    def test_scope_registers_the_seven_full_capability_ids(self) -> None:
        """stage2 scope 登记七个完整能力 id。"""
        self.assertEqual(self.scope["scope_id"], "stage2-query-v1")
        self.assertEqual(self.scope["suite"], "stage2-query.json")
        self.assertEqual(self.scope["targets"], ["python"])
        self.assertIs(self.scope["claims_full_dual"], False)
        self.assertEqual(self.scope["case_ids"], [case["case_id"] for case in self.suite["cases"]])
        self.assertEqual(sorted(self.scope["required_capabilities"]),
                         ["papers-05", "papers-06", "papers-07", "questions-01", "questions-02",
                          "questions-04", "questions-08"])
        self.assertEqual(set(self.scope["required_capabilities"]),
                         {capability for case in self.suite["cases"]
                          for capability in case["capability_ids"]})
        self.assertEqual(self.suite["contract_revision"], "stage2-query-v1")
        self.assertEqual(self.suite["fixture_set"], questions_seed.PROFILE)
        self.assertEqual(self.suite["dependency_profile"], "none-v1")

    def test_every_case_restores_the_same_registered_fixture_state(self) -> None:
        """一个 fixture_set 只对应一个登记 suite，且每 case 独立准备、不依赖上一 case 的写入。"""
        requests = ROOT / "requests"
        declaring = [path.name for path in sorted(requests.glob("*.json"))
                     if path.name != "scopes.json"
                     and load_suite(path.read_bytes()).get("fixture_set") == questions_seed.PROFILE]
        self.assertEqual(declaring, ["stage2-query.json"])
        self.assertIn(questions_seed.PROFILE, environment.SEED_PROFILES)
        command = environment._seed_command(questions_seed.PROFILE)
        self.assertEqual(command[-2:], ("seed", questions_seed.PROFILE))
        self.assertIn("tools.migration_parity.env_seed", command)
        for case in self.suite["cases"]:
            with self.subTest(case_id=case["case_id"]):
                self.assertEqual(case["isolation"], "fresh_fixture")
                self.assertEqual(case["unit"], "A")
                self.assertEqual(case["coverage_class"], "dual")
                self.assertEqual(len(case["steps"]), 1)
                self.assertNotIn("capture", case["steps"][0])
                suite, registered = environment._prepared_case(
                    requests / "stage2-query.json", case["case_id"])
                self.assertEqual(suite, self.suite)
                self.assertEqual(registered, case)

    def test_fixture_pins_q1_q2_p1_p2_p3_figure_roles_and_tied_audit(self) -> None:
        """夹具固定 q1/q2/p1/p2/p3 的图形角色与并列审计。"""
        fixture = self.fixture
        self.assertEqual(fixture["fixture_set"], "questions-v1")
        q1, q2 = fixture["questions"]
        self.assertEqual(q1["stem_text"], "3. 已知 a、b 为实数，求 a+b 的值。")
        self.assertEqual((q1["version"], q2["version"]), (1, 1))
        self.assertIsNone(q1["options_json"])
        self.assertEqual(q2["options_json"], [])
        self.assertIsNone(q2["answer_text"])
        self.assertIsNone(q2["created_by_job_id"])
        self.assertEqual([paper["exam_year"] for paper in fixture["papers"]], [2025, 2025, None])
        self.assertEqual([paper["relation"]["question_no"] for paper in fixture["papers"]],
                         ["3", "3", "3"])
        self.assertEqual({paper["relation"]["question_id"] for paper in fixture["papers"]}, {q1["id"]})
        self.assertNotIn(q2["id"], {paper["relation"]["question_id"] for paper in fixture["papers"]})
        self.assertEqual([row["role"] for row in fixture["figure_references"]],
                         ["stem", "solution", None])
        self.assertEqual([row["position"] for row in fixture["figure_references"]], [0, 1, 2])
        events = fixture["audit_events"]
        self.assertEqual(len({event["id"] for event in events}), 2)
        self.assertEqual(events[0]["id"] < events[1]["id"], True)
        self.assertEqual({event["paper_id"] for event in events}, {fixture["papers"][0]["id"]})
        expected = questions_seed._expected(fixture)
        self.assertEqual(expected["audit_events"][0]["created_at"],
                         expected["audit_events"][1]["created_at"])
        self.assertNotEqual(expected["audit_events"][0]["id"], expected["audit_events"][1]["id"])

    def test_versioned_fixture_and_suite_bytes_are_pinned(self) -> None:
        """样本或请求文件被改写时必须同步更新本测试，避免静默改变共同基线。"""
        for name, digest in (("fixtures/questions.json",
                              "56a4e693717b01c44ba5b85ef4ab73cc386815b3e98b9d878b6927cb26a39759"),
                             ("requests/stage2-query.json",
                              "5f83f9d61336a78430091447257c4dc7342d8361088b378c06f371fc0fb510d2")):
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), digest)
        self.assertEqual(expected_pairs(self.scope), {("python", case_id)
                                                      for case_id in self.scope["case_ids"]})


class Stage2EditContractTests(unittest.TestCase):
    """S2-03：stage2-edit-v1 样本、scope 注册与逐 case 同一前态。"""

    PROFILE = "stage2-edit-v1"

    def setUp(self) -> None:
        """加载 stage2-edit 的 scope、套件与夹具。"""
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.suite = load_suite((requests / "stage2-edit.json").read_bytes())
        self.scope = self.scopes[self.PROFILE]
        self.fixture = json.loads((ROOT / "fixtures" / "stage2-edit.json").read_bytes())

    def test_scope_registers_the_two_full_capability_ids(self) -> None:
        """stage2-edit scope 登记 papers-04 与 questions-03 两个完整能力 id。"""
        self.assertEqual(self.scope["scope_id"], self.PROFILE)
        self.assertEqual(self.scope["suite"], "stage2-edit.json")
        self.assertEqual(self.scope["targets"], ["python"])
        self.assertIs(self.scope["claims_full_dual"], False)
        self.assertEqual(self.scope["case_ids"], [case["case_id"] for case in self.suite["cases"]])
        self.assertEqual(sorted(self.scope["required_capabilities"]),
                         ["papers-04", "questions-03"])
        self.assertEqual(set(self.scope["required_capabilities"]),
                         {capability for case in self.suite["cases"]
                          for capability in case["capability_ids"]})
        self.assertEqual(self.suite["contract_revision"], self.PROFILE)
        self.assertEqual(self.suite["fixture_set"], self.PROFILE)
        self.assertEqual(self.suite["dependency_profile"], "none-v1")

    def test_every_case_restores_the_same_registered_fixture_state(self) -> None:
        """一个 fixture_set 只对应一个登记 suite，且每 case 独立准备、不依赖上一 case 的写入。"""
        requests = ROOT / "requests"
        declaring = [path.name for path in sorted(requests.glob("*.json"))
                     if path.name != "scopes.json"
                     and load_suite(path.read_bytes()).get("fixture_set") == self.PROFILE]
        self.assertEqual(declaring, ["stage2-edit.json"])
        self.assertIn(self.PROFILE, environment.SEED_PROFILES)
        self.assertEqual(environment.REGISTERED_SUITES[self.PROFILE], ("stage2-edit.json",))
        command = environment._seed_command(self.PROFILE)
        self.assertEqual(command[-2:], ("seed", self.PROFILE))
        self.assertIn("tools.migration_parity.env_seed", command)
        for case in self.suite["cases"]:
            with self.subTest(case_id=case["case_id"]):
                self.assertEqual(case["isolation"], "fresh_fixture")
                self.assertEqual(case["unit"], "B")
                self.assertEqual(case["coverage_class"], "dual")
                suite, registered = environment._prepared_case(
                    requests / "stage2-edit.json", case["case_id"])
                self.assertEqual(suite, self.suite)
                self.assertEqual(registered, case)

    def test_fixture_pins_editable_rows_embeddings_and_figure_roles(self) -> None:
        """夹具固定可编辑行、旧向量行与题图角色，写场景彼此不共用同一行。"""
        fixture = self.fixture
        self.assertEqual(fixture["fixture_set"], self.PROFILE)
        questions = fixture["questions"]
        self.assertEqual(len(questions), 5)
        self.assertTrue(all(question["version"] == 1 for question in questions))
        self.assertTrue(all(question["quality_status"] == "active" for question in questions))
        self.assertTrue(questions[0]["stem_text"].startswith("3."))
        embeddings = fixture["embeddings"]
        self.assertEqual(len(embeddings), 2)
        self.assertEqual({row["embedding_dimension"] for row in embeddings}, {1024})
        self.assertEqual({row["candidate_id"] for row in embeddings}, {None})
        self.assertEqual(len({row["question_id"] for row in embeddings}), 2)
        self.assertLessEqual({row["question_id"] for row in embeddings},
                             {question["id"] for question in questions})
        references = fixture["figure_references"]
        self.assertEqual([row["role"] for row in references],
                         ["stem", "solution", None] * 2)
        self.assertEqual(len({row["question_id"] for row in references}), 2)
        expected = questions_seed._expected(fixture)
        self.assertEqual(len(expected["question_embeddings"]), 2)
        # 题图产物必须挂在 image/* 的文件行上，否则配图校验会拒绝所有引用。
        self.assertEqual([row["mime_type"] for row in expected["files"]],
                         ["application/pdf", "image/png"])
        self.assertEqual({row["file_id"] for row in expected["processing_artifacts"]},
                         {fixture["image_file"]["id"]})

    def test_versioned_fixture_and_suite_bytes_are_pinned(self) -> None:
        """样本或请求文件被改写时必须同步更新本测试，避免静默改变共同基线。"""
        for name, digest in (("fixtures/stage2-edit.json",
                              "034e4eee667025cb58181c28fa3499a2893a38f17b1c96ed199e4b3e257053a2"),
                             ("requests/stage2-edit.json",
                              "2f5546d17ca3d97a7a48dac3eb971faef10060c5d6fa8329b3fc069ad4add10f")):
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), digest)
        self.assertEqual(expected_pairs(self.scope), {("python", case_id)
                                                      for case_id in self.scope["case_ids"]})


class Stage2PolicyContractTests(unittest.TestCase):
    """S2-06：stage2-policy-v1 空策略前态、scope 注册与逐 case 同一前态。"""

    PROFILE = "stage2-policy-v1"

    def setUp(self) -> None:
        """加载 stage2-policy 的 scope、套件与夹具。"""
        from tools.migration_parity import policy_seed
        self.policy_seed = policy_seed
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.suite = load_suite((requests / "stage2-policy.json").read_bytes())
        self.scope = self.scopes[self.PROFILE]
        self.fixture = json.loads((ROOT / "fixtures" / "stage2-policy.json").read_bytes())

    def test_scope_registers_the_three_full_capability_ids(self) -> None:
        """stage2-policy scope 登记 settings-23/24/25 三个完整能力 id。"""
        self.assertEqual(self.scope["scope_id"], self.PROFILE)
        self.assertEqual(self.scope["suite"], "stage2-policy.json")
        self.assertEqual(self.scope["targets"], ["python"])
        self.assertIs(self.scope["claims_full_dual"], False)
        self.assertEqual(self.scope["case_ids"], [case["case_id"] for case in self.suite["cases"]])
        self.assertEqual(sorted(self.scope["required_capabilities"]),
                         ["settings-23", "settings-24", "settings-25"])
        self.assertEqual(self.suite["contract_revision"], self.PROFILE)
        self.assertEqual(self.suite["fixture_set"], self.PROFILE)
        self.assertEqual(self.suite["dependency_profile"], "none-v1")

    def test_every_case_restores_the_same_registered_fixture_state(self) -> None:
        """一个 fixture_set 只对应一个登记 suite，且每 case 独立准备。"""
        requests = ROOT / "requests"
        declaring = [path.name for path in sorted(requests.glob("*.json"))
                     if path.name != "scopes.json"
                     and load_suite(path.read_bytes()).get("fixture_set") == self.PROFILE]
        self.assertEqual(declaring, ["stage2-policy.json"])
        self.assertIn(self.PROFILE, environment.SEED_PROFILES)
        self.assertEqual(environment.REGISTERED_SUITES[self.PROFILE], ("stage2-policy.json",))
        command = environment._seed_command(self.PROFILE)
        self.assertEqual(command[-2:], ("seed", self.PROFILE))
        for case in self.suite["cases"]:
            with self.subTest(case_id=case["case_id"]):
                self.assertEqual(case["isolation"], "fresh_fixture")
                self.assertIn(case["unit"], ("A", "B"))
                self.assertEqual(case["coverage_class"], "dual")
                suite, registered = environment._prepared_case(
                    requests / "stage2-policy.json", case["case_id"])
                self.assertEqual(suite, self.suite)
                self.assertEqual(registered, case)

    def test_fixture_is_an_empty_policy_state(self) -> None:
        """前态只有 fixture_set 与 created_at：策略与审计都从零行开始。"""
        self.assertEqual(set(self.fixture), {"fixture_set", "created_at"})
        self.assertEqual(self.policy_seed.checked(self.fixture), self.fixture)
        self.assertEqual(self.policy_seed.PROFILE, self.PROFILE)
        self.assertIn("review_policies", self.policy_seed.EMPTY_TABLES)
        self.assertIn("audit_events", self.policy_seed.EMPTY_TABLES)
        self.assertEqual(set(self.policy_seed.PURPOSES),
                         {"question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr"})

    def test_versioned_fixture_and_suite_bytes_are_pinned(self) -> None:
        """样本或请求文件被改写时必须同步更新本测试，避免静默改变共同基线。"""
        for name, digest in (("fixtures/stage2-policy.json",
                              '3b6209f0833590f4f87876450182b30f3ad2fcc9056f1e7c9e0eb98d0100022e'),
                             ("requests/stage2-policy.json",
                              '49bb68c64f1665ee3a307bfc17b295d1e7855b2dde1cc93ca85c1dd770572664')):
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), digest)
        self.assertEqual(expected_pairs(self.scope), {("python", case_id)
                                                      for case_id in self.scope["case_ids"]})


class Stage2AssetsContractTests(unittest.TestCase):
    """S2-08：stage2-assets-v1 前态、scope 注册与逐 case 同一前态。"""

    PROFILE = "stage2-assets-v1"

    def setUp(self) -> None:
        """加载 stage2-assets 的 scope、套件与夹具。"""
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.suite = load_suite((requests / "stage2-assets.json").read_bytes())
        self.scope = self.scopes[self.PROFILE]
        self.fixture = json.loads((ROOT / "fixtures" / "stage2-assets.json").read_bytes())

    def test_scope_registers_the_nine_full_capability_ids(self) -> None:
        """stage2-assets scope 登记 S2-08 除 papers-03 外的九个完整能力 id。

        papers-03 不在其中：它由阶段 1 的 `A-paper-pdf-001` 覆盖，按 S2-09「阶段 1 三 A 只计一次」
        不重复登记；而本 suite 绑的是 `stage2-assets-v1`，那份夹具没有标准 PDF。
        """
        self.assertEqual(self.scope["scope_id"], self.PROFILE)
        self.assertEqual(self.scope["suite"], "stage2-assets.json")
        self.assertEqual(self.scope["targets"], ["python"])
        self.assertIs(self.scope["claims_full_dual"], False)
        self.assertEqual(self.scope["case_ids"], [case["case_id"] for case in self.suite["cases"]])
        self.assertEqual(
            sorted(self.scope["required_capabilities"]),
            ["imports-15", "imports-19", "imports-20", "imports-21", "imports-22",
             "qfigures-01", "reviews-10", "reviews-11", "reviews-12"])
        self.assertEqual(self.suite["contract_revision"], self.PROFILE)
        self.assertEqual(self.suite["fixture_set"], self.PROFILE)
        self.assertEqual(self.suite["dependency_profile"], "none-v1")
        # 每个 case 的能力 id 必须落在 scope 声明的集合里，漏登记要在这里失败。
        declared = set(self.scope["required_capabilities"])
        self.assertEqual(
            {capability for case in self.suite["cases"] for capability in case["capability_ids"]},
            declared,
        )

    def test_every_case_restores_the_same_registered_fixture_state(self) -> None:
        """一个 fixture_set 只对应一个登记 suite，且每 case 独立准备。"""
        requests = ROOT / "requests"
        declaring = [path.name for path in sorted(requests.glob("*.json"))
                     if path.name != "scopes.json"
                     and load_suite(path.read_bytes()).get("fixture_set") == self.PROFILE]
        self.assertEqual(declaring, ["stage2-assets.json"])
        self.assertIn(self.PROFILE, environment.SEED_PROFILES)
        self.assertEqual(environment.REGISTERED_SUITES[self.PROFILE], ("stage2-assets.json",))
        command = environment._seed_command(self.PROFILE)
        self.assertEqual(command[-2:], ("seed", self.PROFILE))
        for case in self.suite["cases"]:
            with self.subTest(case_id=case["case_id"]):
                self.assertEqual(case["isolation"], "fresh_fixture")

    def test_suite_bytes_match_what_the_fixture_generator_produces(self) -> None:
        """套件断言的字节摘要必须由夹具生成器算出，而不是手抄。"""
        from tools.migration_parity.fixtures.build_png import build_png
        by_key = {item["storage_key"]: item for item in self.fixture["image_files"]}
        cases = {case["case_id"]: case for case in self.suite["cases"]}
        expectations = {
            "A-question-figure-001": "assets/figure-a.png",
            "A-question-figure-002": "assets/figure-b.png",
            "A-candidate-figure-001": "uploads/figure-e.png",
            "A-import-bundle-image-001": "uploads/asset-part.png",
            "A-import-bundle-figure-001": "uploads/figure-bundle.png",
            "A-candidate-source-part-001": "uploads/asset-part.png",
        }
        for case_id, key in expectations.items():
            with self.subTest(case_id=case_id):
                spec = by_key[key]["png"]
                raw = build_png(spec["width"], spec["height"], tuple(spec["rgb"]))
                expect = cases[case_id]["steps"][0]["expect"]
                self.assertEqual(expect["bytes_length"], len(raw))
                self.assertEqual(expect["bytes_sha256"], hashlib.sha256(raw).hexdigest())


class StageSummaryThresholdTests(unittest.TestCase):
    """S2-09.2：阶段汇总门槛 —— 各组 stage2 scope 的能力 ID 不重复、不缺失。

    这是**静态覆盖**门槛，不是事务证明：`reviews-02` 的全批回滚由 BatchReviewIT 的 DB 断言负责，
    静态测试不能代替。同理，本测试只保证「能力 ID 被登记且不重复」，不保证对应 case 真的跑过。
    """

    # stage1 的三条 HTTP 路径映射：阶段 1 沿用短 ID，映射在这里显式列出。
    STAGE1_PATHS = {
        "health": "/api/v1/health",
        "paper-list": "/api/v1/papers",
        "paper-detail": "/api/v1/papers/{paper_id}",
    }

    # 各组 stage2 scope 各自登记的能力 ID。刻意写成显式清单：增删能力而不更新这里必须失败。
    EXPECTED = {
        "stage2-query-v1": {"papers-05", "papers-06", "papers-07", "questions-01",
                            "questions-02", "questions-04", "questions-08"},
        "stage2-review-read-v1": {"questions-06", "questions-07", "reviews-01", "reviews-03"},
        "stage2-edit-v1": {"papers-04", "questions-03"},
        "stage2-review-write-v1": {"reviews-02", "reviews-04", "reviews-05", "reviews-07",
                                   "reviews-08"},
        "stage2-policy-v1": {"settings-23", "settings-24", "settings-25"},
        "stage2-models-v1": {"settings-14", "settings-21", "settings-22"},
        "stage2-models-bindings-v1": {"settings-01"},
        # S2-07 的 parity scope 尚未建立；能力先记在这里，等 stage2-delete-v1 落地后转正。
        "stage2-assets-v1": {"qfigures-01", "reviews-10", "reviews-11", "reviews-12",
                             "imports-15", "imports-19", "imports-20", "imports-21",
                             "imports-22"},
    }

    # 已知会跨 scope 出现的能力。当前各组里没有跨组项，留空；一旦出现必须显式登记，
    # 否则 test_no_capability_is_claimed_by_two_scopes 会失败。
    SHARED = set()

    def setUp(self) -> None:
        """加载 scope 注册表与 stage1 的套件。"""
        requests = ROOT / "requests"
        self.scopes = json.loads((requests / "scopes.json").read_bytes())
        self.stage1 = load_suite((requests / "stage1-read.json").read_bytes())

    def test_every_stage2_scope_declares_exactly_the_registered_capabilities(self) -> None:
        """每个 scope 声明的能力 ID 与清单逐项一致，且与它自己 case 的并集一致。"""
        for scope_id, expected in sorted(self.EXPECTED.items()):
            with self.subTest(scope_id=scope_id):
                scope = self.scopes[scope_id]
                self.assertEqual(set(scope["required_capabilities"]), expected)
                suite = load_suite((ROOT / "requests" / scope["suite"]).read_bytes())
                declared = {capability for case in suite["cases"]
                            for capability in case["capability_ids"]}
                self.assertEqual(declared, expected, "scope 与套件的能力集合不一致")
                self.assertEqual(scope["case_ids"], [case["case_id"] for case in suite["cases"]])

    def test_no_capability_is_claimed_by_two_scopes_unless_declared_shared(self) -> None:
        """能力 ID 不重复登记；例外必须在 SHARED 里显式声明。"""
        owner = {}
        for scope_id, capabilities in self.EXPECTED.items():
            for capability in capabilities:
                if capability in owner and capability not in self.SHARED:
                    self.fail(f"{capability} 同时被 {owner[capability]} 与 {scope_id} 登记")
                owner.setdefault(capability, scope_id)
        # 共享项确实跨了不止一个 scope，否则 SHARED 就是过期的。
        for capability in sorted(self.SHARED):
            claims = [scope for scope, caps in self.EXPECTED.items() if capability in caps]
            self.assertGreater(len(claims), 1, f"{capability} 已不再共享，请从 SHARED 移除")

    def test_stage1_capabilities_are_the_three_http_paths(self) -> None:
        """阶段 1 的三条 HTTP 路径映射显式列出且与 stage1-read-v1 一致。"""
        scope = self.scopes["stage1-read-v1"]
        self.assertEqual(set(scope["required_capabilities"]), set(self.STAGE1_PATHS))
        self.assertEqual(scope["case_ids"], [case["case_id"] for case in self.stage1["cases"]])
        for capability, path in sorted(self.STAGE1_PATHS.items()):
            with self.subTest(capability=capability):
                # 模板里的占位符在真实 case 里是具体值，因此按形状匹配而不是逐字比较。
                pattern = re.compile("^" + re.escape(path).replace(r"\{paper_id\}", "[0-9a-f-]+") + "$")
                paths = [case["steps"][0]["request"]["path"] for case in self.stage1["cases"]
                         if capability in case["capability_ids"]]
                self.assertTrue(any(pattern.match(item) for item in paths),
                                f"{capability} 的路径形状 {path} 未出现在 {paths}")

    def test_removing_a_capability_is_detected(self) -> None:
        """人为把某个能力从 scope 里拿掉，必须被前两个断言拦住。"""
        mutated = {scope: set(caps) for scope, caps in self.EXPECTED.items()}
        mutated["stage2-assets-v1"].discard("imports-22")
        mutated["stage2-review-write-v1"].discard("reviews-02")
        self.assertNotEqual(mutated["stage2-assets-v1"],
                            set(self.scopes["stage2-assets-v1"]["required_capabilities"]))
        self.assertNotEqual(mutated["stage2-review-write-v1"],
                            set(self.scopes["stage2-review-write-v1"]["required_capabilities"]))
