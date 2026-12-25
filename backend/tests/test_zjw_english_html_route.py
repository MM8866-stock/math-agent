"""T1: 组卷网英语网页原文路线冻结、白名单校验与指纹隔离。"""

from __future__ import annotations

import hashlib
import uuid

import pytest

from app.services.imports import execution_config, recognition
from app.services.imports.ai_review_config import AI_REVIEW_PROMPT_VERSION, ZJW_MINERU_PROMPT_VERSION
from app.services.imports.recognition import (
    PIPELINE_ZJW_QUESTION,
    ZJW_ENGLISH_HTML_PROMPT_VERSION,
    ZJW_EXTRACT_PROMPT_VERSIONS,
    _freeze_region_selection,
    recognition_fields,
    validate_zjw_extract_prompt_version,
)
from app.services.zjw import question_llm
from app.utils.errors import BusinessError


def _fake_binding(purpose: str, *, prompt_version: str = AI_REVIEW_PROMPT_VERSION) -> dict:
    return {
        "binding_id": str(uuid.uuid4()),
        "provider_id": str(uuid.uuid4()),
        "config_version": 1,
        "provider_version": 1,
        "process_policy_version": 1,
        "purpose": purpose,
        "requested_purpose": purpose,
        "supports_images": True,
        "shared_from": None,
        "model_name": "test-vision",
        "model_capabilities": {"supports_images": True},
        "request_parameters": {
            "max_input_chars": 24000,
            "max_output_tokens": 4096,
            "max_attempts": 1,
            "timeout_seconds": 60,
            "temperature": 0,
            "top_p": 1,
            "response_format": "json_object",
            "prompt_version": prompt_version,
            "api_path": "/chat/completions",
        },
    }


def _patch_freeze_deps(monkeypatch):
    async def fake_freeze_binding(_db, purpose: str, *, images: bool, review_pipeline=None):
        return _fake_binding(purpose)

    async def fake_auto_secondary(_db):
        return False

    monkeypatch.setattr(recognition, "_freeze_binding", fake_freeze_binding)
    monkeypatch.setattr(recognition, "import_secondary_review_enabled", fake_auto_secondary)


@pytest.mark.asyncio
async def test_route_frozen_only_for_english_student(monkeypatch):
    _patch_freeze_deps(monkeypatch)

    english_student = await _freeze_region_selection(
        None, None, version=PIPELINE_ZJW_QUESTION, source_edition="student", subject="english",
    )
    assert english_student["extract_prompt_version"] == ZJW_ENGLISH_HTML_PROMPT_VERSION
    assert english_student["recognition_strategy"] == recognition.RECOGNITION_STRATEGY

    english_alias = await _freeze_region_selection(
        None, None, version=PIPELINE_ZJW_QUESTION, source_edition="student", subject="英语",
    )
    assert english_alias["extract_prompt_version"] == ZJW_ENGLISH_HTML_PROMPT_VERSION

    english_annotated = await _freeze_region_selection(
        None,
        None,
        version=PIPELINE_ZJW_QUESTION,
        source_edition="annotated",
        subject="english",
        require_mineru_token=False,
    )
    assert english_annotated["extract_prompt_version"] == ZJW_MINERU_PROMPT_VERSION

    math_student = await _freeze_region_selection(
        None, None, version=PIPELINE_ZJW_QUESTION, source_edition="student", subject="math",
    )
    assert math_student["extract_prompt_version"] == "zjw-question-vision-v3"

    physics_student = await _freeze_region_selection(
        None, None, version=PIPELINE_ZJW_QUESTION, source_edition="student", subject="physics",
    )
    assert physics_student["extract_prompt_version"] == "zjw-question-vision-v3"

    default_student = await _freeze_region_selection(
        None, None, version=PIPELINE_ZJW_QUESTION, source_edition="student",
    )
    assert default_student["extract_prompt_version"] == "zjw-question-vision-v3"

    assert ZJW_ENGLISH_HTML_PROMPT_VERSION in ZJW_EXTRACT_PROMPT_VERSIONS
    for bad in ("zjw-english-html-v99", "zjw-english-html-v1 ", "", None, 123):
        with pytest.raises(BusinessError):
            validate_zjw_extract_prompt_version(bad)

    bad_selection = {**english_student, "extract_prompt_version": "zjw-english-html-typo"}
    with pytest.raises(BusinessError):
        await execution_config.freeze_execution_config(None, bad_selection)
    with pytest.raises(BusinessError):
        recognition_fields(bad_selection)


def test_input_fingerprint_uses_html_prompt_version_and_preserves_legacy():
    bundle = {"bundle_hash": "bh-1"}
    english_old = {
        "subject": "english",
        "source_edition": "student",
        "extract_prompt_version": "zjw-question-vision-v3",
        "extract_binding": {"model": "m"},
    }
    english_new = {
        **english_old,
        "extract_prompt_version": ZJW_ENGLISH_HTML_PROMPT_VERSION,
    }
    expected_new = hashlib.sha256(
        question_llm._canonical({
            "bundle_hash": "bh-1",
            "content_hash": "ch-1",
            "prompt": ZJW_ENGLISH_HTML_PROMPT_VERSION,
            "runtime_prompt": ZJW_ENGLISH_HTML_PROMPT_VERSION,
            "figure_contract": question_llm.FIGURE_CONTRACT,
            "binding": {"model": "m"},
            "edition": "student",
            "subject": "english",
            "english_prompt_version": "english-zjw-extract-shanghai-v5",
        }).encode()
    ).hexdigest()
    assert question_llm._input_fingerprint(bundle, "ch-1", english_new) == expected_new
    assert question_llm._input_fingerprint(bundle, "ch-1", english_new) != question_llm._input_fingerprint(
        bundle, "ch-1", english_old
    )

    math_old = {
        "source_edition": "student",
        "extract_prompt_version": "zjw-question-vision-v3",
        "extract_binding": {"model": "m"},
    }
    expected_math = hashlib.sha256(
        question_llm._canonical({
            "bundle_hash": "bh-1",
            "content_hash": "ch-1",
            "prompt": "zjw-question-vision-v3",
            "runtime_prompt": question_llm._PROMPT,
            "figure_contract": question_llm.FIGURE_CONTRACT,
            "binding": {"model": "m"},
            "edition": "student",
        }).encode()
    ).hexdigest()
    assert question_llm._input_fingerprint(bundle, "ch-1", math_old) == expected_math


@pytest.mark.asyncio
async def test_current_config_passes_subject_for_english_student(monkeypatch):
    seen_subjects: list[str | None] = []

    async def fake_freeze_region_selection(
        db, mode, *, version=None, source_edition=None, subject=None, require_mineru_token=True, **kwargs
    ):
        seen_subjects.append(subject)
        return {
            "pipeline_version": version,
            "source_edition": source_edition,
            "extract_prompt_version": (
                ZJW_ENGLISH_HTML_PROMPT_VERSION
                if subject == "english" and source_edition == "student"
                else "zjw-question-vision-v3"
            ),
        }

    async def fake_freeze_meta(_db, _scope, *, subject="math"):
        return {"enabled": False, "subject": subject}

    async def fake_inherit(_db, frozen, _target_pipeline, *, require_mineru_token=True):
        return frozen

    monkeypatch.setattr(recognition, "freeze_region_selection", fake_freeze_region_selection)
    monkeypatch.setattr(
        "app.services.imports.metadata_analysis.freeze_metadata_analysis",
        fake_freeze_meta,
    )
    monkeypatch.setattr(execution_config, "inherit_config", fake_inherit)
    monkeypatch.setattr(execution_config, "ai_review_enabled", lambda _inputs: True)

    english_inputs = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "source_edition": "student",
        "subject": "english",
    }
    frozen_en = await execution_config.current_config(
        None,
        english_inputs,
        PIPELINE_ZJW_QUESTION,
        requested_pipeline=PIPELINE_ZJW_QUESTION,
    )
    assert frozen_en["extract_prompt_version"] == ZJW_ENGLISH_HTML_PROMPT_VERSION
    assert seen_subjects[-1] == "english"

    math_inputs = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "source_edition": "student",
        "subject": "math",
    }
    frozen_math = await execution_config.current_config(
        None,
        math_inputs,
        PIPELINE_ZJW_QUESTION,
        requested_pipeline=PIPELINE_ZJW_QUESTION,
    )
    assert frozen_math["extract_prompt_version"] == "zjw-question-vision-v3"
    assert seen_subjects[-1] == "math"
