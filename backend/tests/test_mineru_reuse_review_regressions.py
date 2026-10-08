"""复用路线的源内容完整性与拒绝元数据回归；纯对象/HTTP替身之外不出站。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import fitz
import pytest

from app.models import CandidateStatus
from app.services.imports.mineru_reuse_content import ReuseUnavailable, extract_content, prepare_layout
from app.services.imports.recognition import REUSE_POLICY
from app.services.questions import regeneration
from app.services.questions.source_review import content_hash_of
from app.utils.errors import BusinessError


def test_unlocated_formula_survives_row_split_as_unavailable_source():
    with fitz.open() as doc:
        doc.new_page(width=100, height=100)
        pdf = doc.tobytes()
    block = {"type": "text", "bbox": [10, 10, 60, 60], "lines": [{"spans": [
        {"type": "text", "bbox": [10, 10, 40, 20], "content": "1. 已知"},
        {"type": "inline_equation", "content": "x^2+1=0"},
        {"type": "text", "bbox": [10, 50, 40, 60], "content": "求根"},
    ]}]}
    raw = {"_version_name": "3.4.4", "_backend": "hybrid", "pdf_info": [{
        "page_idx": 0, "page_size": [100, 100], "para_blocks": [block],
        "preproc_blocks": [block], "discarded_blocks": [],
    }]}
    prepared = prepare_layout(raw, pdf)
    assert len(prepared["by_id"]) == 2
    bundle = {"question_key": "q1", "parts": [{
        "part_id": "p1", "page_no": 1, "rect": [90, 90, 610, 610],
        "role": "question", "block_ids": list(prepared["by_id"]),
    }], "figure_assets": []}
    with pytest.raises(ReuseUnavailable) as error:
        extract_content(bundle, prepared)
    assert not error.value.recrop
    assert error.value.code == "REUSE_CONTENT_UNMAPPED"


def _candidate():
    return SimpleNamespace(
        id=uuid.uuid4(), import_job_id=uuid.uuid4(), status=CandidateStatus.rejected,
        stem_text="原题", answer_text="", solution_text="", version=4,
        reviewed_by=uuid.uuid4(), split_evidence={"reuse": {"status": "needs_recrop"}},
    )


def _job():
    return SimpleNamespace(stage_inputs={"pipeline_version": "mineru-region-v1", "reuse_policy": REUSE_POLICY})


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [None, uuid.UUID(int=1)])
async def test_all_regeneration_entrypoints_reject_known_incomplete_crop(monkeypatch, operation):
    candidate = _candidate()
    db = SimpleNamespace(get=AsyncMock(return_value=_job()))
    monkeypatch.setattr(regeneration, "is_active_candidate", lambda row: True)
    def later_validation(*args):
        pytest.fail("known incomplete crop passed the source guard")
    monkeypatch.setattr(regeneration, "assert_review_tokens", later_validation)
    with pytest.raises(BusinessError, match="须先退回裁剪"):
        await regeneration.queue_regeneration(db, candidate, SimpleNamespace(), reparse_operation=operation)
    assert "regeneration" not in candidate.split_evidence


def test_already_queued_repair_cannot_parse_incomplete_crop(monkeypatch):
    from app.services.imports import mineru_reuse
    candidate = _candidate()
    def forbidden(*args, **kwargs):
        pytest.fail("known incomplete crop reached MinerU")
    monkeypatch.setattr(mineru_reuse, "reparse_content", forbidden)
    with pytest.raises(BusinessError, match="须先退回裁剪"):
        regeneration.recognize_repair(SimpleNamespace(), _job(), {}, 1, "补全题干", candidate)


@pytest.mark.parametrize("invalid", [None, "version", "actor", "content"])
def test_reuse_rejection_advice_carries_only_a_still_valid_review(invalid):
    candidate = _candidate()
    digest = content_hash_of(candidate)
    candidate.split_evidence = {"reuse_policy": REUSE_POLICY, "bundle_hash": "bundle",
        "content_hash": digest, "human_approval": {"decision": "reject",
        "actor_user_id": str(candidate.reviewed_by), "result_version": candidate.version,
        "bundle_hash": "bundle", "content_hash": digest}}
    approval = candidate.split_evidence["human_approval"]
    if invalid == "version":
        approval["result_version"] -= 1
    elif invalid == "actor":
        approval["actor_user_id"] = str(uuid.uuid4())
    elif invalid == "content":
        candidate.stem_text = "正文已变"
    before = approval["result_version"]
    regeneration.store_rejection_advice(candidate, "重新措辞的审核建议")
    assert candidate.split_evidence["human_approval"]["result_version"] == (candidate.version + 1 if invalid is None else before)
    assert candidate.split_evidence["rejection_reason"] == "重新措辞的审核建议"
