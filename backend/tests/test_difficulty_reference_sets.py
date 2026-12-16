"""Task 3 参考批次创建/读取验收：真实 questionbank_test 上的服务层行为。

只在本机 ``questionbank_test`` 上运行：模块内 autouse fixture 校验 conftest 实际
使用的 engine 身份，并复用 ``clean_business_tables`` 在用例前后截断业务表。存储
一律使用 ``tmp_path`` 下的独立根，不写共享 STORAGE_ROOT，不触碰应用库、远端库、
模型、worker 或任何服务。

覆盖 Task 3 brief 的 3.1（创建/重放/空集/幂等冲突/20 上限/去重）与 3.5 的
确定性部分（同键并发、源题删除后快照与 PNG 存续、归属 404、DTO 白名单、抓取
失败回滚）。竞态交错（Paper 删除/GC 与创建并发）不在本文件做，留给专门窗口。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity, UserRole
from app.models import (
    AuditEvent,
    ComposerResource,
    ComposerSnapshot,
    ComposerSnapshotFigure,
    DifficultyReferenceEntry,
    DifficultyReferenceRequest,
    DifficultyReferenceSet,
    File,
    ImportJob,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionFigureReference,
)
from app.schemas.difficulty_reference import (
    CreateReferenceInput,
    CreateReferenceResult,
)
from app.services.difficulty_calibration.repository import (
    load_reference_candidates,
    reference_source_signature,
)
from app.services.difficulty_calibration.sets import (
    create_reference_set,
    read_reference_figure,
    reference_detail,
    reference_list,
)
from app.services.imports.deletion import delete_papers
from app.services.metadata.snapshot import canonical_hash
from app.services.paper_composer.repository import reference_knowledge_basis
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal, USER_ID, engine
from tests.paper_composer_support import (
    MAX_IMAGE_BYTES,
    delete_questions,
    question_spec,
    question_state,
    seed_question_with_figures,
    seed_questions,
    sha256_hex,
)

WHITELIST = {
    "question_type",
    "course_scope",
    "stem_text",
    "options",
    "answer_text",
    "analysis_text",
    "solution_text",
    "key_point_text",
    "notes_text",
    "formulas",
    "figures",
}
OWNER = Identity(USER_ID, UserRole.user)
ADMIN = Identity(USER_ID, UserRole.admin)
STRANGER = Identity(uuid.uuid4(), UserRole.user)
STRANGER_ADMIN = Identity(uuid.uuid4(), UserRole.admin)


@pytest.fixture(autouse=True)
def reference_sets_test_db(committed_case):
    """每例结束后由 committed_case 清理业务表，并拒绝非 questionbank_test / 非本机数据库。"""

    url = engine.url
    assert url.database == "questionbank_test", (
        f"参考批次用例只允许 questionbank_test，实际 database={url.database!r}"
    )
    assert url.host in {"localhost", "127.0.0.1", "::1"}, (
        f"参考批次用例只允许本机数据库，实际 host={url.host!r}"
    )
    yield


async def _create(
    key: uuid.UUID,
    *,
    root: Path,
    scope: str = "hs_required",
    actor: Identity = OWNER,
) -> CreateReferenceResult:
    async with TestSessionLocal() as db:
        return await create_reference_set(
            db,
            actor=actor,
            body=CreateReferenceInput(request_key=key, course_scope=scope),
            storage_root=root,
        )


async def _create_error(
    key: uuid.UUID,
    *,
    root: Path,
    scope: str = "hs_required",
) -> BusinessError:
    with pytest.raises(BusinessError) as excinfo:
        await _create(key, root=root, scope=scope)
    return excinfo.value


async def _count(model) -> int:
    async with TestSessionLocal() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


async def _receipt(owner_id: uuid.UUID, key: uuid.UUID):
    async with TestSessionLocal() as db:
        return await db.scalar(
            select(DifficultyReferenceRequest).where(
                DifficultyReferenceRequest.owner_id == owner_id,
                DifficultyReferenceRequest.request_key == key,
            )
        )


async def _entries(set_id: uuid.UUID) -> list[DifficultyReferenceEntry]:
    async with TestSessionLocal() as db:
        return list(
            (
                await db.scalars(
                    select(DifficultyReferenceEntry)
                    .where(DifficultyReferenceEntry.set_id == set_id)
                    .order_by(DifficultyReferenceEntry.position)
                )
            ).all()
        )


async def _paper_of(question_id: uuid.UUID) -> uuid.UUID:
    """来源 Paper：优先 created_by_job，再兜底 PaperQuestion（support 只建 ImportJob）。"""

    async with TestSessionLocal() as db:
        question = await db.get(Question, question_id)
        assert question is not None
        if question.created_by_job_id is not None:
            job = await db.get(ImportJob, question.created_by_job_id)
            if job is not None and job.paper_id is not None:
                return job.paper_id
        paper_id = await db.scalar(
            select(PaperQuestion.paper_id).where(
                PaperQuestion.question_id == question_id
            )
        )
    assert paper_id is not None
    return paper_id


async def _first_figure_id(snapshot_id: uuid.UUID) -> uuid.UUID:
    """快照图指向的 ComposerResource.id，即 DTO artifact_id / figure_id。"""

    async with TestSessionLocal() as db:
        resource_id = await db.scalar(
            select(ComposerSnapshotFigure.resource_id)
            .where(ComposerSnapshotFigure.snapshot_id == snapshot_id)
            .order_by(ComposerSnapshotFigure.position)
        )
    assert resource_id is not None
    return resource_id


async def _figure_of(snapshot_id: uuid.UUID) -> tuple[uuid.UUID, str]:
    """返回快照图指向的 ComposerResource.id 与该已复制资源的存储键。"""

    async with TestSessionLocal() as db:
        row = (
            await db.execute(
                select(
                    ComposerSnapshotFigure.resource_id,
                    ComposerResource.storage_key,
                )
                .join(
                    ComposerResource,
                    ComposerResource.id == ComposerSnapshotFigure.resource_id,
                )
                .where(ComposerSnapshotFigure.snapshot_id == snapshot_id)
                .order_by(ComposerSnapshotFigure.position)
            )
        ).first()
    assert row is not None
    return row[0], row[1]


async def _source_key_of(question_id: uuid.UUID) -> str:
    from app.models import ProcessingArtifact, QuestionFigureReference

    async with TestSessionLocal() as db:
        artifact_id = await db.scalar(
            select(QuestionFigureReference.artifact_id)
            .where(QuestionFigureReference.question_id == question_id)
            .order_by(QuestionFigureReference.position)
        )
        assert artifact_id is not None
        artifact = await db.get(ProcessingArtifact, artifact_id)
        assert artifact is not None
        file_record = await db.get(File, artifact.file_id)
        assert file_record is not None
        return file_record.storage_key


async def test_partial_seven_survives_source_deletion_and_replay(
    composer_storage_root: Path,
) -> None:
    ids = await seed_questions([question_spec() for _ in range(7)])
    key = uuid.uuid4()

    result = await _create(key, root=composer_storage_root)

    assert result.result_status == "partial"
    assert result.requested_count == 20
    assert result.available_count == 7
    assert result.actual_count == 7
    assert result.shortfall_count == 13
    assert result.reference_set is not None
    set_id = result.reference_set.id
    entries = await _entries(set_id)
    assert [entry.position for entry in entries] == list(range(1, 8))
    assert {entry.source_question_id for entry in entries} == set(ids)

    async with TestSessionLocal() as db:
        detail = await reference_detail(db, actor=OWNER, set_id=set_id)
    assert len(detail.entries) == 7
    assert detail.progress.total == 7
    assert detail.progress.reviewed == 0
    assert detail.progress.unreviewed == 7

    await delete_questions(ids)

    replay = await _create(key, root=composer_storage_root)
    assert replay.reference_set is not None
    assert replay.reference_set.id == set_id
    assert replay.actual_count == 7
    assert len(await _entries(set_id)) == 7
    assert await _count(ComposerSnapshot) == 7
    assert await _count(DifficultyReferenceRequest) == 1

    async with TestSessionLocal() as db:
        again = await reference_detail(db, actor=OWNER, set_id=set_id)
    assert len(again.entries) == 7
    assert again.progress.unreviewed == 7


async def test_empty_request_ignores_later_sources_until_new_key(
    composer_storage_root: Path,
) -> None:
    key = uuid.uuid4()

    empty = await _create(key, root=composer_storage_root)
    assert empty.result_status == "empty"
    assert empty.reference_set is None
    assert empty.available_count == 0
    assert empty.actual_count == 0
    assert empty.shortfall_count == 20

    await seed_questions([question_spec() for _ in range(5)])

    replay = await _create(key, root=composer_storage_root)
    assert replay.result_status == "empty"
    assert replay.actual_count == 0
    assert replay.reference_set is None

    fresh = await _create(uuid.uuid4(), root=composer_storage_root)
    assert fresh.result_status == "partial"
    assert fresh.actual_count == 5
    assert fresh.reference_set is not None
    assert len(await _entries(fresh.reference_set.id)) == 5


async def test_same_key_different_course_scope_conflicts(
    composer_storage_root: Path,
) -> None:
    await seed_questions([question_spec() for _ in range(3)])
    key = uuid.uuid4()

    first = await _create(key, root=composer_storage_root, scope="hs_required")
    assert first.result_status == "partial"

    error = await _create_error(
        key, root=composer_storage_root, scope="hs_required_plus_selective"
    )
    assert error.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert str(error) == "创建请求与原参考批次不一致"

    receipt = await _receipt(USER_ID, key)
    assert receipt is not None
    assert receipt.input_hash == canonical_hash(
        {
            "schema_version": 1,
            "course_scope": "hs_required",
            "requested_count": 20,
            "purpose": "development",
            "sampling_version": "reference-v1",
        }
    )
    assert len(receipt.seed) == 64
    assert receipt.seed == receipt.seed.lower()

    replay = await _create(key, root=composer_storage_root, scope="hs_required")
    assert replay.reference_set is not None
    assert replay.reference_set.id == first.reference_set.id


async def test_twenty_two_candidates_select_exactly_twenty(
    composer_storage_root: Path,
) -> None:
    ids = await seed_questions([question_spec() for _ in range(22)])

    result = await _create(uuid.uuid4(), root=composer_storage_root)

    assert result.result_status == "complete"
    assert result.available_count == 22
    assert result.actual_count == 20
    assert result.shortfall_count == 0
    assert result.reference_set is not None
    entries = await _entries(result.reference_set.id)
    assert len(entries) == 20
    assert [entry.position for entry in entries] == list(range(1, 21))
    selected = {entry.source_question_id for entry in entries}
    assert len(selected) == 20
    assert selected <= set(ids)
    assert len(result.reference_set.content_hash) == 64


async def test_duplicate_fingerprint_keeps_smallest_uuid_representative(
    composer_storage_root: Path,
) -> None:
    twin_a, twin_b, unique = await seed_questions(
        [
            question_spec(fingerprint="same-fingerprint"),
            question_spec(fingerprint="same-fingerprint"),
            question_spec(fingerprint="other-fingerprint"),
        ]
    )
    representative = min(twin_a, twin_b)

    result = await _create(uuid.uuid4(), root=composer_storage_root)

    assert result.available_count == 2
    assert result.actual_count == 2
    assert result.shortfall_count == 18
    entries = await _entries(result.reference_set.id)
    assert {entry.source_question_id for entry in entries} == {
        representative,
        unique,
    }
    assert len({entry.content_fingerprint for entry in entries}) == 2
    knowledge = next(
        row for row in result.reference_set.coverage if row.axis == "question_type"
    )
    assert knowledge.unknown_candidate_count == 0
    assert knowledge.unknown_sample_count == 0


async def test_candidates_require_active_high_school_and_keep_four_types(
    composer_storage_root: Path,
) -> None:
    types = ["choice", "fill_blank", "subjective", "proof"]
    await seed_questions([question_spec(kind) for kind in types])
    await seed_questions([question_spec(quality_status="provisional")])
    await seed_questions([question_spec(stage="college")])

    result = await _create(uuid.uuid4(), root=composer_storage_root)

    assert result.available_count == 4
    assert result.actual_count == 4
    by_axis = {row.axis: row for row in result.reference_set.coverage}
    question_type = by_axis["question_type"]
    assert question_type.candidate_strata_count == 4
    assert question_type.covered_strata_count == 4
    assert question_type.uncovered_strata_count == 0
    assert question_type.unknown_candidate_count == 0
    # 无图经 has_verified_stem 核对为已知“无图层”，有覆盖且不冒 unknown。
    figures = by_axis["figures"]
    assert figures.candidate_strata_count == 1
    assert figures.covered_strata_count == 1
    assert figures.uncovered_strata_count == 0
    assert figures.unknown_candidate_count == 0
    assert figures.unknown_sample_count == 0
    # 其余轴只有 unknown 一层：unknown 是普通 token，计入 covered，不算 uncovered。
    for axis in ("knowledge", "multipart", "source", "raw_score"):
        row = by_axis[axis]
        assert row.candidate_strata_count == 1, axis
        assert row.covered_strata_count == 1, axis
        assert row.uncovered_strata_count == 0, axis
        assert row.unknown_candidate_count == 4, axis
        assert row.unknown_sample_count == 4, axis


async def test_trusted_knowledge_requires_current_assessment(
    composer_storage_root: Path,
) -> None:
    from tests.paper_composer_support import seed_selected_scope

    _taxonomy, trusted_ids, _stable = await seed_selected_scope()
    trusted_id = trusted_ids[0]
    plain_ids = await seed_questions([question_spec(), question_spec()])

    async with TestSessionLocal() as db:
        candidates = await load_reference_candidates(
            db, course_scope="hs_required"
        )
        assert len(candidates) == 3
        trusted = await db.get(Question, trusted_id)
        assert trusted is not None
        basis = await reference_knowledge_basis(
            db, question=trusted, course_scope="hs_required"
        )
        plain = await db.get(Question, plain_ids[0])
        assert plain is not None
        assert (
            await reference_knowledge_basis(
                db, question=plain, course_scope="hs_required"
            )
            is None
        )
    assert basis is not None

    result = await _create(uuid.uuid4(), root=composer_storage_root)

    assert result.available_count == 3
    by_axis = {row.axis: row for row in result.reference_set.coverage}
    knowledge = by_axis["knowledge"]
    assert knowledge.candidate_strata_count == 3
    assert knowledge.covered_strata_count == 3
    assert knowledge.uncovered_strata_count == 0
    assert knowledge.unknown_candidate_count == 2
    assert knowledge.unknown_sample_count == 2

    async with TestSessionLocal() as db:
        await db.execute(
            update(Question)
            .where(Question.id == trusted_id)
            .values(current_knowledge_assessment_id=None)
        )
        await db.commit()

    later = await _create(uuid.uuid4(), root=composer_storage_root)
    later_knowledge = next(
        row for row in later.reference_set.coverage if row.axis == "knowledge"
    )
    assert later_knowledge.candidate_strata_count == 1
    assert later_knowledge.covered_strata_count == 1
    assert later_knowledge.uncovered_strata_count == 0
    assert later_knowledge.unknown_candidate_count == 3
    assert later_knowledge.unknown_sample_count == 3


async def test_detail_whitelist_and_figure_stream(
    composer_storage_root: Path,
) -> None:
    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    source_key = await _source_key_of(question_id)
    await seed_questions([question_spec()])

    result = await _create(uuid.uuid4(), root=composer_storage_root)
    set_id = result.reference_set.id

    async with TestSessionLocal() as db:
        detail = await reference_detail(db, actor=OWNER, set_id=set_id)
    assert set(detail.model_dump()) == {"reference_set", "progress", "entries"}
    entry = next(
        item
        for item in detail.entries
        if item.question.question_type == "choice" and item.question.figures
    )
    assert set(entry.model_dump()) == {
        "id",
        "position",
        "question",
        "latest_label",
        "label_version",
    }
    assert set(entry.question.model_dump()) == WHITELIST
    assert entry.latest_label is None
    assert entry.label_version == 0
    serialized = json.dumps(detail.model_dump(mode="json"), ensure_ascii=False)
    for forbidden in (
        "content_provenance",
        "difficulty_score",
        "LEAK",
        "metadata",
        "sources",
        "/secret/",
    ):
        assert forbidden not in serialized

    figure_id = entry.question.figures[0].artifact_id
    orm_entry = next(item for item in await _entries(set_id) if item.id == entry.id)
    resource_id, storage_key = await _figure_of(orm_entry.snapshot_id)
    assert figure_id == resource_id
    assert storage_key.startswith("composer/")
    async with TestSessionLocal() as db:
        payload, mime = await read_reference_figure(
            db,
            actor=OWNER,
            set_id=set_id,
            entry_id=entry.id,
            figure_id=figure_id,
            storage_root=composer_storage_root,
        )
    source_bytes = (composer_storage_root / source_key).read_bytes()
    assert mime == "image/png"
    assert payload == source_bytes
    assert payload.startswith(b"\x89PNG\r\n\x1a\n")

    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as excinfo:
            await read_reference_figure(
                db,
                actor=OWNER,
                set_id=set_id,
                entry_id=entry.id,
                figure_id=uuid.uuid4(),
                storage_root=composer_storage_root,
            )
    assert excinfo.value.code is ErrorCode.RESOURCE_NOT_FOUND


async def test_figure_from_other_set_is_not_found(
    composer_storage_root: Path,
) -> None:
    first_question = await seed_question_with_figures(
        1, root=composer_storage_root
    )
    first = await _create(uuid.uuid4(), root=composer_storage_root)
    second_question = await seed_question_with_figures(
        1, root=composer_storage_root
    )
    second = await _create(uuid.uuid4(), root=composer_storage_root)
    assert first.actual_count == 1
    assert second.actual_count == 2
    assert first.reference_set.id != second.reference_set.id
    assert {entry.source_question_id for entry in await _entries(first.reference_set.id)} == {
        first_question
    }

    second_entries = await _entries(second.reference_set.id)
    foreign_entry = next(
        entry for entry in second_entries if entry.source_question_id == second_question
    )
    async with TestSessionLocal() as db:
        second_detail = await reference_detail(
            db, actor=OWNER, set_id=second.reference_set.id
        )
    foreign_view = next(
        entry for entry in second_detail.entries if entry.id == foreign_entry.id
    )
    assert foreign_view.question.figures
    foreign_figure = foreign_view.question.figures[0].artifact_id
    assert foreign_figure == await _first_figure_id(foreign_entry.snapshot_id)
    async with TestSessionLocal() as db:
        first_detail = await reference_detail(
            db, actor=OWNER, set_id=first.reference_set.id
        )
    entry_id = first_detail.entries[0].id

    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as excinfo:
            await read_reference_figure(
                db,
                actor=OWNER,
                set_id=first.reference_set.id,
                entry_id=entry_id,
                figure_id=foreign_figure,
                storage_root=composer_storage_root,
            )
    assert excinfo.value.code is ErrorCode.RESOURCE_NOT_FOUND


async def test_owner_scope_includes_admin_self_but_not_other_owners(
    composer_storage_root: Path,
) -> None:
    await seed_questions([question_spec()])
    result = await _create(uuid.uuid4(), root=composer_storage_root)
    set_id = result.reference_set.id

    async with TestSessionLocal() as db:
        assert (await reference_detail(db, actor=ADMIN, set_id=set_id)).reference_set.id == set_id

    for actor in (STRANGER, STRANGER_ADMIN):
        async with TestSessionLocal() as db:
            with pytest.raises(BusinessError) as excinfo:
                await reference_detail(db, actor=actor, set_id=set_id)
        assert excinfo.value.code is ErrorCode.RESOURCE_NOT_FOUND

    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as excinfo:
            await reference_detail(db, actor=OWNER, set_id=uuid.uuid4())
    assert excinfo.value.code is ErrorCode.RESOURCE_NOT_FOUND

    async with TestSessionLocal() as db:
        mine = await reference_list(db, actor=OWNER, page=1, page_size=20)
        strangers = await reference_list(db, actor=STRANGER, page=1, page_size=20)
    assert mine.total == 1
    assert [item.id for item in mine.items] == [set_id]
    assert strangers.total == 0
    assert strangers.items == []


async def test_reference_list_paginates_by_owner(
    composer_storage_root: Path,
) -> None:
    await seed_questions([question_spec(), question_spec()])
    first = await _create(uuid.uuid4(), root=composer_storage_root)
    second = await _create(uuid.uuid4(), root=composer_storage_root)
    assert first.reference_set.id != second.reference_set.id

    async with TestSessionLocal() as db:
        page_one = await reference_list(db, actor=OWNER, page=1, page_size=1)
        page_two = await reference_list(db, actor=OWNER, page=2, page_size=1)
    assert page_one.total == 2
    assert len(page_one.items) == 1
    assert page_one.page == 1
    assert page_one.page_size == 1
    assert len(page_two.items) == 1
    assert page_one.items[0].id != page_two.items[0].id


async def test_same_key_concurrent_creation_writes_one_set(
    composer_storage_root: Path,
) -> None:
    await seed_questions([question_spec() for _ in range(5)])
    key = uuid.uuid4()
    barrier = asyncio.Barrier(2)

    async def attempt() -> CreateReferenceResult:
        async with TestSessionLocal() as db:
            await barrier.wait()
            return await create_reference_set(
                db,
                actor=OWNER,
                body=CreateReferenceInput(
                    request_key=key, course_scope="hs_required"
                ),
                storage_root=composer_storage_root,
            )

    first, second = await asyncio.gather(attempt(), attempt())

    assert first.reference_set is not None
    assert second.reference_set is not None
    assert first.reference_set.id == second.reference_set.id
    assert first.actual_count == second.actual_count == 5
    assert first.reference_set.content_hash == second.reference_set.content_hash
    assert await _count(DifficultyReferenceSet) == 1
    assert await _count(DifficultyReferenceRequest) == 1
    assert await _count(DifficultyReferenceEntry) == 5
    assert await _count(AuditEvent) == 1


async def test_source_paper_deletion_keeps_snapshots_and_figures(
    composer_storage_root: Path,
) -> None:
    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    source_key = await _source_key_of(question_id)
    source_bytes = (composer_storage_root / source_key).read_bytes()
    paper_id = await _paper_of(question_id)

    result = await _create(uuid.uuid4(), root=composer_storage_root)
    set_id = result.reference_set.id
    entries = await _entries(set_id)
    figure_id, _key = await _figure_of(entries[0].snapshot_id)

    async with TestSessionLocal() as db:
        deleted = await delete_papers(db, [paper_id], actor=ADMIN)
    assert [row["status"] for row in deleted] == ["deleted"]

    async with TestSessionLocal() as db:
        assert await db.get(Question, question_id) is None
        detail = await reference_detail(db, actor=OWNER, set_id=set_id)
    assert len(detail.entries) == 1
    assert detail.entries[0].question.figures[0].artifact_id == figure_id
    assert await _count(ComposerSnapshot) == 1

    async with TestSessionLocal() as db:
        payload, mime = await read_reference_figure(
            db,
            actor=OWNER,
            set_id=set_id,
            entry_id=detail.entries[0].id,
            figure_id=figure_id,
            storage_root=composer_storage_root,
        )
    assert mime == "image/png"
    assert payload == source_bytes

    fresh = await _create(uuid.uuid4(), root=composer_storage_root)
    assert fresh.result_status == "empty"  # 源题已删，新键不得再抽到它
    assert fresh.actual_count == 0


async def test_capture_failure_rolls_back_and_retry_succeeds(
    composer_storage_root: Path,
) -> None:
    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    key = uuid.uuid4()

    async with TestSessionLocal() as db:
        file_record = await db.scalar(
            select(File).where(
                File.storage_key == await _source_key_of(question_id)
            )
        )
        assert file_record is not None
        file_id = file_record.id
        await db.execute(
            update(File).where(File.id == file_id).values(sha256="0" * 64)
        )
        await db.commit()

    with pytest.raises(BusinessError) as excinfo:
        await _create(key, root=composer_storage_root)
    assert excinfo.value.code is ErrorCode.VERSION_CONFLICT

    assert await _receipt(USER_ID, key) is None
    assert await _count(DifficultyReferenceSet) == 0
    assert await _count(ComposerSnapshot) == 0

    async with TestSessionLocal() as db:
        original = await db.get(File, file_id)
        assert original is not None
        await db.execute(
            update(File)
            .where(File.id == file_id)
            .values(sha256=sha256_hex((composer_storage_root / original.storage_key).read_bytes()))
        )
        await db.commit()

    retry = await _create(key, root=composer_storage_root)
    assert retry.result_status == "partial"
    assert retry.actual_count == 1
    assert len(await _entries(retry.reference_set.id)) == 1
    assert await _count(ComposerSnapshot) == 1


@pytest.mark.parametrize(
    ("mutation", "expected_codes"),
    [
        ("missing_hash", {ErrorCode.VERSION_CONFLICT}),
        ("mime_conflict", {ErrorCode.MIME_MISMATCH, ErrorCode.VERSION_CONFLICT}),
        ("declared_too_large", {ErrorCode.FILE_TOO_LARGE, ErrorCode.VERSION_CONFLICT}),
    ],
)
async def test_capture_rejects_bad_figure_without_partial_rows(
    composer_storage_root: Path,
    mutation: str,
    expected_codes: set[ErrorCode],
) -> None:
    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    key = uuid.uuid4()

    async with TestSessionLocal() as db:
        file_record = await db.scalar(
            select(File).where(
                File.storage_key == await _source_key_of(question_id)
            )
        )
        assert file_record is not None
        values: dict[str, object] = {}
        if mutation == "missing_hash":
            values["sha256"] = ""
        elif mutation == "mime_conflict":
            values["mime_type"] = "image/jpeg"
        elif mutation == "declared_too_large":
            values["size_bytes"] = MAX_IMAGE_BYTES + 1
        await db.execute(update(File).where(File.id == file_record.id).values(**values))
        await db.commit()

    with pytest.raises(BusinessError) as excinfo:
        await _create(key, root=composer_storage_root)
    assert excinfo.value.code in expected_codes

    assert await _receipt(USER_ID, key) is None
    assert await _count(DifficultyReferenceSet) == 0
    assert await _count(DifficultyReferenceEntry) == 0
    assert await _count(ComposerSnapshot) == 0


async def test_paper_budget_rejection_rolls_back(
    composer_storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.composer_snapshots import storage

    monkeypatch.setattr(storage, "MAX_PAPER_IMAGE_BYTES", 1)
    await seed_question_with_figures(1, root=composer_storage_root)
    key = uuid.uuid4()

    with pytest.raises(BusinessError) as excinfo:
        await _create(key, root=composer_storage_root)
    assert excinfo.value.code is ErrorCode.FILE_TOO_LARGE

    assert await _receipt(USER_ID, key) is None
    assert await _count(DifficultyReferenceSet) == 0


@pytest.mark.usefixtures("no_outbound_model_calls")
async def test_creation_does_not_touch_sources_or_models(
    composer_storage_root: Path,
) -> None:
    ids = await seed_questions([question_spec(), question_spec()])
    before = await question_state(ids)

    await _create(uuid.uuid4(), root=composer_storage_root)

    assert await question_state(ids) == before
    async with TestSessionLocal() as db:
        remaining = await db.scalar(
            select(func.count()).select_from(Question).where(Question.id.in_(ids))
        )
    assert remaining == 2


async def test_content_hash_is_stable_across_replay(
    composer_storage_root: Path,
) -> None:
    await seed_questions([question_spec() for _ in range(3)])
    key = uuid.uuid4()

    first = await _create(key, root=composer_storage_root)
    replay = await _create(key, root=composer_storage_root)

    assert first.reference_set.content_hash == replay.reference_set.content_hash
    assert len(first.reference_set.content_hash) == 64
    assert first.reference_set.content_hash == first.reference_set.content_hash.lower()


def _dbapi_error(sqlstate: str, constraint: str | None = None) -> DBAPIError:
    class _PgError(Exception):
        pass

    orig = _PgError("synthetic database error")
    orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    if constraint is not None:
        orig.constraint_name = constraint  # type: ignore[attr-defined]
    return DBAPIError("SELECT 1", {}, orig)


def _noise_png(width: int, height: int) -> bytes:
    """生成可解码、几乎不可压缩的真实 PNG，用于实体字节边界。"""

    import os
    import struct
    import zlib

    raw = bytearray()
    for _ in range(height):
        raw.append(0)
        raw.extend(os.urandom(width * 3))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            len(data).to_bytes(4, "big")
            + tag
            + data
            + (zlib.crc32(tag + data) & 0xFFFFFFFF).to_bytes(4, "big")
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 0))
        + chunk(b"IEND", b"")
    )


async def _resize_seeded_figures(
    question_id: uuid.UUID, root: Path, raw: bytes,
) -> None:
    """把 support 建好的 1x1 图替换成真实大图，并同步 File/Artifact 摘要。"""

    digest = sha256_hex(raw)
    async with TestSessionLocal() as db:
        references = (
            await db.scalars(
                select(QuestionFigureReference).where(
                    QuestionFigureReference.question_id == question_id
                )
            )
        ).all()
        assert references
        for reference in references:
            artifact = await db.get(ProcessingArtifact, reference.artifact_id)
            assert artifact is not None
            file = await db.get(File, artifact.file_id)
            assert file is not None
            (root / file.storage_key).write_bytes(raw)
            file.sha256 = digest
            file.size_bytes = len(raw)
            artifact.checksum = digest
        await db.commit()


def test_retryable_reference_creation_error_requires_known_aborts() -> None:
    from app.services.difficulty_calibration.sets import (
        retryable_reference_creation_error,
    )

    assert retryable_reference_creation_error(_dbapi_error("40001")) is True
    assert retryable_reference_creation_error(
        _dbapi_error("23505", "uq_difficulty_reference_requests_owner_key")
    ) is True
    assert retryable_reference_creation_error(
        _dbapi_error("23505", "other_constraint")
    ) is False
    assert retryable_reference_creation_error(_dbapi_error("08006")) is False
    assert retryable_reference_creation_error(_dbapi_error("40001", "x")) is True
    assert retryable_reference_creation_error(RuntimeError("boom")) is False


async def test_source_signature_uses_primary_key_and_pointer_bump_keeps_trusted() -> (
    None
):
    from app.services.paper_composer.repository import reference_knowledge_basis
    from tests.paper_composer_support import seed_selected_scope

    _taxonomy, ids, _stable = await seed_selected_scope()
    async with TestSessionLocal() as db:
        question = await db.get(Question, ids[0])
        assert question is not None
        assert question.version > 1  # pointer-only bump already happened
        first = await reference_source_signature(db, question)
        assert first == await reference_source_signature(db, question)
        assert await reference_knowledge_basis(
            db, question=question, course_scope="hs_required"
        ) is not None

        question.stem_text = question.stem_text + " 补充：求 f(2)。"
        await db.flush()
        assert await reference_source_signature(db, question) != first
        assert await reference_knowledge_basis(
            db, question=question, course_scope="hs_required"
        ) is None


async def test_copy_failure_leaves_no_rows_and_same_key_can_retry(
    composer_storage_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_question_with_figures(1, root=composer_storage_root)
    key = uuid.uuid4()

    def fail_copy(*_args, **_kwargs):
        raise RuntimeError("copy failed")

    with monkeypatch.context() as patched:
        patched.setattr(
            "app.services.composer_snapshots.capture.copy_verified_image",
            fail_copy,
        )
        with pytest.raises(RuntimeError):
            await _create(key, root=composer_storage_root)

    for model in (
        DifficultyReferenceRequest,
        DifficultyReferenceSet,
        DifficultyReferenceEntry,
        ComposerSnapshot,
        ComposerResource,
    ):
        assert await _count(model) == 0

    retried = await _create(key, root=composer_storage_root)
    assert retried.result_status in {"partial", "complete"}
    assert retried.actual_count == 1
    assert len(await _entries(retried.reference_set.id)) == 1


async def test_flush_failure_rolls_back_and_same_key_can_retry(
    composer_storage_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_question_with_figures(1, root=composer_storage_root)
    key = uuid.uuid4()
    original_flush = AsyncSession.flush

    async def failing_flush(self, *args, **kwargs):
        frame = inspect.currentframe()
        try:
            caller = frame.f_back
            while caller is not None:
                if caller.f_code.co_filename.endswith(
                    "difficulty_calibration/sets.py"
                ):
                    raise RuntimeError("flush failed")
                caller = caller.f_back
        finally:
            del frame
        return await original_flush(self, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(AsyncSession, "flush", failing_flush)
        with pytest.raises(RuntimeError):
            await _create(key, root=composer_storage_root)

    for model in (
        DifficultyReferenceRequest,
        DifficultyReferenceSet,
        DifficultyReferenceEntry,
        ComposerSnapshot,
    ):
        assert await _count(model) == 0

    retried = await _create(key, root=composer_storage_root)
    assert retried.result_status in {"partial", "complete"}
    assert len(await _entries(retried.reference_set.id)) == 1


async def test_source_edit_between_selection_and_lock_is_a_conflict(
    composer_storage_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.difficulty_calibration.sets as sets_module

    ids = await seed_questions([question_spec("choice", stem="来源编辑竞态题")])
    original_lock = sets_module.lock_source_papers

    async def racing_lock(db, question_ids):
        async with TestSessionLocal() as other:
            question = await other.get(Question, ids[0])
            assert question is not None
            question.stem_text = question.stem_text + " 竞态编辑"
            await other.commit()
        await original_lock(db, question_ids)

    monkeypatch.setattr(sets_module, "lock_source_papers", racing_lock)
    error = await _create_error(uuid.uuid4(), root=composer_storage_root)
    assert error.code == ErrorCode.VERSION_CONFLICT
    assert await _count(DifficultyReferenceRequest) == 0
    assert await _count(DifficultyReferenceSet) == 0


async def test_source_paper_deletion_interleaves_without_deadlock(
    composer_storage_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.difficulty_calibration.sets as sets_module

    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    paper_id = await _paper_of(question_id)
    entered = asyncio.Event()
    release = asyncio.Event()
    original_capture = sets_module.capture_question

    async def gated_capture(db, question, *, matching_basis, storage_root):
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=30)
        return await original_capture(
            db, question, matching_basis=matching_basis, storage_root=storage_root
        )

    monkeypatch.setattr(sets_module, "capture_question", gated_capture)

    async def create():
        return await _create(uuid.uuid4(), root=composer_storage_root)

    async def remove():
        async with TestSessionLocal() as db:
            return await delete_papers(db, [paper_id], actor=ADMIN)

    create_task = asyncio.create_task(create())
    await asyncio.wait_for(entered.wait(), timeout=30)
    delete_task = asyncio.create_task(remove())
    await asyncio.sleep(0)
    release.set()
    created, removed = await asyncio.wait_for(
        asyncio.gather(create_task, delete_task), timeout=60
    )

    assert created.actual_count == 1
    assert removed[0]["status"] == "deleted"
    assert removed[0]["summary"]["deleted_questions"] == 1


async def test_gc_and_creation_keep_referenced_png(
    composer_storage_root: Path,
) -> None:
    from datetime import datetime, timedelta, timezone

    from app.services.paper_composer.cleanup import cleanup_expired
    from tests.difficulty_reference_support import (
        plain_source_payload,
        seed_frozen_reference_with_png,
    )

    now = datetime.now(timezone.utc)
    async with TestSessionLocal() as db:
        _reference, _entry, resource = await seed_frozen_reference_with_png(
            db,
            owner_id=USER_ID,
            payload=plain_source_payload(),
            storage_root=composer_storage_root,
        )
        await db.execute(
            update(ComposerSnapshot).values(created_at=now - timedelta(hours=48))
        )
        await db.commit()

    path = composer_storage_root / resource.storage_key
    assert path.exists()

    # GC 先：被参考批次引用的旧快照/资源/PNG 必须保留。
    async with TestSessionLocal() as db:
        counts = await cleanup_expired(
            db, now=now, storage_root=composer_storage_root
        )
    assert counts["snapshots_removed"] == 0
    assert counts["resources_removed"] == 0
    assert path.exists()

    # 创建先：新批次完成后 GC 不得删除其 PNG。
    await seed_question_with_figures(1, root=composer_storage_root)
    created = await _create(uuid.uuid4(), root=composer_storage_root)
    async with TestSessionLocal() as db:
        counts = await cleanup_expired(
            db, now=now, storage_root=composer_storage_root
        )
    assert counts["snapshots_removed"] == 0
    for entry in await _entries(created.reference_set.id):
        _figure_id, storage_key = await _figure_of(entry.snapshot_id)
        assert (composer_storage_root / storage_key).exists()

    # 两序并发：resource 锁屏障下 GC 与创建都完成，创建结果可读且 PNG 存续。
    await seed_question_with_figures(1, root=composer_storage_root)
    barrier = asyncio.Barrier(2)

    async def run_gc():
        await barrier.wait()
        async with TestSessionLocal() as db:
            return await cleanup_expired(
                db, now=now, storage_root=composer_storage_root
            )

    async def run_create():
        await barrier.wait()
        return await _create(uuid.uuid4(), root=composer_storage_root)

    gc_counts, concurrent = await asyncio.wait_for(
        asyncio.gather(run_gc(), run_create()), timeout=60
    )
    assert gc_counts["snapshots_removed"] == 0
    assert concurrent.actual_count >= 1
    for entry in await _entries(concurrent.reference_set.id):
        _figure_id, storage_key = await _figure_of(entry.snapshot_id)
        assert (composer_storage_root / storage_key).exists()


async def test_real_single_image_over_eight_mib_is_rejected(
    composer_storage_root: Path,
) -> None:
    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    raw = _noise_png(1900, 1500)
    assert len(raw) > 8 * 1024 * 1024
    await _resize_seeded_figures(question_id, composer_storage_root, raw)

    # 数据库资格层先按真实 size_bytes 拒绝超限配图（实体字节，不是声明尺寸）。
    error = await _create_error(uuid.uuid4(), root=composer_storage_root)
    assert error.code == ErrorCode.VERSION_CONFLICT
    assert "配图" in error.message
    assert await _count(DifficultyReferenceRequest) == 0
    assert await _count(DifficultyReferenceSet) == 0


async def test_real_batch_over_128_mib_is_rejected(
    composer_storage_root: Path,
) -> None:
    question_id = await seed_question_with_figures(18, root=composer_storage_root)
    raw = _noise_png(1800, 1400)
    assert len(raw) < 8 * 1024 * 1024
    assert len(raw) * 18 > 128 * 1024 * 1024
    await _resize_seeded_figures(question_id, composer_storage_root, raw)

    error = await _create_error(uuid.uuid4(), root=composer_storage_root)
    assert error.code == ErrorCode.FILE_TOO_LARGE
    assert "128 MiB" in error.message
    assert await _count(DifficultyReferenceRequest) == 0
    assert await _count(DifficultyReferenceSet) == 0
