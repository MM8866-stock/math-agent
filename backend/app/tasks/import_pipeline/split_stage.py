"""导入流水线的切题和草稿创建阶段。"""

import asyncio
import logging
import uuid
from collections import defaultdict
from pathlib import Path

from sqlalchemy import delete, select

from app.config import settings
from app.models.file import File, ParseStatus
from app.models.llm_call_log import LlmCallLog
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import PipelineStep, ProcessingTask, TaskStage, TaskStatus
from app.models.question import Question
from app.models.question_draft import (
    BindingStatus,
    ContentStatus,
    QuestionDraft,
    QuestionType,
)
from app.models.question_ingestion_issue import (
    IngestionIssueSeverity,
    QuestionIngestionIssue,
)
from app.models.question_metadata_suggestion import QuestionMetadataSuggestion
from app.pipeline.block_binder import bind_questions
from app.pipeline.confidence import compute_confidence, should_trigger_llm
from app.pipeline.llm_splitter import split_pages_with_llm
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.ingestion_quality import apply_content_quality, record_ingestion_issues
from app.services.zjw.pipeline_bridge import (
    ZjwPipelineContextAmbiguousError,
    try_run_zjw_split_stage,
)
from app.tasks.import_pipeline.errors import LlmSplitPipelineError
from app.tasks.import_pipeline.stage_state import set_stage
from app.tasks.import_pipeline.task_state import fail_task, raise_if_canceled, update_stage

logger = logging.getLogger(__name__)


def question_no_continuity(candidates) -> list[bool]:
    """标记候选题题号是否保持连续。

    参数:
        candidates: LLM 切题返回的候选题列表。

    返回:
        与候选题等长的布尔列表；False 表示该候选题附近存在断号、倒退或重复题号。
    """

    # 题号连续性是切题质量信号：断号通常意味着漏切、并题或答案区误判。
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


def read_full_markdown(
    session,
    *,
    file_id: uuid.UUID,
    storage_root: Path,
) -> str:
    """读取文件级完整 Markdown。

    参数:
        session: 当前数据库会话。
        file_id: 文件 id。
        storage_root: 文件在本地存储中的根目录。

    返回:
        MinerU 输出或页级记录中的完整 Markdown 文本。

    异常:
        FileNotFoundError: 找不到任何可用 Markdown。
    """

    # LLM 切题优先使用 MinerU full.md；PDF 兜底目录和 ParsedPage 是重跑/兼容场景的后备。
    markdown_path = storage_root / "mineru_output" / "full.md"
    if markdown_path.exists():
        return markdown_path.read_text(encoding="utf-8")

    fallback_path = storage_root / "mineru_output_pdf_fallback" / "full.md"
    if fallback_path.exists():
        return fallback_path.read_text(encoding="utf-8")

    parsed_pages = session.execute(
        select(ParsedPage).where(ParsedPage.file_id == file_id).order_by(ParsedPage.page_no)
    ).scalars().all()
    for page in parsed_pages:
        if page.raw_markdown:
            return page.raw_markdown
        if page.markdown_path:
            candidate = Path(page.markdown_path)
            if candidate.exists():
                return candidate.read_text(encoding="utf-8")
    raise FileNotFoundError(f"full.md not found for file {file_id}")


def clear_file_drafts(session, file_id: uuid.UUID) -> None:
    """清理某个文件下的旧草稿及其依赖数据。

    参数:
        session: 当前数据库会话。
        file_id: 要重建草稿的文件 id。
    """

    # 重跑切题会重建草稿，因此先清理依赖草稿的建议和质量问题，防止悬挂引用。
    draft_ids = select(QuestionDraft.id).where(QuestionDraft.file_id == file_id)

    session.execute(
        delete(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id.in_(draft_ids)
        )
    )
    session.execute(delete(QuestionIngestionIssue).where(QuestionIngestionIssue.file_id == file_id))
    session.execute(delete(QuestionDraft).where(QuestionDraft.file_id == file_id))
    session.flush()


def run_split_stage(
    session,
    *,
    file_uuid: uuid.UUID,
    task_uuid: uuid.UUID,
    task: ProcessingTask,
    file: File,
) -> list[QuestionDraft]:
    """执行切题和草稿创建阶段。

    参数:
        session: 当前数据库会话。
        file_uuid: 待切题文件 id。
        task_uuid: 当前处理任务 id。
        task: 当前处理任务。
        file: 待切题文件记录。

    返回:
        本次切题创建的草稿列表。
    """

    # 切题阶段是“生成草稿”的唯一入口：重新切题会删除旧草稿、旧问题和旧元数据建议。
    # 这样可以保证一个文件在一次切题结果中没有混杂的历史草稿。
    update_stage(session, task, file, TaskStage.splitting, 0.65, ParseStatus.splitting)
    try:
        zjw_result = try_run_zjw_split_stage(session, file=file, task=task)
    except ZjwPipelineContextAmbiguousError as exc:
        fail_task(
            session,
            task,
            file,
            "ZJW_CONTEXT_AMBIGUOUS",
            str(exc) or "无法唯一确定当前组卷网 render/source_version",
        )
        return []
    if zjw_result is not None:
        if not zjw_result.drafts:
            fail_task(
                session,
                task,
                file,
                "ZJW_SPLIT_FAILED",
                "组卷网规则切题未能生成可审核草稿",
            )
            return []
        set_stage(session, task, PipelineStep.split, status=TaskStatus.succeeded, progress=1.0)
        session.commit()
        logger.info(
            "ZJW split stage created %d drafts for file %s via split run %s",
            len(zjw_result.drafts),
            file_uuid,
            zjw_result.split_run_id,
        )
        return zjw_result.drafts

    clear_file_drafts(session, file_uuid)
    session.commit()

    blocks = session.execute(
        select(OcrBlock).where(OcrBlock.file_id == file_uuid).order_by(OcrBlock.page_no, OcrBlock.reading_order)
    ).scalars().all()

    page_blocks: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for block in blocks:
        if block.block_type.value in {"header", "footer"}:
            continue
        block_text = block.markdown_text or block.text or ""
        if block_text.strip():
            page_blocks[block.page_no].append((block.reading_order, block_text.strip()))
    page_payloads = [
        # LLM 按真实页号切题；页号不能用列表下标代替，因为无文本页可能被过滤掉。
        (
            page_no,
            "\n\n".join(text for _, text in sorted(page_blocks[page_no], key=lambda item: item[0])),
        )
        for page_no in sorted(page_blocks)
    ]

    storage_root = settings.STORAGE_ROOT / str(file_uuid)
    full_md = read_full_markdown(session, file_id=file_uuid, storage_root=storage_root)

    def split_progress(done_pages: int, total_pages: int):
        """更新切题阶段页级进度。

        参数:
            done_pages: 已完成切题的页数。
            total_pages: 本次需要切题的总页数。
        """

        if total_pages <= 0:
            return
        update_stage(
            session,
            task,
            file,
            TaskStage.splitting,
            0.65 + 0.20 * (done_pages / total_pages),
            ParseStatus.splitting,
        )

    def record_llm_call(metrics: dict):
        """记录切题阶段单次大模型调用指标。

        参数:
            metrics: 大模型客户端返回的调用指标字典。
        """

        # 记录 LLM 调用成本和错误，后续可以按文件/页排查切题质量与费用。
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
            logger.exception("Failed to record LLM call usage for file %s", file_uuid)

    try:
        candidates = asyncio.run(
            split_pages_with_llm(
                page_payloads,
                full_md,
                on_page_done=split_progress,
                on_llm_call=record_llm_call,
            )
        )
    except Exception as exc:
        raise LlmSplitPipelineError(f"LLM切题失败：{str(exc) or type(exc).__name__}") from exc
    raise_if_canceled(session, task)
    if not candidates:
        # 没切出任何候选题是硬失败，否则后续分类和审核没有可处理对象。
        fail_task(
            session,
            task,
            file,
            "SPLIT_FAILED",
            "未能从文档中提取到题目，请检查文件格式或内容",
        )
        logger.error("Split returned 0 candidates for file %s", file_uuid)
        return []
    logger.info("Split into %d candidates for file %s", len(candidates), file_uuid)

    update_stage(session, task, file, TaskStage.binding, 0.85)

    # 绑定只影响溯源定位和置信度，不阻止生成草稿；低绑定结果会进入质检问题。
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
            file_uuid,
            failed_bindings,
            len(binding_results),
        )

    created_drafts: list[QuestionDraft] = []
    draft_issues: list[tuple[QuestionDraft, list[dict]]] = []
    continuity_flags = question_no_continuity(candidates)
    for candidate, bind_result, question_no_continuous in zip(
        candidates, binding_results, continuity_flags
    ):
        raise_if_canceled(session, task)
        source_page_numbers = {
            item.get("page_no")
            for item in (bind_result.source_pages or [])
            if isinstance(item, dict) and item.get("page_no") is not None
        }
        conf = compute_confidence(
            # 解析置信度是多信号合成值：题号连续、题干完整、答案/解析、溯源 bbox 都会影响审核优先级。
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

        try:
            q_type = QuestionType(candidate.question_type)
        except ValueError:
            q_type = QuestionType.unknown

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

        need_llm = should_trigger_llm(
            # need_llm_correction 是审核提示位；当前生产流程不自动发起单题校正。
            conf,
            candidate.stem_text,
            candidate.question_type,
            candidate.options_json,
            question_no_continuous,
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
            # exact duplicate 用完整内容 hash 判断，发布时会再次硬校验。
            select(Question.id).where(
                Question.tenant_id == file.tenant_id,
                Question.content_hash == content_hash,
                Question.quality_status == "published",
            ).limit(1)
        ).scalar_one_or_none()
        if exact_duplicate_id:
            # 与正式题完全重复的草稿仍保留给人工查看，但发布时会被硬拦截。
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
            # same stem 只提示人工复核，允许真实变式继续进入审核。
            select(Question.id).where(
                Question.tenant_id == file.tenant_id,
                Question.stem_hash == stem_hash,
                Question.content_hash != content_hash,
                Question.quality_status == "published",
            ).limit(1)
        ).scalar_one_or_none()
        if same_stem_different:
            # 题干相同但答案/选项/题型不同，可能是变式，也可能是 OCR 错位，需要人工复核。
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
            # 题号断裂只降级为质量问题，不丢弃草稿，避免误删真实题。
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
    set_stage(session, task, PipelineStep.split, status=TaskStatus.succeeded, progress=1.0)
    session.commit()
    return created_drafts
