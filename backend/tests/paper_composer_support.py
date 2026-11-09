"""Shared fixtures and seed helpers for the transactional composer preview tests.

Task 4 keeps its fixtures here and registers them from ``tests/conftest.py`` so the
Task 6 HTTP fixtures can be added later without importing anything undefined now.
Every generation runs on its own ``TestSessionLocal`` connection with REPEATABLE READ
set before the first SQL statement; the service itself owns the commit.
"""

from __future__ import annotations

import hashlib
import struct
import uuid
import zlib
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Sequence

import pytest

from app.auth.identity import Identity, UserRole
from app.config import settings
from app.schemas.paper_composer import GenerateInput
from app.services.paper_composer.previews import generate_preview
from tests.conftest import TestSessionLocal, USER_ID

MIB = 1024 * 1024
MAX_IMAGE_BYTES = 8 * MIB
MAX_PAPER_IMAGE_BYTES = 128 * MIB
ALGORITHM_VERSION = "composer-v1"

PAYLOAD_KEYS = {
    "question_number",
    "question_type",
    "subject",
    "stage",
    "grade",
    "stem_text",
    "options_json",
    "answer_text",
    "solution_text",
    "notes_text",
    "formulas",
    "content_provenance",
    "figures",
    "metadata",
    "sources",
    "matching_basis",
}

AUDIT_SUMMARY_KEYS = {
    "request_key",
    "payload_hash",
    "result_status",
    "counts",
    "paper_id",
    "algorithm_version",
}

QUESTION_KINDS = ("choice", "fill_blank", "subjective", "proof")


def sha256_hex(value: str | bytes) -> str:
    raw = value.encode() if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def real_png(width: int = 1, height: int = 1, color: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    """A real, decodable 8-bit RGB PNG built with the standard library only."""

    scanline = b"\x00" + bytes(color) * width
    raw = scanline * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def now() -> datetime:
    return datetime.now(timezone.utc)


def build_body(
    *,
    request_key: uuid.UUID | str | None = None,
    choice: int = 0,
    fill_blank: int = 0,
    subjective: int = 0,
    proof: int = 0,
    knowledge_mode: str = "all",
    taxonomy_version_id: uuid.UUID | str | None = None,
    knowledge_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build a strict GenerateInput payload with an explicit four-type count vector."""

    conditions: dict[str, Any] = {
        "knowledge_mode": knowledge_mode,
        "difficulty": "any",
        "counts": {
            "choice": choice,
            "fill_blank": fill_blank,
            "subjective": subjective,
            "proof": proof,
        },
    }
    if taxonomy_version_id is not None:
        conditions["taxonomy_version_id"] = str(taxonomy_version_id)
    if knowledge_ids is not None:
        conditions["knowledge_ids"] = list(knowledge_ids)
    return {
        "request_key": str(request_key or uuid.uuid4()),
        "conditions": conditions,
    }


def question_spec(
    question_type: str = "choice",
    *,
    stem: str | None = None,
    fingerprint: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """A formally eligible high-school math question spec (no import job needed)."""

    text = stem or f"已知函数 f(x)=x^2，求 f(1) 的值。{uuid.uuid4().hex[:8]}"
    spec: dict[str, Any] = {
        "question_type": question_type,
        "stem_text": text,
        "options_json": {"A": "1", "B": "2", "C": "3", "D": "4"} if question_type == "choice" else None,
        "answer_text": "1",
        "solution_text": "代入 x=1 得 1。",
        "notes_text": None,
        "formulas": {"inline": ["x^2"]},
        "content_provenance": {"provider": "test", "page": 1},
        "content_fingerprint": fingerprint or sha256_hex(text),
        "subject": "math",
        "stage": "high_school",
        "grade": "grade_10",
        "quality_status": "active",
    }
    spec.update(overrides)
    return spec


async def seed_questions(specs: Iterable[dict[str, Any]]) -> list[uuid.UUID]:
    """Insert real Question rows and commit them on an independent connection."""

    from app.models import Question, QuestionQuality, QuestionType

    ids: list[uuid.UUID] = []
    async with TestSessionLocal() as db:
        for spec in specs:
            values = dict(spec)
            values["question_type"] = QuestionType(values["question_type"])
            values["quality_status"] = QuestionQuality(values.get("quality_status", "active"))
            question = Question(**values)
            db.add(question)
            await db.flush()
            ids.append(question.id)
        await db.commit()
    return ids


async def seed_question(**overrides: Any) -> uuid.UUID:
    ids = await seed_questions([question_spec(**overrides)])
    return ids[0]


async def seed_question_with_figures(
    figure_count: int,
    *,
    root: Path,
    fingerprint: str | None = None,
) -> uuid.UUID:
    """Insert a formally eligible question with ``figure_count`` real stored figures."""

    from app.models import (
        File,
        ImportBatch,
        ImportJob,
        ImportJobStage,
        ImportJobStatus,
        ImportJobType,
        Paper,
        ProcessingArtifact,
        Question,
        QuestionFigureReference,
        QuestionQuality,
        QuestionType,
    )

    async with TestSessionLocal() as db:
        batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
        paper = Paper(
            paper_title="2026 上海高考数学模拟卷",
            source_provider="local_upload",
            exam_year=2026,
            region="上海",
            exam_type="模拟",
        )
        db.add_all([batch, paper])
        await db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
        )
        db.add(job)
        await db.flush()

        refs: list[QuestionFigureReference] = []
        for position in range(figure_count):
            raw = real_png(color=(position % 255, 10, 20))
            digest = sha256_hex(raw)
            storage_key = f"artifacts/{uuid.uuid4().hex}.png"
            path = root / storage_key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            file_record = File(
                storage_key=storage_key,
                original_filename="figure.png",
                mime_type="image/png",
                size_bytes=len(raw),
                sha256=digest,
                file_type="artifact",
            )
            db.add(file_record)
            await db.flush()
            artifact = ProcessingArtifact(
                import_job_id=job.id,
                file_id=file_record.id,
                stage=ImportJobStage.mineru,
                artifact_type="mineru_image",
                artifact_version=f"v-{uuid.uuid4().hex}",
                checksum=digest,
                artifact_metadata=None,
            )
            db.add(artifact)
            await db.flush()
            refs.append(
                QuestionFigureReference(
                    question_id=uuid.uuid4(),
                    position=position,
                    artifact_id=artifact.id,
                    path=f"images/{position}.png",
                    role="stem",
                    option_label=None,
                )
            )

        text = f"含图题 {uuid.uuid4().hex[:8]}：求图中阴影面积。"
        question = Question(
            question_type=QuestionType.choice,
            stem_text=text,
            options_json={"A": "1", "B": "2"},
            answer_text="1",
            solution_text="按图计算。",
            notes_text=None,
            formulas=None,
            content_provenance={"provider": "test", "page": 1},
            content_fingerprint=fingerprint or sha256_hex(text),
            subject="math",
            stage="high_school",
            grade="grade_10",
            quality_status=QuestionQuality.active,
            figures=None,
            created_by_job_id=job.id,
        )
        db.add(question)
        await db.flush()
        for ref in refs:
            ref.question_id = question.id
        db.add_all(refs)
        await db.flush()
        question_id = question.id
        await db.commit()
    return question_id


async def delete_questions(ids: Sequence[uuid.UUID]) -> None:
    from sqlalchemy import delete

    from app.models import Question

    async with TestSessionLocal() as db:
        await db.execute(delete(Question).where(Question.id.in_(list(ids))))
        await db.commit()


async def question_state(ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """Read the observable source-row state without touching it."""

    from sqlalchemy import select

    from app.models import Question

    async with TestSessionLocal() as db:
        rows = (
            await db.scalars(select(Question).where(Question.id.in_(list(ids))))
        ).all()
        return {
            row.id: {
                "version": row.version,
                "stem_text": row.stem_text,
                "quality_status": row.quality_status,
                "content_fingerprint": row.content_fingerprint,
                "updated_at": row.updated_at,
            }
            for row in rows
        }


async def model_call_count() -> int:
    from sqlalchemy import func, select

    from app.models import ModelCallAttempt

    async with TestSessionLocal() as db:
        return int(await db.scalar(select(func.count()).select_from(ModelCallAttempt)) or 0)


@dataclass
class ComposerState:
    papers: int
    items: int
    receipts: int
    audits: int
    snapshots: int


async def composer_state() -> ComposerState:
    from sqlalchemy import func, select

    from app.models import (
        AuditEvent,
        ComposedPaper,
        ComposedPaperItem,
        ComposerGenerationRequest,
        ComposerSnapshot,
    )

    async with TestSessionLocal() as db:
        async def count(model) -> int:
            return int(await db.scalar(select(func.count()).select_from(model)) or 0)

        return ComposerState(
            papers=await count(ComposedPaper),
            items=await count(ComposedPaperItem),
            receipts=await count(ComposerGenerationRequest),
            audits=await count(AuditEvent),
            snapshots=await count(ComposerSnapshot),
        )


async def fetch_receipt(owner_id: uuid.UUID, request_key: uuid.UUID) -> dict[str, Any] | None:
    from sqlalchemy import select

    from app.models import ComposerGenerationRequest

    async with TestSessionLocal() as db:
        row = await db.scalar(
            select(ComposerGenerationRequest).where(
                ComposerGenerationRequest.owner_id == owner_id,
                ComposerGenerationRequest.request_key == request_key,
            )
        )
        if row is None:
            return None
        return {
            "id": str(row.id),
            "owner_id": str(row.owner_id),
            "request_key": str(row.request_key),
            "payload_hash": row.payload_hash,
            "result_status": row.result_status,
            "counts": row.counts,
            "paper_id": None if row.paper_id is None else str(row.paper_id),
            "expires_at": row.expires_at,
            "created_at": row.created_at,
        }


async def fetch_paper(paper_id: uuid.UUID | str) -> dict[str, Any] | None:
    from sqlalchemy import select

    from app.models import ComposedPaper, ComposedPaperItem

    async with TestSessionLocal() as db:
        paper = await db.get(ComposedPaper, uuid.UUID(str(paper_id)))
        if paper is None:
            return None
        items = (
            await db.scalars(
                select(ComposedPaperItem)
                .where(ComposedPaperItem.paper_id == paper.id)
                .order_by(ComposedPaperItem.position)
            )
        ).all()
        return {
            "id": str(paper.id),
            "owner_id": str(paper.owner_id),
            "state": paper.state,
            "conditions": paper.conditions,
            "expanded_scope": paper.expanded_scope,
            "seed": paper.seed,
            "algorithm_version": paper.algorithm_version,
            "counts": paper.counts,
            "preview_hash": paper.preview_hash,
            "title": paper.title,
            "created_at": paper.created_at,
            "expires_at": paper.expires_at,
            "saved_at": paper.saved_at,
            "items": [
                {
                    "id": str(item.id),
                    "position": item.position,
                    "snapshot_id": str(item.snapshot_id),
                    "source_question_id": str(item.source_question_id),
                    "content_fingerprint": item.content_fingerprint,
                }
                for item in items
            ],
        }


async def fetch_audits(entity_id: uuid.UUID | str | None = None) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from app.models import AuditEvent

    async with TestSessionLocal() as db:
        statement = select(AuditEvent).order_by(AuditEvent.created_at, AuditEvent.id)
        if entity_id is not None:
            statement = statement.where(AuditEvent.entity_id == uuid.UUID(str(entity_id)))
        rows = (await db.scalars(statement)).all()
        return [
            {
                "id": str(row.id),
                "entity_type": row.entity_type,
                "entity_id": str(row.entity_id),
                "action": row.action,
                "actor_user_id": None if row.actor_user_id is None else str(row.actor_user_id),
                "actor_role": row.actor_role,
                "summary": row.identity_summary,
                "context": {
                    key: str(getattr(row, key)) for key in _audit_context_keys(row)
                },
                "changes": row.changes,
                "evidence": row.evidence,
            }
            for row in rows
        ]


def _audit_context_keys(row: Any) -> list[str]:
    return [
        key
        for key in ("paper_id", "question_id", "import_job_id", "candidate_id")
        if getattr(row, key) is not None
    ]


async def mark_paper_expired(paper_id: uuid.UUID | str, *, saved: bool = False) -> None:
    from sqlalchemy import update

    from app.models import ComposedPaper

    async with TestSessionLocal() as db:
        values: dict[str, Any] = {
            "expires_at": now() - timedelta(minutes=1),
        }
        if saved:
            values.update({"state": "saved", "saved_at": now() - timedelta(days=1)})
        await db.execute(
            update(ComposedPaper).where(ComposedPaper.id == uuid.UUID(str(paper_id))).values(**values)
        )
        await db.commit()


async def mark_paper_saved(paper_id: uuid.UUID | str, *, expires_at: datetime | None = None) -> None:
    """Move a preview to a legal saved row: title, saved_at, and the given expiry.

    The receipt is deliberately untouched: a non-empty receipt keeps the original
    paper expiry, so the test can prove replay does not depend on the receipt copy.
    """

    from sqlalchemy import update

    from app.models import ComposedPaper

    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposedPaper)
            .where(ComposedPaper.id == uuid.UUID(str(paper_id)))
            .values(
                state="saved",
                title="测试保存卷",
                saved_at=now(),
                expires_at=expires_at,
            )
        )
        await db.commit()


async def delete_paper(paper_id: uuid.UUID | str) -> None:
    from sqlalchemy import delete

    from app.models import ComposedPaper

    async with TestSessionLocal() as db:
        await db.execute(
            delete(ComposedPaper).where(ComposedPaper.id == uuid.UUID(str(paper_id)))
        )
        await db.commit()


@asynccontextmanager
async def record_statements() -> AsyncIterator[list[str]]:
    """Record SQL emitted on the test engine while a block runs."""

    from sqlalchemy import event

    from tests.conftest import engine

    statements: list[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before_cursor_execute)


@asynccontextmanager
async def repeatable_read_session() -> AsyncIterator[Any]:
    """Open an independent connection and set REPEATABLE READ before any SQL."""

    async with TestSessionLocal() as db:
        await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        yield db


@pytest.fixture
def composer_storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    return root


@pytest.fixture
def composer_actor() -> Identity:
    return Identity(user_id=USER_ID, role=UserRole.user)


@pytest.fixture
def generate_in_test_db(
    clean_business_tables: None,
    composer_storage_root: Path,
    composer_actor: Identity,
):
    """Return an async callable that generates once per independent connection."""

    async def generate(
        body: dict[str, Any],
        *,
        actor: Identity | None = None,
    ) -> dict[str, Any]:
        async with repeatable_read_session() as db:
            result = await generate_preview(
                db,
                actor=actor or composer_actor,
                body=GenerateInput.model_validate(body),
                storage_root=composer_storage_root,
            )
            return result.model_dump(mode="json")

    return generate


async def seed_selected_scope(
    stable_ids: Sequence[str] = ("kp-functions", "kp-derivative"),
    *,
    question_type: str = "choice",
) -> tuple[uuid.UUID, list[uuid.UUID], list[str]]:
    """Seed a published math taxonomy, one confirmed question and its manual assessment."""

    from app.models import (
        MetadataTaxonomyEntry,
        MetadataTaxonomyVersion,
        Question,
        QuestionMetadataAssessment,
        QuestionQuality,
        QuestionType,
    )
    from app.services.metadata.snapshot import current_snapshot_hash

    async with TestSessionLocal() as db:
        version = MetadataTaxonomyVersion(
            version_key=f"hs_math_{uuid.uuid4().hex[:12]}",
            subject="math",
            title="高中数学目录-测试",
            status="published",
            course_scopes=["hs_required"],
            source_manifest={"title": "测试目录", "version": "v1"},
            content_hash=uuid.uuid4().hex * 2,
            published_at=now(),
        )
        db.add(version)
        await db.flush()
        for stable_id in stable_ids:
            db.add(
                MetadataTaxonomyEntry(
                    taxonomy_version_id=version.id,
                    stable_id=stable_id,
                    name=stable_id,
                    description=f"{stable_id} 的测试目录说明",
                    category="knowledge",
                    parent_stable_id=None,
                    course_scope="hs_required",
                    aliases=[],
                    source_refs=[],
                    sort_order=0,
                )
            )
        await db.flush()
        text = f"设函数 f(x)=x^2，求 f(1)。{uuid.uuid4().hex[:6]}"
        question = Question(
            question_type=QuestionType(question_type),
            stem_text=text,
            options_json={"A": "1", "B": "2", "C": "3", "D": "4"},
            answer_text="1",
            solution_text="代入 x=1 即可。",
            content_fingerprint=sha256_hex(text),
            subject="math",
            stage="high_school",
            grade="grade_10",
            quality_status=QuestionQuality.active,
            knowledge_review_status="confirmed",
            knowledge_applicability="current",
        )
        db.add(question)
        await db.flush()
        snapshot_hash = await current_snapshot_hash(db, question, course_scope="hs_required")
        assessment = QuestionMetadataAssessment(
            question_id=question.id,
            run_id=None,
            source="manual",
            question_version=question.version,
            input_hash=snapshot_hash,
            knowledge_result={
                "entries": [
                    {
                        "stable_id": stable_id,
                        "category": "knowledge",
                        "role": "core",
                        "sub_question": None,
                        "evidence": [],
                        "confidence": None,
                    }
                    for stable_id in stable_ids
                ]
            },
            computed_result={"course_scope": "hs_required", "manual": True},
            taxonomy_version_id=version.id,
            taxonomy_content_hash=version.content_hash,
        )
        db.add(assessment)
        await db.flush()
        question.current_knowledge_assessment_id = assessment.id
        await db.commit()
        return version.id, [question.id], list(stable_ids)


def patch_eligible_candidates(monkeypatch: pytest.MonkeyPatch, wrapper: Any) -> None:
    """Patch the stable Task 3 pool function wherever previews may have bound it."""

    import app.services.paper_composer.previews as previews
    import app.services.paper_composer.repository as repository

    monkeypatch.setattr(repository, "eligible_candidates", wrapper)
    if hasattr(previews, "eligible_candidates"):
        monkeypatch.setattr(previews, "eligible_candidates", wrapper)


def patch_capture_question(monkeypatch: pytest.MonkeyPatch, wrapper: Any) -> None:
    """Patch the stable Task 2 capture function wherever previews may have bound it."""

    import app.services.composer_snapshots.capture as capture_module
    import app.services.paper_composer.previews as previews

    monkeypatch.setattr(capture_module, "capture_question", wrapper)
    if hasattr(previews, "capture_question"):
        monkeypatch.setattr(previews, "capture_question", wrapper)
