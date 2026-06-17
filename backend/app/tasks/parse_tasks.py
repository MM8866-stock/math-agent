"""Celery tasks — file parsing pipeline orchestration.

Uses sync SQLAlchemy sessions (from database.py sync engine).
Each stage updates processing_tasks.current_stage + progress + files.parse_status.
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.config import settings
from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.llm_call_log import LlmCallLog
from app.models.processing_task import ProcessingTask, TaskStage, TaskStatus
from app.models.question import Question
from app.models.question_draft import (
    BindingStatus,
    ContentStatus,
    QuestionDraft,
    QuestionType,
)
from app.models.question_ingestion_issue import IngestionIssueSeverity
from app.pipeline.block_binder import bind_questions
from app.pipeline.confidence import compute_confidence, should_trigger_llm
from app.pipeline.docx_converter import DocxConversionError, convert_docx_to_pdf
from app.pipeline.llm_splitter import split_pages_with_llm
from app.pipeline.normalizer import (
    clear_file_parse_artifacts,
    normalize_content_list,
    persist_blocks,
    persist_parsed_pages,
)
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.classification_service import apply_classification_batch
from app.services.ingestion_quality import apply_content_quality, record_ingestion_issues
from app.tasks.celery_app import celery_app
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)


class PipelineCanceled(Exception):
    pass


class LlmSplitPipelineError(RuntimeError):
    pass


class LlmClassificationPipelineError(RuntimeError):
    pass


def _classify_draft_batch_thread(
    draft_ids: list[str],
    *,
    file_id: str,
    task_id: str,
) -> tuple[int, list[tuple[str, str]]]:
    """Classify one draft batch in an isolated sync session for parallel calls."""
    session = SyncSessionLocal()
    try:
        task = session.get(ProcessingTask, uuid.UUID(task_id))
        if task and task.status == TaskStatus.canceled:
            return 0, [(draft_id, "用户取消导入") for draft_id in draft_ids]
        drafts = [
            draft
            for draft_id in draft_ids
            if (draft := session.get(QuestionDraft, uuid.UUID(draft_id))) is not None
        ]
        succeeded, failed = apply_classification_batch(
            session,
            drafts,
            file_id=uuid.UUID(file_id),
            task_id=uuid.UUID(task_id),
            force_llm=False,
        )
        session.commit()
        return succeeded, [(str(draft_id), message) for draft_id, message in failed]
    except Exception as exc:
        session.rollback()
        message = str(exc) or type(exc).__name__
        try:
            for draft_id in draft_ids:
                draft = session.get(QuestionDraft, uuid.UUID(draft_id))
                if draft:
                    from app.models.question_draft import ClassificationStatus, MetadataStatus

                    draft.classification_status = ClassificationStatus.failed
                    draft.metadata_status = MetadataStatus.failed
                    draft.classification_error = message
            session.commit()
        except Exception:
            session.rollback()
        return 0, [(draft_id, message) for draft_id in draft_ids]
    finally:
        session.close()


async def _run_parallel_classification(
    draft_ids: list[str],
    *,
    file_id: str,
    task_id: str,
    on_batch_done,
) -> tuple[int, list[tuple[str, str]]]:
    batch_size = max(1, min(5, settings.LLM_CLASSIFICATION_BATCH_SIZE or 4))
    max_concurrency = max(1, settings.LLM_CLASSIFICATION_MAX_CONCURRENCY or 3)
    batches = [draft_ids[index:index + batch_size] for index in range(0, len(draft_ids), batch_size)]
    semaphore = asyncio.Semaphore(max_concurrency)
    completed = 0
    lock = asyncio.Lock()

    async def run_one(batch: list[str]) -> tuple[int, list[tuple[str, str]]]:
        nonlocal completed
        async with semaphore:
            result = await asyncio.to_thread(
                _classify_draft_batch_thread,
                batch,
                file_id=file_id,
                task_id=task_id,
            )
            async with lock:
                completed += len(batch)
                on_batch_done(completed, len(draft_ids))
            return result

    results = await asyncio.gather(*(run_one(batch) for batch in batches))
    succeeded = sum(item[0] for item in results)
    failed: list[tuple[str, str]] = []
    for _success, batch_failed in results:
        failed.extend(batch_failed)
    return succeeded, failed


def _question_no_continuity(candidates) -> list[bool]:
    """Flag candidates whose question_no breaks the detected sequence.

    A gap, repeat, or backward jump usually means a question was missed or
    merged during splitting, so both neighbours of the break are flagged.
    Restarting at 1 is treated as a new numbered section (例题/变式/分卷),
    not a break.
    """
    flags = [True] * len(candidates)
    prev_no: int | None = None
    prev_idx: int | None = None
    for idx, candidate in enumerate(candidates):
        no = candidate.question_no
        if no is None:
            continue
        if prev_no is not None and no != prev_no + 1 and no != 1:
            flags[idx] = False
            if prev_idx is not None:
                flags[prev_idx] = False
        prev_no, prev_idx = no, idx
    return flags


def _raise_if_canceled(session, task: ProcessingTask) -> None:
    session.refresh(task)
    if task.status == TaskStatus.canceled:
        raise PipelineCanceled("用户取消导入")


def _update_stage(
    session,
    task: ProcessingTask,
    file: File,
    stage: TaskStage,
    progress: float,
    parse_status: ParseStatus | None = None,
):
    """Update processing task stage and optionally file parse_status."""
    _raise_if_canceled(session, task)
    task.current_stage = stage
    task.progress = progress
    if parse_status:
        file.parse_status = parse_status
    session.commit()


def _fail_task(session, task: ProcessingTask, file: File, error_code: str, message: str):
    """Mark task and file as failed."""
    task.status = TaskStatus.failed
    task.error_code = error_code
    task.error_message = message
    task.finished_at = datetime.now(timezone.utc)
    file.parse_status = ParseStatus.failed
    file.error_code = error_code
    file.error_message = message
    session.commit()


def _should_retry_docx_as_pdf(exc: BusinessError) -> bool:
    """Return whether a MinerU DOCX failure is likely recoverable by PDF fallback."""
    if exc.code != ErrorCode.OCR_SERVICE_UNAVAILABLE:
        return False
    message = str(getattr(exc, "message", exc)).lower()
    if any(token in message for token in ("auth", "token", "unauthorized", "forbidden", "401", "403")):
        return False
    return any(
        token in message
        for token in (
            "doc",
            "docx",
            "format",
            "unsupported",
            "convert",
            "conversion",
            "文件格式",
            "不支持",
            "转换",
        )
    )


def _run_mineru_parse(
    session,
    task: ProcessingTask,
    file: File,
    file_path: Path,
    output_dir: Path,
    *,
    submit_progress: float = 0.10,
    poll_progress: float = 0.20,
):
    """Submit one file to MinerU and download the parsed result."""
    _update_stage(
        session,
        task,
        file,
        TaskStage.mineru_submitting,
        submit_progress,
        ParseStatus.parsing,
    )

    loop = asyncio.new_event_loop()
    try:
        from app.pipeline.mineru_client import MinerUClient

        client = MinerUClient()
        batch_id = loop.run_until_complete(client.submit_file(file_path))

        _update_stage(session, task, file, TaskStage.mineru_polling, poll_progress)
        return loop.run_until_complete(client.poll_result(batch_id, output_dir))
    finally:
        loop.close()


@celery_app.task(bind=True, name="app.tasks.parse_file_pipeline")
def parse_file_pipeline(self, file_id: str, task_id: str):
    """Full parsing pipeline for a single file.

    Steps:
      1. preprocessing (DOCX uses MinerU native parse first, PDF fallback when needed)
      2. MinerU submit + poll
      3. normalize (content_list_v2 → ocr_blocks)
      4. split (full.md → question candidates)
      5. bind (candidates → ocr_blocks)
      6. confidence scoring
      7. LLM correction (low-confidence questions)
      8. finalize (file → review_pending)
    """
    file_uuid = uuid.UUID(file_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        file = session.get(File, file_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not file or not task:
            logger.error("File %s or Task %s not found", file_id, task_id)
            return
        if task.status == TaskStatus.canceled:
            logger.info("Pipeline canceled before start for file %s", file_id)
            return

        task.status = TaskStatus.running
        task.started_at = datetime.now(timezone.utc)
        session.commit()

        storage_root = settings.STORAGE_ROOT / str(file_uuid)
        storage_root.mkdir(parents=True, exist_ok=True)

        # --- Stage 1: Preprocessing ---
        _update_stage(session, task, file, TaskStage.preprocessing, 0.05, ParseStatus.preprocessing)

        # --- Stage 2: MinerU submit + poll ---
        file_path = Path(file.storage_path)
        output_dir = storage_root / "mineru_output"
        try:
            result = _run_mineru_parse(session, task, file, file_path, output_dir)
        except BusinessError as exc:
            if file.file_type.value != "docx" or not _should_retry_docx_as_pdf(exc):
                raise
            logger.warning(
                "MinerU native DOCX parse failed for file %s, retrying as converted PDF: %s",
                file_id,
                exc.message,
            )
            _update_stage(session, task, file, TaskStage.preprocessing, 0.15, ParseStatus.preprocessing)
            try:
                fallback_path = convert_docx_to_pdf(file_path, storage_root / "preprocessed")
            except DocxConversionError as convert_exc:
                _fail_task(session, task, file, "DOCX_CONVERSION_FAILED", str(convert_exc))
                return
            output_dir = storage_root / "mineru_output_pdf_fallback"
            result = _run_mineru_parse(
                session,
                task,
                file,
                fallback_path,
                output_dir,
                submit_progress=0.18,
                poll_progress=0.25,
            )
        _raise_if_canceled(session, task)

        file.total_pages = result.total_pages or len(result.content_list_v2)
        session.commit()

        # --- Stage 3: Normalize ---
        _update_stage(session, task, file, TaskStage.normalizing, 0.50, ParseStatus.normalizing)

        blocks = normalize_content_list(result.content_list_v2, file_uuid)
        _raise_if_canceled(session, task)
        clear_file_parse_artifacts(session, file_uuid)
        persist_blocks(session, blocks)
        persist_parsed_pages(
            session, file_uuid, result.content_list_v2,
            result.full_md, str(output_dir),
        )

        # --- Stage 4: Split ---
        _update_stage(session, task, file, TaskStage.splitting, 0.65, ParseStatus.splitting)

        page_blocks: dict[int, list[tuple[int, str]]] = defaultdict(list)
        for block in blocks:
            if block.block_type.value in {"header", "footer"}:
                continue
            block_text = block.markdown_text or block.text or ""
            if block_text.strip():
                page_blocks[block.page_no].append((block.reading_order, block_text.strip()))
        # Keep real page numbers paired with their markdown: pages without text
        # blocks (pure-figure pages etc.) are absent, so positional indexing
        # would shift every later question's source page.
        page_payloads = [
            (
                page_no,
                "\n\n".join(text for _, text in sorted(page_blocks[page_no], key=lambda item: item[0])),
            )
            for page_no in sorted(page_blocks)
        ]

        def _split_progress(done_pages: int, total_pages: int):
            if total_pages <= 0:
                return
            _update_stage(
                session,
                task,
                file,
                TaskStage.splitting,
                0.65 + 0.20 * (done_pages / total_pages),
                ParseStatus.splitting,
            )

        def _record_llm_call(metrics: dict):
            try:
                session.add(
                    LlmCallLog(
                        file_id=file_uuid,
                        task_id=task_uuid,
                        page_no=metrics.get("page_no"),
                        stage=metrics["stage"],
                        model=metrics.get("model"),
                        prompt_version=metrics.get("prompt_version"),
                        provider_request_id=metrics.get("provider_request_id"),
                        prompt_hash=metrics.get("prompt_hash"),
                        prompt_chars=metrics.get("prompt_chars"),
                        status_code=metrics.get("status_code"),
                        duration_ms=metrics.get("duration_ms"),
                        prompt_tokens=metrics.get("prompt_tokens"),
                        completion_tokens=metrics.get("completion_tokens"),
                        total_tokens=metrics.get("total_tokens"),
                        cached_tokens=metrics.get("cached_tokens"),
                        usage_json=metrics.get("usage_json"),
                        error_message=metrics.get("error_message"),
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
                logger.exception("Failed to record LLM call usage for file %s", file_id)

        try:
            candidates = asyncio.run(
                split_pages_with_llm(
                    page_payloads,
                    result.full_md,
                    on_page_done=_split_progress,
                    on_llm_call=_record_llm_call,
                )
            )
        except Exception as exc:
            raise LlmSplitPipelineError(f"LLM切题失败：{str(exc) or type(exc).__name__}") from exc
        _raise_if_canceled(session, task)
        if not candidates:
            _fail_task(
                session,
                task,
                file,
                "SPLIT_FAILED",
                "未能从文档中提取到题目，请检查文件格式或内容",
            )
            logger.error("Split returned 0 candidates for file %s", file_id)
            return
        logger.info("Split into %d candidates for file %s", len(candidates), file_id)

        # --- Stage 5: Bind ---
        _update_stage(session, task, file, TaskStage.binding, 0.85)

        block_dicts = [
            {
                "id": str(b.id),
                "page_no": b.page_no,
                "text": b.text,
                "markdown_text": b.markdown_text,
                "bbox": b.bbox,
                "reading_order": b.reading_order,
                "block_type": b.block_type.value,
                "asset_path": b.asset_path,
            }
            for b in blocks
        ]
        binding_results = bind_questions(candidates, block_dicts, total_pages=file.total_pages or 1)
        failed_bindings = sum(1 for item in binding_results if item.binding_status == "failed")
        if binding_results and failed_bindings / len(binding_results) > 0.5:
            logger.warning(
                "File %s: %d/%d questions failed binding",
                file_id,
                failed_bindings,
                len(binding_results),
            )

        # --- Stage 6: Create drafts with confidence ---
        _update_stage(session, task, file, TaskStage.classifying, 0.95, ParseStatus.classifying)

        created_drafts: list[QuestionDraft] = []
        draft_issues: list[tuple[QuestionDraft, list[dict]]] = []
        continuity_flags = _question_no_continuity(candidates)
        for candidate, bind_result, question_no_continuous in zip(
            candidates, binding_results, continuity_flags
        ):
            _raise_if_canceled(session, task)
            source_page_numbers = {
                item.get("page_no")
                for item in (bind_result.source_pages or [])
                if isinstance(item, dict) and item.get("page_no") is not None
            }
            # Compute confidence
            conf = compute_confidence(
                question_no_detected=candidate.question_no is not None,
                question_no_continuous=question_no_continuous,
                stem_text=candidate.stem_text,
                question_type=candidate.question_type,
                options_json=candidate.options_json,
                answer_text=candidate.answer_text,
                solution_text=candidate.solution_text,
                source_bbox=bind_result.source_bbox,
                cross_page=len(source_page_numbers) > 1,
            )

            # Map question type string to enum
            try:
                q_type = QuestionType(candidate.question_type)
            except ValueError:
                q_type = QuestionType.unknown

            # Map binding status
            try:
                b_status = BindingStatus(bind_result.binding_status)
            except ValueError:
                b_status = BindingStatus.failed

            stem_hash = question_stem_hash(candidate.stem_text)
            content_hash = question_content_hash(
                stem_text=candidate.stem_text,
                options_json=candidate.options_json,
                answer_text=candidate.answer_text,
                question_type=q_type.value,
            )

            # Determine if LLM needed
            need_llm = should_trigger_llm(
                conf, candidate.stem_text, candidate.question_type,
                candidate.options_json, question_no_continuous,
            )

            draft = QuestionDraft(
                file_id=file_uuid,
                tenant_id=file.tenant_id,
                question_no=candidate.question_no,
                raw_markdown=candidate.raw_markdown,
                stem_text=candidate.stem_text,
                options_json=candidate.options_json,
                answer_text=candidate.answer_text,
                solution_text=candidate.solution_text,
                question_type=q_type,
                stem_hash=stem_hash,
                content_hash=content_hash,
                source_pages=bind_result.source_pages or None,
                source_bbox=bind_result.source_bbox,
                source_block_ids=bind_result.source_block_ids or None,
                figures=bind_result.figures or None,
                formulas=bind_result.formulas or None,
                confidence=conf,
                binding_status=b_status,
                binding_score=bind_result.binding_score,
                binding_detail=bind_result.binding_detail,
                need_llm_correction=need_llm,
            )
            issues = apply_content_quality(draft)
            exact_duplicate_id = session.execute(
                select(Question.id).where(
                    Question.tenant_id == file.tenant_id,
                    Question.content_hash == content_hash,
                    Question.quality_status == "published",
                ).limit(1)
            ).scalar_one_or_none()
            if exact_duplicate_id:
                issues.append(
                    {
                        "issue_type": "duplicate_question_exact",
                        "severity": IngestionIssueSeverity.warning,
                        "message": "题干、选项、答案和题型与正式题库中已有题目一致，发布时会阻止重复入库。",
                        "details": {"question_id": str(exact_duplicate_id), "content_hash": content_hash},
                    }
                )
                if draft.content_status == ContentStatus.ready:
                    draft.content_status = ContentStatus.needs_review
            same_stem_different = session.execute(
                select(Question.id).where(
                    Question.tenant_id == file.tenant_id,
                    Question.stem_hash == stem_hash,
                    Question.content_hash != content_hash,
                    Question.quality_status == "published",
                ).limit(1)
            ).scalar_one_or_none()
            if same_stem_different:
                issues.append(
                    {
                        "issue_type": "same_stem_different_question",
                        "severity": IngestionIssueSeverity.warning,
                        "message": "题干与正式题库中已有题目一致，但选项、答案或题型不同，请确认是否为变式或 OCR 差异。",
                        "details": {"question_id": str(same_stem_different), "stem_hash": stem_hash},
                    }
                )
                if draft.content_status == ContentStatus.ready:
                    draft.content_status = ContentStatus.needs_review
            if not question_no_continuous:
                issues.append(
                    {
                        "issue_type": "question_no_discontinuous",
                        "severity": IngestionIssueSeverity.warning,
                        "message": "题号不连续，可能存在漏题或并题",
                        "details": {"question_no": candidate.question_no},
                    }
                )
                if draft.content_status == ContentStatus.ready:
                    draft.content_status = ContentStatus.needs_review
            session.add(draft)
            created_drafts.append(draft)
            draft_issues.append((draft, issues))

        session.flush()
        for draft, issues in draft_issues:
            record_ingestion_issues(session, draft, issues, stage="content")
        session.commit()

        # --- Stage 7: Knowledge classification + difficulty scoring ---
        draft_ids = [str(draft.id) for draft in created_drafts]

        def _classification_progress(done_items: int, total_items: int):
            if total_items <= 0:
                return
            _raise_if_canceled(session, task)
            task.current_stage = TaskStage.classifying
            task.progress = 0.95 + 0.05 * (done_items / total_items)
            session.commit()

        if draft_ids:
            _raise_if_canceled(session, task)
            succeeded_count, failed_classifications = asyncio.run(
                _run_parallel_classification(
                    draft_ids,
                    file_id=str(file_uuid),
                    task_id=str(task_uuid),
                    on_batch_done=_classification_progress,
                )
            )
            if failed_classifications:
                logger.warning(
                    "File %s classification finished with %d/%d failures",
                    file_id,
                    len(failed_classifications),
                    len(draft_ids),
                )
            logger.info(
                "File %s classification finished: %d succeeded, %d failed",
                file_id,
                succeeded_count,
                len(failed_classifications),
            )

        # --- Finalize ---
        file.parse_status = ParseStatus.review_pending
        task.status = TaskStatus.succeeded
        task.current_stage = TaskStage.classifying
        task.progress = 1.0
        task.finished_at = datetime.now(timezone.utc)
        session.commit()

        logger.info("Pipeline completed for file %s: %d drafts created", file_id, len(candidates))

    except PipelineCanceled:
        logger.info("Pipeline canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                task.status = TaskStatus.canceled
                task.error_code = "CANCELED"
                task.error_message = "用户取消导入"
                task.finished_at = datetime.now(timezone.utc)
            if file:
                file.parse_status = ParseStatus.failed
                file.error_code = "CANCELED"
                file.error_message = "用户取消导入"
            session.commit()
        except Exception:
            session.rollback()
    except LlmSplitPipelineError as exc:
        logger.exception("Pipeline failed during LLM splitting for file %s", file_id)
        try:
            _fail_task(session, task, file, "LLM_SPLIT_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except LlmClassificationPipelineError as exc:
        logger.exception("Pipeline failed during LLM classification for file %s", file_id)
        try:
            _fail_task(session, task, file, "LLM_CLASSIFICATION_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except Exception as exc:
        logger.exception("Pipeline failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "PIPELINE_ERROR", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.llm_correct_draft")
def llm_correct_draft(self, draft_id: str, task_id: str):
    """Run LLM correction on a single draft (triggered manually)."""
    draft_uuid = uuid.UUID(draft_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        draft = session.get(QuestionDraft, draft_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not draft or not task:
            return

        task.status = TaskStatus.running
        task.started_at = datetime.now(timezone.utc)
        session.commit()

        # Run LLM corrector
        loop = asyncio.new_event_loop()
        try:
            from app.pipeline.llm_corrector import correct_question
            result = loop.run_until_complete(
                correct_question(
                    raw_markdown=draft.raw_markdown or "",
                    human_edited_fields=draft.human_edited_fields or [],
                )
            )
        finally:
            loop.close()

        # Apply auto-apply fields. Field names come from LLM output (whose
        # input is untrusted document text), so only content fields may be
        # written — never workflow/state columns.
        from app.models.question_draft import LlmStatus

        correctable_fields = {
            "stem_text", "options_json", "answer_text", "solution_text", "question_type",
        }
        for field_name, value in result.get("auto_apply", {}).items():
            if field_name not in correctable_fields:
                logger.warning(
                    "Ignoring non-correctable field %r in LLM auto_apply for draft %s",
                    field_name, draft_id,
                )
                continue
            if field_name == "question_type":
                try:
                    value = QuestionType(value)
                except ValueError:
                    logger.warning(
                        "Ignoring invalid question_type %r from LLM for draft %s",
                        value, draft_id,
                    )
                    continue
            setattr(draft, field_name, value)

        # Store suggestions
        draft.llm_suggestions = result.get("suggestions", {})
        draft.llm_status = LlmStatus.corrected

        # Content changed — re-derive quality status and record fresh issues.
        draft.stem_hash = question_stem_hash(draft.stem_text)
        draft.content_hash = question_content_hash(
            stem_text=draft.stem_text,
            options_json=draft.options_json,
            answer_text=draft.answer_text,
            question_type=draft.question_type.value if draft.question_type else None,
        )
        issues = apply_content_quality(draft)
        record_ingestion_issues(session, draft, issues, stage="llm_correction")

        task.status = TaskStatus.succeeded
        task.finished_at = datetime.now(timezone.utc)
        session.commit()

    except Exception as exc:
        logger.exception("LLM correction failed for draft %s", draft_id)
        try:
            from app.models.question_draft import LlmStatus
            draft.llm_status = LlmStatus.failed
            task.status = TaskStatus.failed
            task.error_message = str(exc)
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
        except Exception:
            session.rollback()
    finally:
        session.close()
