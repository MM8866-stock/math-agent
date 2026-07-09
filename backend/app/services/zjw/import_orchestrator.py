"""组卷网导入 API 的服务层编排。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import logging
from pathlib import Path
import subprocess
from typing import Any, Protocol
import uuid

import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File
from app.models.import_batch import ImportBatch
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import ProcessingTask, TaskStatus
from app.models.zjw_import_url_input import ZjwImportUrlInput
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_paper import ZjwSourcePaper
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun
from app.schemas.zjw import (
    ZjwBatchDetailResponse,
    ZjwBatchSummaryInfo,
    ZjwBrowserPayloadImportRequest,
    ZjwFailedQuestionInfo,
    ZjwImportAcceptedResponse,
    ZjwMinerUCallBudgetInfo,
    ZjwPaperDetailResponse,
    ZjwPaperSummary,
    ZjwQuestionRetryRequest,
    ZjwRetryResponse,
    ZjwSourceQuestionDetailResponse,
    ZjwUrlImportRequest,
    ZjwUrlInputInfo,
)
from app.services.files.import_control import create_retry_task, mark_dispatch_failed
from app.services.zjw.collector import CollectorReport, load_collector_report
from app.services.zjw.draft_builder import build_question_drafts_for_split_run
from app.services.zjw.file_bridge import (
    FileBridgeResult,
    bridge_render_to_file_and_task,
    compute_batch_mineru_call_budget,
)
from app.services.zjw.paper_renderer import (
    PaperRenderRunner,
    ZjwPaperRenderError,
    ZjwPlaywrightPaperRunner,
    render_parsed_paper,
)
from app.services.zjw.paper_rule_splitter import persist_rule_split_result, split_pure_paper_questions
from app.services.zjw.parser import PARSER_VERSION, ParsedPaper, parse_zjw_html
from app.services.zjw.payload_adapter import (
    BrowserPayloadError,
    adapt_browser_payload,
)
from app.services.zjw.previewer import (
    QuestionPreviewRunner,
    ZjwPlaywrightPreviewRunner,
    generate_question_preview,
)
from app.services.zjw.script_runtime import zjw_script_path
from app.services.zjw.source_question_records import (
    SourceQuestionArtifactPaths,
    build_source_question_record,
)
from app.services.zjw.source_question_versions import prepare_next_source_question_version
from app.services.zjw.storage_paths import ZjwArtifactPaths
from app.services.zjw.url_input_service import (
    SourcePaperResolution,
    create_collector_detail_input,
    create_submitted_url_input,
    link_or_create_source_paper,
    mark_url_input_blocked,
)
from app.utils.errors import BusinessError, ErrorCode


logger = logging.getLogger(__name__)


AfterBridgeHook = Callable[
    [AsyncSession, ZjwSourcePaper, ZjwPaperRender, FileBridgeResult],
    Awaitable[None],
]


class CollectorRunner(Protocol):
    """真实 collector 或测试 fake 的边界。"""

    allow_fast_delay: bool

    def collect_url(
        self,
        *,
        url: str,
        limit: int,
        delay_ms: int,
        output_dir: Path,
        report_path: Path,
    ) -> CollectorReport:
        """采集一个 URL 并返回标准报告。"""


@dataclass(frozen=True)
class ZjwPlaywrightCollectorRunner:
    """运行显式 Node Playwright collector 脚本。"""

    script_path: Path = zjw_script_path("collector.mjs")
    cwd: Path = Path(".")
    allow_fast_delay: bool = False

    def collect_url(
        self,
        *,
        url: str,
        limit: int,
        delay_ms: int,
        output_dir: Path,
        report_path: Path,
    ) -> CollectorReport:
        output_dir.mkdir(parents=True, exist_ok=True)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            "node",
            str(self.script_path),
            "--url",
            url,
            "--limit",
            str(limit),
            "--delay-ms",
            str(delay_ms),
            "--output-dir",
            str(output_dir),
            "--report",
            str(report_path),
        ]
        try:
            subprocess.run(
                command,
                cwd=self.cwd,
                check=True,
                text=True,
                capture_output=True,
                timeout=180,
            )
        except subprocess.CalledProcessError as exc:
            raise BusinessError(
                ErrorCode.ZJW_COLLECT_FAILED,
                "组卷网采集脚本执行失败",
                details={"stderr": exc.stderr, "stdout": exc.stdout},
            ) from exc
        return load_collector_report(report_path)


@dataclass
class ZjwImportOrchestrator:
    """组卷网 URL/payload 导入编排服务。"""

    collector_runner: CollectorRunner = ZjwPlaywrightCollectorRunner()
    paper_runner: PaperRenderRunner = ZjwPlaywrightPaperRunner()
    preview_runner: QuestionPreviewRunner = ZjwPlaywrightPreviewRunner()
    artifact_paths: ZjwArtifactPaths | None = None
    dispatcher_task: object | None = None
    after_bridge_hook: AfterBridgeHook | None = None

    async def submit_url_import(
        self,
        db: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        request: ZjwUrlImportRequest,
    ) -> ZjwImportAcceptedResponse:
        """创建 URL 导入批次并处理每条 URL 输入。"""

        urls = _clean_urls(request.urls)
        self._validate_url_request(request, urls=urls)
        batch = _new_batch(
            tenant_id=tenant_id,
            user_id=user_id,
            name=request.batch_name or _default_batch_name("组卷网 URL 导入"),
        )
        db.add(batch)
        await db.flush()

        for submitted_url in urls:
            url_input = await create_submitted_url_input(
                db,
                tenant_id=tenant_id,
                user_id=user_id,
                import_batch_id=batch.id,
                submitted_url=submitted_url,
                input_mode=request.input_mode,
            )
            if url_input.status == "rejected":
                continue
            if url_input.page_type == "detail":
                await self._process_detail_input(
                    db,
                    url_input=url_input,
                    request=request,
                    title=None,
                )
                continue
            if url_input.page_type == "list":
                await self._process_list_input(db, url_input=url_input, request=request)

        await db.flush()
        detail = await get_zjw_batch_detail(db, tenant_id=tenant_id, batch_id=batch.id)
        return _accepted_response_from_detail(detail)

    async def submit_browser_payload(
        self,
        db: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        request: ZjwBrowserPayloadImportRequest,
    ) -> ZjwImportAcceptedResponse:
        """创建浏览器 payload 导入批次并进入同一来源链路。"""

        try:
            adapted = adapt_browser_payload(request.model_dump())
        except BrowserPayloadError as exc:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
        _validate_document_strategy(adapted.document_type, adapted.split_strategy)

        batch = _new_batch(
            tenant_id=tenant_id,
            user_id=user_id,
            name=request.batch_name or _default_batch_name("组卷网浏览器导入"),
        )
        db.add(batch)
        await db.flush()
        url_input = await create_submitted_url_input(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            import_batch_id=batch.id,
            submitted_url=adapted.source_url,
            input_mode="browser_payload",
            browser_payload=True,
        )
        resolution = await link_or_create_source_paper(
            db,
            url_input=url_input,
            title=adapted.title or request.title,
            subject=request.subject,
            stage=request.stage,
            grade=request.grade,
            document_type=adapted.document_type,
            split_strategy=adapted.split_strategy,
            refresh=request.refresh,
        )
        if resolution.skipped_duplicate:
            await db.flush()
            detail = await get_zjw_batch_detail(db, tenant_id=tenant_id, batch_id=batch.id)
            response = _accepted_response_from_detail(detail)
            response.input_id = url_input.id
            response.paper_id = resolution.paper.id
            return response

        source_version = await _version_for_resolution(
            db,
            tenant_id=tenant_id,
            paper_id=resolution.paper.id,
            resolution=resolution,
        )
        await self._process_parsed_html(
            db,
            paper=resolution.paper,
            url_input=url_input,
            source_version=source_version,
            html=adapted.html,
            title=adapted.title,
            subject=request.subject,
            stage=request.stage,
            grade=request.grade,
            document_type=adapted.document_type,
            split_strategy=adapted.split_strategy,
        )
        await db.flush()
        detail = await get_zjw_batch_detail(db, tenant_id=tenant_id, batch_id=batch.id)
        response = _accepted_response_from_detail(detail)
        response.input_id = url_input.id
        response.paper_id = resolution.paper.id
        return response

    async def retry_paper(
        self,
        db: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        paper_id: uuid.UUID,
        request,
    ) -> ZjwRetryResponse:
        """按试卷粒度重试当前来源版本，不执行 refresh。"""

        if getattr(request, "refresh", None) is not None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "重试接口不接受 refresh 语义")
        retry_from = (request.retry_from or "").strip()
        if retry_from not in {"collect", "render", "mineru", "split"}:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "不支持的试卷重试阶段")
        paper = await _get_paper_or_404(db, tenant_id=tenant_id, paper_id=paper_id)
        if request.document_type or request.split_strategy:
            document_type = request.document_type or paper.document_type
            split_strategy = request.split_strategy or paper.split_strategy
            _validate_document_strategy(document_type, split_strategy)
            paper.document_type = document_type
            paper.split_strategy = split_strategy

        if retry_from in {"mineru", "split"}:
            render = await _latest_render(db, tenant_id=tenant_id, paper_id=paper.id)
            if render is None or render.file_id is None:
                raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "当前试卷还没有可重试的整卷文件")
            file_rec = await db.get(File, render.file_id)
            if file_rec is None or file_rec.tenant_id != tenant_id:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "试卷文件不存在")
            task = await create_retry_task(
                db,
                file_rec,
                retry_from_raw=retry_from,
                target_step_raw=None,
            )
            render.processing_task_id = task.id
            return ZjwRetryResponse(
                ok=True,
                retry_from=retry_from,
                paper_id=paper.id,
                task_id=task.id,
                polling_url=f"/api/v1/tasks/{task.id}",
                message="已创建试卷级重试任务",
            )

        if retry_from == "render":
            await self._rerender_current_version(db, paper=paper)
            return ZjwRetryResponse(
                ok=True,
                retry_from=retry_from,
                paper_id=paper.id,
                message="已重建当前来源版本的整卷渲染",
            )

        await self._retry_collect_current_version(db, paper=paper)
        return ZjwRetryResponse(
            ok=True,
            retry_from=retry_from,
            paper_id=paper.id,
            message="已重新采集当前失败来源版本",
        )

    async def retry_question(
        self,
        db: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        source_question_id: uuid.UUID,
        request: ZjwQuestionRetryRequest,
    ) -> ZjwRetryResponse:
        """按来源题粒度重试切题匹配、草稿构建或分类。"""

        if request.refresh is not None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目重试接口不接受 refresh 语义")
        retry_from = (request.retry_from or "").strip()
        if retry_from not in {"split_match", "draft", "classify"}:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "不支持的题目重试阶段")
        source_question = await _get_source_question_or_404(
            db,
            tenant_id=tenant_id,
            source_question_id=source_question_id,
        )
        if retry_from == "classify":
            link = await _active_or_latest_link(db, tenant_id=tenant_id, source_question_id=source_question.id)
            if link is None or link.draft_id is None:
                raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "当前来源题还没有可分类草稿")
            file_rec = await db.get(File, link.file_id)
            if file_rec is None:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目文件不存在")
            task = await create_retry_task(
                db,
                file_rec,
                retry_from_raw="classify",
                target_step_raw="classify",
            )
            return ZjwRetryResponse(
                ok=True,
                retry_from=retry_from,
                paper_id=source_question.paper_id,
                source_question_id=source_question.id,
                task_id=task.id,
                polling_url=f"/api/v1/tasks/{task.id}",
                message="已创建题目分类重试任务",
            )

        if retry_from == "split_match":
            split_run = await self._split_single_source_question(db, source_question=source_question)
        else:
            link = await _active_or_latest_link(db, tenant_id=tenant_id, source_question_id=source_question.id)
            if link is None:
                split_run = await self._split_single_source_question(db, source_question=source_question)
            else:
                link.status = "active"
                link.draft_id = None
                split_run = await db.get(ZjwSplitRun, link.split_run_id)
                if split_run is None:
                    raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目切题运行不存在")

        result = await build_question_drafts_for_split_run(
            db,
            tenant_id=tenant_id,
            split_run_id=split_run.id,
        )
        return ZjwRetryResponse(
            ok=bool(result.drafts),
            retry_from=retry_from,
            paper_id=source_question.paper_id,
            source_question_id=source_question.id,
            message="已重建题目草稿" if result.drafts else "题目草稿重建失败",
        )

    async def _process_list_input(
        self,
        db: AsyncSession,
        *,
        url_input: ZjwImportUrlInput,
        request: ZjwUrlImportRequest,
    ) -> None:
        report = self._collect(url_input.normalized_url or url_input.submitted_url, request=request)
        item = _report_item_for_url(report, url_input.normalized_url or url_input.submitted_url)
        if item and item.status == "blocked":
            await mark_url_input_blocked(
                db,
                url_input=url_input,
                blocked_reason=item.blocked_reason or "access_limited",
            )
            return
        if item and item.status == "failed":
            _mark_input_failed(url_input, "ZJW_COLLECT_FAILED", item.error_message or "列表页采集失败")
            return
        discovered = report.discovered_detail_urls[: request.limit_per_page]
        url_input.status = "discovered"
        url_input.report_json = {**(url_input.report_json or {}), "discovered_count": len(discovered)}
        for detail_url in discovered:
            detail_input = await create_collector_detail_input(
                db,
                tenant_id=url_input.tenant_id,
                user_id=url_input.user_id,
                import_batch_id=url_input.import_batch_id,
                parent_input_id=url_input.id,
                discovered_url=detail_url,
            )
            await self._process_detail_input(db, url_input=detail_input, request=request, title=None)

    async def _process_detail_input(
        self,
        db: AsyncSession,
        *,
        url_input: ZjwImportUrlInput,
        request: ZjwUrlImportRequest,
        title: str | None,
    ) -> None:
        resolution = await link_or_create_source_paper(
            db,
            url_input=url_input,
            title=title,
            subject=request.subject,
            stage=request.stage,
            grade=request.grade,
            document_type=request.document_type,
            split_strategy=request.split_strategy,
            refresh=request.refresh,
        )
        if resolution.skipped_duplicate:
            return
        source_version = await _version_for_resolution(
            db,
            tenant_id=url_input.tenant_id,
            paper_id=resolution.paper.id,
            resolution=resolution,
        )
        try:
            report = self._collect(url_input.normalized_url or url_input.submitted_url, request=request)
            item = _report_item_for_url(report, url_input.normalized_url or url_input.submitted_url)
            if item and item.status == "blocked":
                await mark_url_input_blocked(
                    db,
                    url_input=url_input,
                    blocked_reason=item.blocked_reason or "access_limited",
                )
                _mark_paper_failed(
                    resolution.paper,
                    status="blocked",
                    code="ZJW_BLOCKED",
                    message=item.blocked_reason or "access_limited",
                )
                return
            raw_html_path = _raw_html_path_from_report(report)
            if raw_html_path is None:
                raise BusinessError(ErrorCode.ZJW_COLLECT_FAILED, "collector 未返回详情页 HTML")
            html = raw_html_path.read_text(encoding="utf-8")
            await self._process_parsed_html(
                db,
                paper=resolution.paper,
                url_input=url_input,
                source_version=source_version,
                html=html,
                title=title,
                subject=request.subject,
                stage=request.stage,
                grade=request.grade,
                document_type=request.document_type,
                split_strategy=request.split_strategy,
            )
        except BusinessError as exc:
            _mark_input_failed(url_input, exc.code.value, exc.message)
            _mark_paper_failed(resolution.paper, status="failed", code=exc.code.value, message=exc.message)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            _mark_input_failed(url_input, "ZJW_COLLECT_FAILED", message)
            _mark_paper_failed(resolution.paper, status="failed", code="ZJW_COLLECT_FAILED", message=message)

    async def _process_parsed_html(
        self,
        db: AsyncSession,
        *,
        paper: ZjwSourcePaper,
        url_input: ZjwImportUrlInput,
        source_version: int,
        html: str,
        title: str | None,
        subject: str | None,
        stage: str | None,
        grade: str | None,
        document_type: str,
        split_strategy: str,
    ) -> None:
        _validate_document_strategy(document_type, split_strategy)
        paths = self._paths()
        raw_path = paths.paper_raw_html_path(paper.tenant_id, paper.id, source_version)
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(html, encoding="utf-8")
        raw_hash = _sha256_text(html)
        paper.raw_html_path = str(raw_path)
        paper.raw_html_hash = raw_hash
        paper.parser_version = PARSER_VERSION
        paper.last_downloaded_at = datetime.now(timezone.utc)
        paper.status = "downloaded"
        paper.title = title or paper.title
        paper.subject = subject or paper.subject
        paper.stage = stage or paper.stage
        paper.grade = grade or paper.grade
        paper.document_type = document_type
        paper.split_strategy = split_strategy

        parsed = parse_zjw_html(html, source_url=paper.url, source_version=source_version)
        parsed = ParsedPaper(
            title=parsed.title or paper.title,
            source_site=parsed.source_site,
            source_url=parsed.source_url or paper.url,
            document_type=document_type,
            split_strategy=split_strategy,
            parser_version=parsed.parser_version,
            questions=parsed.questions,
            detail_table_rows=parsed.detail_table_rows,
            quality_flags=parsed.quality_flags,
        )
        if not parsed.questions:
            raise BusinessError(ErrorCode.ZJW_PARSE_FAILED, "未解析到可用来源题")

        questions = await self._persist_questions_with_previews(
            db,
            paper=paper,
            url_input=url_input,
            source_version=source_version,
            parsed_paper=parsed,
        )
        paper.question_count = len(questions)
        paper.status = "parsed"
        paper.error_code = None
        paper.error_message = None
        try:
            render = await render_parsed_paper(
                db,
                paper=paper,
                parsed_paper=parsed,
                source_version=source_version,
                import_batch_id=url_input.import_batch_id,
                origin_input_id=url_input.id,
                artifact_paths=paths,
                runner=self.paper_runner,
            )
        except ZjwPaperRenderError as exc:
            raise BusinessError(ErrorCode.ZJW_RENDER_FAILED, str(exc) or "整卷渲染失败") from exc

        result = await bridge_render_to_file_and_task(
            db,
            paper=paper,
            render=render,
            dispatcher_task=self.dispatcher_task,
        )
        if self.dispatcher_task is None:
            await _dispatch_after_commit(db, result)
        if self.after_bridge_hook is not None:
            await self.after_bridge_hook(db, paper, render, result)

    async def _persist_questions_with_previews(
        self,
        db: AsyncSession,
        *,
        paper: ZjwSourcePaper,
        url_input: ZjwImportUrlInput,
        source_version: int,
        parsed_paper: ParsedPaper,
    ) -> list[ZjwSourceQuestion]:
        rows: list[ZjwSourceQuestion] = []
        paths = self._paths()
        for parsed_question in parsed_paper.questions:
            source_question_id = uuid.uuid4()
            artifact_paths = _write_question_artifacts(
                paths,
                tenant_id=paper.tenant_id,
                paper_id=paper.id,
                source_version=source_version,
                source_question_id=source_question_id,
                content_html=parsed_question.content_html,
                answer_html=parsed_question.answer_html,
                solution_html=parsed_question.solution_html,
            )
            row = build_source_question_record(
                tenant_id=paper.tenant_id,
                paper_id=paper.id,
                import_batch_id=url_input.import_batch_id,
                origin_input_id=url_input.id,
                source_site=parsed_paper.source_site,
                question=parsed_question,
                artifact_paths=artifact_paths,
            )
            row.id = source_question_id
            preview_html_path = paths.question_preview_html_path(
                paper.tenant_id,
                paper.id,
                source_version,
                source_question_id,
            )
            preview_png_path = paths.question_preview_png_path(
                paper.tenant_id,
                paper.id,
                source_version,
                source_question_id,
            )
            generate_question_preview(
                source_question=row,
                question_html=parsed_question.content_html,
                preview_html_path=preview_html_path,
                preview_png_path=preview_png_path,
                runner=self.preview_runner,
            )
            rows.append(row)
        db.add_all(rows)
        await db.flush()
        return rows

    async def _rerender_current_version(self, db: AsyncSession, *, paper: ZjwSourcePaper) -> None:
        questions = await _current_questions(db, tenant_id=paper.tenant_id, paper_id=paper.id)
        if not questions:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "当前试卷没有可重渲染的来源题")
        parsed = _parsed_paper_from_questions(paper, questions)
        render = await render_parsed_paper(
            db,
            paper=paper,
            parsed_paper=parsed,
            source_version=questions[0].source_version,
            import_batch_id=questions[0].import_batch_id,
            origin_input_id=questions[0].origin_input_id,
            artifact_paths=self._paths(),
            runner=self.paper_runner,
        )
        result = await bridge_render_to_file_and_task(
            db,
            paper=paper,
            render=render,
            dispatcher_task=self.dispatcher_task,
        )
        if self.dispatcher_task is None:
            await _dispatch_after_commit(db, result)

    async def _retry_collect_current_version(self, db: AsyncSession, *, paper: ZjwSourcePaper) -> None:
        current_count = await db.scalar(
            select(func.count(ZjwSourceQuestion.id)).where(
                ZjwSourceQuestion.tenant_id == paper.tenant_id,
                ZjwSourceQuestion.paper_id == paper.id,
                ZjwSourceQuestion.is_current.is_(True),
            )
        )
        if current_count:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "已成功采集的试卷需通过 refresh 重新获取")
        url_input = await db.get(ZjwImportUrlInput, paper.origin_input_id)
        if url_input is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "来源 URL 输入不存在")
        request = ZjwUrlImportRequest(
            urls=[paper.url],
            input_mode="manual_single",
            delay_ms=5000,
            subject=paper.subject,
            stage=paper.stage,
            grade=paper.grade,
            document_type=paper.document_type,
            split_strategy=paper.split_strategy,
            refresh=False,
        )
        await self._process_detail_input(db, url_input=url_input, request=request, title=paper.title)

    async def _split_single_source_question(
        self,
        db: AsyncSession,
        *,
        source_question: ZjwSourceQuestion,
    ) -> ZjwSplitRun:
        render = await _latest_render(
            db,
            tenant_id=source_question.tenant_id,
            paper_id=source_question.paper_id,
            source_version=source_question.source_version,
        )
        if render is None or render.file_id is None:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "当前来源题没有可复用的整卷 MinerU 结果")
        full_markdown = await _read_full_markdown_async(db, file_id=render.file_id)
        blocks = await _ocr_blocks(db, file_id=render.file_id)
        result = split_pure_paper_questions(
            source_questions=[source_question],
            full_markdown=full_markdown,
            ocr_blocks=blocks,
        )
        split_run = await persist_rule_split_result(
            db,
            tenant_id=source_question.tenant_id,
            paper_id=source_question.paper_id,
            import_batch_id=source_question.import_batch_id,
            origin_input_id=source_question.origin_input_id,
            source_version=source_question.source_version,
            render=render,
            processing_task_id=render.processing_task_id,
            full_markdown=full_markdown,
            result=result,
            split_report_path=None,
        )
        return split_run

    def _collect(self, url: str, *, request: ZjwUrlImportRequest) -> CollectorReport:
        paths = self._paths()
        report_id = uuid.uuid4()
        output_dir = paths.base_dir / "zjw" / "collector" / str(report_id)
        report_path = output_dir / "export-report.json"
        return self.collector_runner.collect_url(
            url=url,
            limit=request.limit_per_page,
            delay_ms=request.delay_ms,
            output_dir=output_dir,
            report_path=report_path,
        )

    def _validate_url_request(self, request: ZjwUrlImportRequest, *, urls: list[str]) -> None:
        if not urls:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "URL 列表不能为空")
        if len(urls) > 20:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "一次最多提交 20 条 URL")
        if request.input_mode not in {"manual_single", "manual_batch"}:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "input_mode 只能是 manual_single/manual_batch")
        if request.input_mode == "manual_single" and len(urls) != 1:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "manual_single 只能提交一个 URL")
        if request.limit_per_page < 1 or request.limit_per_page > 50:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "limit_per_page 必须在 1 到 50 之间")
        if request.delay_ms < 5000 and not getattr(self.collector_runner, "allow_fast_delay", False):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "真实采集 delay_ms 不得低于 5000")
        _validate_document_strategy(request.document_type, request.split_strategy)

    def _paths(self) -> ZjwArtifactPaths:
        return self.artifact_paths or ZjwArtifactPaths.from_settings()


async def get_zjw_batch_detail(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    batch_id: uuid.UUID,
) -> ZjwBatchDetailResponse:
    """读取 ZJW 批次详情、URL 输入、来源试卷和 MinerU 预算。"""

    batch = await db.get(ImportBatch, batch_id)
    if batch is None or batch.tenant_id != tenant_id or batch.source_type != "zjw":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "ZJW import batch not found")
    inputs = await _url_inputs_for_batch(db, tenant_id=tenant_id, batch_id=batch_id)
    papers = await _papers_for_batch(db, tenant_id=tenant_id, batch_id=batch_id, inputs=inputs)
    budget = await compute_batch_mineru_call_budget(db, tenant_id=tenant_id, import_batch_id=batch_id)
    summary = await _batch_summary(db, inputs=inputs, papers=papers, budget=budget)
    return ZjwBatchDetailResponse(
        batch_id=batch.id,
        status=_batch_status(summary),
        name=batch.name,
        summary=summary,
        mineru_call_budget=ZjwMinerUCallBudgetInfo(
            mode=budget.mode,
            planned_calls_known=budget.planned_calls_known,
            planned_calls=budget.planned_calls,
            reused_calls=budget.reused_calls,
            actual_calls=budget.actual_calls,
        ),
        url_inputs=[_url_input_info(row) for row in inputs],
        papers=[await _paper_summary(db, paper) for paper in papers],
    )


async def get_zjw_paper_detail(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> ZjwPaperDetailResponse:
    """读取来源试卷详情。"""

    paper = await _get_paper_or_404(db, tenant_id=tenant_id, paper_id=paper_id)
    inputs = (
        await db.execute(
            select(ZjwImportUrlInput)
            .where(
                ZjwImportUrlInput.tenant_id == tenant_id,
                ZjwImportUrlInput.source_paper_id == paper_id,
            )
            .order_by(ZjwImportUrlInput.created_at)
        )
    ).scalars().all()
    renders = (
        await db.execute(
            select(ZjwPaperRender)
            .where(ZjwPaperRender.tenant_id == tenant_id, ZjwPaperRender.paper_id == paper_id)
            .order_by(ZjwPaperRender.created_at.desc())
        )
    ).scalars().all()
    split_runs = (
        await db.execute(
            select(ZjwSplitRun)
            .where(ZjwSplitRun.tenant_id == tenant_id, ZjwSplitRun.paper_id == paper_id)
            .order_by(ZjwSplitRun.created_at.desc())
        )
    ).scalars().all()
    questions = await _current_questions(db, tenant_id=tenant_id, paper_id=paper_id)
    failed_questions = await _failed_questions_for_paper(db, tenant_id=tenant_id, paper_id=paper_id)
    return ZjwPaperDetailResponse(
        paper=await _paper_summary(db, paper),
        url_inputs=[_url_input_info(row) for row in inputs],
        renders=[_render_dict(row) for row in renders],
        split_runs=[_split_run_dict(row) for row in split_runs],
        questions=[_question_summary_dict(row) for row in questions],
        failed_questions=failed_questions,
    )


async def get_zjw_source_question_detail(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_question_id: uuid.UUID,
) -> ZjwSourceQuestionDetailResponse:
    """读取来源题元数据、预览和切题证据。"""

    source_question = await _get_source_question_or_404(
        db,
        tenant_id=tenant_id,
        source_question_id=source_question_id,
    )
    paper = await _get_paper_or_404(db, tenant_id=tenant_id, paper_id=source_question.paper_id)
    link = await _active_or_latest_link(db, tenant_id=tenant_id, source_question_id=source_question.id)
    split_run = await db.get(ZjwSplitRun, link.split_run_id) if link else None
    task = (
        await db.get(ProcessingTask, split_run.processing_task_id)
        if split_run and split_run.processing_task_id
        else None
    )
    render_id = split_run.render_id if split_run else None
    return ZjwSourceQuestionDetailResponse(
        source_question_id=source_question.id,
        paper={
            "paper_id": paper.id,
            "title": paper.title,
            "url": paper.url,
            "file_id": split_run.file_id if split_run else None,
            "split_run_id": split_run.id if split_run else None,
            "render_id": render_id,
        },
        metadata={
            "source_version": source_question.source_version,
            "is_current": source_question.is_current,
            "question_no": source_question.question_no,
            "question_type_source": source_question.question_type_source,
            "question_type_norm": source_question.question_type_norm,
            "difficulty_coefficient": float(source_question.difficulty_coefficient)
            if source_question.difficulty_coefficient is not None
            else None,
            "difficulty_hint": source_question.difficulty_hint,
            "knowledge_points": source_question.knowledge_points_json,
            "quality_flags": source_question.quality_flags_json,
            "status": source_question.status,
            "error_code": source_question.error_code,
            "error_message": source_question.error_message,
        },
        preview={
            "preview_png_url": f"/api/v1/zjw/assets/questions/{source_question.id}/preview.png"
            if source_question.preview_png_path
            else None,
            "preview_html_available": bool(source_question.preview_html_path),
        },
        task=_task_status_dict(task, paper=paper, split_run=split_run),
        split=_split_status_dict(split_run),
        split_evidence=_split_evidence(link, split_run),
        links={
            "draft_id": link.draft_id if link else None,
            "question_id": link.question_id if link else None,
        },
    )


def preview_png_path_for_question(source_question: ZjwSourceQuestion) -> Path:
    """返回来源题 PNG 预览路径。"""

    if not source_question.preview_png_path:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question preview not found")
    path = Path(source_question.preview_png_path).resolve()
    base = ZjwArtifactPaths.from_settings().base_dir.resolve()
    if base != path and base not in path.parents:
        raise BusinessError(ErrorCode.ACCESS_DENIED, "Question preview path escaped storage root")
    if path.suffix.lower() != ".png" or not path.is_file():
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question preview not found")
    return path


def _clean_urls(urls: Iterable[str]) -> list[str]:
    cleaned = [str(url).strip() for url in urls if str(url).strip()]
    return cleaned


def _new_batch(*, tenant_id: uuid.UUID, user_id: uuid.UUID, name: str) -> ImportBatch:
    return ImportBatch(
        tenant_id=tenant_id,
        user_id=user_id,
        name=name,
        source_type="zjw",
    )


def _default_batch_name(prefix: str) -> str:
    return f"{prefix} {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}"


def _validate_document_strategy(document_type: str, split_strategy: str) -> None:
    if document_type not in {"pure_paper", "handout"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "document_type 只能是 pure_paper 或 handout")
    if document_type == "pure_paper" and split_strategy != "rule":
        raise BusinessError(ErrorCode.UNSUPPORTED_SPLIT_STRATEGY, "pure_paper 只能使用 rule 切题策略")
    if document_type == "handout" and split_strategy not in {"llm", "hybrid", "rule"}:
        raise BusinessError(ErrorCode.UNSUPPORTED_SPLIT_STRATEGY, "handout 切题策略不支持")


async def _version_for_resolution(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    resolution: SourcePaperResolution,
) -> int:
    if resolution.created:
        return 1
    return await prepare_next_source_question_version(db, tenant_id=tenant_id, paper_id=paper_id)


def _report_item_for_url(report: CollectorReport, url: str):
    normalized = url.rstrip("#")
    for item in report.inputs:
        if item.submitted_url == url or item.submitted_url == normalized:
            return item
    return report.inputs[0] if report.inputs else None


def _raw_html_path_from_report(report: CollectorReport) -> Path | None:
    for item in report.inputs:
        raw_path = item.raw.get("raw_html_path")
        if raw_path:
            return Path(str(raw_path))
    if report.saved_files:
        return Path(report.saved_files[0])
    return None


def _write_question_artifacts(
    paths: ZjwArtifactPaths,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    source_version: int,
    source_question_id: uuid.UUID,
    content_html: str,
    answer_html: str | None,
    solution_html: str | None,
) -> SourceQuestionArtifactPaths:
    raw_path = paths.question_raw_html_path(tenant_id, paper_id, source_version, source_question_id)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(content_html, encoding="utf-8")
    answer_path = None
    if answer_html:
        answer_path = paths.question_answer_html_path(
            tenant_id,
            paper_id,
            source_version,
            source_question_id,
        )
        answer_path.write_text(answer_html, encoding="utf-8")
    solution_path = None
    if solution_html:
        solution_path = paths.question_solution_html_path(
            tenant_id,
            paper_id,
            source_version,
            source_question_id,
        )
        solution_path.write_text(solution_html, encoding="utf-8")
    return SourceQuestionArtifactPaths(
        raw_html_path=str(raw_path),
        answer_html_path=str(answer_path) if answer_path else None,
        solution_html_path=str(solution_path) if solution_path else None,
    )


def _mark_input_failed(row: ZjwImportUrlInput, code: str, message: str) -> None:
    row.status = "failed"
    row.error_code = code
    row.error_message = message
    row.report_json = {**(row.report_json or {}), "error_message": message}


def _mark_paper_failed(
    paper: ZjwSourcePaper,
    *,
    status: str,
    code: str,
    message: str,
) -> None:
    paper.status = status
    paper.error_code = code
    paper.error_message = message
    paper.report_json = {**(paper.report_json or {}), "error_message": message}


async def _dispatch_after_commit(db: AsyncSession, result: FileBridgeResult) -> None:
    """提交 File/Task 后再投递 Celery，避免 worker 读不到未提交记录。"""

    if result.dispatched or result.task.celery_task_id:
        return

    file_id = result.file.id
    task_id = result.task.id
    try:
        await db.commit()
        from app.tasks.parse_tasks import dispatch_import_pipeline

        celery_result = dispatch_import_pipeline.delay(str(file_id), str(task_id))
        celery_task_id = getattr(celery_result, "id", None)
        await db.execute(
            sqlalchemy.update(ProcessingTask)
            .where(ProcessingTask.id == task_id)
            .values(celery_task_id=celery_task_id)
        )
        result.task.celery_task_id = celery_task_id
        await db.commit()
    except Exception as exc:
        message = "组卷网解析任务投递失败，请确认 Redis/Celery Worker 可用。"
        logger.exception("Failed to dispatch ZJW parse task %s for file %s", task_id, file_id)
        await mark_dispatch_failed(db, file_id=file_id, task_id=task_id, message=message)
        raise BusinessError(ErrorCode.OCR_SERVICE_UNAVAILABLE, message) from exc


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _get_paper_or_404(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> ZjwSourcePaper:
    paper = await db.get(ZjwSourcePaper, paper_id)
    if paper is None or paper.tenant_id != tenant_id:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "ZJW source paper not found")
    return paper


async def _get_source_question_or_404(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_question_id: uuid.UUID,
) -> ZjwSourceQuestion:
    source_question = await db.get(ZjwSourceQuestion, source_question_id)
    if source_question is None or source_question.tenant_id != tenant_id:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "ZJW source question not found")
    return source_question


async def _url_inputs_for_batch(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    batch_id: uuid.UUID,
) -> list[ZjwImportUrlInput]:
    return list(
        (
            await db.execute(
                select(ZjwImportUrlInput)
                .where(
                    ZjwImportUrlInput.tenant_id == tenant_id,
                    ZjwImportUrlInput.import_batch_id == batch_id,
                )
                .order_by(ZjwImportUrlInput.created_at, ZjwImportUrlInput.id)
            )
        ).scalars()
    )


async def _papers_for_batch(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    batch_id: uuid.UUID,
    inputs: list[ZjwImportUrlInput],
) -> list[ZjwSourcePaper]:
    paper_ids = {row.source_paper_id for row in inputs if row.source_paper_id}
    render_ids = (
        await db.execute(
            select(ZjwPaperRender.paper_id).where(
                ZjwPaperRender.tenant_id == tenant_id,
                ZjwPaperRender.import_batch_id == batch_id,
            )
        )
    ).scalars().all()
    paper_ids.update(render_ids)
    if not paper_ids:
        return []
    return list(
        (
            await db.execute(
                select(ZjwSourcePaper)
                .where(
                    ZjwSourcePaper.tenant_id == tenant_id,
                    ZjwSourcePaper.id.in_(paper_ids),
                )
                .order_by(ZjwSourcePaper.updated_at.desc(), ZjwSourcePaper.id)
            )
        ).scalars()
    )


async def _batch_summary(
    db: AsyncSession,
    *,
    inputs: list[ZjwImportUrlInput],
    papers: list[ZjwSourcePaper],
    budget,
) -> ZjwBatchSummaryInfo:
    paper_ids = [paper.id for paper in papers]
    batch_ids = {row.import_batch_id for row in inputs}
    question_count = 0
    draft_count = 0
    failed_question_count = 0
    split_warning_count = 0
    failed_statuses = {"failed", "blocked"}
    active_paper_statuses = {"pending", "downloaded", "parsed", "rendered"}
    failed_paper_ids: set[uuid.UUID] = set()
    running_paper_ids: set[uuid.UUID] = set()
    if paper_ids:
        question_count = (
            await db.scalar(
                select(func.count(ZjwSourceQuestion.id)).where(
                    ZjwSourceQuestion.paper_id.in_(paper_ids),
                    ZjwSourceQuestion.import_batch_id.in_(batch_ids),
                )
            )
        ) or 0
        draft_count = (
            await db.scalar(
                select(func.count(ZjwQuestionDraftLink.draft_id)).where(
                    ZjwQuestionDraftLink.draft_id.is_not(None),
                    ZjwQuestionDraftLink.source_question_id.in_(
                        select(ZjwSourceQuestion.id).where(
                            ZjwSourceQuestion.paper_id.in_(paper_ids),
                            ZjwSourceQuestion.import_batch_id.in_(batch_ids),
                        )
                    ),
                )
            )
        ) or 0
        failed_question_count = (
            await db.scalar(
                select(func.count(ZjwQuestionDraftLink.id)).where(
                    ZjwQuestionDraftLink.status == "failed",
                    ZjwQuestionDraftLink.source_question_id.in_(
                        select(ZjwSourceQuestion.id).where(
                            ZjwSourceQuestion.paper_id.in_(paper_ids),
                            ZjwSourceQuestion.import_batch_id.in_(batch_ids),
                        )
                    ),
                )
            )
        ) or 0
        split_warning_count = (
            await db.scalar(
                select(func.coalesce(func.sum(ZjwSplitRun.low_confidence_count), 0)).where(
                    ZjwSplitRun.paper_id.in_(paper_ids),
                    ZjwSplitRun.import_batch_id.in_(batch_ids),
                )
            )
        ) or 0
        render_result = await db.execute(
            select(ZjwPaperRender).where(
                ZjwPaperRender.paper_id.in_(paper_ids),
                ZjwPaperRender.import_batch_id.in_(batch_ids),
            )
        )
        renders = list(render_result.scalars())
        for render in renders:
            if render.status in failed_statuses:
                failed_paper_ids.add(render.paper_id)
            if render.status in active_paper_statuses:
                running_paper_ids.add(render.paper_id)
        task_ids = [render.processing_task_id for render in renders if render.processing_task_id]
        if task_ids:
            task_result = await db.execute(
                select(ProcessingTask).where(
                    ProcessingTask.id.in_(task_ids),
                    ProcessingTask.tenant_id.in_({paper.tenant_id for paper in papers}),
                )
            )
            task_by_id = {task.id: task for task in task_result.scalars()}
            for render in renders:
                task = task_by_id.get(render.processing_task_id)
                if task is None:
                    continue
                if task.status in {TaskStatus.queued, TaskStatus.running}:
                    running_paper_ids.add(render.paper_id)
                    failed_paper_ids.discard(render.paper_id)
                elif task.status in {TaskStatus.failed, TaskStatus.canceled}:
                    failed_paper_ids.add(render.paper_id)
                    running_paper_ids.discard(render.paper_id)
                else:
                    running_paper_ids.discard(render.paper_id)
    for paper in papers:
        if paper.status in failed_statuses and paper.import_batch_id in batch_ids:
            failed_paper_ids.add(paper.id)
            running_paper_ids.discard(paper.id)
        elif paper.status in active_paper_statuses and paper.id not in failed_paper_ids:
            running_paper_ids.add(paper.id)
    return ZjwBatchSummaryInfo(
        input_count=len(inputs),
        accepted_input_count=sum(1 for row in inputs if row.status not in {"rejected"}),
        rejected_input_count=sum(1 for row in inputs if row.status == "rejected"),
        discovered_detail_url_count=sum(1 for row in inputs if row.input_kind == "collector_detail_url"),
        paper_count=len(papers),
        question_count=int(question_count),
        planned_mineru_call_count=budget.planned_calls,
        actual_mineru_call_count=budget.actual_calls,
        reused_mineru_result_count=budget.reused_calls,
        draft_created_count=int(draft_count),
        failed_question_count=int(failed_question_count),
        split_warning_count=int(split_warning_count),
        failed_count=sum(1 for row in inputs if row.status in failed_statuses)
        + len(failed_paper_ids),
        failed_paper_count=len(failed_paper_ids),
        running_count=len(running_paper_ids),
        skipped_count=sum(1 for row in inputs if row.status == "skipped"),
    )


def _batch_status(summary: ZjwBatchSummaryInfo) -> str:
    if summary.input_count and summary.rejected_input_count == summary.input_count:
        return "failed"
    if summary.accepted_input_count and summary.skipped_count == summary.accepted_input_count:
        return "skipped"
    if summary.draft_created_count:
        return "partial_failed" if summary.failed_count else "draft_created"
    if summary.running_count:
        return "running"
    if summary.failed_count:
        return "partial_failed" if summary.paper_count > summary.failed_paper_count else "failed"
    if summary.paper_count:
        return "running"
    return "accepted"


def _url_input_info(row: ZjwImportUrlInput) -> ZjwUrlInputInfo:
    return ZjwUrlInputInfo(
        input_id=row.id,
        parent_input_id=row.parent_input_id,
        input_kind=row.input_kind,
        page_type=row.page_type,
        input_mode=row.input_mode,
        submitted_url=row.submitted_url,
        normalized_url=row.normalized_url,
        status=row.status,
        source_paper_id=row.source_paper_id,
        error_code=row.error_code,
        error_message=row.error_message,
        report=row.report_json or {},
        created_at=row.created_at,
    )


async def _paper_summary(db: AsyncSession, paper: ZjwSourcePaper) -> ZjwPaperSummary:
    render = await _latest_render(db, tenant_id=paper.tenant_id, paper_id=paper.id)
    split_run = await _latest_split_run(db, tenant_id=paper.tenant_id, paper_id=paper.id)
    return ZjwPaperSummary(
        paper_id=paper.id,
        title=paper.title,
        url=paper.url,
        status=paper.status,
        document_type=paper.document_type,
        split_strategy=paper.split_strategy,
        source_version=render.source_version if render else None,
        question_count=paper.question_count,
        draft_count=paper.draft_count,
        file_id=render.file_id if render else None,
        task_id=render.processing_task_id if render else None,
        render_id=render.id if render else None,
        split_run_id=split_run.id if split_run else None,
        error_code=paper.error_code,
        error_message=paper.error_message,
        updated_at=paper.updated_at,
    )


async def _latest_render(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    source_version: int | None = None,
) -> ZjwPaperRender | None:
    conditions = [
        ZjwPaperRender.tenant_id == tenant_id,
        ZjwPaperRender.paper_id == paper_id,
    ]
    if source_version is not None:
        conditions.append(ZjwPaperRender.source_version == source_version)
    return (
        await db.execute(
            select(ZjwPaperRender)
            .where(*conditions)
            .order_by(ZjwPaperRender.created_at.desc(), ZjwPaperRender.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _latest_split_run(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> ZjwSplitRun | None:
    return (
        await db.execute(
            select(ZjwSplitRun)
            .where(ZjwSplitRun.tenant_id == tenant_id, ZjwSplitRun.paper_id == paper_id)
            .order_by(ZjwSplitRun.created_at.desc(), ZjwSplitRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _current_questions(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> list[ZjwSourceQuestion]:
    return list(
        (
            await db.execute(
                select(ZjwSourceQuestion)
                .where(
                    ZjwSourceQuestion.tenant_id == tenant_id,
                    ZjwSourceQuestion.paper_id == paper_id,
                    ZjwSourceQuestion.is_current.is_(True),
                )
                .order_by(ZjwSourceQuestion.source_order)
            )
        ).scalars()
    )


async def _failed_questions_for_paper(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> list[ZjwFailedQuestionInfo]:
    rows = (
        await db.execute(
            select(ZjwQuestionDraftLink, ZjwSourceQuestion)
            .join(ZjwSourceQuestion, ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id)
            .where(
                ZjwQuestionDraftLink.tenant_id == tenant_id,
                ZjwQuestionDraftLink.status == "failed",
                ZjwSourceQuestion.tenant_id == tenant_id,
                ZjwSourceQuestion.paper_id == paper_id,
                ZjwSourceQuestion.is_current.is_(True),
            )
            .order_by(ZjwSourceQuestion.source_order, ZjwQuestionDraftLink.created_at, ZjwQuestionDraftLink.id)
        )
    ).all()
    return [
        ZjwFailedQuestionInfo(
            source_question_id=source_question.id,
            source_order=source_question.source_order,
            question_no=source_question.question_no,
            error_code=link.error_code,
            error_message=link.error_message,
            source_url=source_question.source_url,
        )
        for link, source_question in rows
    ]


def _render_dict(row: ZjwPaperRender) -> dict[str, Any]:
    return {
        "render_id": row.id,
        "source_version": row.source_version,
        "file_id": row.file_id,
        "task_id": row.processing_task_id,
        "pdf_path": row.pdf_path,
        "pdf_hash": row.pdf_hash,
        "status": row.status,
        "error_code": row.error_code,
        "created_at": row.created_at,
    }


def _split_run_dict(row: ZjwSplitRun) -> dict[str, Any]:
    return {
        "split_run_id": row.id,
        "source_version": row.source_version,
        "render_id": row.render_id,
        "file_id": row.file_id,
        "task_id": row.processing_task_id,
        "document_type": row.document_type,
        "split_strategy": row.split_strategy,
        "rule_version": row.rule_version,
        "question_count_expected": row.question_count_expected,
        "question_count_matched": row.question_count_matched,
        "low_confidence_count": row.low_confidence_count,
        "status": row.status,
        "error_code": row.error_code,
        "created_at": row.created_at,
    }


def _question_summary_dict(row: ZjwSourceQuestion) -> dict[str, Any]:
    return {
        "source_question_id": row.id,
        "source_version": row.source_version,
        "is_current": row.is_current,
        "source_order": row.source_order,
        "question_no": row.question_no,
        "question_type_norm": row.question_type_norm,
        "difficulty_hint": row.difficulty_hint,
        "status": row.status,
        "draft_id": row.current_draft_id,
        "question_id": row.current_question_id,
        "error_code": row.error_code,
    }


async def _active_or_latest_link(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_question_id: uuid.UUID,
) -> ZjwQuestionDraftLink | None:
    active = (
        await db.execute(
            select(ZjwQuestionDraftLink)
            .where(
                ZjwQuestionDraftLink.tenant_id == tenant_id,
                ZjwQuestionDraftLink.source_question_id == source_question_id,
                ZjwQuestionDraftLink.status == "active",
            )
            .order_by(ZjwQuestionDraftLink.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if active:
        return active
    return (
        await db.execute(
            select(ZjwQuestionDraftLink)
            .where(
                ZjwQuestionDraftLink.tenant_id == tenant_id,
                ZjwQuestionDraftLink.source_question_id == source_question_id,
            )
            .order_by(ZjwQuestionDraftLink.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _split_evidence(
    link: ZjwQuestionDraftLink | None,
    split_run: ZjwSplitRun | None,
) -> dict[str, Any] | None:
    if link is None or split_run is None:
        return None
    evidence = link.split_evidence_json or {}
    return {
        "strategy": split_run.split_strategy,
        "rule_version": split_run.rule_version,
        "markdown_span": link.markdown_span_json,
        "page_range": link.page_range_json,
        "block_ids": link.block_ids_json,
        "confidence": float(link.split_confidence) if link.split_confidence is not None else None,
        "warnings": evidence.get("warnings") or [],
    }


def _enum_value(value: Any) -> Any:
    if hasattr(value, "value"):
        return value.value
    return value


def _task_status_dict(
    task: ProcessingTask | None,
    *,
    paper: ZjwSourcePaper,
    split_run: ZjwSplitRun | None,
) -> dict[str, Any] | None:
    if task is None and split_run is None:
        return {
            "file_id": None,
            "processing_task_id": None,
            "task_status": None,
            "current_stage": None,
            "target_step": None,
            "paper_status": paper.status,
            "error_code": None,
            "error_message": None,
        }
    return {
        "file_id": split_run.file_id if split_run else task.file_id if task else None,
        "processing_task_id": split_run.processing_task_id if split_run else task.id if task else None,
        "task_status": _enum_value(task.status) if task else None,
        "current_stage": _enum_value(task.current_stage) if task else None,
        "target_step": task.target_step if task else None,
        "paper_status": paper.status,
        "error_code": task.error_code if task else None,
        "error_message": task.error_message if task else None,
    }


def _split_status_dict(split_run: ZjwSplitRun | None) -> dict[str, Any] | None:
    if split_run is None:
        return None
    return {
        "split_run_id": split_run.id,
        "status": split_run.status,
        "document_type": split_run.document_type,
        "split_strategy": split_run.split_strategy,
        "rule_version": split_run.rule_version,
        "low_confidence_count": split_run.low_confidence_count,
        "question_count_expected": split_run.question_count_expected,
        "question_count_matched": split_run.question_count_matched,
        "error_code": split_run.error_code,
        "error_message": split_run.error_message,
    }


async def _read_full_markdown_async(db: AsyncSession, *, file_id: uuid.UUID) -> str:
    from app.config import settings

    storage_root = settings.STORAGE_ROOT / str(file_id)
    for path in (
        storage_root / "mineru_output" / "full.md",
        storage_root / "mineru_output_pdf_fallback" / "full.md",
    ):
        if path.exists():
            return path.read_text(encoding="utf-8")
    pages = (
        await db.execute(
            select(ParsedPage).where(ParsedPage.file_id == file_id).order_by(ParsedPage.page_no)
        )
    ).scalars()
    chunks = [page.raw_markdown for page in pages if page.raw_markdown]
    if chunks:
        return "\n\n".join(chunks)
    raise BusinessError(ErrorCode.ZJW_MINERU_FAILED, "当前文件没有可复用的 MinerU full.md")


async def _ocr_blocks(db: AsyncSession, *, file_id: uuid.UUID) -> list[OcrBlock]:
    return list(
        (
            await db.execute(
                select(OcrBlock)
                .where(OcrBlock.file_id == file_id)
                .order_by(OcrBlock.page_no, OcrBlock.reading_order)
            )
        ).scalars()
    )


def _parsed_paper_from_questions(
    paper: ZjwSourcePaper,
    questions: list[ZjwSourceQuestion],
) -> ParsedPaper:
    from app.services.zjw.parser import ParsedSourceQuestion

    parsed_questions = []
    for question in questions:
        content_html = _read_optional_text(question.raw_html_path) or ""
        answer_html = _read_optional_text(question.answer_html_path)
        solution_html = _read_optional_text(question.solution_html_path)
        parsed_questions.append(
            ParsedSourceQuestion(
                source_order=question.source_order,
                source_url=question.source_url,
                source_version=question.source_version,
                is_current=question.is_current,
                external_question_id=question.external_question_id,
                question_no=question.question_no,
                question_no_norm=question.question_no_norm,
                display_question_no=question.display_question_no,
                section_title=question.section_title,
                question_type_source=question.question_type_source,
                question_type_norm=question.question_type_norm or "unknown",
                difficulty_coefficient=question.difficulty_coefficient,
                difficulty_hint=question.difficulty_hint,
                knowledge_points=question.knowledge_points_json,
                remark=question.remark,
                content_html=content_html,
                answer_html=answer_html,
                solution_html=solution_html,
                raw_text=question.raw_text or "",
                dom_hash=question.dom_hash,
                text_hash=question.text_hash or question.dom_hash,
                metadata=question.metadata_json,
                quality_flags=question.quality_flags_json,
            )
        )
    return ParsedPaper(
        title=paper.title,
        source_site=paper.source_site,
        source_url=paper.url,
        document_type=paper.document_type,
        split_strategy=paper.split_strategy,
        parser_version=paper.parser_version or PARSER_VERSION,
        questions=parsed_questions,
        detail_table_rows=[],
        quality_flags=[],
    )


def _read_optional_text(path: str | None) -> str | None:
    if not path:
        return None
    candidate = Path(path)
    if not candidate.is_file():
        return None
    return candidate.read_text(encoding="utf-8")


def _accepted_response_from_detail(detail: ZjwBatchDetailResponse) -> ZjwImportAcceptedResponse:
    response = ZjwImportAcceptedResponse(
        batch_id=detail.batch_id,
        status=detail.status,
        input_count=detail.summary.input_count,
        accepted_input_count=detail.summary.accepted_input_count,
        rejected_input_count=detail.summary.rejected_input_count,
        discovered_detail_url_count=detail.summary.discovered_detail_url_count,
        paper_count=detail.summary.paper_count,
        question_count=detail.summary.question_count,
        mineru_call_budget=detail.mineru_call_budget,
        polling_url=f"/api/v1/zjw/imports/{detail.batch_id}",
    )
    if len(detail.url_inputs) == 1:
        response.input_id = detail.url_inputs[0].input_id
    if len(detail.papers) == 1:
        response.paper_id = detail.papers[0].paper_id
    return response
