"""Normalized question-figure references stay consistent across write paths."""

import asyncio
import uuid

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from app.api import questions as questions_api
from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal, USER_ID
from app.services.questions.figure_references import question_figure_values
from app.services.questions.figure_references import _reference_rows, _row_value, normalize_question_figures
from app.utils.errors import BusinessError


@pytest.fixture
def clean_question_figure_tables(committed_case):
    """每个用例前清空题目配图表，保证引用断言相互独立。"""
    del committed_case
    yield


async def _make_job(db_session):
    batch = ImportBatch(
        created_by=USER_ID,
        source="local_upload",
        input_payload={},
    )
    paper = Paper(
        paper_title=f"题图契约-{uuid.uuid4().hex[:8]}",
        source_provider="local_upload",
        source_external_id=uuid.uuid4().hex,
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db_session.add(job)
    await db_session.flush()
    paper.created_by_job_id = job.id
    paper.current_result_job_id = job.id
    await db_session.flush()
    return paper, job


async def _make_artifact(
    db_session,
    job,
    *,
    artifact_type="mineru_image",
    mime_type="image/png",
):
    marker = uuid.uuid4().hex
    file_record = File(
        storage_key=f"artifacts/{marker}",
        original_filename=f"{marker}.png",
        mime_type=mime_type,
        size_bytes=8,
        sha256=marker.ljust(64, "0"),
        file_type="artifact",
    )
    db_session.add(file_record)
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage="mineru",
        artifact_type=artifact_type,
        artifact_version=f"1:{marker}",
        checksum=file_record.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    return artifact


def _question(*, figures=None, quality=QuestionQuality.active):
    marker = uuid.uuid4().hex
    return Question(
        question_type=QuestionType.subjective,
        stem_text=f"题图正式题-{marker}",
        figures=figures,
        content_fingerprint=marker.ljust(64, "0"),
        quality_status=quality,
    )


def _candidate(job, *, figures=None, status=CandidateStatus.review_required):
    marker = uuid.uuid4().hex
    return QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.subjective,
        stem_text=f"题图候选题-{marker}",
        figures=figures,
        content_fingerprint=marker.ljust(64, "0"),
        hard_gate_failed=status is CandidateStatus.review_required,
        status=status,
    )


async def _reference_values(db_session, question_id):
    rows = (
        await db_session.scalars(
            select(QuestionFigureReference)
            .where(QuestionFigureReference.question_id == question_id)
            .order_by(QuestionFigureReference.position)
        )
    ).all()
    return [
        (row.position, str(row.artifact_id), row.path)
        for row in rows
    ]


def test_reference_role_is_per_position_and_old_payload_stays_unclassified():
    """确认配图角色按位置独立保存，旧载荷保持未分类且非法角色被拒绝。"""
    asset_id = uuid.uuid4()
    figures = normalize_question_figures([
        {"artifact_id": str(asset_id), "path": " stem.png ", "role": "stem"},
        {"artifact_id": str(asset_id), "path": "solution.png", "role": "solution"},
        {"artifact_id": str(asset_id), "path": "legacy.png"},
    ])
    assert [figure.get("role") for figure in figures] == ["stem", "solution", None]
    rows = _reference_rows(uuid.uuid4(), figures)
    assert [row.role for row in rows] == ["stem", "solution", None]
    assert [_row_value(row) for row in rows] == figures
    assert normalize_question_figures([{"artifact_id": str(asset_id), "path": "x", "role": None}])[0]["role"] is None
    with pytest.raises(BusinessError):
        normalize_question_figures([{"artifact_id": str(asset_id), "path": "x", "role": "answer"}])

@pytest.mark.asyncio
async def test_old_formal_question_infers_only_one_aligned_source_without_backfill():
    """确认旧正式题只推断一个对齐来源，且不做回填。"""
    from types import SimpleNamespace

    question_id = uuid.uuid4()
    asset_id = uuid.uuid4()
    old = [{"artifact_id": str(asset_id), "path": "same.png"} for _ in range(2)]
    rows = _reference_rows(question_id, old)
    candidate = SimpleNamespace(figures=[{**old[0], "role": "stem"}, {**old[1], "role": "solution"}],
                                split_evidence={"pipeline_version": "mineru-region-v1", "figure_refs": []})

    class ReadSession:
        def __init__(self, sources, mirror):
            self.sources = sources
            self.mirror = mirror
            self.calls = 0

        async def scalars(self, _statement):
            self.calls += 1
            return SimpleNamespace(all=lambda: rows if self.calls == 1 else self.sources)

        async def get(self, _model, _id):
            return SimpleNamespace(figures=self.mirror)

    assert [item.get("role") for item in await question_figure_values(ReadSession([candidate], old), question_id)] == ["stem", "solution"]
    assert [item.get("role") for item in await question_figure_values(ReadSession([candidate, candidate], old), question_id)] == [None, None]
    assert [item.get("role") for item in await question_figure_values(ReadSession([candidate], [{**old[0], "role": None}, old[1]]), question_id)] == [None, "solution"]
    cleared = normalize_question_figures([{**old[0], "role": None}, {**old[1], "role": "solution"}])
    rows[:] = _reference_rows(question_id, cleared)
    after_clear = await question_figure_values(ReadSession([candidate], cleared), question_id)
    assert after_clear == cleared  # explicit null must be present on the API/read DTO
    # Editing text without figures uses the persisted mirror and reference rows unchanged.
    after_text_save = await question_figure_values(ReadSession([candidate], cleared), question_id)
    assert after_text_save == cleared
    assert after_text_save[0]["role"] is None
    assert [row.role for row in rows] == [None, "solution"]

@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_patch_question_canonicalizes_orders_and_preserves_figures(
    client,
    db_session,
):
    """确认修改题目时题序被规范化且已有配图被保留。"""
    _, job = await _make_job(db_session)
    artifact = await _make_artifact(db_session, job)
    question = _question()
    db_session.add(question)
    await db_session.commit()
    question_id = question.id
    artifact_id = artifact.id

    patched = await client.patch(
        f"/api/v1/questions/{question_id}",
        json={
            "version": question.version,
            "figures": [
                {
                    "artifact_id": str(artifact_id).upper(),
                    "path": "  images/first.png  ",
                },
                {
                    "artifact_id": str(artifact_id).upper(),
                    "path": "images/second.png",
                },
            ],
        },
    )

    assert patched.status_code == 200, patched.text
    expected = [
        {"artifact_id": str(artifact_id), "path": "images/first.png"},
        {"artifact_id": str(artifact_id), "path": "images/second.png"},
    ]
    assert patched.json()["figures"] == expected
    assert await _reference_values(db_session, question_id) == [
        (0, str(artifact_id), "images/first.png"),
        (1, str(artifact_id), "images/second.png"),
    ]

    preserved = await client.patch(
        f"/api/v1/questions/{question_id}",
        json={
            "version": patched.json()["version"],
            "solution_text": "只修改解析，不修改题图",
        },
    )

    assert preserved.status_code == 200, preserved.text
    assert preserved.json()["figures"] == expected
    assert await _reference_values(db_session, question_id) == [
        (0, str(artifact_id), "images/first.png"),
        (1, str(artifact_id), "images/second.png"),
    ]


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_concurrent_question_patches_return_one_committed_figure_version(
    monkeypatch,
):
    """确认并发修改题目最终只提交一份配图版本。"""
    async with TestSessionLocal() as setup_session:
        _, job = await _make_job(setup_session)
        first_artifact = await _make_artifact(setup_session, job)
        second_artifact = await _make_artifact(setup_session, job)
        question = _question()
        setup_session.add(question)
        await setup_session.commit()
        question_id = question.id
        first_artifact_id = first_artifact.id
        second_artifact_id = second_artifact.id

    first_waiting = asyncio.Event()
    release_first = asyncio.Event()
    original_figure_values = questions_api.question_figure_values
    call_count = 0

    async def gated_figure_values(db, saved_question_id):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_waiting.set()
            await release_first.wait()
        return await original_figure_values(db, saved_question_id)

    monkeypatch.setattr(
        questions_api,
        "question_figure_values",
        gated_figure_values,
    )

    async def independent_session():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    from app.main import app

    app.dependency_overrides[get_async_session] = independent_session
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=USER_ID,
        role=UserRole.admin,
    )
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            first_task = asyncio.create_task(
                client.patch(
                    f"/api/v1/questions/{question_id}",
                    json={
                        "version": 1,
                        "solution_text": "first version",
                        "figures": [
                            {
                                "artifact_id": str(first_artifact_id),
                                "path": "first.png",
                            }
                        ],
                    },
                )
            )
            await asyncio.wait_for(first_waiting.wait(), timeout=5)
            second_task = asyncio.create_task(
                client.patch(
                    f"/api/v1/questions/{question_id}",
                    json={
                        "version": 2,
                        "solution_text": "second version",
                        "figures": [
                            {
                                "artifact_id": str(second_artifact_id),
                                "path": "second.png",
                            }
                        ],
                    },
                )
            )
            await asyncio.sleep(0.05)
            assert not second_task.done()
            release_first.set()
            first_response = await asyncio.wait_for(first_task, timeout=5)
            second_response = await asyncio.wait_for(second_task, timeout=5)
    finally:
        release_first.set()
        app.dependency_overrides.clear()

    assert first_response.status_code == 200, first_response.text
    assert second_response.status_code == 200, second_response.text
    assert first_response.json()["version"] == 2
    assert first_response.json()["solution_text"] == "first version"
    assert first_response.json()["figures"] == [
        {"artifact_id": str(first_artifact_id), "path": "first.png"}
    ]
    assert second_response.json()["version"] == 3
    assert second_response.json()["solution_text"] == "second version"
    assert second_response.json()["figures"] == [
        {"artifact_id": str(second_artifact_id), "path": "second.png"}
    ]


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
@pytest.mark.parametrize("clear_value", [None, []])
async def test_patch_question_null_or_empty_figures_clears_references(
    client,
    db_session,
    clear_value,
):
    """确认 figures 传 null 或空列表都会清空配图引用。"""
    _, job = await _make_job(db_session)
    artifact = await _make_artifact(db_session, job)
    question = _question(
        figures=[{"artifact_id": str(artifact.id), "path": "old.png"}]
    )
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path="old.png",
        )
    )
    await db_session.commit()
    question_id = question.id

    response = await client.patch(
        f"/api/v1/questions/{question_id}",
        json={"version": question.version, "figures": clear_value},
    )

    assert response.status_code == 200, response.text
    assert response.json()["figures"] is None
    assert await _reference_values(db_session, question_id) == []


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_patch_question_rejects_invalid_or_non_image_artifacts(
    client,
    db_session,
):
    """确认修改题目拒绝非法或非图片产物。"""
    _, job = await _make_job(db_session)
    wrong_type = await _make_artifact(
        db_session,
        job,
        artifact_type="mineru_raw_json",
    )
    wrong_mime = await _make_artifact(
        db_session,
        job,
        mime_type="application/json",
    )
    question = _question()
    db_session.add(question)
    await db_session.commit()
    question_id = question.id
    version = question.version

    invalid_payloads = [
        ({"artifact_id": str(uuid.uuid4()), "path": "missing.png"}, 400),
        ({"artifact_id": str(wrong_type.id), "path": "wrong-type.png"}, 400),
        ({"artifact_id": str(wrong_mime.id), "path": "wrong-mime.png"}, 400),
        ({"artifact_id": "not-a-uuid", "path": "bad.png"}, 422),
        (
            {
                "artifact_id": str(wrong_type.id),
                "path": "extra.png",
                "unexpected": True,
            },
            422,
        ),
    ]
    for figure, expected_status in invalid_payloads:
        response = await client.patch(
            f"/api/v1/questions/{question_id}",
            json={"version": version, "figures": [figure]},
        )
        assert response.status_code == expected_status, response.text

    assert await _reference_values(db_session, question_id) == []


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_candidate_patch_canonicalizes_figure_values(client, db_session):
    """确认候选修改会把配图取值规范化。"""
    _, job = await _make_job(db_session)
    artifact = await _make_artifact(db_session, job)
    candidate = _candidate(job)
    db_session.add(candidate)
    await db_session.commit()
    candidate_id = candidate.id
    artifact_id = artifact.id

    response = await client.patch(
        f"/api/v1/question-candidates/{candidate_id}",
        json={
            "version": candidate.version,
            "figures": [
                {
                    "artifact_id": str(artifact_id).upper(),
                    "path": "  candidate.png ",
                }
            ],
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["figures"] == [
        {"artifact_id": str(artifact_id), "path": "candidate.png"}
    ]
    saved = await db_session.get(QuestionCandidate, candidate_id)
    assert saved.figures == response.json()["figures"]


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_candidate_patch_rejects_artifact_owned_by_another_job(
    client,
    db_session,
):
    """确认候选修改拒绝属于其他任务的产物。"""
    _, source_job = await _make_job(db_session)
    _, candidate_job = await _make_job(db_session)
    artifact = await _make_artifact(db_session, source_job)
    candidate = _candidate(candidate_job)
    db_session.add(candidate)
    await db_session.commit()
    candidate_id = candidate.id
    candidate_version = candidate.version
    artifact_id = artifact.id

    response = await client.patch(
        f"/api/v1/question-candidates/{candidate_id}",
        json={
            "version": candidate_version,
            "figures": [
                {"artifact_id": str(artifact_id), "path": "foreign.png"}
            ],
        },
    )

    assert response.status_code == 400, response.text
    saved = await db_session.get(QuestionCandidate, candidate_id)
    assert saved.figures is None


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_required_approval_creates_ordered_figure_references(
    client,
    db_session,
):
    """确认必需批准会按顺序创建配图引用并建立试卷关联。"""
    paper, job = await _make_job(db_session)
    artifact = await _make_artifact(db_session, job)
    candidate = _candidate(
        job,
        figures=[
            {"artifact_id": str(artifact.id), "path": "first.png"},
            {"artifact_id": str(artifact.id), "path": "second.png"},
        ],
    )
    db_session.add(candidate)
    await db_session.commit()
    candidate_id = candidate.id
    paper_id = paper.id
    artifact_id = artifact.id

    response = await client.post(
        f"/api/v1/question-candidates/{candidate_id}/approve",
        json={"version": candidate.version},
    )

    assert response.status_code == 200, response.text
    question_id = uuid.UUID(response.json()["id"])
    assert await _reference_values(db_session, question_id) == [
        (0, str(artifact_id), "first.png"),
        (1, str(artifact_id), "second.png"),
    ]
    relation = await db_session.scalar(
        select(PaperQuestion).where(PaperQuestion.candidate_id == candidate_id)
    )
    assert relation.paper_id == paper_id
    assert relation.question_id == question_id


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_provisional_approval_replaces_existing_figure_references(
    client,
    db_session,
):
    """确认临时批准会替换既有配图引用。"""
    paper, job = await _make_job(db_session)
    old_artifact = await _make_artifact(db_session, job)
    new_artifact = await _make_artifact(db_session, job)
    candidate = _candidate(
        job,
        figures=[{"artifact_id": str(new_artifact.id), "path": "new.png"}],
        status=CandidateStatus.approved,
    )
    question = _question(
        figures=[{"artifact_id": str(old_artifact.id), "path": "old.png"}],
        quality=QuestionQuality.provisional,
    )
    db_session.add_all([candidate, question])
    await db_session.flush()
    db_session.add_all(
        [
            QuestionFigureReference(
                question_id=question.id,
                position=0,
                artifact_id=old_artifact.id,
                path="old.png",
            ),
            PaperQuestion(
                paper_id=paper.id,
                question_id=question.id,
                candidate_id=candidate.id,
                source_order=candidate.source_order,
                linked_by_job_id=job.id,
            ),
        ]
    )
    await db_session.commit()
    candidate_id = candidate.id
    question_id = question.id
    new_artifact_id = new_artifact.id

    response = await client.post(
        f"/api/v1/question-candidates/{candidate_id}/approve",
        json={
            "version": candidate.version,
            "question_version": question.version,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["id"] == str(question_id)
    assert response.json()["quality_status"] == "active"
    assert await _reference_values(db_session, question_id) == [
        (0, str(new_artifact_id), "new.png")
    ]


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_question_detail_uses_reference_table_instead_of_json_mirror(
    client,
    db_session,
):
    """确认题目详情以引用表为准，不使用 JSON 镜像。"""
    _, job = await _make_job(db_session)
    artifact = await _make_artifact(db_session, job)
    question = _question(
        figures=[{"artifact_id": str(uuid.uuid4()), "path": "stale.png"}]
    )
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path="authoritative.png",
        )
    )
    await db_session.commit()
    question_id = question.id
    artifact_id = artifact.id

    response = await client.get(f"/api/v1/questions/{question_id}")

    assert response.status_code == 200, response.text
    assert response.json()["figures"] == [
        {"artifact_id": str(artifact_id), "path": "authoritative.png"}
    ]


@pytest.mark.usefixtures("clean_question_figure_tables")
@pytest.mark.asyncio
async def test_question_figure_requires_reference_and_serves_image(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    """校验题图需先有引用才可取图，未引用时返回 404。"""
    import hashlib

    from app.config import settings
    from app.models import ImportJobStage

    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    content = b"\x89PNG\r\n\x1a\nfixture"
    digest = hashlib.sha256(content).hexdigest()
    batch = ImportBatch(created_by=uuid.uuid4(), source="local_upload", input_payload={})
    paper = Paper(paper_title="题图试卷", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    file_record = File(
        storage_key="artifacts/figure.png",
        original_filename="figure.png",
        mime_type="image/png",
        size_bytes=len(content),
        sha256=digest,
        file_type="artifact",
    )
    db_session.add_all([job, file_record])
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version="1:image:1",
        checksum=digest,
    )
    db_session.add(artifact)
    await db_session.flush()
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="含题图的问题",
        content_fingerprint="f" * 64,
        quality_status=QuestionQuality.active,
        figures=[{"path": "images/figure.png", "artifact_id": str(artifact.id)}],
    )
    unrelated = Question(
        question_type=QuestionType.subjective,
        stem_text="另一道题",
        content_fingerprint="e" * 64,
        quality_status=QuestionQuality.active,
        figures=[{"path": "forged.png", "artifact_id": str(artifact.id)}],
    )
    db_session.add_all([question, unrelated])
    await db_session.flush()
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path="images/figure.png",
        )
    )
    await db_session.commit()
    question_id = question.id
    unrelated_id = unrelated.id
    artifact_id = artifact.id
    file_id = file_record.id
    path = storage_root / file_record.storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)

    served = await client.get(
        f"/api/v1/questions/{str(question_id).upper()}/figures/"
        f"{str(artifact_id).upper()}"
    )
    denied = await client.get(
        f"/api/v1/questions/{str(unrelated_id).upper()}/figures/"
        f"{str(artifact_id).upper()}"
    )

    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/png")
    assert served.content == content
    assert denied.status_code == 404
    assert await db_session.scalar(select(File.id).where(File.id == file_id))
