"""B2 元数据应用层：快照语义、人工替换、legacy 兼容写入与读取视图。

复用 test_question_metadata_concurrency 的测试数据构造函数，全部落在 questionbank_test。
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.question_metadata import (
    QuestionMetadataAssessment,
    QuestionMetadataDecision,
)
from app.services.metadata import budget, jobs, queries
from app.services.metadata.application import apply_decision, mark_metadata_stale, save_model_assessment
from app.services.metadata.catalog import load_rubric_seed
from app.services.metadata.snapshot import build_question_snapshot
from app.services.questions.editing import update_question
from app.utils.errors import BusinessError, ErrorCode
from tests.test_question_metadata_concurrency import (
    KNOWLEDGE_ENTRY,
    OPERATOR,
    OTHER_SCOPE,
    SCOPE,
    claimed_run,
    dimension_levels,
    enable_metadata,
    make_question,
    seed_rubric,
    seed_taxonomy,
    start_run,
)

SECOND_ENTRY = {
    "stable_id": "hs.method.substitution",
    "category": "method",
    "role": "auxiliary",
    "evidence": [{"type": "derived", "ref": "solution"}],
}


async def test_snapshot_hash_ignores_version_and_metadata_pointers(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)

    before = await build_question_snapshot(db_session, question, course_scope=SCOPE)
    run, claim = await claimed_run(db_session, question)
    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=question.version,
        assessment_id=saved.assessment.id,
    )
    # 元数据确认递增了题目版本，但快照只取决于内容与课程范围。
    assert question.version > run.question_version
    after = await build_question_snapshot(db_session, question, course_scope=SCOPE)
    assert after.input_hash == before.input_hash
    assert after.payload["question_id"] == str(question.id)

    await update_question(
        db_session,
        question=question,
        values={"solution_text": "改过的解析"},
        identity=OPERATOR,
    )
    changed = await build_question_snapshot(db_session, question, course_scope=SCOPE)
    assert changed.input_hash != before.input_hash
    other_scope = await build_question_snapshot(
        db_session, question, course_scope=OTHER_SCOPE
    )
    assert other_scope.input_hash != changed.input_hash
    assert other_scope.payload["course_scope"] == OTHER_SCOPE


async def test_model_result_with_changed_input_is_not_adopted(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)

    await update_question(
        db_session,
        question=question,
        values={"stem_text": "分析之后题干被改过"},
        identity=OPERATOR,
    )
    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    # 过期任务保存历史结果，但不得更新当前指针。
    assert saved.stale is True and saved.adopted is False
    assert question.current_knowledge_assessment_id is None
    assert question.knowledge_applicability == "stale"
    history = await queries.assessment_history(db_session, question.id)
    assert len(history) == 1 and history[0]["id"] == saved.assessment.id


async def test_replace_knowledge_writes_fixed_projection_and_validates_ids(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)
    await start_run(db_session, question)

    result = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="replace",
        question_version=question.version,
        reason="按目录修正",
        knowledge_entries=[KNOWLEDGE_ENTRY, SECOND_ENTRY],
    )
    assert result.review_status == "confirmed"
    assert result.decision.action == "replace"
    assert result.decision.reason == "按目录修正"
    assessment = result.assessment
    assert assessment.source == "manual" and assessment.run_id is None
    assert assessment.input_hash is not None
    assert assessment.taxonomy_version_id == taxonomy.id

    projection = question.knowledge_points
    assert projection["schema_version"] == 1
    assert projection["taxonomy_version"] == taxonomy.version_key
    assert projection["assessment_id"] == str(assessment.id)
    assert projection["source"] == "manual"
    assert [entry["stable_id"] for entry in projection["entries"]] == [
        "hs.function.definition",
        "hs.method.substitution",
    ]
    # 类别以已发布目录为准，而不是请求里的自由文本。
    assert projection["entries"][1]["category"] == "method"
    assert projection["entries"][0]["role"] == "core"

    invalid_entries = (
        [{"stable_id": "hs.does_not_exist", "role": "core"}],
        [{"stable_id": "hs.function.definition", "category": "method", "role": "core"}],
        [{"stable_id": "hs.function.definition", "role": "unknown_role"}],
        [{"stable_id": "hs.method.substitution", "role": "auxiliary"}],
    )
    for entries in invalid_entries:
        with pytest.raises(BusinessError) as caught:
            await apply_decision(
                db_session,
                question=question,
                identity=OPERATOR,
                dimension="knowledge",
                action="replace",
                question_version=question.version,
                reason="重试",
                knowledge_entries=entries,
            )
        assert caught.value.code is ErrorCode.METADATA_CATALOG_INVALID

    with pytest.raises(BusinessError) as caught:
        await apply_decision(
            db_session,
            question=question,
            identity=OPERATOR,
            dimension="knowledge",
            action="replace",
            question_version=question.version,
            knowledge_entries=[KNOWLEDGE_ENTRY],
        )
    assert caught.value.code is ErrorCode.VALIDATION_ERROR  # 替换必须给出理由


async def test_replace_difficulty_recomputes_without_label_when_uncalibrated(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    rubric = await seed_rubric(db_session)
    question = await make_question(db_session)
    await start_run(db_session, question)

    result = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="difficulty",
        action="replace",
        question_version=question.version,
        reason="按八维细则修正",
        difficulty_levels=dimension_levels("L2"),
    )
    assessment = result.assessment
    assert assessment.source == "manual"
    assert assessment.calibration_status == "uncalibrated"
    assert assessment.difficulty_total_score == Decimal(50)
    assert assessment.difficulty_final_score == 50
    assert assessment.difficulty_label is None
    assert assessment.rubric_version_id == rubric.id
    assert {
        item["level"] for item in assessment.computed_result["difficulty"]["dimensions"]
    } == {"L2"}
    # 后端重算的分数写进兼容投影，未校准规则不产出正式标签。
    assert question.difficulty_score == 50
    assert question.difficulty_label is None
    assert question.difficulty_rubric_id == rubric.id

    # uncertain 维度不产生总分，也不写整数投影。
    levels = dimension_levels("L2")
    levels["reasoning_depth"] = {"uncertain": True, "evidence_ref": "solution"}
    second = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="difficulty",
        action="replace",
        question_version=question.version,
        reason="复核后仍有不确定项",
        difficulty_levels=levels,
    )
    assert second.assessment.difficulty_total_score is None
    assert second.assessment.difficulty_final_score is None
    assert question.difficulty_score is None
    assert question.difficulty_label is None


async def test_legacy_patch_write_creates_record_and_is_rejected_after_confirm(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)

    _, vector_changed = await update_question(
        db_session,
        question=question,
        values={
            "knowledge_points": [{"tag": "旧标签"}],
            "difficulty_score": 5,
            "difficulty_label": "易",
        },
        identity=OPERATOR,
    )
    assert vector_changed is False
    # 旧字段仍可写入并保留请求值，但只落成 legacy 记录，不标 confirmed。
    assert question.knowledge_points == [{"tag": "旧标签"}]
    assert question.difficulty_score == 5
    assert question.difficulty_label == "易"
    assert question.knowledge_review_status == "needs_review"
    assert question.difficulty_review_status == "needs_review"
    assert question.difficulty_rubric_id is None
    legacy = await db_session.scalar(
        select(QuestionMetadataAssessment).where(
            QuestionMetadataAssessment.question_id == question.id,
            QuestionMetadataAssessment.source == "legacy",
        )
    )
    assert legacy is not None
    assert legacy.knowledge_result == [{"tag": "旧标签"}]
    assert legacy.difficulty_final_score == 5
    assert question.current_knowledge_assessment_id == legacy.id

    # legacy 记录不能直接确认，必须按目录修正。
    with pytest.raises(BusinessError) as caught:
        await apply_decision(
            db_session,
            question=question,
            identity=OPERATOR,
            dimension="knowledge",
            action="confirm",
            question_version=question.version,
            assessment_id=legacy.id,
        )
    assert caught.value.code is ErrorCode.METADATA_LEGACY_WRITE_REJECTED

    # 该维度人工确认后，旧字段写入被整体拒绝，且不留下部分写入。
    run = await start_run(db_session, question)
    claim = await jobs.claim_run(db_session, worker_id="worker-1", run_id=run.id)
    assert claim is not None
    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=question.version,
        assessment_id=saved.assessment.id,
    )
    original_stem = question.stem_text
    with pytest.raises(BusinessError) as caught:
        await update_question(
            db_session,
            question=question,
            values={"knowledge_points": [{"tag": "再改"}], "stem_text": "不该被写入"},
            identity=OPERATOR,
        )
    assert caught.value.code is ErrorCode.METADATA_LEGACY_WRITE_REJECTED
    assert question.stem_text == original_stem
    assert question.knowledge_points["entries"][0]["stable_id"] == "hs.function.definition"


async def test_solution_change_invalidates_only_assessments_with_verifiable_input(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session, difficulty_score=7)
    run, _ = await claimed_run(db_session, question)
    saved = await save_model_assessment(
        db_session, run=run, knowledge_result={"entries": [KNOWLEDGE_ENTRY]}, taxonomy_version_id=taxonomy.id,
    )
    question.solution_text = "新增一份详细解析"
    await db_session.flush()
    affected = await mark_metadata_stale(
        db_session, question=question, reason="generated_solution_changed", verified_only=True,
    )
    assert affected == ("knowledge",)
    assert question.current_knowledge_assessment_id == saved.assessment.id
    assert question.knowledge_applicability == "stale"
    assert question.difficulty_score == 7
    assert question.current_difficulty_assessment_id is None


@pytest.mark.parametrize("legacy_pointer", [False, True])
async def test_independent_suggestions_do_not_take_ownership_of_legacy_projections(
    monkeypatch, db_session, legacy_pointer,
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    rubric = await seed_rubric(db_session)
    old = {"knowledge_points": [{"tag": "原有标签"}], "difficulty_score": 7}
    question = await make_question(db_session, **({} if legacy_pointer else old))
    if legacy_pointer:
        await update_question(db_session, question=question, values=old.copy(), identity=OPERATOR)
    previous = (question.current_knowledge_assessment_id, question.current_difficulty_assessment_id)
    run, _ = await claimed_run(db_session, question)
    saved = await save_model_assessment(
        db_session, run=run, knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L2"), rubric=load_rubric_seed(),
        rubric_version_id=rubric.id, taxonomy_version_id=taxonomy.id,
    )
    run.status = "succeeded"
    await db_session.flush()
    view = await queries.question_metadata_view(db_session, question.id)
    for state in view["dimensions"].values():
        assert state["latest_suggestion"]["id"] == saved.assessment.id
        assert not state["stale"]
    assert (question.current_knowledge_assessment_id, question.current_difficulty_assessment_id) == previous
    question.solution_text = "补充完整解答，原建议已过期"
    await db_session.flush()
    assert await mark_metadata_stale(
        db_session, question=question, reason="generated_solution_changed", verified_only=True,
    ) == ()
    view = await queries.question_metadata_view(db_session, question.id)
    for state in view["dimensions"].values():
        assert state["stale"] and not state["fresh_suggestion"]
    assert question.knowledge_points == old["knowledge_points"]
    assert question.difficulty_score == 7
    assert view["projection"]["difficulty_score"] == 7
    assert view["projection"]["knowledge_points"] == old["knowledge_points"]


async def test_stale_legacy_projection_is_preserved_before_clear(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    question = await make_question(
        db_session,
        knowledge_points=[{"tag": "历史标签"}],
        difficulty_score=7,
        difficulty_label="中",
    )
    await start_run(db_session, question)

    await update_question(
        db_session,
        question=question,
        values={"stem_text": "内容变了"},
        identity=OPERATOR,
    )
    assert question.knowledge_applicability == "stale"
    assert question.difficulty_applicability == "stale"
    assert question.knowledge_points is None
    assert question.difficulty_score is None
    assert question.difficulty_label is None
    legacy = (
        await db_session.scalars(
            select(QuestionMetadataAssessment).where(
                QuestionMetadataAssessment.question_id == question.id,
                QuestionMetadataAssessment.source == "legacy",
            )
        )
    ).all()
    assert len(legacy) == 1
    assert legacy[0].knowledge_result == [{"tag": "历史标签"}]
    assert legacy[0].difficulty_final_score == 7
    assert legacy[0].difficulty_label == "中"
    assert question.current_knowledge_assessment_id == legacy[0].id
    assert question.current_difficulty_assessment_id == legacy[0].id

    # 再改一次不会重复生成 legacy 记录。
    await update_question(
        db_session,
        question=question,
        values={"stem_text": "又变了"},
        identity=OPERATOR,
    )
    assert len(await queries.assessment_history(db_session, question.id)) == 1


async def test_skip_keeps_projection_and_marks_skipped(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)
    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )

    result = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="skip",
        question_version=question.version,
        assessment_id=saved.assessment.id,
        reason="本轮不采用",
    )
    assert result.review_status == "skipped"
    assert question.knowledge_review_status == "skipped"
    assert question.knowledge_points is not None
    assert question.knowledge_points["source"] == "model"
    assert question.current_knowledge_assessment_id == saved.assessment.id
    assert (
        await db_session.scalar(
            select(QuestionMetadataDecision).where(
                QuestionMetadataDecision.question_id == question.id
            )
        )
    ).action == "skip"


async def test_metadata_view_reports_applicability_and_run(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)

    empty = await queries.question_metadata_view(db_session, question.id)
    assert empty["analysis_enabled"] is True
    assert empty["has_metadata"] is False and empty["legacy"] is False
    assert empty["latest_run"] is None
    assert empty["dimensions"]["knowledge"]["applicability"] is None

    run, claim = await claimed_run(db_session, question)
    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    view = await queries.question_metadata_view(db_session, question.id)
    assert view["latest_run"]["status"] == "running"
    assert view["latest_run"]["course_scope"] == SCOPE
    assert view["dimensions"]["knowledge"]["review_status"] == "suggested"
    assert view["dimensions"]["knowledge"]["applicability"] == "current"
    assert view["dimensions"]["knowledge"]["legacy"] is False
    assert (
        view["dimensions"]["knowledge"]["current_assessment"]["id"]
        == saved.assessment.id
    )
    assert (
        view["dimensions"]["knowledge"]["entries"][0]["stable_id"]
        == "hs.function.definition"
    )
    # 有效模型结果直接写正式投影，stale 后也不再返回旧投影。
    assert view["projection"]["knowledge_points"] is not None
    assert view["projection"]["knowledge_points"]["source"] == "model"

    await update_question(
        db_session,
        question=question,
        values={"stem_text": "换成另一道题"},
        identity=OPERATOR,
    )
    stale_view = await queries.question_metadata_view(db_session, question.id)
    assert stale_view["dimensions"]["knowledge"]["stale"] is True
    assert stale_view["dimensions"]["knowledge"]["applicability"] == "stale"
    assert "knowledge_points" not in stale_view["projection"]
    assert (
        len(await queries.assessment_history(db_session, question.id)) == 1
    )
    assert await queries.question_metadata_view(db_session, uuid.uuid4()) is None


async def test_run_creation_validates_scope_and_question(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    physics = await make_question(db_session, subject="物理")
    with pytest.raises(BusinessError) as caught:
        await jobs.create_run(
            db_session,
            question=physics,
            question_version=physics.version,
            course_scope=SCOPE,
            idempotency_key=uuid.uuid4().hex,
        )
    assert caught.value.code is ErrorCode.METADATA_SCOPE_UNSUPPORTED

    junior = await make_question(db_session, stage="初中")
    with pytest.raises(BusinessError) as caught:
        await jobs.create_run(
            db_session,
            question=junior,
            question_version=junior.version,
            course_scope=SCOPE,
            idempotency_key=uuid.uuid4().hex,
        )
    assert caught.value.code is ErrorCode.METADATA_SCOPE_UNSUPPORTED

    question = await make_question(db_session)
    with pytest.raises(BusinessError) as caught:
        await jobs.create_run(
            db_session,
            question=question,
            question_version=question.version,
            course_scope="hs_unknown",
            idempotency_key=uuid.uuid4().hex,
        )
    assert caught.value.code is ErrorCode.METADATA_SCOPE_UNSUPPORTED

    with pytest.raises(BusinessError) as caught:
        await jobs.create_run(
            db_session,
            question=question,
            question_version=question.version + 5,
            course_scope=SCOPE,
            idempotency_key=uuid.uuid4().hex,
        )
    assert caught.value.code is ErrorCode.VERSION_CONFLICT


async def test_feature_switch_blocks_new_runs(db_session):
    question = await make_question(db_session)
    assert (await queries.question_metadata_view(db_session, question.id))["analysis_enabled"] is False
    with pytest.raises(BusinessError) as caught:
        await jobs.create_run(
            db_session,
            question=question,
            question_version=question.version,
            course_scope=SCOPE,
            idempotency_key=uuid.uuid4().hex,
        )
    assert caught.value.code is ErrorCode.METADATA_CONFIG_DISABLED
    assert await budget.expire_stale_reservations(db_session) == 0


async def test_scope_change_invalidates_confirmed_result_and_late_old_scope_run(
    monkeypatch, db_session
):
    """课程范围变化即失效：旧范围确认结果不再有效，旧范围在途结果不得改写指针。"""

    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)
    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
        evidence={"steps": [{"id": "step-1", "action": "代入"}]},
    )
    await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=question.version,
        assessment_id=saved.assessment.id,
    )
    assert question.knowledge_applicability == "current"
    assert question.knowledge_points["entries"][0]["stable_id"] == "hs.function.definition"

    # 换课程范围：旧范围的确认结果在同一事务里失效，投影清空，历史确认记录保留。
    await start_run(db_session, question, scope=OTHER_SCOPE)
    assert question.knowledge_applicability == "stale"
    assert question.knowledge_points is None
    assert question.knowledge_review_status == "confirmed"
    view = await queries.question_metadata_view(db_session, question.id)
    assert view["dimensions"]["knowledge"]["stale"] is True
    assert "knowledge_points" not in view["projection"]
    assert len(await queries.decision_history(db_session, question.id)) == 1
    assert len(await queries.assessment_history(db_session, question.id)) == 1

    # 旧范围的在途任务迟到返回：只记历史，不得把结果重新写成 current。
    late = await save_model_assessment(
        db_session,
        run=run,
        generation=claim.generation,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    assert late.scope_superseded is True
    assert late.adopted is False
    assert question.knowledge_applicability == "stale"
    assert question.knowledge_points is None
    assert question.current_knowledge_assessment_id == saved.assessment.id


async def test_replace_knowledge_rejects_unresolvable_evidence(monkeypatch, db_session):
    """人工替换的证据必须可解析：无效引用一律拒绝，且不写任何部分结果。"""

    enable_metadata(monkeypatch)
    await seed_taxonomy(db_session)
    question = await make_question(db_session)
    await start_run(db_session, question)

    def entries(evidence):
        return [
            {
                "stable_id": "hs.function.definition",
                "category": "knowledge",
                "role": "core",
                "evidence": evidence,
            }
        ]

    invalid = (
        [{"type": "source", "ref": "figure:9999"}],
        [{"type": "source", "ref": "step-1"}],
        [{"type": "source", "ref": "stem", "extra": 1}],
        [{"type": "guess", "ref": "stem"}],
        ["stem"],
    )
    for evidence in invalid:
        with pytest.raises(BusinessError) as caught:
            await apply_decision(
                db_session,
                question=question,
                identity=OPERATOR,
                dimension="knowledge",
                action="replace",
                question_version=question.version,
                reason="按目录修正",
                knowledge_entries=entries(evidence),
            )
        assert caught.value.code is ErrorCode.METADATA_CATALOG_INVALID
    assert question.knowledge_points is None
    assert question.knowledge_review_status is None
    assert (
        await db_session.scalar(
            select(func.count(QuestionMetadataAssessment.id)).where(
                QuestionMetadataAssessment.question_id == question.id
            )
        )
        == 0
    )
    assert await db_session.scalar(select(func.count(QuestionMetadataDecision.id))) == 0

    result = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="replace",
        question_version=question.version,
        reason="按目录修正",
        knowledge_entries=entries([{"ref": "stem"}, {"type": "derived", "ref": "solution"}]),
    )
    assert result.assessment.knowledge_result["entries"][0]["evidence"] == [
        {"type": "source", "ref": "stem"},
        {"type": "derived", "ref": "solution"},
    ]


async def test_replace_difficulty_validates_evidence_against_parent_steps(
    monkeypatch, db_session
):
    """难度替换的证据引用只能指向当前快照或合法父评估的步骤。"""

    enable_metadata(monkeypatch)
    await seed_rubric(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)
    parent = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        evidence={
            "steps": [
                {"id": "step-1", "action": "代入"},
                {"id": "step-2", "action": "化简"},
            ]
        },
    )

    async def replace(levels):
        return await apply_decision(
            db_session,
            question=question,
            identity=OPERATOR,
            dimension="difficulty",
            action="replace",
            question_version=question.version,
            reason="按八维细则修正",
            assessment_id=parent.assessment.id,
            difficulty_levels=levels,
        )

    unknown_ref = dimension_levels("L2")
    unknown_ref["reasoning_depth"] = {"level": "L2", "evidence_ref": "figure:9"}
    with pytest.raises(BusinessError) as caught:
        await replace(unknown_ref)
    assert caught.value.code is ErrorCode.METADATA_CATALOG_INVALID

    unknown_step = dimension_levels("L2")
    unknown_step["reasoning_depth"] = {"level": "L2", "evidence_ref": "step-9"}
    with pytest.raises(BusinessError) as caught:
        await replace(unknown_step)
    assert caught.value.code is ErrorCode.METADATA_CATALOG_INVALID

    bad_type = dimension_levels("L2")
    bad_type["reasoning_depth"] = {
        "level": "L2",
        "evidence_type": "guess",
        "evidence_ref": "step-1",
    }
    with pytest.raises(BusinessError) as caught:
        await replace(bad_type)
    assert caught.value.code is ErrorCode.METADATA_CATALOG_INVALID
    assert question.difficulty_score is None

    good = dimension_levels("L2")
    good["reasoning_depth"] = {
        "level": "L2",
        "evidence_type": "derived",
        "evidence_ref": "step-2",
    }
    result = await replace(good)
    assert result.assessment.difficulty_final_score == 50
    assert question.difficulty_score == 50


async def test_first_run_keeps_unscoped_legacy_projection(monkeypatch, db_session):
    """没有可比课程范围的存量投影，不在发起首次分析时被清空（计划 §3.3）。"""

    enable_metadata(monkeypatch)
    question = await make_question(
        db_session, knowledge_points=[{"tag": "历史标签"}], difficulty_score=7
    )
    await start_run(db_session, question)

    assert question.knowledge_points == [{"tag": "历史标签"}]
    assert question.difficulty_score == 7
    assert question.knowledge_applicability is None
