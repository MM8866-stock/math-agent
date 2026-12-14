"""previous_verification_fields 只信任同一候选、同内容与同图片清单，且不透传自由文本。"""
from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.imports import ai_review_materials
from app.services.imports.ai_review_config import ZJW_RESOLUTION_POLICY
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.questions.source_review import content_hash_of
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD


def _setup_materials(monkeypatch, *, resolution_policy=ZJW_RESOLUTION_POLICY):
    binding = {
        "provider_id": "prov-1",
        "provider_kind": "openai_compatible",
        "model_key": "gpt-test",
        "model_name": "gpt-test",
        "request_parameters": {"max_input_chars": 120000},
    }
    ai_review_cfg = {
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "binding": binding,
    }
    if resolution_policy is not None:
        ai_review_cfg["resolution_policy"] = resolution_policy

    job = SimpleNamespace(
        id=uuid4(),
        stage_inputs={
            "pipeline_version": "zjw-question-llm-v1",
            "source_edition": "annotated",
            "solution_locator": "zjw-mineru-v1",
            "extract_prompt_version": "zjw-question-vision-v6",
            "ai_review": ai_review_cfg,
        },
    )
    candidate = SimpleNamespace(
        id=uuid4(),
        job_id=job.id,
        question_type="single_choice",
        stem_text="已知 x = 1，求 x + 1。",
        options_json=[{"label": "A", "text": "1"}, {"label": "B", "text": "2"}],
        answer_text="B",
        solution_text="1 + 1 = 2。",
        analysis_text=None,
        key_point_text=None,
        notes_text="原备注",
        formulas=[],
        figures=[],
        split_evidence={
            "question_key": "q0001",
            "bundle_hash": "a" * 64,
            SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []},
        },
    )
    bundle = {
        "bundle_hash": "a" * 64,
        "source_type": "zjw_question",
        "parts": [{"part_id": "p1", "role": "question", "image_sha256": "b" * 64}],
    }
    images = [
        {
            "image_id": "part:p1",
            "role": "question",
            "sha256": "b" * 64,
            "mime_type": "image/png",
            "data": b"\x89PNG\r\n\x1a\n" + b"0" * 16,
        }
    ]
    monkeypatch.setattr(ai_review_materials, "load_current_bundle", lambda *a, **kw: deepcopy(bundle))
    monkeypatch.setattr(ai_review_materials, "_read_images", lambda *a: deepcopy(images))
    return job, candidate, bundle, images, binding


def _descriptor_and_prompt(request: dict) -> tuple[dict, str]:
    system_prompt = request["messages"][0]["content"]
    user_text = request["messages"][1]["content"][0]["text"]
    descriptor = json.loads(user_text.split("\n", 1)[1])
    return descriptor, system_prompt


def _base_previous(job, candidate, bundle, images):
    manifest = [{k: v for k, v in img.items() if k != "data"} for img in images]
    return {
        "status": "needs_review",
        "job_id": str(job.id),
        "candidate_id": str(candidate.id),
        "content_hash": content_hash_of(candidate),
        "bundle_hash": bundle["bundle_hash"],
        "_image_manifest": manifest,
        "post_repair_verification": {
            "verified": False,
            "issues": [
                {"field": "notes_text", "reason": "FREE_TEXT_SECRET_1"},
                {"field": "answer_text", "message": "FREE_TEXT_SECRET_2"},
                {"field": "unknown_injected_field", "reason": "FREE_TEXT_SECRET_3"},
            ],
        },
    }


def test_previous_verification_fields_only_emits_known_field_names_without_free_text(monkeypatch):
    job, candidate, bundle, images, binding = _setup_materials(monkeypatch)
    candidate.split_evidence["ai_review"] = _base_previous(job, candidate, bundle, images)

    req = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    descriptor, prompt = _descriptor_and_prompt(req)

    assert descriptor["previous_verification_fields"] == ["answer_text", "notes_text"]
    assert "previous_verification_fields" in prompt
    serialized = json.dumps(req["messages"], ensure_ascii=False)
    assert "FREE_TEXT_SECRET_1" not in serialized
    assert "FREE_TEXT_SECRET_2" not in serialized
    assert "FREE_TEXT_SECRET_3" not in serialized
    assert "unknown_injected_field" not in serialized


@pytest.mark.parametrize(
    "mismatch_kind",
    [
        "candidate_id",
        "job_id",
        "content_hash",
        "candidate_content_changed",
        "bundle_hash",
        "image_manifest",
        "verified_true",
        "status_not_needs_review",
        "non_zjw_resolution_policy",
    ],
)
def test_previous_verification_fields_ignored_on_mismatch_or_non_failure(monkeypatch, mismatch_kind):
    policy = None if mismatch_kind == "non_zjw_resolution_policy" else ZJW_RESOLUTION_POLICY
    job, candidate, bundle, images, binding = _setup_materials(monkeypatch, resolution_policy=policy)
    previous = _base_previous(job, candidate, bundle, images)

    if mismatch_kind == "candidate_id":
        previous["candidate_id"] = str(uuid4())
    elif mismatch_kind == "job_id":
        previous["job_id"] = str(uuid4())
    elif mismatch_kind == "content_hash":
        previous["content_hash"] = "f" * 64
    elif mismatch_kind == "candidate_content_changed":
        candidate.answer_text = "C"
    elif mismatch_kind == "bundle_hash":
        previous["bundle_hash"] = "e" * 64
    elif mismatch_kind == "image_manifest":
        previous["_image_manifest"][0]["sha256"] = "d" * 64
    elif mismatch_kind == "verified_true":
        previous["post_repair_verification"]["verified"] = True
    elif mismatch_kind == "status_not_needs_review":
        previous["status"] = "passed"

    candidate.split_evidence["ai_review"] = previous

    req = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    descriptor, prompt = _descriptor_and_prompt(req)

    assert "previous_verification_fields" not in descriptor
    assert "previous_verification_fields" not in prompt
