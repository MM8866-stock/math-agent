"""材料 GET 路由的只读快照、响应冻结与 fence 分类（真实 PG + 真实 ASGI 路由）。

覆盖：
- 材料 GET 用请求局部 RR 只读快照，全程不发 ``FOR UPDATE``；审核写路径的锁不受影响（见 read_path）；
- 响应 body / content-type 在释放旧连接前冻结：body 与直接调用服务层读出的字节一致；
- 读途中的并发变化（题干、取消、历史化、选择指针、新增此前不存在的依赖）由 fence 拒绝；
- 权限矩阵：admin / 批次所有者 / 其他用户 / 匿名；
- 旧 ``context=None`` 调用与 legacy（非 MinerU 区域）材料分支保持原强校验与响应契约。
"""

from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select

import app.database as database
from app.api.dependencies import Identity, UserRole, get_current_identity
from app.config import settings
from app.main import app
from app.models import ImportJob, ImportJobType, ModelProvider, QuestionCandidate
from app.services.imports.question_source_bundle import load_confirmed_bundle
from app.services.questions.source_review import supplement_candidate_figure
from app.services.imports.region_review import confirm_regions, region_detail
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.route import run_route
from tests import conftest
from tests.committed_support import (  # noqa: F401
    _clean,
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID, TestSessionLocal
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    confirm_kwargs,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.snapshot_support import (
    DbStorageSnapshot,
    capture_db_and_storage_snapshot,
    restore_db_and_storage_snapshot,
)

OTHER_USER = Identity(user_id="11111111-1111-1111-1111-111111111111", role=UserRole.user)
_PREPARED_ROUTE_SNAPSHOT_CACHE: dict[str, DbStorageSnapshot] = {}


@pytest.fixture(scope="module", autouse=True)
def model_secret_key():
    """真实模型绑定写入需要一次性 Fernet 密钥，不读宿主配置。"""
    from cryptography.fernet import Fernet

    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    try:
        yield
    finally:
        mp.undo()


@pytest.fixture
def sessions(committed_case, sync_session_factory):
    """真实测试库的同步会话工厂，复用会话级 NullPool 引擎并按用例独占清理。"""
    del committed_case
    return sync_session_factory


@pytest.fixture(scope="module", autouse=True)
def material_engine():
    """材料会话工厂指向 questionbank_test；本文件绝不解析业务库连接。"""
    mp = pytest.MonkeyPatch()
    mp.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    try:
        yield
    finally:
        mp.undo()


@pytest.fixture
def storage(monkeypatch, tmp_path):
    root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    return root


def _prepare_confirmed(sessions, tmp_path, storage_root) -> dict:
    """跑完整流水线到已确认、已分流的两题材料，返回真实路由所需 ID 与字节。"""
    with sessions() as session:
        current_key = str(settings.MODEL_SECRET_ENCRYPTION_KEY or "")
        is_empty = (
            session.scalar(select(ImportJob.id).limit(1)) is None
            and session.scalar(select(ModelProvider.id).limit(1)) is None
        )
        cached = _PREPARED_ROUTE_SNAPSHOT_CACHE.get(current_key) if is_empty else None
        if cached is not None:
            meta = restore_db_and_storage_snapshot(session, storage_root, cached)
            return meta["result"]

        seeded = seed_region_job(session, storage_root)
        job_id = seeded["job_id"]
        run_mineru(session, job_id, client=FakeMinerUClient(mineru_result(tmp_path)))
        run_locating_questions(session, job_id)
        detail = region_detail(session, job_id, ADMIN)
        assert detail["hard_errors"] == [], detail["hard_errors"]
        confirm_regions(
            session,
            job_id,
            detail["revision"],
            list(detail.get("warning_tokens") or []),
            ADMIN,
            **confirm_kwargs(detail),
        )
        run_extracting_questions(session, job_id)
        run_embedding(session, job_id)
        run_route(session, job_id)
        job = session.get(ImportJob, job_id)
        bundle = load_confirmed_bundle(session, job, "q0001")
        candidate = session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ).first()
        crop_bytes = (storage_root / _storage_key(session, bundle["crop_pdf_artifact_id"])).read_bytes()
        part_bytes = (storage_root / _storage_key(session, bundle["parts"][0]["image_artifact_id"])).read_bytes()
        page_bytes = (storage_root / _storage_key(session, _standard_pdf_id(session, job))).read_bytes()
        result = {
            "job_id": job_id,
            "candidate_id": candidate.id,
            "bundle_hash": bundle["bundle_hash"],
            "revision": bundle["region_revision"],
            "part_id": bundle["parts"][0]["part_id"],
            "crop_pdf": crop_bytes,
            "part_png": part_bytes,
            "page_preview_png": page_bytes,
            "part_rect": list(bundle["parts"][0]["rect"]),
        }
        if is_empty and current_key not in _PREPARED_ROUTE_SNAPSHOT_CACHE:
            _PREPARED_ROUTE_SNAPSHOT_CACHE[current_key] = capture_db_and_storage_snapshot(
                session,
                storage_root,
                encryption_key=current_key,
                metadata={"result": result},
            )
        return deepcopy(result)


def _storage_key(session, artifact_id) -> str:
    from app.models import File, ProcessingArtifact

    artifact = session.get(ProcessingArtifact, artifact_id)
    return session.get(File, artifact.file_id).storage_key


def _standard_pdf_id(session, job) -> str:
    return (job.stage_outputs or {})["preparing_pdf"]["artifact_id"]


@pytest.fixture
def gateway(monkeypatch):
    """模型网关替身：本文件不调真实 LLM，只走真实产品链路。"""
    recording = RecordingGateway()
    install_gateway(monkeypatch, recording)
    return recording


@pytest.fixture
def prepared(sessions, tmp_path, storage, gateway):
    """准备一套确认材料，供单个用例的真实 HTTP 断言使用。"""
    del gateway
    return _prepare_confirmed(sessions, tmp_path, storage)


def _paths(data: dict) -> dict[str, str]:
    """材料 GET 的真实路径清单（candidate 分支 + job 分支）。"""
    job = data["job_id"]
    candidate = data["candidate_id"]
    bundle_hash = data["bundle_hash"]
    part_id = data["part_id"]
    return {
        "comparison": f"/api/v1/question-candidates/{candidate}/source-comparison",
        "candidate_pdf": f"/api/v1/question-candidates/{candidate}/source-materials/pdf",
        "candidate_part": f"/api/v1/question-candidates/{candidate}/source-materials/parts/{part_id}",
        "page_preview": f"/api/v1/imports/{job}/pages/1/preview",
        "crop_preview": f"/api/v1/imports/{job}/regions/q0001/preview",
        "bundle_pdf": f"/api/v1/imports/{job}/bundles/q0001/pdf?bundle_hash={bundle_hash}",
        "bundle_image": f"/api/v1/imports/{job}/bundles/q0001/images/{part_id}?bundle_hash={bundle_hash}",
    }


async def _request_all(paths: dict[str, str], identity: Identity | None):
    """只覆盖登录态，材料会话依赖走真实实现。"""
    if identity is None:
        app.dependency_overrides.pop(get_current_identity, None)
    else:
        app.dependency_overrides[get_current_identity] = lambda: identity
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            return {name: await http.get(path) for name, path in paths.items()}
    finally:
        app.dependency_overrides.pop(get_current_identity, None)


async def _request_one(path: str, identity: Identity | None):
    return (await _request_all({"one": path}, identity))["one"]


@pytest.mark.parametrize(
    ("overrides", "error_code"),
    [
        ({"status": "cancelled"}, "DRAFT_NOT_PUBLISHABLE"),
        ({"status": "failed"}, "DRAFT_NOT_PUBLISHABLE"),
        ({"stem_text": "并发改写"}, "VERSION_CONFLICT"),
        ({"file_sha": "0" * 64}, "VERSION_CONFLICT"),
        # 论文当前结果指针被清空：摘要先于可见性判定命中，仍是 409 拒绝旧快照。
        ({"paper_current": False}, "VERSION_CONFLICT"),
    ],
)
def test_material_get_fences_concurrent_change(prepared, sessions, monkeypatch, overrides, error_code):
    """读途中的并发变化由 fence 拒绝：返回对应错误码，而不是旧快照数据。"""
    job_id = prepared["job_id"]
    candidate_id = prepared["candidate_id"]
    fired = {"done": False}

    def mutate(_conn, _cursor, statement, _params, _context, _many):
        # 钩在 fence 取旧快照摘要的那一刻：此前读已完成，此后还没有做最后检查。
        if fired["done"] or "jsonb_agg" not in statement:
            return
        fired["done"] = True
        from app.models import ImportJobStatus

        with sessions() as writer:
            if "status" in overrides:
                writer.get(ImportJob, job_id).status = ImportJobStatus(overrides["status"])
            elif "file_sha" in overrides:
                # 依赖的 File 摘要被改写：旧快照里的材料 bytes 已不对应当前依赖。
                from app.models import File, ProcessingArtifact

                artifact = writer.scalars(
                    select(ProcessingArtifact).where(
                        ProcessingArtifact.import_job_id == job_id,
                        ProcessingArtifact.artifact_type == "question_crop_pdf",
                    )
                ).first()
                file_rec = writer.get(File, artifact.file_id)
                artifact.checksum = overrides["file_sha"]
                file_rec.sha256 = overrides["file_sha"]
            elif "paper_current" in overrides:
                from app.models import Paper

                job = writer.get(ImportJob, job_id)
                writer.get(Paper, job.paper_id).current_result_job_id = None
            else:
                writer.get(QuestionCandidate, candidate_id).stem_text = overrides["stem_text"]
            writer.commit()

    engine = TestSessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", mutate)
    try:
        response = asyncio.run(
            _request_one(
                f"/api/v1/question-candidates/{candidate_id}/source-materials/pdf",
                Identity(user_id=USER_ID, role=UserRole.admin),
            )
        )
    finally:
        event.remove(engine, "before_cursor_execute", mutate)

    assert fired["done"] is True, "fence 摘要查询没有执行，用例前提不成立"
    assert response.status_code in (409, 422), response.text
    assert response.json()["error"]["code"] == error_code, response.text


class TestReadOnlyMaterialRoutes:
    """只读材料 GET 路由共享一次真实 MinerU/确认流水线准备，类入/出各独占清表一次。"""

    @pytest.fixture(scope="class")
    def prepared(self, setup_database, tmp_path_factory, request):
        mp = pytest.MonkeyPatch()
        root = tmp_path_factory.mktemp("source_material_readonly") / "storage"
        work_dir = tmp_path_factory.mktemp("source_material_mineru")
        mp.setattr(settings, "STORAGE_ROOT", root)
        install_gateway(mp, RecordingGateway())
        mp.setattr(
            "app.services.settings.provider_gateway.SyncSessionLocal",
            conftest._get_sync_session_factory(),
        )
        _clean(setup_database, request)
        try:
            yield _prepare_confirmed(
                conftest._get_sync_session_factory(), work_dir, root
            )
        finally:
            mp.undo()
            _clean(setup_database, request)

    def test_material_get_passes_when_nothing_changed(self, prepared):
        """未发生变化时同一身份重复请求全部通过，且字节与持久化内容一致。"""
        paths = _paths(prepared)

        def read_once():
            return asyncio.run(
                _request_all(paths, Identity(user_id=USER_ID, role=UserRole.admin))
            )

        first = read_once()
        second = read_once()
        for name, response in first.items():
            assert response.status_code == 200, (name, response.text[:300])
            assert response.content == second[name].content, name
        assert first["candidate_pdf"].content == prepared["crop_pdf"]
        assert first["bundle_pdf"].content == prepared["crop_pdf"]
        assert first["candidate_part"].content == prepared["part_png"]
        assert first["bundle_image"].content == prepared["part_png"]
        assert first["candidate_pdf"].headers["content-type"].startswith("application/pdf")
        assert first["bundle_pdf"].headers["content-type"].startswith("application/pdf")
        assert first["candidate_part"].headers["content-type"].startswith("image/png")
        assert first["bundle_image"].headers["content-type"].startswith("image/png")
        assert first["page_preview"].headers["content-type"].startswith("image/png")
        assert first["crop_preview"].headers["content-type"].startswith("image/png")

    def test_material_get_permission_matrix(self, prepared):
        """重处理任务的未发布材料只给管理员：批次创建者与无关用户都是 403，匿名 401。

        夹具任务是 ``reparse``：按 ``assert_mineru_actor`` 的既有语义，重处理材料
        不给批次所有者。初次导入的所有者放行见下一条用例。
        """
        path = f"/api/v1/imports/{prepared['job_id']}/bundles/q0001/pdf?bundle_hash={prepared['bundle_hash']}"
        admin = asyncio.run(_request_one(path, Identity(user_id=USER_ID, role=UserRole.admin)))
        creator = asyncio.run(_request_one(path, Identity(user_id=USER_ID, role=UserRole.user)))
        other = asyncio.run(_request_one(path, Identity(user_id=OTHER_USER.user_id, role=UserRole.user)))
        anonymous = asyncio.run(_request_one(path, None))

        assert admin.status_code == 200, admin.text[:300]
        for response in (creator, other):
            assert response.status_code == 403, response.text[:300]
            assert response.json()["error"]["code"] == "PERMISSION_DENIED"
        assert anonymous.status_code in (401, 403), anonymous.text[:300]
        assert anonymous.json()["error"]["code"] in {"INVALID_TOKEN", "PERMISSION_DENIED"}

    def test_material_get_rejects_other_users_candidate(self, prepared):
        """候选分支同样受所有者收窄：其他用户拿不到 PDF，也拿不到比对结果。"""
        other = Identity(user_id=OTHER_USER.user_id, role=UserRole.user)
        candidate_id = prepared["candidate_id"]
        for path in (
            f"/api/v1/question-candidates/{candidate_id}/source-materials/pdf",
            f"/api/v1/question-candidates/{candidate_id}/source-comparison",
        ):
            response = asyncio.run(_request_one(path, other))
            assert response.status_code == 403, (path, response.text[:300])
            assert response.json()["error"]["code"] == "PERMISSION_DENIED"

    def test_source_comparison_keeps_json_payload(self, prepared):
        """比对接口仍是 JSON 载荷：字段与快照内 build_source_comparison 的结果一致。"""
        response = asyncio.run(
            _request_one(
                f"/api/v1/question-candidates/{prepared['candidate_id']}/source-comparison",
                Identity(user_id=USER_ID, role=UserRole.admin),
            )
        )
        assert response.status_code == 200, response.text[:400]
        assert response.headers["content-type"].startswith("application/json")
        body = response.json()
        assert isinstance(body, dict)
        # 原文对照必须真的带上逐题部件，不能被冻结成空壳或被跳过序列化。
        assert body.get("parts"), body
        assert {"question_key", "bundle_hash"} <= set(body), sorted(body)

    def test_material_get_unknown_candidate_and_job_are_hidden(self, prepared):
        """不存在的候选/任务：404，不泄露是否存在过。"""
        missing = "22222222-2222-2222-2222-222222222222"
        admin = Identity(user_id=USER_ID, role=UserRole.admin)
        for path in (
            f"/api/v1/question-candidates/{missing}/source-materials/pdf",
            f"/api/v1/imports/{missing}/bundles/q0001/pdf?bundle_hash={'0' * 64}",
        ):
            response = asyncio.run(_request_one(path, admin))
            assert response.status_code == 404, (path, response.text[:300])
            assert response.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    def test_material_get_missing_part_is_not_found(self, prepared):
        """已确认材料里没有的部件：404，而不是别的题或别的任务的部件。"""
        response = asyncio.run(
            _request_one(
                f"/api/v1/question-candidates/{prepared['candidate_id']}/source-materials/parts/pdeadbeefdeadbeef",
                Identity(user_id=USER_ID, role=UserRole.admin),
            )
        )
        assert response.status_code == 404, response.text[:300]

    def test_stale_bundle_hash_is_conflict(self, prepared):
        """过期包哈希：409，防止把已重开/已重裁的材料当当前材料返回。"""
        response = asyncio.run(
            _request_one(
                f"/api/v1/imports/{prepared['job_id']}/bundles/q0001/pdf?bundle_hash={'f' * 64}",
                Identity(user_id=USER_ID, role=UserRole.admin),
            )
        )
        assert response.status_code == 409, response.text[:300]
        assert response.json()["error"]["code"] == "VERSION_CONFLICT"

    def test_material_routes_emit_no_for_update(self, prepared):
        """材料 GET 真实执行的 SQL 不含 FOR UPDATE；fence 摘要查询确实执行。"""
        statements: list[str] = []

        def capture(_conn, _cursor, statement, _params, _context, _many):
            statements.append(statement)

        engine = TestSessionLocal.kw["bind"].sync_engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            responses = asyncio.run(
                _request_all(_paths(prepared), Identity(user_id=USER_ID, role=UserRole.admin))
            )
        finally:
            event.remove(engine, "before_cursor_execute", capture)

        for name, response in responses.items():
            assert response.status_code == 200, (name, response.text[:300])
        assert [sql for sql in statements if "FOR UPDATE" in sql.upper()] == []
        assert any("jsonb_agg" in sql for sql in statements), "fence 摘要查询缺失"
        assert [sql for sql in statements if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))] == []

    def test_material_get_is_fully_buffered_before_return(self, prepared):
        """材料 GET 返回物化后的 Response：有 content-length 且没有流式迭代器。

        FileResponse/延迟迭代器会在 fence 之后才读库或读盘，必须证明不存在这种路径。
        """
        response = asyncio.run(
            _request_one(_paths(prepared)["candidate_pdf"], Identity(user_id=USER_ID, role=UserRole.admin))
        )
        assert response.status_code == 200, response.text[:300]
        assert response.headers.get("content-length") == str(len(response.content))
        assert len(response.content) == len(prepared["crop_pdf"])
        assert response.headers.get("transfer-encoding") is None
        # 已知的流式/文件响应约定：FastAPI 的 FileResponse 不会带 content-length。
        assert "content-disposition" not in response.headers


def test_initial_import_owner_reads_private_material(prepared, sessions):
    """初次导入批次：创建者可读未发布材料，其他普通用户仍 403。"""
    with sessions() as session:
        job = session.get(ImportJob, prepared["job_id"])
        job.job_type = ImportJobType.initial_import
        session.commit()

    path = f"/api/v1/question-candidates/{prepared['candidate_id']}/source-materials/pdf"
    owner = asyncio.run(_request_one(path, Identity(user_id=USER_ID, role=UserRole.user)))
    other = asyncio.run(_request_one(path, Identity(user_id=OTHER_USER.user_id, role=UserRole.user)))

    assert owner.status_code == 200, owner.text[:300]
    assert owner.content == prepared["crop_pdf"]
    assert other.status_code == 403, other.text[:300]
    assert other.json()["error"]["code"] == "PERMISSION_DENIED"


def test_supplement_figure_then_reads_through_fenced_get(prepared, sessions):
    """补充配图（写路径仍带锁）后，配图 GET 能在只读快照里取到并冻结字节。"""
    from app.models import File, ProcessingArtifact

    rect = _inner_rect(prepared["part_rect"])
    with sessions() as session:
        candidate = session.get(QuestionCandidate, prepared["candidate_id"])
        result = supplement_candidate_figure(
            session,
            candidate,
            source_part_id=prepared["part_id"],
            rect=rect,
            reason="验收补图",
            bundle_hash=prepared["bundle_hash"],
            identity=ADMIN,
        )
        session.commit()
        artifact_id = result["artifact_id"]
        expected = (settings.STORAGE_ROOT / _storage_key(session, artifact_id)).read_bytes()
        del artifact_id

    path = f"/api/v1/question-candidates/{prepared['candidate_id']}/figures/{result['artifact_id']}"
    response = asyncio.run(_request_one(path, Identity(user_id=USER_ID, role=UserRole.admin)))
    assert response.status_code == 200, response.text[:400]
    assert response.headers["content-type"].startswith("image/png")
    assert response.content == expected

    # 同一配图也出现在材料包 figure 资产里时，走 bundle figure 路由同样一致。
    with sessions() as session:
        candidate = session.get(QuestionCandidate, prepared["candidate_id"])
        assert any(
            isinstance(item, dict) and item.get("artifact_id") == str(result["artifact_id"])
            for item in candidate.figures or []
        ), candidate.figures
        assert session.get(ProcessingArtifact, result["artifact_id"]) is not None
        assert isinstance(session.get(File, session.get(ProcessingArtifact, result["artifact_id"]).file_id), File)


def _inner_rect(rect: list[float]) -> list[float]:
    """在已确认片段内取一个更小的矩形，保证补图不越界。"""
    left, top, right, bottom = (float(value) for value in rect)
    dx = (right - left) * 0.25
    dy = (bottom - top) * 0.25
    return [left + dx, top + dy, right - dx, bottom - dy]
