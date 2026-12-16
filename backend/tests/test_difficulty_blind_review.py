"""Task 4 逐题人工标签、追加修订与进度恢复的服务层验收（编写阶段不跑 DB）。

本文件只允许在获得明确授权的本机 ``questionbank_test`` 窗口内执行；编写阶段
不运行任何 DB 测试、迁移、服务或 E2E。模块 autouse fixture 复核 conftest 实际
使用的 engine 身份（本机 ``questionbank_test``），并复用 ``committed_case``
在模块入口建立基线、每例退出后独占截断业务表；存储根一律使用 ``tmp_path`` 独立目录。

覆盖 Task 4 brief 4.1/4.3：

- v1 ``uncertain`` → v2 ``hard``，旧修订全列不变，v1 请求在 v2 之后仍精确重放；
- 源 Paper/Question 删除后，按 set 固定 ``content_hash`` 仍可保存标签；
- 父 owner（含同 user 的 admin）可写，其他 user/admin 与跨 set entry 一律 404；
- 同 request_key 改 grade/entry/hash 为 409；新 key 过期 version/hash 为 409；
- 两个 key 同 expected_version 并发恰一成功、另一 409；
- 同 key 并发只落一条 label 与一条审计，且返回 JSON 完全一致；
- 严格输入拒绝 unknown 字段/phase/grade/reason 601/坏 hash/宽松 bool；
- 审计白名单不含理由与题文，且不写正式源题、model、task、预算表；
- 仅 SQLSTATE 40001 重试一次并开启新的 RR 事务；23505/08006/未知状态不重试；
- 已提交但响应丢失后，显式使用原 request_key 重放同一 JSON。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import func, inspect as sa_inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity, UserRole
from app.models import (
    AuditEvent,
    DiagnosticBudgetCounter,
    DifficultyReferenceEntry,
    DifficultyReferenceLabel,
    DifficultyReferenceSet,
    ImportJob,
    Paper,
    PaperQuestion,
    ProductionSplitBudgetCounter,
    Question,
)
from app.schemas.difficulty_reference import (
    CreateReferenceInput,
    CreateReferenceResult,
    LabelInput,
    LabelResult,
)
from app.services.difficulty_calibration import review
from app.services.difficulty_calibration.review import (
    reference_progress,
    save_reference_label,
)
from app.services.difficulty_calibration.sets import (
    create_reference_set,
    reference_detail,
)
from app.services.imports.deletion import delete_papers
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal, USER_ID, engine
from tests.paper_composer_support import (
    question_spec,
    question_state,
    seed_question_with_figures,
    seed_questions,
)

OWNER = Identity(USER_ID, UserRole.user)
OWNER_ADMIN = Identity(USER_ID, UserRole.admin)
STRANGER = Identity(uuid.uuid4(), UserRole.user)
STRANGER_ADMIN = Identity(uuid.uuid4(), UserRole.admin)
GRADE_REASON = "课程适用不明确"
REVISED_REASON = "已核对课程口径"


class _InjectedDBError(Exception):
    """测试内模拟的数据库异常，只携带分类所需的 sqlstate。"""

    def __init__(self, sqlstate: str | None) -> None:
        super().__init__(f"injected database failure: {sqlstate}")
        self.sqlstate = sqlstate


def _inject_commit_failure(
    monkeypatch: pytest.MonkeyPatch, sqlstate: str | None
) -> dict[str, int]:
    """在 label/audit 已 flush、commit 尚未执行时注入一次失败。

    这覆盖真实写后/commit 前的失败路径：40001 必须整事务 rollback 后重开 RR
    重做，23505/08006/未知状态必须 rollback 后原样抛出，不能只靠 begin 注入。
    """

    calls = {"count": 0}
    real_commit = AsyncSession.commit

    async def flaky_commit(self: AsyncSession) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise _InjectedDBError(sqlstate)
        await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", flaky_commit)
    return calls


@pytest.fixture(autouse=True)
def blind_review_test_db():
    """所有用例先校验专用本机库，真实数据库用例再单独申请双清。"""

    url = engine.url
    assert url.database == "questionbank_test", (
        f"盲审用例只允许 questionbank_test，实际 database={url.database!r}"
    )
    assert url.host in {"localhost", "127.0.0.1", "::1"}, (
        f"盲审用例只允许本机数据库，实际 host={url.host!r}"
    )
    yield


async def _create(root: Path, *, actor: Identity = OWNER) -> CreateReferenceResult:
    async with TestSessionLocal() as db:
        return await create_reference_set(
            db,
            actor=actor,
            body=CreateReferenceInput(request_key=uuid.uuid4(), course_scope="hs_required"),
            storage_root=root,
        )


async def _detail(set_id: uuid.UUID, *, actor: Identity = OWNER):
    async with TestSessionLocal() as db:
        return await reference_detail(db, actor=actor, set_id=set_id)


async def _save(
    set_id: uuid.UUID, body: LabelInput, *, actor: Identity = OWNER
) -> LabelResult:
    async with TestSessionLocal() as db:
        return await save_reference_label(db, actor=actor, set_id=set_id, body=body)


async def _save_error(
    set_id: uuid.UUID, body: LabelInput, *, actor: Identity = OWNER
) -> BusinessError:
    with pytest.raises(BusinessError) as excinfo:
        await _save(set_id, body, actor=actor)
    return excinfo.value


def _body(
    entry_id: uuid.UUID,
    content_hash: str,
    *,
    request_key: uuid.UUID | None = None,
    expected_version: int = 0,
    grade: str = "uncertain",
    reason: str = GRADE_REASON,
    contaminated: bool = False,
    content_error: bool = False,
    solution_conflict: bool = False,
) -> LabelInput:
    return LabelInput(
        request_key=request_key or uuid.uuid4(),
        entry_id=entry_id,
        content_hash=content_hash,
        expected_version=expected_version,
        grade=grade,
        reason=reason,
        contaminated=contaminated,
        content_error=content_error,
        solution_conflict=solution_conflict,
    )


def _raw_body(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "request_key": uuid.uuid4(),
        "entry_id": uuid.uuid4(),
        "content_hash": "a" * 64,
        "expected_version": 0,
        "grade": "hard",
        "reason": "已核对",
        "contaminated": False,
        "content_error": False,
        "solution_conflict": False,
    }
    values.update(overrides)
    return values


def _jsonable(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _row_state(row: Any) -> dict[str, Any]:
    columns = sa_inspect(type(row)).columns
    return {column.key: _jsonable(getattr(row, column.key)) for column in columns}


async def _labels(set_id: uuid.UUID) -> list[DifficultyReferenceLabel]:
    async with TestSessionLocal() as db:
        return list(
            (
                await db.scalars(
                    select(DifficultyReferenceLabel)
                    .where(DifficultyReferenceLabel.set_id == set_id)
                    .order_by(DifficultyReferenceLabel.version)
                )
            ).all()
        )


async def _label_row(set_id: uuid.UUID, version: int) -> DifficultyReferenceLabel:
    async with TestSessionLocal() as db:
        row = await db.scalar(
            select(DifficultyReferenceLabel).where(
                DifficultyReferenceLabel.set_id == set_id,
                DifficultyReferenceLabel.version == version,
            )
        )
    assert row is not None
    return row


async def _entry_row(set_id: uuid.UUID, entry_id: uuid.UUID) -> DifficultyReferenceEntry:
    async with TestSessionLocal() as db:
        row = await db.get(DifficultyReferenceEntry, entry_id)
    assert row is not None and row.set_id == set_id
    return row


async def _set_row(set_id: uuid.UUID) -> DifficultyReferenceSet:
    async with TestSessionLocal() as db:
        row = await db.get(DifficultyReferenceSet, set_id)
    assert row is not None
    return row


async def _label_audits(label_id: uuid.UUID) -> list[AuditEvent]:
    async with TestSessionLocal() as db:
        return list(
            (
                await db.scalars(
                    select(AuditEvent).where(AuditEvent.entity_id == label_id)
                )
            ).all()
        )


async def _count(model: Any) -> int:
    async with TestSessionLocal() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


async def _side_counts() -> dict[str, int]:
    models = (
        Question,
        Paper,
        PaperQuestion,
        ImportJob,
        ProductionSplitBudgetCounter,
        DiagnosticBudgetCounter,
    )
    return {model.__name__: await _count(model) for model in models}


async def _paper_of(question_id: uuid.UUID) -> uuid.UUID:
    """来源 Paper：优先 created_by_job，再兜底 PaperQuestion。"""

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


async def _single_batch(root: Path) -> tuple[uuid.UUID, uuid.UUID, str]:
    """建一个真实单题批，返回 (set_id, entry_id, content_hash)。"""

    await seed_questions([question_spec("subjective", stem="求函数的零点。")])
    created = await _create(root)
    assert created.reference_set is not None
    detail = await _detail(created.reference_set.id)
    assert len(detail.entries) == 1
    return (
        created.reference_set.id,
        detail.entries[0].id,
        created.reference_set.content_hash,
    )


@pytest.mark.usefixtures("committed_case")
async def test_label_revision_preserves_history_and_exact_replay(
    composer_storage_root: Path,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    first_body = _body(entry_id, content_hash)

    first = await _save(set_id, first_body)
    assert first.label.version == 1
    assert first.label.grade == "uncertain"
    assert first.label.disposition == "review_required"
    assert first.progress.total == 1
    assert first.progress.reviewed == 1
    assert first.progress.review_required == 1
    assert first.progress.usable_development == 0

    first_row = await _label_row(set_id, 1)
    first_state = _row_state(first_row)
    assert first_state["version"] == 1
    assert first_state["result_json"] == first.model_dump(mode="json")

    second_body = first_body.model_copy(
        update={
            "request_key": uuid.uuid4(),
            "expected_version": 1,
            "grade": "hard",
            "reason": REVISED_REASON,
        }
    )
    second = await _save(set_id, second_body)
    assert second.label.version == 2
    assert second.label.grade == "hard"
    assert second.progress.total == 1
    assert second.progress.reviewed == 1
    assert second.progress.usable_development == 1
    assert second.progress.review_required == 0
    assert second.progress.unreviewed == 0

    rows = await _labels(set_id)
    assert [(row.version, row.grade) for row in rows] == [(1, "uncertain"), (2, "hard")]
    assert _row_state(await _label_row(set_id, 1)) == first_state

    async with TestSessionLocal() as db:
        progress = await reference_progress(db, set_id=set_id)
    assert progress == second.progress

    detail = await _detail(set_id)
    assert detail.entries[0].label_version == 2
    assert detail.entries[0].latest_label is not None
    assert detail.entries[0].latest_label.version == 2
    assert detail.progress.reviewed == 1

    replay = await _save(set_id, first_body)
    assert replay.model_dump(mode="json") == first.model_dump(mode="json")
    assert await _count(DifficultyReferenceLabel) == 2


@pytest.mark.usefixtures("committed_case")
async def test_source_paper_deletion_keeps_fixed_content_hash_labelable(
    composer_storage_root: Path,
) -> None:
    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    paper_id = await _paper_of(question_id)
    created = await _create(composer_storage_root)
    assert created.reference_set is not None
    set_id = created.reference_set.id
    content_hash = created.reference_set.content_hash
    detail = await _detail(set_id)
    entry_id = detail.entries[0].id
    before = await question_state([question_id])

    async with TestSessionLocal() as db:
        deleted = await delete_papers(db, [paper_id], actor=OWNER_ADMIN)
    assert [row["status"] for row in deleted] == ["deleted"]

    async with TestSessionLocal() as db:
        assert await db.get(Question, question_id) is None
        assert await db.get(Paper, paper_id) is None
    assert await question_state([question_id]) == {}

    result = await _save(set_id, _body(entry_id, content_hash, grade="hard"))
    assert result.label.version == 1
    assert result.label.grade == "hard"
    assert result.content_hash == content_hash
    assert result.content_hash == created.reference_set.content_hash
    assert len(result.content_hash) == 64
    assert result.content_hash == result.content_hash.lower()
    assert result.progress.reviewed == 1
    assert before and question_id in before


@pytest.mark.usefixtures("committed_case")
async def test_owner_and_admin_authorization_returns_404(
    composer_storage_root: Path,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    body = _body(entry_id, content_hash)

    for stranger in (STRANGER, STRANGER_ADMIN):
        error = await _save_error(set_id, body, actor=stranger)
        assert error.code is ErrorCode.RESOURCE_NOT_FOUND

    result = await _save(set_id, body, actor=OWNER_ADMIN)
    assert result.label.version == 1
    assert await _count(DifficultyReferenceLabel) == 1
    assert len(await _label_audits(result.label.id)) == 1


@pytest.mark.usefixtures("committed_case")
async def test_cross_set_entry_is_not_found(composer_storage_root: Path) -> None:
    await seed_questions([question_spec("subjective", stem="求函数的零点。")])
    set_a = await _create(composer_storage_root)
    set_b = await _create(composer_storage_root)
    assert set_a.reference_set is not None and set_b.reference_set is not None
    detail_a = await _detail(set_a.reference_set.id)
    detail_b = await _detail(set_b.reference_set.id)
    entry_a = detail_a.entries[0].id
    entry_b = detail_b.entries[0].id
    assert entry_a != entry_b

    error = await _save_error(
        set_a.reference_set.id, _body(entry_b, set_a.reference_set.content_hash)
    )
    assert error.code is ErrorCode.RESOURCE_NOT_FOUND
    assert await _count(DifficultyReferenceLabel) == 0

    # 同 set 的 entry 仍可用，证明 404 来自跨 set 拼接而非整批失效。
    result = await _save(
        set_a.reference_set.id, _body(entry_a, set_a.reference_set.content_hash)
    )
    assert result.label.version == 1


@pytest.mark.usefixtures("committed_case")
async def test_same_key_changed_grade_entry_or_hash_conflicts(
    composer_storage_root: Path,
) -> None:
    await seed_questions(
        [
            question_spec("subjective", stem="求函数的零点。"),
            question_spec("subjective", stem="证明函数单调递增。"),
        ]
    )
    created = await _create(composer_storage_root)
    assert created.reference_set is not None
    set_id = created.reference_set.id
    content_hash = created.reference_set.content_hash
    detail = await _detail(set_id)
    first_entry, second_entry = detail.entries[0].id, detail.entries[1].id
    key = uuid.uuid4()

    first = await _save(set_id, _body(first_entry, content_hash, request_key=key))
    assert first.label.version == 1

    for changed in (
        _body(first_entry, content_hash, request_key=key, grade="hard"),
        _body(second_entry, content_hash, request_key=key),
        _body(first_entry, "b" * 64, request_key=key),
    ):
        error = await _save_error(set_id, changed)
        assert error.code is ErrorCode.IDEMPOTENCY_CONFLICT

    stale = await _save_error(
        set_id, _body(first_entry, content_hash, expected_version=0)
    )
    assert stale.code is ErrorCode.VERSION_CONFLICT
    stale_hash = await _save_error(
        set_id,
        _body(first_entry, "c" * 64, expected_version=1),
    )
    assert stale_hash.code is ErrorCode.VERSION_CONFLICT

    assert await _count(DifficultyReferenceLabel) == 1
    assert len(await _label_audits(first.label.id)) == 1


@pytest.mark.usefixtures("committed_case")
async def test_two_keys_same_version_exactly_one_wins(
    composer_storage_root: Path,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    barrier = asyncio.Barrier(2)

    async def attempt(key: uuid.UUID):
        async with TestSessionLocal() as db:
            await barrier.wait()
            return await save_reference_label(
                db,
                actor=OWNER,
                set_id=set_id,
                body=_body(
                    entry_id,
                    content_hash,
                    request_key=key,
                    expected_version=0,
                    grade="hard",
                ),
            )

    results = await asyncio.gather(
        attempt(uuid.uuid4()), attempt(uuid.uuid4()), return_exceptions=True
    )
    succeeded = [row for row in results if isinstance(row, LabelResult)]
    conflicts = [row for row in results if isinstance(row, BusinessError)]

    assert len(succeeded) == 1
    assert len(conflicts) == 1
    assert conflicts[0].code is ErrorCode.VERSION_CONFLICT
    assert succeeded[0].label.version == 1
    assert await _count(DifficultyReferenceLabel) == 1
    entry = await _entry_row(set_id, entry_id)
    assert entry.label_version == 1
    assert len(await _label_audits(succeeded[0].label.id)) == 1


@pytest.mark.usefixtures("committed_case")
async def test_same_key_concurrent_replays_single_label_and_audit(
    composer_storage_root: Path,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    key = uuid.uuid4()
    barrier = asyncio.Barrier(2)

    async def attempt() -> LabelResult:
        async with TestSessionLocal() as db:
            await barrier.wait()
            return await save_reference_label(
                db,
                actor=OWNER,
                set_id=set_id,
                body=_body(entry_id, content_hash, request_key=key, grade="hard"),
            )

    first, second = await asyncio.gather(attempt(), attempt())

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.label.id == second.label.id
    assert first.label.version == 1
    assert await _count(DifficultyReferenceLabel) == 1
    row = await _label_row(set_id, 1)
    assert row.result_json == first.model_dump(mode="json")
    assert len(await _label_audits(first.label.id)) == 1
    entry = await _entry_row(set_id, entry_id)
    assert entry.label_version == 1


@pytest.mark.usefixtures("committed_case")
async def test_two_entries_concurrent_commits_serialize_progress_and_keep_set_row(
    composer_storage_root: Path,
) -> None:
    await seed_questions(
        [
            question_spec("subjective", stem="求函数的零点。"),
            question_spec("subjective", stem="证明函数单调递增。"),
        ]
    )
    created = await _create(composer_storage_root)
    assert created.reference_set is not None
    set_id = created.reference_set.id
    content_hash = created.reference_set.content_hash
    detail = await _detail(set_id)
    first_entry, second_entry = detail.entries[0].id, detail.entries[1].id
    set_before = _row_state(await _set_row(set_id))
    barrier = asyncio.Barrier(2)

    async def attempt(entry_id: uuid.UUID) -> LabelResult:
        async with TestSessionLocal() as db:
            await barrier.wait()
            return await save_reference_label(
                db,
                actor=OWNER,
                set_id=set_id,
                body=_body(entry_id, content_hash, expected_version=0, grade="hard"),
            )

    results = await asyncio.gather(attempt(first_entry), attempt(second_entry))
    assert all(isinstance(result, LabelResult) for result in results)
    assert {result.entry_id for result in results} == {first_entry, second_entry}
    assert {result.label.version for result in results} == {1}
    # 不同 entry 各自 version 0 互不冲突；提交顺序由回执 reviewed 游标体现：
    # 先提交者看到 reviewed=1，后提交者在新 RR 快照中看到 reviewed=2。
    assert sorted(result.progress.reviewed for result in results) == [1, 2]

    assert await _count(DifficultyReferenceLabel) == 2
    for result in results:
        assert len(await _label_audits(result.label.id)) == 1
        assert (await _entry_row(set_id, result.entry_id)).label_version == 1

    async with TestSessionLocal() as db:
        progress = await reference_progress(db, set_id=set_id)
    assert progress.total == 2
    assert progress.reviewed == 2
    assert progress.unreviewed == 0
    detail = await _detail(set_id)
    assert detail.progress == progress

    # 父 set 行只承担逻辑值不变的写屏障；label_version 游标只落在 entries。
    assert _row_state(await _set_row(set_id)) == set_before


@pytest.mark.usefixtures("committed_case")
async def test_same_key_concurrent_different_entries_conflicts_without_unique_violation(
    composer_storage_root: Path,
) -> None:
    await seed_questions(
        [
            question_spec("subjective", stem="求函数的零点。"),
            question_spec("subjective", stem="证明函数单调递增。"),
        ]
    )
    created = await _create(composer_storage_root)
    assert created.reference_set is not None
    set_id = created.reference_set.id
    content_hash = created.reference_set.content_hash
    detail = await _detail(set_id)
    first_entry, second_entry = detail.entries[0].id, detail.entries[1].id
    key = uuid.uuid4()
    barrier = asyncio.Barrier(2)

    async def attempt(entry_id: uuid.UUID):
        async with TestSessionLocal() as db:
            await barrier.wait()
            return await save_reference_label(
                db,
                actor=OWNER,
                set_id=set_id,
                body=_body(
                    entry_id,
                    content_hash,
                    request_key=key,
                    expected_version=0,
                    grade="hard",
                ),
            )

    results = await asyncio.gather(
        attempt(first_entry), attempt(second_entry), return_exceptions=True
    )
    for result in results:
        assert isinstance(result, (LabelResult, BusinessError)), (
            f"同 key 不同 entry 并发不得泄漏原始数据库异常：{result!r}"
        )
    succeeded = [row for row in results if isinstance(row, LabelResult)]
    conflicts = [row for row in results if isinstance(row, BusinessError)]
    assert len(succeeded) == 1
    assert len(conflicts) == 1
    # 外部合同：同一 request_key 只能对应一条 label；不同 entry 是幂等冲突 409，
    # 不能把 23505 唯一键竞争直接暴露给调用方。
    assert conflicts[0].code is ErrorCode.IDEMPOTENCY_CONFLICT

    winner = succeeded[0]
    loser_entry = second_entry if winner.entry_id == first_entry else first_entry
    assert await _count(DifficultyReferenceLabel) == 1
    assert (await _entry_row(set_id, winner.entry_id)).label_version == 1
    assert (await _entry_row(set_id, loser_entry)).label_version == 0
    assert len(await _label_audits(winner.label.id)) == 1


@pytest.mark.usefixtures("committed_case")
async def test_progress_counts_latest_revision_only(
    composer_storage_root: Path,
) -> None:
    await seed_questions(
        [
            question_spec("subjective", stem="求函数的零点。"),
            question_spec("subjective", stem="证明函数单调递增。"),
        ]
    )
    created = await _create(composer_storage_root)
    assert created.reference_set is not None
    set_id = created.reference_set.id
    content_hash = created.reference_set.content_hash
    detail = await _detail(set_id)
    first_entry, second_entry = detail.entries[0].id, detail.entries[1].id

    first_body = _body(first_entry, content_hash)
    first = await _save(set_id, first_body)
    assert first.progress.review_required == 1
    revised = await _save(
        set_id,
        first_body.model_copy(
            update={
                "request_key": uuid.uuid4(),
                "expected_version": 1,
                "grade": "hard",
                "reason": REVISED_REASON,
            }
        ),
    )
    assert revised.progress.reviewed == 1
    assert revised.progress.unreviewed == 1
    assert revised.progress.usable_development == 1
    assert revised.progress.review_required == 0

    flagged = await _save(
        set_id,
        _body(second_entry, content_hash, grade="medium", contaminated=True),
    )
    assert flagged.progress.total == 2
    assert flagged.progress.reviewed == 2
    assert flagged.progress.unreviewed == 0
    assert flagged.progress.usable_development == 1
    assert flagged.progress.review_required == 1

    async with TestSessionLocal() as db:
        progress = await reference_progress(db, set_id=set_id)
    assert progress == flagged.progress
    assert (await _detail(set_id)).progress == flagged.progress


@pytest.mark.parametrize(
    "overrides",
    [
        {"phase": "blind"},
        {"grade": "expert"},
        {"reason": "x" * 601},
        {"content_hash": "A" * 64},
        {"content_hash": "a" * 63},
        {"content_hash": "g" * 64},
        {"contaminated": 1},
        {"contaminated": "true"},
        {"content_error": None},
        {"expected_version": -1},
        {"request_key": "not-a-uuid"},
        {"entry_id": None},
    ],
)
def test_label_input_rejects_invalid_values(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LabelInput(**_raw_body(**overrides))


def test_label_input_trims_reason_and_enforces_boundary() -> None:
    assert LabelInput(**_raw_body(reason="  已核对  ")).reason == "已核对"
    assert LabelInput(**_raw_body(reason="  " + "x" * 599 + "  ")).reason == "x" * 599
    # mode=before 先 strip，合同是 trim 后 0..600：600 字（含前后空白）合法。
    assert LabelInput(**_raw_body(reason=" " + "x" * 600 + " ")).reason == "x" * 600
    with pytest.raises(ValidationError):
        LabelInput(**_raw_body(reason=" " + "x" * 601 + " "))


@pytest.mark.usefixtures("committed_case")
async def test_audit_whitelist_and_no_side_writes(
    composer_storage_root: Path,
) -> None:
    question_ids = await seed_questions(
        [question_spec("subjective", stem="求函数的零点。")]
    )
    created = await _create(composer_storage_root)
    assert created.reference_set is not None
    set_id = created.reference_set.id
    content_hash = created.reference_set.content_hash
    detail = await _detail(set_id)
    entry_id = detail.entries[0].id
    source_before = await question_state(question_ids)
    side_before = await _side_counts()

    result = await _save(
        set_id,
        _body(entry_id, content_hash, grade="medium", contaminated=True),
    )
    audits = await _label_audits(result.label.id)
    assert len(audits) == 1
    event = audits[0]
    assert event.entity_type == "difficulty_reference_label"
    assert event.action == "reference_label_saved"
    assert event.actor_user_id == USER_ID
    assert event.actor_role == "user"
    assert event.reason is None
    assert event.changes is None
    assert event.evidence is None
    assert event.identity_summary == {
        "set_id": str(set_id),
        "entry_id": str(entry_id),
        "version": 1,
        "grade": "medium",
        "disposition": "review_required",
        "contaminated": True,
        "content_error": False,
        "solution_conflict": False,
    }

    audit_blob = json.dumps(
        {
            "changes": event.changes,
            "identity_summary": event.identity_summary,
            "evidence": event.evidence,
            "reason": event.reason,
        },
        ensure_ascii=False,
    )
    assert GRADE_REASON not in audit_blob
    assert "求函数的零点" not in audit_blob
    assert await question_state(question_ids) == source_before
    assert await _side_counts() == side_before


@pytest.mark.usefixtures("committed_case")
async def test_serialization_failure_retries_once_with_new_transaction(
    monkeypatch: pytest.MonkeyPatch, composer_storage_root: Path
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    calls = {"count": 0, "clean_retry": False}
    real_begin = review.begin_reference_transaction

    async def flaky_begin(db) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise _InjectedDBError("40001")
        assert not db.in_transaction()
        calls["clean_retry"] = True
        await real_begin(db)

    monkeypatch.setattr(review, "begin_reference_transaction", flaky_begin)

    result = await _save(set_id, _body(entry_id, content_hash, grade="hard"))

    assert calls["count"] == 2
    assert calls["clean_retry"] is True
    assert result.label.version == 1
    assert await _count(DifficultyReferenceLabel) == 1
    row = await _label_row(set_id, 1)
    assert row.result_json == result.model_dump(mode="json")
    assert len(await _label_audits(result.label.id)) == 1


@pytest.mark.usefixtures("committed_case")
@pytest.mark.parametrize("sqlstate", ["23505", "08006", None])
async def test_non_serialization_states_abort_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    composer_storage_root: Path,
    sqlstate: str | None,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    calls = {"count": 0}

    async def failing_begin(db) -> None:
        calls["count"] += 1
        raise _InjectedDBError(sqlstate)

    monkeypatch.setattr(review, "begin_reference_transaction", failing_begin)

    with pytest.raises(_InjectedDBError):
        await _save(set_id, _body(entry_id, content_hash))
    assert calls["count"] == 1
    assert await _count(DifficultyReferenceLabel) == 0
    assert await _count(AuditEvent) == 1  # 仅创建批次那一条
    assert (await _entry_row(set_id, entry_id)).label_version == 0


@pytest.mark.usefixtures("committed_case")
async def test_commit_40001_rolls_back_and_retries_whole_transaction(
    monkeypatch: pytest.MonkeyPatch, composer_storage_root: Path
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    baseline_audits = await _count(AuditEvent)
    calls = _inject_commit_failure(monkeypatch, "40001")

    result = await _save(set_id, _body(entry_id, content_hash, grade="hard"))

    assert calls["count"] == 2
    assert result.label.version == 1
    assert await _count(DifficultyReferenceLabel) == 1
    row = await _label_row(set_id, 1)
    assert row.result_json == result.model_dump(mode="json")
    assert (await _entry_row(set_id, entry_id)).label_version == 1
    assert len(await _label_audits(result.label.id)) == 1
    # 第一次已 flush 的 label/audit 必须随 rollback 消失，整事务重做后只留一份。
    assert await _count(AuditEvent) == baseline_audits + 1


@pytest.mark.usefixtures("committed_case")
@pytest.mark.parametrize("sqlstate", ["23505", "08006", None])
async def test_commit_failure_states_roll_back_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    composer_storage_root: Path,
    sqlstate: str | None,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    baseline_audits = await _count(AuditEvent)
    calls = _inject_commit_failure(monkeypatch, sqlstate)

    with pytest.raises(_InjectedDBError):
        await _save(set_id, _body(entry_id, content_hash))

    assert calls["count"] == 1
    assert await _count(DifficultyReferenceLabel) == 0
    assert await _count(AuditEvent) == baseline_audits
    assert (await _entry_row(set_id, entry_id)).label_version == 0


@pytest.mark.usefixtures("committed_case")
async def test_lost_committed_response_replays_same_key(
    composer_storage_root: Path,
) -> None:
    set_id, entry_id, content_hash = await _single_batch(composer_storage_root)
    body = _body(entry_id, content_hash, grade="hard")

    first = await _save(set_id, body)
    stored = (await _label_row(set_id, 1)).result_json
    assert stored == first.model_dump(mode="json")

    replay = await _save(set_id, body)
    assert replay.model_dump(mode="json") == first.model_dump(mode="json")
    assert replay.model_dump(mode="json") == stored
    assert await _count(DifficultyReferenceLabel) == 1
    assert len(await _label_audits(first.label.id)) == 1
    assert (await _entry_row(set_id, entry_id)).label_version == 1
