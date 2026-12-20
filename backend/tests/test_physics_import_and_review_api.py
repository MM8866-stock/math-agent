"""上海高中物理（高一至高三）数据库集成验收：PDF/组卷网收卷、逐题提取、审核入库与同源检索隔离。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.api import imports as imports_api
from app.config import settings
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStage,
    Paper,
    PaperQuestion,
    Question,
    QuestionQuality,
    QuestionType,
)
from app.services.imports import ai_review, submission
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.imports.submission import apply_zjw_source_title
try:
    from app.services.textbooks import jobs as textbook_jobs
except ImportError:
    textbook_jobs = None
from app.services.questions.automatic_review import requires_human_review
from app.services.zjw import question_llm as pipeline
from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher
from tests.test_execution_config import seed_chat
from tests.test_import_file_api import _counts, _pdf, _upload
from tests.test_import_zjw_api import _headers, _override_dispatcher
from tests.test_question_api_fine_filters import _add_reference, _ids, _make_question_with_source
from tests.test_review_api import _make_candidate
from tests.test_zjw_question_mvp import DETAIL, db as sync_db, make_job, png  # noqa: F401
from tests.test_zjw_question_resilience import Fetcher, candidates, valid

USER_ID = "00000000-0000-0000-0000-000000000001"


@pytest_asyncio.fixture
async def configured_physics_import(active_embedding_binding, db_session, monkeypatch):
    await seed_chat(db_session)
    await db_session.commit()
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-placeholder")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(imports_api.dispatch_import_job, "delay", lambda *_: None)


@pytest.mark.asyncio
@pytest.mark.parametrize("grade", ["高一", "高二", "高三"])
async def test_physics_pdf_freezes_source_and_blocks_cross_subject_or_invalid_scope(
    configured_physics_import, unauthenticated_client, db_session, tmp_path, monkeypatch, grade
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf(f"上海市浦东新区{grade}物理期末试卷：1. 匀变速直线运动")
    metadata = dict(subject="physics", grade=grade, review_mode="automatic")
    first = await _upload(unauthenticated_client, content, **metadata)
    assert first.status_code == 202, first.text
    paper = await db_session.get(Paper, first.json()["paper_id"])
    job = await db_session.get(ImportJob, first.json()["job_id"])
    assert (paper.subject, paper.stage, paper.grade, paper.region) == (
        "physics", "high_school", grade, "上海",
    )
    assert job.stage_inputs["subject"] == "physics"
    assert not job.stage_inputs["metadata_analysis"]["enabled"]

    duplicate = await _upload(unauthenticated_client, content, **metadata)
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"]

    before = await _counts(db_session)
    for invalid in (
        dict(subject="math"),
        dict(subject="english", grade=grade),
        dict(subject="physics", grade="高二" if grade == "高一" else "高一"),
    ):
        conflict = await _upload(unauthenticated_client, content, **invalid)
        assert conflict.status_code in (409, 422), conflict.text

    for bad_extra in (
        {},
        {"grade": "初三"},
        {"grade": "高一", "metadata_course_scope": "hs_required"},
        {"grade": "高二", "region": "江苏"},
        {"grade": "高三", "stage": "middle_school"},
    ):
        rejected = await _upload(unauthenticated_client, _pdf(f"invalid-{bad_extra}"), subject="physics", **bad_extra)
        assert rejected.status_code == 422, rejected.text
    assert await _counts(db_session) == before


@pytest.mark.asyncio
async def test_physics_zjw_batch_retains_grade_and_rejects_math_scope(
    unauthenticated_client, db_session, monkeypatch
):
    from app.main import app

    async def freeze(
        db,
        mode,
        *,
        version=None,
        review_mode="manual",
        source_edition=None,
        reuse_strategy=True,
    ):
        result = {"pipeline_version": "legacy_markdown"}
        if source_edition:
            result["source_edition"] = source_edition
        return result

    class FakeDispatcher:
        def __init__(self):
            self.calls = []

        async def dispatch(self, batch_id):
            self.calls.append(batch_id)
            return "fake-discovery-task"

    monkeypatch.setattr(submission, "freeze_region_selection", freeze)
    dispatcher = FakeDispatcher()
    _override_dispatcher(dispatcher)
    try:
        route = "/api/v1/imports/zjw-batches"
        body = {
            "subject": "physics",
            "grade": "高二",
            "review_mode": "automatic",
            "urls": [
                "https://zujuan.xkw.com/gzwl/shijuan/456p1.html",
                "https://zujuan.xkw.com/gzwl/shijuan/bk/t12a310000",
            ],
        }
        for change in (
            {"grade": None},
            {"grade": "初三"},
            {"region": "浙江"},
            {"metadata_course_scope": "hs_required"},
        ):
            rejected = await unauthenticated_client.post(route, headers=_headers(USER_ID), json=body | change)
            assert rejected.status_code == 422, rejected.text
        assert not dispatcher.calls

        response = await unauthenticated_client.post(route, headers=_headers(USER_ID), json=body)
        assert response.status_code == 202, response.text
        batch = await db_session.get(ImportBatch, response.json()["batch_id"])
        assert batch.input_payload["subject"] == "physics"
        assert batch.input_payload["grade"] == "高二"
        assert not batch.input_payload["metadata_analysis"]["enabled"]
        assert dispatcher.calls == [batch.id]
    finally:
        app.dependency_overrides.pop(get_zjw_discovery_dispatcher, None)


def test_physics_zjw_extraction_preserves_multichoice_and_experiment_group_and_province_gate(
    sync_db, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    gateway = SimpleNamespace(chat=AsyncMock(side_effect=AssertionError("unexpected external model call")))
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gateway)
    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: gateway)

    job, paper = make_job(sync_db)
    paper.subject, paper.stage, paper.grade, paper.region = "physics", "high_school", "高二", "上海"
    job.stage_inputs = {**job.stage_inputs, "subject": "physics", "grade": "高二"}
    sync_db.commit()

    questions = [
        {
            "question_key": f"q{i:04}",
            "question_no": str(i),
            "source_order": i,
            "content_html": f'<p>{i}. physics</p><img src="https://staticzujuan.xkw.com/figure.png">',
            "content_hash": f"phy-{i}",
            "detail_url": DETAIL,
        }
        for i in range(1, 4)
    ]

    def physics_questions(_html, _url, *, include_source_hints):
        assert include_source_hints is True
        return questions

    monkeypatch.setattr(pipeline, "_questions", physics_questions)

    payloads = [
        {
            "physics_question_kind": "multiple_choice",
            "stem_markdown": "关于匀强电场，下列说法正确的是（   ）",
            "options": [
                {"label": "A", "text": "场强处处相等"},
                {"label": "B", "text": "电势处处相等"},
                {"label": "C", "text": "沿电场线电势降低"},
            ],
            "problems": [],
        },
        {
            "physics_question_kind": "comprehensive_group",
            "stem_markdown": "如图甲所示，导轨间距 $L = 0.50\\,\\text{m}$。\n(1) 闭合开关瞬间电流方向为（   ）A. a到b  B. b到a\n(2) 求最大速度 $v_m$。",
            "options": [],
            "problems": [],
        },
        {
            "physics_question_kind": "experiment",
            "stem_markdown": "用伏安法测电阻实验中，请根据电路图连接实物。",
            "options": [],
            "problems": ["required_diagram_or_table_missing"],
        },
    ]

    def extractor(bundle, _images):
        idx = int(bundle["question_key"][1:]) - 1
        assert "physics_question_kind" in pipeline._vision_prompt(bundle, subject="physics")
        return {**valid(bundle), **payloads[idx]}

    pipeline.run_zjw_question_extract(
        sync_db,
        job.id,
        extractor=extractor,
        fetcher=Fetcher(),
        renderer=lambda *_a, **_kw: png(),
        sleeper=lambda _: None,
    )
    sync_db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    rows = candidates(sync_db, job)
    assert [row.question_type.value for row in rows] == ["choice", "subjective", "subjective"]
    assert rows[0].options_json["options"][2]["text"] == "沿电场线电势降低"
    assert not rows[1].options_json and "A. a到b" in rows[1].stem_text
    assert [requires_human_review(row) for row in rows] == [False, False, True]
    assert "required_diagram_or_table_missing" in str(rows[2].split_evidence)

    with pytest.raises(ImportStageError) as exc_info:
        apply_zjw_source_title(sync_db, paper, "高二物理期末试卷", province="江苏", raw_grade="高二")
    assert exc_info.value.code == "ZJW_SOURCE_REGION_CONFLICT"
    assert paper.region == "上海"


@pytest.mark.asyncio
async def test_physics_review_and_query_isolate_subjects_and_textbook_linking(
    client, db_session, monkeypatch
):
    paper, _, candidate = await _make_candidate(
        db_session,
        stem_text="质量 m = 2.0 kg 的物块在水平拉力 F = 6.0 N 作用下运动。",
    )
    paper.subject, paper.stage, paper.grade, paper.region = "physics", "high_school", "高一", "上海"
    math_target = Question(
        subject="math",
        question_type=QuestionType.choice,
        stem_text=candidate.stem_text,
        content_fingerprint=candidate.content_fingerprint,
        quality_status=QuestionQuality.active,
    )
    db_session.add(math_target)
    await db_session.commit()

    candidate_id = candidate.id
    dup_resp = await client.post(
        f"/api/v1/question-candidates/{candidate_id}/link-duplicate",
        json={"version": candidate.version, "question_id": str(math_target.id)},
    )
    assert dup_resp.status_code in (400, 409), dup_resp.text
    assert await db_session.scalar(
        select(PaperQuestion).where(PaperQuestion.candidate_id == candidate_id)
    ) is None

    # 启用自动挂教材开关时，物理入库绝不能触发上海高中数学教材挂接任务
    enqueued: list[object] = []
    if textbook_jobs is not None and hasattr(settings, "TEXTBOOK_AUTO_LINK_ON_PUBLISH"):
        monkeypatch.setattr(settings, "TEXTBOOK_AUTO_LINK_ON_PUBLISH", True)
        monkeypatch.setattr(
            textbook_jobs,
            "enqueue_on_publish_sync",
            lambda *_a, **_kw: enqueued.append("called"),
        )
    await db_session.refresh(candidate)
    approve_resp = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/approve",
        json={"version": candidate.version},
    )
    assert approve_resp.status_code == 200, approve_resp.text
    assert enqueued == []
    published_id = approve_resp.json().get("question_id") or approve_resp.json()["id"]
    published = await db_session.get(Question, published_id)
    assert published is not None and published.subject == "physics"
    assert published.quality_status == QuestionQuality.active

    # 同源年级+地区+选项检索与学科修改锁
    question, original, job = await _make_question_with_source(db_session, region="上海徐汇区")
    other = await _add_reference(
        db_session, question, job, marker="phy-g2", title="高二物理期中",
        exam_year=2026, region="上海闵行区", exam_type="期中",
    )
    question.subject = original.subject = other.subject = "physics"
    question.grade = original.grade = "高一"
    other.grade = "高二"
    question.options_json = {"options": [{"label": "A", "text": "磁通量变化率"}]}
    await db_session.commit()

    assert _ids(await client.get("/api/v1/questions", params={
        "q": "磁通量变化率", "subject": "physics", "grade": "高二", "region": "上海闵行区",
    })) == {str(question.id)}
    assert _ids(await client.get("/api/v1/questions", params={
        "q": "磁通量变化率", "subject": "physics", "grade": "高一", "region": "上海闵行区",
    })) == set()

    patch_resp = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": question.version, "subject": "math"},
    )
    assert patch_resp.status_code in (400, 409), patch_resp.text
