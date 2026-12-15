"""mineru-region-v1 的纯视觉识别、材料索引和候选发布计划。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid
from types import SimpleNamespace

import pytest

from app.models import CandidateStatus, ImportJob, ImportJobStage, ImportJobStatus, QuestionCandidate
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_REGION
from app.services.imports.stages.extract import (
    _split_evidence,
    _figure_values,
    _state_result,
    build_visual_request,
    confirmed_bundle_index,
    run_extracting_questions,
    run_visual_attempts,
    safe_extract_error,
    validate_visual_result,
)
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.services.questions.source_review import plan_candidate_release


HASH = "ab" * 32
OTHER = "cd" * 32


def _bundle(**overrides):
    bundle = {
        "schema_version": "question-source-bundle-v1",
        "question_key": "q1",
        "question_no": "1",
        "bundle_hash": HASH,
        "region_revision": 4,
        "answer_state": "selected",
        "solution_state": "selected",
        "parts": [{"part_id": "p1", "role": "stem", "page_no": 2}],
        "figure_assets": [],
        "crop_pdf_sha256": OTHER,
        "crop_pdf_artifact_id": "pdf-1",
        "image_artifact_ids": ["img-1"],
    }
    bundle.update(overrides)
    return bundle


def _raw(**overrides):
    raw = {
        "question_key": "q1",
        "question_no": "1",
        "stem_markdown": "已知 $x=1$。",
        "options": [],
        "answer": "1",
        "solution": "代入",
        "formulas": ["x=1"],
        "figure_refs": [],
        "source_refs": {
            "stem_markdown": ["p1"],
            "options": [],
            "answer": ["p1"],
            "solution": ["p1"],
            "formulas": ["p1"],
        },
        "problems": [],
    }
    raw.update(overrides)
    return raw


def test_figure_roles_answer_images_and_proof_survive_cache_and_candidate():
    """确认图、答案图与证明图的角色标注在缓存与候选投影中保持一致，未标注角色不被臆测。"""
    from app.services.questions.figure_roles import figures_with_source_roles

    assets = [
        {"figure_id": key, "source_part_id": part, "artifact_id": str(uuid.uuid4()),
         "sha256": HASH, "path": f"/api/v1/imports/job/figures/{key}"}
        for key, part in [("stem", "p1"), ("answer", "p2"), ("unknown", "p3")]
    ]
    bundle = _bundle(
        parts=[{"part_id": "p1", "role": "question"}, {"part_id": "p2", "role": "answer"},
               {"part_id": "p3", "role": "figure"}], figure_assets=assets,
    )
    raw = _raw(answer="证明：作辅助线 AB，得到结论 C。", solution="由条件推导 D。",
               figure_refs=[{"figure_id": item["figure_id"], "source_part_id": item["source_part_id"], "role": "stem"} for item in assets],
               source_refs={"stem_markdown": ["p1"], "options": [], "answer": ["p2"], "solution": [], "formulas": []})
    result = validate_visual_result(bundle, raw, source_order=1)
    assert [ref["role"] for ref in result["figure_refs"]] == ["stem", "solution", "stem"]
    assert result["answer"] == "见解析"
    assert "作辅助线 AB，得到结论 C" in result["solution"]
    assert "由条件推导 D" in result["solution"]
    cached = _state_result(result)
    assert [ref["role"] for ref in cached["figure_refs"]] == ["stem", "solution", "stem"]
    assert [figure["role"] for figure in _figure_values(cached, uuid.uuid4())] == ["stem", "solution", "stem"]

    evidence = {"pipeline_version": PIPELINE_MINERU_REGION, "figure_refs": result["figure_refs"],
                "part_refs": result["part_refs"], "source_refs": result["source_refs"]}
    old = [{"artifact_id": assets[1]["artifact_id"], "path": assets[1]["path"]}]
    assert figures_with_source_roles(old, evidence)[0]["role"] == "solution"
    assert figures_with_source_roles([{**old[0], "role": None}], evidence)[0]["role"] is None


def test_unclassified_figure_and_empty_explanation_do_not_create_false_answer():
    """确认未分类配图与空解析不会生成虚假答案，也不给配图编造角色。"""
    bundle = _bundle(parts=[{"part_id": "p1", "role": "figure"}], figure_assets=[
        {"figure_id": "f", "source_part_id": "p1", "artifact_id": str(uuid.uuid4()),
         "sha256": HASH, "path": "/api/v1/imports/job/figures/f"}
    ])
    raw = _raw(answer="见解析", solution="", figure_refs=[{"figure_id": "f", "source_part_id": "p1"}],
               source_refs={"stem_markdown": [], "options": [], "answer": [], "solution": [], "formulas": []})
    result = validate_visual_result(bundle, raw, source_order=1)
    assert result["answer"] == ""
    assert result["figure_refs"][0]["role"] is None
    assert "role" not in _figure_values(result, uuid.uuid4())[0]

def test_answer_image_with_no_text_explanation_has_visible_target_and_original_evidence():
    """确认答案图无文字解析时给出可见目标与原始证据，并把配图归为解析。"""
    bundle = _bundle(parts=[{"part_id": "p1", "role": "answer"}], figure_assets=[
        {"figure_id": "f", "source_part_id": "p1", "artifact_id": str(uuid.uuid4()),
         "sha256": HASH, "path": "/api/v1/imports/job/figures/f"}
    ])
    raw = _raw(answer="如图所示，结论 x=2", solution="", figure_refs=[{"figure_id": "f", "source_part_id": "p1"}],
               source_refs={"stem_markdown": [], "options": [], "answer": ["p1"], "solution": [], "formulas": []})
    result = validate_visual_result(bundle, raw, source_order=1)
    assert result["answer"] == "见解析"
    assert result["solution"] == "如图所示，结论 x=2"
    assert result["figure_refs"][0]["role"] == "solution"

def test_proof_from_selected_answer_part_survives_absent_solution_and_rejects_unbacked_text():
    """确认已选答案部分的证明在解析缺失时仍保留，缺少来源引用的文本被丢弃。"""
    bundle = _bundle(parts=[{"part_id": "p1", "role": "question"}, {"part_id": "p2", "role": "answer"}],
                     answer_state="selected", solution_state="source_absent")
    raw = _raw(stem_markdown="证明结论", answer="见解析", solution="证明：作辅助线 AC，得到 AB=AC。",
               source_refs={"stem_markdown": ["p1"], "options": [], "answer": ["p2"],
                            "solution": ["p2"], "formulas": []})
    result = validate_visual_result(bundle, raw, source_order=1)
    assert result["answer"] == "见解析"
    assert "AB=AC" in result["solution"]
    unrelated = _raw(**{**raw, "source_refs": {**raw["source_refs"], "solution": ["p1"]}})
    result = validate_visual_result(bundle, unrelated, source_order=1)
    assert result["solution"] == "" and result["answer"] == ""
    no_reference = _raw(**{**raw, "source_refs": {**raw["source_refs"], "solution": []}})
    result = validate_visual_result(bundle, no_reference, source_order=1)
    assert result["solution"] == "" and result["answer"] == ""

def test_new_pipeline_never_calls_text_extract_or_wipes_candidates(monkeypatch):
    """确认新流水线只走视觉识别，不调用文本抽取也不清空既有候选。"""
    called = []
    job = SimpleNamespace(stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION})

    class Database:
        def get(self, _model, _ident, *, populate_existing=False):
            return job

    monkeypatch.setattr(
        "app.services.imports.stages.extract._claim",
        lambda *_args, **_kwargs: {"job_id": job, "token": "lease"},
    )
    monkeypatch.setattr(
        "app.services.imports.stages.extract._run_mineru_region_extract",
        lambda *_args, **_kwargs: called.append("visual"),
    )
    monkeypatch.setattr(
        "app.services.imports.stages.extract._mineru_extract",
        lambda *_args, **_kwargs: called.append("mineru-text"),
    )
    monkeypatch.setattr(
        "app.services.imports.stages.extract._publish_candidates",
        lambda *_args, **_kwargs: called.append("wipe"),
    )

    run_extracting_questions(Database(), uuid.uuid4())

    assert called == ["visual"]


def test_visual_request_contains_only_confirmed_part_identity_and_images():
    """确认视觉请求只带已确认的部件标识与内联图片，不含 URL 或本地路径。"""
    png = b"\x89PNG\r\n\x1a\nconfirmed-part"
    request = build_visual_request(_bundle(), [png])
    text = request[0]["content"][0]["text"]

    assert "part_id: p1 role: stem" in text
    assert "FULL_PAPER" not in text
    assert "http://" not in text
    assert "/uploads/" not in text
    assert request[0]["content"][1]["type"] == "image_url"
    assert request[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert len(request[0]["content"]) == 2


def test_empty_stem_is_not_a_successful_question():
    """确认题干为空时按 QUESTION_EXTRACT_EMPTY_STEM 判失败。"""
    with pytest.raises(ImportStageError) as caught:
        validate_visual_result(_bundle(), _raw(stem_markdown="  "), source_order=1)
    assert caught.value.code == "QUESTION_EXTRACT_EMPTY_STEM"


def test_absent_answer_and_solution_are_not_invented():
    """确认来源缺失的答案与解析不会被模型补写内容填充。"""
    bundle = _bundle(answer_state="source_absent", solution_state="not_selected")
    result = validate_visual_result(
        bundle,
        _raw(answer="模型补写的答案", solution="模型补写的解析"),
        source_order=1,
    )
    assert result["answer"] == ""
    assert result["solution"] == ""


def test_missing_figure_asset_blocks_full_approval():
    """确认配图资源缺失时记入问题清单并阻断完整批准。"""
    bundle = _bundle(
        figure_assets=[
            {
                "figure_id": "fig1",
                "source_part_id": "p1",
                "artifact_id": None,
                "sha256": None,
                "path": "https://example.invalid/secret",
            }
        ],
        problems=[{"code": "figure_asset_missing", "source_part_id": "p1"}],
    )
    result = validate_visual_result(
        bundle,
        _raw(figure_refs=[{"figure_id": "fig1", "source_part_id": "p1"}]),
        source_order=1,
    )
    assert "figure_asset_missing" in result["problems"]
    assert result["figure_refs"][0]["artifact_id"] is None
    assert result["figure_refs"][0]["path"] is None


def test_valid_figure_keeps_controlled_asset():
    """确认合法配图保留受控资源路径且不产生问题。"""
    bundle = _bundle(
        figure_assets=[
            {
                "figure_id": "fig1",
                "source_part_id": "p1",
                "artifact_id": "8f0b6e3a-1111-4111-8111-111111111111",
                "sha256": HASH,
                "path": "/api/v1/imports/job/figures/fig1",
            }
        ]
    )
    result = validate_visual_result(
        bundle,
        _raw(figure_refs=[{"figure_id": "fig1", "source_part_id": "p1"}]),
        source_order=1,
    )
    assert result["problems"] == []
    assert result["figure_refs"][0]["path"] == "/api/v1/imports/job/figures/fig1"


def test_attempt_budget_counts_real_calls_and_does_not_expand():
    """确认尝试预算按真实调用计数，预算耗尽后不再调用并报 QUESTION_EXTRACT_BUDGET。"""
    calls = {"count": 0}

    def invoke():
        calls["count"] += 1
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "temporary", retryable=True)

    with pytest.raises(ImportStageError) as caught:
        run_visual_attempts(saved={"attempt_count": 1}, budget=3, gate=lambda: None, invoke=invoke)
    assert calls["count"] == 2
    assert caught.value.calls == 2
    assert caught.value.attempt_count == 3

    calls["count"] = 0
    with pytest.raises(ImportStageError) as exhausted:
        run_visual_attempts(saved={"attempt_count": 3}, budget=3, gate=lambda: None, invoke=invoke)
    assert calls["count"] == 0
    assert exhausted.value.code == "QUESTION_EXTRACT_BUDGET"


def test_reused_fingerprint_does_not_call_the_model(monkeypatch):
    """确认指纹未变化时复用缓存结果、不调用模型。"""
    calls = []
    published = {}
    job = SimpleNamespace(
        stage_inputs={},
        stage_outputs={
            "regions": {
                "revision": 4,
                "confirmed_revision": 4,
                "questions": [{"question_key": "q1", "source_order": 1}],
                "bundles": {"active": True, "questions": {"q1": {"bundle_hash": HASH}}},
            }
        },
        stage_states={
            "extracting_questions": {
                "model_calls": 0,
                "questions": {
                    "q1": {
                        "status": "succeeded",
                        "input_fingerprint": "fp-1",
                        "bundle_hash": HASH,
                        "result": {"stem_markdown": "cached", "figure_refs": []},
                    }
                },
            }
        },
    )
    monkeypatch.setattr("app.services.imports.stages.extract._gate_mineru", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "app.services.imports.stages.extract._load_confirmed_bundle",
        lambda *_a, **_k: _bundle(),
    )
    monkeypatch.setattr("app.services.imports.stages.extract._input_fingerprint", lambda *_a, **_k: "fp-1")
    monkeypatch.setattr(
        "app.services.imports.stages.extract._invoke_visual",
        lambda *_a, **_k: calls.append("model"),
    )
    monkeypatch.setattr("app.services.imports.stages.extract._record_mineru_progress", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "app.services.imports.stages.extract._publish_mineru_candidates",
        lambda *_a, **_k: published.update(results=_a[2], model_calls=_a[5], reused=_a[6]),
    )
    monkeypatch.setattr(
        "app.services.imports.stages.extract._mineru_extract",
        lambda *_a, **_k: pytest.fail("text extract"),
    )

    from app.services.imports.stages.extract import _run_mineru_region_extract

    _run_mineru_region_extract(None, {"job_id": uuid.uuid4(), "token": "lease"}, job, None)

    assert calls == []
    assert published["reused"] == 1
    assert published["model_calls"] == 0
    assert published["results"][0]["stem_markdown"] == "cached"
    assert published["results"][0]["input_fingerprint"] == "fp-1"


def test_changed_fingerprint_counts_one_new_call(monkeypatch):
    """确认指纹变化时新增一次模型调用，且进度里不保存路径或 URL。"""
    calls = []
    published = {}
    job = SimpleNamespace(
        id=uuid.uuid4(),
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs={},
        stage_outputs={
            "regions": {
                "revision": 5,
                "confirmed_revision": 5,
                "questions": [{"question_key": "q1", "source_order": 1}],
                "bundles": {"active": True, "questions": {"q1": {"bundle_hash": HASH}}},
            }
        },
        stage_states={"extracting_questions": {"status": "running", "attempt_token": "lease", "model_calls": 4, "questions": {}}},
    )
    monkeypatch.setattr("app.services.imports.stages.extract._gate_mineru", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "app.services.imports.stages.extract._load_confirmed_bundle",
        lambda *_a, **_k: _bundle(),
    )
    monkeypatch.setattr("app.services.imports.stages.extract._input_fingerprint", lambda *_a, **_k: "fp-new")
    monkeypatch.setattr("app.services.imports.stages.extract._extract_budget", lambda _job: 3)
    monkeypatch.setattr(
        "app.services.imports.stages.extract._invoke_visual",
        lambda *_a, **_k: calls.append("model") or {"stem_markdown": "new", "figure_refs": []},
    )
    recorded = {}
    monkeypatch.setattr(
        "app.services.imports.stages.extract._record_mineru_progress",
        lambda *_a, **_k: recorded.update(progress=_a[2]),
    )
    monkeypatch.setattr(
        "app.services.imports.stages.extract._publish_mineru_candidates",
        lambda *_a, **_k: published.update(model_calls=_a[5], reused=_a[6]),
    )

    from app.services.imports.stages.extract import _run_mineru_region_extract

    _run_mineru_region_extract(_ExtractDatabase(job), {"job_id": job.id, "token": "lease"}, job, None)

    assert calls == ["model"]
    assert published == {"model_calls": 5, "reused": 0}
    saved = recorded["progress"]["q1"]["result"]
    assert "path" not in saved
    assert "://" not in str(saved)


def test_confirmed_index_reads_hash_map_and_region_order_without_paths():
    """确认已确认索引按哈希映射与区域顺序读取，不暴露路径。"""
    regions = {
        "questions": [
            {"question_key": "q2", "source_order": 2},
            {"question_key": "q1", "source_order": 1},
        ],
        "bundles": {
            "active": True,
            "questions": {
                "q2": {"bundle_hash": OTHER, "artifact_id": "should-not-matter"},
                "q1": {"bundle_hash": HASH},
            },
        },
    }
    assert confirmed_bundle_index(regions) == [("q1", HASH, 1), ("q2", OTHER, 2)]
    with pytest.raises(ImportStageError):
        confirmed_bundle_index({"bundles": {"active": True, "questions": {"q1": {"bundle_hash": HASH}}}})
    manifest = {
        "questions": [
            {"question_key": "q10", "source_order": 2},
            {"question_key": "kept-key", "source_order": 1},
        ]
    }
    reordered = {
        "bundles": {
            "active": True,
            "questions": {
                "q10": {"bundle_hash": HASH},
                "kept-key": {"bundle_hash": OTHER},
            },
        }
    }
    assert confirmed_bundle_index(reordered, manifest) == [
        ("kept-key", OTHER, 1),
        ("q10", HASH, 2),
    ]
    with pytest.raises(ImportStageError):
        confirmed_bundle_index(
            {
                "bundles": {
                    "active": True,
                    "questions": {
                        "q2": {"bundle_hash": OTHER},
                        "q1": {"bundle_hash": HASH},
                    },
                }
            }
        )



def test_release_keeps_unchanged_questions_and_tombstones_changes():
    """确认发布候选时未变化的题保留，变化的题被墓碑替换并调整顺序。"""
    kept = SimpleNamespace(
        source_order=1,
        status=CandidateStatus.review_required,
        split_evidence={"question_key": "q1", "input_fingerprint": "same"},
    )
    changed = SimpleNamespace(
        source_order=2,
        status=CandidateStatus.approved,
        split_evidence={"question_key": "q2", "input_fingerprint": "old"},
    )
    actions = plan_candidate_release(
        [kept, changed],
        [
            {"question_key": "q1", "input_fingerprint": "same"},
            {"question_key": "q2", "input_fingerprint": "new"},
        ],
    )
    assert [item["op"] for item in actions] == ["keep", "supersede", "insert"]
    assert actions[0]["candidate"] is kept
    assert actions[1]["source_order"] >= 1_000_000_000
    assert actions[1]["source_order"] != changed.source_order


def test_comparison_paths_use_the_real_candidate_and_stage_cache_drops_urls():
    """确认对比路径使用真实候选标识，阶段缓存去掉 URL 只留受控引用。"""
    candidate_id = uuid.uuid4()
    result = validate_visual_result(_bundle(), _raw(), source_order=1)
    result["input_fingerprint"] = "fp"
    evidence = _split_evidence(
        SimpleNamespace(id=uuid.uuid4(), stage_inputs={}),
        result,
        [],
        candidate_id=candidate_id,
    )
    assert evidence["comparison"]["crop_pdf_path"] == (
        f"/api/v1/question-candidates/{candidate_id}/source-materials/pdf"
    )
    assert "{candidate_id}" not in str(evidence["comparison"])
    cached = _state_result({**result, "figure_refs": [{"artifact_id": "a", "path": "https://token.example/a"}]})
    assert cached["figure_refs"] == [{"artifact_id": "a"}]


def test_extract_errors_do_not_keep_urls_or_tokens():
    """确认抽取错误信息中的 URL 与密钥被脱敏。"""
    error = ImportStageError(
        "QUESTION_EXTRACT_FAILED",
        "failed https://example.test/path?token=secret bearer sk-live api_key=abc",
        retryable=True,
    )
    message = safe_extract_error(error)
    assert "https://" not in message
    assert "sk-live" not in message
    assert "abc" not in message
    assert "[url]" in message
    assert "[redacted]" in message


def test_extract_errors_preserve_business_error_message_and_redact():
    """确认业务错误（如模型配置已替换）不被吞成泛化文案，同时保持脱敏。"""
    from app.utils.errors import BusinessError, ErrorCode

    error = BusinessError(
        ErrorCode.MODEL_NOT_CONFIGURED,
        "任务冻结的模型配置已被替换或停用 https://example.test/x?token=secret",
    )
    message = safe_extract_error(error)
    assert "任务冻结的模型配置已被替换或停用" in message
    assert "secret" not in message
    assert "[url]" in message


@pytest.mark.asyncio
async def test_gateway_chat_is_one_call_per_counted_attempt(monkeypatch):
    """确认网关调用每次计数尝试只发一次请求且不重试。"""
    calls = []

    class Gateway:
        async def chat(self, **kwargs):
            calls.append(kwargs)
            return {"choices": [{"message": {"content": "{\"ok\":true}"}}]}

    monkeypatch.setattr("app.services.imports.stages.extract.get_model_http_gateway", lambda: Gateway())
    monkeypatch.setattr(
        "app.services.imports.stages.extract.load_frozen_model",
        lambda *_args, **_kwargs: SimpleNamespace(
            api_url="https://model.example/v1",
            api_key="secret",
            model_name="vision",
            max_output_tokens=32,
            api_path="/chat/completions",
            timeout_seconds=1,
            api_style="chat_completions",
            custom_headers={},
        ),
    )
    from app.services.imports.stages.extract import _vision_region_extract

    parsed = await _vision_region_extract(None, SimpleNamespace(stage_inputs={}), [])
    assert parsed == {"ok": True}
    assert len(calls) == 1
    assert calls[0].get("max_attempts", 1) == 1

def test_manifest_artifact_order_overrides_region_questions(monkeypatch):
    """确认清单产物的顺序覆盖区域题序。"""
    from app.services.imports.stages.extract import _bundle_index

    regions = {
        "manifest_artifact_id": "manifest-1",
        "questions": [
            {"question_key": "q10", "source_order": 1},
            {"question_key": "q2", "source_order": 2},
        ],
        "bundles": {
            "active": True,
            "questions": {
                "q10": {"bundle_hash": HASH},
                "q2": {"bundle_hash": OTHER},
            },
        },
    }
    monkeypatch.setattr(
        "app.services.imports.stages.extract._manifest",
        lambda *_args, **_kwargs: {
            "questions": [
                {"question_key": "q2", "source_order": 1},
                {"question_key": "q10", "source_order": 2},
            ]
        },
    )
    assert _bundle_index(None, regions) == [("q2", OTHER, 1), ("q10", HASH, 2)]


def test_late_failure_does_not_cover_cancel_visible_only_after_refresh():
    """确认迟到的失败不会覆盖仅在刷新后才可见的取消状态。"""
    from app.models import ImportJobStage, ImportJobStatus
    from app.services.imports.stages.extract import _fail_mineru, _mineru_attempt_current

    cached = SimpleNamespace(
        cancel_requested=False,
        current_stage=ImportJobStage.extracting_questions,
        status=ImportJobStatus.running,
        stage_states={"extracting_questions": {"attempt_token": "lease"}},
        stage_outputs={},
        error_code=None,
        error_detail=None,
        finished_at=None,
    )
    live = SimpleNamespace(
        cancel_requested=True,
        current_stage=ImportJobStage.extracting_questions,
        status=ImportJobStatus.cancelled,
        stage_states={"extracting_questions": {"attempt_token": "lease"}},
        stage_outputs={},
        error_code=None,
        error_detail=None,
        finished_at=None,
    )

    class Database:
        def __init__(self):
            self.populate = None
            self.committed = False

        def rollback(self):
            return None

        def commit(self):
            self.committed = True

        def get(self, _model, _ident, with_for_update=False, populate_existing=False):
            del with_for_update
            self.populate = populate_existing
            return live if populate_existing else cached

    db = Database()
    _fail_mineru(
        db,
        {"job_id": uuid.uuid4(), "token": "lease"},
        {},
        0,
        code="QUESTION_EXTRACT_FAILED",
        message="late",
        failed_key="q1",
        retryable=True,
    )
    assert db.populate is True
    assert db.committed is False
    assert live.status is ImportJobStatus.cancelled
    assert cached.status is ImportJobStatus.running
    reopened = SimpleNamespace(
        cancel_requested=False,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.extracting_questions,
        stage_states={"extracting_questions": {"attempt_token": "lease"}},
        stage_outputs={"regions": {"revision": 5, "confirmed_revision": 4}},
        stage_inputs={},
    )
    assert (
        _mineru_attempt_current(
            None,
            reopened,
            {"token": "lease"},
            revision=4,
            bundle_hashes={"q1": HASH},
        )
        is False
    )


class _ExtractDatabase:
    """纯测试替身：记录提交可见状态、行锁释放和逐行唯一约束，不创建 Session。"""

    def __init__(self, job, candidates=()):
        self.job = job
        self.stored = deepcopy(vars(job))
        self.locked = False
        self.candidates = list(candidates)
        self.orders = {row.id: row.source_order for row in candidates}

    def get(self, model, ident, *, with_for_update=False, populate_existing=False):
        """按需加载任务，在 populate_existing 时刷新快照并记录加锁状态。"""
        assert model is ImportJob and ident == self.job.id
        if populate_existing:
            self.job.__dict__.update(deepcopy(self.stored))
        self.locked = self.locked or with_for_update
        return self.job

    def commit(self):
        """提交并保存当前任务快照，释放锁。"""
        self.flush()
        self.stored = deepcopy(vars(self.job))
        self.locked = False

    def rollback(self):
        """回滚任务字段到上次提交的快照并释放锁。"""
        self.job.__dict__.update(deepcopy(self.stored))
        self.locked = False

    def scalars(self, _statement):
        """返回预置的候选行集合。"""
        return SimpleNamespace(all=lambda: list(self.candidates))

    def add(self, row):
        """为候选行补 id 并加入内存候选集合。"""
        if isinstance(row, QuestionCandidate):
            row.id = row.id or uuid.uuid4()
            self.candidates.append(row)

    def flush(self):
        """校验候选 source_order 唯一且为正，并登记已占用的顺序。"""
        for row in self.candidates:
            assert row.source_order > 0
            assert all(
                other_id == row.id or order != row.source_order
                for other_id, order in self.orders.items()
            ), "uq_question_candidates_job_source_order"
            self.orders[row.id] = row.source_order


def _extract_case(monkeypatch, *, version=PIPELINE_MINERU_REGION):
    from app.services.imports.stages import extract

    job = SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        stage_inputs={"pipeline_version": version, "layout_config": {"budgets": {"extract_attempts": 3}}},
        stage_outputs={"regions": {
            "revision": 4,
            "confirmed_revision": 4,
            "questions": [{"question_key": "q1", "source_order": 1}],
            "bundles": {"active": True, "questions": {"q1": {"bundle_hash": HASH}}},
        }},
        stage_states={},
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        cancel_requested=False,
        progress=Decimal("0.5"),
        error_code=None,
        error_detail=None,
        finished_at=None,
    )
    monkeypatch.setattr(extract, "_load_confirmed_bundle", lambda _db, _job, key, digest: _bundle(question_key=key, bundle_hash=digest))
    monkeypatch.setattr(extract, "_input_fingerprint", lambda bundle, inputs: f"{bundle['question_key']}:{inputs.get('extract_binding')}")
    return _ExtractDatabase(job), job


def _expire_extract_lease(db):
    state = dict(db.job.stage_states.get("extracting_questions") or {})
    state["attempt_expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    db.job.stage_states = {**db.job.stage_states, "extracting_questions": state}
    db.commit()


@pytest.mark.parametrize("version", [PIPELINE_MINERU_REGION, PIPELINE_REGION])
def test_live_extract_lease_refuses_duplicate_claim(monkeypatch, version):
    """确认活跃抽取租约只能领取一次，重复领取不覆盖 token 也不加锁。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch, version=version)
    first = extract._claim(db, job.id)
    before = deepcopy(db.stored)
    # 模拟当前 Session 的旧快照；认领必须从已提交状态刷新。
    job.stage_states = {}
    assert extract._claim(db, job.id) is None
    assert db.stored == before
    assert job.stage_states["extracting_questions"]["attempt_token"] == first["token"]
    assert not db.locked


@pytest.mark.parametrize("version", [PIPELINE_MINERU_REGION, PIPELINE_REGION])
@pytest.mark.parametrize("status", ["failed", "expired"])
def test_extract_reclaim_preserves_question_progress(monkeypatch, version, status):
    """确认失败或过期后可重新领取租约，并保留逐题进度与调用计数。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch, version=version)
    first = extract._claim(db, job.id)
    state = dict(job.stage_states["extracting_questions"])
    state["questions"] = {"q1": {"status": "succeeded", "attempt_count": 2, "result": {"stem_markdown": "cached"}}}
    state["model_calls"] = 2
    if status == "failed":
        state["status"] = "failed"
    job.stage_states = {"extracting_questions": state}
    db.commit()
    if status == "expired":
        _expire_extract_lease(db)
    second = extract._claim(db, job.id)
    assert second["token"] != first["token"]
    assert job.stage_states["extracting_questions"]["questions"] == state["questions"]
    assert job.stage_states["extracting_questions"]["model_calls"] == 2


def test_legacy_text_extract_still_allows_retry_after_three_failures(monkeypatch):
    """确认旧流水线在三次失败后仍可重试并发布最后一次结果。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch, version=PIPELINE_REGION)
    calls = []
    published = []
    monkeypatch.setattr(extract, "_manifest", lambda *_a: {"questions": [{"question_key": "q1", "valid": True}]})

    def invoke(*_args):
        calls.append("text")
        if len(calls) <= 3:
            raise ImportStageError("QUESTION_EXTRACT_FAILED", "temporary", retryable=True)
        return {"stem_markdown": "fourth attempt"}

    monkeypatch.setattr(extract, "_extract_one", invoke)
    monkeypatch.setattr(extract, "_publish_candidates", lambda *_a: published.extend(_a[2]))
    for _ in range(4):
        run_extracting_questions(db, job.id)
    assert calls == ["text"] * 4
    assert published == [{"stem_markdown": "fourth attempt"}]


def test_visual_budget_is_committed_and_lease_renewed_before_each_call(monkeypatch):
    """确认每次视觉调用前先提交预算与续租，重复执行不超额。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch)
    calls = []

    def invoke(*_args):
        state = db.stored["stage_states"]["extracting_questions"]
        calls.append((
            (state.get("questions", {}).get("q1") or {}).get("attempt_count", 0),
            state.get("model_calls", 0),
            db.locked,
            datetime.fromisoformat(state["attempt_expires_at"]),
        ))
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "temporary", retryable=True)

    monkeypatch.setattr(extract, "_invoke_visual", invoke)
    before = datetime.now(timezone.utc)
    run_extracting_questions(db, job.id)
    assert [(used, total, locked) for used, total, locked, _deadline in calls] == [(1, 1, False), (2, 2, False), (3, 3, False)]
    assert all(deadline >= before + timedelta(seconds=extract.ATTEMPT_LEASE_SECONDS) for *_rest, deadline in calls)
    state = db.stored["stage_states"]["extracting_questions"]
    assert state["questions"]["q1"]["attempt_count"] == 3
    assert state["model_calls"] == 3
    run_extracting_questions(db, job.id)
    assert len(calls) == 3


def test_expired_visual_workers_cannot_reset_the_persisted_budget(monkeypatch):
    """确认过期 worker 不能重置已持久化的预算计数。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch)
    calls = []

    def invoke(*_args):
        calls.append("model")
        _expire_extract_lease(db)
        extract._claim(db, job.id)
        return validate_visual_result(_bundle(), _raw(), source_order=1)

    monkeypatch.setattr(extract, "_invoke_visual", invoke)
    for _ in range(4):
        _expire_extract_lease(db)
        try:
            run_extracting_questions(db, job.id)
        except ImportStageSuperseded:
            pass
    assert len(calls) == 3
    state = db.stored["stage_states"]["extracting_questions"]
    assert state["questions"]["q1"]["attempt_count"] == 3
    assert state["model_calls"] == 3
    assert "result" not in state["questions"]["q1"]


@pytest.mark.parametrize("change", ["cancel", "stage", "token", "missing_token", "state", "hash", "fingerprint"])
@pytest.mark.parametrize("provider_error", [None, False, True], ids=["success", "fatal-error", "retryable-error"])
def test_visual_response_rechecks_current_attempt(monkeypatch, change, provider_error):
    """确认视觉响应返回后重新校验当前尝试，状态变化时既不写结果也不记错误。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch)
    calls = []

    def invoke(*_args):
        calls.append("model")
        if change == "cancel":
            job.cancel_requested = True
            job.status = ImportJobStatus.cancelled
        elif change == "stage":
            job.current_stage = ImportJobStage.embedding
        elif change == "token":
            job.stage_states["extracting_questions"]["attempt_token"] = "replacement"
        elif change == "missing_token":
            job.stage_states["extracting_questions"].pop("attempt_token")
        elif change == "state":
            job.stage_states["extracting_questions"]["status"] = "succeeded"
        elif change == "hash":
            job.stage_outputs["regions"]["bundles"]["questions"]["q1"]["bundle_hash"] = OTHER
        else:
            job.stage_inputs["extract_binding"] = {"config_version": 2}
        db.commit()
        if provider_error is not None:
            raise ImportStageError("QUESTION_EXTRACT_INVALID", "late", retryable=provider_error)
        return validate_visual_result(_bundle(), _raw(), source_order=1)

    monkeypatch.setattr(extract, "_invoke_visual", invoke)
    with pytest.raises(ImportStageSuperseded):
        run_extracting_questions(db, job.id)
    assert calls == ["model"]
    state = db.stored["stage_states"]["extracting_questions"]
    assert state["model_calls"] == 1
    assert state["questions"]["q1"]["attempt_count"] == 1
    assert "result" not in state["questions"]["q1"]
    assert job.error_code is None


def test_reused_candidate_updates_order_even_when_evidence_is_already_bound():
    """确认复用候选即使证据已绑定也会更新题序。"""
    from app.services.imports.stages.extract import _bind_reused_candidate

    evidence = {"bound_region_revision": 4, "reused_from_fingerprint": "same"}
    candidate = SimpleNamespace(source_order=1, split_evidence=deepcopy(evidence))
    _bind_reused_candidate(candidate, {"source_order": 2, "input_fingerprint": "same"}, 4)
    assert candidate.source_order == 2
    assert candidate.split_evidence == evidence


@pytest.mark.parametrize("mode", ["swap", "replace", "delete", "insert"])
def test_cached_candidate_reorder_vacates_unique_slots_before_release(monkeypatch, mode):
    """确认缓存候选重排前先腾出唯一顺序槽位再释放旧行。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch)
    existing = [SimpleNamespace(
        id=uuid.uuid4(), source_order=order, status=CandidateStatus.review_required,
        embedding_status="succeeded",
        split_evidence={"question_key": key, "input_fingerprint": f"{key}:None", "bound_region_revision": 4, "reused_from_fingerprint": f"{key}:None"},
    ) for order, key in enumerate(["q1", "q2"], start=1)]
    if mode == "replace":
        existing[1].split_evidence["input_fingerprint"] = "old"
    historical = SimpleNamespace(id=uuid.uuid4(), source_order=1_000_000_001, status=CandidateStatus.superseded, split_evidence={})
    db.candidates = [*existing, historical]
    db.orders = {row.id: row.source_order for row in db.candidates}
    keys = ["q2", "q1"] if mode in {"swap", "replace"} else (["q3", "q1"] if mode == "delete" else ["q3", "q1", "q2"])
    job.stage_outputs["regions"]["questions"] = [{"question_key": key, "source_order": order} for order, key in enumerate(keys, start=1)]
    job.stage_outputs["regions"]["bundles"]["questions"] = {key: {"bundle_hash": HASH} for key in keys}
    progress = {}
    for key in keys:
        result = validate_visual_result(_bundle(question_key=key), _raw(question_key=key), source_order=1)
        result["input_fingerprint"] = f"{key}:None"
        progress[key] = {"status": "succeeded", "attempt_count": 1, "bundle_hash": HASH, "input_fingerprint": f"{key}:None", "result": result}
    job.stage_states = {
        "extracting_questions": {"questions": progress, "model_calls": len(keys)},
        "embedding": {"status": "succeeded"},
        "deduplicating": {"status": "succeeded"},
        "routing": {"status": "awaiting_human_review"},
    }
    db.commit()
    monkeypatch.setattr(extract, "_invoke_visual", lambda *_a: pytest.fail("cached reorder called the model"))

    run_extracting_questions(db, job.id)

    active = sorted((row for row in db.candidates if row.status is not CandidateStatus.superseded), key=lambda row: row.source_order)
    assert [row.split_evidence["question_key"] for row in active] == keys
    assert [row.source_order for row in active] == list(range(1, len(keys) + 1))
    assert next(row for row in active if row.split_evidence["question_key"] == "q1") is existing[0]
    assert existing[0].embedding_status == "succeeded"
    assert historical.source_order == 1_000_000_001
    assert job.stage_states["extracting_questions"]["model_calls"] == len(keys)
    if mode == "swap":
        assert job.stage_states["embedding"] == {"status": "succeeded"}
    if mode in {"replace", "delete"}:
        assert existing[1].status is CandidateStatus.superseded
        assert existing[1].split_evidence["original_source_order"] == 2


def test_live_duplicate_during_visual_calls_preserves_per_question_budget(monkeypatch):
    """确认视觉调用期间出现并发重复时逐题预算不被重置。"""
    from app.services.imports.stages import extract

    db, job = _extract_case(monkeypatch)
    regions = job.stage_outputs["regions"]
    regions["questions"].append({"question_key": "q2", "source_order": 2})
    regions["bundles"]["questions"]["q2"] = {"bundle_hash": HASH}
    db.commit()
    calls = {"q1": 0, "q2": 0}
    duplicates = []

    def invoke(_db, _job, bundle, _extractor, source_order):
        key = bundle["question_key"]
        calls[key] += 1
        duplicates.append(extract._claim(db, job.id))
        if key == "q1" and calls[key] < 3:
            raise ImportStageError("QUESTION_EXTRACT_INVALID", "temporary", retryable=True)
        return validate_visual_result(bundle, _raw(question_key=key), source_order=source_order)

    monkeypatch.setattr(extract, "_invoke_visual", invoke)
    run_extracting_questions(db, job.id)
    assert calls == {"q1": 3, "q2": 1}
    assert duplicates == [None] * 4
    state = db.stored["stage_states"]["extracting_questions"]
    assert state["status"] == "succeeded"
    assert state["model_calls"] == 4
    assert state["questions"]["q1"]["attempt_count"] == 3
    assert state["questions"]["q2"]["attempt_count"] == 1
    assert len(db.candidates) == 2


@pytest.fixture
def database_extract_sessions(setup_database):
    """真实 Session 用例需单独选择；纯测试运行使用 -k 'not database'。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool
    from tests.conftest import TEST_DB_SYNC_URL

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _database_extract_job(db, monkeypatch):
    from app.models import ImportBatch, ImportJobType, Paper
    from tests.conftest import USER_ID

    _fake, template = _extract_case(monkeypatch)
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="精识别租约与顺序回归", source_provider="local_upload", content_hash=uuid.uuid4().hex)
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs=template.stage_inputs,
        stage_outputs=template.stage_outputs,
        stage_states={},
    )
    db.add(job)
    db.commit()
    return job


def test_database_visual_reservations_are_visible_without_holding_row_lock(database_extract_sessions, monkeypatch):
    """确认数据库中的视觉预算预留不持有行锁即可被其他会话观察到。"""
    from sqlalchemy import select
    from app.services.imports.stages import extract

    observations = []
    with database_extract_sessions() as worker:
        job = _database_extract_job(worker, monkeypatch)

        def invoke(*_args):
            with database_extract_sessions() as observer:
                current = observer.scalar(select(ImportJob).where(ImportJob.id == job.id).with_for_update(nowait=True))
                state = current.stage_states["extracting_questions"]
                observations.append((
                    (state.get("questions", {}).get("q1") or {}).get("attempt_count", 0),
                    state.get("model_calls", 0),
                    extract._claim(observer, job.id),
                ))
            raise ImportStageError("QUESTION_EXTRACT_INVALID", "temporary", retryable=True)

        monkeypatch.setattr(extract, "_invoke_visual", invoke)
        run_extracting_questions(worker, job.id)
        assert observations == [(1, 1, None), (2, 2, None), (3, 3, None)]
        run_extracting_questions(worker, job.id)
        assert len(observations) == 3
        with database_extract_sessions() as observer:
            current = observer.get(ImportJob, job.id)
            assert current.stage_states["extracting_questions"]["questions"]["q1"]["attempt_count"] == 3
            assert current.stage_states["extracting_questions"]["model_calls"] == 3
            assert current.error_code == "QUESTION_EXTRACT_BUDGET"


def test_database_cached_swap_flows_to_paper_question_order(database_extract_sessions, monkeypatch):
    """确认缓存换序最终反映到试卷题目顺序上。"""
    from sqlalchemy import select
    from app.models import PaperQuestion, Question
    from app.services.imports.stages import extract
    from app.services.questions.source_review import finalize_reviewed_import
    from tests.conftest import USER_ID

    with database_extract_sessions() as db:
        job = _database_extract_job(db, monkeypatch)
        candidates = []
        progress = {}
        for order, key in enumerate(["q1", "q2"], start=1):
            result = validate_visual_result(_bundle(question_key=key), _raw(question_key=key), source_order=order)
            result["input_fingerprint"] = f"{key}:None"
            candidate = extract._insert_mineru_candidate(db, job, result)
            candidates.append(candidate)
            question = Question(
                question_type=candidate.question_type,
                stem_text=candidate.stem_text,
                options_json=candidate.options_json,
                answer_text=candidate.answer_text,
                solution_text=candidate.solution_text,
                formulas=candidate.formulas,
                figures=list(candidate.figures or []),
                content_fingerprint=candidate.content_fingerprint,
            )
            db.add(question)
            db.flush()
            candidate.split_evidence = {**candidate.split_evidence, "published_question_id": str(question.id)}
            db.add(PaperQuestion(paper_id=job.paper_id, question_id=question.id, candidate_id=candidate.id, source_order=order, linked_by_job_id=job.id))
            progress[key] = {"status": "succeeded", "attempt_count": 1, "bundle_hash": HASH, "input_fingerprint": f"{key}:None", "result": result}
        regions = dict(job.stage_outputs["regions"])
        regions["questions"] = [{"question_key": "q2", "source_order": 1}, {"question_key": "q1", "source_order": 2}]
        regions["bundles"] = {"active": True, "questions": {key: {"bundle_hash": HASH} for key in ("q1", "q2")}}
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        job.stage_states = {"extracting_questions": {"questions": progress, "model_calls": 2}}
        db.commit()
        monkeypatch.setattr(extract, "_invoke_visual", lambda *_a: pytest.fail("cached swap called the model"))

        run_extracting_questions(db, job.id)

        for candidate in candidates:
            db.refresh(candidate)
        assert [row.source_order for row in candidates] == [2, 1]
        for candidate in candidates:
            evidence = dict(candidate.split_evidence)
            evidence["human_approval"] = {"decision": "approve", "content_hash": evidence["content_hash"], "bundle_hash": HASH}
            candidate.split_evidence = evidence
            candidate.status = CandidateStatus.approved
            candidate.reviewed_by = USER_ID
        db.commit()
        assert finalize_reviewed_import(db, job.id)["status"] == "finalized"
        db.commit()
        relations = db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == job.paper_id).order_by(PaperQuestion.source_order)).all()
        assert [(row.candidate_id, row.source_order) for row in relations] == [(candidates[1].id, 1), (candidates[0].id, 2)]
