"""Celery tasks — file parsing pipeline orchestration.

Uses sync SQLAlchemy sessions (from database.py sync engine).
Each stage updates processing_tasks.current_stage + progress + files.parse_status.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings
from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.processing_task import ProcessingTask, TaskStage, TaskStatus
from app.models.question_draft import (
    BindingStatus,
    QuestionDraft,
    QuestionType,
    ReviewStatus,
)
from app.pipeline.block_binder import bind_questions
from app.pipeline.confidence import compute_confidence, should_trigger_llm
from app.pipeline.markdown_splitter import split_markdown
from app.pipeline.normalizer import normalize_content_list, persist_blocks, persist_parsed_pages
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)


def _update_stage(
    session,
    task: ProcessingTask,
    file: File,
    stage: TaskStage,
    progress: float,
    parse_status: ParseStatus | None = None,
):
    """Update processing task stage and optionally file parse_status."""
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


@celery_app.task(bind=True, name="app.tasks.parse_file_pipeline")
def parse_file_pipeline(self, file_id: str, task_id: str):
    """Full parsing pipeline for a single file.

    Steps:
      1. preprocessing (Word → PDF if needed)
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

        task.status = TaskStatus.running
        task.started_at = datetime.now(timezone.utc)
        session.commit()

        storage_root = settings.STORAGE_ROOT / str(file_uuid)
        storage_root.mkdir(parents=True, exist_ok=True)

        # --- Stage 1: Preprocessing ---
        _update_stage(session, task, file, TaskStage.preprocessing, 0.05, ParseStatus.preprocessing)

        file_path = Path(file.storage_path)
        if file.file_type.value == "docx":
            # Convert Word to PDF using docx2pdf or similar
            logger.info("Converting DOCX to PDF (placeholder)")
            # For MVP, we assume the file is already a PDF or image
            pass

        # --- Stage 2: MinerU submit + poll ---
        _update_stage(session, task, file, TaskStage.mineru_submitting, 0.10, ParseStatus.parsing)

        # Use async MinerU client in a new event loop (since we're in sync Celery)
        loop = asyncio.new_event_loop()
        try:
            from app.pipeline.mineru_client import MinerUClient

            client = MinerUClient()
            batch_id = loop.run_until_complete(client.submit_file(file_path))

            _update_stage(session, task, file, TaskStage.mineru_polling, 0.20)

            output_dir = storage_root / "mineru_output"
            result = loop.run_until_complete(
                client.poll_result(batch_id, output_dir)
            )
        finally:
            loop.close()

        file.total_pages = result.total_pages or len(result.content_list_v2)
        session.commit()

        # --- Stage 3: Normalize ---
        _update_stage(session, task, file, TaskStage.normalizing, 0.50, ParseStatus.normalizing)

        blocks = normalize_content_list(result.content_list_v2, file_uuid)
        persist_blocks(session, blocks)
        persist_parsed_pages(
            session, file_uuid, result.content_list_v2,
            result.full_md, str(output_dir),
        )

        # --- Stage 4: Split ---
        _update_stage(session, task, file, TaskStage.splitting, 0.65, ParseStatus.splitting)

        candidates = split_markdown(result.full_md)
        logger.info("Split into %d candidates for file %s", len(candidates), file_id)

        # --- Stage 5: Bind ---
        _update_stage(session, task, file, TaskStage.binding, 0.75)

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

        # --- Stage 6: Create drafts with confidence ---
        _update_stage(session, task, file, TaskStage.llm_correcting, 0.85, ParseStatus.llm_correcting)

        for candidate, bind_result in zip(candidates, binding_results):
            # Compute confidence
            conf = compute_confidence(
                question_no_detected=candidate.question_no is not None,
                stem_text=candidate.stem_text,
                question_type=candidate.question_type,
                options_json=candidate.options_json,
                answer_text=candidate.answer_text,
                solution_text=candidate.solution_text,
                source_bbox=bind_result.source_bbox,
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

            # Determine if LLM needed
            need_llm = should_trigger_llm(
                conf, candidate.stem_text, candidate.question_type,
                candidate.options_json, True,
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
            session.add(draft)

        session.commit()

        # --- Stage 7: LLM correction (skipped in MVP if no API key) ---
        # For MVP, LLM correction is only triggered manually via API
        # Auto-correction can be enabled later when LLM_API_URL is configured

        # --- Finalize ---
        file.parse_status = ParseStatus.review_pending
        task.status = TaskStatus.succeeded
        task.current_stage = TaskStage.llm_correcting
        task.progress = 1.0
        task.finished_at = datetime.now(timezone.utc)
        session.commit()

        logger.info("Pipeline completed for file %s: %d drafts created", file_id, len(candidates))

    except Exception as exc:
        logger.exception("Pipeline failed for file %s", file_id)
        try:
            _fail_task(session, task, file, "PIPELINE_ERROR", str(exc))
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

        # Apply auto-apply fields
        from app.models.question_draft import LlmStatus

        for field_name, value in result.get("auto_apply", {}).items():
            if hasattr(draft, field_name):
                setattr(draft, field_name, value)

        # Store suggestions
        draft.llm_suggestions = result.get("suggestions", {})
        draft.llm_status = LlmStatus.corrected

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
