"""PDF 实际数据库租约与回执围栏。仅替代出站请求，不绕过领取、核验、重放或保存。"""
from copy import deepcopy

import httpx
import pytest

from app.models import ImportJob
from app.services.imports import ai_review as review
from app.services.imports.ai_review_config import PDF_CONTENT_POLICY, PDF_RECEIPT_POLICY
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from tests.test_ai_review_engine import _confirmed_candidates, _seed_review_binding, sessions as _sessions
from tests.test_transcription_v7_contract import wire

sessions = _sessions


class WorkerStopped(BaseException):
    pass


@pytest.mark.parametrize("interruption", ["reserved", "received", "timeout", "format"])
def test_pdf_resume_does_not_resend_an_uncertain_or_complete_call(sessions, tmp_path, monkeypatch, interruption):
    with sessions() as db:
        _, job_id, candidates, _ = _confirmed_candidates(db, tmp_path, monkeypatch)
        job = db.get(ImportJob, job_id)
        _seed_review_binding(db, job)
        inputs = deepcopy(job.stage_inputs)
        config = inputs["ai_review"]
        config.update(response_schema=TRANSCRIPTION_V7_SCHEMA, content_consistency_policy=PDF_CONTENT_POLICY,
                      receipt_policy=PDF_RECEIPT_POLICY)
        config["binding"]["request_parameters"].update(max_attempts=3, retry_delay_seconds=0)
        job.stage_inputs = inputs
        target = str(candidates[0].id)
        db.commit()
        calls = []
        original = review._note_attempt

        def reviewer(req):
            if req["candidate_id"] == target:
                calls.append(req)
                if len(calls) == 1:
                    if interruption == "reserved":
                        raise WorkerStopped
                    if interruption == "timeout":
                        raise httpx.ReadTimeout("request sent")
                    if interruption == "format":
                        return "{"
            return wire({**req, "candidate": {"notes_text": None, **req["candidate"]}})

        def note(db, run, claim, attempt, *, retry):
            original(db, run, claim, attempt, retry=retry)
            if str(claim.candidate_id) == target and interruption in ("received", "format"):
                assert retry is (interruption == "format")
                raise WorkerStopped

        monkeypatch.setattr(review, "_note_attempt", note)
        if interruption != "timeout":
            with pytest.raises(WorkerStopped):
                review.run_ai_review(db, job_id, reviewer=reviewer)
            db.expire_all()
            state = db.get(ImportJob, job_id).stage_states["ai_review"]
            assert state["status"] == "pending" and state["questions"][target]["model_calls"] == 1
            db.commit()
        monkeypatch.setattr(review, "_note_attempt", original)
        review.run_ai_review(db, job_id, reviewer=reviewer)
        db.expire_all()
        record = candidates[0].split_evidence["ai_review"]
        assert record["model_calls"] == len(calls) == (2 if interruption == "format" else 1)
        if interruption == "format":
            assert len(calls[1]["messages"]) == len(calls[0]["messages"]) + 1
            assert calls[1]["messages"][:-1] == calls[0]["messages"]
            assert record["_attempts"][-1]["status"] == "received", record["issues"]
        else:
            expected = "ai_review_timeout" if interruption == "timeout" else "ai_review_receipt_unknown"
            assert record["status"] == "failed" and record["issues"][0]["code"] == expected
            assert not review.current_ai_review_passed(candidates[0], db.get(ImportJob, job_id))


@pytest.mark.parametrize("interruption", ["reserved", "received", "timeout"])
def test_pdf_secondary_resume_preserves_primary_charge_and_original_content(sessions, tmp_path, monkeypatch, interruption):
    from uuid import uuid4

    from app.clients.split_constants import SECONDARY_REVIEW_PROMPT_VERSION, SECONDARY_REVIEW_PURPOSE
    from tests.test_ai_review_retry import _printed_answer

    _printed_answer(monkeypatch, "42", "6 x 7 = 42")
    with sessions() as db:
        _, job_id, candidates, _ = _confirmed_candidates(db, tmp_path, monkeypatch)
        job = db.get(ImportJob, job_id)
        _seed_review_binding(db, job)
        inputs = deepcopy(job.stage_inputs)
        config = inputs["ai_review"]
        config.update(response_schema=TRANSCRIPTION_V7_SCHEMA, content_consistency_policy=PDF_CONTENT_POLICY,
                      receipt_policy=PDF_RECEIPT_POLICY)
        config["binding"]["request_parameters"].update(max_attempts=3, retry_delay_seconds=0)
        secondary = deepcopy(config["binding"])
        secondary.update(binding_id=str(uuid4()), purpose=SECONDARY_REVIEW_PURPOSE, requested_purpose=SECONDARY_REVIEW_PURPOSE)
        secondary["request_parameters"]["prompt_version"] = SECONDARY_REVIEW_PROMPT_VERSION
        config["secondary_review"] = secondary
        job.stage_inputs = inputs
        target = str(candidates[0].id)
        db.commit()
        calls = []
        original = review._note_attempt

        def primary(req):
            result = wire({**req, "candidate": {"notes_text": None, **req["candidate"]}})
            if req["candidate_id"] == target:
                calls.append("primary")
                proof = {"image_ids": [i["image_id"] for i in req["images"]], "observation": "题面下方有原答案和等式"}
                result["fields"].update(answer_text={"value": "42", "evidence": proof},
                                        solution_text={"value": "6 x 7 = 42", "evidence": proof})
            return result

        def verify(req):
            calls.append("secondary")
            if interruption == "reserved":
                raise WorkerStopped
            if interruption == "timeout":
                raise httpx.ReadTimeout("unknown")
            return {"schema_version": req["schema"], "echo_token": req["echo_token"], "verified": True, "issues": [],
                    "inspected_image_ids": [i["image_id"] for i in req["images"]]}

        def note(db, run, claim, attempt, *, retry):
            original(db, run, claim, attempt, retry=retry)
            if interruption == "received" and attempt.get("phase") == "verify":
                assert attempt["status"] == "received"
                raise WorkerStopped

        monkeypatch.setattr(review, "_note_attempt", note)
        if interruption != "timeout":
            with pytest.raises(WorkerStopped):
                review.run_ai_review(db, job_id, reviewer=primary, post_repair_verifier=verify)
            db.expire_all()
            db.commit()
        monkeypatch.setattr(review, "_note_attempt", original)
        review.run_ai_review(db, job_id, reviewer=primary, post_repair_verifier=verify)
        db.expire_all()
        record = candidates[0].split_evidence["ai_review"]
        assert calls == ["primary", "secondary"], record["issues"]
        assert record["model_calls"] == 2 and record["status"] in ("needs_review", "failed")
        assert not candidates[0].answer_text and not candidates[0].solution_text
        assert not review.current_ai_review_passed(candidates[0], job)
