"""动态 LPT 测试分组、收集插件与完整性核对的纯单元测试（零数据库依赖，可 --noconftest 运行）。"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests import shard_plan
from tests.shard_plan import (
    assign_modules,
    build_collection_payload,
    build_shard_plan,
    main,
    parse_junit_files,
    pytest_collection_finish,
    summarize_events,
    verify_execution,
)

pytestmark = pytest.mark.unit


def _fake_jwt(header: dict[str, object], payload: dict[str, object], sig: str = "") -> str:
    def _enc(data: dict[str, object]) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return f"{_enc(header)}.{_enc(payload)}.{sig}"


def test_balanced_modules_keep_new_files():
    counts = {"a": 1, "b": 1, "c": 1, "d": 1}
    groups = assign_modules(counts, {"a": 9, "b": 5, "c": 5, "d": 4})
    assert groups == [["a"], ["b", "d"], ["c"]]
    assert sorted(p for group in groups for p in group) == sorted(counts)

    # 每组输出保持原始收集顺序（counts 键序）
    reversed_counts = {"d": 1, "c": 1, "b": 1, "a": 1}
    assert assign_modules(reversed_counts, {"a": 9, "b": 5, "c": 5, "d": 4}) == [["a"], ["d", "b"], ["c"]]

    # 新模块使用历史每例中位耗时 * 当次例数并标记为估算，且不会漏掉；已删除历史模块不会混入分组
    counts_with_new = {
        "tests/test_fast.py": 2,
        "tests/test_mid.py": 2,
        "tests/test_slow.py": 2,
        "tests/test_brand_new.py": 3,
    }
    history_seconds = {
        "tests/test_fast.py": 2.0,  # 1.0 s/item
        "tests/test_mid.py": 6.0,  # 3.0 s/item
        "tests/test_slow.py": 20.0,  # 10.0 s/item -> median = 3.0 s/item
        "tests/test_deleted_old.py": 99.0,
    }
    plan = build_shard_plan(counts_with_new, history_seconds, groups=3)
    assert plan.median_seconds_per_item == pytest.approx(3.0)
    assert plan.used_fallback_rate is False
    assert plan.estimated_modules == {"tests/test_brand_new.py": pytest.approx(9.0)}
    flat = [mod for group in plan.groups for mod in group]
    assert sorted(flat) == sorted(counts_with_new)
    assert "tests/test_deleted_old.py" not in flat

    # 无历史数据时回退为每例 1.0 秒估算
    cold_plan = build_shard_plan({"tests/test_a.py": 4, "tests/test_b.py": 2}, {}, groups=2)
    assert cold_plan.used_fallback_rate is True
    assert cold_plan.median_seconds_per_item == pytest.approx(1.0)
    assert cold_plan.estimated_modules == {
        "tests/test_a.py": pytest.approx(4.0),
        "tests/test_b.py": pytest.approx(2.0),
    }
    assert cold_plan.groups == [["tests/test_a.py"], ["tests/test_b.py"]]


def test_teardown_error_survives_duplicate_call():
    events = [
        ("tests/test_import_file_api.py::test_sub", "start", ""),
        ("tests/test_import_file_api.py::test_sub", "call", "passed"),
        ("tests/test_import_file_api.py::test_sub", "call", "passed"),
        ("tests/test_import_file_api.py::test_sub", "teardown", "failed"),
    ]
    summary = summarize_events(events)
    started_nodes = summary.started_nodes
    passed_nodes = summary.passed_nodes
    teardown_errors = summary.teardown_errors
    assert (started_nodes, passed_nodes, teardown_errors) == (1, 0, 1)
    assert summary.duplicate_call_events == 1
    assert summary.teardown_error_nodeids == ("tests/test_import_file_api.py::test_sub",)

    # 重复 call 全部通过且无 teardown 失败时只计 1 个通过节点
    subtest_pass = summarize_events(
        [
            ("tests/test_sub.py::TestSub::test_ok", "start", ""),
            ("tests/test_sub.py::TestSub::test_ok", "call", "passed"),
            ("tests/test_sub.py::TestSub::test_ok", "call", "passed"),
            ("tests/test_sub.py::TestSub::test_ok", "call", "passed"),
        ]
    )
    assert (subtest_pass.started_nodes, subtest_pass.passed_nodes, subtest_pass.teardown_errors) == (1, 1, 0)
    assert subtest_pass.duplicate_call_events == 2

    # 仅 start 无结束事件时计为 unfinished，不计为通过
    crashed = summarize_events([("tests/test_crash.py::test_hang", "start", "")])
    assert (crashed.started_nodes, crashed.passed_nodes, crashed.unfinished_nodes) == (1, 0, 1)


def test_junit_parser_ignores_inflated_header_and_tracks_teardown_errors(tmp_path: Path):
    xml_file = tmp_path / "s0.xml"
    xml_file.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites name="pytest tests">'
        '<testsuite name="pytest" tests="15" failures="1" errors="2" skipped="0" time="99.0">'
        '<testcase classname="tests.unit.test_native_settings" name="test_ok[a]" time="1.250" />'
        '<testcase classname="tests.test_alpha.TestSuite" name="test_td_only" time="0.500">'
        '<error message="failed on teardown with &quot;SlotError: BUSY&quot;">tb</error>'
        "</testcase>"
        '<testcase classname="tests.test_alpha.TestSuite" name="test_fail_and_td" time="0.400">'
        '<failure message="assert False">tb</failure>'
        "</testcase>"
        '<testcase classname="tests.test_alpha.TestSuite" name="test_fail_and_td" time="0.100">'
        '<error message="failed on teardown with &quot;RuntimeError: setup_database leaked&quot;">tb</error>'
        "</testcase>"
        '<testcase classname="tests.test_alpha.TestSuite" name="test_setup_only" time="0.200">'
        '<error message="failed on setup with &quot;RuntimeError: teardown_hook failed&quot;">tb</error>'
        "</testcase>"
        "</testsuite></testsuites>",
        encoding="utf-8",
    )

    summary = parse_junit_files(
        [xml_file],
        known_modules={"tests/unit/test_native_settings.py", "tests/test_alpha.py"},
    )
    assert summary.header_tests == 15
    assert summary.actual_testcases == 4
    assert summary.total_seconds == pytest.approx(2.45)
    assert summary.module_seconds["tests/unit/test_native_settings.py"] == pytest.approx(1.25)
    assert summary.module_seconds["tests/test_alpha.py"] == pytest.approx(1.2)
    assert summary.passed == 1
    assert summary.failed == 1
    assert summary.teardown_errors == 2
    assert summary.setup_errors == 1
    assert summary.executed_nodeids == (
        "tests/unit/test_native_settings.py::test_ok[a]",
        "tests/test_alpha.py::TestSuite::test_td_only",
        "tests/test_alpha.py::TestSuite::test_fail_and_td",
        "tests/test_alpha.py::TestSuite::test_setup_only",
    )
    verify_res = verify_execution(
        list(summary.executed_nodeids),
        summary.executed_nodeids,
        junit_summary=summary,
    )
    assert verify_res.ok is True
    assert verify_res.duplicates == {}
    assert verify_res.teardown_errors == 2


def test_collection_plugin_env_gate_and_error_refusal(tmp_path: Path, monkeypatch):
    out_file = tmp_path / "collection.json"
    fake_items = [
        SimpleNamespace(nodeid="tests/test_b.py::test_1"),
        SimpleNamespace(nodeid="tests/test_a.py::test_1"),
        SimpleNamespace(nodeid="tests/test_a.py::TestCls::test_2"),
    ]

    # 未设置 MA_COLLECTION_OUT 时不写任何文件
    monkeypatch.delenv(shard_plan.COLLECTION_ENV_VAR, raising=False)
    pytest_collection_finish(SimpleNamespace(testsfailed=0, items=fake_items))
    assert not out_file.exists()

    # 设置 MA_COLLECTION_OUT 但存在收集错误时拒绝写入并触发非零退出
    monkeypatch.setenv(shard_plan.COLLECTION_ENV_VAR, str(out_file))
    with pytest.raises(pytest.exit.Exception) as exc_info:
        pytest_collection_finish(SimpleNamespace(testsfailed=1, items=fake_items))
    assert exc_info.value.returncode == 2
    assert not out_file.exists()

    # 收集成功时写入按模块有序的 nodeid 列表与总数
    pytest_collection_finish(SimpleNamespace(testsfailed=0, items=fake_items))
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["total_modules"] == 2
    assert data["total_items"] == 3
    assert list(data["modules"].keys()) == ["tests/test_b.py", "tests/test_a.py"]
    assert data["counts"] == {"tests/test_b.py": 1, "tests/test_a.py": 2}
    assert data["modules"]["tests/test_a.py"] == [
        "tests/test_a.py::test_1",
        "tests/test_a.py::TestCls::test_2",
    ]


def test_collection_plugin_subprocess_end_to_end(tmp_path: Path):
    backend_root = Path(__file__).resolve().parents[1]
    suite_dir = tmp_path / "suite"
    suite_dir.mkdir()
    (suite_dir / "test_good.py").write_text(
        "def test_one(): assert True\ndef test_two(): assert True\n",
        encoding="utf-8",
    )

    ok_out = tmp_path / "ok_collection.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_root)
    env[shard_plan.COLLECTION_ENV_VAR] = str(ok_out)

    ok_run = subprocess.run(
        [sys.executable, "-m", "pytest", "--noconftest", "--collect-only", "-q", "-p", "tests.shard_plan", str(suite_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_run.returncode == 0, ok_run.stdout + ok_run.stderr
    payload = json.loads(ok_out.read_text(encoding="utf-8"))
    assert payload["total_modules"] == 1
    assert payload["total_items"] == 2

    # 注入收集错误后拒绝写入清单且返回非零
    (suite_dir / "test_broken.py").write_text("import nonexistent_module_for_shard_plan_test\n", encoding="utf-8")
    bad_out = tmp_path / "bad_collection.json"
    env[shard_plan.COLLECTION_ENV_VAR] = str(bad_out)
    bad_run = subprocess.run(
        [sys.executable, "-m", "pytest", "--noconftest", "--collect-only", "-q", "-p", "tests.shard_plan", str(suite_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_run.returncode != 0
    assert not bad_out.exists()


def test_cli_generates_disjoint_shards_and_summary(tmp_path: Path, capsys):
    collection_path = tmp_path / "collection.json"
    collection_payload = build_collection_payload(
        [
            "tests/test_d.py::test_1",
            "tests/test_c.py::test_1",
            "tests/test_b.py::test_1",
            "tests/test_a.py::test_1",
            "tests/test_new.py::test_1",
            "tests/test_new.py::test_2",
        ]
    )
    collection_path.write_text(json.dumps(collection_payload), encoding="utf-8")

    history_dir = tmp_path / "history"
    (history_dir / "s0").mkdir(parents=True)
    (history_dir / "s0" / "pytest-1.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites><testsuite name="pytest" tests="9" time="30.0">'
        '<testcase classname="tests.test_a" name="test_1" time="9.0" />'
        '<testcase classname="tests.test_b" name="test_1" time="5.0" />'
        '<testcase classname="tests.test_c" name="test_1" time="5.0" />'
        '<testcase classname="tests.test_d" name="test_1" time="4.0">'
        '<error message="failed on teardown with &quot;SlotError&quot;">tb</error>'
        "</testcase>"
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    (history_dir / "s0" / "events.jsonl").write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                ["tests/test_a.py::test_1", "start", ""],
                ["tests/test_a.py::test_1", "call", "passed"],
                ["tests/test_b.py::test_1", "start", ""],
                ["tests/test_b.py::test_1", "call", "passed"],
                ["tests/test_b.py::test_1", "call", "passed"],
                ["tests/test_c.py::test_1", "start", ""],
                ["tests/test_c.py::test_1", "call", "passed"],
                ["tests/test_d.py::test_1", "start", ""],
                ["tests/test_d.py::test_1", "call", "passed"],
                ["tests/test_d.py::test_1", "teardown", "failed"],
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    shards_dir = tmp_path / "shards"
    rc = main(
        [
            "--collection",
            str(collection_path),
            "--history",
            str(history_dir),
            "--groups",
            "3",
            "--out",
            str(shards_dir),
        ]
    )
    assert rc == 0
    _ = capsys.readouterr()

    shard_lists = [
        [line for line in (shards_dir / f"{i}.txt").read_text(encoding="utf-8").splitlines() if line]
        for i in range(3)
    ]
    all_mods = [m for grp in shard_lists for m in grp]
    assert len(all_mods) == len(set(all_mods))
    assert set(all_mods) == set(collection_payload["counts"])

    # 每组内模块严格保持 collection 收集顺序
    col_order = list(collection_payload["counts"].keys())
    for grp in shard_lists:
        assert [col_order.index(m) for m in grp] == sorted(col_order.index(m) for m in grp)

    summary = json.loads((shards_dir / "plan_summary.json").read_text(encoding="utf-8"))
    assert summary["disjoint"] is True
    assert summary["union_matches_collection"] is True
    assert summary["total_modules"] == 5
    assert summary["total_items"] == 6
    assert "tests/test_new.py" in summary["estimated_modules"]
    # 历史中位每例耗时 = median([4, 5, 5, 9]) = 5.0 -> test_new(2 items) 估算 10.0s
    assert summary["median_seconds_per_item"] == pytest.approx(5.0)
    assert summary["estimated_modules"]["tests/test_new.py"]["estimated_seconds"] == pytest.approx(10.0)
    assert summary["history"]["xml_header_tests"] == 9
    assert summary["history"]["xml_actual_testcases"] == 4
    assert summary["history"]["xml_outcomes"]["teardown_errors"] == 1
    assert summary["history"]["events"]["started_nodes"] == 4
    assert summary["history"]["events"]["passed_nodes"] == 3
    assert summary["history"]["events"]["teardown_errors"] == 1
    assert summary["history"]["events"]["duplicate_call_events"] == 1
    assert summary["history"]["events_match_xml_count"] is True


def test_cli_verify_completeness_catches_missing_extra_and_duplicates(tmp_path: Path, capsys):
    collection_path = tmp_path / "collection.json"
    collection_payload = build_collection_payload(
        [
            "tests/test_one.py::test_a",
            "tests/test_one.py::test_b",
            "tests/test_two.py::TestCls::test_c",
        ]
    )
    collection_path.write_text(json.dumps(collection_payload), encoding="utf-8")

    xml0 = tmp_path / "0.xml"
    xml0.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites><testsuite name="pytest" tests="2">'
        '<testcase classname="tests.test_one" name="test_a" time="0.1" />'
        '<testcase classname="tests.test_one" name="test_b" time="0.2">'
        '<error message="failed on teardown with &quot;SlotError&quot;">tb</error>'
        "</testcase>"
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    xml1 = tmp_path / "1.xml"
    xml1.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites><testsuite name="pytest" tests="1">'
        '<testcase classname="tests.test_two.TestCls" name="test_c" time="0.3" />'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )

    # 完整一致：返回 0，并单独报告 teardown_errors=1 且不将其计为 passed
    assert main(["--verify", "--collection", str(collection_path), "--junit", str(xml0), str(xml1)]) == 0
    ok_report = json.loads(capsys.readouterr().out)
    assert ok_report["ok"] is True
    assert ok_report["missing"] == {}
    assert ok_report["extra"] == {}
    assert ok_report["duplicates"] == {}
    assert ok_report["teardown_errors"] == 1
    assert ok_report["outcomes"]["passed"] == 2
    assert ok_report["teardown_error_nodeids"] == ["tests/test_one.py::test_b"]

    # 缺失用例（只传 xml0）：返回非零并指出缺失 nodeid
    assert main(["--verify", "--collection", str(collection_path), "--junit", str(xml0)]) == 1
    missing_report = json.loads(capsys.readouterr().out)
    assert missing_report["ok"] is False
    assert missing_report["missing"] == {"tests/test_two.py::TestCls::test_c": 1}

    # 重复执行（跨 XML 重复运行 test_a）+ 多余未收集用例：返回非零并精准汇报
    xml_dup = tmp_path / "dup.xml"
    xml_dup.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites><testsuite name="pytest" tests="3">'
        '<testcase classname="tests.test_one" name="test_a" time="0.1" />'
        '<testcase classname="tests.test_two.TestCls" name="test_c" time="0.3" />'
        '<testcase classname="tests.test_two.TestCls" name="test_uncollected" time="0.1" />'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    assert main(["--verify", "--collection", str(collection_path), "--junit", str(xml0), str(xml_dup)]) == 1
    dup_report = json.loads(capsys.readouterr().out)
    assert dup_report["ok"] is False
    assert dup_report["duplicates"] == {"tests/test_one.py::test_a": 2}
    assert dup_report["extra"] == {
        "tests/test_one.py::test_a": 1,
        "tests/test_two.py::TestCls::test_uncollected": 1,
    }


def test_verify_handles_only_verified_dynamic_param_ids():
    pdf_col = (
        "tests/test_import_file_api.py::test_invalid_pdf_creates_no_business_rows"
        "[paper.pdf-application/pdf-/Title(broken-xref)/ID[<AAAA1111><BBBB2222>]-INVALID_FILE]"
    )
    pdf_exe = (
        "tests/test_import_file_api.py::test_invalid_pdf_creates_no_business_rows"
        "[paper.pdf-application/pdf-/Title(broken-xref)/ID[<CCCC3333><DDDD4444>]-INVALID_FILE]"
    )
    jwt_col = (
        "tests/test_security.py::test_decode_rejects_none_and_algorithm_downgrade"
        f"[{_fake_jwt({'alg': 'HS384', 'typ': 'JWT'}, {'user_id': 'u1', 'role': 'admin', 'exp': 1000}, 'sigA')}]"
    )
    jwt_exe = (
        "tests/test_security.py::test_decode_rejects_none_and_algorithm_downgrade"
        f"[{_fake_jwt({'alg': 'HS384', 'typ': 'JWT'}, {'user_id': 'u1', 'role': 'admin', 'exp': 1060}, 'sigB')}]"
    )
    legacy_jwt_col = (
        "tests/test_security_shared_bank.py::test_decode_rejects_none_and_algorithm_downgrade"
        f"[{_fake_jwt({'alg': 'HS384', 'typ': 'JWT'}, {'user_id': 'u1', 'role': 'admin', 'exp': 1000}, 'sigA')}]"
    )
    legacy_jwt_exe = (
        "tests/test_security_shared_bank.py::test_decode_rejects_none_and_algorithm_downgrade"
        f"[{_fake_jwt({'alg': 'HS384', 'typ': 'JWT'}, {'user_id': 'u1', 'role': 'admin', 'exp': 1060}, 'sigB')}]"
    )

    ok_res = verify_execution([pdf_col, jwt_col, legacy_jwt_col], [pdf_exe, jwt_exe, legacy_jwt_exe])
    assert ok_res.ok is True
    assert ok_res.exact_matches == 0
    assert len(ok_res.dynamic_id_matches) == 3

    # 跨模块路径差异（合并前后路径混用）绝不误判为匹配
    cross_module = verify_execution([jwt_col], [legacy_jwt_exe])
    assert cross_module.ok is False
    assert cross_module.missing == {jwt_col: 1}
    assert cross_module.extra == {legacy_jwt_exe: 1}

    # 算法字段变化（如 HS384 -> none）绝不误判为匹配
    jwt_wrong_alg = (
        "tests/test_security.py::test_decode_rejects_none_and_algorithm_downgrade"
        f"[{_fake_jwt({'alg': 'none', 'typ': 'JWT'}, {'user_id': 'u1', 'role': 'admin', 'exp': 1060}, '')}]"
    )
    bad_alg = verify_execution([jwt_col], [jwt_wrong_alg])
    assert bad_alg.ok is False
    assert bad_alg.missing == {jwt_col: 1}
    assert bad_alg.extra == {jwt_wrong_alg: 1}

    # 未核实测试函数的参数变化必须严格报差异
    unverified_col = "tests/test_other.py::test_something[/ID[<AAAA1111><BBBB2222>]]"
    unverified_exe = "tests/test_other.py::test_something[/ID[<CCCC3333><DDDD4444>]]"
    unverified = verify_execution([unverified_col], [unverified_exe])
    assert unverified.ok is False
    assert unverified.missing == {unverified_col: 1}
    assert unverified.extra == {unverified_exe: 1}

    # 混合精确命中 + 动态 ID 重复执行必须同时出现在 extra 与 duplicates
    mixed_dup = verify_execution([pdf_col], [pdf_col, pdf_exe])
    assert mixed_dup.ok is False
    assert mixed_dup.extra == {pdf_exe: 1}
    assert mixed_dup.duplicates == {pdf_exe: 2}

    # 两次均发生动态 ID 漂移的重复执行同样计入 duplicates
    pdf_exe2 = (
        "tests/test_import_file_api.py::test_invalid_pdf_creates_no_business_rows"
        "[paper.pdf-application/pdf-/Title(broken-xref)/ID[<EEEE5555><FFFF6666>]-INVALID_FILE]"
    )
    drifted_dup = verify_execution([pdf_col], [pdf_exe, pdf_exe2])
    assert drifted_dup.ok is False
    assert drifted_dup.extra == {pdf_exe2: 1}
    assert drifted_dup.duplicates == {pdf_exe2: 2}


def test_cli_weights_option_and_tracked_shard_weights_file(tmp_path: Path, capsys):
    weights_file = Path(__file__).resolve().parent / "shard_weights.json"
    assert weights_file.is_file(), "缺少供云端 L3 均衡三路并行的基准权重文件 tests/shard_weights.json"
    tracked_weights = json.loads(weights_file.read_text(encoding="utf-8"))
    assert len(tracked_weights) >= 250
    assert all(
        isinstance(k, str) and k.startswith("tests/") and isinstance(v, (int, float)) and v >= 0
        for k, v in tracked_weights.items()
    )

    collection_path = tmp_path / "collection.json"
    collection_payload = build_collection_payload(
        [
            "tests/test_heavy.py::test_1",
            "tests/test_mid_a.py::test_1",
            "tests/test_mid_b.py::test_1",
            "tests/test_light.py::test_1",
            "tests/test_untracked_new.py::test_1",
            "tests/test_untracked_new.py::test_2",
        ]
    )
    collection_path.write_text(json.dumps(collection_payload), encoding="utf-8")

    custom_weights = tmp_path / "weights.json"
    custom_weights.write_text(
        json.dumps(
            {
                "tests/test_heavy.py": 18.0,
                "tests/test_mid_a.py": 10.0,
                "tests/test_mid_b.py": 10.0,
                "tests/test_light.py": 6.0,
            }
        ),
        encoding="utf-8",
    )

    shards_dir = tmp_path / "shards"
    assert (
        main(
            [
                "--collection",
                str(collection_path),
                "--weights",
                str(custom_weights),
                "--groups",
                "3",
                "--out",
                str(shards_dir),
            ]
        )
        == 0
    )
    _ = capsys.readouterr()
    summary = json.loads((shards_dir / "plan_summary.json").read_text(encoding="utf-8"))
    assert summary["disjoint"] is True
    assert summary["union_matches_collection"] is True
    assert summary["used_fallback_rate"] is False
    assert summary["history"]["weights_module_count"] == 4
    assert summary["estimated_modules"]["tests/test_untracked_new.py"]["estimated_seconds"] == pytest.approx(20.0)
