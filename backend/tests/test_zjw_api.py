"""API tests for ZJW import orchestration and trace queries."""

from pathlib import Path
import uuid

import pytest
from sqlalchemy import func, select

from app.api.zjw import get_zjw_import_orchestrator
from app.config import settings
from app.models.ocr_block import BlockType, OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import ProcessingTask, TaskStatus
from app.models.question_draft import QuestionDraft
from app.models.zjw_import_url_input import ZjwImportUrlInput
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.schemas.zjw import ZjwBrowserPayloadImportRequest, ZjwUrlImportRequest
from app.services.files.stage_state import mark_mineru_external_call_started
from app.services.zjw.collector import CollectorInputReport, CollectorReport
from app.services.zjw.draft_builder import build_question_drafts_for_split_run
from app.services.zjw.import_orchestrator import ZjwImportOrchestrator
from app.services.zjw.paper_renderer import PaperRenderScriptReport
from app.services.zjw.paper_rule_splitter import persist_rule_split_result, split_pure_paper_questions
from app.utils.errors import ErrorCode, http_status_for


class FakeCollectorRunner:
    allow_fast_delay = True

    def __init__(self, html_by_url: dict[str, str], discovered_by_url: dict[str, list[str]] | None = None):
        self.html_by_url = html_by_url
        self.discovered_by_url = discovered_by_url or {}

    def collect_url(self, *, url: str, limit: int, delay_ms: int, output_dir: Path, report_path: Path):
        output_dir.mkdir(parents=True, exist_ok=True)
        if url in self.discovered_by_url:
            return CollectorReport(
                source="fake_collector",
                network_access=False,
                inputs=[
                    CollectorInputReport(
                        submitted_url=url,
                        page_type="list",
                        status="discovered",
                        discovered_urls=self.discovered_by_url[url][:limit],
                    )
                ],
                saved_files=[],
                raw={},
            )

        html = self.html_by_url[url]
        html_path = output_dir / "detail.html"
        html_path.write_text(html, encoding="utf-8")
        return CollectorReport(
            source="fake_collector",
            network_access=False,
            inputs=[
                CollectorInputReport(
                    submitted_url=url,
                    page_type="detail",
                    status="discovered",
                    discovered_urls=[url],
                    raw={"raw_html_path": str(html_path)},
                )
            ],
            saved_files=[str(html_path)],
            raw={},
        )


class FakePaperRunner:
    def render_pdf(self, *, html_path, pdf_path, viewport):
        pdf_path.write_bytes(
            _minimal_pdf_bytes().replace(
                b"\n%%EOF\n",
                f"\n% fake-render {uuid.uuid4()}\n%%EOF\n".encode("utf-8"),
            )
        )
        return PaperRenderScriptReport(page_count=1, raw={"fake": True})


class FakePreviewRunner:
    def render_png(self, *, html_path, png_path):
        png_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return {"fake": True}


class FakeDispatcher:
    def delay(self, file_id: str, task_id: str):
        class Result:
            id = "zjw-api-fake-dispatch"

        return Result()


@pytest.mark.asyncio
async def test_url_import_api_default_dispatch_commits_before_queueing(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    orchestrator = ZjwImportOrchestrator(
        collector_runner=FakeCollectorRunner({detail_url: _paper_html(question_count=1)}),
        paper_runner=FakePaperRunner(),
        preview_runner=FakePreviewRunner(),
    )
    _override_orchestrator(orchestrator)
    dispatched: list[tuple[str, str]] = []

    from app.tasks.parse_tasks import dispatch_import_pipeline

    def fake_delay(file_id: str, task_id: str):
        dispatched.append((file_id, task_id))

        class Result:
            id = "post-commit-dispatch"

        return Result()

    monkeypatch.setattr(dispatch_import_pipeline, "delay", fake_delay)

    resp = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )

    assert resp.status_code == 202
    assert len(dispatched) == 1
    task = (
        await db_session.execute(select(ProcessingTask).where(ProcessingTask.id == uuid.UUID(dispatched[0][1])))
    ).scalar_one()
    assert task.celery_task_id == "post-commit-dispatch"


@pytest.mark.asyncio
async def test_url_import_api_handles_list_discovery_rejected_rows_and_mock_pipeline(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    list_url = "https://zujuan.xkw.com/gzsx/shijuan/"
    orchestrator = _fake_orchestrator(
        tmp_path,
        html_by_url={detail_url: _paper_html(question_count=2)},
        discovered_by_url={list_url: [detail_url]},
    )
    _override_orchestrator(orchestrator)

    resp = await client.post(
        "/api/v1/zjw/imports/urls",
        json=ZjwUrlImportRequest(
            urls=[list_url, "函数试卷"],
            delay_ms=1,
            limit_per_page=5,
            batch_name="API URL 导入",
        ).model_dump(),
    )

    assert resp.status_code == 202
    body = resp.json()
    assert body["input_count"] == 3
    assert body["rejected_input_count"] == 1
    assert body["discovered_detail_url_count"] == 1
    assert body["paper_count"] == 1
    assert body["question_count"] == 2
    assert body["mineru_call_budget"]["planned_calls"] == 1
    assert body["mineru_call_budget"]["actual_calls"] == 1

    batch_resp = await client.get(body["polling_url"])
    assert batch_resp.status_code == 200
    batch = batch_resp.json()
    assert batch["summary"]["draft_created_count"] == 2
    assert any(item["status"] == "rejected" for item in batch["url_inputs"])
    assert any(item["parent_input_id"] for item in batch["url_inputs"])

    draft_count = (
        await db_session.execute(
            select(func.count(QuestionDraft.id))
            .join(ZjwQuestionDraftLink, ZjwQuestionDraftLink.draft_id == QuestionDraft.id)
            .join(ZjwSourceQuestion, ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id)
            .where(ZjwSourceQuestion.import_batch_id == uuid.UUID(body["batch_id"]))
        )
    ).scalar_one()
    assert draft_count == 2


@pytest.mark.asyncio
async def test_zjw_batch_summary_counts_failed_question_links(
    client,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    orchestrator = _fake_orchestrator(
        tmp_path,
        html_by_url={detail_url: _paper_html(question_count=2)},
        after_bridge_hook=_mock_mineru_and_split_with_one_failed_link,
    )
    _override_orchestrator(orchestrator)

    resp = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )

    assert resp.status_code == 202
    batch = await client.get(resp.json()["polling_url"])
    assert batch.status_code == 200
    summary = batch.json()["summary"]
    assert summary["draft_created_count"] == 1
    assert summary["failed_question_count"] == 1


@pytest.mark.asyncio
async def test_zjw_paper_detail_lists_failed_questions_in_source_order(
    client,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    orchestrator = _fake_orchestrator(
        tmp_path,
        html_by_url={detail_url: _paper_html(question_count=3)},
        after_bridge_hook=_mock_mineru_and_split_with_two_failed_links,
    )
    _override_orchestrator(orchestrator)

    resp = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )
    assert resp.status_code == 202
    paper_id = resp.json()["paper_id"]

    detail = await client.get(f"/api/v1/zjw/papers/{paper_id}")

    assert detail.status_code == 200
    failed_questions = detail.json()["failed_questions"]
    assert [row["source_order"] for row in failed_questions] == [1, 3]
    assert [row["question_no"] for row in failed_questions] == ["1", "3"]
    assert {row["error_code"] for row in failed_questions} == {"ZJW_DRAFT_EMPTY_SLICE"}
    assert {row["error_message"] for row in failed_questions} == {"empty markdown slice"}
    assert {row["source_url"] for row in failed_questions} == {detail_url}


@pytest.mark.asyncio
async def test_zjw_paper_detail_returns_empty_failed_questions_without_failures(
    client,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    orchestrator = _fake_orchestrator(
        tmp_path,
        html_by_url={detail_url: _paper_html(question_count=1)},
    )
    _override_orchestrator(orchestrator)

    resp = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )
    assert resp.status_code == 202
    paper_id = resp.json()["paper_id"]

    detail = await client.get(f"/api/v1/zjw/papers/{paper_id}")

    assert detail.status_code == 200
    assert detail.json()["failed_questions"] == []


@pytest.mark.asyncio
async def test_zjw_batch_detail_marks_terminal_failed_task_as_failed(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    orchestrator = ZjwImportOrchestrator(
        collector_runner=FakeCollectorRunner({detail_url: _paper_html(question_count=1)}),
        paper_runner=FakePaperRunner(),
        preview_runner=FakePreviewRunner(),
        dispatcher_task=FakeDispatcher(),
    )
    _override_orchestrator(orchestrator)

    created = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )
    assert created.status_code == 202
    body = created.json()
    assert body["status"] == "running"

    initial_batch = await client.get(body["polling_url"])
    task_id = initial_batch.json()["papers"][0]["task_id"]
    task = await db_session.get(ProcessingTask, uuid.UUID(task_id))
    assert task is not None
    task.status = TaskStatus.failed
    stages = dict(task.stages or {})
    mineru_stage = dict(stages.get("mineru") or {})
    mineru_stage["status"] = TaskStatus.failed.value
    stages["mineru"] = mineru_stage
    task.stages = stages
    task.error_code = "MINERU_FAILED"
    task.error_message = "MinerU token is not configured"
    await db_session.flush()

    batch = await client.get(body["polling_url"])

    assert batch.status_code == 200
    batch_body = batch.json()
    assert batch_body["status"] == "failed"
    assert batch_body["summary"]["failed_paper_count"] == 1
    assert batch_body["summary"]["running_count"] == 0
    assert batch_body["summary"]["failed_count"] >= 1
    assert batch_body["mineru_call_budget"]["actual_calls"] == 0


@pytest.mark.asyncio
async def test_browser_payload_api_uses_questions_array_and_exposes_preview(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    orchestrator = _fake_orchestrator(tmp_path)
    _override_orchestrator(orchestrator)
    source_url = _unique_detail_url()

    resp = await client.post(
        "/api/v1/zjw/imports/browser-payload",
        json=ZjwBrowserPayloadImportRequest(
            source_url=source_url,
            title="浏览器 payload 试卷",
            paper_html='<article class="zjw-question" data-no="99"><p>重复题块</p></article>',
            questions=[
                {
                    "question_no": "1",
                    "question_type_source": "单选题",
                    "content_html": "<p>1. 权威题干</p>",
                    "answer_html": "<p>A</p>",
                    "solution_html": "<p>解析</p>",
                    "difficulty_coefficient": 0.85,
                    "knowledge_points": ["集合"],
                }
            ],
        ).model_dump(),
    )

    assert resp.status_code == 202
    body = resp.json()
    assert body["paper_count"] == 1
    assert body["question_count"] == 1

    questions = (
        await db_session.execute(select(ZjwSourceQuestion).where(ZjwSourceQuestion.source_url == source_url))
    ).scalars().all()
    assert len(questions) == 1
    assert questions[0].raw_text == "1. 权威题干"

    detail_resp = await client.get(f"/api/v1/zjw/questions/{questions[0].id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["metadata"]["difficulty_hint"] == "基础"
    assert detail["task"]["paper_status"] == "draft_created"
    assert detail["task"]["processing_task_id"]
    assert detail["task"]["task_status"] == "queued"
    assert detail["split"]["status"] == "succeeded"
    assert detail["split"]["split_strategy"] == "rule"
    preview_url = detail["preview"]["preview_png_url"]
    preview_resp = await client.get(preview_url)
    assert preview_resp.status_code == 200
    assert preview_resp.content.startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_url_import_api_skips_duplicate_detail_without_refresh(
    client,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    detail_url = _unique_detail_url()
    orchestrator = _fake_orchestrator(
        tmp_path,
        html_by_url={detail_url: _paper_html(question_count=1)},
    )
    _override_orchestrator(orchestrator)

    first = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )
    second = await client.post(
        "/api/v1/zjw/imports/urls",
        json={"urls": [detail_url], "input_mode": "manual_single", "delay_ms": 1},
    )

    assert first.status_code == 202
    assert second.status_code == 202
    first_body = first.json()
    second_body = second.json()
    assert first_body["question_count"] == 1
    assert second_body["question_count"] == 0
    assert second_body["status"] == "skipped"
    assert second_body["mineru_call_budget"]["planned_calls"] == 0

    batch = await client.get(second_body["polling_url"])
    assert batch.status_code == 200
    batch_body = batch.json()
    assert batch_body["status"] == "skipped"
    assert batch_body["summary"]["draft_created_count"] == 0
    assert batch_body["url_inputs"][0]["status"] == "skipped"
    assert second_body["paper_id"] == first_body["paper_id"]
    assert batch_body["papers"][0]["paper_id"] == first_body["paper_id"]


@pytest.mark.asyncio
async def test_browser_payload_duplicate_without_refresh_keeps_batch_evidence_only(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    orchestrator = _fake_orchestrator(tmp_path)
    _override_orchestrator(orchestrator)
    source_url = _unique_detail_url()
    payload = {
        "source_url": source_url,
        "questions": [{"question_no": "1", "content_html": "<p>1. 题干</p>"}],
    }

    first = await client.post("/api/v1/zjw/imports/browser-payload", json=payload)
    second = await client.post("/api/v1/zjw/imports/browser-payload", json=payload)

    assert first.status_code == 202
    assert second.status_code == 202
    second_body = second.json()
    assert second_body["question_count"] == 0
    assert second_body["status"] == "skipped"
    assert second_body["mineru_call_budget"]["planned_calls"] == 0

    inputs = (
        await db_session.execute(
            select(ZjwImportUrlInput).where(
                ZjwImportUrlInput.import_batch_id == uuid.UUID(second_body["batch_id"])
            )
        )
    ).scalars().all()
    assert len(inputs) == 1
    assert inputs[0].status == "skipped"
    assert inputs[0].source_paper_id == uuid.UUID(second_body["paper_id"])
    batch = await client.get(second_body["polling_url"])
    assert batch.status_code == 200
    assert batch.json()["summary"]["draft_created_count"] == 0


@pytest.mark.asyncio
async def test_browser_payload_refresh_creates_new_source_version(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    orchestrator = _fake_orchestrator(tmp_path)
    _override_orchestrator(orchestrator)
    source_url = _unique_detail_url()

    first = await client.post(
        "/api/v1/zjw/imports/browser-payload",
        json={
            "source_url": source_url,
            "questions": [{"question_no": "1", "content_html": "<p>1. 第一版题干</p>"}],
        },
    )
    second = await client.post(
        "/api/v1/zjw/imports/browser-payload",
        json={
            "source_url": source_url,
            "refresh": True,
            "questions": [{"question_no": "1", "content_html": "<p>1. 第二版题干</p>"}],
        },
    )

    assert first.status_code == 202
    assert second.status_code == 202
    questions = (
        await db_session.execute(
            select(ZjwSourceQuestion)
            .where(ZjwSourceQuestion.source_url == source_url)
            .order_by(ZjwSourceQuestion.source_version)
        )
    ).scalars().all()
    assert [question.source_version for question in questions] == [1, 2]
    assert questions[0].is_current is False
    assert questions[1].is_current is True
    assert "第二版题干" in (questions[1].raw_text or "")
    assert second.json()["question_count"] == 1


@pytest.mark.asyncio
async def test_question_retry_draft_does_not_create_mineru_task(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    orchestrator = _fake_orchestrator(tmp_path)
    _override_orchestrator(orchestrator)
    source_url = _unique_detail_url()
    created = await client.post(
        "/api/v1/zjw/imports/browser-payload",
        json={
            "source_url": source_url,
            "questions": [{"question_no": "1", "content_html": "<p>1. 题干</p>"}],
        },
    )
    assert created.status_code == 202
    source_question = (
        await db_session.execute(select(ZjwSourceQuestion).where(ZjwSourceQuestion.source_url == source_url))
    ).scalars().one()
    task_count_before = (
        await db_session.execute(select(func.count(ProcessingTask.id)))
    ).scalar_one()

    retry = await client.post(
        f"/api/v1/zjw/questions/{source_question.id}/retry",
        json={"retry_from": "draft"},
    )

    assert retry.status_code == 202
    assert retry.json()["source_question_id"] == str(source_question.id)
    task_count_after = (
        await db_session.execute(select(func.count(ProcessingTask.id)))
    ).scalar_one()
    assert task_count_after == task_count_before


@pytest.mark.asyncio
async def test_zjw_retry_api_rejects_refresh_semantics(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    orchestrator = _fake_orchestrator(tmp_path)
    _override_orchestrator(orchestrator)
    source_url = _unique_detail_url()
    created = await client.post(
        "/api/v1/zjw/imports/browser-payload",
        json={
            "source_url": source_url,
            "questions": [{"question_no": "1", "content_html": "<p>1. 题干</p>"}],
        },
    )
    paper_id = created.json()["paper_id"]

    resp = await client.post(
        f"/api/v1/zjw/papers/{paper_id}/retry",
        json={"retry_from": "split", "refresh": True},
    )

    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_zjw_error_codes_have_http_mapping():
    assert http_status_for(ErrorCode.UNSUPPORTED_SPLIT_STRATEGY) == 422
    assert http_status_for(ErrorCode.ZJW_COLLECT_FAILED) == 500
    assert http_status_for(ErrorCode.ZJW_MINERU_FAILED) == 503


def _override_orchestrator(orchestrator: ZjwImportOrchestrator) -> None:
    from app.main import app

    app.dependency_overrides[get_zjw_import_orchestrator] = lambda: orchestrator


def _fake_orchestrator(
    tmp_path: Path,
    *,
    html_by_url: dict[str, str] | None = None,
    discovered_by_url: dict[str, list[str]] | None = None,
    after_bridge_hook=None,
) -> ZjwImportOrchestrator:
    return ZjwImportOrchestrator(
        collector_runner=FakeCollectorRunner(html_by_url or {}, discovered_by_url),
        paper_runner=FakePaperRunner(),
        preview_runner=FakePreviewRunner(),
        dispatcher_task=FakeDispatcher(),
        after_bridge_hook=after_bridge_hook or _mock_mineru_and_split,
    )


async def _mock_mineru_and_split(db_session, paper, render, bridge_result):
    await _mock_mineru_split_and_build(db_session, paper, render, bridge_result, empty_source_orders=set())


async def _mock_mineru_and_split_with_one_failed_link(db_session, paper, render, bridge_result):
    await _mock_mineru_split_and_build(db_session, paper, render, bridge_result, empty_source_orders={1})


async def _mock_mineru_and_split_with_two_failed_links(db_session, paper, render, bridge_result):
    await _mock_mineru_split_and_build(db_session, paper, render, bridge_result, empty_source_orders={1, 3})


async def _mock_mineru_split_and_build(db_session, paper, render, bridge_result, *, empty_source_orders):
    questions = (
        await db_session.execute(
            select(ZjwSourceQuestion)
            .where(
                ZjwSourceQuestion.paper_id == paper.id,
                ZjwSourceQuestion.source_version == render.source_version,
            )
            .order_by(ZjwSourceQuestion.source_order)
        )
    ).scalars().all()
    full_markdown = "\n\n".join(
        f"{question.question_no_norm or question.source_order}. {question.raw_text or '题干'}"
        for question in questions
    )
    mineru_dir = settings.STORAGE_ROOT / str(bridge_result.file.id) / "mineru_output"
    mineru_dir.mkdir(parents=True, exist_ok=True)
    (mineru_dir / "full.md").write_text(full_markdown, encoding="utf-8")
    stages = dict(bridge_result.task.stages or {})
    mineru_stage = dict(stages.get("mineru") or {})
    mineru_stage["status"] = "succeeded"
    mineru_stage["progress"] = 1.0
    stages["mineru"] = mineru_stage
    bridge_result.task.stages = mark_mineru_external_call_started(stages, batch_id="zjw-api-mock-batch")
    db_session.add(
        ParsedPage(
            file_id=bridge_result.file.id,
            page_no=1,
            raw_markdown=full_markdown,
        )
    )
    db_session.add_all(
        [
            OcrBlock(
                file_id=bridge_result.file.id,
                page_no=1,
                block_type=BlockType.text,
                text=f"{question.question_no_norm or question.source_order}. {question.raw_text}",
                markdown_text=f"{question.question_no_norm or question.source_order}. {question.raw_text}",
                reading_order=question.source_order,
            )
            for question in questions
        ]
    )
    await db_session.flush()
    split_result = split_pure_paper_questions(
        source_questions=questions,
        full_markdown=full_markdown,
        ocr_blocks=[],
    )
    split_run = await persist_rule_split_result(
        db_session,
        tenant_id=paper.tenant_id,
        paper_id=paper.id,
        import_batch_id=render.import_batch_id,
        origin_input_id=render.origin_input_id,
        source_version=render.source_version,
        render=render,
        processing_task_id=bridge_result.task.id,
        full_markdown=full_markdown,
        result=split_result,
        split_report_path=settings.STORAGE_ROOT / "zjw-api-split-report.json",
    )
    if empty_source_orders:
        links = (
            await db_session.execute(
                select(ZjwQuestionDraftLink)
                .join(ZjwSourceQuestion, ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id)
                .where(
                    ZjwQuestionDraftLink.split_run_id == split_run.id,
                    ZjwSourceQuestion.source_order.in_(empty_source_orders),
                )
            )
        ).scalars().all()
        for link in links:
            link.markdown_span_json = {"start": 0, "end": 0}
        await db_session.flush()
    await build_question_drafts_for_split_run(
        db_session,
        tenant_id=paper.tenant_id,
        split_run_id=split_run.id,
    )


def _paper_html(*, question_count: int) -> str:
    questions = "\n".join(
        f"""
        <article class="zjw-question" data-no="{index}" data-type="单选题">
          <p>{index}. 第 {index} 题题干</p>
          <div class="answer"><p>A</p></div>
          <div class="solution"><p>解析 {index}</p></div>
        </article>
        """
        for index in range(1, question_count + 1)
    )
    return f"""<!doctype html>
    <html><head><title>API 试卷</title></head>
    <body><main class="zjw-paper"><h1>API 试卷</h1>{questions}</main></body></html>
    """


def _unique_detail_url() -> str:
    number = 900_000_000 + (uuid.uuid4().int % 99_999_999)
    return f"https://zujuan.xkw.com/gzsx/shijuan/{number}p1.html"


def _minimal_pdf_bytes() -> bytes:
    chunks = [
        b"%PDF-1.4\n",
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>\nendobj\n",
    ]
    offsets = []
    cursor = 0
    for chunk in chunks:
        offsets.append(cursor)
        cursor += len(chunk)
    xref_start = cursor
    xref = [b"xref\n0 4\n", b"0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    trailer = b"trailer\n<< /Root 1 0 R /Size 4 >>\nstartxref\n" + str(xref_start).encode()
    return b"".join(chunks + xref + [trailer, b"\n%%EOF\n"])
