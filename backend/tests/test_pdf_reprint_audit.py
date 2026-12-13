"""单卷只读审计；不连接任何数据库或模型。"""
from copy import deepcopy
from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url

from app import database
from app.models import CandidateStatus
from app.services.imports.ai_review_config import PDF_CONTENT_POLICY
from app.services.questions.review_consistency import pdf_issue_text as structural_problem
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE
from app.services.questions.source_review import content_hash_of

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "audit_pdf_reprints.py"
_SPEC = importlib.util.spec_from_file_location("audit_pdf_reprints", _PATH)
audit = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(audit)


def _job():
    return SimpleNamespace(stage_inputs={"pipeline_version": "mineru-region-v1"})


def _candidate():
    figures = [{"artifact_id": f"a{i}", "role": "stem", "path": f"/private/{i}"} for i in range(3)]
    refs = [{"artifact_id": f"a{i}", "figure_id": f"f{i}", "source_part_id": f"p{i}"} for i in range(3)]
    return SimpleNamespace(
        id=uuid4(), import_job_id=uuid4(), question_no="8", source_order=8, status=CandidateStatus.approved,
        stem_text="私有原文，如图", answer_text="A", solution_text="私有解析，如图",
        options_json=[{"label": "A", "text": "1"}, {"label": "B", "text": "2"}],
        question_type="choice", figures=figures, split_evidence={
            "pipeline_version": "mineru-region-v1", "figure_refs": refs, "bundle_hash": "f" * 64,
        },
    )


def test_no_exclusion_inferred_from_multiple_images_or_legacy_repair():
    c = _candidate()
    c.split_evidence["ai_review"] = {
        "status": "passed", "post_repair_verification": {"triggered": True, "verified": True},
    }
    original = deepcopy(c)
    report = audit.summarize(_job(), [c])
    assert not any(report["frozen_gates"].values())
    row, = report["questions"]
    assert row["post_repair_review"] == "通过" and row["ai_pass_replayed"] is False
    assert row["original_figures"] == row["effective_figures"] == 3
    assert row["excluded_ai"] == row["excluded_manual"] == 0
    assert row["review_reasons"] == row["new_issues"] == []
    assert c == original


def test_hints_are_not_exclusions_and_invalid_links_are_not_counted():
    c = _candidate()
    c.split_evidence["reprint_review"] = [
        {"kind": "figure", "status": "duplicate", "figure_id": "f1", "kept_figure_id": "f0"},
    ]
    row = audit.summarize(_job(), [c])["questions"][0]
    assert row["effective_figures"] == 3
    assert structural_problem("reprint_unresolved") in row["review_reasons"]
    for f, origin in zip(c.figures[1:], ["ai", "manual"], strict=True):
        f.update(duplicate_of="a0", duplicate_reason="私有核对记录", duplicate_origin=origin)
    row = audit.summarize(_job(), [c])["questions"][0]
    assert row["effective_figures"] == 1 and row["excluded_ai"] == row["excluded_manual"] == 1
    assert not row["review_reasons"]
    c.figures[1]["duplicate_of"] = "other-question"
    row = audit.summarize(_job(), [c])["questions"][0]
    assert row["effective_figures"] is None and structural_problem("figure_duplicate_invalid") in row["review_reasons"]


def test_new_checks_observe_current_candidate_and_do_not_contradict_historical_status():
    c = _candidate()
    c.stem_text = "figure:missing"
    c.answer_text = "D"
    c.options_json[1]["text"] = ""
    report = audit.summarize(_job(), [c])
    row, = report["questions"]
    assert row["status"] == "已批准" and not report["frozen_gates"]["content_consistency"]
    assert set(row["new_issues"]) == {
        structural_problem(code) for code in ("figure_reference_invalid", "option_figure_invalid", "answer_option_invalid")
    }


def test_auxiliary_image_requires_explicit_current_evidence():
    c = _candidate()
    c.split_evidence["ai_review"] = {
        "status": "needs_review", "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "job_id": str(c.import_job_id), "candidate_id": str(c.id),
        "bundle_hash": c.split_evidence["bundle_hash"], "content_hash": content_hash_of(c),
        "_validated_response": {"solution_figure_required": True},
    }
    row = audit.summarize(_job(), [c])["questions"][0]
    assert row["new_issues"] == [structural_problem("solution_figure_required")]
    c.split_evidence["ai_review"]["candidate_id"] = str(uuid4())
    assert not audit.summarize(_job(), [c])["questions"][0]["new_issues"]
    c.split_evidence["ai_review"]["candidate_id"] = str(c.id)
    c.solution_text = "已修改，如图"
    assert not audit.summarize(_job(), [c])["questions"][0]["new_issues"]


def test_manual_reasons_use_known_codes_not_model_text():
    c = _candidate()
    c.status = CandidateStatus.review_required
    c.split_evidence.update(problems=[{"code": "missing_figure"}, "私有编号"], ai_review={
        "status": "needs_review", "issues": [{"code": "source_incomplete", "message": "私有原文"}],
    })
    row = audit.summarize(_job(), [c])["questions"][0]
    assert "原始材料不完整" in row["review_reasons"]
    assert structural_problem("missing_figure") in row["review_reasons"]
    assert "私有" not in str(row)


def test_frozen_gates_are_independent_and_projection_never_echoes_raw_data(monkeypatch):
    job = _job()
    job.stage_inputs.update(
        layout_config={"label_contract_version": LABEL_CONTRACT_SOURCE_COMPLETE},
        ai_review={"content_consistency_policy": PDF_CONTENT_POLICY, "response_schema": TRANSCRIPTION_V7_SCHEMA},
    )
    monkeypatch.setattr(audit, "ai_review_enabled", lambda inputs: True)
    c = _candidate()
    c.question_no = "私有原文"
    c.status = CandidateStatus.review_required
    c.split_evidence.update(requires_human_review=True, ai_review={"status": "私有异常"})
    report = audit.summarize(job, [c])
    assert report["frozen_gates"] == {
        "reprint_layout": True, "automatic_exclusions": False, "content_consistency": True,
    }
    assert report["questions"][0]["review_reasons"]
    for output in (audit.format_report(report), json.dumps(report, ensure_ascii=False)):
        assert "私有" not in output and "/private" not in output
    job.stage_inputs["ai_review"]["secondary_review"] = {"binding_id": str(uuid4())}
    assert audit.summarize(job, [c])["frozen_gates"]["automatic_exclusions"]


@pytest.mark.parametrize("args", [[], ["all"], [str(uuid4()), str(uuid4())]])
def test_command_requires_exactly_one_uuid_before_any_query(monkeypatch, args):
    monkeypatch.setattr(audit, "collect", lambda *_: pytest.fail("不应发起查询"))
    with pytest.raises(SystemExit, match="2"):
        audit.main(args)


def _engine(monkeypatch, host="localhost", readonly="on"):
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    conn = MagicMock()
    conn.exec_driver_sql.return_value.scalar_one.return_value = readonly
    engine = MagicMock(url=make_url(f"postgresql://{host}/example"))
    engine.connect.return_value = nullcontext(conn)
    monkeypatch.setattr(database, "sync_engine", engine)
    return engine, conn


def test_refuses_remote_or_writable_connections(monkeypatch):
    engine, _ = _engine(monkeypatch, host="example.invalid")
    with pytest.raises(audit.AuditError):
        audit.collect(uuid4())
    engine.connect.assert_not_called()
    engine, _ = _engine(monkeypatch)
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    with pytest.raises(audit.AuditError):
        audit.collect(uuid4())
    engine.connect.assert_not_called()
    _engine(monkeypatch, readonly="off")
    monkeypatch.setattr(audit, "Session", lambda *a, **kw: pytest.fail("不应读取可写事务"))
    with pytest.raises(audit.AuditError):
        audit.collect(uuid4())


def test_cli_scopes_both_queries_to_one_job_and_active_rows(monkeypatch, capsys):
    _, conn = _engine(monkeypatch)
    session = MagicMock()
    session.scalar.return_value = _job()
    session.scalars.return_value = [_candidate()]
    factory = MagicMock(return_value=nullcontext(session))
    monkeypatch.setattr(audit, "Session", factory)
    job_id = uuid4()
    assert audit.main([str(job_id), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert len(report["questions"]) == 1 and str(job_id) not in str(report)
    assert [call.args[0] for call in conn.exec_driver_sql.call_args_list] == [
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", "SHOW transaction_read_only",
    ]
    factory.assert_called_once_with(conn, autoflush=False, join_transaction_mode="rollback_only")
    for query in (session.scalar, session.scalars):
        assert job_id in query.call_args.args[0].compile().params.values()
    where = str(session.scalars.call_args.args[0].whereclause)
    assert "import_job_id" in where and "status !=" in where and "source_order" in where
    session.commit.assert_not_called()
    session.flush.assert_not_called()
