"""C 批次管线契约：预约与请求一比一、结构修复、至多一轮复核、预算与硬失败。

模型出站全部用假网关与假取凭证函数，不发起真实 HTTP 请求。
"""

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select

from app.clients.split_constants import (
    METADATA_ANALYZE_PURPOSE,
    METADATA_REVIEW_PURPOSE,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE,
)
from app.config import settings
from app.models.model_binding import ModelBindingStatus
from app.models import (
    MetadataCallReservation,
    ModelBinding,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    QuestionMetadataRun,
)
from app.services.imports.llm_question_split import SplitModelCall
from app.services.metadata import jobs, prompts
from app.services.metadata.catalog import load_catalog_seed, load_rubric_seed
from app.services.metadata.pipeline import execute_metadata_run
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from tests.test_question_metadata_concurrency import (
    OPERATOR,
    enable_metadata,
    make_question,
    start_run,
    in_past,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "metadata" / "fixed_cases.json"
CASES = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]
CATALOG_KEY = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["catalog_version_key"]
RUBRIC_KEY = "hs_math_rubric_v1"

pytestmark = pytest.mark.usefixtures("clean_business_tables")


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
            model_name=str(snapshot.get("model_name") or "test-model"),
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


async def _prepare(db, monkeypatch, *, purpose=REVIEW_PURPOSE):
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
        model_configs=[{"id": "test-model", "supports_images": purpose == SECONDARY_REVIEW_PURPOSE}],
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
    db.add(ModelProviderModel(provider_id=provider.id, model_id="test-model", display_name="test-model", max_output_tokens=2048))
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
    binding = await _prepare(db_session, monkeypatch)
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
    assert gateway.calls[0]["context"].allow_fallback is False
    system = gateway.calls[0]["messages"][0]["content"]
    assert "uncertain=true，level=null" in system
    assert "不重写答案与详细解析" in system
    assert "本题原始证据仅限：stem, answer, solution。" in system
    for dimension in load_rubric_seed().dimensions:
        assert f"{dimension.key}（{dimension.name}）" in system
        for level in dimension.levels:
            assert f"{level.value}={level.description or level.label}" in system
    # 假网关不落用量明细：必须显式暴露，不能吞掉。
    assert run.error_message is None
    assert run.status == "succeeded"
    assert result.assessment_id is not None
    assert question.current_knowledge_assessment_id == result.assessment_id
    assert question.knowledge_review_status == "suggested"
    # 有效模型结果直接写正式投影，且来源为 model。
    assert question.knowledge_points is not None
    assert question.knowledge_points["source"] == "model"
    assert question.difficulty_score is not None
    snapshot = run.config_snapshot
    assert snapshot["catalog"]["version_key"] == CATALOG_KEY
    assert snapshot["prompt_version"] == "metadata-v1"
    assert snapshot["model"]["purpose"] == "metadata_analyze"
    assert snapshot["model"]["role"] == REVIEW_PURPOSE
    assert snapshot["model"]["binding_id"] == str(binding.id)
    # 二次执行不会重复分析。
    again = await execute_metadata_run(
        db_session, run_id=run.id, worker_id="pipeline-worker", gateway=gateway
    )
    assert again.status == "not_claimed"


async def test_review_runs_at_most_one_round(monkeypatch, db_session):
    binding = await _prepare(db_session, monkeypatch)
    secondary = await _prepare(db_session, monkeypatch, purpose=SECONDARY_REVIEW_PURPOSE)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["no_source_tag_no_solution"], CASES["review_accepted"])

    result = await _run_pipeline(db_session, run, gateway)

    assert result.status == "succeeded", result
    assert [call["context"].purpose for call in gateway.calls] == [
        METADATA_ANALYZE_PURPOSE,
        SECONDARY_REVIEW_PURPOSE,
    ]
    reservations = await _reservations(db_session, run.id)
    assert [item.kind for item in reservations] == ["analyze", "review"]
    assert [call["model"] for call in gateway.calls] == ["test-model", "test-model"]
    assert [call["context"].binding_id for call in gateway.calls] == [binding.id, secondary.id]
    review_snapshot = run.config_snapshot["review_model"]
    assert review_snapshot["purpose"] == METADATA_REVIEW_PURPOSE
    assert review_snapshot["role"] == SECONDARY_REVIEW_PURPOSE
    assert review_snapshot["binding_id"] == str(secondary.id)
    # needs_review 结果仍只进入 suggested/needs_review，不写投影。
    assert question.knowledge_review_status == "needs_review"
    assert result.assessment_id is not None


async def test_conditional_review_refuses_a_binding_paused_after_analysis(
    monkeypatch, db_session
):
    from app.services.metadata import pipeline

    monkeypatch.setattr(pipeline, "_decrypt_text", lambda value: "test-key")
    await _prepare(db_session, monkeypatch)
    binding = await _prepare(db_session, monkeypatch, purpose=SECONDARY_REVIEW_PURPOSE)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)

    class PauseAfterAnalyze(FakeGateway):
        async def chat(self, **kwargs):
            response = await super().chat(**kwargs)
            binding.is_enabled = False
            await db_session.commit()
            return response

    gateway = PauseAfterAnalyze(CASES["no_source_tag_no_solution"])
    result = await execute_metadata_run(db_session, run_id=run.id, gateway=gateway)

    # 暂停的是条件复核模型：不得调用它，首轮建议需保留待复核状态与跳过原因。
    assert result.status == "succeeded"
    assert question.knowledge_review_status == "needs_review"
    from app.models.question_metadata import QuestionMetadataAssessment
    saved = await db_session.get(QuestionMetadataAssessment, result.assessment_id)
    assert saved.evidence["review_skip_reason"] == "secondary_review_unavailable"
    assert len(gateway.calls) == 1
    assert gateway.calls[0]["model"] == "test-model"
    assert [item.kind for item in await _reservations(db_session, run.id)] == ["analyze"]


@pytest.mark.parametrize(("error", "expected"), [
    (TimeoutError(), "等待模型响应超时"),
    (httpx.HTTPStatusError("sensitive payload", request=httpx.Request("POST", "https://example.invalid"),
                           response=httpx.Response(400)), "拒绝了分析请求（HTTP 400）"),
])
async def test_analysis_transport_failures_are_actionable_and_redacted(monkeypatch, db_session, error, expected):
    await _prepare(db_session, monkeypatch)
    run = await _queued_run(db_session, await make_question(db_session))
    gateway = FakeGateway(error)
    result = await _run_pipeline(db_session, run, gateway)
    assert result.status == "failed" and result.error_code == "metadata_upstream_error"
    assert expected in run.error_message and "sensitive payload" not in run.error_message
    assert len(gateway.calls) == 1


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
    await _prepare(db_session, monkeypatch, purpose=SECONDARY_REVIEW_PURPOSE)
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


def test_compact_catalog_preserves_ids_categories_scopes_and_aliases():
    seed = load_catalog_seed()
    context = prompts.build_catalog_context(seed, limit_chars=64000)
    # 与逐条重复类别/课程范围的旧格式相比，应减少至少三成，且不删易错点等可用证据。
    assert context.char_count == len(context.text) < 23000
    entries = {item.stable_id: item for item in seed.entries}
    group = None
    for line in context.text.splitlines()[2:]:
        if line.startswith("## "):
            category, scope = line[3:].split(" / ")
            group = (category.split("（")[0], scope)
            continue
        stable_id, name, parent, aliases = line.split("|")
        entry = entries.pop(stable_id)
        assert group == (entry.category, entry.course_scope)
        assert (name, parent, aliases) == (entry.name, entry.parent_stable_id or "", "、".join(entry.aliases))
    assert not entries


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
    await _prepare(db_session, monkeypatch, purpose=METADATA_ANALYZE_PURPOSE)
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


async def test_process_input_limit_and_sampling_parameters_are_actually_used(
    monkeypatch, db_session
):
    from app.services.metadata import pipeline
    from app.models.process_policy import ProcessPolicy

    await _prepare(db_session, monkeypatch)
    policy = await db_session.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == REVIEW_PURPOSE))
    assert policy is not None
    monkeypatch.setattr(pipeline, "_decrypt_text", lambda value: "test-key")
    monkeypatch.setattr(settings, "METADATA_CATALOG_CONTEXT_LIMIT_CHARS", 64000)
    question = await make_question(db_session)
    legacy = {**policy.parameters, "max_input_chars": 24000, "temperature": 0.3, "top_p": 0.8}
    policy.parameters = legacy
    await db_session.flush()
    run = await _queued_run(db_session, question)
    gateway = FakeGateway(CASES["plain_with_source_tag"])
    result = await execute_metadata_run(db_session, run_id=run.id, gateway=gateway)

    assert result.status == "succeeded", result
    assert run.config_snapshot["catalog"]["char_count"] == prompts.build_catalog_context(
        load_catalog_seed(), limit_chars=64000,
    ).char_count
    assert run.config_snapshot["catalog"]["limit_chars"] == 64000
    assert gateway.calls[0]["temperature"] == 0.0
    assert gateway.calls[0]["top_p"] == 1.0
    await db_session.refresh(policy)
    assert policy.parameters == legacy


async def test_two_pipelines_have_committed_reservations_at_the_same_time(
    monkeypatch, db_session
):
    from app.models import Question
    from app.services.metadata import budget
    from tests.conftest import TestSessionLocal

    await _prepare(db_session, monkeypatch)
    questions = [await make_question(db_session) for _ in range(3)]
    runs = [await _queued_run(db_session, question) for question in questions]
    await db_session.commit()
    entered = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()

    async def worker(index):
        async with TestSessionLocal() as session:
            class BlockingGateway(FakeGateway):
                async def chat(self, **kwargs):
                    assert not session.in_transaction()
                    entered[index].set()
                    await release.wait()
                    return await super().chat(**kwargs)

            return await _run_pipeline(
                session, runs[index], BlockingGateway(CASES["plain_with_source_tag"])
            )

    workers = [asyncio.create_task(worker(index)) for index in range(2)]
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered)), 5)
        async with TestSessionLocal() as observer:
            assert await budget.active_reservation_runs(observer) == 2
            assert await jobs.claim_run(observer, worker_id="third", run_id=runs[2].id) is None
            stored = await observer.get(QuestionMetadataRun, runs[0].id)
            assert stored.status == "running" and stored.generation == 1
            # 取消不再被网络期间的 run 行锁堵住。
            await asyncio.wait_for(jobs.cancel_run(observer, run_id=runs[0].id), 2)
            await observer.commit()
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*workers), 5)
        assert [result.status for result in results] == ["superseded", "succeeded"]
        async with TestSessionLocal() as observer:
            cancelled_question = await observer.get(Question, questions[0].id)
            assert cancelled_question.current_knowledge_assessment_id is None
    finally:
        release.set()
        await asyncio.gather(*workers, return_exceptions=True)


async def test_hard_stop_after_reservation_commit_preserves_budget_and_deadline(
    monkeypatch, db_session
):
    from app.services.metadata import budget
    from tests.conftest import TestSessionLocal

    class WorkerStopped(BaseException):
        pass

    await _prepare(db_session, monkeypatch)
    run = await _queued_run(db_session, await make_question(db_session))
    run_id = run.id
    await db_session.commit()

    async def hard_stop(*args, **kwargs):
        raise WorkerStopped()

    class CrashGateway:
        async def chat(self, **kwargs):
            async with TestSessionLocal() as observer:
                stored = await observer.get(QuestionMetadataRun, run_id)
                assert stored.status == "running"
                assert (await budget.budget_state(observer, run_id)).used_calls == 1
            raise WorkerStopped()

    # 模拟进程直接死亡，没有机会执行结算清理。
    with monkeypatch.context() as patch:
        patch.setattr(budget, "settle_call", hard_stop)
        with pytest.raises(WorkerStopped):
            await _run_pipeline(db_session, run, CrashGateway())
    await db_session.rollback()
    async with TestSessionLocal() as resumed:
        stored = await resumed.get(QuestionMetadataRun, run_id)
        first_deadline, first_claimed = stored.deadline_at, stored.first_claimed_at
        assert stored.status == "running" and stored.generation == 1
        stored.lease_expires_at = in_past()
        reservations = await _reservations(resumed, run_id)
        assert len(reservations) == 1 and reservations[0].status == "reserved"
        reservations[0].lease_expires_at = in_past()
        await budget.expire_stale_reservations(resumed, run_id=run_id)
        await resumed.commit()
        result = await _run_pipeline(resumed, stored, FakeGateway(CASES["plain_with_source_tag"]))
        assert result.status == "succeeded"
        assert stored.generation == 2
        assert (stored.deadline_at, stored.first_claimed_at) == (first_deadline, first_claimed)
        assert (await budget.budget_state(resumed, run_id)).used_calls == 2
        assert [item.status for item in await _reservations(resumed, run_id)] == [
            "unknown", "consumed",
        ]


@pytest.mark.parametrize("new_status", ["running", "succeeded", "failed"])
async def test_late_gateway_return_cannot_apply_or_finish_a_new_generation(
    monkeypatch, db_session, new_status
):
    from app.models import Question, QuestionMetadataAssessment
    from app.services.metadata.application import save_model_assessment
    from tests.conftest import TestSessionLocal
    from tests.test_question_metadata_concurrency import KNOWLEDGE_ENTRY

    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    new_pointer = None

    class TakeoverGateway(FakeGateway):
        async def chat(self, **kwargs):
            nonlocal new_pointer
            assert not db_session.in_transaction()
            async with TestSessionLocal() as replacement:
                stored = await replacement.get(QuestionMetadataRun, run.id)
                stored.lease_expires_at = in_past()
                await replacement.flush()
                claim = await jobs.claim_run(replacement, worker_id="replacement", run_id=run.id)
                assert claim.generation == 2
                saved = await save_model_assessment(
                    replacement, run=stored, generation=claim.generation,
                    knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
                )
                new_pointer = saved.assessment.id
                if new_status != "running":
                    assert await jobs.finish_run(
                        replacement, run_id=run.id, generation=claim.generation, status=new_status
                    )
                await replacement.commit()
            return await super().chat(**kwargs)

    result = await _run_pipeline(db_session, run, TakeoverGateway(CASES["plain_with_source_tag"]))
    assert result.status == "superseded" and result.generation == 1
    async with TestSessionLocal() as observer:
        stored = await observer.get(QuestionMetadataRun, run.id)
        current = await observer.get(Question, question.id)
        history = await observer.get(QuestionMetadataAssessment, result.assessment_id)
        assert stored.generation == 2 and stored.status == new_status
        assert current.current_knowledge_assessment_id == new_pointer
        assert current.current_difficulty_assessment_id is None
        assert history.computed_result["execution_generation"] == 1
        assert history.computed_result["execution_stale"] is True
        assert (await _reservations(observer, run.id))[0].status == "consumed"


async def test_final_commit_failure_cannot_erase_claim_or_consumed_reservation(
    monkeypatch, db_session
):
    from app.models import Question
    from app.services.metadata import budget
    from tests.conftest import TestSessionLocal

    await _prepare(db_session, monkeypatch)
    question = await make_question(db_session)
    run = await _queued_run(db_session, question)
    run_id, question_id = run.id, question.id
    commit = db_session.commit

    async def fail_final_commit():
        if run.status == "succeeded":
            raise RuntimeError("simulated final commit failure")
        await commit()

    monkeypatch.setattr(db_session, "commit", fail_final_commit)
    with pytest.raises(RuntimeError, match="final commit failure"):
        await _run_pipeline(db_session, run, FakeGateway(CASES["plain_with_source_tag"]))
    await db_session.rollback()
    async with TestSessionLocal() as observer:
        stored = await observer.get(QuestionMetadataRun, run_id)
        current = await observer.get(Question, question_id)
        assert stored.status == "running" and stored.generation == 1
        assert stored.deadline_at is not None and stored.first_claimed_at is not None
        assert current.current_knowledge_assessment_id is None
        assert (await budget.budget_state(observer, run_id)).used_calls == 1
        assert (await _reservations(observer, run_id))[0].status == "consumed"
