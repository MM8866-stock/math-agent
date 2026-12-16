"""模块职责：后端自动化测试（backend/tests/test_import_job_pipeline.py）。"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import select

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.questions.publishing import publish_candidate
from app.tasks.import_pipeline.dispatcher import STAGE_ORDER, next_stage
from app.tasks.import_pipeline.dispatcher import _finalize
from app.tasks.parse_tasks import reconcile_import_jobs, try_dispatch_import_job
from app.services.imports.stages.route import _routing_counts
from tests.conftest import USER_ID


def test_pipeline_uses_approved_job_stage_order():
    """校验流水线阶段顺序与相邻阶段推进符合约定。"""
    assert STAGE_ORDER == (
        "preparing_pdf",
        "mineru",
        "splitting",
        "embedding",
        "deduplicating",
        "routing",
    )
    assert next_stage("embedding") == "deduplicating"
    assert next_stage("routing") is None


def test_routing_summary_uses_persisted_candidate_outcomes():
    """校验路由汇总按候选的落库状态统计。"""
    class Candidate:
        def __init__(self, status):
            self.status = status

    candidates = [
        Candidate(CandidateStatus.approved),
        Candidate(CandidateStatus.approved),
        Candidate(CandidateStatus.review_required),
        Candidate(CandidateStatus.duplicate),
    ]

    assert _routing_counts(candidates) == {
        "candidate_count": 4,
        "review_required_count": 1,
        "created_count": 2,
        "duplicate_count": 1,
    }


@pytest.mark.parametrize("status", ["succeeded", "cancelled"])
def test_terminal_jobs_have_no_next_stage(status):
    """校验终态任务没有下一阶段。"""
    assert next_stage(None, status=status) is None


def test_dispatch_failure_is_deferred_to_reconciliation():
    """校验派发失败时交由对账流程兜底。"""
    def unavailable(_job_id: str):
        raise ConnectionError("broker unavailable")

    assert try_dispatch_import_job(uuid.uuid4(), dispatcher=unavailable) is False


def test_reconciler_dispatches_queued_and_recoverable_running_jobs(
    clean_business_tables, sync_session_factory,
):
    """校验对账只派发排队中与可恢复的运行中任务；全库扫描前后隔离已提交数据。"""
    with sync_session_factory() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        papers = [
            Paper(paper_title=f"派发恢复 {index}", source_provider="local_upload")
            for index in range(3)
        ]
        session.add_all([batch, *papers])
        session.flush()
        now = datetime.now(timezone.utc)
        queued = ImportJob(
            batch_id=batch.id,
            paper_id=papers[0].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.preparing_pdf,
            stage_states={},
        )
        recoverable = ImportJob(
            batch_id=batch.id,
            paper_id=papers[1].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.mineru,
            stage_states={"mineru": {"status": "succeeded"}},
        )
        active = ImportJob(
            batch_id=batch.id,
            paper_id=papers[2].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.embedding,
            stage_states={
                "embedding": {
                    "status": "running",
                    "attempt_expires_at": (now + timedelta(minutes=5)).isoformat(),
                }
            },
        )
        session.add_all([queued, recoverable, active])
        session.commit()
        queued_id = str(queued.id)
        recoverable_id = str(recoverable.id)

    calls: list[str] = []
    with sync_session_factory() as session:
        result = reconcile_import_jobs(
            session,
            dispatcher=lambda job_id: calls.append(job_id),
            now=datetime.now(timezone.utc),
            minimum_age_seconds=0,
        )

    assert set(calls) == {queued_id, recoverable_id}
    assert result == {
        "scanned": 3,
        "dispatched": 2,
        "skipped_active": 1,
        "failed": 0,
    }


def test_reprocess_defers_relations_until_atomic_result_switch(clean_business_tables, sync_session_factory):
    """校验重处理在结果原子切换前不落关联关系。"""
    with sync_session_factory() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        paper = Paper(paper_title="原子切换试卷", source_provider="local_upload")
        session.add_all([batch, paper])
        session.flush()
        old_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
        )
        new_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.resplit,
            parent_job_id=old_job.id,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.routing,
            stage_states={"routing": {"status": "succeeded"}},
            stage_inputs={},
            stage_outputs={},
        )
        session.add_all([old_job, new_job])
        session.flush()
        old_question = Question(
            question_type=QuestionType.subjective,
            stem_text="旧切题结果",
            content_fingerprint="1" * 64,
            quality_status=QuestionQuality.active,
            created_by_job_id=old_job.id,
        )
        candidate = QuestionCandidate(
            import_job_id=new_job.id,
            source_order=1,
            question_no="1",
            question_type=QuestionType.subjective,
            stem_text="新切题结果",
            content_fingerprint="2" * 64,
            status=CandidateStatus.processing,
        )
        session.add_all([old_question, candidate])
        session.flush()
        session.add_all(
            [
                PaperQuestion(
                    paper_id=paper.id,
                    question_id=old_question.id,
                    source_order=1,
                    question_no="1",
                    linked_by_job_id=old_job.id,
                ),
                QuestionEmbedding(
                    candidate_id=candidate.id,
                    embedding_model="BAAI/bge-m3",
                    embedding_dimension=1024,
                    output_dtype="float",
                    embedding_version="test:v1",
                    content_hash=candidate.content_fingerprint,
                    embedding=[1.0] + [0.0] * 1023,
                ),
            ]
        )
        session.flush()

        publication = publish_candidate(
            session,
            candidate=candidate,
            paper_id=paper.id,
            job_id=new_job.id,
            kind="active",
            embedding_version="test:v1",
            link_relation=False,
        )

        assert publication.paper_question is None
        old_relation = session.scalar(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
        assert old_relation.question_id == old_question.id
        new_job.stage_outputs = {
            "routing": {
                "relations": [
                    {
                        "candidate_id": str(candidate.id),
                        "question_id": str(publication.question_id),
                    }
                ]
            }
        }
        _finalize(session, new_job)
        session.commit()

        relation = session.scalar(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
        assert relation.question_id == publication.question_id
        assert relation.candidate_id == candidate.id
        assert relation.linked_by_job_id == new_job.id
        assert paper.current_result_job_id == new_job.id
        assert session.get(Question, old_question.id) is not None


class _PipelinePublicResolver:
    async def resolve(self, hostname: str, port: int = 443) -> list[str]:
        return ["1.1.1.1"]


def _batch1_multi_block_fixture():
    texts = [
        ("p1b0", "1. 求函数 $f(x)=2^x$ 的值域。"),
        ("p1b1", "( 1 ) 试判断函数 $f(x)$ 的单调性."),
        ("p1b2", "【参考答案】$(0, +\\infty)$"),
        ("p1b3", "【详解】因为 $2^x > 0$，所以值域为 $(0, +\\infty)$。"),
        ("p1b4", "【标注】【知识点】指数函数值域"),
        ("p1b5", "2. 下列函数不是指数函数的是（ ）A. $y=2^{x+1}$ B. $y=3^x$"),
    ]
    return [
        {
            "id": bid, "page_no": 1, "kind": "text", "text": txt, "binding_text": txt,
            "rect": [10, 10 + i * 50, 300, 45 + i * 50], "reading_order": i, "label_input": True,
        }
        for i, (bid, txt) in enumerate(texts)
    ]


def test_apply_thinking_level_explicitly_disables_thinking_on_siliconflow_and_dashscope():
    from app.services.settings.model_providers import _apply_thinking_level

    sf_payload = {"model": "deepseek-ai/DeepSeek-V4.1-Flash"}
    _apply_thinking_level(sf_payload, "chat_completions", "off", hostname="api.siliconflow.cn")
    assert sf_payload["enable_thinking"] is False

    dash_payload = {"model": "qwen3.6"}
    _apply_thinking_level(dash_payload, "chat_completions", "off", hostname="dashscope.aliyuncs.com")
    assert dash_payload["enable_thinking"] is False

    openai_payload = {"model": "gpt-4o"}
    _apply_thinking_level(openai_payload, "chat_completions", "off", hostname="api.openai.com")
    assert "enable_thinking" not in openai_payload

    resp_payload = {"model": "deepseek"}
    _apply_thinking_level(resp_payload, "responses", "off", hostname="api.siliconflow.cn")
    assert "enable_thinking" not in resp_payload


def test_parse_chat_sse_stream_aggregates_content_finish_reason_and_usage():
    from app.services.settings.model_providers import _parse_chat_sse_stream

    sse = (
        ": keep-alive\n\n"
        'data: {"id":"chatcmpl-1","model":"deepseek-v4.1","choices":[{"index":0,"delta":{"role":"assistant","content":"{\\"ok\\":"},"finish_reason":null}]}\n\n'
        'data: {"id":"chatcmpl-1","model":"deepseek-v4.1","choices":[{"index":0,"delta":{"content":"true}"},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"chatcmpl-1","model":"deepseek-v4.1","choices":[],"usage":{"prompt_tokens":120,"completion_tokens":45,"total_tokens":165}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")
    parsed = _parse_chat_sse_stream(sse, "fallback")
    assert parsed["id"] == "chatcmpl-1"
    assert parsed["model"] == "deepseek-v4.1"
    assert parsed["choices"][0]["message"]["content"] == '{"ok":true}'
    assert parsed["choices"][0]["finish_reason"] == "stop"
    assert parsed["usage"] == {"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165}


@pytest.mark.asyncio
async def test_gateway_https_chat_streams_sse_and_sends_enable_thinking_false():
    import json

    import httpx

    from app.services.settings.model_providers import ModelProviderHttpGateway

    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = (
            'data: {"id":"chatcmpl-sf","model":"deepseek-ai/DeepSeek-V4.1-Flash","choices":[{"index":0,"delta":{"content":"{\\"a\\":1}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=body.encode("utf-8"), headers={"Content-Type": "text/event-stream; charset=utf-8"})

    gateway = ModelProviderHttpGateway(resolver=_PipelinePublicResolver(), transport=httpx.MockTransport(respond))
    result = await gateway.chat(
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        model="deepseek-ai/DeepSeek-V4.1-Flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=4096,
        default_thinking_level="off",
    )
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}
    assert seen[0]["enable_thinking"] is False
    assert result["choices"][0]["message"]["content"] == '{"a":1}'
    assert result["usage"]["total_tokens"] == 15


@pytest.mark.asyncio
async def test_gateway_workbuddy_local_reasoning_streams_sse_and_honors_per_purpose_thinking():
    import json

    import httpx

    from app.services.settings.model_providers import ModelProviderHttpGateway

    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = (
            ": heartbeat\n\n"
            'data: {"id":"wb-1","model":"global:deepseek-v4.1-flash","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":4,"total_tokens":24}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=body.encode("utf-8"), headers={"Content-Type": "text/event-stream; charset=utf-8"})

    gateway = ModelProviderHttpGateway(resolver=_PipelinePublicResolver(), transport=httpx.MockTransport(respond))
    result_off = await gateway.chat(
        api_url="http://127.0.0.1:7863/v1",
        api_key="wb-key",
        model="global:deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=128000,
        default_thinking_level="max",
        thinking_level="off",
        supports_reasoning=True,
    )
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}
    assert seen[0]["reasoning_effort"] == "none"
    assert "enable_thinking" not in seen[0]
    assert result_off["choices"][0]["message"]["content"] == '{"ok":true}'

    await gateway.chat(
        api_url="http://127.0.0.1:7863/v1",
        api_key="wb-key",
        model="global:deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=128000,
        default_thinking_level="max",
        thinking_level="medium",
        supports_reasoning=True,
    )
    assert seen[1]["stream"] is True
    assert seen[1]["reasoning_effort"] == "medium"

    await gateway.chat(
        api_url="http://127.0.0.1:7863/v1",
        api_key="wb-key",
        model="global:deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=128000,
        default_thinking_level="max",
        thinking_level="inherit",
        supports_reasoning=True,
    )
    assert seen[2]["reasoning_effort"] == "max"


def test_v6_whole_block_shorthand_expands_canonically_and_assembles():
    from app.services.imports.block_field_assembly import assemble_fields
    from app.services.imports.layout_graphic_semantics import GRAPHIC_SEMANTICS_VERSION
    from app.services.imports.layout_labels_v6 import validate_block_labels_v6
    from app.services.imports.layout_text_semantics import (
        LABEL_CONTRACT_SOURCE_COMPLETE as CONTRACT,
        LABEL_SCHEMA_VERSION_V6 as V6,
    )
    from app.services.imports.mineru_reuse_labels import question_block_roles
    from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

    blocks = _batch1_multi_block_fixture()
    payload = {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q0001", "question_no": "1", "section_key": None, "shared_material_keys": [],
                "blocks": {
                    "question_start": ["p1b0"],
                    "subquestion": ["p1b1"],
                    "answer": ["p1b2"],
                    "solution": ["p1b3", "p1b4"],
                },
                "graphic_bindings": [],
                "text_bindings": [
                    {"block_id": "p1b0", "field": "stem"},
                    {"block_id": "p1b1", "field": "stem"},
                    {"block_id": "p1b2", "field": "answer", "source_prefix": "【参考答案】"},
                    {"block_id": "p1b3", "field": "solution", "source_prefix": "【详解】"},
                    {"block_id": "p1b4", "field": "notes", "notes_role": "solution"},
                ],
            },
            {
                "question_key": "q0002", "question_no": "2", "section_key": None, "shared_material_keys": [],
                "blocks": {"question_start": ["p1b5"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {
                        "block_id": "p1b5",
                        "segments": [
                            {"field": "stem", "source_text": "2. 下列函数不是指数函数的是（ ）"},
                            {"field": "option", "option_label": "A", "source_text": "A. $y=2^{x+1}$", "source_prefix": "A. "},
                            {"field": "option", "option_label": "B", "source_text": "B. $y=3^x$", "source_prefix": "B. "},
                        ],
                    }
                ],
            },
        ],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    labels, _, _, error = validate_block_labels_v6(payload, blocks, label_contract_version=CONTRACT)
    assert error is None
    assert labels["p1b1"]["text_segments"] == [{"field": "stem", "source_text": "( 1 ) 试判断函数 $f(x)$ 的单调性."}]
    assert labels["p1b2"]["text_segments"] == [
        {"field": "answer", "source_text": "【参考答案】$(0, +\\infty)$", "source_prefix": "【参考答案】"}
    ]
    assert labels["p1b4"]["text_segments"] == [
        {"field": "notes", "source_text": "【标注】【知识点】指数函数值域", "notes_role": "solution"}
    ]

    parts = [{"part_id": "pt1", "page_no": 1, "role": "question", "block_ids": ["p1b0", "p1b1", "p1b2", "p1b3", "p1b4"], "rect": [0, 0, 320, 300]}]
    rows = question_block_roles({"question_key": "q0001", "parts": parts}, parts, labels, {})
    bundle = {
        "question_key": "q0001", "bundle_hash": "a" * 64,
        "block_role_version": BLOCK_FIELDS_VERSION,
        "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "block_roles": rows, "parts": parts, "figure_assets": [],
    }
    content = {
        "version": BLOCK_FIELDS_VERSION, "bundle_hash": "a" * 64,
        "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "blocks": [{**row, "page_no": 1, "part_role": "question", "markdown": blocks[i]["binding_text"], "spans": []} for i, row in enumerate(rows)],
        "issues": [], "figure_sources": [],
    }
    assembled = assemble_fields(bundle, content)
    assert "( 1 ) 试判断函数 $f(x)$ 的单调性." in assembled["stem_markdown"]
    assert assembled["answer"] == "$(0, +\\infty)$"
    assert assembled["solution"] == "因为 $2^x > 0$，所以值域为 $(0, +\\infty)$。"
    assert assembled["notes_text"] == "【标注】【知识点】指数函数值域"


def test_v6_payload_omits_duplicate_text_and_appends_correction_after_blocks():
    import json

    from app.services.imports.stages import layout

    blocks = _batch1_multi_block_fixture()
    base = layout._label_blocks_payload(blocks, max_chars=100000, text_bindings=True)
    parsed = json.loads(base)
    assert all("binding_text" in row and "text" not in row for row in parsed["blocks"])

    feedback = {"code": "LABELS_INVALID", "issues": [{"code": "TEXT_SOURCE_COVERAGE_INVALID", "count": 1}]}
    with_fb = layout._label_request_text(blocks, max_chars=100000, text_bindings=True, feedback=feedback)
    assert with_fb.startswith(base[:-1] + ',"label_correction":')
    assert json.loads(with_fb)["label_correction"]["action"] == "correct_and_reemit_full_document"


def test_diagnostics_preserve_safe_fixed_reason_codes_without_leaking_text():
    import json

    from app.services.imports.layout_label_diagnostics import label_result_diagnostics
    from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6 as V6

    blocks = _batch1_multi_block_fixture()
    bad = {
        "schema_version": V6,
        "questions": [{
            "question_key": "q0001", "question_no": "1", "section_key": None, "shared_material_keys": [],
            "blocks": {"question_start": ["p1b0"], "solution": ["p1b4"]},
            "graphic_bindings": [],
            "text_bindings": [
                {"block_id": "p1b0", "field": "stem"},
                {"block_id": "p1b4", "field": "notes"},
            ],
        }],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    diag = label_result_diagnostics(bad, blocks, valid=False)
    issue = next(i for i in diag["issues"] if i["code"] == "TEXT_SOURCE_COVERAGE_INVALID")
    assert issue["count"] == 1
    assert issue["examples"][0]["block_id"] == "p1b4"
    assert issue["examples"][0]["reason"] == "notes_role_missing"
    assert "知识点" not in json.dumps(diag, ensure_ascii=False)


def test_targeted_patch_repairs_single_broken_question_without_reemitting_document(monkeypatch):
    from types import SimpleNamespace

    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6 as V6
    from app.services.imports.stages import layout

    blocks = _batch1_multi_block_fixture()
    first_payload = {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q0001", "question_no": "1", "section_key": None, "shared_material_keys": [],
                "blocks": {"question_start": ["p1b0"], "subquestion": ["p1b1"], "answer": ["p1b2"], "solution": ["p1b3", "p1b4"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {"block_id": "p1b0", "field": "stem"},
                    {"block_id": "p1b1", "field": "stem"},
                    {"block_id": "p1b2", "field": "answer", "source_prefix": "【参考答案】"},
                    {"block_id": "p1b3", "field": "solution", "source_prefix": "【详解】"},
                    {"block_id": "p1b4", "field": "notes", "notes_role": "solution"},
                ],
            },
            {
                "question_key": "q0002", "question_no": "2", "section_key": None, "shared_material_keys": [],
                "blocks": {"question_start": ["p1b5"], "option": ["p1b5"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {
                        "block_id": "p1b5",
                        "segments": [
                            {"field": "stem", "source_text": "2. 下列函数不是指数函数的是（ ）"},
                            {"field": "option", "option_label": "A", "source_text": "A. $y=2^{x+1}$", "source_prefix": "A. "},
                            {"field": "option", "option_label": "B", "source_text": "B. $y=3^x$", "source_prefix": "B. "},
                        ],
                    }
                ],
            },
        ],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    patch_reply = {"p1b5": {"keep_role": "question_start"}}
    chat_calls = []

    async def fake_chat(model, instruction, content, *, reject_duplicate_keys=False, label_call=False):
        chat_calls.append({"instruction": instruction, "content": content})
        return first_payload if len(chat_calls) == 1 else patch_reply

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *a, **k: {
        "ok": True, "blocks": blocks, "diagnostics": [], "pages": [{"page_no": 1}],
        "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash",
        "source_artifact_id": "artifact", "coordinate_space": "mineru-page-points-3.4.4",
        "coordinate_transform_version": "mineru-display-space-v1", "page_count": 1, "parser": {},
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *a, **k: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snap, *, purpose, images: SimpleNamespace(images=images, max_input_chars=100000))
    monkeypatch.setattr(layout, "_reference_pages", lambda *a, **k: [b"png-1"])
    monkeypatch.setattr(layout, "_chat", fake_chat)
    monkeypatch.setattr(layout, "_record_label_diagnostic", lambda *a, **k: None)

    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": mineru_layout_config(), "layout_binding": {"id": "b"}},
    }
    manifest = layout._locate_mineru(None, attempt, b"pdf")
    assert manifest is not None
    assert len(manifest["questions"]) == 2
    assert len(chat_calls) == 2
    assert isinstance(chat_calls[1]["content"], str)
    assert "p1b5" in chat_calls[1]["content"]
    assert "p1b0" not in chat_calls[1]["content"]


def test_ai_review_concurrency_runs_in_parallel_and_aborts_on_superseded(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace

    from app.services.imports import ai_review
    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "4")
    assert ai_review._ai_review_max_concurrency() == 4
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "99")
    assert ai_review._ai_review_max_concurrency() == 16

    class DummyDb:
        def rollback(self):
            pass

    main_thread = threading.current_thread()
    active = 0
    peak = 0
    lock = threading.Lock()
    cids = tuple(uuid.uuid4() for _ in range(4))
    run = ai_review._Run(
        job_id=uuid.uuid4(), token="tok", owner="own", executor="exe",
        config_fingerprint="cfg", source_fingerprint="src",
        binding={"request_parameters": {"max_attempts": 2, "retry_delay_seconds": 0}},
        candidate_ids=cids,
    )

    def claim_on_main(db, r, cid):
        assert threading.current_thread() is main_thread
        return SimpleNamespace(candidate_id=cid, blockers=[])

    def prepare_on_main(db, r, claim, *, injected):
        assert threading.current_thread() is main_thread
        return {"bundle": {"problems": []}, "messages": []}, SimpleNamespace()

    def reserve_on_main(db, r, claim):
        assert threading.current_thread() is main_thread
        return 1, uuid.uuid4()

    def save_on_main(db, r, claim, req, decision, attempts, *, post_repair_verification=None):
        assert threading.current_thread() is main_thread

    def note_on_main(db, r, claim, attempt, *, retry):
        assert threading.current_thread() is main_thread

    def slow_network(r, model, req, logical_id):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        return "{}"

    monkeypatch.setattr(ai_review, "_claim_candidate", claim_on_main)
    monkeypatch.setattr(ai_review, "_prepare", prepare_on_main)
    monkeypatch.setattr(ai_review, "_reserve", reserve_on_main)
    monkeypatch.setattr(ai_review, "_note_attempt", note_on_main)
    monkeypatch.setattr(ai_review, "_save", save_on_main)
    monkeypatch.setattr(ai_review, "evaluate_response", lambda raw, req, blockers: SimpleNamespace(status="passed"))
    monkeypatch.setattr(ai_review, "_network_review", slow_network)
    ai_review._run_candidates_concurrently(DummyDb(), run, concurrency=4)
    assert peak >= 2

    claimed = []

    def fail_on_second(db, r, cid):
        claimed.append(cid)
        if cid == cids[1]:
            raise ImportStageSuperseded("STALE", "cancelled", retryable=False)
        return SimpleNamespace(candidate_id=cid, blockers=[])

    monkeypatch.setattr(ai_review, "_claim_candidate", fail_on_second)
    with pytest.raises(ImportStageSuperseded):
        ai_review._run_candidates_concurrently(DummyDb(), run, concurrency=2)
    assert len(claimed) == 2


def test_sqlalchemy_echo_decoupled_from_debug():
    from app.config import Settings

    s = Settings.model_construct(DEBUG=True, SQLALCHEMY_ECHO=False)
    assert s.DEBUG is True
    assert s.SQLALCHEMY_ECHO is False


def test_layout_reference_pages_use_compact_jpeg_and_correct_mime():
    import pymupdf

    from app.services.imports.question_crops import (
        render_layout_reference_page,
        render_page_preview,
    )
    from app.services.imports.stages.layout import _layout_content, _reference_pages

    with pymupdf.open() as doc:
        for i in range(1, 3):
            page = doc.new_page(width=595, height=842)
            for row in range(20):
                page.insert_text(
                    (50, 50 + row * 35),
                    f"Page {i} Line {row}: Solve 2^x + 4^x = 6 and find domain of f(x).",
                    fontsize=12,
                )
        pdf = doc.tobytes()
    png_page = render_page_preview(pdf, 1)
    jpg_page = render_layout_reference_page(pdf, 1)
    assert png_page.startswith(b"\x89PNG")
    assert jpg_page.startswith(b"\xff\xd8\xff")

    refs = _reference_pages(pdf)
    assert len(refs) == 2
    assert all(img.startswith(b"\xff\xd8\xff") for img in refs)

    content_jpg = _layout_content(refs)
    jpg_urls = [item["image_url"]["url"] for item in content_jpg if item["type"] == "image_url"]
    assert len(jpg_urls) == 2
    assert all(url.startswith("data:image/jpeg;base64,") for url in jpg_urls)

    content_png = _layout_content([png_page])
    png_urls = [item["image_url"]["url"] for item in content_png if item["type"] == "image_url"]
    assert png_urls[0].startswith("data:image/png;base64,")


def test_reprocess_plan_relocate_only_allowed_for_mineru_region():
    from app.services.imports.recognition import (
        PIPELINE_LEGACY,
        PIPELINE_MINERU_REGION,
        PIPELINE_ZJW_QUESTION,
    )
    from app.services.imports.reprocessing import reprocess_plan
    from app.utils.errors import BusinessError

    plan = reprocess_plan({"pipeline_version": PIPELINE_MINERU_REGION}, None, "relocate", source_provider="local_upload")
    assert plan == {"pipeline_version": PIPELINE_MINERU_REGION}

    with pytest.raises(BusinessError):
        reprocess_plan({"pipeline_version": PIPELINE_LEGACY}, None, "relocate", source_provider="local_upload")

    with pytest.raises(BusinessError):
        reprocess_plan(
            {"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "annotated", "source_url": "https://zujuan.xkw.com/123.html"},
            None,
            "relocate",
            source_provider="zjw",
        )


def test_ai_review_parse_and_semantic_failures_preserve_diagnostic_without_leaking_public_message():
    import json

    from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, parse_response
    from app.services.imports.ai_review_transcription_v6 import SYSTEM_PROMPT, TRANSCRIPTION_V6_SCHEMA

    digest = "a" * 64
    req = {
        "candidate_id": str(uuid.uuid4()),
        "bundle_hash": digest,
        "input_content_hash": "b" * 64,
        "response_schema": TRANSCRIPTION_V6_SCHEMA,
        "source_context": {"pipeline_version": "mineru-region-v1", "source_edition": None},
        "candidate": {
            "question_type": "fill_blank",
            "stem_text": "求 $2^x$ 的值。",
            "options_json": None,
            "answer_text": "1",
            "solution_text": "解析正文【标注】指数函数",
            "notes_text": None,
            "formulas": ["2^x"],
            "figures": [],
        },
        "bundle": {
            "question_key": "q0001",
            "parts": [{"part_id": "p1", "role": "stem", "page_no": 1, "rect": [0, 0, 100, 100], "image_sha256": digest}],
            "figure_assets": [],
            "answer_state": "selected",
            "solution_state": "selected",
            "answer_in_source": True,
            "solution_in_source": True,
            "problems": [],
        },
        "images": [{"image_id": "part:p1", "role": "stem", "sha256": digest, "mime_type": "image/png", "data": b"png"}],
        "model": {"purpose": "question_review", "model_name": "test"},
    }
    assert "needs_correction" in SYSTEM_PROMPT and "field_checks" in SYSTEM_PROMPT
    assert "notes_text" in SYSTEM_PROMPT and "resolved_by" in SYSTEM_PROMPT

    bad_enum = {
        "schema_version": TRANSCRIPTION_V6_SCHEMA,
        "candidate_id": req["candidate_id"],
        "bundle_hash": req["bundle_hash"],
        "input_content_hash": req["input_content_hash"],
        "inspected_image_ids": ["part:p1"],
        "content_checks": {"source_completeness": "complete", "transcription": "needs_correction", "figure_correspondence": "not_applicable"},
        "source_content": {"answer": "present", "solution": "present", "notes": "absent"},
        "field_checks": {
            "stem_text": "needs_correction",
            "options_json": "not_applicable",
            "answer_text": "ok",
            "solution_text": "ok",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "ok",
        },
        "corrections": [],
        "unresolved": [],
        "source_conflicts": [],
        "issues": [],
        "solution_regeneration": None,
    }
    with pytest.raises(ReviewFailure) as exc_info:
        parse_response(json.dumps(bad_enum), response_schema=TRANSCRIPTION_V6_SCHEMA)
    assert exc_info.value.code == "ai_review_invalid_response"
    assert exc_info.value.message == "AI 审核返回格式不完整或无效，请人工核对"
    assert exc_info.value.diagnostic and "field_checks.stem_text" in exc_info.value.diagnostic

    bad_notes = {
        **bad_enum,
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "ok",
            "solution_text": "ok",
            "figures": "not_applicable",
            "notes_text": "ok",
            "formulas": "ok",
        },
        "source_content": {"answer": "present", "solution": "present", "notes": "present"},
        "content_checks": {"source_completeness": "complete", "transcription": "consistent", "figure_correspondence": "not_applicable"},
    }
    with pytest.raises(ReviewFailure) as sem_exc:
        evaluate_response(bad_notes, req, blockers=[])
    assert sem_exc.value.code == "ai_review_invalid_response"
    assert sem_exc.value.message == "AI 图文审核返回存在遗漏或矛盾，请人工核对"
    assert sem_exc.value.diagnostic and "notes_text" in sem_exc.value.diagnostic and "missing" in sem_exc.value.diagnostic


def test_encode_review_image_for_llm_compresses_large_png_without_mutating_original():
    import hashlib

    import pymupdf

    from app.services.imports.ai_review_materials import _encode_image_for_llm

    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=400)
        for idx in range(25):
            page.insert_text((36, 20 + idx * 14), f"Question {idx + 1}: f(x) = 2^(x^2 - mx + 4) > (1/2)^x")
        png_bytes = page.get_pixmap(dpi=150, alpha=False).tobytes("png")
    sha = hashlib.sha256(png_bytes).hexdigest()
    image = {"image_id": "part:p1", "role": "stem", "sha256": sha, "mime_type": "image/png", "data": png_bytes}

    encoded_mime, encoded_bytes = _encode_image_for_llm(image)
    assert encoded_mime == "image/jpeg"
    assert encoded_bytes.startswith(b"\xff\xd8\xff")
    assert len(encoded_bytes) < len(png_bytes)
    assert image["mime_type"] == "image/png"
    assert hashlib.sha256(image["data"]).hexdigest() == sha

    tiny = {"image_id": "part:tiny", "role": "stem", "sha256": "0" * 64, "mime_type": "image/png", "data": b"\x89PNG\r\n\x1a\n" + b"0" * 20}
    assert _encode_image_for_llm(tiny) == ("image/png", tiny["data"])

    with pymupdf.open() as doc:
        strip_page = doc.new_page(width=600, height=70)
        for idx in range(5):
            strip_page.insert_text((10, 12 + idx * 12), f"A_bar + B_bar = 1 - P(A cap B) #{idx}")
        strip_png = strip_page.get_pixmap(dpi=150, alpha=False).tobytes("png")
    strip_img = {
        "image_id": "part:strip", "role": "stem",
        "sha256": hashlib.sha256(strip_png).hexdigest(),
        "mime_type": "image/png", "data": strip_png,
    }
    assert _encode_image_for_llm(strip_img) == ("image/png", strip_png)


def test_encode_review_image_for_llm_flattens_small_and_large_transparent_pngs_on_white():
    import hashlib

    import pymupdf

    from app.services.imports.ai_review_materials import _encode_image_for_llm

    small_samples = bytearray(152 * 137 * 4)
    small_samples[0:4] = b"\x00\x00\x00\xff"
    small_samples[4:8] = b"\x00\x00\x00\x80"
    small_rgba = pymupdf.Pixmap(pymupdf.csRGB, 152, 137, bytes(small_samples), True).tobytes("png")
    assert len(small_rgba) < 32 * 1024
    small_sha = hashlib.sha256(small_rgba).hexdigest()
    small_img = {
        "image_id": "figure:q0002-f0011",
        "role": "figure:stem",
        "sha256": small_sha,
        "mime_type": "image/png",
        "data": small_rgba,
    }
    small_mime, small_encoded = _encode_image_for_llm(small_img)
    assert small_mime == "image/png"
    small_pix = pymupdf.Pixmap(small_encoded)
    assert not small_pix.alpha
    assert small_pix.pixel(0, 0) == (0, 0, 0)
    assert small_pix.pixel(1, 0) == (126, 126, 126)
    assert small_pix.pixel(2, 0) == (255, 255, 255)
    assert small_img["data"] is small_rgba
    assert hashlib.sha256(small_img["data"]).hexdigest() == small_sha

    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=360)
        for idx in range(20):
            page.insert_text((24, 20 + idx * 15), f"Transparent overlay line {idx + 1}: sin(x)^2 + cos(x)^2 = 1")
        opaque_src = page.get_pixmap(dpi=150, alpha=False)
    rgba_buf = bytearray(opaque_src.width * opaque_src.height * 4)
    src_bytes = opaque_src.samples
    for i in range(0, len(src_bytes), 3):
        r, g, b = src_bytes[i], src_bytes[i + 1], src_bytes[i + 2]
        out = (i // 3) * 4
        if r > 245 and g > 245 and b > 245:
            rgba_buf[out:out + 4] = b"\x00\x00\x00\x00"
        else:
            rgba_buf[out:out + 4] = bytes((r, g, b, 255))
    large_rgba = pymupdf.Pixmap(
        pymupdf.csRGB, opaque_src.width, opaque_src.height, bytes(rgba_buf), True,
    ).tobytes("png")
    assert len(large_rgba) >= 32 * 1024
    large_img = {
        "image_id": "figure:large-alpha",
        "role": "figure:stem",
        "sha256": hashlib.sha256(large_rgba).hexdigest(),
        "mime_type": "image/png",
        "data": large_rgba,
    }
    large_mime, large_encoded = _encode_image_for_llm(large_img)
    assert large_mime in {"image/jpeg", "image/png"}
    large_pix = pymupdf.Pixmap(large_encoded)
    assert not large_pix.alpha
    assert large_pix.pixel(0, 0)[0] > 245 and large_pix.pixel(0, 0)[1] > 245 and large_pix.pixel(0, 0)[2] > 245


def test_ai_review_default_concurrency_is_ten(monkeypatch):
    from app.services.imports.ai_review import _ai_review_max_concurrency

    monkeypatch.delenv("AI_REVIEW_MAX_CONCURRENCY", raising=False)
    assert _ai_review_max_concurrency() == 10


@pytest.mark.parametrize("override,expected", [(" 12 ", 12), ("17", 16), ("0", 1), ("invalid", 10), (" ", 10)])
def test_ai_review_concurrency_environment_override(monkeypatch, override, expected):
    from app.services.imports.ai_review import _ai_review_max_concurrency

    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", override)
    assert _ai_review_max_concurrency() == expected


def test_ai_review_dispatch_weight_counts_delivered_visual_material():
    from types import SimpleNamespace

    from app.services.imports.ai_review import _review_dispatch_weight

    candidate = SimpleNamespace(split_evidence={"question_key": "q1"}, stem_text="已知 x", options_json=None,
                                formulas=None, figures=[])

    def zjw_weight(*kinds):
        bundle = {"parts": [{"part_id": "stem"}], "figure_assets": [{"kind": kind} for kind in kinds]}
        return _review_dispatch_weight(candidate, {"q1": {"bundle": bundle}})

    assert zjw_weight("formula_asset", "formula_asset") == zjw_weight() < zjw_weight("content_asset") < zjw_weight(
        "content_asset", "unknown",
    )
    candidate.split_evidence = {"materials": {"image_sha256": ["one"]}, "figure_refs": []}
    single_part_weight = _review_dispatch_weight(candidate, {})
    candidate.split_evidence["materials"]["image_sha256"].append("two")
    assert _review_dispatch_weight(candidate, {}) > single_part_weight


def test_targeted_patch_plan_reports_issue_count_for_cascade_convergence():
    from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6
    from app.services.imports.stages.layout import _build_targeted_patch_plan

    leaves = [{"id": f"b{i}", "page_no": 1, "kind": "text", "rect": [0, i * 10, 100, i * 10 + 9], "text": f"t{i}"} for i in range(1, 8)]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "blocks": {"question_start": ["b1"], "question_body": ["b2", "b3", "b4", "b5", "b6", "b7"]},
                "graphic_bindings": [],
                "text_bindings": [],
            }
        ],
        "shared_materials": [],
    }
    plan1 = _build_targeted_patch_plan(
        payload,
        leaves,
        {"issues": [{"code": "TEXT_BINDING_MISSING", "count": 3, "block_ids": ["b2", "b3", "b4"]}]},
    )
    plan2 = _build_targeted_patch_plan(
        payload,
        leaves,
        {"issues": [{"code": "TEXT_BINDING_MISSING", "count": 1, "block_ids": ["b4"]}]},
    )
    assert plan1 is not None and plan2 is not None
    assert plan1["issue_count"] == 3
    assert plan2["issue_count"] == 1
    assert plan2["issue_count"] < plan1["issue_count"]
