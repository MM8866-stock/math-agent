"""独立难度分析（hs_math_matrix_v2）链路测试。

覆盖：
1. v1 + v2 共同发布时，新独立任务优先选中 hs_math_matrix_v2 并持久化到 metadata view/current 与 run api。
2. 人工 confirm / replace 保持版本与档位、分数均为空。
3. 已有旧规则冻结的任务仍使用 v1；规则或快照发生漂移时在调用模型前失败。
4. source_refs=['stem'] 时 validate_analysis_payload / validate_review_payload 拒绝不存在的 solution 或将推导步骤作 source。
5. 打乱 KCT 维度顺序后仍按键查表。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace

import pytest
from sqlalchemy import select

from app.api import question_metadata as metadata_api
from app.clients.split_constants import REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE
from app.models import (
    DifficultyDimension,
    DifficultyLevel,
    DifficultyRubric,
    MetadataCallReservation,
    ModelBinding,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    QuestionMetadataAssessment,
    QuestionMetadataRun,
)
from app.models.model_binding import ModelBindingStatus
from app.services.imports.llm_question_split import SplitModelCall
from app.services.metadata.matrix import (
    MATRIX_KEYS,
    MATRIX_SCHEME,
    MATRIX_VERSION,
    load_matrix_seed,
    matrix_label,
)
from app.services.metadata.pipeline import execute_metadata_run
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from app.services.metadata.schemas import validate_analysis_payload, validate_review_payload
from app.services.metadata.scoring import summarize_scores
from app.services.metadata.snapshot import MetadataRunFailure
from tests.test_question_metadata_concurrency import (
    OPERATOR,
    SCOPE,
    enable_metadata,
    make_question,
    start_run,
)

CATALOG_KEY = "hs_math_v1"
V1_RUBRIC_KEY = "hs_math_rubric_v1"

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


class FakeDispatcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def delay(self, value: str) -> None:
        self.calls.append(value)


def fake_call_loader(max_attempts: int = 1):
    async def loader(db, snapshot):
        del db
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


async def _setup_model_binding(db, *, purpose: str = REVIEW_PURPOSE) -> ModelBinding:
    provider = ModelProvider(
        display_name=f"matrix-provider-{uuid.uuid4()}",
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
        model_configs=[
            {"id": "test-model", "supports_images": purpose == SECONDARY_REVIEW_PURPOSE}
        ],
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
    db.add(
        ModelProviderModel(
            provider_id=provider.id,
            model_id="test-model",
            display_name="test-model",
            max_output_tokens=2048,
        )
    )
    await db.flush()
    return binding


async def _publish_all(db, *, include_v2: bool = True) -> dict[str, DifficultyRubric]:
    await db.run_sync(lambda sync: publish_taxonomy_seed(sync, version_key=CATALOG_KEY))
    await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=V1_RUBRIC_KEY))
    if include_v2:
        await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=MATRIX_VERSION))
    rubrics = (
        await db.scalars(select(DifficultyRubric).where(DifficultyRubric.subject == "math"))
    ).all()
    return {row.version_key: row for row in rubrics if row.version_key}


_OMIT = object()


def _matrix_payload(
    *,
    knowledge_level: str = "L2",
    computation_level: str = "L2",
    thinking_level: str = "L2",
    order: tuple[str, ...] = MATRIX_KEYS,
    difficulty_evidence_type: str = "source",
    difficulty_evidence_refs: list[str] | None = None,
    steps: list[dict] | None = None,
    assessment_scope: object = SCOPE,
) -> dict:
    levels = {
        "knowledge": knowledge_level,
        "computation": computation_level,
        "thinking": thinking_level,
    }
    refs = difficulty_evidence_refs if difficulty_evidence_refs is not None else ["stem"]
    difficulty = {
        key: {
            "level": levels[key],
            "uncertain": False,
            "evidence_type": difficulty_evidence_type,
            "evidence_refs": list(refs),
            "note": f"{key} 依据",
        }
        for key in order
    }
    return {
        "facts": {
            "goal": "求函数值",
            "conditions": ["f(x)=x^2"],
            "missing": [],
            "contradictions": [],
        },
        "steps": steps
        if steps is not None
        else [
            {
                "id": "s1",
                "action": "代入 x=1 计算",
                "depends_on": [],
                "evidence_type": "source",
                "evidence_refs": ["stem"],
            }
        ],
        "knowledge": [
            {
                "stable_id": "hs.set_logic.set.membership",
                "category": "knowledge",
                "role": "core",
                "sub_question": None,
                "evidence_type": "source",
                "evidence_refs": ["stem"],
                "confidence": 0.9,
            }
        ],
        "methods": [],
        "pitfalls": [],
        "unmapped_concepts": [],
        "source_tag_check": {
            "present": True,
            "value": "集合与常用逻辑",
            "verdict": "accepted",
            "reason": "一致",
        },
        "issues": [],
        "difficulty": difficulty,
        **({} if assessment_scope is _OMIT else {"assessment_scope": assessment_scope}),
    }


def _v1_payload() -> dict:
    v1_keys = (
        "knowledge_span",
        "reasoning_depth",
        "method_entry",
        "condition_transform",
        "computation_load",
        "case_analysis",
        "representation_switch",
        "pitfall_density",
    )
    payload = _matrix_payload(assessment_scope=_OMIT)
    payload["difficulty"] = {
        key: {
            "level": "L1",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_refs": ["stem"],
            "note": None,
        }
        for key in v1_keys
    }
    return payload


async def test_new_run_prefers_matrix_v2_and_exposes_in_metadata_view_and_run_api(
    client, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    dispatcher = FakeDispatcher()
    monkeypatch.setattr(metadata_api, "dispatch_metadata_run", dispatcher)

    rubrics = await _publish_all(db_session, include_v2=True)
    matrix_rubric = rubrics[MATRIX_VERSION]
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    await db_session.commit()

    create_resp = await client.post(
        f"/api/v1/questions/{question.id}/metadata-runs",
        json={
            "question_version": question.version,
            "course_scope": SCOPE,
            "idempotency_key": "matrix-v2-create-1",
        },
    )
    assert create_resp.status_code == 202
    run_id = uuid.UUID(create_resp.json()["run_id"])
    assert dispatcher.calls == [str(run_id)]

    run = await db_session.get(QuestionMetadataRun, run_id)
    assert run is not None
    assert run.config_snapshot["rubric"] == {
        "version_key": MATRIX_VERSION,
        "content_hash": load_matrix_seed().content_hash,
    }

    gateway = FakeGateway(
        _matrix_payload(
            knowledge_level="L2",
            computation_level="L2",
            thinking_level="L2",
            assessment_scope="hs_required_plus_selective",
        )
    )
    result = await execute_metadata_run(
        db_session,
        run_id=run_id,
        worker_id="matrix-worker",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "succeeded"
    assert len(gateway.calls) == 1
    await db_session.commit()

    expected_label = matrix_label("L2", "L2", "L2")
    assert expected_label == "中等"

    view_resp = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert view_resp.status_code == 200
    view = view_resp.json()
    diff_dim = view["dimensions"]["difficulty"]
    assert diff_dim["review_status"] == "suggested"
    assert diff_dim["current_assessment"]["difficulty_scheme"] == MATRIX_SCHEME
    assert diff_dim["current_assessment"]["difficulty_label"] == expected_label
    assert diff_dim["current_assessment"]["difficulty_total_score"] is None
    assert diff_dim["current_assessment"]["difficulty_final_score"] is None
    assert diff_dim["difficulty"]["scheme"] == MATRIX_SCHEME
    assert diff_dim["difficulty"]["label"] == expected_label
    assert diff_dim["difficulty"]["total_score"] is None
    assert diff_dim["difficulty"]["final_score"] is None
    assert len(diff_dim["difficulty"]["dimensions"]) == 3
    assert all(d["score"] is None and d["max_score"] is None for d in diff_dim["difficulty"]["dimensions"])
    assert view["projection"]["difficulty_label"] == expected_label
    assert view["projection"]["difficulty_score"] is None
    assert view["projection"]["difficulty_rubric_id"] == str(matrix_rubric.id)
    assert view["latest_run"]["course_scope"] == SCOPE
    assert view["generated_course_scope"] == "hs_required_plus_selective"

    run_resp = await client.get(f"/api/v1/questions/{question.id}/metadata-runs/{run_id}")
    assert run_resp.status_code == 200
    run_body = run_resp.json()
    assert run_body["status"] == "succeeded"
    assert run_body["course_scope"] == SCOPE
    assessment = run_body["assessment"]
    assert assessment is not None
    assert assessment["evidence"]["courses"] == {
        "course_scope": SCOPE,
        "assessment_scope": "hs_required_plus_selective",
    }
    assert assessment is not None
    assert assessment["rubric_id"] == str(matrix_rubric.id)
    assert assessment["difficulty_scheme"] == MATRIX_SCHEME
    assert assessment["difficulty_label"] == expected_label
    assert assessment["difficulty_total_score"] is None
    assert assessment["difficulty_final_score"] is None
    assert len(assessment["difficulty_dimensions"]) == 3
    assert all(d["score"] is None and d["max_score"] is None for d in assessment["difficulty_dimensions"])


async def test_manual_confirm_and_replace_preserve_matrix_v2_version_label_and_null_scores(
    client, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    rubrics = await _publish_all(db_session, include_v2=True)
    matrix_rubric = rubrics[MATRIX_VERSION]
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    run = await start_run(db_session, question)
    await db_session.commit()

    gateway = FakeGateway(
        _matrix_payload(
            knowledge_level="L2",
            computation_level="L2",
            thinking_level="L2",
            assessment_scope="hs_required_plus_selective",
        )
    )
    result = await execute_metadata_run(
        db_session,
        run_id=run.id,
        worker_id="matrix-worker",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "succeeded"
    await db_session.commit()

    # 1. 人工 confirm：保持 matrix v2 版本、档位与空分数
    view_before = (await client.get(f"/api/v1/questions/{question.id}/metadata")).json()
    confirm_resp = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": view_before["version"],
            "decisions": [
                {
                    "dimension": "difficulty",
                    "action": "confirm",
                    "assessment_id": str(result.assessment_id),
                    "reason": "确认三维难度",
                }
            ],
        },
    )
    assert confirm_resp.status_code == 200
    confirmed = confirm_resp.json()
    assert confirmed["dimensions"]["difficulty"]["review_status"] == "confirmed"
    assert confirmed["dimensions"]["difficulty"]["difficulty"]["scheme"] == MATRIX_SCHEME
    assert confirmed["dimensions"]["difficulty"]["difficulty"]["label"] == "中等"
    assert confirmed["dimensions"]["difficulty"]["difficulty"]["total_score"] is None
    assert confirmed["dimensions"]["difficulty"]["difficulty"]["final_score"] is None
    assert confirmed["projection"]["difficulty_rubric_id"] == str(matrix_rubric.id)
    assert confirmed["projection"]["difficulty_label"] == "中等"
    assert confirmed["projection"]["difficulty_score"] is None

    # 2. 人工 replace：保持 matrix v2 版本，更新档位，分数仍为空
    replace_resp = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": confirmed["version"],
            "decisions": [
                {
                    "dimension": "difficulty",
                    "action": "replace",
                    "assessment_id": str(result.assessment_id),
                    "reason": "人工上调思维与运算难度",
                    "difficulty_levels": {
                        "knowledge": {
                            "level": "L3",
                            "evidence_type": "source",
                            "evidence_ref": "stem",
                            "note": "跨章节综合",
                        },
                        "computation": {
                            "level": "L3",
                            "evidence_type": "source",
                            "evidence_ref": "stem",
                            "note": "复杂消元",
                        },
                        "thinking": {
                            "level": "L4",
                            "evidence_type": "source",
                            "evidence_ref": "stem",
                            "note": "自主构造",
                        },
                    },
                }
            ],
        },
    )
    assert replace_resp.status_code == 200
    replaced = replace_resp.json()
    expected_replaced_label = matrix_label("L3", "L3", "L4")
    assert expected_replaced_label == "极难"
    assert replaced["dimensions"]["difficulty"]["review_status"] == "confirmed"
    assert replaced["dimensions"]["difficulty"]["current_source"] == "manual"
    assert replaced["dimensions"]["difficulty"]["difficulty"]["scheme"] == MATRIX_SCHEME
    assert replaced["dimensions"]["difficulty"]["difficulty"]["label"] == expected_replaced_label
    assert replaced["dimensions"]["difficulty"]["difficulty"]["total_score"] is None
    assert replaced["dimensions"]["difficulty"]["difficulty"]["final_score"] is None
    assert replaced["projection"]["difficulty_rubric_id"] == str(matrix_rubric.id)
    assert replaced["projection"]["difficulty_label"] == expected_replaced_label
    assert replaced["projection"]["difficulty_score"] is None

    manual_assessment_id = uuid.UUID(
        replaced["dimensions"]["difficulty"]["current_assessment"]["id"]
    )
    manual_assessment = await db_session.get(QuestionMetadataAssessment, manual_assessment_id)
    assert manual_assessment is not None
    assert manual_assessment.rubric_version_id == matrix_rubric.id
    assert manual_assessment.difficulty_total_score is None
    assert manual_assessment.difficulty_final_score is None
    assert manual_assessment.difficulty_label == expected_replaced_label


async def test_frozen_v1_run_continues_using_v1_even_after_matrix_v2_published(
    db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    # 仅发布 v1 时创建任务并冻结 v1
    rubrics_v1 = await _publish_all(db_session, include_v2=False)
    v1_rubric = rubrics_v1[V1_RUBRIC_KEY]
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    run = await start_run(db_session, question)
    assert run.config_snapshot["rubric"]["version_key"] == V1_RUBRIC_KEY

    # 随后发布 v2，旧任务仍应按冻结的 v1 执行
    await _publish_all(db_session, include_v2=True)
    await db_session.commit()

    gateway = FakeGateway(_v1_payload())
    result = await execute_metadata_run(
        db_session,
        run_id=run.id,
        worker_id="v1-worker",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "succeeded"
    assert len(gateway.calls) == 1

    assessment = await db_session.get(QuestionMetadataAssessment, result.assessment_id)
    assert assessment is not None
    assert assessment.rubric_version_id == v1_rubric.id
    assert assessment.difficulty_result is not None
    assert assessment.difficulty_result.get("scheme") is None
    assert len(assessment.difficulty_result["dimensions"]) == 8
    assert assessment.difficulty_total_score is not None
    assert assessment.difficulty_final_score is not None


async def test_frozen_rubric_hash_drift_fails_before_model_call(db_session, monkeypatch):
    enable_metadata(monkeypatch)
    rubrics = await _publish_all(db_session, include_v2=True)
    matrix_rubric = rubrics[MATRIX_VERSION]
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    run = await start_run(db_session, question)
    assert run.config_snapshot["rubric"]["version_key"] == MATRIX_VERSION

    # 模拟发布表 content_hash 发生漂移
    matrix_rubric.content_hash = "f" * 64
    await db_session.commit()

    gateway = FakeGateway(_matrix_payload())
    result = await execute_metadata_run(
        db_session,
        run_id=run.id,
        worker_id="drift-worker",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "failed"
    assert result.error_code == "metadata_rubric_unavailable"
    assert gateway.calls == []
    reservations = (
        await db_session.scalars(
            select(MetadataCallReservation).where(MetadataCallReservation.run_id == run.id)
        )
    ).all()
    assert reservations == []


async def test_matrix_snapshot_drift_fails_before_model_call(db_session, monkeypatch):
    enable_metadata(monkeypatch)
    rubrics = await _publish_all(db_session, include_v2=True)
    matrix_rubric = rubrics[MATRIX_VERSION]
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    run = await start_run(db_session, question)

    # content_hash 保持一致，但篡改数据库中的维度等级描述使 rubric_snapshot_sync 漂移
    dim = await db_session.scalar(
        select(DifficultyDimension).where(
            DifficultyDimension.rubric_id == matrix_rubric.id,
            DifficultyDimension.key == "knowledge",
        )
    )
    assert dim is not None
    level = await db_session.scalar(
        select(DifficultyLevel).where(
            DifficultyLevel.dimension_id == dim.id,
            DifficultyLevel.value == "L0",
        )
    )
    assert level is not None
    level.description = "被篡改的等级描述"
    await db_session.commit()

    gateway = FakeGateway(_matrix_payload())
    result = await execute_metadata_run(
        db_session,
        run_id=run.id,
        worker_id="drift-worker-2",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "failed"
    assert result.error_code == "metadata_rubric_unavailable"
    assert gateway.calls == []
    reservations = (
        await db_session.scalars(
            select(MetadataCallReservation).where(MetadataCallReservation.run_id == run.id)
        )
    ).all()
    assert reservations == []


def test_validate_payload_rejects_missing_solution_or_derived_step_as_source():
    catalog_categories = {"hs.set_logic.set.membership": "knowledge"}

    # 1. source_refs=['stem'] 时，evidence_type='source' 引用不存在的 solution 应失败
    bad_source_solution = _matrix_payload(
        difficulty_evidence_type="source",
        difficulty_evidence_refs=["solution"],
    )
    with pytest.raises(MetadataRunFailure) as exc_info:
        validate_analysis_payload(
            bad_source_solution,
            catalog_categories=catalog_categories,
            dimension_keys=MATRIX_KEYS,
            source_refs=["stem"],
        )
    assert exc_info.value.error_code == "metadata_output_invalid"

    # 2. source_refs=['stem'] 时，evidence_type='source' 将推导步骤 s1 作 source 应失败
    bad_source_step = _matrix_payload(
        difficulty_evidence_type="source",
        difficulty_evidence_refs=["s1"],
    )
    with pytest.raises(MetadataRunFailure) as exc_info:
        validate_analysis_payload(
            bad_source_step,
            catalog_categories=catalog_categories,
            dimension_keys=MATRIX_KEYS,
            source_refs=["stem"],
        )
    assert exc_info.value.error_code == "metadata_output_invalid"

    # 3. source_refs=['stem'] 时，evidence_type='derived' 引用不存在的 solution 也应失败
    bad_derived_solution = _matrix_payload(
        difficulty_evidence_type="derived",
        difficulty_evidence_refs=["solution"],
    )
    with pytest.raises(MetadataRunFailure) as exc_info:
        validate_analysis_payload(
            bad_derived_solution,
            catalog_categories=catalog_categories,
            dimension_keys=MATRIX_KEYS,
            source_refs=["stem"],
        )
    assert exc_info.value.error_code == "metadata_output_invalid"

    # 4. evidence_type='derived' 引用合法推导步骤 s1 应通过
    good_derived_step = _matrix_payload(
        difficulty_evidence_type="derived",
        difficulty_evidence_refs=["s1"],
    )
    validated = validate_analysis_payload(
        good_derived_step,
        catalog_categories=catalog_categories,
        dimension_keys=MATRIX_KEYS,
        source_refs=["stem"],
    )
    assert validated.difficulty_levels["knowledge"]["evidence_type"] == "derived"
    assert validated.difficulty_levels["knowledge"]["evidence_ref"] == "s1"

    # 5. validate_review_payload 的 corrected 字段同样严格拒绝无效证据
    for invalid_corrected in (bad_source_solution, bad_source_step, bad_derived_solution):
        review_raw = {
            "scope": ["difficulty"],
            "accepted": False,
            "corrected": invalid_corrected,
            "remaining_conflicts": [],
        }
        with pytest.raises(MetadataRunFailure) as exc_info:
            validate_review_payload(
                review_raw,
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert exc_info.value.error_code == "metadata_output_invalid"


def test_shuffled_kct_dimension_order_still_looks_up_by_key():
    seed = load_matrix_seed()
    # 打乱 rubric.dimensions 顺序为 (thinking, knowledge, computation)
    by_key = {dim.key: dim for dim in seed.dimensions}
    shuffled_seed = replace(
        seed,
        dimensions=(by_key["thinking"], by_key["knowledge"], by_key["computation"]),
    )
    # 选取非对称组合：knowledge=L0, computation=L1, thinking=L4 -> 正确查表为"极难"，按位置错查会变成"较难"
    dimension_levels = {
        "thinking": {
            "level": "L4",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": "思维",
        },
        "knowledge": {
            "level": "L0",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": "知识",
        },
        "computation": {
            "level": "L1",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": "运算",
        },
    }
    summary = summarize_scores(shuffled_seed, dimension_levels)
    expected = matrix_label(knowledge="L0", computation="L1", thinking="L4")
    assert expected == "极难"
    assert summary.label == expected
    assert summary.total_score is None
    assert summary.rounded_total is None
    assert all(d.score is None and d.max_score is None for d in summary.dimensions)


async def test_pipeline_with_shuffled_kct_json_keys_looks_up_by_key(db_session, monkeypatch):
    enable_metadata(monkeypatch)
    await _publish_all(db_session, include_v2=True)
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    run = await start_run(db_session, question)
    await db_session.commit()

    gateway = FakeGateway(
        _matrix_payload(
            knowledge_level="L0",
            computation_level="L1",
            thinking_level="L4",
            order=("thinking", "knowledge", "computation"),
        )
    )
    result = await execute_metadata_run(
        db_session,
        run_id=run.id,
        worker_id="shuffled-worker",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "succeeded"
    assessment = await db_session.get(QuestionMetadataAssessment, result.assessment_id)
    assert assessment is not None
    assert assessment.difficulty_label == matrix_label("L0", "L1", "L4") == "极难"
    assert assessment.difficulty_total_score is None
    assert assessment.difficulty_final_score is None


def test_validate_assessment_scope_required_valid_and_null_needs_review():
    catalog_categories = {"hs.set_logic.set.membership": "knowledge"}

    # 1. 三维契约：首轮与复核缺失或非法 assessment_scope 均拒绝
    missing_scope = _matrix_payload(assessment_scope=_OMIT)
    invalid_scope = _matrix_payload(assessment_scope="hs_unknown")
    for bad_payload in (missing_scope, invalid_scope):
        with pytest.raises(MetadataRunFailure) as exc_info:
            validate_analysis_payload(
                bad_payload,
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert exc_info.value.error_code == "metadata_output_invalid"

        with pytest.raises(MetadataRunFailure) as review_exc:
            validate_review_payload(
                {
                    "scope": ["difficulty"],
                    "accepted": False,
                    "corrected": bad_payload,
                    "remaining_conflicts": [],
                },
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert review_exc.value.error_code == "metadata_output_invalid"

    # 2. 显式 null 允许通过，但必须标记 needs_review=True 待核
    null_scope = _matrix_payload(assessment_scope=None)
    validated_null = validate_analysis_payload(
        null_scope,
        catalog_categories=catalog_categories,
        dimension_keys=MATRIX_KEYS,
        source_refs=["stem"],
    )
    assert validated_null.payload["assessment_scope"] is None
    assert validated_null.needs_review is True

    _, corrected_null = validate_review_payload(
        {
            "scope": ["difficulty"],
            "accepted": True,
            "corrected": null_scope,
            "remaining_conflicts": [],
        },
        catalog_categories=catalog_categories,
        dimension_keys=MATRIX_KEYS,
        source_refs=["stem"],
    )
    assert corrected_null is not None
    assert corrected_null.payload["assessment_scope"] is None
    assert corrected_null.needs_review is True


async def test_null_assessment_scope_marks_needs_review_and_exposes_null_generated_scope(
    client, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    await _publish_all(db_session, include_v2=True)
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    run = await start_run(db_session, question)
    await db_session.commit()

    gateway = FakeGateway(_matrix_payload(assessment_scope=None))
    result = await execute_metadata_run(
        db_session,
        run_id=run.id,
        worker_id="null-scope-worker",
        gateway=gateway,
        call_loader=fake_call_loader(),
    )
    assert result.status == "succeeded"
    await db_session.commit()

    view_resp = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert view_resp.status_code == 200
    view = view_resp.json()
    assert view["latest_run"]["course_scope"] == SCOPE
    assert view["generated_course_scope"] is None
    assert view["dimensions"]["difficulty"]["review_status"] == "needs_review"

    run_resp = await client.get(f"/api/v1/questions/{question.id}/metadata-runs/{run.id}")
    assert run_resp.status_code == 200
    assert run_resp.json()["assessment"]["evidence"]["courses"] == {
        "course_scope": SCOPE,
        "assessment_scope": None,
    }


def test_matrix_v2_requires_explicit_knowledge_and_methods_allows_empty_arrays():
    catalog_categories = {"hs.set_logic.set.membership": "knowledge"}

    # 1. 三维契约：首轮与复核修正必须显式给出 knowledge 和 methods
    for omitted_key in ("knowledge", "methods"):
        bad_payload = _matrix_payload()
        del bad_payload[omitted_key]
        with pytest.raises(MetadataRunFailure) as exc_info:
            validate_analysis_payload(
                bad_payload,
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert exc_info.value.error_code == "metadata_output_invalid"

        with pytest.raises(MetadataRunFailure) as review_exc:
            validate_review_payload(
                {
                    "scope": ["knowledge", "difficulty"],
                    "accepted": False,
                    "corrected": bad_payload,
                    "remaining_conflicts": [],
                },
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert review_exc.value.error_code == "metadata_output_invalid"

    # 2. 显式空数组允许通过（knowledge 为空时标记 needs_review=True）
    empty_topics = _matrix_payload()
    empty_topics["knowledge"] = []
    empty_topics["methods"] = []
    validated = validate_analysis_payload(
        empty_topics,
        catalog_categories=catalog_categories,
        dimension_keys=MATRIX_KEYS,
        source_refs=["stem"],
    )
    assert validated.knowledge_entries == []
    assert validated.payload["methods"] == []
    assert validated.needs_review is True

    _, corrected = validate_review_payload(
        {
            "scope": ["knowledge"],
            "accepted": False,
            "corrected": empty_topics,
            "remaining_conflicts": [],
        },
        catalog_categories=catalog_categories,
        dimension_keys=MATRIX_KEYS,
        source_refs=["stem"],
    )
    assert corrected is not None
    assert corrected.knowledge_entries == []
    assert corrected.payload["methods"] == []
    assert corrected.needs_review is True


async def test_matrix_v2_enriches_chinese_names_and_isolates_current_methods_from_new_run(
    client, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    await _publish_all(db_session, include_v2=True)
    await _setup_model_binding(db_session)
    question = await make_question(db_session)
    await db_session.commit()

    # 0. 无任何评估时 current_assessment 为空，GET metadata 的 entries 与 methods 均为 null
    empty_view_resp = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert empty_view_resp.status_code == 200
    empty_knowledge = empty_view_resp.json()["dimensions"]["knowledge"]
    assert empty_knowledge["current_assessment"] is None
    assert empty_knowledge["entries"] is None
    assert empty_knowledge["methods"] is None

    run1 = await start_run(db_session, question, scope="hs_required_plus_selective")
    await db_session.commit()

    payload1 = _matrix_payload(assessment_scope="hs_required_plus_selective")
    payload1["methods"] = [
        {
            "stable_id": "hs.methods.substitution",
            "category": "method",
            "sub_question": "1",
            "evidence_type": "source",
            "evidence_refs": ["stem"],
        }
    ]
    result1 = await execute_metadata_run(
        db_session,
        run_id=run1.id,
        worker_id="topics-worker-1",
        gateway=FakeGateway(payload1),
        call_loader=fake_call_loader(),
    )
    assert result1.status == "succeeded"
    await db_session.commit()

    # 1. GET metadata-runs 为 knowledge_entries 与 evidence.methods 补齐该版本中文 name
    run1_resp = await client.get(f"/api/v1/questions/{question.id}/metadata-runs/{run1.id}")
    assert run1_resp.status_code == 200
    run1_assessment = run1_resp.json()["assessment"]
    assert run1_assessment["knowledge_entries"][0]["stable_id"] == "hs.set_logic.set.membership"
    assert run1_assessment["knowledge_entries"][0]["name"] == "元素与集合的关系"
    assert len(run1_assessment["evidence"]["methods"]) == 1
    assert {
        k: run1_assessment["evidence"]["methods"][0][k]
        for k in ("stable_id", "name", "sub_question", "evidence_refs")
    } == {
        "stable_id": "hs.methods.substitution",
        "name": "换元法",
        "sub_question": "1",
        "evidence_refs": ["stem"],
    }

    # 2. 首轮模型评估（suggested）已挂到 current_assessment，GET metadata 返回同条评估的中文 entries 与 methods
    view_before_resp = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert view_before_resp.status_code == 200
    view_before = view_before_resp.json()
    assert view_before["dimensions"]["knowledge"]["review_status"] == "suggested"
    assert view_before["dimensions"]["knowledge"]["current_assessment"]["id"] == str(result1.assessment_id)
    assert view_before["dimensions"]["knowledge"]["entries"][0]["name"] == "元素与集合的关系"
    assert len(view_before["dimensions"]["knowledge"]["methods"]) == 1
    assert {
        k: view_before["dimensions"]["knowledge"]["methods"][0][k]
        for k in ("stable_id", "name", "sub_question", "evidence_refs")
    } == {
        "stable_id": "hs.methods.substitution",
        "name": "换元法",
        "sub_question": "1",
        "evidence_refs": ["stem"],
    }

    # 3. 人工确认知识点后，GET metadata 返回同一 current_assessment 的中文 entries 与 methods
    confirm_resp = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": view_before["version"],
            "decisions": [
                {
                    "dimension": "knowledge",
                    "action": "confirm",
                    "assessment_id": str(result1.assessment_id),
                    "reason": "确认知识点与方法",
                }
            ],
        },
    )
    assert confirm_resp.status_code == 200
    confirmed = confirm_resp.json()
    assert confirmed["dimensions"]["knowledge"]["entries"][0]["name"] == "元素与集合的关系"
    assert len(confirmed["dimensions"]["knowledge"]["methods"]) == 1
    assert {
        k: confirmed["dimensions"]["knowledge"]["methods"][0][k]
        for k in ("stable_id", "name", "sub_question", "evidence_refs")
    } == {
        "stable_id": "hs.methods.substitution",
        "name": "换元法",
        "sub_question": "1",
        "evidence_refs": ["stem"],
    }

    # 4. 再跑一次新分析（仅产生新建议，未确认），dimensions.knowledge.methods 仍只来自 current_assessment
    run2 = await start_run(db_session, question, scope="hs_required")
    await db_session.commit()
    payload2 = _matrix_payload(assessment_scope="hs_required")
    payload2["methods"] = [
        {
            "stable_id": "hs.methods.elimination",
            "category": "method",
            "sub_question": None,
            "evidence_type": "source",
            "evidence_refs": ["stem"],
        }
    ]
    result2 = await execute_metadata_run(
        db_session,
        run_id=run2.id,
        worker_id="topics-worker-2",
        gateway=FakeGateway(payload2),
        call_loader=fake_call_loader(),
    )
    assert result2.status == "succeeded"
    await db_session.commit()

    view_after_resp = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert view_after_resp.status_code == 200
    view_after = view_after_resp.json()
    assert view_after["dimensions"]["knowledge"]["latest_suggestion"]["id"] == str(result2.assessment_id)
    assert len(view_after["dimensions"]["knowledge"]["methods"]) == 1
    assert {
        k: view_after["dimensions"]["knowledge"]["methods"][0][k]
        for k in ("stable_id", "name", "sub_question", "evidence_refs")
    } == {
        "stable_id": "hs.methods.substitution",
        "name": "换元法",
        "sub_question": "1",
        "evidence_refs": ["stem"],
    }

    run2_resp = await client.get(f"/api/v1/questions/{question.id}/metadata-runs/{run2.id}")
    assert run2_resp.status_code == 200
    run2_methods = run2_resp.json()["assessment"]["evidence"]["methods"]
    assert len(run2_methods) == 1
    assert {
        k: run2_methods[0][k]
        for k in ("stable_id", "name", "sub_question", "evidence_refs")
    } == {
        "stable_id": "hs.methods.elimination",
        "name": "消元法",
        "sub_question": None,
        "evidence_refs": ["stem"],
    }


def test_matrix_v2_rejects_wrong_method_category_missing_evidence_and_forged_solution_step():
    catalog_categories = {
        "hs.set_logic.set.membership": "knowledge",
        "hs.methods.substitution": "method",
    }

    wrong_category = _matrix_payload()
    wrong_category["methods"] = [
        {
            "stable_id": "hs.methods.substitution",
            "category": "knowledge",
            "sub_question": None,
            "evidence_type": "source",
            "evidence_refs": ["stem"],
        }
    ]

    missing_evidence = _matrix_payload()
    missing_evidence["methods"] = [
        {
            "stable_id": "hs.methods.substitution",
            "category": "method",
            "sub_question": None,
            "evidence_type": "source",
            "evidence_refs": [],
        }
    ]

    forged_solution_step = _matrix_payload(
        steps=[
            {
                "id": "s1",
                "action": "伪造来自解析的步骤",
                "depends_on": [],
                "evidence_type": "source",
                "evidence_refs": ["solution"],
            }
        ]
    )
    forged_solution_step["methods"] = [
        {
            "stable_id": "hs.methods.substitution",
            "category": "method",
            "sub_question": None,
            "evidence_type": "derived",
            "evidence_refs": ["s1"],
        }
    ]

    for bad_payload in (wrong_category, missing_evidence, forged_solution_step):
        with pytest.raises(MetadataRunFailure) as exc_info:
            validate_analysis_payload(
                bad_payload,
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert exc_info.value.error_code == "metadata_output_invalid"

        with pytest.raises(MetadataRunFailure) as review_exc:
            validate_review_payload(
                {
                    "scope": ["knowledge", "difficulty"],
                    "accepted": False,
                    "corrected": bad_payload,
                    "remaining_conflicts": [],
                },
                catalog_categories=catalog_categories,
                dimension_keys=MATRIX_KEYS,
                source_refs=["stem"],
            )
        assert review_exc.value.error_code == "metadata_output_invalid"
