"""覆盖组卷网（zjw_question）、普通裁剪 PDF 与受限边界的单题视觉重解析闭环测试。"""
from __future__ import annotations

from copy import deepcopy
import uuid

import pytest
from sqlalchemy import select

from app.api import reviews as api
from app.config import settings
from app.models import (
    CandidateStatus,
    ModelBinding,
    ModelProviderRevision,
    ProcessPolicy,
    QuestionCandidate,
    QuestionType,
)
from app.schemas.process_policy import parameter_defaults
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
    VISION_PURPOSE,
)
from app.services.questions import regeneration
from app.services.questions.visual_reparse import (
    assert_available,
    can_reparse_candidate,
    supports_visual_reparse,
)
from app.services.zjw import question_llm as zjw_pipeline
from app.utils.errors import BusinessError
from tests.conftest import USER_ID
from tests.mineru_region_fixtures import _binding, _provider, ensure_provider_model
from tests.test_visual_reparse import (
    http_request,
    prepared as prepared_reuse,
    preview,
    queue,
    sessions,
    valid_raw,
)
from tests.test_zjw_question_mvp import DETAIL, make_job as make_zjw_job, png as zjw_png

__all__ = ["sessions"]


def _seed_vision_binding(db) -> ModelBinding:
    """在测试库中写入已启用的 question_extract_vision 绑定与流程策略。"""
    provider = _provider()
    db.add(provider)
    db.flush()
    model_name = f"test/{VISION_PURPOSE}"
    ensure_provider_model(db, provider, model_name, supports_images=True)
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        model_configs=[
            {
                "id": model_name,
                "supports_images": True,
                "supports_chat": True,
                "max_output_tokens": 32768,
            }
        ],
        created_by=USER_ID,
    )
    db.add(revision)
    db.flush()
    vision = _binding(provider, revision, VISION_PURPOSE, 3300, images=True)
    db.add(vision)
    if db.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == VISION_PURPOSE, ProcessPolicy.is_current.is_(True))) is None:
        db.add(
            ProcessPolicy(
                purpose=VISION_PURPOSE,
                version=1,
                is_current=True,
                parameters=parameter_defaults(VISION_PURPOSE),
                created_by=USER_ID,
            )
        )
    db.commit()
    return vision


def _create_zjw_candidates(db, monkeypatch, *, fail_initial: bool = False):
    job, paper = make_zjw_job(db)
    questions = [
        {
            "question_key": "q0001",
            "question_no": "9",
            "source_order": 1,
            "content_html": '<p>9. 已知直线 l</p><img src="https://staticzujuan.xkw.com/diagram.png">',
            "content_hash": "hash-1",
            "detail_url": DETAIL,
        }
    ]
    monkeypatch.setattr(zjw_pipeline, "_questions", lambda *_: questions)

    class Fetcher:
        def fetch_html(self, url, header):
            return "<html>mock</html>"

        def fetch_image(self, url, header):
            return zjw_png()

        def fetch_answer(self, *_):
            pytest.fail("student edition must not request answers")

    def initial_extractor(bundle, images):
        if fail_initial:
            return {"invalid": True}
        return {
            "question_key": bundle["question_key"],
            "stem_markdown": "旧题干：已知直线 $l$",
            "options": [],
            "answer": "",
            "solution": "",
            "formulas": [],
            "figure_refs": [
                {
                    "figure_id": bundle["figure_assets"][0]["figure_id"],
                    "source_part_id": "stem",
                    "role": "stem",
                }
            ],
            "asset_decisions": [
                {
                    "figure_id": bundle["figure_assets"][0]["figure_id"],
                    "kind": "figure",
                }
            ],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }

    zjw_pipeline.run_zjw_question_extract(
        db,
        job.id,
        extractor=initial_extractor,
        fetcher=Fetcher(),
        renderer=lambda *_args, **_kw: zjw_png(),
        sleeper=lambda _: None,
    )
    db.refresh(job)
    # 标成 succeeded 模拟已进入审核队列的任务。
    from app.models import ImportJobStage, ImportJobStatus

    job.current_stage = ImportJobStage.routing
    job.status = ImportJobStatus.succeeded
    db.commit()
    rows = list(
        db.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.source_order)
        )
    )
    assert len(rows) == 1
    return job, paper, rows[0]


def test_zjw_candidate_single_question_visual_reparse_flow(sessions, tmp_path, monkeypatch):
    """组卷网候选题支持预览、排队、单次视觉重解析、配图回填与操作幂等重放。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sessions() as db:
        vision = _seed_vision_binding(db)
        job, _paper, row = _create_zjw_candidates(db, monkeypatch)
        monkeypatch.setattr(api, "dispatch_regeneration", lambda *a: None)

        ctx_resp = http_request("GET", f"/api/v1/question-candidates/{row.id}/review-context")
        assert ctx_resp.status_code == 200
        assert ctx_resp.json()["candidate"]["can_reparse"] is True

        p = preview(row.id)
        assert p["available"] is True
        assert p["purpose"] == VISION_PURPOSE
        assert p["model_name"] == vision.model_name
        assert len(p["configuration_hash"]) == 64

        queued_resp, operation = queue(row, reason="请修正直线方程系数")
        assert queued_resp["can_reparse"] is True
        db.refresh(row)
        assert row.split_evidence["regeneration"]["kind"] == "vision_reparse"
        assert row.split_evidence["regeneration"]["outbound"]["used"] is False

        seen_prompts: list[str] = []

        def zjw_extractor(bundle, images, messages):
            assert bundle["source_type"] == "zjw_question"
            assert len(images) == 1
            text_blocks = [b["text"] for b in messages[0]["content"] if b["type"] == "text"]
            seen_prompts.append("\n".join(text_blocks))
            return {
                "question_key": bundle["question_key"],
                "question_no": bundle["question_no"],
                "stem_markdown": r"设 $m \in \mathbb{R}$，直线 $l: 2x + y + m = 0$ 经过点 $P$",
                "options": [],
                "answer": "",
                "solution": "",
                "formulas": [r"2x + y + m = 0"],
                "figure_refs": [
                    {
                        "figure_id": bundle["figure_assets"][0]["figure_id"],
                        "source_part_id": "stem",
                        "role": "stem",
                    }
                ],
                "asset_decisions": [
                    {
                        "figure_id": bundle["figure_assets"][0]["figure_id"],
                        "kind": "figure",
                    }
                ],
                "source_refs": {
                    "stem_markdown": ["stem"],
                    "options": [],
                    "answer": [],
                    "solution": [],
                    "formulas": ["stem"],
                },
                "problems": [],
            }

        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=zjw_extractor)
        assert outcome["status"] == "completed", outcome
        assert len(seen_prompts) == 1 and "请修正直线方程系数" in seen_prompts[0]

        child = db.get(QuestionCandidate, uuid.UUID(outcome["candidate_id"]))
        assert child is not None
        assert child.status == CandidateStatus.review_required
        assert "2x + y + m = 0" in child.stem_text
        assert child.figures and len(child.figures) == 1
        assert child.figures[0]["role"] == "stem"
        assert "figure_asset_missing" not in (child.split_evidence.get("problems") or [])
        assert child.split_evidence["vision_reparse"]["status"] == "vision_reparse_completed"
        assert child.split_evidence["model"]["purpose"] == VISION_PURPOSE
        assert child.splitting_metrics["recognition_mode"] == "vision_reparse"
        assert operation in child.split_evidence["reparse_operations"]

        db.refresh(row)
        assert row.status == CandidateStatus.superseded
        assert row.split_evidence["regeneration"]["outbound"]["used"] is True

        # 同一 operation_id 在旧候选与新候选上重放均保持幂等。
        queue(row, operation=uuid.UUID(operation), configuration_hash="0" * 64)
        queue(child, operation=uuid.UUID(operation), configuration_hash="0" * 64)


def test_zjw_failed_manual_candidate_can_be_reparsed_into_clean_candidate(sessions, tmp_path, monkeypatch):
    """首次识别失败保全材料的组卷网草稿，可通过单题重解析恢复成正常待审候选。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sessions() as db:
        _seed_vision_binding(db)
        _job, _paper, row = _create_zjw_candidates(db, monkeypatch, fail_initial=True)
        monkeypatch.setattr(api, "dispatch_regeneration", lambda *a: None)

        assert row.question_type == QuestionType.unknown
        assert row.split_evidence.get("manual_content_required") is True
        assert preview(row.id)["available"] is True

        _, operation = queue(row, reason="重新识别失败单题")

        def recovered(bundle, images, messages):
            return {
                "question_key": bundle["question_key"],
                "question_no": bundle["question_no"],
                "stem_markdown": "重解析恢复的题干 $x^2 + 1 = 0$",
                "options": [],
                "answer": "",
                "solution": "",
                "formulas": [],
                "figure_refs": [
                    {
                        "figure_id": bundle["figure_assets"][0]["figure_id"],
                        "source_part_id": "stem",
                        "role": "stem",
                    }
                ],
                "asset_decisions": [
                    {
                        "figure_id": bundle["figure_assets"][0]["figure_id"],
                        "kind": "figure",
                    }
                ],
                "source_refs": {
                    "stem_markdown": ["stem"],
                    "options": [],
                    "answer": [],
                    "solution": [],
                    "formulas": [],
                },
                "problems": [],
            }

        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=recovered)
        assert outcome["status"] == "completed", outcome
        child = db.get(QuestionCandidate, uuid.UUID(outcome["candidate_id"]))
        assert child is not None
        assert child.status == CandidateStatus.review_required
        assert child.question_type == QuestionType.subjective
        assert not child.split_evidence.get("manual_content_required")
        assert "recognition_failure" not in child.split_evidence


def test_non_reuse_mineru_region_pdf_candidate_supports_visual_reparse(sessions, tmp_path, monkeypatch):
    """未开启复用优先的普通裁剪 PDF（mineru-region-v1）同样支持单题视觉重解析。"""
    with sessions() as db:
        job, row, _gateway, _vision = prepared_reuse(db, tmp_path, monkeypatch)
        # 剥离 reuse 标记，模拟普通裁剪 PDF 视觉任务。
        inputs = deepcopy(job.stage_inputs or {})
        inputs.pop("reuse", None)
        inputs["pipeline_version"] = PIPELINE_MINERU_REGION
        inputs["recognition_mode"] = "vision_llm"
        job.stage_inputs = inputs
        evidence = deepcopy(row.split_evidence or {})
        evidence.pop("reuse", None)
        row.split_evidence = evidence
        db.commit()

        assert supports_visual_reparse(row, job) is True
        assert preview(row.id)["available"] is True

        _, operation = queue(row)
        outcome = regeneration.run_regeneration(
            db, row.id, operation, extractor=lambda bundle, *_args: valid_raw(bundle)
        )
        assert outcome["status"] == "completed", outcome
        child = db.get(QuestionCandidate, uuid.UUID(outcome["candidate_id"]))
        assert child is not None
        assert child.status == CandidateStatus.review_required
        assert operation in child.split_evidence["reparse_operations"]


def test_ineligible_sources_blocked_from_visual_reparse(sessions, tmp_path, monkeypatch):
    """人工 PDF 恢复、双模型识别复核、已批准或缺少确认材料的候选仍禁止单题重解析。"""
    from types import SimpleNamespace

    confirmed = {"bundle_hash": "a" * 64, "content_hash": "b" * 64}
    pdf_job = SimpleNamespace(stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION})
    zjw_job = SimpleNamespace(stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION})
    rr_job = SimpleNamespace(stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION, "recognition_review": {}})

    # 1. pdf_manual 禁止
    manual_pdf = SimpleNamespace(
        status=CandidateStatus.review_required,
        source_order=1,
        split_evidence={**confirmed, "source_type": "pdf_manual"},
    )
    assert can_reparse_candidate(manual_pdf, pdf_job) is False
    with pytest.raises(BusinessError, match="人工恢复材料"):
        assert_available(manual_pdf, pdf_job)

    # 2. recognition_review 禁止
    rr_candidate = SimpleNamespace(
        status=CandidateStatus.review_required,
        source_order=1,
        split_evidence={**confirmed, "pipeline_version": PIPELINE_MINERU_REGION},
    )
    assert can_reparse_candidate(rr_candidate, rr_job) is False
    with pytest.raises(BusinessError, match="暂不支持"):
        assert_available(rr_candidate, rr_job)

    # 3. 缺少确认摘要的旧候选禁止
    legacy = SimpleNamespace(
        status=CandidateStatus.review_required,
        source_order=1,
        split_evidence={"source_type": "zjw_question"},
    )
    assert can_reparse_candidate(legacy, zjw_job) is False

    # 4. 已批准候选禁止
    approved = SimpleNamespace(
        status=CandidateStatus.approved,
        source_order=1,
        split_evidence={**confirmed, "source_type": "zjw_question"},
    )
    assert supports_visual_reparse(approved, zjw_job) is True
    assert can_reparse_candidate(approved, zjw_job) is False
    with pytest.raises(BusinessError, match="未批准"):
        assert_available(approved, zjw_job)
