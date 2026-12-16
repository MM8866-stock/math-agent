"""B2 元数据状态服务：重复投递、代次、租约、预算与人工决策契约。

全部使用 conftest 的 questionbank_test 专用库；PostgreSQL 不可达时的 skip 不算通过。
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    DifficultyDimension,
    DifficultyRubric,
    Question,
    QuestionQuality,
    QuestionType,
)
from app.models.question_metadata import (
    MetadataCallReservation,
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    QuestionMetadataAssessment,
    QuestionMetadataDecision,
    QuestionMetadataRun,
)
from app.services.metadata import budget, jobs
from app.services.metadata.application import (
    apply_decision,
    save_model_assessment,
)
from app.services.metadata.catalog import load_rubric_seed
from app.services.questions.editing import update_question
from app.utils.errors import BusinessError, ErrorCode

SCOPE = "hs_required"
OTHER_SCOPE = "hs_required_plus_selective"
OPERATOR = Identity(
    user_id=uuid.UUID("00000000-0000-0000-0000-0000000000aa"),
    role=UserRole.admin,
)
KNOWLEDGE_ENTRY = {
    "stable_id": "hs.function.definition",
    "category": "knowledge",
    "role": "core",
    "evidence": [{"type": "source", "ref": "stem"}],
}


def enable_metadata(monkeypatch) -> None:
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", True)


def now() -> datetime:
    return datetime.now(timezone.utc)


def in_past(seconds: int = 60) -> datetime:
    return now() - timedelta(seconds=seconds)


async def make_question(db, *, subject="math", stage="高一", **values) -> Question:
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="设函数 f(x)=x^2，求 f(1)。",
        answer_text="1",
        solution_text="代入即可。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject=subject,
        stage=stage,
        quality_status=QuestionQuality.active,
        **values,
    )
    db.add(question)
    await db.flush()
    return question


async def seed_taxonomy(db, *, status="published") -> MetadataTaxonomyVersion:
    version = MetadataTaxonomyVersion(
        version_key=f"hs_math_{uuid.uuid4().hex[:8]}",
        subject="math",
        title="高中数学目录（测试）",
        status=status,
        course_scopes=[SCOPE, OTHER_SCOPE],
        source_manifest={"title": "测试目录", "version": "v1", "fetched_at": "2026-10-05"},
        content_hash="a" * 64,
        published_at=now() if status == "published" else None,
    )
    db.add(version)
    await db.flush()
    entries = (
        ("hs.function.definition", "knowledge", "函数定义"),
        ("hs.function.domain", "knowledge", "定义域"),
        ("hs.method.substitution", "method", "换元法"),
        ("hs.pitfall.domain", "pitfall", "忽略定义域"),
    )
    for stable_id, category, name in entries:
        db.add(
            MetadataTaxonomyEntry(
                taxonomy_version_id=version.id,
                stable_id=stable_id,
                name=name,
                category=category,
                course_scope=SCOPE,
                aliases=[],
                source_refs=["test"],
                description=name,
                sort_order=0,
            )
        )
    await db.flush()
    return version


async def seed_rubric(
    db, *, calibration_status="uncalibrated", is_published=True
) -> DifficultyRubric:
    seed = load_rubric_seed()
    rubric = DifficultyRubric(
        subject="math",
        name=seed.name,
        version=f"{seed.version_key}_{uuid.uuid4().hex[:6]}",
        total_score=seed.total_score,
        is_active=False,
        version_key=f"{seed.version_key}_{uuid.uuid4().hex[:6]}",
        calibration_status=calibration_status,
        grade_mapping_status=seed.grade_mapping_status,
        is_published=is_published,
        published_at=now() if is_published else None,
        content_hash=seed.content_hash,
        source_manifest=seed.source_manifest,
    )
    db.add(rubric)
    await db.flush()
    for dimension in seed.dimensions:
        db.add(
            DifficultyDimension(
                rubric_id=rubric.id,
                key=dimension.key,
                name=dimension.name,
                max_score=int(dimension.max_score),
                sort_order=dimension.sort_order,
            )
        )
    await db.flush()
    return rubric


def dimension_levels(level: str = "L2") -> dict:
    return {dimension.key: {"level": level} for dimension in load_rubric_seed().dimensions}


async def start_run(db, question, *, key=None, scope=SCOPE) -> QuestionMetadataRun:
    run, reused = await jobs.create_run(
        db,
        question=question,
        question_version=question.version,
        course_scope=scope,
        idempotency_key=key or uuid.uuid4().hex,
        requested_by=OPERATOR.user_id,
    )
    assert reused is False
    return run


async def claimed_run(db, question, *, worker="worker-1", key=None):
    run = await start_run(db, question, key=key)
    claim = await jobs.claim_run(db, worker_id=worker, run_id=run.id)
    assert claim is not None
    return run, claim


def test_metadata_run_status_is_terminal_after_finish():
    assert set(jobs.TERMINAL_RUN_STATUSES) == {"succeeded", "failed", "cancelled"}


async def test_repeat_dispatch_does_not_double_claim(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run = await start_run(db_session, question)

    first = await jobs.claim_run(db_session, worker_id="worker-1", run_id=run.id)
    assert first is not None and first.generation == 1

    # 重复投递不能再次领取同一条 run。
    assert await jobs.claim_run(db_session, worker_id="worker-1", run_id=run.id) is None

    # 同题同输入范围存在活跃任务时复用，不产生第二份执行。
    same, reused = await jobs.create_run(
        db_session,
        question=question,
        question_version=question.version,
        course_scope=SCOPE,
        idempotency_key=uuid.uuid4().hex,
    )
    assert reused is True and same.id == run.id

    # 同幂等键同内容复用。
    again, reused_again = await jobs.create_run(
        db_session,
        question=question,
        question_version=question.version,
        course_scope=SCOPE,
        idempotency_key=run.idempotency_key,
    )
    assert reused_again is True and again.id == run.id

    # 同幂等键不同内容报冲突。
    with pytest.raises(BusinessError) as caught:
        await jobs.create_run(
            db_session,
            question=question,
            question_version=question.version,
            course_scope=OTHER_SCOPE,
            idempotency_key=run.idempotency_key,
        )
    assert caught.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


async def test_claim_generation_lease_and_deadline(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run = await start_run(db_session, question)

    first = await jobs.claim_run(db_session, worker_id="worker-1", run_id=run.id)
    assert first is not None and first.resumed is False and first.generation == 1

    # 租约到期后对账可见，并可被重新领取。
    run.lease_expires_at = in_past()
    await db_session.flush()
    expired = await jobs.expired_lease_runs(db_session)
    assert run.id in {candidate.id for candidate in expired}

    second = await jobs.claim_run(db_session, worker_id="worker-2", run_id=run.id)
    assert second is not None and second.resumed is True and second.generation == 2
    # 首次领取时间与总时限都不因恢复而重置。
    assert second.first_claimed_at == first.first_claimed_at
    assert second.deadline_at == first.deadline_at
    assert (
        second.deadline_at - second.first_claimed_at
    ).total_seconds() == pytest.approx(settings.METADATA_RUN_DEADLINE_SECONDS, abs=2)

    # 旧代次的写入与预约都被拒。
    assert (
        await jobs.finish_run(
            db_session, run_id=run.id, generation=1, status="succeeded"
        )
        is False
    )
    assert (
        await jobs.renew_lease(
            db_session, run_id=run.id, worker_id="worker-1", generation=1
        )
        is False
    )
    with pytest.raises(BusinessError) as caught:
        await budget.reserve_call(
            db_session, run=run, kind="analyze", generation=1
        )
    assert caught.value.code is ErrorCode.METADATA_RESULT_STALE

    # 新代次可以正常续租并终结任务。
    assert (
        await jobs.renew_lease(
            db_session, run_id=run.id, worker_id="worker-2", generation=2
        )
        is True
    )
    assert (
        await jobs.finish_run(
            db_session, run_id=run.id, generation=2, status="succeeded"
        )
        is True
    )
    assert run.status == "succeeded" and run.finished_at is not None


async def test_cancel_is_idempotent_and_blocks_reservations(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run = await start_run(db_session, question)

    cancelled = await jobs.cancel_run(db_session, run_id=run.id)
    assert cancelled.status == "cancelled"
    assert (await jobs.cancel_run(db_session, run_id=run.id)).status == "cancelled"
    assert (
        await jobs.claim_run(db_session, worker_id="worker-1", run_id=run.id) is None
    )
    with pytest.raises(BusinessError) as caught:
        await budget.reserve_call(db_session, run=run, kind="analyze", generation=0)
    assert caught.value.code is ErrorCode.METADATA_RUN_NOT_CANCELLABLE

    # 已完成的任务不可取消。
    finished_run, claim = await claimed_run(db_session, question)
    assert (
        await jobs.finish_run(
            db_session, run_id=finished_run.id, generation=claim.generation, status="succeeded"
        )
        is True
    )
    with pytest.raises(BusinessError) as caught:
        await jobs.cancel_run(db_session, run_id=finished_run.id)
    assert caught.value.code is ErrorCode.METADATA_RUN_NOT_CANCELLABLE


async def test_call_budget_blocks_fifth_reservation_and_unknown_keeps_budget(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)

    reservations = []
    for index in range(settings.METADATA_MAX_CALLS_PER_RUN):
        reservation = await budget.reserve_call(
            db_session, run=run, kind="analyze", generation=claim.generation
        )
        assert reservation is not None and reservation.call_no == index + 1
        reservations.append(reservation)

    state = await budget.budget_state(db_session, run.id)
    assert (state.used_calls, state.remaining_calls) == (4, 0)
    # 第 5 次预约被拒。
    assert (
        await budget.reserve_call(
            db_session, run=run, kind="analyze", generation=claim.generation
        )
        is None
    )

    # unknown 仍然占额度。
    await budget.settle_call(
        db_session, reservations[0], status="unknown", generation=claim.generation
    )
    state = await budget.budget_state(db_session, run.id)
    assert state.used_calls == 4
    assert (
        await budget.reserve_call(
            db_session, run=run, kind="analyze", generation=claim.generation
        )
        is None
    )

    # 只有确认未出站的 released 才释放额度。
    await budget.settle_call(
        db_session, reservations[1], status="released", generation=claim.generation
    )
    state = await budget.budget_state(db_session, run.id)
    assert state.used_calls == 3
    fifth = await budget.reserve_call(
        db_session, run=run, kind="analyze", generation=claim.generation
    )
    assert fifth is not None and fifth.call_no == 5

    # 重复结算幂等，不改变既有结论。
    again = await budget.settle_call(
        db_session, reservations[0], status="released", generation=claim.generation
    )
    assert again.status == "unknown"


async def test_repair_and_review_kinds_are_limited(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)

    repair = await budget.reserve_call(
        db_session, run=run, kind="repair", generation=claim.generation
    )
    assert repair is not None
    assert (
        await budget.reserve_call(
            db_session, run=run, kind="repair", generation=claim.generation
        )
        is None
    )
    # 确认未出站后可以重新修复一次。
    await budget.settle_call(
        db_session, repair, status="released", generation=claim.generation
    )
    assert (
        await budget.reserve_call(
            db_session, run=run, kind="repair", generation=claim.generation
        )
        is not None
    )

    review = await budget.reserve_call(
        db_session, run=run, kind="review", generation=claim.generation
    )
    assert review is not None
    assert (
        await budget.reserve_call(
            db_session, run=run, kind="review", generation=claim.generation
        )
        is None
    )


async def test_expired_reservation_becomes_unknown_and_keeps_budget(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)

    reservation = await budget.reserve_call(
        db_session, run=run, kind="analyze", generation=claim.generation, lease_seconds=-5
    )
    assert reservation is not None and reservation.status == "reserved"

    assert await budget.expire_stale_reservations(db_session, run_id=run.id) == 1
    assert reservation.status == "unknown"
    state = await budget.budget_state(db_session, run.id)
    assert state.used_calls == 1


async def test_global_concurrency_uses_shared_storage(monkeypatch, db_session):
    enable_metadata(monkeypatch)
    questions = [await make_question(db_session) for _ in range(3)]
    runs = [await start_run(db_session, question) for question in questions]

    first = await jobs.claim_run(db_session, worker_id="worker-1", run_id=runs[0].id)
    second = await jobs.claim_run(db_session, worker_id="worker-2", run_id=runs[1].id)
    assert first is not None and second is not None
    # 全局并发上限 2：第三个任务领不到。
    assert await jobs.claim_run(db_session, worker_id="worker-3", run_id=runs[2].id) is None

    # 两个在途调用占满并发额度。
    assert (
        await budget.reserve_call(
            db_session, run=runs[0], kind="analyze", generation=first.generation
        )
        is not None
    )
    assert (
        await budget.reserve_call(
            db_session, run=runs[1], kind="analyze", generation=second.generation
        )
        is not None
    )
    # 旧 worker 的租约过期并不证明上游已停止：runs[0] 与 runs[1] 各持一个在途预约，
    # 达到全局在途上限，因此刚领取的任务仍不能出站。
    runs[1].lease_expires_at = in_past()
    await db_session.flush()
    third = await jobs.claim_run(db_session, worker_id="worker-3", run_id=runs[2].id)
    assert third is not None
    assert (
        await budget.reserve_call(
            db_session, run=runs[2], kind="analyze", generation=third.generation
        )
        is None
    )

    # 旧 worker 的预约租约过期后并发名额才释放，但它的调用预算仍保守记账。
    for reservation in await budget.active_reservation_for_run(db_session, runs[1].id):
        reservation.lease_expires_at = in_past()
    await db_session.flush()
    assert (
        await budget.reserve_call(
            db_session, run=runs[2], kind="analyze", generation=third.generation
        )
        is not None
    )
    assert (await budget.budget_state(db_session, runs[1].id)).used_calls == 1


async def test_confirm_knowledge_then_difficulty_with_same_assessment(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    rubric = await seed_rubric(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)
    seed = load_rubric_seed()

    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L2"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
    )
    # 有效模型结果直接写正式投影，但复核状态保持 suggested，不能冒充 confirmed。
    assert saved.adopted is True and saved.review_status == "suggested"
    assert question.difficulty_score == 50
    assert question.difficulty_review_status == "suggested"
    assert question.knowledge_points["source"] == "model"

    original_version = question.version
    knowledge = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=original_version,
        assessment_id=saved.assessment.id,
    )
    assert knowledge.review_status == "confirmed"
    assert knowledge.question.version == original_version + 1
    assert question.knowledge_applicability == "current"
    projection = question.knowledge_points
    assert projection["schema_version"] == 1
    assert projection["taxonomy_version"] == taxonomy.version_key
    assert projection["entries"][0]["stable_id"] == "hs.function.definition"
    # 确认知识点不应使难度评估失效：同一评估可直接继续确认难度。
    difficulty = await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="difficulty",
        action="confirm",
        question_version=question.version,
        assessment_id=saved.assessment.id,
    )
    assert difficulty.review_status == "confirmed"
    assert question.difficulty_score == 50
    assert question.difficulty_label is None  # 未校准规则不产生正式标签
    assert question.difficulty_rubric_id == rubric.id
    assert (
        await db_session.scalar(
            select(func.count(QuestionMetadataDecision.id)).where(
                QuestionMetadataDecision.question_id == question.id
            )
        )
        == 2
    )


async def test_double_confirm_conflicts(monkeypatch, db_session):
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
    original_version = question.version
    await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=original_version,
        assessment_id=saved.assessment.id,
    )
    # 竞争请求仍带着旧版本号：一个成功、另一个 409。
    with pytest.raises(BusinessError) as caught:
        await apply_decision(
            db_session,
            question=question,
            identity=OPERATOR,
            dimension="knowledge",
            action="confirm",
            question_version=original_version,
            assessment_id=saved.assessment.id,
        )
    assert caught.value.code is ErrorCode.VERSION_CONFLICT


async def test_content_change_marks_stale_and_blocks_old_assessment(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    rubric = await seed_rubric(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)
    seed = load_rubric_seed()

    saved = await save_model_assessment(
        db_session,
        run=run,
        difficulty_levels=dimension_levels("L2"),
        rubric=seed,
        rubric_version_id=rubric.id,
    )
    await apply_decision(
        db_session,
        question=question,
        identity=OPERATOR,
        dimension="difficulty",
        action="confirm",
        question_version=question.version,
        assessment_id=saved.assessment.id,
    )
    assert question.difficulty_score == 50

    await update_question(
        db_session,
        question=question,
        values={"stem_text": "设函数 f(x)=x^3，求 f(1)。"},
        identity=OPERATOR,
    )
    # 内容变化后当前投影不再有效，但历史评估仍可读。
    assert question.difficulty_applicability == "stale"
    assert question.difficulty_score is None
    assert question.difficulty_label is None
    assert (
        await db_session.scalar(
            select(func.count(QuestionMetadataAssessment.id)).where(
                QuestionMetadataAssessment.question_id == question.id
            )
        )
        == 1
    )
    with pytest.raises(BusinessError) as caught:
        await apply_decision(
            db_session,
            question=question,
            identity=OPERATOR,
            dimension="difficulty",
            action="confirm",
            question_version=question.version,
            assessment_id=saved.assessment.id,
        )
    assert caught.value.code is ErrorCode.METADATA_RESULT_STALE


async def test_confirmed_result_is_not_switched_by_new_model_result(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)

    first = await save_model_assessment(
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
        assessment_id=first.assessment.id,
    )
    confirmed_pointer = question.current_knowledge_assessment_id
    assert (
        await jobs.finish_run(
            db_session, run_id=run.id, generation=claim.generation, status="succeeded"
        )
        is True
    )

    second_run = await start_run(db_session, question)
    second_claim = await jobs.claim_run(
        db_session, worker_id="worker-2", run_id=second_run.id
    )
    assert second_claim is not None
    second = await save_model_assessment(
        db_session,
        run=second_run,
        knowledge_result={
            "entries": [
                {
                    "stable_id": "hs.function.domain",
                    "category": "knowledge",
                    "role": "tool",
                    "evidence": [],
                }
            ]
        },
        taxonomy_version_id=taxonomy.id,
    )
    assert second.adopted is False
    assert question.current_knowledge_assessment_id == confirmed_pointer
    assert question.knowledge_review_status == "confirmed"
    assert question.knowledge_points["entries"][0]["stable_id"] == "hs.function.definition"


async def test_deleted_question_terminates_run_without_orphans(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    question = await make_question(db_session)
    run, claim = await claimed_run(db_session, question)
    assessment = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    reservation = await budget.reserve_call(
        db_session, run=run, kind="analyze", generation=claim.generation
    )
    assert reservation is not None
    question_id = question.id

    await db_session.delete(question)
    await db_session.flush()

    for model in (
        QuestionMetadataRun,
        QuestionMetadataAssessment,
        QuestionMetadataDecision,
        MetadataCallReservation,
    ):
        remaining = await db_session.scalar(
            select(func.count(model.id)).where(model.question_id == question_id)
        ) if model is not MetadataCallReservation else await db_session.scalar(
            select(func.count(MetadataCallReservation.id)).where(
                MetadataCallReservation.run_id == run.id
            )
        )
        assert remaining == 0, model.__name__

    # worker 拿不到已删除题目的任务，也不能终结一个不存在的 run。
    assert await jobs.claim_run(db_session, worker_id="worker-2", run_id=run.id) is None
    assert (
        await jobs.finish_run(
            db_session, run_id=run.id, generation=claim.generation, status="failed"
        )
        is False
    )
    assert assessment.assessment.id is not None


@pytest.mark.parametrize("same_key", [False, True])
@pytest.mark.usefixtures("clean_business_tables")
async def test_concurrent_creation_reuses_one_active_run(monkeypatch, db_session, same_key):
    from tests.conftest import TestSessionLocal

    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    question_id, version = question.id, question.version
    await db_session.commit()
    key = uuid.uuid4().hex
    first_created = asyncio.Event()
    second_started = asyncio.Event()
    release = asyncio.Event()

    async def create(index):
        async with TestSessionLocal() as session:
            loaded = await session.get(Question, question_id)
            if index == 1:
                await first_created.wait()
                second_started.set()
            run, reused = await jobs.create_run(
                session, question=loaded, question_version=version, course_scope=SCOPE,
                idempotency_key=key if same_key or index == 0 else uuid.uuid4().hex,
            )
            if index == 0:
                first_created.set()
                await release.wait()
            await session.commit()
            return run.id, reused

    first = asyncio.create_task(create(0))
    second = asyncio.create_task(create(1))
    try:
        # 高负载下调度可能延迟，放宽等待预算；不变量断言保持不变。
        await asyncio.wait_for(second_started.wait(), 15)
        # 首个事务仍未提交，让另一个连接实际竞争同一题目的行锁。
        await asyncio.sleep(0.2)
        assert not second.done(), "第二个请求未被题目行锁挡住"
        release.set()
        results = await asyncio.wait_for(asyncio.gather(first, second), 15)
        assert results[0][0] == results[1][0]
        assert [item[1] for item in results] == [False, True]
        async with TestSessionLocal() as observer:
            assert await observer.scalar(
                select(func.count(QuestionMetadataRun.id)).where(
                    QuestionMetadataRun.question_id == question_id,
                    QuestionMetadataRun.status.in_(jobs.ACTIVE_RUN_STATUSES),
                )
            ) == 1
    finally:
        release.set()
        await asyncio.gather(first, second, return_exceptions=True)
