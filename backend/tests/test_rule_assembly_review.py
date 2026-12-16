"""PDF 规则组装 + 图文 v3 审核纵切：新默认冻结、零识别 LLM、自动批准。

历史人工复用（`reuse_strategy=True`）语义不变，由既有
`test_block_role_reuse_pipeline.py` / `test_block_role_field_assembly.py` 回归覆盖；
本文件只验新 marker 的默认冻结、坏快照拒绝、真实块角色组装与 v3 通过后的发布。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ModelBinding,
    PaperQuestion,
    Question,
    QuestionCandidate,
)
from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
from app.services.imports.ai_review_config import (
    RULE_ASSEMBLY_STRATEGY,
    ai_review_enabled,
    rule_assembly_enabled,
)
from app.services.imports.execution_config import execution_summary, incomplete_reason, snapshot_bindings
from app.services.imports.recognition import (
    describe_recognition_options,
    freeze_region_selection,
    recognition_fields,
)
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.imports.region_review import confirm_regions, region_detail
from app.services.imports.review_mode import recognition_requires_human
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.route import run_route
from app.services.questions.source_review import content_hash_of
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.utils.errors import BusinessError
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal, USER_ID
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    confirm_kwargs,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.test_ai_review_config import _inputs
from tests.test_ai_review_engine import _FakeEmbeddingClient, _seed_review_binding


@pytest.fixture
def sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _seeded_job(session, tmp_path, monkeypatch):
    """只写标准 PDF/绑定行，不跑任何阶段；用于冻结与选项查询。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    seeded = seed_region_job(session, tmp_path / "storage")
    job = session.get(ImportJob, seeded["job_id"])
    _seed_review_binding(session, job)
    session.commit()
    session.refresh(job)
    return job, seeded


def _rule_inputs(job) -> dict:
    """把真实任务的冻结输入改成合法规则组装快照；不改产品代码。"""

    inputs = dict(job.stage_inputs or {})
    inputs.pop("extract_binding", None)
    inputs.update(
        recognition_mode="mineru",
        recognition_strategy=RULE_ASSEMBLY_STRATEGY,
        reuse_policy=REUSE_POLICY,
        reuse_extraction_version=BLOCK_FIELDS_VERSION,
        review_policy="ai-exception-review-v1",
        review_mode="automatic",
    )
    return inputs


def _seed_rule_region(session, tmp_path, monkeypatch):
    """整卷 MinerU → 定位 → 裁剪确认 → 合法规则快照；返回 (job, seeded, gateway, whole, detail)。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    seeded = seed_region_job(session, tmp_path / "storage")
    job = session.get(ImportJob, seeded["job_id"])
    previous = session.get(ImportJob, seeded["old_job_id"])
    previous.created_at = job.created_at - timedelta(seconds=1)
    session.commit()

    # 审核绑定必须是真实的 question_review 行；规则快照必须在裁剪确认前生效，
    # 因为确认阶段按 block_fields_enabled 绑定块角色（缺版本会被拒）。
    _seed_review_binding(session, job)
    session.refresh(job)
    job.stage_inputs = _rule_inputs(job)
    session.commit()
    session.refresh(job)
    assert rule_assembly_enabled(job.stage_inputs) is True

    whole = FakeMinerUClient(mineru_result(tmp_path))
    run_mineru(session, job.id, client=whole)
    run_locating_questions(session, job.id)
    session.refresh(job)
    # 合法规则策略下定位阶段会走系统自动确认（confirmation_mode="system"），
    # 任务直接进入提取队列；不再要求人工裁剪停点，也不改写产品为人工。
    detail = region_detail(session, job.id, ADMIN)
    if job.status is ImportJobStatus.awaiting_region_review:
        # 自动确认失败只会转人工；此处仍用真实接口确认，保留同一材料。
        confirm_regions(session, job.id, detail["revision"], [], ADMIN, **confirm_kwargs(detail))
        session.refresh(job)
    assert job.status in {ImportJobStatus.queued, ImportJobStatus.running}, job.error_detail
    assert job.current_stage is ImportJobStage.extracting_questions
    assert detail["confirmed_revision"] == detail["revision"]
    assert job.stage_states["awaiting_region_review"]["mode"] == "system"
    return job, seeded, gateway, whole, detail


def _review_for_request(request: dict) -> dict:
    """按新执行的冻结 wire 构造响应，不把 v4 替身冒充当前协议。"""

    schema = request["response_schema"]
    return {
        **({"unresolved": []} if schema in {"question-ai-review-transcription-v5", "question-ai-review-transcription-v6"} else {}),
        **({"solution_regeneration": None} if schema == "question-ai-review-transcription-v6" else {}),
        "schema_version": schema,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
        },
        "source_content": {
            "answer": "absent" if not (request["candidate"].get("answer_text") or "").strip() else "present",
            "solution": "absent" if not (request["candidate"].get("solution_text") or "").strip() else "present",
            "notes": "absent" if not (request["candidate"].get("notes_text") or "").strip() else "present",
        },
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "not_applicable",
            "solution_text": "not_applicable",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
    }


# ------------------------------------------------------------------ 冻结与选项


def test_pdf_default_freeze_uses_rule_assembly_without_extract_binding(sessions, tmp_path, monkeypatch):
    """PDF 新建默认冻结规则组装：mode=mineru、独立审核绑定、无 extract_binding。"""

    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test")

    with sessions() as session:
        job, _seeded = _seeded_job(session, tmp_path, monkeypatch)

        async def freeze():
            async with TestSessionLocal() as db:
                return await freeze_region_selection(db, None, version="mineru-region-v1")

        selection = asyncio.run(freeze())
        assert job.stage_inputs  # 真实任务行仍存在，冻结只读绑定，不改历史任务

    assert selection["recognition_mode"] == "mineru"
    assert selection["recognition_strategy"] == RULE_ASSEMBLY_STRATEGY
    assert selection["reuse_policy"] == REUSE_POLICY
    assert selection["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert selection["review_policy"] == "ai-exception-review-v1"
    assert selection["review_mode"] == "automatic"
    assert "extract_binding" not in selection
    assert "recognition_review" not in selection
    assert selection["ai_review"]["binding"]["purpose"] == "question_review"
    assert ai_review_enabled(selection) is True
    assert rule_assembly_enabled(selection) is True
    assert recognition_requires_human(selection) is False
    # 复制到子任务时必须带上 reuse_*，且不要求逐题识别绑定。
    copied = recognition_fields(selection)
    assert copied["reuse_policy"] == REUSE_POLICY
    assert copied["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert "extract_binding" not in copied
    # 执行摘要完整且不展示逐题识别绑定。
    assert execution_summary(selection)["complete"] is True
    assert incomplete_reason(selection) is None
    assert not [key for key in dict(snapshot_bindings(selection)) if key.startswith("extract_binding.")]


def test_disabling_vision_role_blocks_pdf_location_and_zjw_extraction(sessions, tmp_path, monkeypatch):
    """视觉模型停用时 PDF 定位与 ZJW 均不可用，且 PDF 不宣告视觉模型。"""

    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test")

    with sessions() as session:
        _job, _seeded = _seeded_job(session, tmp_path, monkeypatch)
        vision = session.scalar(select(ModelBinding).where(ModelBinding.purpose == "question_extract_vision"))
        vision.is_enabled = False
        session.commit()

        async def options():
            async with TestSessionLocal() as db:
                return await describe_recognition_options(db, USER_ID)

        result = asyncio.run(options())

    pdf = result["mineru_region"]
    assert pdf["available"] is False
    assert "视觉识别角色已停用" in pdf["reason"]
    assert pdf["recognition_mode"] == "mineru"
    assert pdf["recognition_strategy"] == RULE_ASSEMBLY_STRATEGY
    assert pdf["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert pdf["model_name"] is None
    assert result["zjw_question"]["available"] is False
    assert result["zjw_question"]["reason"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"recognition_mode": "vision_llm"},
        {"recognition_mode": "mineru_llm"},
        {"reuse_policy": "some-other-reuse"},
        {"reuse_extraction_version": "confirmed-block-fields-v1"},
        {"review_mode": "manual"},
        {"review_policy": "two-human-gates-v1"},
        {"extract_binding": {"binding_id": "x"}},
        {"recognition_review": {"schema": "recognition-review-v1"}},
        {"pipeline_version": "zjw-question-llm-v1"},
    ],
)
def test_broken_rule_snapshot_is_rejected(overrides):
    """坏 reuse / 混用逐题识别 / ZJW 走 PDF 规则一律拒绝，不隐式回退。"""

    inputs = _inputs(
        recognition_strategy=RULE_ASSEMBLY_STRATEGY,
        recognition_mode="mineru",
        reuse_policy=REUSE_POLICY,
        reuse_extraction_version=BLOCK_FIELDS_VERSION,
        layout_binding={}, mineru_config={}, layout_config={},
    )
    assert ai_review_enabled(inputs) is True
    with pytest.raises(BusinessError):
        ai_review_enabled({**inputs, **overrides})


def test_zjw_cannot_freeze_pdf_rule_mode(sessions, tmp_path, monkeypatch):
    """组卷网选择不能冻结成 PDF 规则模式，仍要求视觉识别与版本选择。"""

    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test")

    with sessions() as session:
        _job, _seeded = _seeded_job(session, tmp_path, monkeypatch)

        async def freeze():
            async with TestSessionLocal() as db:
                return await freeze_region_selection(
                    db, "mineru", version=PIPELINE_ZJW_QUESTION, source_edition="student",
                )

        with pytest.raises(BusinessError):
            asyncio.run(freeze())


# ------------------------------------------------------- 真实规则组装 + 自动发布


def test_rule_job_runs_block_assembly_with_zero_llm_and_no_forced_human(sessions, tmp_path, monkeypatch):
    """新 PDF 规则任务：block_assembly、model_calls=0、正常 reuse 不再强置人工。"""

    with sessions() as session:
        job, _seeded, gateway, _whole, _detail = _seed_rule_region(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id)
        session.refresh(job)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.source_order)
        ))
        assert len(rows) == 2
        # 字段阶段没有逐题文本/视觉 LLM 调用；只有定位标签调用可能落库。
        assert gateway.vision_calls == 0
        for row in rows:
            evidence = row.split_evidence
            assert evidence["assembly"]["model_calls"] == 0
            assert evidence["extraction_method"] == "deterministic_block_roles"
            assert evidence["reuse"]["status"] == "whole_reused"
            assert evidence["reuse"]["extraction_version"] == BLOCK_FIELDS_VERSION
            assert evidence["model"] == {
                "kind": "program", "name": "deterministic_block_roles", "version": BLOCK_FIELDS_VERSION,
            }
            assert "requires_human_review" not in evidence, "正常规则复用不能强置人工"
            assert row.stem_text
        state = job.stage_states["extracting_questions"]
        assert state["model_calls"] == 0
        assert job.current_stage.value == "embedding"


def test_rule_reuse_with_real_problem_still_needs_human(sessions, tmp_path, monkeypatch):
    """规则任务里的真实 problems 仍保留并阻断自动批准，不因规则 marker 被清空。"""

    with sessions() as session:
        job, _seeded, _gateway, _whole, _detail = _seed_rule_region(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id)
        row = session.scalar(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id))
        evidence = dict(row.split_evidence)
        evidence["problems"] = ["figure_asset_missing"]
        evidence["content_hash"] = content_hash_of(row)
        row.split_evidence = evidence
        session.commit()
        row_id = row.id

        run_ai_review(session, job.id, reviewer=_review_for_request)
        session.expire_all()
        job = session.get(ImportJob, job.id)
        row = session.get(QuestionCandidate, row_id)
        record = row.split_evidence["ai_review"]
        assert record["status"] == "needs_review"
        assert row.split_evidence.get("problems") == ["figure_asset_missing"]
        assert current_ai_review_passed(row, job) is False


def test_rule_job_v4_pass_reaches_automatic_approval_and_publication(sessions, tmp_path, monkeypatch):
    """最关键纵切：规则块组装 + v4 图文通过 → 自动批准并发布正式题。"""

    with sessions() as session:
        job, _seeded, gateway, _whole, _detail = _seed_rule_region(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id)
        run_ai_review(session, job.id, reviewer=_review_for_request)
        session.expire_all()
        job = session.get(ImportJob, job.id)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.source_order)
        ))
        assert rows and all(row.split_evidence["ai_review"]["status"] == "passed" for row in rows)
        assert all(current_ai_review_passed(row, job) for row in rows)

        run_embedding(session, job.id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job.id) is True
        run_route(session, job.id)
        session.expire_all()
        job = session.get(ImportJob, job.id)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.source_order)
        ))
        assert [row.status for row in rows] == [CandidateStatus.approved, CandidateStatus.approved]
        questions = list(session.scalars(select(Question).where(Question.created_by_job_id == job.id)))
        assert len(questions) == 2
        approval = rows[0].split_evidence["system_approval"]
        assert approval["policy"] == "ai-exception-review-v1"
        assert approval["result_version"] == approval["candidate_version"] + 1 == rows[0].version
        relation = session.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == rows[0].id))
        assert relation is not None and relation.question_id in {q.id for q in questions}
        # 自动批准不产生答案/解析，也不生成内容。
        for question in questions:
            assert question.answer_text in (None, "")
            assert question.solution_text in (None, "")
        assert gateway.vision_calls == 0
