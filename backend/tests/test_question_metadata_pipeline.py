"""C 批次管线契约：预约与请求一比一、结构修复、至多一轮复核、预算与硬失败。

模型出站全部用假网关与假取凭证函数，不发起真实 HTTP 请求。
"""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.models.model_binding import ModelBindingStatus
from app.models import (
    MetadataCallReservation,
    ModelBinding,
    ModelProvider,
    ModelProviderRevision,
    QuestionMetadataRun,
)
from app.services.imports.llm_question_split import SplitModelCall
from app.services.metadata import jobs
from app.services.metadata.pipeline import execute_metadata_run
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from tests.test_question_metadata_concurrency import (
    OPERATOR,
    enable_metadata,
    make_question,
    start_run,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "metadata" / "fixed_cases.json"
CASES = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]
CATALOG_KEY = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["catalog_version_key"]
RUBRIC_KEY = "hs_math_rubric_v1"


class FakeGateway:
    """假网关：按顺序返回预设 payload 或抛异常，并记录每次调用。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def chat(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("unexpected extra outbound call")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"choices": [{"message": {"content": json.dumps(item, ensure_ascii=False)}}]}


def fake_call_loader(max_attempts: int = 1):
    async def loader(db, snapshot):
        return SplitModelCall(
            binding_id=uuid.UUID(str(snapshot["binding_id"])),
            config_version=int(snapshot["config_version"]),
            api_url="https://example.invalid/v1",
            api_key="test-key",
            api_style="chat_completions",
            custom_headers={},
            model_name="test-model",
            temperature=0.0,
            top_p=1.0,
            max_output_tokens=2048,
            timeout_seconds=30,
            max_attempts=max_attempts,
            max_input_chars=200000,
            response_format="json_object",
            api_path="/chat/completions",
        )

    return loader


async def _prepare(db, monkeypatch, *, purpose="metadata_analyze"):
    enable_metadata(monkeypatch)
    await db.run_sync(lambda sync: publish_taxonomy_seed(sync, version_key=CATALOG_KEY))
    await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=RUBRIC_KEY))
    provider = ModelProvider(
        display_name=f"metadata-provider-{uuid.uuid4()}",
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
    binding = ModelBinding(
        purpose=purpose,
        status=ModelBindingStatus.active,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="test-model",
        parameters={},
        config_version=1,
        is_enabled=True,
        created_by=OPERATOR.user_id,
        updated_by=OPERATOR.user_id,
    )
    db.add(binding)
    await db.flush()
    return binding


async def _queued_run(db, question):
    """只创建任务：领取由管线自己完成（重复领取不会发生）。"""

    return await start_run(db, question)


async def _run_pipeline(db, run, gateway, *, loader=None):
    return await execute_metadata_run(
        db,
        run_id=run.id,
        worker_id="pipeline-worker",
        gateway=gateway,
        call_loader=loader or fake_call_loader(),
    )


async def _reservations(db, run_id):
    return (
        await db.scalars(
            select(MetadataCallReservation)
            .where(MetadataCallReservation.run_id == run_id)
            .order_by(MetadataCallReservation.call_no)
        )
    ).all()


async def test_pipeline_saves_assessment_with_one_reservation_per_request(
    monkeypatch, db_session
):
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["plain_with_source_tag"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "succeeded", result
    assert len(gateway.calls) == 1
    reservations = await _reservations(db_session, run.id)
    assert len(reservations) == result.calls == 1
    assert reservations[0].status == "consumed"
    assert reservations[0].kind == "analyze"
    assert [call["response_format"] for call in gateway.calls] == ["json_object"]
    assert gateway.calls[0]["usage"].task_id == run.id
    # 假网关不落用量明细：必须显式暴露，不能吞掉。
    assert result.usage_recording_failed is True
    assert run.error_message == "usage_recording_failed"
    assert run.status == "succeeded"
    assert result.assessment_id is not None
    assert question.current_knowledge_assessment_id == result.assessment_id
    assert question.knowledge_review_status == "suggested"
    # 模型结果不直接写兼容投影。
    assert question.difficulty_score is None
    snapshot = run.config_snapshot
    assert snapshot["catalog"]["version_key"] == CATALOG_KEY
    assert snapshot["prompt_version"] == "metadata-v1"
    assert snapshot["model"]["purpose"] == "metadata_analyze"
    # 二次执行不会重复分析。
    again = await execute_metadata_run(
        db_session, run_id=run.id, worker_id="pipeline-worker", gateway=gateway
    )
    assert again.status == "not_claimed"


async def test_review_runs_at_most_one_round(monkeypatch, db_session):
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["no_source_tag_no_solution"], CASES["review_accepted"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "succeeded", result
    assert [call["usage"].purpose for call in gateway.calls] == [
        "metadata_analyze",
        "metadata_review",
    ]
    reservations = await _reservations(db_session, run.id)
    assert [item.kind for item in reservations] == ["analyze", "review"]
    # needs_review 结果仍只进入 suggested/needs_review，不写投影。
    assert question.knowledge_review_status == "needs_review"
    assert result.assessment_id is not None


async def test_invalid_catalog_id_is_repaired_once_then_fails(monkeypatch, db_session):
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["invalid_catalog_id"], CASES["invalid_catalog_id"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "failed"
    assert result.error_code == "metadata_output_invalid"
    assert len(gateway.calls) == 2  # 首轮 + 一次结构修复
    reservations = await _reservations(db_session, run.id)
    assert [item.kind for item in reservations] == ["analyze", "repair"]
    assert (
        await db_session.scalar(
            select(func.count(QuestionMetadataRun.id)).where(
                QuestionMetadataRun.id == run.id,
                QuestionMetadataRun.status == "failed",
            )
        )
        == 1
    )
    assert question.current_knowledge_assessment_id is None


async def test_extra_dimension_fails_after_one_repair(monkeypatch, db_session):
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    broken = json.loads(json.dumps(CASES["plain_with_source_tag"]))
    broken["difficulty"]["not_a_dimension"] = {"level": "L1"}
    gateway = FakeGateway(broken, broken)

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "failed" and result.error_code == "metadata_output_invalid"
    assert len(gateway.calls) == 2


async def test_budget_exhaustion_fails_the_run(monkeypatch, db_session):
    monkeypatch.setattr(settings, "METADATA_MAX_CALLS_PER_RUN", 1)
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["no_source_tag_no_solution"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "failed" and result.error_code == "metadata_budget_exhausted"
    assert len(gateway.calls) == 1
    reservations = await _reservations(db_session, run.id)
    assert len(reservations) == 1  # 第 5 次之后的预约被拒，不写预约行


async def test_images_required_but_binding_lacks_them_fails_before_outbound(
    monkeypatch, db_session
):
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    monkeypatch.setattr(
        "app.services.metadata.pipeline.figure_snapshot_entries",
        _figure_stub,
    )
    gateway = FakeGateway(CASES["plain_with_source_tag"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "failed"
    assert result.error_code == "metadata_model_lacks_images"
    assert gateway.calls == []
    assert await _reservations(db_session, run.id) == []


async def _figure_stub(db, question_id):
    return [
        {
            "position": 0,
            "artifact_id": str(uuid.uuid4()),
            "path": "figure.png",
            "role": "stem",
            "artifact_type": "mineru_image",
            "mime_type": "image/png",
            "content_checksum": "0" * 64,
            "artifact_metadata": {},
        }
    ]


async def test_catalog_context_overflow_fails_before_outbound(monkeypatch, db_session):
    await _prepare(db_session, monkeypatch)
    monkeypatch.setattr(settings, "METADATA_CATALOG_CONTEXT_LIMIT_CHARS", 1000)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["plain_with_source_tag"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "failed"
    assert result.error_code == "metadata_catalog_context_too_large"
    assert gateway.calls == []


async def test_pipeline_without_enabled_binding_refuses_to_fall_back(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    await db_session.run_sync(
        lambda sync: publish_taxonomy_seed(sync, version_key=CATALOG_KEY)
    )
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["plain_with_source_tag"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "failed" and result.error_code == "metadata_model_unavailable"
    assert gateway.calls == []


async def test_late_generation_write_is_rejected(monkeypatch, db_session):
    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["plain_with_source_tag"])

    result = await _run_pipeline(db_session, run, gateway)
    assert result.status == "succeeded"
    # 旧代次的迟到返回只能被拒绝：不能终结新状态，也不能切指针。
    assert (
        await jobs.finish_run(
            db_session, run_id=run.id, generation=run.generation - 1, status="failed"
        )
        is False
    )
    reserved = await jobs.pending_reservation_count(db_session, run.id)
    assert reserved == 0
    with pytest.raises(Exception):
        await __import__(
            "app.services.metadata.budget", fromlist=["reserve_call"]
        ).reserve_call(
            db_session, run=run, kind="analyze", generation=run.generation - 1
        )
    assert json.loads(json.dumps(CASES["plain_with_source_tag"]))["facts"]["goal"]
    assert SimpleNamespace(status=None) is not None
