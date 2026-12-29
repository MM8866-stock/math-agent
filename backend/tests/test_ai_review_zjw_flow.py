"""组卷网逐题真实材料 → AI 审核 → 自动批准 → 正式题来源，以及来源 API 只读与人工改签。

材料用项目既有的真实 PNG 渲染/落库路径（`read_zjw_part_bytes` 校验真实字节与归属），
只替换外部 HTTP（模型与取材）。审核结论与正式题来源全部走生产代码，不 mock 批准函数。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import re
from types import SimpleNamespace
import uuid
from copy import deepcopy

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    AiConcurrencyConfig,
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
)
from app.services.imports import ai_review
from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    RECOGNITION_STRATEGY,
    REVIEW_POLICY,
)
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_figure_safety import VERIFIED_FORMULA_IMAGES
from app.services.imports.ai_review_materials import image_manifest
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.questions.content_provenance import field_content_hash, serialize_ai_review
from app.services.zjw import question_llm as pipeline
from tests.conftest import TEST_DB_SYNC_URL, USER_ID
from tests.test_ai_review_retry import _set_review_parameters
from tests.test_transcription_v6_contract import response as transcription_v6, token_response

URL = "https://zujuan.xkw.com/11p123.html"
DETAIL = "https://zujuan.xkw.com/11q456.html"

pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def db(clean_business_tables, monkeypatch, tmp_path):
    """绑定测试库的同步会话；存储根指向临时目录。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def png(size: int = 40) -> bytes:
    """生成真实 PNG，供渲染和取材替身使用。"""

    import fitz

    doc = fitz.open()
    page = doc.new_page(width=size, height=size)
    data = page.get_pixmap().tobytes("png")
    doc.close()
    return data


# ------------------------------------------------------------------ 环境搭建


def _next_config_version() -> int:
    """绑定表对 (purpose, config_version) 唯一；每次登记取独立版本避免用例耦合。"""

    return uuid.uuid4().int % 900_000 + 1_000


def _seed_review_binding(db, job, *, response_schema: str | None = None) -> dict:
    """写入真实 question_review 绑定并把新策略冻结进任务。"""

    from app.services.secrets import encrypt_secret

    provider = ModelProvider(
        display_name=f"zjw-review-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=encrypt_secret("sk-test-not-sent"),
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(provider)
    db.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        model_configs=[{"id": "test/question_review", "supports_images": True,
                        "supports_chat": True, "max_output_tokens": 32768}],
        created_by=USER_ID,
    )
    db.add(revision)
    db.add(ModelProviderModel(
        provider_id=provider.id, model_id="test/question_review",
        display_name="test/question_review", context_window=128000,
        max_output_tokens=32768, supports_images=True, supports_chat=True,
    ))
    db.flush()
    binding = ModelBinding(
        purpose="question_review", provider_id=provider.id, provider_revision_id=revision.id,
        model_name="test/question_review",
        parameters={"timeout_seconds": 30, "supports_images": True, "max_output_tokens": 4096},
        config_version=_next_config_version(), status=ModelBindingStatus.active, is_enabled=True,
        created_by=USER_ID, updated_by=USER_ID,
    )
    db.add(binding)
    db.flush()
    snapshot = {
        "binding_id": str(binding.id), "config_version": binding.config_version,
        "purpose": "question_review", "requested_purpose": "question_review",
        "model_name": binding.model_name, "supports_images": True, "shared_from": None,
        "provider_id": str(provider.id), "provider_version": provider.version,
        "process_policy_version": 1,
        "model_capabilities": {"supports_images": True, "max_output_tokens": 32768},
        "request_parameters": {
            "max_input_chars": 200000, "max_output_tokens": 4096, "max_attempts": 1,
            "timeout_seconds": 30, "response_format": "json_object",
            "prompt_version": AI_REVIEW_PROMPT_VERSION, "api_path": "/chat/completions",
            "temperature": 0.0, "top_p": 1.0,
        },
    }
    inputs = dict(job.stage_inputs or {})
    inputs.update({
        "recognition_strategy": RECOGNITION_STRATEGY,
        "review_policy": REVIEW_POLICY,
        "review_mode": "automatic",
        "ai_review": {
            "schema": AI_REVIEW_SCHEMA, "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "binding": deepcopy(snapshot),
        },
    })
    if response_schema is not None:
        inputs["ai_review"]["response_schema"] = response_schema
    job.stage_inputs = inputs
    db.commit()
    return snapshot


def _seed_embedding_binding(db):
    """写入真实 active 向量绑定；run_embedding 会按用途加锁读取它。"""

    from app.clients.embedding_constants import EMBEDDING_DIMENSION, QUESTION_EMBEDDING_PURPOSE
    from app.services.secrets import encrypt_secret

    provider = ModelProvider(
        display_name=f"zjw-embed-{uuid.uuid4()}", provider_type="custom",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=encrypt_secret("sk-test-not-sent"),
        api_key_mask="***-test", is_enabled=True, version=1,
        created_by=USER_ID, updated_by=USER_ID,
    )
    db.add(provider)
    db.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id, provider_version=provider.version,
        provider_type=provider.provider_type, api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext, api_key_mask=provider.api_key_mask,
        model_configs=[{"id": "test/embed", "supports_embeddings": True,
                        "supports_chat": False, "max_output_tokens": 8192}],
        created_by=USER_ID,
    )
    db.add(revision)
    db.add(ModelProviderModel(
        provider_id=provider.id, model_id="test/embed", display_name="test/embed",
        context_window=8192, max_output_tokens=8192, supports_embeddings=True,
        supports_chat=False,
    ))
    db.flush()
    binding = ModelBinding(
        purpose=QUESTION_EMBEDDING_PURPOSE, provider_id=provider.id,
        provider_revision_id=revision.id, model_name="test/embed",
        parameters={
            "dimension": EMBEDDING_DIMENSION, "encoding_format": "float",
            "vector_text_version": "question-v1", "api_path": "/embeddings",
            "max_input_tokens": 8192, "batch_token_budget": 16384,
            "batch_size": 16, "max_concurrency": 1,
            "timeout_seconds": 30, "max_attempts": 1,
        },
        embedding_version=f"question-v1:test:{uuid.uuid4()}",
        config_version=_next_config_version(), status=ModelBindingStatus.active, is_enabled=True,
        created_by=USER_ID, updated_by=USER_ID,
    )
    db.add(binding)
    db.flush()
    return binding


def _extract_zjw(
    db,
    monkeypatch,
    *,
    edition: str = "student",
    question_count: int = 1,
    recognized_answer: str = "",
    recognized_solution: str = "",
    mixed_assets: bool = False,
):
    """走真实逐题取材/落库，返回 (job, paper, 候选行)。

    ``recognized_answer`` / ``recognized_solution`` 模拟主识别从真实图片读到的内容，
    并按解析版契约带上对应 ``source_refs``；这样候选落库形态与生产一致，
    不会残留与实际识别结果矛盾的 ``*_expected_missing``。
    """

    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(paper_title="zjw", subject="math", source_provider="zjw", source_url=URL)
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
        current_stage=ImportJobStage.extracting_questions, status=ImportJobStatus.queued,
        stage_inputs={
            "pipeline_version": PIPELINE_ZJW_QUESTION, "recognition_mode": "vision_llm",
            "review_mode": "manual", "extract_binding": {"purpose": "question_extract_vision", "requested_purpose": "question_extract_vision",
                "provider_version": 1, "process_policy_version": 1, "request_parameters": {}},
            "source_edition": edition, "source_url": URL,
        },
        stage_states={}, stage_outputs={},
    )
    db.add(job)
    db.commit()

    images_html = '<img src="https://staticzujuan.xkw.com/f.png">'
    if mixed_assets:
        images_html += ('<img src="https://staticzujuan.xkw.com/quesimg/Upload/formula/alpha.png">'
                        '<img src="https://staticzujuan.xkw.com/editor.png">')
    questions = [
        {
            "question_key": f"q{index:04d}", "question_no": str(index), "source_order": index,
            "content_html": f"<p>{index}. test stem</p>{images_html}",
            "content_hash": str(index), "detail_url": DETAIL,
        }
        for index in range(1, question_count + 1)
    ]
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    if edition == "annotated":
        # 解析版按设计需要授权 Cookie；这里注入合法 jar，仍走生产的归属与校验路径。
        from app.services.zjw.question_cookie import ZjwCookieJar

        monkeypatch.setattr(
            pipeline, "_cookie_for",
            lambda _db, _job: ZjwCookieJar({"zujuan.xkw.com": "user_token=fake"}),
        )

    class Fetcher:
        def fetch_html(self, url, header):
            return '<html><div class="zjw-question">1. 测试题</div></html>'

        def fetch_image(self, url, header):
            return png({"alpha.png": 20, "editor.png": 30}.get(url.rsplit("/", 1)[-1], 40))

        def fetch_answer(self, *_args):
            if edition == "student":
                raise AssertionError("学生版不得请求答案页；未取答案不绕权限")
            return png()

    def extractor(bundle, images):
        assert all(image.startswith(b"\x89PNG") for image in images)
        # 解析版的答案区来自合并 answer_solution 图；识别到内容就必须给出对应来源引用。
        answer_refs = ["answer"] if recognized_answer and edition == "annotated" else []
        solution_refs = ["answer"] if recognized_solution and edition == "annotated" else []
        stem = f"第 {bundle['question_no']} 题题干"
        asset_decisions = [{"figure_id": bundle["figure_assets"][0]["figure_id"], "kind": "figure"}]
        if mixed_assets:
            stem += r" $\alpha$"
            asset_decisions.append({"figure_id": bundle["figure_assets"][-1]["figure_id"],
                                    "kind": "formula", "transcription": r"\alpha"})
        return {
            "question_key": bundle["question_key"],
            "stem_markdown": stem,
            "answer": recognized_answer,
            "solution": recognized_solution,
            "figure_refs": [{
                "figure_id": bundle["figure_assets"][0]["figure_id"],
                "source_part_id": "stem", "role": "stem",
            }],
            "asset_decisions": asset_decisions,
            "source_refs": {
                "stem_markdown": ["stem"], "answer": answer_refs, "solution": solution_refs,
            },
        }

    _seed_embedding_binding(db)
    pipeline.run_zjw_question_extract(
        db, job.id, extractor=extractor, fetcher=Fetcher(),
        renderer=lambda *_a, **_k: png(), sleeper=lambda _: None,
    )
    db.refresh(job)
    assert job.status is not ImportJobStatus.failed, job.error_detail
    assert job.current_stage is ImportJobStage.embedding
    candidates = list(db.scalars(
        select(QuestionCandidate)
        .where(QuestionCandidate.import_job_id == job.id)
        .order_by(QuestionCandidate.source_order)
    ))
    return job, paper, candidates


def _zjw_v7_response(request: dict, **observations) -> dict:
    assert request["response_schema"] == TRANSCRIPTION_V7_SCHEMA
    # 旧候选快照有意省略空备注，v7 回执仍要明确报告该字段。
    candidate = {"notes_text": None, **request["candidate"]}
    fields = {
        field: "match" if candidate[field] else "absent"
        for field in ("stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures")
    }
    return {
        "schema_version": TRANSCRIPTION_V7_SCHEMA,
        "echo_token": request["echo_token"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "material": "complete",
        "fields": {**fields, **observations},
    }


# ------------------------------------------- ZJW 真实材料 → 审核 → 自动批准


def _zjw_v6_response(request):
    payload = transcription_v6(request)
    payload["content_checks"]["figure_correspondence"] = "matched"
    payload["field_checks"]["figures"] = "ok"
    payload["confirmed_formula_figure_ids"] = [item["figure_id"] for item in request["bundle"].get("extract_asset_decisions", [])
                                                if item["kind"] == "formula"]
    return token_response(payload, request)


def test_zjw_review_omits_only_verified_formula_images_and_replays_both_manifests(db, monkeypatch):
    from app.services.questions.automatic_review import _valid_ai_system_approval, system_approval_payload

    job, _paper, [candidate] = _extract_zjw(db, monkeypatch, mixed_assets=True)
    snapshot = deepcopy(_seed_review_binding(db, job))
    job.stage_inputs = {**job.stage_inputs, "review_policy_snapshot": {"version": 1}}
    db.commit()
    candidate_id, job_id = candidate.id, job.id
    calls = []

    def reviewer(request):
        calls.append(request)
        bundle, messages = request["bundle"], request["messages"][1]["content"]
        formula, = [asset for asset in bundle["figure_assets"] if asset["kind"] == "formula_asset"]
        omitted_id = f"figure:{formula['figure_id']}"
        expected_sent = {"part:stem", *(f"figure:{item['figure_id']}" for item in bundle["figure_assets"] if item != formula)}
        verified, = bundle[VERIFIED_FORMULA_IMAGES]
        assert verified["image_id"] == omitted_id and verified["sha256"] == formula["sha256"]
        assert {image["image_id"] for image in request["images"]} == expected_sent
        assert sum(item["type"] == "image_url" for item in messages) == len(expected_sent)
        assert {json.loads(item["text"].split("：", 1)[1])["image_id"] for item in messages[1::2]} == expected_sent

        descriptor = json.loads(messages[0]["text"].split("\n", 1)[1])
        assert descriptor["echo_token"] == request["echo_token"]
        assert "model" not in descriptor and "images" not in descriptor and "job_id" not in descriptor
        assert descriptor["bundle"]["extract_asset_decisions"] == bundle["extract_asset_decisions"]
        assert descriptor["bundle"]["figure_assets"] == [
            {key: asset[key] for key in ("figure_id", "source_part_id", "kind")} for asset in bundle["figure_assets"]
        ]
        prompt_body = "".join(item["text"] for item in messages if item["type"] == "text")
        assert not re.search(r"[0-9a-f]{64}", prompt_body)
        assert all(asset["artifact_id"] not in prompt_body for asset in bundle["figure_assets"])
        old_images = [*image_manifest(request), verified]
        old_bundle = {key: value for key, value in bundle.items() if key not in {VERIFIED_FORMULA_IMAGES, "figure_assets"}}
        old_bundle["figure_assets"] = [{key: value for key, value in asset.items() if key != "artifact_id"}
                                        for asset in bundle["figure_assets"]]
        old_descriptor = {key: request[key] for key in (
            "schema", "response_schema", "candidate_id", "bundle_hash", "input_content_hash", "question_key",
            "job_id", "source_context", "content_provenance", "model",
        )}
        old_descriptor.update(images=old_images, candidate=descriptor["candidate"], bundle=old_bundle)
        old_body = json.dumps(old_descriptor, ensure_ascii=False) + json.dumps(old_images, ensure_ascii=False)
        assert len(prompt_body.encode()) < len(old_body.encode()) * 0.65

        response = _zjw_v6_response(request)
        no_confirmation = {**response, "confirmed_formula_figure_ids": []}
        blocked = evaluate_response(no_confirmation, request, blockers=["content_asset_formula_unconfirmed"])
        assert blocked.status == "needs_review"
        assert any(issue["code"] == "ai_review_structural_gate" for issue in blocked.issues)
        missing_coverage = {**response, "inspected_image_ids": ["part:stem"]}
        with pytest.raises(ReviewFailure) as exc:
            evaluate_response(missing_coverage, request, blockers=[])
        assert exc.value.code == "ai_review_image_coverage"
        return response

    run_ai_review(db, job_id, reviewer=reviewer)
    db.expire_all()
    job, candidate = db.get(ImportJob, job_id), db.get(QuestionCandidate, candidate_id)
    assert job.stage_inputs["ai_review"]["binding"] == snapshot
    record = candidate.split_evidence["ai_review"]
    assert record["status"] == "passed", record["issues"]
    assert current_ai_review_passed(candidate, job)
    assert record["_validated_response"]["bundle_hash"] == record["bundle_hash"]
    assert "echo_token" not in record["_validated_response"]
    public = serialize_ai_review(record)
    assert public["status"] == "passed" and public["result"]["confirmed_formula_figure_ids"]
    assert VERIFIED_FORMULA_IMAGES not in json.dumps(public, ensure_ascii=False)
    approval = system_approval_payload(candidate, policy_version=1, job=job)
    assert _valid_ai_system_approval(candidate, job, approval)

    # 旧版把同一已核验小图随请求发送，记录里既有 manifest 又有模型原样回显。
    old_evidence = deepcopy(candidate.split_evidence)
    legacy = old_evidence["ai_review"]
    historical_images = {image["image_id"]: image for image in legacy["_image_manifest"]}
    omitted = legacy["_bundle"].pop(VERIFIED_FORMULA_IMAGES)
    historical_images.update({image["image_id"]: image for image in omitted})
    historical_ids = ["part:stem", *(f"figure:{asset['figure_id']}" for asset in legacy["_bundle"]["figure_assets"])]
    legacy["_image_manifest"] = [historical_images[image_id] for image_id in historical_ids]
    legacy["_validated_response"]["inspected_image_ids"] = historical_ids
    legacy["_attempts"][0]["raw_result"] = deepcopy(legacy["_validated_response"])
    candidate.split_evidence = old_evidence
    assert current_ai_review_passed(candidate, job)
    assert not _valid_ai_system_approval(candidate, job, approval)
    legacy_approval = system_approval_payload(candidate, policy_version=1, job=job)
    assert _valid_ai_system_approval(candidate, job, legacy_approval)
    db.commit()
    run_ai_review(db, job_id, reviewer=lambda _: pytest.fail("旧缓存仍有效，无须重复调用模型"))
    assert len(calls) == 1


@pytest.mark.parametrize("damage_before_call", [True, False])
def test_zjw_omitted_formula_bytes_are_verified_before_call_and_before_save(db, monkeypatch, damage_before_call):
    from app.models import File, ProcessingArtifact

    job, _paper, [candidate] = _extract_zjw(db, monkeypatch, mixed_assets=True)
    _seed_review_binding(db, job)
    bundle = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]
    formula, = [asset for asset in bundle["figure_assets"] if asset["kind"] == "formula_asset"]
    artifact = db.get(ProcessingArtifact, uuid.UUID(formula["artifact_id"]))
    path = settings.STORAGE_ROOT / db.get(File, artifact.file_id).storage_key
    calls = []

    def damage_asset():
        path.write_bytes(path.read_bytes() + b"tamper")

    def reviewer(request):
        calls.append(request)
        damage_asset()
        return _zjw_v6_response(request)

    if damage_before_call:
        damage_asset()
    run_ai_review(db, job.id, reviewer=reviewer)
    db.refresh(candidate)
    assert len(calls) == (0 if damage_before_call else 1)
    record = candidate.split_evidence["ai_review"]
    assert record["status"] == "failed"
    assert {issue["code"] for issue in record["issues"]} == {"ai_review_source_invalid"}
    assert not current_ai_review_passed(candidate, job)


@pytest.mark.parametrize("network", [True, False])
def test_review_dispatches_heavy_candidates_first_only_with_concurrent_network(db, monkeypatch, network):
    job, _paper, candidates = _extract_zjw(db, monkeypatch, question_count=3)
    _seed_review_binding(db, job)
    candidates[2].stem_text += "末题的较长题干" * 80
    db.commit()
    seen = []
    claim_candidate = ai_review._claim_candidate

    def record_claim(session, run, candidate_id):
        seen.append(candidate_id)
        return claim_candidate(session, run, candidate_id)

    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "2")
    monkeypatch.setattr(ai_review, "_claim_candidate", record_claim)
    monkeypatch.setattr(ai_review, "_network_review", lambda _run, _model, request, _id: _zjw_v6_response(request))
    run_ai_review(db, job.id, reviewer=None if network else _zjw_v6_response)
    db.refresh(job)
    assert seen == [candidates[index].id for index in ((2, 0, 1) if network else (0, 1, 2))]
    assert job.stage_states["ai_review"]["passed_count"] == len(candidates)
    assert all(current_ai_review_passed(candidate, job) for candidate in candidates)


@pytest.mark.parametrize("format_error", [True, False])
def test_concurrent_review_retry_feedback_and_backoff_follow_failure_kind(db, monkeypatch, format_error):
    job, _paper, candidates = _extract_zjw(db, monkeypatch, question_count=2)
    _seed_review_binding(db, job)
    _set_review_parameters(db, job, max_attempts=2, retry_delay_seconds=10)
    start = datetime(2026, 12, 7, tzinfo=UTC)
    elapsed = 0.0
    sleeps = []
    requests = {str(candidate.id): [] for candidate in candidates}

    def advance_clock(seconds):
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    def network(_run, _model, request, _id):
        calls = requests[request["candidate_id"]]
        calls.append((elapsed, request["messages"]))
        if len(calls) == 1:
            if format_error:
                return r'{"private_model_value":"\cdot"}'
            raise OSError("transport failure")
        return _zjw_v6_response(request)

    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "2")
    monkeypatch.setattr(ai_review, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance_clock))
    monkeypatch.setattr(ai_review, "_now", lambda: start + timedelta(seconds=elapsed))
    monkeypatch.setattr(ai_review, "_network_review", network)
    run_ai_review(db, job.id)
    assert sleeps == ([] if format_error else [10.0])
    for candidate in candidates:
        db.refresh(candidate)
        assert current_ai_review_passed(candidate, job)
        [(started, first), (retried, second)] = requests[str(candidate.id)]
        assert retried - started == (0 if format_error else 10)
        if format_error:
            assert second[:-1] == first and second[-1]["role"] == "user"
            assert r"\\frac" in second[-1]["content"] and "private_model_value" not in second[-1]["content"]
        else:
            assert first == second


def test_zjw_student_review_publishes_without_generating_answer_or_solution(db, monkeypatch):
    """学生版未选择答案材料，审核和自动发布都保留空字段。"""

    job, paper, candidates = _extract_zjw(db, monkeypatch, edition="student")
    snapshot = _seed_review_binding(db, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    # 学生版按用户所选版本送审：材料明确 answer/solution 都是 not_selected。
    bundle = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]
    assert bundle["answer_state"] == "not_selected"
    assert bundle["solution_state"] == "not_selected"
    assert [part["role"] for part in bundle["parts"]] == ["question"]

    seen: list[dict] = []

    def reviewer(request):
        seen.append(request)
        assert request["source_context"]["pipeline_version"] == PIPELINE_ZJW_QUESTION
        assert request["source_context"]["source_edition"] == "student"
        # 来源图片包含全部 part 与配图素材；审核必须覆盖它们，而不是只覆盖 part。
        part_ids = {f"part:{part['part_id']}" for part in request["bundle"]["parts"]}
        figure_ids = {f"figure:{figure['figure_id']}" for figure in request["bundle"]["figure_assets"]}
        assert {image["image_id"] for image in request["images"]} == part_ids | figure_ids
        assert part_ids <= {image["image_id"] for image in request["images"]}
        return _zjw_v7_response(request)

    run_ai_review(db, job.id, reviewer=reviewer)
    assert len(seen) == 1
    db.expire_all()
    candidate = db.get(QuestionCandidate, candidates[0].id)
    assert candidate.answer_text is None and candidate.solution_text is None
    assert candidate.split_evidence["content_provenance"] == {}
    record = candidate.split_evidence["ai_review"]
    assert record["model"]["model_name"] == snapshot["model_name"]
    assert record["response_schema"] == TRANSCRIPTION_V7_SCHEMA
    assert record["result"]["applied_corrections"] == []
    assert current_ai_review_passed(candidate, db.get(ImportJob, job.id)) is True

    # 真实路由自动批准并发布，不为未选字段伪造来源。
    _embed_and_route(db, job.id)
    db.expire_all()
    candidate = db.get(QuestionCandidate, candidates[0].id)
    assert candidate.status is CandidateStatus.approved
    question = db.scalar(select(Question).where(Question.created_by_job_id == job.id))
    assert question is not None
    assert question.answer_text is None and question.solution_text is None
    assert question.content_provenance == {}
    assert db.scalar(
        select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
    ) is not None


@pytest.mark.parametrize("original_solution", [None, "推导过程"])
def test_zjw_annotated_only_restores_solution_with_source_evidence(db, monkeypatch, original_solution):
    """合并图中确无解析则保留空值，确有漏录则只按原文证据修正。"""

    job, _paper, candidates = _extract_zjw(
        db, monkeypatch, edition="annotated", recognized_answer="原答案 7"
    )
    _seed_review_binding(db, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    bundle = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]
    assert bundle["answer_state"] == "selected" and bundle["solution_state"] == "selected"
    assert [part["role"] for part in bundle["parts"]] == ["question", "answer_solution"]

    # 生产形态：主识别真实读到答案并带 source_refs，只有解析仍缺。
    candidate = db.get(QuestionCandidate, candidates[0].id)
    assert candidate.answer_text == "原答案 7"
    problems = candidate.split_evidence.get("problems") or []
    assert "answer_expected_missing" not in problems, "已识别答案不得残留该缺失码"
    assert "solution_expected_missing" in problems

    def reviewer(request):
        if original_solution is None:
            return _zjw_v7_response(request)
        return _zjw_v7_response(request, solution_text={
            "value": original_solution,
            "evidence": {"image_ids": ["part:answer"], "observation": "原图答案下方写有推导过程"},
        })

    run_ai_review(db, job.id, reviewer=reviewer)
    db.expire_all()
    candidate = db.get(QuestionCandidate, candidates[0].id)
    assert candidate.answer_text == "原答案 7", "已有答案不得被 AI 覆盖"
    assert candidate.solution_text == original_solution
    expected = {"answer": {"source": "original", "content_hash": field_content_hash("原答案 7")}}
    result = candidate.split_evidence["ai_review"]["result"]
    if original_solution is None:
        assert result["source_content"]["solution"] == "absent"
        assert result["applied_corrections"] == []
    else:
        expected["solution"] = {"source": "original", "content_hash": field_content_hash(original_solution)}
        assert result["source_content"]["solution"] == "present"
        [correction] = result["applied_corrections"]
        assert correction["field"] == "solution_text" and correction["source"] == "original"
        assert correction["before"] is None and correction["after"] == original_solution
        assert correction["evidence"]["image_ids"] == ["part:answer"]
    assert candidate.split_evidence["content_provenance"] == expected
    problems = candidate.split_evidence.get("problems") or []
    assert "solution_expected_missing" not in problems, "原图核实后解除缺失门禁"
    assert candidate.hard_gate_failed is False, "缺失码是唯一问题时硬门禁应复位"
    assert current_ai_review_passed(candidate, db.get(ImportJob, job.id)) is True

    # 继续走真实向量化与路由，确认自动批准与正式题来源。
    _embed_and_route(db, job.id)
    db.expire_all()
    candidate = db.get(QuestionCandidate, candidates[0].id)
    assert candidate.status is CandidateStatus.approved, "无疑问题的解析版应自动批准"
    question = db.scalar(select(Question).where(Question.created_by_job_id == job.id))
    assert question is not None
    assert question.answer_text == "原答案 7", "正式题保留原答案"
    assert question.solution_text == original_solution
    assert question.content_provenance == expected


@pytest.mark.parametrize("generated_field", ["generated_answer", "generated_solution"])
def test_zjw_annotated_recognized_answer_is_never_overwritten(db, monkeypatch, generated_field):
    """v7 不接受生成字段，不能以生成结果覆盖已有答案或补空解析。"""

    job, _paper, [candidate] = _extract_zjw(
        db, monkeypatch, edition="annotated", recognized_answer="原答案 7"
    )
    _seed_review_binding(db, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    assert candidate.answer_text == "原答案 7"

    def reviewer(request):
        return {**_zjw_v7_response(request), generated_field: "43"}

    run_ai_review(db, job.id, reviewer=reviewer)
    db.refresh(candidate)
    assert candidate.answer_text == "原答案 7" and candidate.solution_text is None
    assert candidate.split_evidence["content_provenance"] == {
        "answer": {"source": "original", "content_hash": field_content_hash("原答案 7")},
    }
    record = candidate.split_evidence["ai_review"]
    assert record["status"] == "failed"
    assert {i["code"] for i in record["issues"]} == {"ai_review_invalid_response"}
    assert candidate.status is CandidateStatus.review_required
    assert not current_ai_review_passed(candidate, job)


def test_zjw_model_reports_present_but_candidate_empty_is_missed_recognition(db, monkeypatch):
    """主识别漏录答案，原图有字迹但无法准确转写时须保留疑点交人工。"""

    job, _paper, [candidate] = _extract_zjw(db, monkeypatch, edition="annotated")
    _seed_review_binding(db, job, response_schema=TRANSCRIPTION_V7_SCHEMA)

    def reviewer(request):
        return _zjw_v7_response(request, answer_text={
            "problem": "source_unreadable",
            "evidence": {"image_ids": ["part:answer"], "observation": "答案栏有数字，末位模糊无法辨认"},
        })

    run_ai_review(db, job.id, reviewer=reviewer)
    db.refresh(candidate)
    assert candidate.answer_text is None and candidate.solution_text is None
    assert candidate.split_evidence["content_provenance"] == {}
    assert "answer_expected_missing" in candidate.split_evidence["problems"]
    record = candidate.split_evidence["ai_review"]
    assert record["status"] == "needs_review", record["issues"]
    assert "source_unreadable" in {i["code"] for i in record["issues"]}
    # 一审存留按字段的原始观察；本任务未配置二审，不能发布未核实的修复结果。
    pending = record["_validated_response"]["fields"]["answer_text"]
    assert pending["problem"] == "source_unreadable" and pending["evidence"]["image_ids"] == ["part:answer"]
    verification = record["post_repair_verification"]
    assert verification["reasons"] == ["primary_review_uncertain"] and verification["verified"] is False
    assert verification["skip_reason"] == "secondary_review_unconfigured"
    assert "result" not in record and "result" not in serialize_ai_review(record)
    assert candidate.status is CandidateStatus.review_required
    assert not current_ai_review_passed(candidate, job)


def test_zjw_corrupted_part_bytes_fail_closed(db, monkeypatch):
    """来源片段字节被破坏时审核失败关闭，不按「字段缺失」放行。"""

    job, _paper, candidates = _extract_zjw(db, monkeypatch, edition="student")
    _seed_review_binding(db, job)
    # 篡改真实落库的片段文件：摘要不再匹配。
    from app.models import File, ProcessingArtifact

    bundle = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]
    artifact = db.get(ProcessingArtifact, uuid.UUID(bundle["parts"][0]["image_artifact_id"]))
    file_rec = db.get(File, artifact.file_id)
    path = settings.STORAGE_ROOT / file_rec.storage_key
    path.write_bytes(path.read_bytes() + b"tamper")

    calls = []
    run_ai_review(db, job.id, reviewer=lambda request: calls.append(request))
    db.expire_all()
    assert calls == [], "来源字节损坏时不得调用模型"
    candidate = db.get(QuestionCandidate, candidates[0].id)
    assert candidate.split_evidence["ai_review"]["status"] == "failed"
    assert candidate.answer_text in (None, "")


# --------------------------------------------------------- 来源 API 只读


def _annotated_candidate(db, monkeypatch, *, historical: bool):
    job, _paper, [candidate] = _extract_zjw(
        db, monkeypatch, edition="annotated", recognized_answer="42", recognized_solution="推导"
    )
    snapshot = _seed_review_binding(db, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    if historical:
        # 直接写入已持久化的旧来源，避免用新审核流程模拟已经停用的生成操作。
        metadata = {
            "source": "ai_generated", "model_name": "historical/model", "provider_id": snapshot["provider_id"],
            "generated_at": "2026-10-10T00:00:00+00:00", "review_schema": AI_REVIEW_SCHEMA,
        }
        candidate.split_evidence = {
            **candidate.split_evidence,
            "content_provenance": {
                "answer": {**metadata, "content_hash": field_content_hash("42")},
                "solution": {**metadata, "content_hash": field_content_hash("推导")},
            },
            "ai_review": {
                "schema": AI_REVIEW_SCHEMA, "status": "passed",
                "model": {"model_name": metadata["model_name"], "api_key": "private"},
                "_validated_response": {"generated_answer": "42"}, "_image_manifest": [{"image_id": "part:stem"}],
            },
        }
        db.commit()
        db.refresh(candidate)
    return job, candidate


@pytest.fixture(params=["original", "ai_generated"])
def reviewed_candidate(db, monkeypatch, request):
    historical = request.param == "ai_generated"
    job, candidate = _annotated_candidate(db, monkeypatch, historical=historical)
    previous = deepcopy(candidate.split_evidence.get("content_provenance"))
    run_ai_review(db, job.id, reviewer=_zjw_v7_response)
    db.refresh(candidate)
    assert candidate.split_evidence["ai_review"]["response_schema"] == TRANSCRIPTION_V7_SCHEMA
    assert current_ai_review_passed(candidate, job)
    provenance = candidate.split_evidence["content_provenance"]
    assert provenance["answer"]["source"] == provenance["solution"]["source"] == request.param
    assert provenance["answer"]["content_hash"] == field_content_hash("42")
    assert provenance["solution"]["content_hash"] == field_content_hash("推导")
    if historical:
        assert provenance == previous
    return job, candidate, deepcopy(provenance)


def test_candidate_and_question_provenance_are_read_only_projections(db, monkeypatch):
    """历史 v1 来源仍可读取，且不泄露内部字段。"""

    from app.api.reviews import _candidate
    from app.services.questions.content_provenance import candidate_content_provenance

    _job, candidate = _annotated_candidate(db, monkeypatch, historical=True)
    # 候选投影：只有 source/content_hash 与 AI 元数据，没有凭证或原始请求。
    payload = _candidate(candidate, detail=True)
    provenance = payload["content_provenance"]
    assert set(provenance) == {"answer", "solution"}
    assert provenance == candidate.split_evidence["content_provenance"]
    assert provenance["answer"]["model_name"] == "historical/model"
    assert provenance["answer"]["review_schema"] == AI_REVIEW_SCHEMA
    assert provenance["answer"]["source"] == "ai_generated"
    assert set(provenance["answer"]) == {
        "source", "content_hash", "model_name", "provider_id", "generated_at", "review_schema",
    }
    dumped = str(payload)
    assert "api_key" not in dumped and "api_url" not in dumped and "messages" not in dumped
    # AI 审核公开投影不含私有原文与图片字节。
    assert payload["ai_review"]["status"] == "passed"
    assert set(payload["ai_review"]) <= {
        "schema", "status", "bundle_hash", "input_content_hash", "content_hash",
        "reviewed_at", "candidate_version", "result_version", "issues", "model", "checks",
        "display",
    }
    assert "_validated_response" not in dumped and "_image_manifest" not in dumped

    # 伪造来源：客户端写入未知 source 或过期 hash 时投影为空，不推测补齐。
    forged = deepcopy(candidate.split_evidence)
    forged["content_provenance"] = {"answer": {"source": "client_claimed", "content_hash": field_content_hash("42")}}
    candidate.split_evidence = forged
    db.flush()
    assert candidate_content_provenance(candidate) == {}

    stale = deepcopy(candidate.split_evidence)
    stale["content_provenance"] = {
        "answer": {"source": "ai_generated", "content_hash": "0" * 64, "model_name": "m"}
    }
    candidate.split_evidence = stale
    db.flush()
    assert candidate_content_provenance(candidate) == {}


def test_question_provenance_survives_publication_and_api(db, reviewed_candidate):
    """正式题来源经 API 序列化后仍可读，且旧题 NULL 来源返回空对象。"""

    from app.services.questions.queries import serialize_question

    job, candidate, expected = reviewed_candidate
    _embed_and_route(db, job.id)
    db.expire_all()
    assert candidate.status is CandidateStatus.approved
    question = db.scalar(select(Question).where(Question.created_by_job_id == job.id))
    assert question is not None
    assert question.answer_text == "42" and question.solution_text == "推导"
    assert question.content_provenance == expected
    assert serialize_question(question)["content_provenance"] == expected

    # 旧题无来源：返回空对象，不推断成 AI 生成。
    legacy = Question(
        question_type=question.question_type, stem_text="旧题",
        answer_text="旧答案", content_fingerprint="f" * 64,
    )
    db.add(legacy)
    db.flush()
    assert legacy.content_provenance is None
    assert serialize_question(legacy)["content_provenance"] == {}


# ------------------------------------------------- 人工改签与失效


def test_human_edit_replaces_only_edited_field_provenance(db, reviewed_candidate):
    """人工只改答案时，解析仍保持原有来源。"""

    job, candidate, previous = reviewed_candidate
    _edit_candidate(candidate.id, {"answer_text": "人工改成 43"})
    db.rollback()
    db.refresh(candidate)
    assert candidate.answer_text == "人工改成 43"
    assert candidate.split_evidence["content_provenance"] == {
        "answer": {"source": "human", "content_hash": field_content_hash("人工改成 43")},
        "solution": previous["solution"],
    }
    assert not current_ai_review_passed(candidate, job)
    assert candidate.split_evidence["ai_review"]["status"] == "stale"


def test_human_clearing_field_removes_provenance(db, reviewed_candidate):
    """人工清空字段时移除对应来源，不留过期 AI 标记。"""

    job, candidate, previous = reviewed_candidate
    _edit_candidate(candidate.id, {"answer_text": ""})
    db.rollback()
    db.refresh(candidate)
    assert candidate.answer_text == ""
    assert candidate.split_evidence["content_provenance"] == {"solution": previous["solution"]}
    assert not current_ai_review_passed(candidate, job)
    assert candidate.split_evidence["ai_review"]["status"] == "stale"


# ------------------------------------------------------------------ 辅助


def _edit_candidate(candidate_id, values: dict) -> None:
    """经生产 update_candidate 入口做人工编辑。

    `update_candidate` 只接受 AsyncSession，所以用独立异步会话完成编辑并提交；
    调用方随后用同步会话重新读取（先结束旧事务快照）。
    """

    import asyncio

    from app.services.questions.review import update_candidate
    from tests.conftest import TestSessionLocal

    async def run():
        async with TestSessionLocal() as session:
            candidate = await session.get(QuestionCandidate, candidate_id)
            await update_candidate(
                session, candidate=candidate, values=values,
                identity=Identity(user_id=USER_ID, role=UserRole.admin),
            )
            await session.commit()

    asyncio.run(run())


class _FakeEmbeddingClient:
    """离线向量替身：签名与生产 EmbeddingClient 一致，只替代向量 HTTP。"""

    def __init__(self, config):
        self.config = config

    async def embed(self, inputs, **_kwargs):
        from app.clients.embedding_constants import EMBEDDING_DIMENSION

        vectors = []
        for index, _text in enumerate(inputs):
            vector = [0.0] * EMBEDDING_DIMENSION
            vector[index % EMBEDDING_DIMENSION] = 1.0
            vectors.append(vector)
        return vectors


def _embed_and_route(db, job_id) -> None:
    """真实向量化 + 真实阶段推进 + 生产路由；只替换向量 HTTP 与相似检索。"""

    from app.services.imports.stages.embed import run_embedding
    from app.services.imports.stages.route import run_route
    from app.tasks.import_pipeline.dispatcher import run_import_job

    # 路由需要任务自己冻结的审核策略；这里补上与生产冻结同形的快照。
    job = db.get(ImportJob, job_id)
    job.stage_inputs = {
        **(job.stage_inputs or {}),
        "review_policy_snapshot": {
            "version": 1, "auto_approve_enabled": True, "auto_approve_min_confidence": 0.1,
            "provisional_min_confidence": 0.1, "random_sample_rate": 0,
            "similar_candidate_threshold": 0.9, "auto_duplicate_threshold": 0.98,
        },
    }
    db.commit()

    run_embedding(db, job_id, client_factory=_FakeEmbeddingClient)
    db.expire_all()
    assert db.get(ImportJob, job_id).current_stage is ImportJobStage.deduplicating

    import app.services.imports.stages.route as route

    original_assert = route.assert_embedding_namespace_readable
    route.assert_embedding_namespace_readable = lambda *_a, **_k: None
    try:
        assert run_import_job(db, job_id) is True  # deduplicating → routing
        db.expire_all()
        assert db.get(ImportJob, job_id).current_stage is ImportJobStage.routing
        run_route(db, job_id)
    finally:
        route.assert_embedding_namespace_readable = original_assert


@pytest.mark.parametrize(
    ("environment", "stored", "expected_order"),
    [("1", 2, (2, 0, 1)), ("3", 1, (0, 1, 2))],
)
def test_review_concurrency_reads_persisted_setting_over_environment(
    db, monkeypatch, environment, stored, expected_order,
):
    """审核阶段启动时按库内并发设置决定并发/重题优先，部署环境只在未配置时生效。"""

    job, _paper, candidates = _extract_zjw(db, monkeypatch, question_count=3)
    _seed_review_binding(db, job)
    candidates[2].stem_text += "末题的较长题干" * 80
    db.commit()
    db.add(AiConcurrencyConfig(id=1, review_concurrency=stored))
    db.commit()
    seen = []
    claim_candidate = ai_review._claim_candidate

    def record_claim(session, run, candidate_id):
        seen.append(candidate_id)
        return claim_candidate(session, run, candidate_id)

    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", environment)
    monkeypatch.setattr(ai_review, "_claim_candidate", record_claim)
    monkeypatch.setattr(ai_review, "_network_review", lambda _run, _model, request, _id, **_kw: _zjw_v6_response(request))
    run_ai_review(db, job.id, reviewer=None)
    db.refresh(job)
    assert seen == [candidates[index].id for index in expected_order]
    assert job.stage_states["ai_review"]["passed_count"] == len(candidates)


def test_zjw_review_hot_swapped_model_with_applied_correction_replays_and_auto_approves(db, monkeypatch):
    """队列中热切换审核模型且发生字段修正时，record.model 与 applied_corrections 保持一致并能自动批准。"""
    from app.models import ModelBinding, ModelBindingStatus, ModelProviderModel, ModelProviderRevision
    from app.services.questions.source_review import content_hash_of

    job, _paper, [candidate] = _extract_zjw(db, monkeypatch, edition="student", question_count=1)
    old_snapshot = _seed_review_binding(db, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    # 模拟主识别多抽出一条原图没有的公式，审核删去多余项、保留真实项（非空索引不得整份清空）。
    candidate.formulas = {"items": ["x+1=2", "y=9"]}
    candidate.split_evidence = {**candidate.split_evidence, "content_hash": content_hash_of(candidate)}
    db.commit()

    # 队列等待期间热切换 question_review 激活绑定到新模型（不改 job.stage_inputs 冻结快照）。
    old_binding = db.get(ModelBinding, uuid.UUID(old_snapshot["binding_id"]))
    revision = db.get(ModelProviderRevision, old_binding.provider_revision_id)
    revision.model_configs = [
        *(revision.model_configs or []),
        {"id": "cn:deepseek-v4.1-flash", "supports_images": True, "supports_chat": True, "max_output_tokens": 32768},
    ]
    db.add(ModelProviderModel(
        provider_id=old_binding.provider_id,
        model_id="cn:deepseek-v4.1-flash",
        display_name="cn:deepseek-v4.1-flash",
        context_window=128000,
        max_output_tokens=32768,
        supports_images=True,
        supports_chat=True,
    ))
    old_binding.status = ModelBindingStatus.retired
    hot_binding = ModelBinding(
        purpose="question_review",
        provider_id=old_binding.provider_id,
        provider_revision_id=old_binding.provider_revision_id,
        model_name="cn:deepseek-v4.1-flash",
        parameters=dict(old_binding.parameters or {}),
        status=ModelBindingStatus.active,
        is_enabled=True,
        config_version=_next_config_version(),
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(hot_binding)
    db.commit()

    def fake_network(_run, _model, request, _logical_id, **_kw):
        return _zjw_v7_response(
            request,
            formulas={
                "value": ["x+1=2"],
                "issue_type": "formula_structure",
                "action": "replace",
                "evidence": {
                    "image_ids": [request["images"][0]["image_id"]],
                    "observation": "原图没有 y=9",
                },
            },
        )

    monkeypatch.setattr(ai_review, "_network_review", fake_network)
    run_ai_review(db, job.id, reviewer=None)
    db.expire_all()
    candidate = db.get(QuestionCandidate, candidate.id)
    job = db.get(ImportJob, job.id)
    record = candidate.split_evidence["ai_review"]
    assert record["status"] == "passed", record.get("issues")
    assert candidate.formulas == ["x+1=2"]
    assert record["model"]["binding_id"] == str(hot_binding.id)
    assert record["model"]["config_version"] == hot_binding.config_version
    assert record["model"]["model_name"] == "cn:deepseek-v4.1-flash"
    [applied] = record["result"]["applied_corrections"]
    assert applied["field"] == "formulas"
    assert applied["model"] == record["model"]
    assert current_ai_review_passed(candidate, job) is True
    assert ai_review.ai_review_problem(candidate, job) is None

    _embed_and_route(db, job.id)
    db.expire_all()
    candidate = db.get(QuestionCandidate, candidate.id)
    assert candidate.status is CandidateStatus.approved


def _retire_active_bindings(db, *purposes: str) -> None:
    """退出现有激活绑定，避免同测连续入库二次种绑定触发唯一约束。"""
    from app.models import ModelBinding, ModelBindingStatus

    for binding in db.scalars(
        select(ModelBinding).where(
            ModelBinding.purpose.in_(purposes),
            ModelBinding.status == ModelBindingStatus.active,
        )
    ):
        binding.status = ModelBindingStatus.retired
    db.commit()


def test_zjw_finalized_cross_paper_reuses_exact_question_and_preserves_original_source(db, monkeypatch):
    """组卷网另一卷定稿时，同题复用原正式题并保留本卷原题归档，不同题独立建题不合并。"""
    from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
    from app.models import AuditEvent

    job1, paper1, _candidates1 = _extract_zjw(db, monkeypatch, edition="student", question_count=1)
    _seed_review_binding(db, job1, response_schema=TRANSCRIPTION_V7_SCHEMA)
    run_ai_review(db, job1.id, reviewer=_zjw_v7_response)
    _embed_and_route(db, job1.id)
    db.expire_all()

    paper1 = db.get(Paper, paper1.id)
    assert paper1.current_result_job_id == job1.id
    q1 = db.scalar(select(Question).where(Question.created_by_job_id == job1.id))
    assert q1 is not None and q1.merged_into_id is None
    pq1 = db.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper1.id, PaperQuestion.source_order == 1))
    assert pq1 is not None and pq1.question_id == q1.id

    _retire_active_bindings(db, "question_review", QUESTION_EMBEDDING_PURPOSE)

    job2, paper2, _candidates2 = _extract_zjw(db, monkeypatch, edition="student", question_count=2)
    _seed_review_binding(db, job2, response_schema=TRANSCRIPTION_V7_SCHEMA)
    run_ai_review(db, job2.id, reviewer=_zjw_v7_response)
    _embed_and_route(db, job2.id)
    db.expire_all()

    paper2 = db.get(Paper, paper2.id)
    assert paper2.current_result_job_id == job2.id
    job2 = db.get(ImportJob, job2.id)
    assert job2.stage_outputs["routing"]["created_count"] == 1
    assert job2.stage_outputs["routing"]["duplicate_count"] == 1
    assert job2.stage_states["routing"]["created_count"] == 1
    assert job2.stage_states["routing"]["duplicate_count"] == 1

    # 第 1 题题干相同：复用 q1，同时保留本卷归档原题与建题审计。
    pq2_1 = db.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper2.id, PaperQuestion.source_order == 1))
    assert pq2_1 is not None
    assert pq2_1.question_id == q1.id

    archived = db.scalar(
        select(Question)
        .where(Question.created_by_job_id == job2.id, Question.merged_into_id == q1.id)
        .execution_options(include_merged_questions=True)
    )
    assert archived is not None and archived.id != q1.id
    assert archived.stem_text == "第 1 题题干"
    publish_audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_type == "question_candidate",
            AuditEvent.action == "question.published",
            AuditEvent.candidate_id == pq2_1.candidate_id,
            AuditEvent.paper_id == paper2.id,
            AuditEvent.import_job_id == job2.id,
        )
    )
    assert publish_audit is not None and publish_audit.question_id == archived.id
    assert publish_audit.evidence["merged_into_id"] == str(q1.id)
    assert publish_audit.evidence["match"] in {"fingerprint", "normalized"}

    # 第 2 题题干不同：不合并，独立建正式题。
    q2_new = db.scalar(
        select(Question).where(Question.created_by_job_id == job2.id, Question.merged_into_id.is_(None))
    )
    assert q2_new is not None and q2_new.id != q1.id
    assert q2_new.stem_text == "第 2 题题干"
    pq2_2 = db.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper2.id, PaperQuestion.source_order == 2))
    assert pq2_2 is not None and pq2_2.question_id == q2_new.id
    publish_audit2 = db.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_type == "question_candidate",
            AuditEvent.action == "question.published",
            AuditEvent.candidate_id == pq2_2.candidate_id,
            AuditEvent.paper_id == paper2.id,
            AuditEvent.import_job_id == job2.id,
        )
    )
    assert publish_audit2 is not None and publish_audit2.question_id == q2_new.id
    assert "merged_into_id" not in (publish_audit2.evidence or {})


def test_zjw_finalized_reentry_reuses_exact_question_and_preserves_original_source(db, monkeypatch):
    """同一组卷网试卷重入定稿时复用原正式题，且保留新卷次原卷来源。"""
    from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
    from app.models import AuditEvent, QuestionSolutionSource
    from app.services.questions.source_review import finalize_reviewed_import
    from app.services.zjw.question_cookie import ZjwCookieJar

    job1, paper1, _candidates1 = _extract_zjw(db, monkeypatch, edition="student", question_count=1)
    _seed_review_binding(db, job1, response_schema=TRANSCRIPTION_V7_SCHEMA)
    run_ai_review(db, job1.id, reviewer=_zjw_v7_response)
    _embed_and_route(db, job1.id)
    db.expire_all()

    q1 = db.scalar(select(Question).where(Question.created_by_job_id == job1.id))
    assert q1 is not None and q1.merged_into_id is None

    _retire_active_bindings(db, "question_review", QUESTION_EMBEDDING_PURPOSE)
    _seed_embedding_binding(db)
    batch2 = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    db.add(batch2)
    db.flush()
    job2 = ImportJob(
        batch_id=batch2.id,
        paper_id=paper1.id,
        job_type=ImportJobType.reparse,
        current_stage=ImportJobStage.extracting_questions,
        status=ImportJobStatus.queued,
        stage_inputs={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "recognition_mode": "vision_llm",
            "review_mode": "manual",
            "extract_binding": {
                "purpose": "question_extract_vision",
                "requested_purpose": "question_extract_vision",
                "provider_version": 1,
                "process_policy_version": 1,
                "request_parameters": {},
            },
            "source_edition": "annotated",
            "source_url": URL,
        },
        stage_states={},
        stage_outputs={},
    )
    db.add(job2)
    db.commit()

    monkeypatch.setattr(
        pipeline,
        "_questions",
        lambda *_: [{
            "question_key": "q0001",
            "question_no": "1",
            "source_order": 1,
            "content_html": '<p>1. test stem</p><img src="https://staticzujuan.xkw.com/f.png">',
            "content_hash": "1",
            "detail_url": DETAIL,
        }],
    )
    monkeypatch.setattr(
        pipeline,
        "_cookie_for",
        lambda _db, _job: ZjwCookieJar({"zujuan.xkw.com": "user_token=fake"}),
    )

    class Fetcher:
        def fetch_html(self, url, header):
            return '<html><div class="zjw-question">1. 测试题</div></html>'

        def fetch_image(self, url, header):
            return png(40)

        def fetch_answer(self, *_args):
            return png()

    def extractor(bundle, images):
        assert all(image.startswith(b"\x89PNG") for image in images)
        return {
            "question_key": bundle["question_key"],
            "stem_markdown": "第 1 题题干",
            "answer": "42",
            "solution": "详解",
            "figure_refs": [{
                "figure_id": bundle["figure_assets"][0]["figure_id"],
                "source_part_id": "stem",
                "role": "stem",
            }],
            "asset_decisions": [{"figure_id": bundle["figure_assets"][0]["figure_id"], "kind": "figure"}],
            "source_refs": {"stem_markdown": ["stem"], "answer": ["answer"], "solution": ["answer"]},
        }

    pipeline.run_zjw_question_extract(
        db, job2.id, extractor=extractor, fetcher=Fetcher(),
        renderer=lambda *_a, **_k: png(), sleeper=lambda _: None,
    )
    _seed_review_binding(db, job2, response_schema=TRANSCRIPTION_V7_SCHEMA)
    run_ai_review(db, job2.id, reviewer=_zjw_v7_response)
    _embed_and_route(db, job2.id)
    db.expire_all()

    paper1 = db.get(Paper, paper1.id)
    assert paper1.current_result_job_id == job2.id
    job2 = db.get(ImportJob, job2.id)
    assert job2.stage_outputs["routing"]["created_count"] == 0
    assert job2.stage_outputs["routing"]["duplicate_count"] == 1
    assert job2.stage_states["routing"]["created_count"] == 0
    assert job2.stage_states["routing"]["duplicate_count"] == 1
    pq = db.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper1.id, PaperQuestion.source_order == 1))
    assert pq is not None
    assert pq.linked_by_job_id == job2.id
    assert pq.question_id == q1.id

    archived = db.scalar(
        select(Question)
        .where(Question.created_by_job_id == job2.id, Question.merged_into_id == q1.id)
        .execution_options(include_merged_questions=True)
    )
    assert archived is not None and archived.id != q1.id
    assert archived.answer_text == "42" and archived.solution_text == "详解"
    publish_audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_type == "question_candidate",
            AuditEvent.action == "question.published",
            AuditEvent.candidate_id == pq.candidate_id,
            AuditEvent.paper_id == paper1.id,
            AuditEvent.import_job_id == job2.id,
        )
    )
    assert publish_audit is not None and publish_audit.question_id == archived.id
    assert publish_audit.evidence["merged_into_id"] == str(q1.id)

    # 同一重导 job 再次调用 finalize_reviewed_import：计数不变、归档无新增、解源指向主记录。
    assert finalize_reviewed_import(db, job2.id)["status"] == "finalized"
    db.commit()
    db.expire_all()
    job2 = db.get(ImportJob, job2.id)
    assert job2.stage_outputs["routing"]["created_count"] == 0
    assert job2.stage_outputs["routing"]["duplicate_count"] == 1
    assert job2.stage_states["routing"]["created_count"] == 0
    assert job2.stage_states["routing"]["duplicate_count"] == 1
    archived_rows = db.scalars(
        select(Question)
        .where(Question.created_by_job_id == job2.id)
        .execution_options(include_merged_questions=True)
    ).all()
    assert [row.id for row in archived_rows] == [archived.id]
    solution_source = db.scalar(
        select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == pq.candidate_id)
    )
    assert solution_source is not None and solution_source.question_id == q1.id
