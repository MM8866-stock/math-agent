"""离线批量解题与分析入库服务的最小隔离测试。

仅使用合成题目与公开目录/教材节点 ID，不读取真实业务数据、不发起外部或付费调用。
"""

from argparse import Namespace
from hashlib import sha256
import itertools
import json
import sys
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.models import (
    Paper,
    PaperQuestion,
    Question,
    QuestionQuality,
    QuestionType,
)
from app.models.question_metadata import QuestionMetadataAssessment, QuestionMetadataRun
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.models.question_textbook import QuestionTextbookLink, QuestionTextbookRevision
from app.schemas.textbook import LinkInput, TextbookDecision
from app.services.metadata.catalog import load_catalog_seed
from app.services.metadata.matrix import MATRIX_VERSION, load_matrix_seed, matrix_label
from app.services.metadata.prompts import catalog_categories
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from app.services.metadata.schemas import validate_analysis_payload
from app.services.metadata.snapshot import MetadataRunFailure, allowed_source_refs, build_question_snapshot, canonical_hash
from app.services.question_processing import jobs
from app.services.question_processing.offline import save_offline
from app.services.question_processing.schemas import CARD_VERSION, validate_card
from app.services.textbooks.catalog import CATALOG_VERSION, DATA, load_catalog
from app.services.textbooks.decisions import apply_decision
from app.api.dependencies import Identity, UserRole
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import new_trace_id
from scripts import import_question_results as import_script
from tests.conftest import TestSessionLocal, engine as test_engine

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("clean_business_tables"),
]

ELLIPSE_NODE = "selective-1:2.2"
VECTOR_NODE = "required-2:8.2"
KNOWLEDGE_ID = "hs.set_logic.set.concept"
METHOD_ID = "hs.methods.classification"
ADMIN = Identity(user_id=uuid.UUID("00000000-0000-0000-0000-0000000000aa"), role=UserRole.admin)
_QUESTION_NUMBER = itertools.count(1000)


async def _seed_catalogs(db_session):
    taxonomy_seed = load_catalog_seed()
    tax = await db_session.run_sync(lambda sync: publish_taxonomy_seed(sync, version_key=taxonomy_seed.version_key))
    rubric = await db_session.run_sync(lambda sync: publish_rubric_seed(sync, version_key=MATRIX_VERSION))
    await db_session.commit()
    return tax, rubric


async def _seed_question(
    db_session,
    *,
    stem_text: str = "已知椭圆标准方程与集合运算，求参数范围。",
    answer_text: str | None = "2",
    solution_text: str | None = "由椭圆定义与集合概念直接求解。",
):
    paper = Paper(paper_title="离线入库合成试卷", source_provider="local_upload")
    db_session.add(paper)
    await db_session.flush()
    question = Question(
        question_type=QuestionType.subjective,
        question_number=next(_QUESTION_NUMBER),
        stem_text=stem_text,
        answer_text=answer_text,
        solution_text=solution_text,
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject="math",
        quality_status=QuestionQuality.active,
    )
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            question_no="1",
        )
    )
    await db_session.commit()
    return paper, question


async def _make_binding(
    db_session,
    *,
    paper,
    question,
    taxonomy,
    rubric,
    style: str = "d4",
    scope: str = "hs_required",
    association_revision: int = 0,
) -> dict:
    payload = await db_session.run_sync(jobs.snapshot_sync, question)
    processing_hash = canonical_hash(payload)
    analysis_snap = await build_question_snapshot(db_session, question, course_scope=scope)
    if style == "d3":
        return {
            "batch": "synthetic-d3",
            "paper_id": str(paper.id),
            "source_order": 1,
            "question_id": str(question.id),
            "question_no": "1",
            "bank_no": question.question_number,
            "version": question.version,
            "input_hash": processing_hash,
            "option_labels": [],
            "analysis_scope": scope,
            "analysis_input_hash": analysis_snap.input_hash,
            "versions": {
                "catalog_id": str(taxonomy.id),
                "catalog_version": taxonomy.version_key,
                "catalog_hash": taxonomy.content_hash,
                "matrix_id": str(rubric.id),
                "matrix_version": rubric.version_key,
                "matrix_hash": rubric.content_hash,
                "textbook_version": CATALOG_VERSION,
                "textbook_hash": sha256(DATA.read_bytes()).hexdigest(),
                "card_version": CARD_VERSION,
                "protocol_version": 1,
                "analysis_snapshot_version": 1,
            },
            "figure_values": [],
            "source_image_sha256": [],
        }
    return {
        "batch": "synthetic-d4",
        "paper_id": str(paper.id),
        "source_order": 1,
        "question_id": str(question.id),
        "question_no": "1",
        "question_number": question.question_number,
        "version": question.version,
        "input_hash": processing_hash,
        "option_labels": [],
        "figures": [],
        "catalog_version": CATALOG_VERSION,
        "association_revision": association_revision,
        "card_version": CARD_VERSION,
        "taxonomy_version": taxonomy.version_key,
        "taxonomy_id": str(taxonomy.id),
        "taxonomy_hash": taxonomy.content_hash,
        "matrix_version": rubric.version_key,
        "matrix_hash": rubric.content_hash,
        "textbook_hash": canonical_hash(load_catalog().model_dump()),
        "analysis_scope": scope,
        "analysis_input_hash": analysis_snap.input_hash,
    }


def _make_card(*, step_evidence_type: str = "source", step_evidence_refs: list[str] | None = None) -> dict:
    refs = step_evidence_refs or ["solution"]
    return {
        "completeness": {"status": "analyzable", "reasons": [], "missing": [], "conflicts": []},
        "meaning": {
            "objects": ["椭圆", "集合"],
            "representations": ["代数方程"],
            "variables": ["x"],
            "quantifiers": [],
            "conditions": ["给定标准方程"],
            "goal": "求参数范围",
            "fixed_relations": ["焦距关系"],
            "varying_relations": [],
        },
        "entry": "从定义出发建立关系。",
        "steps": [
            {
                "id": "step:1",
                "action": "根据定义列出方程并求解。",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": step_evidence_type,
                "evidence_refs": refs,
            }
        ],
        "turning_points": [],
        "final_answer": {"text": "2", "step_ids": ["step:1"]},
        "verification": "代回条件验证成立。",
        "pitfall": "注意边界取值。",
        "uncertainties": [],
        "retrieval_summary": "利用定义列方程求解参数范围。",
    }


def _make_analysis(
    *,
    scope: str = "hs_required",
    step_evidence_type: str = "source",
    step_evidence_refs: list[str] | None = None,
) -> dict:
    refs = step_evidence_refs or ["solution"]
    return {
        "assessment_scope": scope,
        "facts": {"goal": "求参数范围", "conditions": ["给定条件"], "missing": [], "contradictions": []},
        "steps": [
            {
                "id": "step:1",
                "action": "根据定义列出方程并求解。",
                "depends_on": [],
                "evidence_type": step_evidence_type,
                "evidence_refs": refs,
            }
        ],
        "knowledge": [
            {
                "stable_id": KNOWLEDGE_ID,
                "category": "knowledge",
                "sub_question": None,
                "role": "core",
                "evidence_type": "source",
                "evidence_refs": ["stem"],
            }
        ],
        "methods": [
            {
                "stable_id": METHOD_ID,
                "category": "method",
                "sub_question": None,
                "evidence_type": "derived",
                "evidence_refs": ["step:1"],
            }
        ],
        "pitfalls": [],
        "unmapped_concepts": [],
        "difficulty": {
            key: {
                "level": "L1",
                "uncertain": False,
                "evidence_type": "source",
                "evidence_refs": ["stem"],
                "note": "直接依据题干条件即可评估",
            }
            for key in ("knowledge", "computation", "thinking")
        },
        "issues": [],
        "source_tag_check": {"present": False, "value": None, "verdict": "accepted", "reason": None},
    }


def _make_textbook(
    question: Question,
    *,
    node_id: str = ELLIPSE_NODE,
    evidence: str = "椭圆",
    evidence_field: str = "stem_text",
    revision: int = 0,
    version: int | None = None,
) -> dict:
    return {
        "version": question.version if version is None else version,
        "revision": revision,
        "catalog_version": CATALOG_VERSION,
        "outcome": "linked",
        "links": [
            {
                "node_id": node_id,
                "scope_key": "whole",
                "role": "primary",
                "evidence": evidence,
                "evidence_field": evidence_field,
            }
        ],
    }


async def test_save_offline_dual_card_and_real_textbook_d4_and_d3(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)

    paper_d4, q_d4 = await _seed_question(db_session, stem_text="已知椭圆方程，求离心率。")
    binding_d4 = await _make_binding(db_session, paper=paper_d4, question=q_d4, taxonomy=taxonomy, rubric=rubric, style="d4")
    res_d4 = await save_offline(
        db_session,
        binding=binding_d4,
        card=_make_card(),
        analysis=_make_analysis(),
        textbook=_make_textbook(q_d4, node_id=ELLIPSE_NODE, evidence="椭圆"),
        source="offline-test-d4",
    )
    await db_session.commit()

    assert set(res_d4) == {
        "question_id",
        "processing_run_id",
        "metadata_run_id",
        "assessment_id",
        "version",
        "input_hash",
        "analysis_input_hash",
        "textbook_revision",
        "textbook_status",
        "reused",
        "overwritten",
        "previous_processing_run_id",
        "previous_metadata_run_id",
        "previous_textbook_revision",
    }
    assert res_d4["question_id"] == str(q_d4.id)
    assert res_d4["reused"] is False
    assert res_d4["overwritten"] is False
    assert res_d4["previous_processing_run_id"] is None
    assert res_d4["previous_metadata_run_id"] is None
    assert res_d4["previous_textbook_revision"] is None
    assert res_d4["textbook_revision"] == 1
    assert res_d4["textbook_status"] == "linked"

    proc_run = await db_session.get(QuestionProcessingRun, uuid.UUID(res_d4["processing_run_id"]))
    proc_proj = await db_session.get(QuestionProcessingResult, q_d4.id)
    meta_run = await db_session.get(QuestionMetadataRun, uuid.UUID(res_d4["metadata_run_id"]))
    assessment = await db_session.get(QuestionMetadataAssessment, uuid.UUID(res_d4["assessment_id"]))
    assert proc_run is not None and proc_run.status == "ready"
    assert proc_proj is not None and proc_proj.valid is True and proc_proj.run_id == proc_run.id
    assert meta_run is not None and meta_run.status == "succeeded"
    assert assessment is not None and assessment.run_id == meta_run.id

    tb_rev = await db_session.scalar(
        select(QuestionTextbookRevision).where(
            QuestionTextbookRevision.question_id == q_d4.id,
            QuestionTextbookRevision.is_current.is_(True),
        )
    )
    assert tb_rev is not None and tb_rev.source == "ai" and tb_rev.state == "linked"
    tb_link = await db_session.scalar(
        select(QuestionTextbookLink).where(QuestionTextbookLink.revision_id == tb_rev.id)
    )
    assert tb_link is not None and tb_link.node_id == ELLIPSE_NODE

    # 兼容 D3 清单格式（versions 嵌套 + bank_no）
    paper_d3, q_d3 = await _seed_question(db_session, stem_text="已知平面向量满足数量积条件，求模长。")
    binding_d3 = await _make_binding(db_session, paper=paper_d3, question=q_d3, taxonomy=taxonomy, rubric=rubric, style="d3")
    res_d3 = await save_offline(
        db_session,
        binding=binding_d3,
        card=_make_card(),
        analysis=_make_analysis(),
        textbook=_make_textbook(q_d3, node_id=VECTOR_NODE, evidence="平面向量"),
        source="offline-test-d3",
    )
    await db_session.commit()
    assert res_d3["reused"] is False
    assert res_d3["textbook_status"] == "linked"
    assert res_d3["textbook_revision"] == 1


async def test_save_offline_fills_empty_solution_and_creates_new_analysis_snapshot(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆满足给定条件，求焦距。",
        answer_text=None,
        solution_text=None,
    )
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    original_analysis_hash = binding["analysis_input_hash"]

    res = await save_offline(
        db_session,
        binding=binding,
        card=_make_card(step_evidence_type="derived", step_evidence_refs=["stem"]),
        analysis=_make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"]),
        textbook=None,
        source="offline-fill-test",
    )
    await db_session.commit()
    await db_session.refresh(question)

    assert question.answer_text == "2"
    assert "第1步：根据定义列出方程并求解。" in (question.solution_text or "")
    assert question.content_provenance["answer"]["source"] == "ai_generated"
    assert question.content_provenance["solution"]["source"] == "ai_generated"

    post_fill_snapshot = await build_question_snapshot(db_session, question, course_scope="hs_required")
    assert res["input_hash"] == binding["input_hash"]
    assert res["analysis_input_hash"] != original_analysis_hash
    assert res["analysis_input_hash"] == post_fill_snapshot.input_hash


async def test_save_offline_idempotent_reuse(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session)
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    card = _make_card()
    analysis = _make_analysis()
    textbook = _make_textbook(question)

    first = await save_offline(db_session, binding=binding, card=card, analysis=analysis, textbook=textbook, source="offline-idem")
    await db_session.commit()

    second = await save_offline(db_session, binding=binding, card=card, analysis=analysis, textbook=textbook, source="offline-idem")
    await db_session.commit()

    assert second["reused"] is True
    assert second["textbook_status"] == "reused"
    assert second["processing_run_id"] == first["processing_run_id"]
    assert second["metadata_run_id"] == first["metadata_run_id"]
    assert second["assessment_id"] == first["assessment_id"]
    assert second["textbook_revision"] == first["textbook_revision"] == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 1


async def test_save_offline_rejects_stale_binding_and_rolls_back_on_midway_error(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session, answer_text=None, solution_text=None)
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)

    stale_binding = {**binding, "version": binding["version"] + 1}
    with pytest.raises(MetadataRunFailure) as exc:
        await save_offline(
            db_session,
            binding=stale_binding,
            card=_make_card(step_evidence_type="derived", step_evidence_refs=["stem"]),
            analysis=_make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"]),
            textbook=None,
            source="offline-stale",
        )
    assert exc.value.error_code == "offline_conflict"
    await db_session.rollback()
    await db_session.refresh(question)

    # 中途教材校验失败（证据不在题干原文中）：外层事务回滚后双卡与补空不得残留
    bad_textbook = _make_textbook(question, evidence="不存在的伪造引文")
    with pytest.raises(BusinessError) as tb_exc:
        await save_offline(
            db_session,
            binding=binding,
            card=_make_card(step_evidence_type="derived", step_evidence_refs=["stem"]),
            analysis=_make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"]),
            textbook=bad_textbook,
            source="offline-rollback",
        )
    assert tb_exc.value.code == ErrorCode.TEXTBOOK_ASSOCIATION_INVALID
    await db_session.rollback()
    await db_session.refresh(question)

    assert question.answer_text is None and question.solution_text is None
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 0
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 0
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataAssessment)) == 0
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 0


async def test_save_offline_preserves_manual_text_textbook_and_confirmed_metadata(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与平面向量条件，求参数。",
        answer_text="人工标准答案",
        solution_text="人工标准解析",
    )
    await apply_decision(
        db_session,
        question.id,
        TextbookDecision(
            version=question.version,
            revision=0,
            catalog_version=CATALOG_VERSION,
            action="replace",
            links=[LinkInput(node_id=VECTOR_NODE, scope_key="whole", role="primary", evidence="平面向量")],
        ),
        ADMIN,
    )
    await db_session.commit()
    await db_session.refresh(question)

    binding = await _make_binding(
        db_session,
        paper=paper,
        question=question,
        taxonomy=taxonomy,
        rubric=rubric,
        association_revision=1,
    )
    res = await save_offline(
        db_session,
        binding=binding,
        card=_make_card(),
        analysis=_make_analysis(),
        textbook=_make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=1),
        source="offline-manual-guard",
    )
    await db_session.commit()
    await db_session.refresh(question)

    assert question.answer_text == "人工标准答案"
    assert question.solution_text == "人工标准解析"
    assert res["textbook_status"] == "manual_linked"
    assert res["textbook_revision"] == 1
    tb_rev = await db_session.scalar(
        select(QuestionTextbookRevision).where(
            QuestionTextbookRevision.question_id == question.id,
            QuestionTextbookRevision.is_current.is_(True),
        )
    )
    assert tb_rev is not None and tb_rev.source == "manual"

    # 若题目元数据已人工确认，离线结果不得覆盖，直接拒绝
    paper2, q2 = await _seed_question(db_session)
    q2.knowledge_review_status = "confirmed"
    await db_session.commit()
    binding2 = await _make_binding(db_session, paper=paper2, question=q2, taxonomy=taxonomy, rubric=rubric)
    with pytest.raises(MetadataRunFailure) as exc:
        await save_offline(
            db_session,
            binding=binding2,
            card=_make_card(),
            analysis=_make_analysis(),
            textbook=None,
            source="offline-confirmed-guard",
        )
    assert exc.value.error_code == "offline_conflict"


async def test_save_offline_unmatched_source_tag_preserves_issue_and_needs_review(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session, stem_text="已知椭圆方程，求离心率。")
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    analysis = _make_analysis()
    analysis["source_tag_check"] = {
        "present": True,
        "value": "2025·合成模考",
        "verdict": "unmatched",
        "reason": "题干来源标签与卷头年份不一致",
    }
    analysis["issues"] = [
        {
            "type": "source_tag_conflict",
            "severity": "medium",
            "fields": ["stem_text"],
            "reason": "题干来源标签与卷头年份不一致",
            "action": "人工核对来源标签",
        }
    ]

    res = await save_offline(
        db_session,
        binding=binding,
        card=_make_card(),
        analysis=analysis,
        textbook=_make_textbook(question),
        source="offline-source-tag-unmatched",
    )
    await db_session.commit()
    await db_session.refresh(question)

    assessment = await db_session.get(QuestionMetadataAssessment, uuid.UUID(res["assessment_id"]))
    assert assessment is not None
    assert assessment.computed_result["needs_review"] is True
    assert question.knowledge_review_status == "needs_review"
    assert question.difficulty_review_status == "needs_review"
    assert assessment.evidence["source_tag_check"]["verdict"] == "unmatched"
    assert assessment.issues and assessment.issues[0]["type"] == "source_tag_conflict"


async def test_save_offline_reuses_external_batch_pair_and_only_links_textbook(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session, stem_text="已知椭圆与双曲线共焦点，求离心率。")
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    digest = "a" * 64
    binding["result_sha256"] = digest
    card = _make_card()
    analysis = _make_analysis()

    # 预先写入同批次 external_batch_import 双卡，但不关联教材
    payload = await db_session.run_sync(jobs.snapshot_sync, question)
    snapshot = await build_question_snapshot(db_session, question, course_scope="hs_required")
    validated_card = validate_card(card, catalog=None, snapshot=payload, mode="solution")
    validated_analysis = validate_analysis_payload(
        analysis,
        catalog_categories=catalog_categories(load_catalog_seed()),
        dimension_keys=("knowledge", "computation", "thinking"),
        figure_positions=[],
        source_refs=allowed_source_refs(snapshot.payload),
    )
    model_info = {
        "source": "external_batch_import",
        "batch": binding["batch"],
        "result_sha256": digest,
        "paper_id": binding["paper_id"],
        "question_id": binding["question_id"],
        "source_order": binding["source_order"],
    }
    now = jobs.now()
    proc_run = QuestionProcessingRun(
        question_id=question.id,
        idempotency_key=f"ext-proc:{uuid.uuid4()}",
        trace_id=new_trace_id(),
        status="ready",
        input_snapshot=payload,
        input_hash=binding["input_hash"],
        generation=1,
        attempts=0,
        started_at=now,
        finished_at=now,
        config_snapshot={"model": model_info, "imported_artifact_sha256": digest},
        result={**validated_card, "applied_fields": []},
    )
    db_session.add(proc_run)
    await db_session.flush()
    db_session.add(
        QuestionProcessingResult(
            question_id=question.id,
            run_id=proc_run.id,
            input_hash=binding["input_hash"],
            valid=True,
            search_text="合成检索文本",
            content_hash=canonical_hash("合成检索文本"),
            embedding=None,
            index_error=None,
            embedding_space=None,
        )
    )
    meta_run = QuestionMetadataRun(
        question_id=question.id,
        question_version=question.version,
        trace_id=proc_run.trace_id,
        course_scope="hs_required",
        input_hash=snapshot.input_hash,
        input_snapshot=snapshot.payload,
        config_snapshot={"model": model_info, "imported_artifact_sha256": digest},
        idempotency_key=f"ext-meta:{uuid.uuid4()}",
        status="succeeded",
        generation=1,
        first_claimed_at=now,
        finished_at=now,
    )
    db_session.add(meta_run)
    await db_session.flush()
    levels = validated_analysis.difficulty_levels
    assessment = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=meta_run.id,
        input_hash=snapshot.input_hash,
        source="model",
        taxonomy_version_id=uuid.UUID(binding["taxonomy_id"]),
        rubric_version_id=rubric.id,
        knowledge_result={"entries": validated_analysis.knowledge_entries},
        difficulty_result={
            "dimensions": [
                {"key": k, **levels[k]}
                for k in ("knowledge", "computation", "thinking")
            ]
        },
        difficulty_label=matrix_label(*(levels[k]["level"] for k in ("knowledge", "computation", "thinking"))),
        computed_result={"needs_review": False, "execution_stale": False},
        evidence={
            **{
                k: validated_analysis.payload[k]
                for k in ("facts", "steps", "methods", "pitfalls", "unmapped_concepts", "source_tag_check")
            },
            "courses": {"course_scope": "hs_required", "assessment_scope": "hs_required"},
            "external_analysis_payload": analysis,
        },
        issues=validated_analysis.issues,
    )
    db_session.add(assessment)
    await db_session.flush()
    question.current_knowledge_assessment_id = assessment.id
    question.current_difficulty_assessment_id = assessment.id
    question.knowledge_applicability = "current"
    question.difficulty_applicability = "current"
    await db_session.commit()

    res = await save_offline(
        db_session,
        binding=binding,
        card=card,
        analysis=analysis,
        textbook=_make_textbook(question, version=binding["version"]),
        source="offline-reuse-external",
    )
    await db_session.commit()

    assert res["reused"] is True
    assert res["processing_run_id"] == str(proc_run.id)
    assert res["metadata_run_id"] == str(meta_run.id)
    assert res["assessment_id"] == str(assessment.id)
    assert res["textbook_status"] == "linked"
    assert res["textbook_revision"] == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataAssessment)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 1


async def test_import_script_submit_commits_and_re_reads_in_new_session(db_session, monkeypatch):
    monkeypatch.setattr(import_script, "AsyncSessionLocal", TestSessionLocal)
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session, stem_text="已知椭圆方程，求标准参数。")
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)

    data = {
        "binding": binding,
        "card": _make_card(),
        "supplement": {
            "analysis": _make_analysis(),
            "textbook": _make_textbook(question),
        },
        "issues": [],
    }
    receipt = await import_script.submit(data, existing_only=False)

    assert receipt["status"] == "已入库并回读"
    assert receipt["reused"] is False
    assert receipt["textbook_source"] == "ai"
    assert receipt["nodes"] == [ELLIPSE_NODE]
    assert receipt["analysis_needs_review"] is False

    async with TestSessionLocal() as fresh_db:
        stored_q = await fresh_db.get(Question, question.id)
        stored_run = await fresh_db.get(QuestionProcessingRun, uuid.UUID(receipt["processing_run_id"]))
        assert stored_q is not None
        assert stored_run is not None and stored_run.status == "ready"
        assert load_matrix_seed().version_key == rubric.version_key


def _write_synthetic_handoff(tmp_path, *, style: str, issues: list[dict], verdict: str = "accepted", review: bool = False):
    paper_id = str(uuid.uuid4())
    qid = str(uuid.uuid4())
    batch = "synthetic-handoff"
    analysis = _make_analysis()
    analysis["source_tag_check"]["verdict"] = verdict
    if verdict == "unmatched":
        analysis["source_tag_check"]["present"] = True
        analysis["source_tag_check"]["value"] = "2025·合成模考"
        analysis["source_tag_check"]["reason"] = "来源标签不匹配"
    payload = {
        "binding": {
            "batch": batch,
            "paper_id": paper_id,
            "source_order": 1,
            "question_id": qid,
            "question_no": "1",
            "version": 1,
            "input_hash": "0" * 64,
            "analysis_input_hash": "1" * 64,
        },
        "card": _make_card(),
        "supplement": {
            "analysis": analysis,
            "textbook": {
                "version": 1,
                "revision": 0,
                "catalog_version": CATALOG_VERSION,
                "outcome": "linked",
                "links": [
                    {
                        "node_id": ELLIPSE_NODE,
                        "scope_key": "whole",
                        "role": "primary",
                        "evidence": "椭圆",
                        "evidence_field": "stem_text",
                    }
                ],
            },
        },
        "issues": issues,
    }
    if style == "d4":
        target = tmp_path / "results" / f"{qid}.json"
    else:
        target = tmp_path / "questions" / paper_id / f"1-{qid}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    target.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    row = {
        "question_id": qid,
        "paper_id": paper_id,
        "source_order": 1,
        "question_no": "1",
        "version": 1,
        "input_hash": "0" * 64,
        "analysis_input_hash": "1" * 64,
        "status": "待复核" if review else "待入库",
    }
    if style == "d4":
        row.update(solution="通过", analysis="通过", textbook="linked", result_sha256=digest)
        if review:
            row["analysis_needs_review"] = True
    else:
        row.update(
            binding_ok=True,
            solution_pass=True,
            analysis_pass=True,
            textbook_status="linked",
            solution_needs_review=False,
            analysis_needs_review=review,
            sha256=digest,
        )
    return batch, row, target, digest


async def test_read_result_keeps_nonblocking_issue_rejects_d4_judgment_and_sha_tamper(tmp_path):
    # 1) 按题非阻断异议保留（如 D3 整卷题文件带 blocking=False 与 source_tag unmatched 待复核）
    batch, row_ok, _, digest_ok = _write_synthetic_handoff(
        tmp_path,
        style="d3",
        issues=[{"blocking": False, "judgment": "不阻断", "reason": "来源标签待人工确认"}],
        verdict="unmatched",
        review=True,
    )
    item, actual = import_script.read_result(tmp_path, batch, row_ok)
    assert actual == digest_ok
    assert item["binding"]["result_sha256"] == digest_ok
    assert len(item["issues"]) == 1 and item["issues"][0]["blocking"] is False

    # 2) D4 judgment 阻断拒绝
    batch_d4, row_block, _, _ = _write_synthetic_handoff(
        tmp_path,
        style="d4",
        issues=[{"judgment": "阻断", "reason": "关键条件缺失"}],
    )
    with pytest.raises(ValueError, match="存在阻断疑点"):
        import_script.read_result(tmp_path, batch_d4, row_block)

    # 3) SHA 改动拒绝
    batch_sha, row_sha, target_sha, _ = _write_synthetic_handoff(
        tmp_path,
        style="d4",
        issues=[{"judgment": "不阻断"}],
    )
    target_sha.write_bytes(target_sha.read_bytes() + b" ")
    with pytest.raises(ValueError, match="交接后文件已改变"):
        import_script.read_result(tmp_path, batch_sha, row_sha)


async def test_import_script_submit_existing_only_rolls_back_when_no_pair_exists(db_session, monkeypatch):
    monkeypatch.setattr(import_script, "AsyncSessionLocal", TestSessionLocal)
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆方程，求离心率。",
        answer_text=None,
        solution_text=None,
    )
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    data = {
        "binding": binding,
        "card": _make_card(step_evidence_type="derived", step_evidence_refs=["stem"]),
        "supplement": {
            "analysis": _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"]),
            "textbook": _make_textbook(question),
        },
        "issues": [],
    }

    with pytest.raises(ValueError, match="仅允许复用已入库双卡"):
        await import_script.submit(data, existing_only=True)

    async with TestSessionLocal() as fresh_db:
        stored_q = await fresh_db.get(Question, question.id)
        assert stored_q is not None
        assert stored_q.answer_text is None and stored_q.solution_text is None
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 0
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 0
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionMetadataAssessment)) == 0
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 0


async def test_save_offline_overwrite_ai_replaces_cards_textbook_and_preserves_history(db_session, monkeypatch):
    monkeypatch.setattr(import_script, "AsyncSessionLocal", TestSessionLocal)
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与平面向量条件，求参数。",
        answer_text=None,
        solution_text=None,
    )
    b1 = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    c1 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    a1 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    t1 = _make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=0)

    res1 = await save_offline(db_session, binding=b1, card=c1, analysis=a1, textbook=t1, source="offline-v1")
    await db_session.commit()
    await db_session.refresh(question)
    qid = question.id
    assert res1["overwritten"] is False
    assert res1["textbook_revision"] == 1

    # 基于最新 version、哈希与教材 revision 构造不同的新结果
    b2 = await _make_binding(
        db_session,
        paper=paper,
        question=question,
        taxonomy=taxonomy,
        rubric=rubric,
        association_revision=1,
    )
    c2 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    c2["final_answer"]["text"] = "4"
    c2["steps"][0]["action"] = "使用向量关系改写方程并求得新解。"
    a2 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    a2["difficulty"]["thinking"]["level"] = "L2"
    t2 = _make_textbook(question, node_id=VECTOR_NODE, evidence="平面向量", revision=1)

    # 默认 overwrite_ai=False 禁止覆盖已有 AI 结果
    with pytest.raises(MetadataRunFailure) as exc:
        await save_offline(db_session, binding=b2, card=c2, analysis=a2, textbook=t2, source="offline-v2")
    assert exc.value.error_code == "offline_conflict"
    await db_session.rollback()

    # 开启 overwrite_ai=True 后通过 submit 写入并新会话回读
    data_v2 = {
        "binding": b2,
        "card": c2,
        "supplement": {"analysis": a2, "textbook": t2},
        "issues": [],
    }
    res2 = await import_script.submit(data_v2, existing_only=False, overwrite_ai=True)
    assert res2["status"] == "已入库并回读"
    assert res2["overwritten"] is True
    assert res2["reused"] is False
    assert res2["previous_processing_run_id"] == res1["processing_run_id"]
    assert res2["previous_metadata_run_id"] == res1["metadata_run_id"]
    assert res2["previous_textbook_revision"] == 1
    assert res2["textbook_status"] == "replaced"
    assert res2["textbook_revision"] == 2
    assert res2["processing_run_id"] != res1["processing_run_id"]
    assert res2["metadata_run_id"] != res1["metadata_run_id"]
    assert res2["nodes"] == [VECTOR_NODE]

    async with TestSessionLocal() as fresh_db:
        stored_q = await fresh_db.get(Question, qid)
        proj = await fresh_db.get(QuestionProcessingResult, qid)
        assert stored_q is not None and stored_q.answer_text == "4"
        assert "使用向量关系改写方程并求得新解。" in (stored_q.solution_text or "")
        assert str(stored_q.current_knowledge_assessment_id) == res2["assessment_id"]
        assert str(stored_q.current_difficulty_assessment_id) == res2["assessment_id"]
        assert proj is not None and str(proj.run_id) == res2["processing_run_id"]
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 2
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 2
        assert await fresh_db.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 2
        old_tb = await fresh_db.scalar(
            select(QuestionTextbookRevision).where(
                QuestionTextbookRevision.question_id == qid,
                QuestionTextbookRevision.revision == 1,
            )
        )
        new_tb = await fresh_db.scalar(
            select(QuestionTextbookRevision).where(
                QuestionTextbookRevision.question_id == qid,
                QuestionTextbookRevision.is_current.is_(True),
            )
        )
        assert old_tb is not None and old_tb.is_current is False
        assert new_tb is not None and new_tb.revision == 2

    # 重复提交同一份 v2 复用，不重复新建
    async with TestSessionLocal() as reuse_db:
        reused = await save_offline(
            reuse_db, binding=b2, card=c2, analysis=a2, textbook=t2, source="offline-v2", overwrite_ai=True
        )
        await reuse_db.commit()
    assert reused["reused"] is True
    assert reused["overwritten"] is False
    assert reused["textbook_status"] == "reused"
    assert reused["processing_run_id"] == res2["processing_run_id"]

    # 旧版 v1 重放失败且不得回滚或污染 v2 当前状态
    async with TestSessionLocal() as replay_db:
        with pytest.raises(MetadataRunFailure):
            await save_offline(
                replay_db, binding=b1, card=c1, analysis=a1, textbook=t1, source="offline-v1", overwrite_ai=True
            )
        await replay_db.rollback()
    async with TestSessionLocal() as verify_db:
        stored_q = await verify_db.get(Question, qid)
        proj = await verify_db.get(QuestionProcessingResult, qid)
        assert stored_q is not None and stored_q.answer_text == "4"
        assert proj is not None and str(proj.run_id) == res2["processing_run_id"]


async def test_save_offline_overwrite_ai_preserves_manual_and_rejects_protected_metadata(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与平面向量条件，求参数。",
        answer_text="人工标准答案",
        solution_text="人工标准解析",
    )
    await apply_decision(
        db_session,
        question.id,
        TextbookDecision(
            version=question.version,
            revision=0,
            catalog_version=CATALOG_VERSION,
            action="replace",
            links=[LinkInput(node_id=VECTOR_NODE, scope_key="whole", role="primary", evidence="平面向量")],
        ),
        ADMIN,
    )
    await db_session.commit()
    await db_session.refresh(question)

    b1 = await _make_binding(
        db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric, association_revision=1
    )
    c1 = _make_card()
    a1 = _make_analysis()
    t1 = _make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=1)
    res1 = await save_offline(db_session, binding=b1, card=c1, analysis=a1, textbook=t1, source="offline-v1")
    await db_session.commit()
    await db_session.refresh(question)

    b2 = await _make_binding(
        db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric, association_revision=1
    )
    c2 = _make_card()
    c2["final_answer"]["text"] = "99"
    a2 = _make_analysis()
    a2["difficulty"]["thinking"]["level"] = "L2"
    t2 = _make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=1)

    res2 = await save_offline(
        db_session, binding=b2, card=c2, analysis=a2, textbook=t2, source="offline-v2", overwrite_ai=True
    )
    await db_session.commit()
    await db_session.refresh(question)

    assert res2["overwritten"] is True
    assert res2["previous_processing_run_id"] == res1["processing_run_id"]
    assert question.answer_text == "人工标准答案"
    assert question.solution_text == "人工标准解析"
    assert res2["textbook_status"] == "manual_linked"
    assert res2["textbook_revision"] == 1
    tb_rev = await db_session.scalar(
        select(QuestionTextbookRevision).where(
            QuestionTextbookRevision.question_id == question.id,
            QuestionTextbookRevision.is_current.is_(True),
        )
    )
    assert tb_rev is not None and tb_rev.source == "manual"

    # 人工确认或跳过元数据，即使开启 overwrite_ai=True 也必须保护
    for status_field, status_val in (("knowledge_review_status", "confirmed"), ("difficulty_review_status", "skipped")):
        p_guard, q_guard = await _seed_question(db_session)
        setattr(q_guard, status_field, status_val)
        await db_session.commit()
        b_guard = await _make_binding(db_session, paper=p_guard, question=q_guard, taxonomy=taxonomy, rubric=rubric)
        with pytest.raises(MetadataRunFailure) as exc:
            await save_offline(
                db_session,
                binding=b_guard,
                card=_make_card(),
                analysis=_make_analysis(),
                textbook=None,
                source="offline-protected",
                overwrite_ai=True,
            )
        assert exc.value.error_code == "offline_conflict"
        await db_session.rollback()


async def test_save_offline_overwrite_ai_rollback_and_guards(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与平面向量条件，求参数。",
        answer_text=None,
        solution_text=None,
    )
    b1 = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    res1 = await save_offline(
        db_session,
        binding=b1,
        card=_make_card(step_evidence_type="derived", step_evidence_refs=["stem"]),
        analysis=_make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"]),
        textbook=_make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=0),
        source="offline-v1",
    )
    await db_session.commit()
    await db_session.refresh(question)

    b2 = await _make_binding(
        db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric, association_revision=1
    )
    c2 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    c2["final_answer"]["text"] = "8"
    a2 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])

    # 1) 过期教材 revision 触发失败并完整回滚，v1 记录保持不变
    stale_tb = _make_textbook(question, node_id=VECTOR_NODE, evidence="平面向量", revision=0)
    with pytest.raises((MetadataRunFailure, BusinessError)):
        await save_offline(
            db_session, binding=b2, card=c2, analysis=a2, textbook=stale_tb, source="offline-v2", overwrite_ai=True
        )
    await db_session.rollback()
    await db_session.refresh(question)
    assert question.answer_text == "2"
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 1
    proj = await db_session.get(QuestionProcessingResult, question.id)
    assert proj is not None and str(proj.run_id) == res1["processing_run_id"]

    # 2) 过期 input_hash / analysis_input_hash 拦截
    for bad_key in ("input_hash", "analysis_input_hash"):
        bad_binding = {**b2, bad_key: "f" * 64}
        with pytest.raises(MetadataRunFailure) as exc:
            await save_offline(
                db_session, binding=bad_binding, card=c2, analysis=a2, textbook=None, source="offline-bad-hash", overwrite_ai=True
            )
        assert exc.value.error_code == "offline_conflict"
        await db_session.rollback()

    # 3) 待决定预览（awaiting_decision）拦截
    await db_session.refresh(question)
    now = jobs.now()
    db_session.add(
        QuestionProcessingRun(
            question_id=question.id,
            idempotency_key=f"awaiting:{uuid.uuid4()}",
            trace_id=new_trace_id(),
            status=jobs.AWAITING_DECISION,
            input_snapshot={},
            input_hash=b2["input_hash"],
            generation=2,
            attempts=0,
            started_at=now,
            config_snapshot={"mode": "solution"},
        )
    )
    await db_session.commit()
    with pytest.raises(MetadataRunFailure) as exc:
        await save_offline(
            db_session, binding=b2, card=c2, analysis=a2, textbook=None, source="offline-preview-block", overwrite_ai=True
        )
    assert exc.value.error_code == "offline_conflict"


async def test_import_script_cli_overwrite_ai_arg_guards(monkeypatch, tmp_path):
    # --overwrite-ai 必须配合 --apply
    monkeypatch.setattr(
        sys,
        "argv",
        ["import_question_results.py", "--batch-dir", str(tmp_path), "--batch-id", "b1", "--overwrite-ai"],
    )
    with pytest.raises(SystemExit) as exc1:
        import_script.main()
    assert exc1.value.code != 0

    # --overwrite-ai 与 --existing-only 互斥
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_question_results.py",
            "--batch-dir",
            str(tmp_path),
            "--batch-id",
            "b1",
            "--apply",
            "--database",
            "questionbank_test",
            "--existing-only",
            "--overwrite-ai",
        ],
    )
    with pytest.raises(SystemExit) as exc2:
        import_script.main()
    assert exc2.value.code != 0


async def test_save_offline_overwrite_ai_same_cards_replaces_only_textbook(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与平面向量条件，求参数。",
        answer_text=None,
        solution_text=None,
    )
    qid = question.id
    b1 = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    card = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    analysis = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    t1 = _make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=0)

    res1 = await save_offline(db_session, binding=b1, card=card, analysis=analysis, textbook=t1, source="offline-same-cards")
    await db_session.commit()
    await db_session.refresh(question)

    # 取得当前版本、两个当前哈希与当前教材 revision；卡和分析完全相同，仅改旧 AI 教材
    b2 = await _make_binding(
        db_session,
        paper=paper,
        question=question,
        taxonomy=taxonomy,
        rubric=rubric,
        association_revision=1,
    )
    t2 = _make_textbook(question, node_id=VECTOR_NODE, evidence="平面向量", revision=1)

    res2 = await save_offline(
        db_session,
        binding=b2,
        card=card,
        analysis=analysis,
        textbook=t2,
        source="offline-same-cards",
        overwrite_ai=True,
    )
    await db_session.commit()

    assert res2["reused"] is True
    assert res2["overwritten"] is True
    assert res2["textbook_status"] == "replaced"
    assert res2["textbook_revision"] == 2
    assert res2["previous_textbook_revision"] == 1
    assert res2["processing_run_id"] == res1["processing_run_id"]
    assert res2["metadata_run_id"] == res1["metadata_run_id"]
    assert res2["assessment_id"] == res1["assessment_id"]
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 2

    # 旧教材重放失败且不回滚当前新教材
    with pytest.raises((MetadataRunFailure, BusinessError)):
        await save_offline(
            db_session,
            binding=b1,
            card=card,
            analysis=analysis,
            textbook=t1,
            source="offline-same-cards",
            overwrite_ai=True,
        )
    await db_session.rollback()

    tb_rev = await db_session.scalar(
        select(QuestionTextbookRevision).where(
            QuestionTextbookRevision.question_id == qid,
            QuestionTextbookRevision.is_current.is_(True),
        )
    )
    assert tb_rev is not None and tb_rev.revision == 2
    tb_link = await db_session.scalar(
        select(QuestionTextbookLink).where(QuestionTextbookLink.revision_id == tb_rev.id)
    )
    assert tb_link is not None and tb_link.node_id == VECTOR_NODE


async def test_import_script_execute_e2e_overwrite_replay_existing_only_and_history(db_session, monkeypatch, tmp_path):
    monkeypatch.setattr(import_script, "async_engine", test_engine)
    monkeypatch.setattr(import_script, "AsyncSessionLocal", TestSessionLocal)
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与平面向量条件，求参数。",
        answer_text=None,
        solution_text=None,
    )
    qid = str(question.id)
    batch = "synthetic-cli-e2e"

    def _write_cli_handoff(binding_dict, card_dict, analysis_dict, textbook_dict):
        res_path = tmp_path / "results" / f"{qid}.json"
        res_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "binding": binding_dict,
            "card": card_dict,
            "supplement": {"analysis": analysis_dict, "textbook": textbook_dict},
            "issues": [],
        }
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        res_path.write_bytes(raw)
        digest = sha256(raw).hexdigest()
        rcpt_path = tmp_path / "receipts" / f"{qid}.json"
        rcpt_path.parent.mkdir(parents=True, exist_ok=True)
        rcpt_path.write_text(
            json.dumps(
                {
                    "question_id": qid,
                    "paper_id": binding_dict["paper_id"],
                    "source_order": binding_dict["source_order"],
                    "question_no": binding_dict["question_no"],
                    "version": binding_dict["version"],
                    "input_hash": binding_dict["input_hash"],
                    "analysis_input_hash": binding_dict["analysis_input_hash"],
                    "status": "待入库",
                    "solution": "通过",
                    "analysis": "通过",
                    "textbook": "linked",
                    "result_sha256": digest,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    # 1) 首次 execute --apply 新增
    b1 = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    b1["batch"] = batch
    c1 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    a1 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    t1 = _make_textbook(question, node_id=ELLIPSE_NODE, evidence="椭圆", revision=0)
    _write_cli_handoff(b1, c1, a1, t1)

    await import_script.execute(
        Namespace(
            batch_dir=tmp_path,
            batch_id=batch,
            question_id=None,
            existing_only=False,
            overwrite_ai=False,
            apply=True,
            database="questionbank_test",
        )
    )
    folder = tmp_path / "bank-receipts-questionbank_test"
    r1 = json.loads((folder / f"{qid}.json").read_text(encoding="utf-8"))
    assert r1["status"] == "已入库并回读"
    assert r1["overwritten"] is False
    assert r1["textbook_revision"] == 1
    assert not (tmp_path / "bank-receipts").exists()

    # 2) execute --apply --overwrite-ai 覆盖
    async with TestSessionLocal() as s:
        q_cur = await s.get(Question, question.id)
        b2 = await _make_binding(
            s, paper=paper, question=q_cur, taxonomy=taxonomy, rubric=rubric, association_revision=1
        )
        b2["batch"] = batch
        t2 = _make_textbook(q_cur, node_id=VECTOR_NODE, evidence="平面向量", revision=1)
    c2 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    c2["final_answer"]["text"] = "6"
    a2 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    a2["difficulty"]["thinking"]["level"] = "L2"
    _write_cli_handoff(b2, c2, a2, t2)

    await import_script.execute(
        Namespace(
            batch_dir=tmp_path,
            batch_id=batch,
            question_id=None,
            existing_only=False,
            overwrite_ai=True,
            apply=True,
            database="questionbank_test",
        )
    )
    r2 = json.loads((folder / f"{qid}.json").read_text(encoding="utf-8"))
    assert r2["status"] == "已入库并回读"
    assert r2["overwritten"] is True
    assert r2["textbook_status"] == "replaced"
    assert r2["textbook_revision"] == 2
    history_file = folder / "history" / f"{qid}-{r2['processing_run_id']}-2.json"
    assert history_file.is_file()
    assert json.loads(history_file.read_text(encoding="utf-8"))["overwritten"] is True

    # 3) 再次重放，history 仍保留首次 overwritten 证据
    await import_script.execute(
        Namespace(
            batch_dir=tmp_path,
            batch_id=batch,
            question_id=None,
            existing_only=False,
            overwrite_ai=True,
            apply=True,
            database="questionbank_test",
        )
    )
    r3 = json.loads((folder / f"{qid}.json").read_text(encoding="utf-8"))
    assert r3["reused"] is True
    assert r3["overwritten"] is False
    assert r3["textbook_status"] == "reused"
    assert json.loads(history_file.read_text(encoding="utf-8"))["overwritten"] is True

    # 4) --existing-only 从独立回执识别复用（receipts 仍为 待入库）
    await import_script.execute(
        Namespace(
            batch_dir=tmp_path,
            batch_id=batch,
            question_id=None,
            existing_only=True,
            overwrite_ai=False,
            apply=True,
            database="questionbank_test",
        )
    )
    r4 = json.loads((folder / f"{qid}.json").read_text(encoding="utf-8"))
    assert r4["status"] == "已入库并回读"
    assert r4["reused"] is True
    assert not (tmp_path / "bank-receipts").exists()


async def test_save_offline_overwrite_ai_rejects_and_rolls_back_when_reused_textbook_evidence_missing_in_new_answer(
    db_session,
):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆满足条件，求参数。",
        answer_text=None,
        solution_text=None,
    )
    b1 = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    c1 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    c1["final_answer"]["text"] = "旧AI答案唯一标识"
    a1 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    t1 = _make_textbook(
        question, node_id=ELLIPSE_NODE, evidence="旧AI答案唯一标识", evidence_field="answer_text", revision=0
    )

    await save_offline(db_session, binding=b1, card=c1, analysis=a1, textbook=t1, source="offline-v1")
    await db_session.commit()
    await db_session.refresh(question)

    b2 = await _make_binding(
        db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric, association_revision=1
    )
    c2 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    c2["final_answer"]["text"] = "新AI答案"
    a2 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    t2_same = _make_textbook(
        question, node_id=ELLIPSE_NODE, evidence="旧AI答案唯一标识", evidence_field="answer_text", revision=1
    )

    with pytest.raises(MetadataRunFailure) as exc:
        await save_offline(
            db_session, binding=b2, card=c2, analysis=a2, textbook=t2_same, source="offline-v2", overwrite_ai=True
        )
    assert exc.value.error_code == "offline_conflict"
    await db_session.rollback()
    await db_session.refresh(question)

    assert question.answer_text == "旧AI答案唯一标识"
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 1
    assert await db_session.scalar(select(func.count()).select_from(QuestionTextbookRevision)) == 1


async def test_import_script_submit_post_commit_verify_mismatch_returns_pending_check(db_session, monkeypatch):
    monkeypatch.setattr(import_script, "AsyncSessionLocal", TestSessionLocal)
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session, stem_text="已知椭圆方程，求离心率。")
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    data = {
        "binding": binding,
        "card": _make_card(),
        "supplement": {"analysis": _make_analysis(), "textbook": _make_textbook(question)},
        "issues": [],
    }

    real_verify = import_script.verify
    calls = 0

    async def flaky_post_commit_verify(db, d, receipt):
        nonlocal calls
        calls += 1
        if calls == 1:
            return await real_verify(db, d, receipt)
        raise ValueError("独立回读校验不符")

    monkeypatch.setattr(import_script, "verify", flaky_post_commit_verify)
    res = await import_script.submit(data, existing_only=False)
    assert res["status"] == "已提交待核对"
    assert "独立回读校验不符" in res["reason"]


async def test_save_offline_overwrite_ai_refreshes_nonnull_model_projections_and_keeps_history(db_session):
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(
        db_session,
        stem_text="已知椭圆与集合条件，求参数。",
        answer_text=None,
        solution_text=None,
    )
    b1 = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    c1 = _make_card(step_evidence_type="derived", step_evidence_refs=["stem"])
    a1 = _make_analysis(step_evidence_type="derived", step_evidence_refs=["stem"])
    res1 = await save_offline(db_session, binding=b1, card=c1, analysis=a1, textbook=None, source="offline-v1")
    await db_session.flush()
    # 模拟旧 model 当前投影已非空且未人工确认
    question.knowledge_points = {"entries": [{"stable_id": KNOWLEDGE_ID, "name": "集合的概念"}]}
    question.difficulty_label = "简单"
    question.difficulty_rubric_id = rubric.id
    await db_session.commit()
    await db_session.refresh(question)

    # 保持解答正文与 card 不变，仅变更分析（知识点、难度、课程范围）
    new_scope = "hs_required_plus_selective"
    new_knowledge = "hs.set_logic.set"
    b2 = await _make_binding(
        db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric, scope=new_scope
    )
    a2 = _make_analysis(scope=new_scope, step_evidence_type="derived", step_evidence_refs=["stem"])
    a2["knowledge"][0]["stable_id"] = new_knowledge
    for key in ("knowledge", "computation", "thinking"):
        a2["difficulty"][key]["level"] = "L3"

    res2 = await save_offline(
        db_session, binding=b2, card=c1, analysis=a2, textbook=None, source="offline-v2", overwrite_ai=True
    )
    await db_session.commit()
    await db_session.refresh(question)

    assert res2["overwritten"] is True
    assert res2["previous_processing_run_id"] == res1["processing_run_id"]
    assert res2["previous_metadata_run_id"] == res1["metadata_run_id"]
    assert str(question.current_knowledge_assessment_id) == res2["assessment_id"]
    assert str(question.current_difficulty_assessment_id) == res2["assessment_id"]
    assert question.difficulty_label == matrix_label("L3", "L3", "L3")
    assert question.difficulty_rubric_id == rubric.id
    assert question.knowledge_points is not None
    assert any(
        entry.get("stable_id") == new_knowledge
        for entry in (question.knowledge_points.get("items") or question.knowledge_points.get("entries") or [])
    )
    assert await db_session.scalar(select(func.count()).select_from(QuestionProcessingRun)) == 2
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 2
    assert await db_session.scalar(select(func.count()).select_from(QuestionMetadataAssessment)) == 2


async def test_import_script_submit_post_commit_sqlalchemy_error_hides_sql_and_keeps_run_id(db_session, monkeypatch):
    monkeypatch.setattr(import_script, "AsyncSessionLocal", TestSessionLocal)
    taxonomy, rubric = await _seed_catalogs(db_session)
    paper, question = await _seed_question(db_session, stem_text="已知椭圆方程，求离心率。")
    binding = await _make_binding(db_session, paper=paper, question=question, taxonomy=taxonomy, rubric=rubric)
    data = {
        "binding": binding,
        "card": _make_card(),
        "supplement": {"analysis": _make_analysis(), "textbook": _make_textbook(question)},
        "issues": [],
    }

    real_verify = import_script.verify
    calls = 0

    async def sql_error_post_commit_verify(db, d, receipt):
        nonlocal calls
        calls += 1
        if calls == 1:
            return await real_verify(db, d, receipt)
        raise OperationalError("SELECT * FROM questions WHERE secret_sql=1", {}, Exception("connection lost"))

    monkeypatch.setattr(import_script, "verify", sql_error_post_commit_verify)
    res = await import_script.submit(data, existing_only=False)
    assert res["status"] == "已提交待核对"
    assert res["reason"] == "OperationalError"
    assert "SELECT" not in res["reason"] and "secret_sql" not in res["reason"]
    assert uuid.UUID(res["processing_run_id"])
    assert uuid.UUID(res["metadata_run_id"])
