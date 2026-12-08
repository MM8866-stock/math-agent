"""新导入单路视觉默认：PDF/ZJW 完整冻结、current/inherit、历史快照与弃用标志。

覆盖合同（docs/delivery/specs/2026-10-14-新导入单路视觉识别与组卷网整卷弃用.md）的后端条目：
- 新 PDF 与组卷网逐题默认冻结 recognition_strategy=single-vision-v1，不冻结复用/双路字段；
- 单路快照必须人工审核、必须绑定支持图片的视觉模型；ZJW 冻结不需要 MinerU 凭证；
- 缺标识的历史快照不被隐式解释为新单路，仍按双路要求判缺项；
- current 采用新单路，inherit 原样保留父快照；
- 组卷网整卷入口标记弃用但保留，组卷网默认逐题且默认 annotated + cookie 校验。
"""

from __future__ import annotations

import uuid
from copy import deepcopy
from types import SimpleNamespace

import fitz
import pytest
from sqlalchemy import func, select

from app.config import settings
from app.models import ImportBatch, ImportJob
from app.services.imports import execution_config, recognition
from app.services.imports.execution_config import (
    current_config,
    execution_summary,
    incomplete_reason,
    inherit_config,
    reprocess_preview,
)
from app.services.imports.recognition import (
    MODE_MINERU,
    MODE_VISION,
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
    SINGLE_VISION_STRATEGY,
    freeze_region_selection,
    recognition_fields,
    single_vision_enabled,
)
from app.services.imports.reuse_versions import REUSE_VERSION
from app.utils.errors import BusinessError
from tests.conftest import USER_ID
from tests.test_execution_config import seed_chat

pytestmark = pytest.mark.usefixtures("clean_business_tables")

DETAIL_URL = "https://zujuan.xkw.com/gzsx/shijuan/950001p1.html"


def local_credentials(monkeypatch):
    """本地占位凭证：不触达任何外部服务。"""

    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-placeholder")
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(recognition, "_decrypt_text", lambda _: "offline-test-placeholder")
    monkeypatch.setattr(recognition, "_decrypt_headers", lambda _: {})
    monkeypatch.setattr(execution_config, "_check_vector_credentials", lambda *_: None)
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda *_: None)


def write_cookie(tmp_path, monkeypatch, owner: uuid.UUID = USER_ID) -> None:
    path = tmp_path / "zjw-cookie.txt"
    path.write_text("user_token=offline-test", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(path))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(owner))


def _pdf_bytes() -> bytes:
    with fitz.open() as pdf:
        pdf.new_page().insert_text((60, 100), "1. Solve x+1=2.")
        return pdf.tobytes()


def _binding(name: str, *, images: bool = True) -> dict:
    return {
        "binding_id": str(uuid.uuid4()),
        "config_version": 1,
        "purpose": name,
        "model_name": name,
        "supports_images": images,
        "request_parameters": {},
    }


def single_vision_payload(**overrides) -> dict:
    payload = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": MODE_VISION,
        "recognition_strategy": SINGLE_VISION_STRATEGY,
        "review_mode": "manual",
        "review_policy": "two-human-gates-v1",
    }
    payload.update(overrides)
    return payload


class RecordingDispatcher:
    """记录派发调用的假调度器：不触达 broker。"""

    def __init__(self) -> None:
        self.calls: list[uuid.UUID] = []

    async def dispatch(self, batch_id: uuid.UUID) -> str:
        self.calls.append(batch_id)
        return "fake-discovery-task"


def override_dispatcher(dispatcher: RecordingDispatcher) -> None:
    from app.main import app
    from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher

    app.dependency_overrides[get_zjw_discovery_dispatcher] = lambda: dispatcher


# ---------------------------------------------------------------- PDF 新默认冻结


@pytest.mark.asyncio
async def test_pdf_upload_freezes_complete_single_vision_snapshot(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """新 PDF 请求冻结单路视觉完整快照：有策略标识与视觉绑定，无复用/双路字段。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    uploaded = await client.post(
        "/api/v1/imports/file",
        files={"file": ("single-vision.pdf", _pdf_bytes(), "application/pdf")},
        data={"pipeline_version": PIPELINE_MINERU_REGION},
    )
    assert uploaded.status_code == 202, uploaded.text
    job = await db_session.get(ImportJob, uuid.UUID(uploaded.json()["job_id"]))
    frozen = job.stage_inputs
    assert frozen["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert frozen["recognition_mode"] == MODE_VISION
    assert frozen["review_mode"] == "manual"
    assert frozen["review_policy"] == "two-human-gates-v1"
    assert isinstance(frozen["extract_binding"], dict)
    assert frozen["extract_binding"]["supports_images"] is True
    assert isinstance(frozen["layout_binding"], dict)
    for absent in ("reuse_policy", "reuse_extraction_version", "recognition_review"):
        assert absent not in frozen
    summary = execution_summary(frozen)
    assert summary["complete"] is True, summary["reason"]


@pytest.mark.asyncio
async def test_pdf_single_vision_freeze_requires_vision_binding_with_images(
    active_embedding_binding, db_session, monkeypatch
):
    """视觉绑定不支持图片时拒绝冻结，不回退成文本绑定。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)

    async def binding_for(_db, purpose, *, images):
        return _binding(purpose, images=False)

    monkeypatch.setattr("app.services.imports.recognition._freeze_binding", binding_for)
    with pytest.raises(BusinessError, match="图片"):
        await freeze_region_selection(
            db_session, None, version=PIPELINE_MINERU_REGION, source_edition="student"
        )


@pytest.mark.asyncio
async def test_pdf_single_vision_freeze_rejects_automatic_review(
    active_embedding_binding, db_session, monkeypatch
):
    """单路视觉固定人工审核；显式 automatic 在冻结前被拒。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    with pytest.raises(BusinessError, match="人工审核"):
        await freeze_region_selection(
            db_session,
            None,
            version=PIPELINE_MINERU_REGION,
            review_mode="automatic",
            source_edition="student",
        )


# ---------------------------------------------------------------- 组卷网逐题与弃用入口


@pytest.mark.asyncio
async def test_zjw_freeze_needs_no_mineru_token(
    active_embedding_binding, db_session, monkeypatch
):
    """组卷网逐题单路冻结不要求 MinerU 凭证或整卷开关。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    frozen = await freeze_region_selection(
        db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="student"
    )
    assert frozen["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert frozen["recognition_mode"] == MODE_VISION
    assert frozen["review_mode"] == "manual"
    assert frozen["extract_prompt_version"] == "zjw-question-vision-v3"
    assert "recognition_review" not in frozen and "reuse_policy" not in frozen
    assert execution_summary(frozen)["complete"] is True
    # 同一凭证条件下 PDF 路线仍明确要求整卷 MinerU 服务。
    with pytest.raises(BusinessError, match="整卷 MinerU 服务尚未配置"):
        await freeze_region_selection(
            db_session, None, version=PIPELINE_MINERU_REGION, source_edition="student"
        )


@pytest.mark.asyncio
async def test_zjw_batch_api_defaults_to_single_vision_question_pipeline(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """未指定流水线与版本时：默认逐题单路视觉 + annotated，且校验 cookie 可用。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    write_cookie(tmp_path, monkeypatch)
    dispatcher = RecordingDispatcher()
    override_dispatcher(dispatcher)

    response = await client.post(
        "/api/v1/imports/zjw-batches", json={"urls": [DETAIL_URL]}
    )
    assert response.status_code == 202, response.text
    batch = await db_session.get(ImportBatch, uuid.UUID(response.json()["batch_id"]))
    frozen = batch.input_payload
    assert frozen["pipeline_version"] == PIPELINE_ZJW_QUESTION
    assert frozen["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert frozen["recognition_mode"] == MODE_VISION
    assert frozen["source_edition"] == "annotated"
    for absent in ("reuse_policy", "reuse_extraction_version", "recognition_review"):
        assert absent not in frozen
    assert execution_summary(frozen)["complete"] is True
    assert dispatcher.calls == [uuid.UUID(response.json()["batch_id"])]


@pytest.mark.asyncio
async def test_zjw_batch_api_student_edition_needs_no_cookie(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """显式学生版不需要 cookie；批次仍走逐题单路。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(tmp_path / "absent.txt"))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(USER_ID))
    override_dispatcher(RecordingDispatcher())

    response = await client.post(
        "/api/v1/imports/zjw-batches",
        json={"urls": [DETAIL_URL], "source_edition": "student"},
    )
    assert response.status_code == 202, response.text
    batch = await db_session.get(ImportBatch, uuid.UUID(response.json()["batch_id"]))
    assert batch.input_payload["source_edition"] == "student"
    assert batch.input_payload["pipeline_version"] == PIPELINE_ZJW_QUESTION
    assert batch.input_payload["recognition_strategy"] == SINGLE_VISION_STRATEGY


@pytest.mark.asyncio
async def test_zjw_batch_api_refuses_annotated_default_without_cookie(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """缺省 annotated 必须 cookie 可用：缺失时拒绝创建，不静默换成 student。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(tmp_path / "absent.txt"))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(USER_ID))
    override_dispatcher(RecordingDispatcher())

    response = await client.post(
        "/api/v1/imports/zjw-batches", json={"urls": [DETAIL_URL]}
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "Cookie" in response.text
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == 0


@pytest.mark.asyncio
async def test_zjw_explicit_whole_paper_entry_stays_available_without_dual_route(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """历史整卷显式入口保留可执行，但同样只冻结单路视觉，不再拼装双路。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(tmp_path / "absent.txt"))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(USER_ID))
    override_dispatcher(RecordingDispatcher())

    response = await client.post(
        "/api/v1/imports/zjw-batches",
        json={
            "urls": [DETAIL_URL],
            "pipeline_version": PIPELINE_MINERU_REGION,
            "source_edition": "student",
        },
    )
    assert response.status_code == 202, response.text
    batch = await db_session.get(ImportBatch, uuid.UUID(response.json()["batch_id"]))
    frozen = batch.input_payload
    assert frozen["pipeline_version"] == PIPELINE_MINERU_REGION
    assert frozen["recognition_strategy"] == SINGLE_VISION_STRATEGY
    for absent in ("reuse_policy", "reuse_extraction_version", "recognition_review"):
        assert absent not in frozen


# ---------------------------------------------------------------- 快照标识的复制与校验


def test_snapshot_copy_preserves_strategy_and_legacy_dual_fields():
    """复制冻结快照：新单路保留策略标识，历史双路保留复用/双路字段且不补标识。"""

    frozen = single_vision_payload(
        extract_binding=_binding("question_extract_vision"),
        layout_binding=_binding("question_layout"),
        layout_config={"label_schema_version": "question-block-labels-v4"},
        mineru_config={"config_ref": "application_mineru"},
        review_policy_snapshot={"version": 0},
    )
    copied = recognition_fields(frozen)
    assert copied["recognition_strategy"] == SINGLE_VISION_STRATEGY
    frozen["extract_binding"]["model_name"] = "later"
    assert copied["extract_binding"]["model_name"] == "question_extract_vision"
    assert copied["review_policy_snapshot"] == {"version": 0}

    legacy_dual = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": MODE_MINERU,
        "review_policy": "two-human-gates-v1",
        "reuse_policy": recognition.REUSE_POLICY,
        "layout_binding": _binding("question_layout"),
        "layout_config": {"label_schema_version": "question-block-labels-v4"},
        "mineru_config": {"config_ref": "application_mineru"},
        "reuse_extraction_version": REUSE_VERSION,
        "recognition_review": {"schema": "recognition-review-v1", "bindings": {}},
        "extract_binding": _binding("question_extract_vision"),
    }
    legacy_copy = recognition_fields(legacy_dual)
    assert "recognition_strategy" not in legacy_copy
    assert legacy_copy["reuse_policy"] == recognition.REUSE_POLICY
    assert legacy_copy["reuse_extraction_version"] == REUSE_VERSION
    assert legacy_copy["recognition_review"]["schema"] == "recognition-review-v1"
    legacy_dual["extract_binding"]["model_name"] = "later"
    assert legacy_copy["extract_binding"]["model_name"] == "question_extract_vision"



@pytest.mark.parametrize(
    "overrides",
    [
        {"recognition_strategy": "dual-v2"},
        {"recognition_review": {"schema": "recognition-review-v1", "bindings": {}}},
        {"reuse_policy": "block-fields-v1"},
        {"reuse_extraction_version": "confirmed-spans-v1"},
        {"recognition_mode": MODE_MINERU},
        {"review_mode": "automatic"},
        {"review_policy": "single-pass"},
        {"pipeline_version": PIPELINE_LEGACY},
    ],
)
def test_single_vision_marker_rejects_unknown_or_conflicting_snapshots(overrides):
    """未知策略或与复用/双路/自动审核混用的快照必须被拒，不静默按新单路执行。"""

    payload = single_vision_payload(**overrides)
    with pytest.raises(BusinessError) as excinfo:
        single_vision_enabled(payload)
    expected = (
        "识别策略版本不受支持"
        if overrides.get("recognition_strategy") == "dual-v2"
        else "单路视觉识别快照与冻结策略不符"
    )
    assert expected in excinfo.value.message


def test_single_vision_marker_accepts_both_single_vision_pipelines():
    """两条新单路流水线（PDF / 组卷网逐题）都接受标识；缺标识一律视为历史快照。"""

    assert single_vision_enabled(single_vision_payload()) is True
    assert (
        single_vision_enabled(
            {
                "pipeline_version": PIPELINE_ZJW_QUESTION,
                "recognition_mode": MODE_VISION,
                "recognition_strategy": SINGLE_VISION_STRATEGY,
                "review_mode": "manual",
            }
        )
        is True
    )
    assert single_vision_enabled({"pipeline_version": PIPELINE_MINERU_REGION}) is False
    assert single_vision_enabled(None) is False


@pytest.mark.asyncio
async def test_legacy_snapshot_without_strategy_is_incomplete_not_silently_new(
    active_embedding_binding, db_session, monkeypatch
):
    """抹掉策略标识的完整单路快照按历史双路判缺项，且不能继承。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    frozen = await freeze_region_selection(
        db_session, None, version=PIPELINE_MINERU_REGION, source_edition="student"
    )
    assert execution_summary(frozen)["complete"] is True

    legacy = deepcopy(frozen)
    legacy.pop("recognition_strategy")
    assert "双路识别配置不完整" in incomplete_reason(legacy)
    assert execution_summary(legacy)["complete"] is False
    preview = await reprocess_preview(
        db_session, legacy, pipeline_version=PIPELINE_MINERU_REGION
    )
    assert preview["can_inherit"] is False
    assert "双路识别配置不完整" in preview["inherit_reason"]
    assert preview["current"]["complete"] is True


# ---------------------------------------------------------------- current / inherit


@pytest.mark.asyncio
async def test_current_config_uses_single_vision_and_leaves_parent_untouched(
    active_embedding_binding, db_session, monkeypatch
):
    """current 显式采用新单路；父任务的双路/复用快照原样不变。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    parent = await freeze_region_selection(
        db_session, None, version=PIPELINE_MINERU_REGION, source_edition="student"
    )
    parent.pop("recognition_strategy")
    parent["recognition_mode"] = MODE_MINERU
    parent["reuse_policy"] = recognition.REUSE_POLICY
    parent["reuse_extraction_version"] = REUSE_VERSION
    parent["reuse_extraction_version"] = "confirmed-spans-v1"
    parent["recognition_review"] = await recognition.freeze_recognition_review(db_session)
    assert execution_summary(parent)["complete"] is True
    before = deepcopy(parent)

    current = await current_config(db_session, parent, PIPELINE_MINERU_REGION)
    assert current["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert current["recognition_mode"] == MODE_VISION
    assert "recognition_review" not in current
    assert "reuse_policy" not in current
    assert execution_summary(current)["complete"] is True
    assert parent == before


@pytest.mark.asyncio
async def test_inherit_config_preserves_legacy_dual_snapshot(
    active_embedding_binding, db_session, monkeypatch
):
    """inherit 完整保留父快照：双路字段与识别模式照抄，不追加新单路标识。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    parent = await freeze_region_selection(
        db_session, None, version=PIPELINE_MINERU_REGION, source_edition="student"
    )
    parent.pop("recognition_strategy")
    parent["recognition_mode"] = MODE_MINERU
    parent["reuse_policy"] = recognition.REUSE_POLICY
    parent["reuse_extraction_version"] = REUSE_VERSION
    parent["reuse_extraction_version"] = "confirmed-spans-v1"
    parent["recognition_review"] = await recognition.freeze_recognition_review(db_session)

    inherited = await inherit_config(db_session, parent, PIPELINE_MINERU_REGION)
    assert inherited["configuration_mode"] == "inherit"
    assert "recognition_strategy" not in inherited
    assert inherited["recognition_mode"] == MODE_MINERU
    assert inherited["reuse_policy"] == recognition.REUSE_POLICY
    assert inherited["recognition_review"] == parent["recognition_review"]


@pytest.mark.asyncio
async def test_zjw_current_and_inherit_work_without_mineru_token(
    active_embedding_binding, db_session, monkeypatch
):
    """组卷网逐题单路快照的 current/inherit 都不要求 MinerU 凭证。"""

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    parent = await freeze_region_selection(
        db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="student"
    )
    assert execution_summary(parent)["complete"] is True
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", False)

    inherited = await inherit_config(db_session, parent, PIPELINE_ZJW_QUESTION)
    assert inherited["configuration_mode"] == "inherit"
    assert inherited["recognition_strategy"] == SINGLE_VISION_STRATEGY
    current = await current_config(db_session, parent, PIPELINE_ZJW_QUESTION)
    assert current["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert execution_summary(current)["complete"] is True


# ---------------------------------------------------------------- 可用性与弃用标志


@pytest.mark.asyncio
async def test_options_require_vision_with_images_and_embedding_for_pdf(
    db_session, monkeypatch
):
    """PDF 单路可用性同时依赖视觉图片能力与题目向量；缺一项即不可用并说明原因。"""

    from app.services.imports import embedding_snapshot
    from app.services.zjw import question_cookie

    async def vision_ok(_db, purpose, *, images, review_pipeline=None):
        if purpose == recognition.VISION_PURPOSE:
            return {"supports_images": True, "model_name": "mock-vision"}, None
        return {"supports_images": False, "model_name": "mock-layout"}, None

    async def embedding_ok(_db):
        return {"binding_id": "frozen"}

    async def embedding_missing(_db):
        raise BusinessError(execution_config.ErrorCode.VALIDATION_ERROR, "向量未配置")

    monkeypatch.setattr(recognition, "_resolve_binding", vision_ok)
    monkeypatch.setattr(embedding_snapshot, "freeze_embedding_binding_snapshot", embedding_ok)
    monkeypatch.setattr(
        question_cookie,
        "cookie_availability",
        lambda _: question_cookie.CookieAvailability(False, "absent"),
    )
    local_credentials(monkeypatch)

    options = await recognition.describe_recognition_options(db_session, USER_ID)
    assert options["mineru_region"]["available"] is True
    assert options["mineru_region"]["reason"] is None
    assert options["mineru_region"]["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert options["mineru_region"]["recognition_mode"] == MODE_VISION
    # 组卷网逐题不要求版面模型，也不要求 cookie。
    assert options["zjw_question"]["available"] is True
    assert options["zjw_question"]["cookie_available"] is False
    # 弃用标志随选项下发，历史整卷入口仍可执行但明确标注弃用。
    assert options["zjw_mineru_region"]["deprecated"] is True
    assert "弃用" in options["zjw_mineru_region"]["deprecation_reason"]
    assert options["zjw_mineru_region"]["available"] is True

    monkeypatch.setattr(
        embedding_snapshot, "freeze_embedding_binding_snapshot", embedding_missing
    )
    without_embedding = await recognition.describe_recognition_options(db_session, USER_ID)
    assert without_embedding["mineru_region"]["available"] is False
    assert without_embedding["mineru_region"]["reason"] == "题目向量模型尚未配置或不可用"
    assert without_embedding["zjw_question"]["available"] is False
    assert without_embedding["zjw_question"]["reason"] == "题目向量模型尚未配置或不可用"

    async def vision_text_only(_db, purpose, *, images, review_pipeline=None):
        return {"supports_images": False, "model_name": "mock-text"}, None

    monkeypatch.setattr(recognition, "_resolve_binding", vision_text_only)
    text_only = await recognition.describe_recognition_options(db_session, USER_ID)
    assert text_only["mineru_region"]["available"] is False
    assert "图片" in text_only["mineru_region"]["reason"]
    assert text_only["zjw_question"]["available"] is False


# ---------------------------------------------------------------- 分发前校验


def test_extract_dispatcher_validates_marker_and_keeps_legacy_reuse_route(monkeypatch):
    """抽题分发先校验标识：非法快照拒绝；历史复用与逐题路线保持原分发。"""

    from app.services.imports.stages import extract as extract_stage

    job = SimpleNamespace(id=uuid.uuid4())
    calls: list[str] = []

    class Session:
        def __init__(self, inputs):
            self.inputs = inputs

        def get(self, *_args, **_kwargs):
            return SimpleNamespace(stage_inputs=self.inputs, id=job.id)

    monkeypatch.setattr(
        "app.services.imports.mineru_reuse.run_reuse_extract",
        lambda *a, **k: calls.append("reuse"),
    )
    monkeypatch.setattr(
        "app.services.zjw.question_llm.run_zjw_question_extract",
        lambda *a, **k: calls.append("zjw"),
    )

    with pytest.raises(BusinessError, match="不符"):
        extract_stage.run_extracting_questions(
            Session(single_vision_payload(review_mode="automatic")), job.id
        )
    assert calls == []

    zjw_single = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "recognition_mode": MODE_VISION,
        "recognition_strategy": SINGLE_VISION_STRATEGY,
        "review_mode": "manual",
    }
    extract_stage.run_extracting_questions(Session(zjw_single), job.id)
    assert calls == ["zjw"]

    legacy_reuse = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": MODE_MINERU,
        "reuse_policy": recognition.REUSE_POLICY,
        "reuse_extraction_version": REUSE_VERSION,
    }
    extract_stage.run_extracting_questions(Session(legacy_reuse), job.id)
    assert calls == ["zjw", "reuse"]


@pytest.mark.asyncio
async def test_zjw_job_from_batch_keeps_single_vision_marker(
    active_embedding_binding, db_session, monkeypatch
):
    """组卷网批次冻结的单路标识必须随逐题任务一起落库，否则任务配置被判缺项。"""

    from app.services.imports import submission

    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    batch_payload = await freeze_region_selection(
        db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="annotated"
    )
    assert execution_summary(batch_payload)["complete"] is True

    paper = SimpleNamespace(source_url=DETAIL_URL, canonical_url=DETAIL_URL)
    stage_inputs = submission.build_zjw_stage_inputs(
        batch_payload,
        paper=paper,
        snapshot=batch_payload["embedding_binding_snapshot"],
        source_request_policy=None,
    )
    assert stage_inputs["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert single_vision_enabled(stage_inputs) is True
    summary = execution_summary(stage_inputs)
    assert summary["complete"] is True, summary["reason"]
