"""原图完整性、人工排除/还原、重解析及正式发布的共同约束。"""
from copy import deepcopy
import hashlib
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app import database
from app.config import settings
from app.models import CandidateStatus, ImportJob, ImportJobStatus, Question, QuestionCandidate, QuestionFigureReference
from app.services.imports.question_source_bundle import load_confirmed_bundle
from app.services.imports.stages.extract import _insert_mineru_candidate
from app.services.questions.figure_duplicates import (
    effective_figures, inherit_reparse_relations, manual_relations, match_confirmed_sources,
    source_figures, validate_candidate_relations, validate_duplicate_relations,
)
from app.services.questions.publishing import publish_candidate
from app.services.questions.source_review import (
    approval_blockers, comparable_content_hash, content_hash_of, finalize_reviewed_import,
    human_approval_payload, plan_candidate_release,
)
from tests import test_source_material_figure_scope as material
from tests.conftest import TestSessionLocal
from tests.mineru_region_fixtures import ADMIN, seed_region_job
from tests.test_ai_review_engine import _make_job_newer_than
from tests.test_figure_role_only_edit import candidate
from tests.test_mineru_reuse_integration import sessions as _sessions
from tests.test_visual_reparse import http_request

sessions = _sessions


def _row():
    row = candidate()
    row.source_order = 1
    row.solution_text = "如图，连接两点。"
    row.figures = [
        {"artifact_id": str(uuid4()), "path": f"/image/{index}", "role": role}
        for index, role in enumerate(("stem", "solution", "solution"))
    ]
    row.figures[1].update(duplicate_of=row.figures[0]["artifact_id"], duplicate_reason="同图重印，无新增标注",
                          duplicate_origin="ai")
    row.split_evidence.update(
        question_key="q0001", input_fingerprint="old",
        figure_refs=[{"artifact_id": fig["artifact_id"], "figure_id": f"f{i}", "source_part_id": f"p{i}"}
                     for i, fig in enumerate(row.figures)],
    )
    row.split_evidence["content_hash"] = content_hash_of(row)
    return row


@pytest.mark.parametrize("damage", ["self", "cycle", "chain", "missing", "unassigned", "forged", "empty",
                                    "repeated", "ambiguous", "foreign", "dangling", "option", "empty_option"])
def test_invalid_decisions_are_never_approvable(damage):
    row = _row()
    kept, excluded, other = row.figures
    refs = row.split_evidence["figure_refs"]
    if damage == "self":
        excluded.update(duplicate_of=excluded["artifact_id"])
    elif damage in ("cycle", "chain"):
        kept.update(duplicate_of=(excluded if damage == "cycle" else other)["artifact_id"],
                    duplicate_reason="错误", duplicate_origin="manual")
    elif damage == "missing":
        excluded.update(duplicate_of=str(uuid4()))
    elif damage == "unassigned":
        kept["role"] = None
    elif damage == "forged":
        excluded.update(duplicate_origin="other")
    elif damage == "empty":
        excluded.update(duplicate_reason=" ")
    elif damage == "repeated":
        row.figures.append(deepcopy(kept))
    elif damage == "ambiguous":
        refs[0]["figure_id"] = refs[1]["figure_id"]
    elif damage == "foreign":
        refs.pop(0)
    elif damage == "dangling":
        row.solution_text = "请见[[figure:f1]]"
    elif damage == "option":
        excluded.update(role="stem", option_label="A")
        kept.update(option_label="B")
    else:
        row.options_json = {"options": [{"label": "A", "text": ""}]}
    with pytest.raises(ValueError):
        validate_candidate_relations(row)
    assert "figure_duplicate_invalid" in approval_blockers(row)


@pytest.mark.parametrize("source_role,target_role,label", [
    ("stem", "solution", None), ("stem", "stem", "A"), ("solution", "stem", "A"), (None, "stem", None),
])
def test_manual_and_reparse_cannot_move_kept_asset_out_of_student_scope(source_role, target_role, label):
    row = _row()
    changed = source_figures(row.figures)
    changed[0].update(role=target_role, option_label=label)
    changed[1].update(role=source_role)
    with pytest.raises(ValueError):
        validate_candidate_relations(row, {"figures": manual_relations(row.figures, changed, changed)})
    child = deepcopy(row)
    child.figures = changed
    with pytest.raises(ValueError):
        inherit_reparse_relations(row, child)


def test_same_image_option_only_and_strong_source_membership():
    row = _row()
    refs = row.split_evidence["figure_refs"]
    row.figures[0].update(option_label="A")
    row.figures[1].update(role="stem", option_label="A")
    row.options_json = {"options": [{"label": "A", "text": ""}]}
    validate_candidate_relations(row)
    match_confirmed_sources(row.figures, row.split_evidence, {"figure_assets": refs[::-1]})
    for altered in (refs[1:], [{**refs[0], "source_part_id": "other"}, *refs[1:]]):
        with pytest.raises(ValueError):
            match_confirmed_sources(row.figures, row.split_evidence, {"figure_assets": altered})
    validate_duplicate_relations(row.figures, text_fields=["如图 /image/10"], figure_refs=refs)
    for value in (row.figures[1]["path"], row.figures[1]["artifact_id"], "![图](/figures/f1)",
                  {"figure_id": "f1"}, "见figure:f1"):
        with pytest.raises(ValueError):
            validate_duplicate_relations(row.figures, text_fields=[{"nested": [value]}], figure_refs=refs)


def test_original_assets_and_effective_projection_hash_differ():
    row = _row()
    validate_candidate_relations(row)
    projected = deepcopy(row)
    projected.figures = effective_figures(row.figures)
    assert projected.figures == [row.figures[0], row.figures[2]]
    assert content_hash_of(projected) != content_hash_of(row)
    assert comparable_content_hash(projected) == comparable_content_hash(row)
    original_rows = source_figures(row.figures)
    assert len(original_rows) == 3
    assert manual_relations(row.figures, original_rows, original_rows) == row.figures
    with pytest.raises(ValueError):
        manual_relations(row.figures, original_rows[:1], original_rows[:1])
    with pytest.raises(ValueError):
        manual_relations(row.figures, original_rows, [{**original_rows[0], "path": "/fake"}, *original_rows[1:]])
    assert manual_relations(row.figures, [original_rows[0], {**original_rows[1], "duplicate_of": None},
                                         original_rows[2]], original_rows) == original_rows


@pytest.mark.parametrize("protected", ["human_edit", "duplicate_review"])
def test_reimport_keeps_protected_content_or_flags_source_change(protected):
    row = _row()
    if protected == "human_edit":
        row.figures = source_figures(row.figures)
        row.split_evidence["human_content_edited"] = True
    result = dict(question_key="q0001", bundle_hash="a" * 64, input_fingerprint="changed")
    assert plan_candidate_release([row], [result]) == [{"op": "keep", "candidate": row, "result": result}]
    result["bundle_hash"] = "b" * 64
    result["input_fingerprint"] = "old"
    actions = plan_candidate_release([row], [result])
    assert [a["op"] for a in actions] == ["supersede", "insert"]
    assert actions[1]["previous_review"] is row


def test_same_material_reparse_propagates_by_id_only_and_fails_closed_if_changed():
    previous = _row()
    child = deepcopy(previous)
    child.figures = source_figures(previous.figures)[::-1]
    child.split_evidence["figure_refs"].reverse()
    inherit_reparse_relations(previous, child)
    assert child.figures == previous.figures[::-1]
    assert child.split_evidence["content_hash"] == content_hash_of(child)
    assert child.split_evidence["requires_human_review"] is True
    child.split_evidence["bundle_hash"] = "b" * 64
    with pytest.raises(ValueError):
        inherit_reparse_relations(previous, child)


def _seed(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    # 图片接口为防并发变更会另开只读会话，同样必须指向隔离库。
    monkeypatch.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    seeded = seed_region_job(db, settings.STORAGE_ROOT)
    _make_job_newer_than(db, seeded["job_id"], seeded["old_job_id"])
    job = db.get(ImportJob, seeded["job_id"])
    job.stage_inputs = {**job.stage_inputs, **material._stage_inputs()}
    job.stage_outputs = {"regions": {"revision": 3}}
    job.status = ImportJobStatus.awaiting_region_review
    material._bootstrap_sources(db, job, material._page_pdf())
    info = material._add_question(db, job, "q0001", [material._solid_png(11)])
    images = [material._add_figure(db, job, info, figure_id=f"f{i:016d}", level=70+i) for i in range(1, 4)]
    material._confirm(db, job, [material._draft(db, job, info, figures=images)])
    b = load_confirmed_bundle(db, job, "q0001")
    job.status = ImportJobStatus.succeeded
    job.stage_states = {"extracting_questions": {"status": "succeeded"}, "routing": {"status": "succeeded"}}
    row = _insert_mineru_candidate(db, job, {
        "question_key": "q0001", "question_no": "1", "source_order": 1, "stem_markdown": "简答题",
        "options": [], "answer": "1", "solution": "如图。", "formulas": [], "problems": [],
        "part_refs": b["parts"], "source_refs": {}, "bundle_hash": b["bundle_hash"], "region_revision": 3,
        "materials": {"crop_pdf_sha256": b["crop_pdf_sha256"], "image_sha256": [p["image_sha256"] for p in b["parts"]]},
        "figure_refs": [{**asset, "role": "solution" if i else "stem"}
                        for i, asset in enumerate(b["figure_assets"])],
    })
    db.commit()
    db.refresh(row)
    return job, row


def test_http_mark_restore_verify_and_publish_only_effective_images(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        path = f"/api/v1/question-candidates/{row.id}"
        raw = deepcopy(row.figures)
        assert len(raw) == 3
        marked = deepcopy(raw)
        marked[1].update(duplicate_of=raw[0]["artifact_id"], duplicate_reason="同图无辅助线差异")

        def tokens():
            return {"version": row.version, "bundle_hash": row.split_evidence["bundle_hash"],
                    "content_hash": row.split_evidence["content_hash"]}

        def patch(figures, **overrides):
            return http_request("PATCH", path, {**tokens(), "figures": figures, **overrides})

        for bad in (patch(marked, content_hash="f" * 64), patch(marked[:2]), patch(marked, version=row.version + 1),
                    patch(marked, bundle_hash="e" * 64),
                    patch([{**marked[0], "duplicate_origin": "ai"}, *marked[1:]])):
            assert 400 <= bad.status_code < 500, bad.text
        original_hash = content_hash_of(row)
        response = patch(marked)
        assert response.status_code == 200, response.text
        db.refresh(row)
        assert row.figures[1]["duplicate_origin"] == "manual"
        assert row.split_evidence["content_hash"] == content_hash_of(row) != original_hash
        assert row.split_evidence["human_content_edited"]
        # 已排除重复图不等于审核已通过，未决候选仍计入整卷待审数。
        assert finalize_reviewed_import(db, job.id) == {"status": "awaiting", "pending": 1}
        db.rollback()  # 释放本次终审的任务和试卷锁，再发下一次独立 HTTP 请求。
        context = http_request("GET", path + "/review-context")
        assert context.status_code == 200 and "duplicate_of" in context.text, context.text
        # 原始证据仍可经候选审核的受控图片接口访问，不删除或覆盖原始字节。
        image = http_request("GET", raw[1]["path"])
        assert image.status_code == 200, image.text
        assert hashlib.sha256(image.content).hexdigest() == row.split_evidence["figure_refs"][1]["sha256"]
        assert 400 <= http_request("PATCH", path, {**tokens(), "solution_text": raw[1]["path"]}).status_code < 500
        restored = deepcopy(raw)
        restored[1]["duplicate_of"] = None
        response = patch(restored)
        assert response.status_code == 200, response.text
        db.refresh(row)
        assert row.figures == raw and content_hash_of(row) == original_hash
        assert patch(marked).status_code == 200
        db.refresh(row)
        approval = human_approval_payload(row, actor_user_id=ADMIN.user_id, decision="approve",
                                         bundle_hash=tokens()["bundle_hash"], content_hash=tokens()["content_hash"])
        result = publish_candidate(db, candidate=row, job_id=job.id, paper_id=job.paper_id, kind="active",
                          embedding_version=None, copy_embedding=False, human_approval=approval)
        db.flush()
        published = db.get(Question, result.question_id)
        assert published.figures == [raw[0], raw[2]]
        assert comparable_content_hash(row) == comparable_content_hash(published)
        refs = list(db.scalars(select(QuestionFigureReference).where(QuestionFigureReference.question_id == published.id)))
        assert len(refs) == 2
        assert len(row.figures) == len(row.split_evidence["figure_refs"]) == 3
        assert len(load_confirmed_bundle(db, job, "q0001")["figure_assets"]) == 3


def test_reparse_through_review_queue_keeps_marked_image_excluded(sessions, tmp_path, monkeypatch):
    from app.api import reviews
    from app.services.questions import regeneration
    from tests.test_visual_reparse import queue, seed_vision, valid_raw

    monkeypatch.setattr(reviews, "dispatch_regeneration", lambda *a: None)
    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        seed_vision(db, job)
        marked = deepcopy(row.figures)
        marked[1].update(duplicate_of=marked[0]["artifact_id"], duplicate_reason="原样重印")
        response = http_request("PATCH", f"/api/v1/question-candidates/{row.id}", {
            "version": row.version, "bundle_hash": row.split_evidence["bundle_hash"],
            "content_hash": row.split_evidence["content_hash"], "figures": marked,
        })
        assert response.status_code == 200, response.text
        db.refresh(row)
        _, operation = queue(row)
        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=lambda bundle, *_: valid_raw(bundle))
        assert outcome["status"] == "completed", outcome
        child = db.get(QuestionCandidate, UUID(outcome["candidate_id"]))
        assert len(child.figures) == 3 and len(effective_figures(child.figures)) == 2
        assert child.split_evidence["content_hash"] == content_hash_of(child)
        assert child.split_evidence["duplicate_decisions_from"] == str(row.id)
        assert child.status is CandidateStatus.review_required
        assert child.figures[1]["duplicate_origin"] == "manual"
        assert child.figures[1]["duplicate_of"] == marked[0]["artifact_id"]


def test_stale_evidence_rejects_exclusion_before_write(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        _, row = _seed(db, tmp_path, monkeypatch)
        before = deepcopy(row.figures)
        evidence = deepcopy(row.split_evidence)
        evidence["figure_refs"][1]["source_part_id"] = "other_part"
        row.split_evidence = evidence
        db.commit()
        marked = deepcopy(before)
        marked[1].update(duplicate_of=before[0]["artifact_id"], duplicate_reason="错误来源的重印")
        response = http_request("PATCH", f"/api/v1/question-candidates/{row.id}", {
            "version": row.version, "bundle_hash": evidence["bundle_hash"],
            "content_hash": evidence["content_hash"], "figures": marked,
        })
        assert 400 <= response.status_code < 500, response.text
        db.refresh(row)
        assert row.figures == before
        assert not row.split_evidence.get("human_content_edited")


def test_remove_excess_watermark_figure_clears_blockers_publishes_empty_and_can_restore(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        # 构造只有 1 张未分类多余水印图的场景。
        single_fig = {
            "artifact_id": row.figures[0]["artifact_id"],
            "path": row.figures[0]["path"],
            "role": None,
        }
        evidence = deepcopy(row.split_evidence)
        evidence["figure_refs"] = [dict(evidence["figure_refs"][0])]
        evidence["problems"] = ["figure_asset_uncertain"]
        row.figures = [single_fig]
        row.split_evidence = evidence
        db.commit()
        row.split_evidence = {**row.split_evidence, "content_hash": content_hash_of(row)}
        db.commit()

        path = f"/api/v1/question-candidates/{row.id}"
        remove_res = http_request("PATCH", path, {
            "version": row.version,
            "bundle_hash": row.split_evidence["bundle_hash"],
            "content_hash": row.split_evidence["content_hash"],
            "figures": [{**single_fig, "excluded": True, "excluded_reason": "水印废图"}],
        })
        assert remove_res.status_code == 200, remove_res.text
        db.refresh(row)
        assert row.figures[0]["excluded"] is True
        assert row.figures[0]["excluded_origin"] == "manual"
        assert row.figures[0]["excluded_reason"] == "水印废图"
        assert effective_figures(row.figures) is None
        assert approval_blockers(row) == []

        # 可显式恢复为未移除状态。
        restore_res = http_request("PATCH", path, {
            "version": row.version,
            "bundle_hash": row.split_evidence["bundle_hash"],
            "content_hash": row.split_evidence["content_hash"],
            "figures": [{**single_fig, "excluded": False}],
        })
        assert restore_res.status_code == 200, restore_res.text
        db.refresh(row)
        assert "excluded" not in row.figures[0]
        assert effective_figures(row.figures) == [row.figures[0]]

        # 再次移除后批准并正式发布，正式题不带多余配图但候选保留原图资产。
        remove_again = http_request("PATCH", path, {
            "version": row.version,
            "bundle_hash": row.split_evidence["bundle_hash"],
            "content_hash": row.split_evidence["content_hash"],
            "figures": [{**single_fig, "excluded": True}],
        })
        assert remove_again.status_code == 200, remove_again.text
        db.refresh(row)
        approve = http_request("POST", path + "/approve", {
            "version": row.version,
            "bundle_hash": row.split_evidence["bundle_hash"],
            "content_hash": row.split_evidence["content_hash"],
        })
        assert approve.status_code == 200, approve.text
        db.refresh(row)
        assert row.status is CandidateStatus.approved
        published_id = UUID(approve.json()["id"]) if isinstance(approve.json().get("id"), str) else db.scalar(
            select(QuestionFigureReference)
        )
        q = db.get(Question, published_id)
        assert q is not None and q.figures is None
        refs = list(db.scalars(select(QuestionFigureReference).where(QuestionFigureReference.question_id == q.id)))
        assert refs == []
        assert http_request("GET", single_fig["path"]).status_code == 200


def test_remove_excess_figure_rejects_forged_origin_and_protected_figures(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        _, row = _seed(db, tmp_path, monkeypatch)
        path = f"/api/v1/question-candidates/{row.id}"
        raw = deepcopy(row.figures)

        def patch_body(figures):
            return {
                "version": row.version,
                "bundle_hash": row.split_evidence["bundle_hash"],
                "content_hash": row.split_evidence["content_hash"],
                "figures": figures,
            }

        # 禁止客户端伪造服务端归因字段。
        forged = http_request("PATCH", path, patch_body([
            {**raw[0], "excluded": True, "excluded_origin": "manual"}, *raw[1:],
        ]))
        assert 400 <= forged.status_code < 500, forged.text

        # 未标记移除不能单独提交理由；标记重复图时不能同时移除。
        reason_only = http_request("PATCH", path, patch_body([
            {**raw[0], "excluded": False, "excluded_reason": "误传"}, *raw[1:],
        ]))
        assert 400 <= reason_only.status_code < 500, reason_only.text

        both = http_request("PATCH", path, patch_body([
            raw[0], {**raw[1], "duplicate_of": raw[0]["artifact_id"], "duplicate_reason": "重印", "excluded": True}, raw[2],
        ]))
        assert 400 <= both.status_code < 500, both.text

        # 移除正文中直接引用的图、或已被重印关系作为保留目标的图须拒绝。
        referenced = http_request("PATCH", path, {
            **patch_body([{**raw[0], "excluded": True}, *raw[1:]]),
            "stem_text": f"如图 {raw[0]['path']} 所示",
        })
        assert 400 <= referenced.status_code < 500, referenced.text

        kept_target_removed = http_request("PATCH", path, patch_body([
            {**raw[0], "excluded": True},
            {**raw[1], "duplicate_of": raw[0]["artifact_id"], "duplicate_reason": "重印"},
            raw[2],
        ]))
        assert 400 <= kept_target_removed.status_code < 500, kept_target_removed.text


def test_remove_zjw_excess_content_asset_figure_clears_blockers():
    from app.services.questions.publishing import unresolved_zjw_content_assets

    fig_id = str(uuid4())
    row = candidate()
    row.figures = [{"artifact_id": fig_id, "path": f"/api/v1/question-candidates/{row.id}/figures/{fig_id}", "role": None}]
    row.split_evidence = {
        "pipeline_version": "zjw-question-llm-v1",
        "source_type": "zjw_question",
        "answer_state": "source_absent",
        "solution_state": "source_absent",
        "problems": ["figure_asset_uncertain"],
        "asset_decisions": [{"figure_id": "q0001-f0001", "kind": "content_asset"}],
        "figure_refs": [{"figure_id": "q0001-f0001", "artifact_id": fig_id, "source_part_id": "stem"}],
    }
    assert "figure_role_unresolved" in approval_blockers(row)
    assert "figure_asset_uncertain" in approval_blockers(row)

    bundle = {
        "figure_assets": [{"figure_id": "q0001-f0001", "artifact_id": fig_id, "kind": "content_asset", "source_part_id": "stem"}],
    }
    assert unresolved_zjw_content_assets(bundle, row, row.split_evidence) == ["q0001-f0001"]

    row.figures[0].update(excluded=True, excluded_reason="水印图", excluded_origin="manual")
    assert approval_blockers(row) == []
    assert unresolved_zjw_content_assets(bundle, row, row.split_evidence) == []
