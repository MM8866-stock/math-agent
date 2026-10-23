"""导入时元数据分析选择：快照冻结、发布入队、运行期保护与幂等。

覆盖实施合同（docs/delivery/plans/2026-10-23-导入LLM分类接入实施计划.md）：
- 默认与历史任务不自动分析；PDF form 与组卷网 JSON 可选受控课程范围，null 关闭。
- 独立 ``stage_inputs.metadata_analysis`` 冻结选择与创建时模型配置，不改动识别/审核/向量配置。
- 只有新正式题发布才在同一事务写入既有 QuestionMetadataRun；待审、拒绝、重复关联不新建。
- 确定性幂等键；冻结模型缺损显式失败且不回退当前 revision；模型失败不影响已入库题目。
- 同步与异步快照共享确定性序列化，输入摘要一致（涵盖附图引用与 course_scope）。

模型出站一律用假网关，不发起真实 HTTP；不开启本机业务库开关、不发布真实目录种子。
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.api import imports as imports_api
from app.clients.split_constants import (
    METADATA_ANALYZE_PURPOSE,
    METADATA_REVIEW_PURPOSE,
)
from app.config import settings
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from app.models.model_binding import ModelBindingStatus
from app.models.question_metadata import QuestionMetadataRun
from app.services.imports import submission
from app.services.imports.execution_config import CONFIG_KEYS, execution_summary
from app.services.imports.metadata_analysis import (
    NAMESPACE,
    SCHEMA,
    describe_metadata_analysis,
    disabled_selection,
    freeze_metadata_analysis,
    selected_course_scope,
)
from app.services.metadata import jobs
from app.services.metadata.pipeline import execute_metadata_run
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from app.services.metadata.snapshot import build_question_snapshot, build_question_snapshot_sync
from app.services.questions.publishing import publish_candidate
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import create_jwt_token
from tests.test_execution_config import seed_chat
from tests.test_question_metadata_concurrency import (
    OPERATOR,
    enable_metadata,
    make_question,
)
from tests.test_question_metadata_pipeline import CATALOG_KEY, RUBRIC_KEY, FakeGateway
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("clean_business_tables")

SCOPE = "hs_required"
OTHER_SCOPE = "hs_required_plus_selective"
DETAIL_URL = "https://zujuan.xkw.com/gzsx/shijuan/950001p1.html"


# --------------------------------------------------------------------------- 夹具


@pytest.fixture(autouse=True)
async def configured_import_models(clean_business_tables, db_session, monkeypatch):
    """满足现行识别准入；保留真实上传/DB 路径，不派发真实任务。

    显式依赖 ``clean_business_tables`` 且排在 ``db_session`` 之前：setup 先清表，
    teardown 时本夹具先回滚会话、再轮到全局 TRUNCATE，避免读事务阻塞清表。
    """
    try:
        await seed_chat(db_session)
        await db_session.commit()
        monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-placeholder")
        monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
        monkeypatch.setattr(imports_api.dispatch_import_job, "delay", lambda *_: None)
        yield
    finally:
        await db_session.rollback()


@pytest.fixture
def frozen_zjw_selection(monkeypatch):
    """组卷网入口的识别配置替身；仅组卷网批次用例需要。

    替身必须声明 ``reuse_strategy``，否则创建批次会以 TypeError 变成 500。
    """

    async def freeze(db, mode, *, version=None, review_mode="manual", source_edition=None, reuse_strategy=True):
        result = {"pipeline_version": "legacy_markdown"}
        if source_edition:
            result["source_edition"] = source_edition
        return result

    monkeypatch.setattr(submission, "freeze_region_selection", freeze)


async def _prepare_metadata_models(db, monkeypatch):
    """发布目录/难度种子并建立两种用途的生效绑定，返回冻结用的真实模型配置。"""
    enable_metadata(monkeypatch)
    await db.run_sync(lambda sync: publish_taxonomy_seed(sync, version_key=CATALOG_KEY))
    await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=RUBRIC_KEY))
    provider = ModelProvider(
        display_name=f"import-metadata-{uuid.uuid4()}",
        provider_type="openai_compatible",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="sk-***test",
        is_enabled=True,
        version=1,
        created_by=OPERATOR.user_id,
        updated_by=OPERATOR.user_id,
    )
    db.add(provider)
    await db.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=b"ciphertext",
        api_key_mask="sk-***test",
        created_by=OPERATOR.user_id,
    )
    db.add(revision)
    await db.flush()
    for binding_purpose, model_name in (
        (METADATA_ANALYZE_PURPOSE, "test-model"),
        (METADATA_REVIEW_PURPOSE, "review-model"),
    ):
        db.add(
            ModelBinding(
                purpose=binding_purpose,
                status=ModelBindingStatus.active,
                provider_id=provider.id,
                provider_revision_id=revision.id,
                model_name=model_name,
                parameters={},
                config_version=1,
                is_enabled=True,
                created_by=OPERATOR.user_id,
                updated_by=OPERATOR.user_id,
            )
        )
        db.add(
            ModelProviderModel(
                provider_id=provider.id,
                model_id=model_name,
                display_name=model_name,
                max_output_tokens=2048,
            )
        )
    await db.flush()
    return provider


def _headers(user_id: uuid.UUID = USER_ID, role: str = "user") -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}


def _pdf(label: str) -> bytes:
    import fitz

    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), label)
    content = document.tobytes()
    document.close()
    return content


async def _upload(client, *, user_id: uuid.UUID = USER_ID, filename="2026徐汇期末.pdf", **data):
    return await client.post(
        "/api/v1/imports/file",
        headers=_headers(user_id),
        files={"file": (filename, _pdf(filename), "application/pdf")},
        data=data,
    )


async def _runs_for(db, key: str) -> list[QuestionMetadataRun]:
    return list(
        (
            await db.scalars(
                select(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key)
            )
        ).all()
    )


def _publish_fixture(session, *, selection, subject="math", stage="高一", paper_title="导入元数据"):
    """建批次/试卷/任务/候选；stage_inputs 只带元数据分析选择，走无标记发布路径。"""
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title=paper_title, source_provider="local_upload", subject=subject, stage=stage)
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.routing,
        stage_inputs=dict(selection),
        stage_states={},
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.subjective,
        stem_text="设函数 f(x)=x^2，求 f(1)。",
        answer_text="1",
        solution_text="代入即可。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        status=CandidateStatus.processing,
    )
    session.add(candidate)
    session.flush()
    return batch, paper, job, candidate


def _publish(session, *, paper, job, candidate, **overrides):
    kwargs = dict(
        candidate=candidate,
        paper_id=paper.id,
        job_id=job.id,
        kind="active",
        embedding_version=None,
        link_relation=False,
        copy_embedding=False,
    )
    kwargs.update(overrides)
    return publish_candidate(session, **kwargs)


# --------------------------------------------------------------- 选择解析与冻结契约


def test_disabled_selection_shape_is_explicit_off():
    """默认关闭必须是可序列化的显式结构，而不是缺键。"""
    assert disabled_selection() == {
        "schema": SCHEMA,
        "enabled": False,
        "course_scope": None,
        "model_config": {},
    }


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {NAMESPACE: None},
        {NAMESPACE: disabled_selection()},
        {"metadata_analysis": {"schema": SCHEMA, "enabled": False, "course_scope": SCOPE, "model_config": {}}},
    ],
)
def test_selected_course_scope_returns_none_for_off_or_missing(inputs):
    """历史任务（无字段）与显式关闭都视为未选择，不补开、不猜测。"""
    assert selected_course_scope(inputs) is None


@pytest.mark.parametrize(
    "value",
    [
        {"schema": "other-schema", "enabled": True, "course_scope": SCOPE, "model_config": {}},
        {"schema": SCHEMA, "enabled": "yes", "course_scope": SCOPE, "model_config": {}},
        {"schema": SCHEMA, "enabled": 1, "course_scope": SCOPE, "model_config": {}},
        {"schema": SCHEMA, "enabled": True, "course_scope": "初中", "model_config": {}},
        {"schema": SCHEMA, "enabled": True, "course_scope": "", "model_config": {}},
        {"schema": SCHEMA, "enabled": True, "course_scope": f" {SCOPE} ", "model_config": {}},
        "not-a-dict",
    ],
)
def test_selected_course_scope_rejects_invalid_snapshot(value):
    """损坏快照与非受控课程范围必须明确拒绝，不能静默当作未选择。"""
    with pytest.raises(BusinessError) as caught:
        selected_course_scope({NAMESPACE: value})
    assert caught.value.code is ErrorCode.VALIDATION_ERROR


def test_selected_course_scope_accepts_controlled_values():
    """两个受控值原样读出。"""
    for scope in (SCOPE, OTHER_SCOPE):
        value = {"schema": SCHEMA, "enabled": True, "course_scope": scope, "model_config": {}}
        assert selected_course_scope({NAMESPACE: value}) == scope


async def test_freeze_without_scope_records_disabled_without_resolving_model(db_session, monkeypatch):
    """未选择时不解析当前模型，快照保持关闭。"""
    enable_metadata(monkeypatch)
    assert await freeze_metadata_analysis(db_session, None) == disabled_selection()


@pytest.mark.parametrize("scope", ["", "初中", "hs_required ", "HS_REQUIRED", "hs_required_plus_selective "])
async def test_freeze_rejects_uncontrolled_scope(db_session, monkeypatch, scope):
    """非法课程范围在创建导入时即拒绝，不默认成高中。"""
    enable_metadata(monkeypatch)
    with pytest.raises(BusinessError) as caught:
        await freeze_metadata_analysis(db_session, scope)
    assert caught.value.code is ErrorCode.VALIDATION_ERROR


async def test_freeze_records_selection_and_creation_error_without_blocking(db_session, monkeypatch):
    """全局关闭时仍允许显式选择：冻结选择并记录创建期不可用，不阻断导入。"""
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    assert frozen["schema"] == SCHEMA and frozen["enabled"] is True
    assert frozen["course_scope"] == SCOPE
    assert frozen["creation_error"]["code"] == "metadata_config_disabled"
    assert selected_course_scope({NAMESPACE: frozen}) == SCOPE


async def test_freeze_snapshots_model_config_at_creation_time(db_session, monkeypatch):
    """开启时冻结创建期模型配置（含身份/版本/流程参数），不依赖后续解析。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    assert frozen["model_config"]["model_config_schema"] == "metadata-model-config-v1"
    model = frozen["model_config"]["model"]
    assert model["purpose"] == METADATA_ANALYZE_PURPOSE
    assert model["model_name"] == "test-model"
    # 冻结身份与版本必须齐备，缺一项发布时就无法复用当前 revision。
    for field in ("binding_id", "provider_id", "config_version", "provider_version", "process_policy_version"):
        assert model[field] is not None, field
    assert frozen["model_config"]["review_model"]["purpose"] == METADATA_REVIEW_PURPOSE


async def test_describe_metadata_analysis_reports_disabled_reason(db_session, monkeypatch):
    """全局关闭时只读选项必须显式不可用并给出原因，同时给出两个受控范围。"""
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    described = await describe_metadata_analysis(db_session)
    assert described["available"] is False
    assert described["reason"] == "题目元数据分析功能未开启；仍可正常导入"
    assert [item["value"] for item in described["scopes"]] == [SCOPE, OTHER_SCOPE]
    assert described["model_name"] is None and described["review_model_name"] is None


# ----------------------------------------------------------------- 提交接口接入契约


async def test_pdf_upload_defaults_to_no_analysis_and_keeps_other_config(
    active_embedding_binding, unauthenticated_client, db_session, tmp_path, monkeypatch, legacy_pdf_selection
):
    """PDF 默认不自动分析；元数据分析是唯一新增配置键，其余识别/审核/向量配置不变。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    response = await _upload(unauthenticated_client)
    assert response.status_code == 202, response.text
    payload = response.json()

    job = await db_session.get(ImportJob, payload["job_id"])
    batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert job.stage_inputs[NAMESPACE] == disabled_selection()
    assert batch.input_payload[NAMESPACE] == disabled_selection()
    # 未显式指定流水线（走产品默认）时同样冻结选择，说明接入与识别流水线无关。
    assert legacy_pdf_selection["requested_versions"] == [None]
    # 配置键在摘要中可见且完整；非配置键集合不受影响。
    assert "metadata_analysis" in CONFIG_KEYS
    assert execution_summary(job.stage_inputs)["complete"] is True
    values = {item["key"]: item["value"] for item in execution_summary(job.stage_inputs)["values"]}
    assert values["metadata_analysis.enabled"] == "False"
    # 关闭态 course_scope 为 None；摘要的 add() 只收录标量，None 按既有约定不入行
    # （与 review_mode 等可选键同规则），因此这里断言该键缺席而不是空串。
    assert "metadata_analysis.course_scope" not in values
    assert {k: v for k, v in batch.input_payload.items() if k not in CONFIG_KEYS} == {
        "original_filename": "2026徐汇期末.pdf",
        "paper_title": "2026徐汇期末",
        "subject": "math",
        # 未填写的可空表单字段原样落库为 None（与 test_import_file_api.py:124 的
        # 既有基线一致），产品不把它规范化为空串。
        "stage": None,
        "grade": None,
        "semester": None,
        "exam_year": None,
        "region": None,
        "exam_type": None,
        "content_hash": batch.input_payload["content_hash"],
        "size_bytes": batch.input_payload["size_bytes"],
    }


@pytest.mark.parametrize("scope", [SCOPE, OTHER_SCOPE])
async def test_pdf_upload_freezes_explicit_scope_and_does_not_change_other_config(
    active_embedding_binding, unauthenticated_client, db_session, tmp_path, monkeypatch,
    legacy_pdf_selection, scope,
):
    """显式范围写入独立子键，且与未选择的基线相比只多出该子键。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    baseline = await _upload(unauthenticated_client, filename="基线.pdf")
    assert baseline.status_code == 202, baseline.text
    baseline_job = await db_session.get(ImportJob, baseline.json()["job_id"])
    baseline_inputs = dict(baseline_job.stage_inputs)

    response = await _upload(unauthenticated_client, filename=f"{scope}.pdf", metadata_course_scope=scope)
    assert response.status_code == 202, response.text
    job = await db_session.get(ImportJob, response.json()["job_id"])
    frozen = job.stage_inputs[NAMESPACE]
    assert frozen["enabled"] is True and frozen["course_scope"] == scope
    assert selected_course_scope(job.stage_inputs) == scope

    # 只比较配置键：standard_file_id 等每次上传必然不同的任务身份键不参与。
    changed = {
        key for key in set(job.stage_inputs) | set(baseline_inputs)
        if key in CONFIG_KEYS and key != NAMESPACE
        and job.stage_inputs.get(key) != baseline_inputs.get(key)
    }
    assert changed == set()
    assert {key for key in job.stage_inputs if key not in CONFIG_KEYS} == {
        key for key in baseline_inputs if key not in CONFIG_KEYS
    }
    # 本次 legacy 夹具下这些识别/审核键本就不出现（legacy 快照只含 pipeline_version），
    # 用 get() 比较"存在则值相同、不存在则同样缺席"，不要求它们必须存在。
    for key in ("recognition_mode", "pipeline_version", "review_mode", "source_edition", "embedding_binding_snapshot"):
        assert job.stage_inputs.get(key) == baseline_inputs.get(key)


@pytest.mark.parametrize("bad", ["junior", "hs_required ", "HS_REQUIRED", "初中", "hs_required_plus"])
async def test_pdf_upload_rejects_uncontrolled_scope_without_side_effects(
    active_embedding_binding, unauthenticated_client, db_session, tmp_path, monkeypatch,
    legacy_pdf_selection, bad,
):
    """非受控值在请求校验层拒绝，且不落库。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    before = await db_session.scalar(select(func.count()).select_from(ImportJob))
    response = await _upload(unauthenticated_client, metadata_course_scope=bad)
    assert response.status_code == 422, response.text
    after = await db_session.scalar(select(func.count()).select_from(ImportJob))
    assert after == before


async def test_pdf_upload_treats_empty_scope_as_not_selected_never_as_hs_required(
    active_embedding_binding, unauthenticated_client, db_session, tmp_path, monkeypatch, legacy_pdf_selection
):
    """PDF 表单空串按"未选择"处理（关闭），绝不静默升级为高中必修。

    multipart 的空值与缺省字段在解析层不可区分；此处固定其安全语义：
    选择保持关闭，不猜测学段。
    """
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    response = await _upload(unauthenticated_client, metadata_course_scope="")
    assert response.status_code == 202, response.text
    job = await db_session.get(ImportJob, response.json()["job_id"])
    assert job.stage_inputs[NAMESPACE] == disabled_selection()
    assert selected_course_scope(job.stage_inputs) is None


async def test_zjw_batch_freezes_scope_into_payload_and_stage_inputs(frozen_zjw_selection, unauthenticated_client, db_session):
    """组卷网 JSON 可选范围：写入批次 payload，并经白名单进入任务 stage_inputs。"""
    created = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(),
        json={"urls": DETAIL_URL, "metadata_course_scope": OTHER_SCOPE},
    )
    assert created.status_code == 202, created.text
    batch = await db_session.get(ImportBatch, created.json()["batch_id"])
    assert batch.input_payload[NAMESPACE]["enabled"] is True
    assert batch.input_payload[NAMESPACE]["course_scope"] == OTHER_SCOPE

    off = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(),
        json={"urls": DETAIL_URL},
    )
    assert off.status_code == 202, off.text
    off_batch = await db_session.get(ImportBatch, off.json()["batch_id"])
    assert off_batch.input_payload[NAMESPACE] == disabled_selection()

    # 白名单转发：build_zjw_stage_inputs 必须把选择带进任务输入。
    from app.services.imports.submission import build_zjw_stage_inputs

    stage_inputs = build_zjw_stage_inputs(
        batch.input_payload,
        paper=SimpleNamespace(source_url=DETAIL_URL, canonical_url=DETAIL_URL),
        snapshot={"binding_id": "x"},
        source_request_policy=None,
    )
    assert stage_inputs[NAMESPACE] == batch.input_payload[NAMESPACE]


async def test_zjw_batch_rejects_uncontrolled_scope(frozen_zjw_selection, unauthenticated_client, db_session):
    """组卷网非法范围同样拒绝，不静默降级为默认。"""
    before = await db_session.scalar(select(func.count()).select_from(ImportBatch))
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(),
        json={"urls": DETAIL_URL, "metadata_course_scope": "初中"},
    )
    assert response.status_code == 422, response.text
    after = await db_session.scalar(select(func.count()).select_from(ImportBatch))
    assert after == before


async def test_recognition_options_exposes_metadata_analysis_entry(unauthenticated_client, monkeypatch):
    """只读选项新增 metadata_analysis；关闭时显式不可用且普通导入仍可用。"""
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    response = await unauthenticated_client.get(
        "/api/v1/imports/recognition-options", headers=_headers()
    )
    assert response.status_code == 200, response.text
    described = response.json()["metadata_analysis"]
    assert described["available"] is False
    assert described["reason"] == "题目元数据分析功能未开启；仍可正常导入"
    assert [item["value"] for item in described["scopes"]] == [SCOPE, OTHER_SCOPE]


# --------------------------------------------------------------- 发布事务内入队契约


async def test_publish_new_question_enqueues_run_in_same_transaction(db_session, monkeypatch, sync_session_factory):
    """新正式题发布在同一事务创建 queued run，幂等键与输入摘要确定。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        batch, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        assert publication.question_id is not None
        key = f"import:{job.id.hex}:{publication.question_id.hex}"

        run = session.scalar(
            select(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key)
        )
        assert run is not None
        assert run.status == "queued"
        assert run.course_scope == SCOPE
        assert run.generation == 0
        assert run.enqueued_at is not None and run.finished_at is None
        assert run.error_code is None
        assert run.config_snapshot["import_origin"] == {
            "job_id": str(job.id),
            "selection_schema": SCHEMA,
        }
        assert run.config_snapshot["model"]["purpose"] == METADATA_ANALYZE_PURPOSE
        assert run.requested_by == batch.created_by

        question = session.get(Question, publication.question_id)
        assert run.question_version == question.version
        expected = build_question_snapshot_sync(session, question, course_scope=SCOPE)
        assert run.input_hash == expected.input_hash
        assert run.input_snapshot == expected.payload
        # 未自动确认知识点/难度。
        assert question.knowledge_review_status is None
        assert question.difficulty_score is None
        session.commit()


async def test_publish_is_idempotent_and_does_not_enqueue_again(db_session, monkeypatch, sync_session_factory):
    """重复发布已关联题目走早退路径，不新建第二个 run。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        first = _publish(session, paper=paper, job=job, candidate=candidate, link_relation=True)
        key = f"import:{job.id.hex}:{first.question_id.hex}"
        session.commit()

        again = _publish(session, paper=paper, job=job, candidate=candidate, link_relation=True)
        assert again.question_id == first.question_id
        session.commit()

        runs = list(
            session.scalars(
                select(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key)
            ).all()
        )
        assert len(runs) == 1


@pytest.mark.parametrize("kind", ["review_required", "duplicate"])
async def test_publish_without_new_question_does_not_enqueue(db_session, monkeypatch, sync_session_factory, kind):
    """待审候选与重复关联都不新建分析任务。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        duplicate_target = _seed_duplicate_target(session) if kind == "duplicate" else None
        _publish(
            session,
            paper=paper,
            job=job,
            candidate=candidate,
            kind=kind,
            duplicate_question_id=duplicate_target,
            duplicate_evidence={"similarity": 0.99},
        )
        session.commit()
        total = session.scalar(select(func.count()).select_from(QuestionMetadataRun))
        assert total == 0


async def test_rollback_removes_question_and_run_together(db_session, monkeypatch, sync_session_factory):
    """发布事务回滚时 run 与题目一起回滚，不留孤儿。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        key = f"import:{job.id.hex}:{publication.question_id.hex}"
        assert session.scalar(
            select(func.count()).select_from(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key)
        ) == 1
        session.rollback()

    with sync_session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key)
        ) == 0
        assert session.get(Question, publication.question_id) is None


def _seed_duplicate_target(session) -> uuid.UUID:
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="既有题",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    session.add(question)
    session.flush()
    return question.id


# ------------------------------------------------------- 失败语义：不阻断入库、不猜测


async def test_disabled_switch_at_publish_records_failed_run_without_blocking(db_session, monkeypatch, sync_session_factory):
    """创建时开启、发布前关闭：题目照常入库，run 明确 failed，不静默跳过。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        assert publication.question_id is not None
        assert session.get(Question, publication.question_id) is not None
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "failed"
        assert run.error_code == "metadata_config_disabled"
        assert run.stop_reason == "import_analysis_unavailable"
        assert run.finished_at is not None
        session.commit()


async def test_creation_error_at_publish_records_failed_run(db_session, monkeypatch, sync_session_factory):
    """创建导入时开关关闭（creation_error）：发布仍成功，run 明确 failed。"""
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "failed" and run.error_code == "metadata_config_disabled"
        session.commit()


async def test_invalid_selection_writes_audit_and_skips_enqueue(db_session, monkeypatch, sync_session_factory):
    """坏选择写可观察审计并跳过入队，发布本身不被阻断。"""
    from app.models import AuditEvent

    await _prepare_metadata_models(db_session, monkeypatch)
    broken = {NAMESPACE: {"schema": SCHEMA, "enabled": True, "course_scope": "初中", "model_config": {}}}
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection=broken)
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        assert publication.question_id is not None
        assert session.scalar(select(func.count()).select_from(QuestionMetadataRun)) == 0
        audit = session.scalar(
            select(AuditEvent).where(AuditEvent.action == "question.metadata_enqueue_failed")
        )
        assert audit is not None
        assert audit.evidence["error_code"] == "metadata_import_config_invalid"
        session.commit()


@pytest.mark.parametrize(
    "paper_kwargs",
    [{"subject": "physics"}, {"stage": "初中"}],
)
async def test_unsupported_subject_or_stage_is_not_guessed(db_session, monkeypatch, sync_session_factory, paper_kwargs):
    """未支持学科/学段不猜测：发布成功但 run 明确 metadata_scope_unsupported。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen}, **paper_kwargs)
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "failed"
        assert run.error_code == "metadata_scope_unsupported"
        session.commit()


# --------------------------------------------------------- 冻结模型缺损：失败且不回退


@pytest.mark.parametrize(
    "mutate",
    [
        lambda model: model.pop("provider_version"),
        lambda model: model.pop("process_policy_version"),
        lambda model: model.pop("binding_id"),
        lambda model: model.__setitem__("binding_id", "not-a-uuid"),
        lambda model: model.__setitem__("config_version", 0),
        lambda model: model.__setitem__("purpose", "question_split"),
        lambda model: model.__setitem__("model_name", ""),
        lambda model: model.__setitem__("supports_images", "yes"),
        lambda model: model.pop("request_parameters"),
        lambda model: model["request_parameters"].pop("temperature"),
        lambda model: model["request_parameters"].__setitem__("temperature", "hot"),
        lambda model: model.pop("request_parameters")["context_window"],
        lambda model: model["request_parameters"].__setitem__("context_window", 0),
        lambda model: model["request_parameters"].__setitem__("supports_reasoning", "yes"),
        lambda model: model["request_parameters"].__setitem__("thinking_levels", "none"),
        lambda model: model["request_parameters"].__setitem__("default_thinking_level", "missing"),
    ],
)
async def test_corrupted_frozen_model_config_fails_without_fallback(
    db_session, monkeypatch, sync_session_factory, mutate
):
    """冻结身份/版本/流程参数缺损 → 明确 failed 且不回退当前 revision。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    mutate(frozen["model_config"]["model"])
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "failed", run.config_snapshot
        assert run.error_code == "metadata_import_config_invalid"
        session.commit()


async def test_explicit_none_model_is_unavailable_not_corrupted(db_session, monkeypatch, sync_session_factory):
    """显式 None 是不可用（metadata_model_unavailable），不是损坏快照。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    frozen["model_config"]["model"] = None
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "failed"
        assert run.error_code == "metadata_model_unavailable"
        session.commit()


async def test_corrupted_review_model_is_also_rejected(db_session, monkeypatch, sync_session_factory):
    """复核用途冻结 dict 损坏同样显式失败。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    frozen["model_config"]["review_model"].pop("provider_version")
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "failed" and run.error_code == "metadata_import_config_invalid"
        session.commit()


# --------------------------------------------------------------- 运行期保护与兼容


async def test_import_run_fails_when_switch_closed_before_worker_with_zero_calls(
    db_session, monkeypatch, sync_session_factory
):
    """创建/入队时开启、worker 执行前关闭 → 明确 failed 且 0 次模型调用。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run_id = session.scalar(
            select(QuestionMetadataRun.id).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        session.commit()

    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    gateway = FakeGateway()
    result = await execute_metadata_run(db_session, run_id=run_id, worker_id="guard-worker", gateway=gateway)

    assert result.status == "failed"
    assert result.error_code == "metadata_config_disabled"
    assert gateway.calls == []
    run = await db_session.get(QuestionMetadataRun, run_id, populate_existing=True)
    assert run.status == "failed" and run.error_code == "metadata_config_disabled"


@pytest.mark.parametrize("purpose_key", ["model", "review_model"])
async def test_worker_rejects_snapshot_corrupted_after_queue_before_gateway(
    db_session, monkeypatch, sync_session_factory, purpose_key
):
    """已 queued 后快照才损坏：worker 二次防线在网关前拒绝，零次出站调用。

    发布时快照合法（开关开启、模型齐全），因此 run 正常入队为 queued；随后直接改库把
    冻结用途的 ``provider_version`` 删掉。执行期必须重新校验冻结快照并显式失败，不能
    回退当前 revision，也不能先发出任何模型请求。
    """
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        assert run.status == "queued" and run.error_code is None
        run_id = run.id
        # config_snapshot 即冻结的 model_config 本体（import_queue.py:53-55 直接深拷贝并加 import_origin）。
        # JSONB 无变更追踪，必须整体换新 dict 才能被 UPDATE 捕获。
        snapshot = dict(run.config_snapshot)
        corrupted = dict(snapshot[purpose_key])
        corrupted.pop("provider_version")
        snapshot[purpose_key] = corrupted
        run.config_snapshot = snapshot
        session.commit()

    assert settings.METADATA_ANALYSIS_ENABLED is True
    gateway = FakeGateway()
    result = await execute_metadata_run(db_session, run_id=run_id, worker_id="guard-worker", gateway=gateway)

    assert result.status == "failed"
    assert result.error_code == "metadata_import_config_invalid"
    assert gateway.calls == []
    run = await db_session.get(QuestionMetadataRun, run_id, populate_existing=True)
    assert run.status == "failed" and run.error_code == "metadata_import_config_invalid"


async def test_manual_run_without_import_marker_is_not_affected(db_session, monkeypatch):
    """既有手动任务不带 import_origin，开关关闭后的 marker 校验不得误伤。"""
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run = await jobs.create_run(
        db_session,
        question=question,
        question_version=question.version,
        course_scope=SCOPE,
        idempotency_key=uuid.uuid4().hex,
        requested_by=OPERATOR.user_id,
    )
    created, _ = run
    assert "import_origin" not in (created.config_snapshot or {})
    await db_session.commit()

    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    gateway = FakeGateway()
    result = await execute_metadata_run(
        db_session, run_id=created.id, worker_id="manual-worker", gateway=gateway
    )
    # 未被开关保护拦截：失败原因是缺少冻结用途配置，而不是 metadata_config_disabled。
    assert result.status == "failed"
    assert result.error_code == "metadata_model_unavailable"
    assert gateway.calls == []


# ----------------------------------------------------------------- 快照一致性契约


async def test_sync_and_async_snapshots_share_hash_including_figures(db_session, monkeypatch, sync_session_factory):
    """同步/异步快照在同一题（含附图引用）上给出完全一致的 payload 与 hash。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    question = await make_question(db_session)
    # 附图引用需要一个真实任务宿主：异步会话显式 flush。
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="附图快照", source_provider="local_upload", subject="math", stage="高一")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add(job)
    await db_session.flush()
    file_record = File(
        storage_key=f"artifacts/{uuid.uuid4().hex}",
        original_filename="fig.png",
        mime_type="image/png",
        size_bytes=8,
        sha256=uuid.uuid4().hex.ljust(64, "0"),
        file_type="artifact",
    )
    db_session.add(file_record)
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage="mineru",
        artifact_type="mineru_image",
        artifact_version="1",
        checksum=file_record.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path="stem.png",
            role="stem",
        )
    )
    await db_session.commit()

    async_snapshot = await build_question_snapshot(db_session, question, course_scope=SCOPE)
    assert async_snapshot.payload["figures"], "附图必须进入 payload"

    with sync_session_factory() as session:
        sync_question = session.get(Question, question.id)
        sync_snapshot = build_question_snapshot_sync(session, sync_question, course_scope=SCOPE)

    assert sync_snapshot.payload == async_snapshot.payload
    assert sync_snapshot.input_hash == async_snapshot.input_hash

    # 不同 course_scope 必须产生不同 hash，且 scope 进入 payload。
    other = await build_question_snapshot(db_session, question, course_scope=OTHER_SCOPE)
    assert other.payload["course_scope"] == OTHER_SCOPE
    assert other.input_hash != async_snapshot.input_hash


async def test_import_run_hash_matches_manual_analysis_input(db_session, monkeypatch, sync_session_factory):
    """导入入队 run 的输入摘要与手动分析对同一题、同一范围的摘要完全一致。"""
    await _prepare_metadata_models(db_session, monkeypatch)
    frozen = await freeze_metadata_analysis(db_session, SCOPE)
    await db_session.commit()

    with sync_session_factory() as session:
        _, paper, job, candidate = _publish_fixture(session, selection={NAMESPACE: frozen})
        publication = _publish(session, paper=paper, job=job, candidate=candidate)
        run = session.scalar(
            select(QuestionMetadataRun).where(
                QuestionMetadataRun.idempotency_key == f"import:{job.id.hex}:{publication.question_id.hex}"
            )
        )
        question = session.get(Question, publication.question_id)
        manual = build_question_snapshot_sync(session, question, course_scope=SCOPE)
        assert run.input_hash == manual.input_hash
        assert run.input_snapshot == manual.payload
        session.commit()

    # 手动创建路径（jobs.create_run）对同一题给出同一 hash。
    async_question = await db_session.get(Question, publication.question_id)
    created, _ = await jobs.create_run(
        db_session,
        question=async_question,
        question_version=async_question.version,
        course_scope=SCOPE,
        idempotency_key=uuid.uuid4().hex,
    )
    assert created.input_hash == run.input_hash


# ------------------------------------------------- 重处理 inherit/current 配置语义


@pytest.fixture
def legacy_pdf_selection(monkeypatch):
    """让 PDF 提交走真实的 legacy 执行配置（识别侧凭据用本地替身，不发网络）。

    返回记录器：``requested_versions`` 记录调用方传入的 ``version``，
    便于断言"未指定流水线"的默认请求同样冻结元数据分析选择。
    """

    from app.services.imports.recognition import freeze_region_selection as real_freeze

    recorder = {"requested_versions": []}
    monkeypatch.setattr(settings, "MINERU_TOKEN", "local-placeholder")
    monkeypatch.setattr("app.services.imports.recognition._decrypt_text", lambda _: "local-placeholder")
    monkeypatch.setattr("app.services.imports.recognition._decrypt_headers", lambda _: {})
    monkeypatch.setattr("app.services.imports.execution_config._check_vector_credentials", lambda *_: None)

    async def freeze(db, mode, *, version=None, review_mode=None, source_edition=None, reuse_strategy=False):
        recorder["requested_versions"].append(version)
        return await real_freeze(
            db, mode, version="legacy_markdown", review_mode=review_mode,
            source_edition=source_edition, reuse_strategy=True,
        )

    monkeypatch.setattr(submission, "freeze_region_selection", freeze)
    return recorder


async def _submitted_inputs(db, tmp_path, monkeypatch, *, filename, scope=None):
    """走真实 PDF 提交入口拿冻结后的 stage_inputs（不派发真实任务）。

    复用调用方会话：另开连接会与未提交事务互相等锁。
    """
    import io

    from fastapi import UploadFile
    from starlette.datastructures import Headers
    from app.api.dependencies import Identity, UserRole
    from app.services.imports.submission import LocalPdfMetadata, submit_local_pdf

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    await db.commit()
    upload = UploadFile(
        file=io.BytesIO(_pdf(filename)),
        filename=filename,
        headers=Headers({"content-type": "application/pdf"}),
    )
    result = await submit_local_pdf(
        db,
        file=upload,
        metadata=LocalPdfMetadata(subject="math"),
        identity=Identity(user_id=USER_ID, role=UserRole.user),
        metadata_course_scope=scope,
    )
    job = await db.get(ImportJob, result.job_id)
    return dict(job.stage_inputs)


async def test_inherit_keeps_metadata_analysis_selection_verbatim(
    active_embedding_binding, db_session, tmp_path, monkeypatch, legacy_pdf_selection
):
    """重处理 inherit 原样保留导入时冻结的元数据分析选择，不重新解析当前模型。"""
    from app.services.imports.execution_config import inherit_config

    await _prepare_metadata_models(db_session, monkeypatch)
    inputs = await _submitted_inputs(db_session, tmp_path, monkeypatch, filename="继承.pdf", scope=SCOPE)
    assert selected_course_scope(inputs) == SCOPE
    frozen_model_before = dict(inputs[NAMESPACE]["model_config"]["model"])

    inherited = await inherit_config(db_session, inputs, inputs["pipeline_version"])
    assert inherited[NAMESPACE] == inputs[NAMESPACE]
    assert inherited[NAMESPACE]["model_config"]["model"] == frozen_model_before
    assert inherited["configuration_mode"] == "inherit"


async def test_current_refreshes_only_previously_selected_scope(
    active_embedding_binding, db_session, tmp_path, monkeypatch, legacy_pdf_selection
):
    """current 只刷新原先明确选择的独立分析模型；历史未选择仍保持关闭。"""
    from app.services.imports.execution_config import current_config

    await _prepare_metadata_models(db_session, monkeypatch)
    selected = await _submitted_inputs(db_session, tmp_path, monkeypatch, filename="当前.pdf", scope=SCOPE)
    refreshed = await current_config(db_session, selected, selected["pipeline_version"])
    assert refreshed[NAMESPACE]["enabled"] is True
    assert refreshed[NAMESPACE]["course_scope"] == SCOPE

    # 历史任务（无 metadata_analysis 字段）在 current 后仍不开启付费范围。
    historical = {key: value for key, value in selected.items() if key != NAMESPACE}
    refreshed_history = await current_config(db_session, historical, historical["pipeline_version"])
    assert refreshed_history[NAMESPACE] == disabled_selection()
    assert selected_course_scope(refreshed_history) is None


async def test_current_rejects_corrupted_selection_instead_of_guessing(
    active_embedding_binding, db_session, tmp_path, monkeypatch, legacy_pdf_selection
):
    """损坏的显式选择不能被 current 当成历史任务静默关闭。"""
    from app.services.imports.execution_config import current_config

    await _prepare_metadata_models(db_session, monkeypatch)
    inputs = await _submitted_inputs(db_session, tmp_path, monkeypatch, filename="损坏.pdf", scope=SCOPE)
    inputs[NAMESPACE] = {
        "schema": SCHEMA,
        "enabled": True,
        "course_scope": "初中",
        "model_config": inputs[NAMESPACE]["model_config"],
    }
    with pytest.raises(BusinessError) as caught:
        await current_config(db_session, inputs, inputs["pipeline_version"])
    assert caught.value.code is ErrorCode.VALIDATION_ERROR


async def test_retry_inherits_frozen_selection_without_touching_other_config(
    active_embedding_binding, db_session, client, tmp_path, monkeypatch, legacy_pdf_selection
):
    """普通重试沿用已冻结选择，且不改动其它配置与阶段产物。"""
    from decimal import Decimal

    await _prepare_metadata_models(db_session, monkeypatch)
    inputs = await _submitted_inputs(db_session, tmp_path, monkeypatch, filename="重试.pdf", scope=OTHER_SCOPE)
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="重试继承", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.routing,
        progress=Decimal("0.72"),
        error_code="ROUTING_FAILED",
        stage_inputs=dict(inputs),
        stage_states={"routing": {"status": "failed", "attempt_token": "old"}},
        stage_outputs={"routing": {"candidate_count": 2}},
    )
    db_session.add(job)
    await db_session.commit()
    original_states = dict(job.stage_states)
    original_outputs = dict(job.stage_outputs)
    calls = []
    monkeypatch.setattr(imports_api.dispatch_import_job, "delay", calls.append)

    response = await client.post(f"/api/v1/imports/{job.id}/retry")
    assert response.status_code == 202, response.text
    await db_session.refresh(job)
    assert job.stage_inputs[NAMESPACE] == inputs[NAMESPACE]
    assert selected_course_scope(job.stage_inputs) == OTHER_SCOPE
    assert job.stage_states == original_states
    assert job.stage_outputs == original_outputs
    assert calls == [str(job.id)]
