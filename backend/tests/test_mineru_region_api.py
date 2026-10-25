"""第一次审核 API 的形状、显式 legacy 兼容与 MinerU 入口开关；落库用例使用隔离测试库。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import fitz
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.api.imports import ReprocessRequest, RegionConfirmRequest, RegionReopenRequest, ZjwBatchRequest, router
from app.clients.split_constants import QUESTION_SPLIT_PURPOSE
from app.config import settings
from app.database import get_async_session
from app.main import app
from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelProviderModel,
    Paper,
    QuestionCandidate,
)
from app.schemas.imports import FileImportResponse
from app.services.imports.recognition import PIPELINE_LEGACY, PIPELINE_MINERU_REGION, PIPELINE_REGION, freeze_region_selection
from app.utils.errors import BusinessError
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal, USER_ID


def test_region_routes_cover_bundle_resources_and_c1_figure_alias():
    """确认区域路由覆盖资源下载与 C1 图片别名路径。"""
    paths = {route.path for route in router.routes}
    assert "/imports/{job_id}/regions/reopen" in paths
    assert "/imports/{job_id}/bundles/{question_key}/pdf" in paths
    assert "/imports/{job_id}/bundles/{question_key}/images/{part_id}" in paths
    assert "/imports/{job_id}/bundles/{question_key}/figures/{figure_id}" in paths
    assert "/imports/{job_id}/question-source-bundles/{question_key}/figures/{figure_id}" in paths
    assert "/imports/{job_id}/pages/{page_no}/preview" in paths


def test_confirm_request_keeps_legacy_body_and_accepts_review_fields():
    """确认确认请求保留旧版请求体字段，并接受审核相关字段。"""
    legacy = RegionConfirmRequest(expected_revision=1)
    assert legacy.accepted_warnings == []
    assert legacy.evidence_hash is None
    assert legacy.page_reviewed is None
    assert legacy.bundle_hashes is None
    reviewed = RegionConfirmRequest(
        expected_revision=2,
        accepted_warnings=["r2:token"],
        evidence_hash="a" * 64,
        page_reviewed=[1, 2],
        accepted_warning_reasons=[{"token": "r2:token", "reason": "已核对"}],
        bundle_hashes={"q0001": "b" * 64},
    )
    assert reviewed.page_reviewed == [1, 2]
    assert RegionReopenRequest(expected_revision=3).expected_revision == 3
    assert ZjwBatchRequest(urls="https://example.test/paper").pipeline_version is None
    assert ReprocessRequest(mode="reparse").pipeline_version is None


async def test_new_pipeline_stays_closed_until_the_setting_is_enabled(monkeypatch):
    # 显式关闭：本机 .env 可能为验证真实链路而打开入口，用例不该依赖环境取值。
    """关闭的是 MinerU 新入口；不传库只断言开关，显式历史路径的冻结由真实库用例覆盖。"""
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", False)
    with pytest.raises(BusinessError, match="尚未开放"):
        await freeze_region_selection(None, "vision_llm", version=PIPELINE_MINERU_REGION)


async def test_create_routes_forward_optional_pipeline_version(monkeypatch):
    """确认创建与重跑路由把可选的 pipeline_version 透传下去。"""
    captured = {}

    async def fake_submit(db, *, file, metadata, identity, recognition_mode=None, pipeline_version=None, review_mode="manual", source_edition=None):
        captured["file"] = pipeline_version
        captured["file_edition"] = source_edition
        return _response()

    async def fake_zjw(db, **kwargs):
        captured["zjw"] = kwargs["pipeline_version"]
        captured["zjw_edition"] = kwargs["source_edition"]
        return type("Batch", (), {
            "id": uuid.uuid4(),
            "execution_status": type("Execution", (), {"value": "idle"})(),
            "started_at": None,
            "paused_at": None,
            "completed_at": None,
            "execution_error": None,
            "discovery_status": type("Status", (), {"value": "pending"})(),
            "pages_scanned": 0,
            "discovered_count": 0,
            "created_count": 0,
            "duplicate_skipped_count": 0,
            "restricted_count": 0,
            "error_summary": None,
            "cancel_requested": False,
        })()

    async def fake_reprocess(db, **kwargs):
        captured["reprocess"] = kwargs["pipeline_version"]
        return type("Job", (), {"id": uuid.uuid4()})()

    async def fake_detail(db, job_id, *, identity):
        return {"id": str(job_id)}

    monkeypatch.setattr("app.api.imports.submit_local_pdf", fake_submit)
    monkeypatch.setattr("app.api.imports.create_zjw_batch", fake_zjw)
    monkeypatch.setattr("app.api.imports.create_reprocess_job", fake_reprocess)
    monkeypatch.setattr("app.api.imports.get_import_job", fake_detail)
    monkeypatch.setattr("app.api.imports.try_dispatch_import_job", lambda *args, **kwargs: None)
    identity = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
    from app.api import imports as imports_api

    await imports_api.import_local_pdf(
        response=type("Response", (), {"status_code": None})(),
        file=type("Upload", (), {"filename": "paper.pdf"})(),
        paper_title=None,
        subject="math",
        stage=None,
        grade=None,
        semester=None,
        exam_year=None,
        region=None,
        exam_type=None,
        recognition_mode=None,
        pipeline_version=None,
        source_edition="student",
        identity=identity,
        db=None,
    )
    await imports_api.import_zjw_batch(
        ZjwBatchRequest(urls="https://example.test/paper", pipeline_version=PIPELINE_MINERU_REGION, source_edition="annotated"),
        identity,
        None,
        dispatcher=type("Dispatcher", (), {"dispatch": staticmethod(_noop)})(),
    )
    await imports_api.reprocess_import_job(
        uuid.uuid4(),
        ReprocessRequest(mode="reparse", pipeline_version=PIPELINE_MINERU_REGION),
        identity,
        None,
    )
    assert captured == {"file": None, "file_edition": "student", "zjw": PIPELINE_MINERU_REGION, "zjw_edition": "annotated", "reprocess": PIPELINE_MINERU_REGION}


async def _noop(_batch_id):
    return None


def _response():
    job_id = uuid.uuid4()
    return FileImportResponse(
        duplicate=False,
        batch_id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        job_id=job_id,
        paper_title="paper",
        job_status="queued",
        polling_url=f"/api/v1/imports/{job_id}",
    )


def _pdf() -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "region-review")
    content = document.tobytes()
    document.close()
    return content


def _headers() -> dict[str, str]:
    token = create_jwt_token("00000000-0000-0000-0000-000000000001", "user")
    return {"Authorization": f"Bearer {token}"}

@pytest_asyncio.fixture
async def active_split_binding(clean_business_tables):
    """落库文件导入还要求活跃且启用的 question_split 绑定，本夹具只补这一条。"""

    provider = ModelProvider(
        display_name=f"test-split-provider-{uuid.uuid4()}",
        provider_type="openai",
        api_base_url="https://api.example.invalid/v1",
        api_key_ciphertext=b"test-ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    async with TestSessionLocal() as session:
        session.add(provider)
        await session.flush()
        revision = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        )
        session.add(revision)
        await session.flush()
        session.add(
            ModelProviderModel(
                provider_id=provider.id,
                model_id="test/split-model",
                display_name="test/split-model",
                supports_images=True,
                max_output_tokens=4096,
            )
        )
        await session.flush()
        binding = ModelBinding(
            purpose=QUESTION_SPLIT_PURPOSE,
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name="test/split-model",
            parameters={"timeout_seconds": 30, "max_output_tokens": 4096},
            embedding_version=f"none:{QUESTION_SPLIT_PURPOSE}:{uuid.uuid4()}",
            config_version=1,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(binding)
        await session.commit()
        yield binding.id


async def test_db_explicit_legacy_upload_works_and_explicit_mineru_is_closed(
    unauthenticated_client, db_session, tmp_path, monkeypatch, active_embedding_binding,
    active_split_binding,
):
    """显式 legacy 上传保留兼容；默认新建已走正式双路识别，不再推断为 legacy。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", False)
    omitted = await unauthenticated_client.post(
        "/api/v1/imports/file",
        headers=_headers(),
        files={"file": ("paper.pdf", _pdf(), "application/pdf")},
        data={"paper_title": "显式历史路径", "source_edition": "student", "pipeline_version": PIPELINE_LEGACY},
    )
    assert omitted.status_code == 202
    job = await db_session.get(ImportJob, uuid.UUID(omitted.json()["job_id"]))
    assert job.stage_inputs["pipeline_version"] == PIPELINE_LEGACY
    assert job.stage_inputs["source_edition"] == "student"
    detail = await unauthenticated_client.get(f"/api/v1/imports/{job.id}", headers=_headers())
    assert detail.status_code == 200
    assert detail.json()["source_edition"] == "student"
    closed = await unauthenticated_client.post(
        "/api/v1/imports/file",
        headers=_headers(),
        files={"file": ("mineru.pdf", _pdf(), "application/pdf")},
        data={"pipeline_version": PIPELINE_MINERU_REGION},
    )
    assert closed.status_code == 400
    assert closed.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "尚未开放" in closed.json()["error"]["message"]
    assert app.router is not None
    assert AsyncClient is not None
    assert ASGITransport is not None


def _import_records(pipeline_version, job_type, owner_id):
    batch = ImportBatch(id=uuid.uuid4(), created_by=owner_id)
    paper = Paper(id=uuid.uuid4(), paper_title="权限测试", source_provider="local")
    job = ImportJob(
        id=uuid.uuid4(),
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=job_type,
        status=ImportJobStatus.succeeded,
        progress=1,
        retry_count=0,
        cancel_requested=False,
        stage_inputs={"pipeline_version": pipeline_version} if pipeline_version else {},
        stage_states={
            "extract": {"bundle_hash": "ab" * 32, "stem_text": "其他用户未发布的逐题正文"},
        },
    )
    return job, paper, batch


def _batch_session(batch):
    return SimpleNamespace(
        get=lambda model, ident: batch if model is ImportBatch and ident == batch.id else None,
    )


@pytest.mark.parametrize("pipeline_version", [None, PIPELINE_LEGACY, PIPELINE_REGION, PIPELINE_MINERU_REGION])
@pytest.mark.parametrize("job_type", list(ImportJobType))
@pytest.mark.parametrize("current_result", ["none", "other", "current"])
@pytest.mark.parametrize("actor", ["owner", "other", "admin"])
async def test_import_job_detail_visibility(
    monkeypatch, pipeline_version, job_type, current_result, actor,
):
    """确认导入任务详情按所有者、任务类型与结果归属控制可见性，越权响应不泄露内容。"""
    owner_id = uuid.uuid4()
    identity = Identity(
        user_id=owner_id if actor == "owner" else uuid.uuid4(),
        role=UserRole.admin if actor == "admin" else UserRole.user,
    )
    job, paper, batch = _import_records(pipeline_version, job_type, owner_id)
    paper.current_result_job_id = {
        "none": None, "other": uuid.uuid4(), "current": job.id,
    }[current_result]
    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(one_or_none=lambda: (job, paper))),
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [batch])),
        run_sync=AsyncMock(side_effect=lambda callback: callback(_batch_session(batch))),
    )
    monkeypatch.setitem(app.dependency_overrides, get_current_identity, lambda: identity)
    monkeypatch.setitem(app.dependency_overrides, get_async_session, lambda: db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/imports/{job.id}")

    allowed = (
        pipeline_version != PIPELINE_MINERU_REGION
        or current_result == "current"
        or actor == "admin"
        or (job_type is ImportJobType.initial_import and actor == "owner")
    )
    if allowed:
        assert response.status_code == 200
        assert response.json()["stage_states"] == job.stage_states
    else:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "PERMISSION_DENIED"
        for secret in ("stage_states", "bundle_hash", "ab" * 32, "其他用户未发布的逐题正文"):
            assert secret not in response.text


@pytest.mark.parametrize("role", [UserRole.user, UserRole.admin])
async def test_import_list_visibility_is_applied_to_count_and_page(role):
    """确认导入列表的可见性条件同时作用于计数与分页查询。"""
    from sqlalchemy import or_
    from sqlalchemy.dialects import postgresql

    from app.api.imports import list_jobs
    from app.services.questions.source_review import mineru_review_visibility

    identity = Identity(user_id=uuid.uuid4(), role=role)
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=0),
        execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
    )
    result = await list_jobs(
        status=None, source=None, title=None, page=2, page_size=1, identity=identity, db=db,
    )

    def sql(statement):
        return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))

    visibility = sql(or_(Paper.current_result_job_id == ImportJob.id, mineru_review_visibility(identity)))
    count_sql = sql(db.scalar.await_args.args[0])
    page_sql = sql(db.execute.await_args.args[0])
    for statement in (count_sql, page_sql):
        assert "LEFT OUTER JOIN import_batches ON import_batches.id = import_jobs.batch_id" in statement
        assert f"WHERE {visibility}" in statement
    assert "LIMIT" not in count_sql
    assert "LIMIT 1 OFFSET 1" in page_sql
    assert result == {"items": [], "total": 0, "page": 2, "page_size": 1}


@pytest.mark.parametrize("actor", ["owner", "other", "admin"])
@pytest.mark.parametrize("job_type", list(ImportJobType))
async def test_candidate_vector_refresh_visibility(monkeypatch, actor, job_type):
    """确认候选向量刷新的可见性按角色与任务类型控制，越权时不派发。"""
    from app.api import reviews as reviews_api

    owner_id = uuid.uuid4()
    identity = Identity(
        user_id=owner_id if actor == "owner" else uuid.uuid4(),
        role=UserRole.admin if actor == "admin" else UserRole.user,
    )
    job, paper, batch = _import_records(PIPELINE_MINERU_REGION, job_type, owner_id)
    candidate = QuestionCandidate(
        id=uuid.uuid4(),
        import_job_id=job.id,
        status=CandidateStatus.review_required,
        source_order=1,
        split_evidence={"pipeline_version": PIPELINE_MINERU_REGION},
    )
    db = SimpleNamespace(
        scalar=AsyncMock(side_effect=[candidate, job, paper, job.id, candidate]),
        get=AsyncMock(return_value=job),
        run_sync=AsyncMock(side_effect=lambda callback: callback(_batch_session(batch))),
    )
    dispatch = Mock(return_value=True)
    monkeypatch.setattr(reviews_api, "try_dispatch_embedding_refresh", dispatch)
    monkeypatch.setitem(app.dependency_overrides, get_current_identity, lambda: identity)
    monkeypatch.setitem(app.dependency_overrides, get_async_session, lambda: db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/question-candidates/{candidate.id}/embedding/refresh")

    if actor == "admin" or (actor == "owner" and job_type is ImportJobType.initial_import):
        assert response.status_code == 202
        assert response.json() == {
            "candidate_id": str(candidate.id), "queued": True, "dispatch_pending": False,
        }
        dispatch.assert_called_once_with(
            candidate.id, dispatcher=reviews_api.dispatch_candidate_embedding_refresh.delay,
        )
    else:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "PERMISSION_DENIED"
        dispatch.assert_not_called()


@pytest.mark.parametrize(("route", "operation"), [("cancel_import_job", "cancel_job"), ("retry_import_job", "retry_job")])
async def test_job_control_responses_forward_identity(monkeypatch, route, operation):
    """确认取消与重试接口把身份透传给任务详情查询。"""
    from app.api import imports as imports_api

    identity = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    job = SimpleNamespace(id=uuid.uuid4())
    db = object()
    detail = AsyncMock(return_value={"id": job.id})
    monkeypatch.setattr(imports_api, operation, AsyncMock(return_value=job))
    monkeypatch.setattr(imports_api, "get_import_job", detail)
    monkeypatch.setattr(imports_api, "try_dispatch_import_job", Mock())
    await getattr(imports_api, route)(job.id, identity=identity, db=db)
    detail.assert_awaited_once_with(db, job.id, identity=identity)
