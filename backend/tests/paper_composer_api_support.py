"""Task 6 组卷 HTTP 契约的测试支架：真实路由、真实 JWT 与独立请求会话。

这里只放夹具与种子辅助，不导入尚不存在的路由模块：路由缺失时请求应真实返回 404，
而不是收集期 ImportError。数据库沿用 ``tests/conftest.py`` 的 questionbank_test。

每个请求使用独立 ``TestSessionLocal`` 连接，并在第一条 SQL 前设置 REPEATABLE READ，
退出时回滚残余事务；这样既贴近生产 ``get_composer_session``，也不会让多个请求共享
同一个会话。身份默认覆盖为已提交的 USER_ID/user；401 与真实 JWT 用例通过
``real_jwt`` 夹具取消覆盖并签专用测试令牌。
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Iterator, Sequence

import jwt
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, select, update

from app.auth.identity import Identity, UserRole
from app.config import settings
from app.database import get_async_session
from tests.conftest import TestSessionLocal, USER_ID
from tests.paper_composer_support import now, real_png, sha256_hex

TEST_JWT_SECRET = "task6-http-test-secret-0123456789abcdef"
OTHER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
ADMIN_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a3")
TITLE = "2026 上海高考数学模拟卷"


def token_for(
    user_id: uuid.UUID | str,
    role: UserRole | str = UserRole.user,
    *,
    secret: str = TEST_JWT_SECRET,
    expires_in: timedelta = timedelta(hours=1),
) -> str:
    """签一枚仅用于本任务测试的 JWT，不读取任何真实凭证。"""

    role_value = role.value if isinstance(role, UserRole) else role
    payload = {
        "user_id": str(user_id),
        "role": role_value,
        "exp": datetime.now(timezone.utc) + expires_in,
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@contextmanager
def acting_as(
    user_id: uuid.UUID,
    role: UserRole = UserRole.user,
) -> Iterator[None]:
    """临时替换请求身份，退出时恢复 composer_client 的默认覆盖。"""

    from app.api.dependencies import get_current_identity
    from app.main import app

    previous = app.dependency_overrides.get(get_current_identity)
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=user_id, role=role
    )
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_identity, None)
        else:
            app.dependency_overrides[get_current_identity] = previous


@pytest_asyncio.fixture
async def composer_client(
    clean_business_tables: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    """真实 app + 每请求独立 RR 会话 + tmp storage，覆盖可完整恢复。"""

    from app.api.dependencies import get_current_identity
    from app.main import app
    from app.services.paper_composer.session import get_composer_session

    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")

    saved_overrides = dict(app.dependency_overrides)

    async def override_session():
        async with TestSessionLocal(autoflush=False) as db:
            await db.connection(
                execution_options={"isolation_level": "REPEATABLE READ"}
            )
            try:
                yield db
            finally:
                if db.in_transaction():
                    await db.rollback()

    def override_identity() -> Identity:
        return Identity(user_id=USER_ID, role=UserRole.user)

    app.dependency_overrides[get_composer_session] = override_session
    app.dependency_overrides[get_async_session] = override_session
    app.dependency_overrides[get_current_identity] = override_identity

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved_overrides)


@pytest.fixture
def real_jwt(
    composer_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """取消身份覆盖，让请求真正经过 get_current_identity 验签。"""

    from app.api.dependencies import get_current_identity
    from app.main import app

    previous = app.dependency_overrides.pop(get_current_identity, None)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    try:
        yield
    finally:
        if previous is not None:
            app.dependency_overrides[get_current_identity] = previous


async def generate(client: AsyncClient, body: dict[str, Any]) -> Response:
    return await client.post("/api/v1/paper-composer/previews", json=body)


async def save(
    client: AsyncClient,
    paper_id: uuid.UUID | str,
    preview_hash: str,
    *,
    title: str = TITLE,
) -> Response:
    return await client.post(
        f"/api/v1/paper-composer/previews/{paper_id}/save",
        json={"title": title, "preview_hash": preview_hash},
    )


def error_code(response: Response) -> str | None:
    body = response.json()
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    return error.get("code") if isinstance(error, dict) else None


def figure_ids(view: dict[str, Any]) -> dict[str, list[uuid.UUID]]:
    """按 role 收集公开 figure_id（即独立 ComposerResource.id）。"""

    collected: dict[str, list[uuid.UUID]] = {}
    for item in view["items"]:
        for figure in item["snapshot"]["figures"]:
            collected.setdefault(figure["role"], []).append(
                uuid.UUID(figure["artifact_id"])
            )
    return collected


@dataclass(frozen=True)
class SeededFigureQuestion:
    question_id: uuid.UUID
    png_by_role: dict[str, bytes]
    storage_keys: dict[str, str]


async def seed_two_source_question(*, root: Path) -> SeededFigureQuestion:
    """真实一题两图：stem 来自 mineru_image，solution 来自 question_figure。"""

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

    png_by_role: dict[str, bytes] = {}
    storage_keys: dict[str, str] = {}
    async with TestSessionLocal() as db:
        batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
        paper = Paper(
            paper_title=TITLE,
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

        bundle_hash = sha256_hex(f"bundle-{uuid.uuid4().hex}")
        question_key = f"q-{uuid.uuid4().hex[:8]}"
        refs: list[QuestionFigureReference] = []
        for position, role in enumerate(("stem", "solution")):
            raw = real_png(color=(30 + position * 20, 40, 50))
            digest = sha256_hex(raw)
            storage_key = f"artifacts/{uuid.uuid4().hex}.png"
            path = root / storage_key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            png_by_role[role] = raw
            storage_keys[role] = storage_key
            file_record = File(
                storage_key=storage_key,
                original_filename=f"{role}.png",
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
                stage=(
                    ImportJobStage.mineru
                    if role == "stem"
                    else ImportJobStage.extracting_questions
                ),
                artifact_type="mineru_image" if role == "stem" else "question_figure",
                artifact_version=f"v-{uuid.uuid4().hex}",
                checksum=digest,
                artifact_metadata=(
                    None
                    if role == "stem"
                    else {
                        "question_key": question_key,
                        "figure_id": f"figure-{position}",
                        "source_part_id": f"p{position + 1:02d}",
                        "page_no": 1,
                        "rect": [0, 0, 10, 10],
                        "kind": "figure",
                        "source_sha256": digest,
                        "bundle_hash": bundle_hash,
                        "derived_from": "confirmed_part_png",
                    }
                ),
            )
            db.add(artifact)
            await db.flush()
            refs.append(
                QuestionFigureReference(
                    question_id=uuid.uuid4(),
                    position=position,
                    artifact_id=artifact.id,
                    path=f"images/{role}.png",
                    role=role,
                    option_label=None,
                )
            )

        stem = f"含两来源题图 {uuid.uuid4().hex[:8]}：求图中阴影面积。"
        question = Question(
            question_type=QuestionType.choice,
            stem_text=stem,
            options_json={"A": "1", "B": "2"},
            answer_text="1",
            solution_text="按图计算。",
            formulas=None,
            content_provenance={"provider": "test", "page": 1},
            content_fingerprint=sha256_hex(stem),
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
    return SeededFigureQuestion(
        question_id=question_id,
        png_by_role=png_by_role,
        storage_keys=storage_keys,
    )


async def delete_source_question(question_id: uuid.UUID) -> None:
    """删掉受控源题及其 File/artifact/job，模拟来源被清理。"""

    from app.models import (
        File,
        ImportJob,
        ProcessingArtifact,
        Question,
        QuestionFigureReference,
    )

    async with TestSessionLocal() as db:
        refs = (
            await db.scalars(
                select(QuestionFigureReference).where(
                    QuestionFigureReference.question_id == question_id
                )
            )
        ).all()
        artifacts = (
            await db.scalars(
                select(ProcessingArtifact).where(
                    ProcessingArtifact.id.in_([ref.artifact_id for ref in refs])
                )
            )
        ).all()
        file_ids = [artifact.file_id for artifact in artifacts]
        job_ids = {artifact.import_job_id for artifact in artifacts}
        await db.execute(delete(Question).where(Question.id == question_id))
        await db.execute(
            delete(ProcessingArtifact).where(
                ProcessingArtifact.id.in_([artifact.id for artifact in artifacts])
            )
        )
        if file_ids:
            await db.execute(delete(File).where(File.id.in_(file_ids)))
        if job_ids:
            await db.execute(delete(ImportJob).where(ImportJob.id.in_(job_ids)))
        await db.commit()


async def set_saved_at(paper_id: uuid.UUID | str, when: datetime) -> None:
    from app.models import ComposedPaper

    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposedPaper)
            .where(ComposedPaper.id == uuid.UUID(str(paper_id)))
            .values(saved_at=when)
        )
        await db.commit()


async def seed_catalog(
    *,
    subject: str = "math",
    status: str = "published",
    course_scopes: Sequence[str] = ("hs_required",),
    content_hash: str | None = None,
    published_at: datetime | None = None,
    entries: Sequence[dict[str, Any]] = (),
    version_key: str | None = None,
) -> uuid.UUID:
    """插入一份真实目录版本及其条目；published 默认带真实发布时间。"""

    from app.models import MetadataTaxonomyEntry, MetadataTaxonomyVersion

    if status == "published" and published_at is None:
        published_at = now()
    async with TestSessionLocal() as db:
        version = MetadataTaxonomyVersion(
            version_key=version_key or f"task6_{uuid.uuid4().hex[:12]}",
            subject=subject,
            title=f"{subject} 测试目录",
            status=status,
            course_scopes=list(course_scopes),
            source_manifest={"title": "测试目录", "version": "v1"},
            content_hash=content_hash or uuid.uuid4().hex * 2,
            published_at=published_at,
        )
        db.add(version)
        await db.flush()
        for entry in entries:
            db.add(
                MetadataTaxonomyEntry(
                    taxonomy_version_id=version.id,
                    stable_id=entry["stable_id"],
                    name=entry.get("name", entry["stable_id"]),
                    description=entry.get("description", f"{entry['stable_id']} 的说明"),
                    category=entry.get("category", "knowledge"),
                    parent_stable_id=entry.get("parent_stable_id"),
                    course_scope=entry.get("course_scope", "hs_required"),
                    aliases=entry.get("aliases", []),
                    source_refs=entry.get("source_refs", []),
                    sort_order=entry.get("sort_order", 0),
                )
            )
        await db.commit()
        return version.id
