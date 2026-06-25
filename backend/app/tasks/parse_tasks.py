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

from sqlalchemy import func, select

from app.config import settings
from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.llm_call_log import LlmCallLog
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    STAGE_ORDER,
    TaskStage,
    TaskStatus,
    coarse_step,
)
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

_STEP_WEIGHT = {
    # 前端总进度按业务阶段加权展示：MinerU 最耗时，切题次之，分类通常较短。
    PipelineStep.mineru: (0.0, 0.40),
    PipelineStep.split: (0.40, 0.80),
    PipelineStep.classify: (0.80, 1.0),
}

_FINAL_STAGE_BY_STEP = {
    PipelineStep.mineru: TaskStage.normalizing,
    PipelineStep.split: TaskStage.binding,
    PipelineStep.classify: TaskStage.classifying,
}


class PipelineCanceled(Exception):
    """导入流水线被用户取消时使用的内部控制异常。"""

    pass


class LlmSplitPipelineError(RuntimeError):
    """大模型切题阶段失败时抛出的业务流水线异常。"""

    pass


class LlmClassificationPipelineError(RuntimeError):
    """大模型分类阶段失败时抛出的业务流水线异常。"""

    pass


def _classify_draft_batch_thread(
    draft_ids: list[str],
    *,
    file_id: str,
    task_id: str,
) -> tuple[int, list[tuple[str, str]]]:
    """Classify one draft batch in an isolated sync session for parallel calls."""
    # 每个分类批次在线程里使用独立 session，避免并发 LLM 调用共享 SQLAlchemy 状态。
    session = SyncSessionLocal()
    try:
        task = session.get(ProcessingTask, uuid.UUID(task_id))
        if task and task.status == TaskStatus.canceled:
            # 批次开始前再次看任务状态，确保用户暂停/取消能尽快停止后续分类。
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
            # 批次级失败要落到每个草稿的元数据状态，否则审核页无法定位哪几题需要人工补。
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
    """并发执行草稿元数据分类。

    参数:
        draft_ids: 需要分类的草稿 id 列表。
        file_id: 草稿所属文件 id。
        task_id: 当前处理任务 id。
        on_batch_done: 单批完成后的进度回调。

    返回:
        成功数量，以及失败草稿 id 与错误信息列表。
    """

    # 分类批大小和并发数来自配置，避免一次文件题量过大时把 LLM 服务打满。
    batch_size = max(1, min(5, settings.LLM_CLASSIFICATION_BATCH_SIZE or 4))
    max_concurrency = max(1, settings.LLM_CLASSIFICATION_MAX_CONCURRENCY or 3)
    batches = [draft_ids[index:index + batch_size] for index in range(0, len(draft_ids), batch_size)]
    semaphore = asyncio.Semaphore(max_concurrency)
    completed = 0
    lock = asyncio.Lock()

    async def run_one(batch: list[str]) -> tuple[int, list[tuple[str, str]]]:
        """执行一个分类批次。

        参数:
            batch: 当前批次内的草稿 id 列表。

        返回:
            当前批次成功数量和失败列表。
        """

        nonlocal completed
        async with semaphore:
            # 真实分类是同步数据库写入，所以放到线程池里跑，外层 asyncio 只负责并发编排。
            result = await asyncio.to_thread(
                _classify_draft_batch_thread,
                batch,
                file_id=file_id,
                task_id=task_id,
            )
            async with lock:
                # 进度按批次完成数推进，供任务轮询接口估算“已处理题数”。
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


def _raise_if_canceled(session, task: ProcessingTask) -> None:
    """检测任务是否已取消。

    参数:
        session: 当前数据库会话。
        task: 待检查的处理任务。

    异常:
        PipelineCanceled: 任务已被用户取消。
    """

    # 长耗时阶段之间都刷新任务状态，保证用户取消后不会继续落库新产物。
    session.refresh(task)
    if task.status == TaskStatus.canceled:
        raise PipelineCanceled("用户取消导入")


def _init_stages() -> dict[str, dict]:
    """创建三阶段任务进度的默认载荷。

    返回:
        包含 mineru、split、classify 三个阶段默认状态的字典。
    """

    # 总任务的 stages 字段是前端三阶段进度条的唯一数据源。
    return {
        step.value: {
            "status": TaskStatus.queued.value,
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
        for step in STAGE_ORDER
    }


def _stage_weight(step: PipelineStep) -> tuple[float, float]:
    """读取三阶段在总进度中的权重区间。

    参数:
        step: 用户视角三阶段名称。

    返回:
        该阶段在总进度中的起止比例。
    """

    return _STEP_WEIGHT[step]


def _ensure_stages(task: ProcessingTask) -> dict[str, dict]:
    """确保任务包含完整三阶段进度载荷。

    参数:
        task: 需要补全 stages 字段的任务。

    返回:
        包含三个阶段的 stages 字典。
    """

    # 兼容旧任务或中途创建失败的任务，缺哪个阶段就补哪个阶段的默认载荷。
    stages = dict(task.stages or {})
    changed = False
    for step in STAGE_ORDER:
        if step.value not in stages or not isinstance(stages[step.value], dict):
            stages[step.value] = {
                "status": TaskStatus.queued.value,
                "progress": 0.0,
                "celery_task_id": None,
                "finished_at": None,
                "error": None,
            }
            changed = True
    if changed or task.stages is None:
        task.stages = stages
    return stages


def _step_progress_from_stage(stage: TaskStage, progress: float) -> float:
    """把内部阶段进度折算为当前三阶段进度。

    参数:
        stage: 后台任务内部阶段。
        progress: 总任务进度。

    返回:
        当前三阶段内的 0 到 1 进度。
    """

    # 后台任务内部 stage 进度要折算到当前三阶段 step 内，避免前端进度条跳跃。
    if stage == TaskStage.preprocessing:
        return 0.05 if progress <= 0.05 else 0.10
    if stage == TaskStage.mineru_submitting:
        return 0.10
    if stage == TaskStage.mineru_polling:
        return 0.70
    if stage == TaskStage.normalizing:
        return 1.0
    if stage == TaskStage.splitting:
        return max(0.0, min(0.95, (progress - 0.65) / 0.20))
    if stage == TaskStage.binding:
        return 1.0
    if stage == TaskStage.classifying:
        return max(0.0, min(1.0, (progress - 0.95) / 0.05))
    if stage == TaskStage.llm_correcting:
        return max(0.0, min(1.0, progress))
    return max(0.0, min(1.0, progress))


def _update_umbrella(session, task: ProcessingTask) -> None:
    """根据三阶段载荷重算总任务状态。

    参数:
        session: 当前数据库会话。
        task: 需要刷新总状态的任务记录。
    """

    stages = _ensure_stages(task)
    total_progress = 0.0
    failed_step: PipelineStep | None = None
    canceled_step: PipelineStep | None = None
    latest_succeeded: PipelineStep | None = None
    all_succeeded = True
    any_running = False

    for step in STAGE_ORDER:
        # 总任务是前端轮询入口，真实执行状态来自每个粗阶段的 stages 载荷。
        entry = stages[step.value]
        status = str(entry.get("status") or TaskStatus.queued.value)
        step_progress = max(0.0, min(1.0, float(entry.get("progress") or 0.0)))
        start, end = _stage_weight(step)
        span = end - start

        if status == TaskStatus.succeeded.value:
            total_progress += span
            latest_succeeded = step
            continue

        all_succeeded = False
        if status == TaskStatus.running.value:
            total_progress += span * step_progress
            any_running = True
        elif status == TaskStatus.failed.value:
            total_progress += span * step_progress
            failed_step = step
        elif status == TaskStatus.canceled.value:
            total_progress += span * step_progress
            canceled_step = step

    task.progress = round(min(total_progress, 1.0), 6)

    if failed_step is not None:
        task.status = TaskStatus.failed
    elif canceled_step is not None:
        task.status = TaskStatus.canceled
    elif all_succeeded:
        task.status = TaskStatus.succeeded
        task.progress = 1.0
    elif any_running:
        task.status = TaskStatus.running
    else:
        task.status = TaskStatus.queued

    if failed_step is not None:
        task.current_stage = _FINAL_STAGE_BY_STEP[failed_step]
    elif canceled_step is not None:
        task.current_stage = _FINAL_STAGE_BY_STEP[canceled_step]
    elif latest_succeeded is not None:
        task.current_stage = _FINAL_STAGE_BY_STEP[latest_succeeded]


def _set_stage(
    session,
    task: ProcessingTask,
    step: PipelineStep,
    *,
    status: TaskStatus | str,
    progress: float | None = None,
    error: str | None = None,
    celery_task_id: str | None = None,
):
    """更新单个三阶段状态并刷新总任务视图。

    参数:
        session: 当前数据库会话。
        task: 被更新的任务。
        step: 用户视角的三阶段名称。
        status: 阶段状态。
        progress: 阶段内进度。
        error: 阶段错误信息。
        celery_task_id: 实际执行该阶段的 Celery 任务 id。
    """

    # 每次更新粗阶段后都重算总任务，让任务详情和批量列表保持同一套状态。
    stages = _ensure_stages(task)
    entry = dict(stages.get(step.value) or {})
    entry["status"] = status.value if isinstance(status, TaskStatus) else str(status)
    if progress is not None:
        entry["progress"] = max(0.0, min(1.0, float(progress)))
    if celery_task_id is not None:
        entry["celery_task_id"] = celery_task_id
    if error is not None or entry["status"] in {
        TaskStatus.failed.value,
        TaskStatus.canceled.value,
    }:
        # 失败/取消阶段保留错误信息；重新 running 或 succeeded 时清掉旧错误。
        entry["error"] = error
    elif entry["status"] in {TaskStatus.running.value, TaskStatus.succeeded.value}:
        entry["error"] = None
    if entry["status"] in {
        TaskStatus.succeeded.value,
        TaskStatus.failed.value,
        TaskStatus.canceled.value,
    }:
        entry["finished_at"] = datetime.now(timezone.utc).isoformat()
    else:
        entry["finished_at"] = None
    stages[step.value] = entry
    task.stages = stages
    _update_umbrella(session, task)


def _update_stage(
    session,
    task: ProcessingTask,
    file: File,
    stage: TaskStage,
    progress: float,
    parse_status: ParseStatus | None = None,
):
    """推进任务内部阶段并可同步文件解析状态。

    参数:
        session: 当前数据库会话。
        task: 被更新的任务。
        file: 任务对应文件。
        stage: 后台任务内部阶段。
        progress: 总任务进度。
        parse_status: 需要同步到文件的解析状态。
    """

    # 这里同时推进 task 和 file.parse_status，前端文件列表不用再推断后台任务内部状态。
    _raise_if_canceled(session, task)
    task.current_stage = stage
    task.progress = progress
    step = coarse_step(stage)
    if step is not None:
        _set_stage(
            session,
            task,
            step,
            status=TaskStatus.running,
            progress=_step_progress_from_stage(stage, progress),
        )
        task.current_stage = stage
    if parse_status:
        file.parse_status = parse_status
    session.commit()


def _fail_task(session, task: ProcessingTask, file: File, error_code: str, message: str):
    """把任务和文件统一标记为失败。

    参数:
        session: 当前数据库会话。
        task: 失败的任务。
        file: 任务对应文件。
        error_code: 业务错误码字符串。
        message: 错误说明。
    """

    # 任何阶段失败都必须同步写 task 和 file，保证轮询页、文件库、批次统计看到同一个结论。
    step = coarse_step(task.current_stage)
    if step is not None:
        _set_stage(
            session,
            task,
            step,
            status=TaskStatus.failed,
            error=message,
        )
    task.status = TaskStatus.failed
    task.error_code = error_code
    task.error_message = message
    task.finished_at = datetime.now(timezone.utc)
    file.parse_status = ParseStatus.failed
    file.error_code = error_code
    file.error_message = message
    session.commit()


def _should_retry_docx_as_pdf(exc: BusinessError) -> bool:
    """判断 DOCX 解析失败是否适合转 PDF 后重试。

    参数:
        exc: MinerU 解析 DOCX 时抛出的业务异常。

    返回:
        仅当错误疑似来自 DOCX 格式或转换问题时返回 True。
    """

    # 只把“DOCX 格式/转换”类错误转入 PDF 兜底，鉴权和服务错误应原样失败。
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


def _read_full_markdown(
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


def _clear_file_drafts(session, file_id: uuid.UUID) -> None:
    """清理某个文件下的旧草稿及其依赖数据。

    参数:
        session: 当前数据库会话。
        file_id: 要重建草稿的文件 id。
    """

    # 重跑切题会重建草稿，因此先清理依赖草稿的建议和质量问题，防止悬挂引用。
    draft_ids = select(QuestionDraft.id).where(QuestionDraft.file_id == file_id)
    from sqlalchemy import delete
    from app.models.question_ingestion_issue import QuestionIngestionIssue
    from app.models.question_metadata_suggestion import QuestionMetadataSuggestion

    session.execute(
        delete(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id.in_(draft_ids)
        )
    )
    session.execute(delete(QuestionIngestionIssue).where(QuestionIngestionIssue.file_id == file_id))
    session.execute(delete(QuestionDraft).where(QuestionDraft.file_id == file_id))
    session.flush()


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
    """提交单个文件到 MinerU 并下载解析结果。

    参数:
    session: 同步数据库会话。
    task: 当前处理任务。
    file: 当前文件记录。
    file_path: 待解析的本地文件路径。
    output_dir: MinerU 产物输出目录。
    submit_progress: 提交阶段进度值。
    poll_progress: 轮询阶段进度值。

    返回:
    MinerU 解析结果对象。
    """
    # 一个 MinerU 解析动作包含提交、轮询、下载三步，外层阶段只关心最终产物。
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


def _mark_task_running(
    session,
    task: ProcessingTask,
    *,
    step: PipelineStep,
    celery_task_id: str | None = None,
) -> None:
    """把任务标记为某个三阶段正在运行。

    参数:
        session: 当前数据库会话。
        task: 被更新的处理任务。
        step: 当前启动的三阶段。
        celery_task_id: 实际执行阶段的 Celery 任务 id。
    """

    # 单阶段任务启动时写入 celery_task_id，暂停/取消时才能定位正在运行的 Celery 任务。
    if not task.stages:
        task.stages = _init_stages()
    task.status = TaskStatus.running
    task.started_at = task.started_at or datetime.now(timezone.utc)
    task.celery_task_id = celery_task_id or task.celery_task_id
    _set_stage(
        session,
        task,
        step,
        status=TaskStatus.running,
        progress=float((task.stages or {}).get(step.value, {}).get("progress") or 0.0),
        celery_task_id=celery_task_id,
    )
    session.commit()


def _run_mineru_stage(
    session,
    *,
    file_uuid: uuid.UUID,
    task: ProcessingTask,
    file: File,
) -> None:
    """执行 MinerU 解析阶段。

    参数:
        session: 当前数据库会话。
        file_uuid: 待解析文件 id。
        task: 当前处理任务。
        file: 待解析文件记录。
    """

    # MinerU 阶段产出后续所有步骤的事实基础：OCR 块、页图、full.md。
    # 因此重跑 MinerU 前必须清理旧解析产物，防止旧页块和新草稿交叉引用。
    storage_root = settings.STORAGE_ROOT / str(file_uuid)
    storage_root.mkdir(parents=True, exist_ok=True)

    _update_stage(session, task, file, TaskStage.preprocessing, 0.05, ParseStatus.preprocessing)

    file_path = Path(file.storage_path)
    output_dir = storage_root / "mineru_output"
    try:
        result = _run_mineru_parse(session, task, file, file_path, output_dir)
    except BusinessError as exc:
        if file.file_type.value != "docx" or not _should_retry_docx_as_pdf(exc):
            raise
        # DOCX 原生解析失败时，只对“格式/转换类”错误兜底转 PDF；
        # 鉴权、额度、服务不可用这类错误不能靠转 PDF 解决。
        logger.warning(
            "MinerU native DOCX parse failed for file %s, retrying as converted PDF: %s",
            file_uuid,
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

    _update_stage(session, task, file, TaskStage.normalizing, 0.50, ParseStatus.normalizing)

    blocks = normalize_content_list(result.content_list_v2, file_uuid)
    _raise_if_canceled(session, task)
    # 解析产物归一化后再清理旧数据，避免 MinerU 失败时误删已有可用产物。
    clear_file_parse_artifacts(session, file_uuid)
    persist_blocks(session, blocks)
    persist_parsed_pages(
        session,
        file_uuid,
        result.content_list_v2,
        result.full_md,
        str(output_dir),
    )
    _set_stage(session, task, PipelineStep.mineru, status=TaskStatus.succeeded, progress=1.0)
    session.commit()


def _run_split_stage(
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
    _update_stage(session, task, file, TaskStage.splitting, 0.65, ParseStatus.splitting)
    _clear_file_drafts(session, file_uuid)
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
    full_md = _read_full_markdown(session, file_id=file_uuid, storage_root=storage_root)

    def _split_progress(done_pages: int, total_pages: int):
        """更新切题阶段页级进度。

        参数:
            done_pages: 已完成切题的页数。
            total_pages: 本次需要切题的总页数。
        """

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
                on_page_done=_split_progress,
                on_llm_call=_record_llm_call,
            )
        )
    except Exception as exc:
        raise LlmSplitPipelineError(f"LLM切题失败：{str(exc) or type(exc).__name__}") from exc
    _raise_if_canceled(session, task)
    if not candidates:
        # 没切出任何候选题是硬失败，否则后续分类和审核没有可处理对象。
        _fail_task(
            session,
            task,
            file,
            "SPLIT_FAILED",
            "未能从文档中提取到题目，请检查文件格式或内容",
        )
        logger.error("Split returned 0 candidates for file %s", file_uuid)
        return []
    logger.info("Split into %d candidates for file %s", len(candidates), file_uuid)

    _update_stage(session, task, file, TaskStage.binding, 0.85)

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
    _set_stage(session, task, PipelineStep.split, status=TaskStatus.succeeded, progress=1.0)
    session.commit()
    return created_drafts


def _run_classify_stage(
    session,
    *,
    file_uuid: uuid.UUID,
    task_uuid: uuid.UUID,
    task: ProcessingTask,
    file: File,
    draft_ids: list[str],
) -> None:
    """执行草稿知识点和难度分类阶段。

    参数:
        session: 当前数据库会话。
        file_uuid: 草稿所属文件 id。
        task_uuid: 当前处理任务 id。
        task: 当前处理任务。
        file: 文件记录。
        draft_ids: 需要分类的草稿 id 列表。
    """

    # 分类失败不阻断文件进入审核；失败信息会落到草稿元数据状态，交给审核页处理。
    if draft_ids:
        def _classification_progress(done_items: int, total_items: int):
            """更新分类阶段题目级进度。

            参数:
                done_items: 已完成分类的题目数。
                total_items: 需要分类的题目总数。
            """

            # 分类阶段按题目数推进，和任务查询接口里的 current_item/total_items 对齐。
            if total_items <= 0:
                return
            _raise_if_canceled(session, task)
            task.current_stage = TaskStage.classifying
            task.progress = 0.95 + 0.05 * (done_items / total_items)
            _set_stage(
                session,
                task,
                PipelineStep.classify,
                status=TaskStatus.running,
                progress=max(0.0, min(1.0, done_items / total_items)),
            )
            task.current_stage = TaskStage.classifying
            session.commit()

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
                file_uuid,
                len(failed_classifications),
                len(draft_ids),
            )
        logger.info(
            "File %s classification finished: %d succeeded, %d failed",
            file_uuid,
            succeeded_count,
            len(failed_classifications),
        )

    file.parse_status = ParseStatus.review_pending
    file.error_code = None
    file.error_message = None
    _set_stage(
        session,
        task,
        PipelineStep.classify,
        status=TaskStatus.succeeded,
        progress=1.0,
    )
    task.status = TaskStatus.succeeded
    task.current_stage = TaskStage.classifying
    task.progress = 1.0
    task.finished_at = datetime.now(timezone.utc)
    session.commit()


def _has_mineru_artifacts(session, file_uuid: uuid.UUID) -> bool:
    """判断文件是否已有可继续切题的 MinerU 产物。

    参数:
        session: 当前数据库会话。
        file_uuid: 文件 id。

    返回:
        同时存在 OCR 块和页级记录时返回 True。
    """

    # 判断是否可从切题阶段继续：必须同时存在 OCR 块和页级 ParsedPage。
    block_count = session.execute(
        select(func.count(OcrBlock.id)).where(OcrBlock.file_id == file_uuid)
    ).scalar_one()
    page_count = session.execute(
        select(func.count(ParsedPage.id)).where(ParsedPage.file_id == file_uuid)
    ).scalar_one()
    return bool(block_count and page_count)


def _load_draft_ids(session, file_uuid: uuid.UUID) -> list[str]:
    """读取某个文件下的草稿 id 列表。

    参数:
        session: 当前数据库会话。
        file_uuid: 文件 id。

    返回:
        草稿 id 字符串列表。
    """

    # 分类阶段只需要草稿 id 列表，真正草稿内容由批次线程自己的 session 读取。
    return [
        str(draft_id)
        for draft_id in session.execute(
            select(QuestionDraft.id).where(QuestionDraft.file_id == file_uuid)
        ).scalars().all()
    ]


def _target_step_reached(task: ProcessingTask, step: PipelineStep) -> bool:
    """判断当前阶段是否已经达到用户指定的目标阶段。

    参数:
        task: 当前处理任务。
        step: 刚完成或正在判断的三阶段。

    返回:
        当前阶段顺序大于等于 target_step 时返回 True。
    """

    # target_step 让用户只跑到某一阶段停住，例如先完成 MinerU 再稍后切题。
    target_raw = (task.target_step or "").strip().lower()
    if not target_raw:
        return False
    try:
        target = PipelineStep(target_raw)
    except ValueError:
        return False
    return STAGE_ORDER.index(step) >= STAGE_ORDER.index(target)


def _resolve_dispatch_step(
    session,
    task: ProcessingTask,
    file_uuid: uuid.UUID,
) -> PipelineStep | None:
    """根据断点参数和现有产物决定下一步调度阶段。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        file_uuid: 文件 id。

    返回:
        下一步要执行的三阶段；全部完成时返回 None。
    """

    # 调度器根据“用户想从哪一步开始”和“数据库里已有哪类产物”决定下一步。
    # 这让暂停/重试可以安全地从 split 或 classify 继续，而不是盲目重跑全流程。
    stages = _ensure_stages(task)
    retry_from = (task.retry_from or "").strip().lower()

    if retry_from == PipelineStep.classify.value:
        if str((stages.get(PipelineStep.classify.value) or {}).get("status")) == TaskStatus.succeeded.value:
            return None
        if _load_draft_ids(session, file_uuid):
            return PipelineStep.classify
        if _has_mineru_artifacts(session, file_uuid):
            return PipelineStep.split
        return PipelineStep.mineru

    if retry_from == PipelineStep.split.value:
        if str((stages.get(PipelineStep.split.value) or {}).get("status")) == TaskStatus.succeeded.value:
            return PipelineStep.classify
        if _has_mineru_artifacts(session, file_uuid):
            return PipelineStep.split
        return PipelineStep.mineru

    if str((stages.get(PipelineStep.mineru.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.mineru
    if str((stages.get(PipelineStep.split.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.split
    if str((stages.get(PipelineStep.classify.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.classify
    return None


def _mark_dispatcher_active(
    session,
    task: ProcessingTask,
    *,
    celery_task_id: str | None = None,
) -> None:
    """记录调度任务已启动。

    参数:
        session: 当前数据库会话。
        task: 被调度的总任务。
        celery_task_id: 当前调度任务的 Celery id。
    """

    # dispatcher 本身不执行业务，只记录当前 Celery id 并决定下一阶段任务。
    task.started_at = task.started_at or datetime.now(timezone.utc)
    task.celery_task_id = celery_task_id or task.celery_task_id
    session.commit()


def _queue_stage_task(
    session,
    task: ProcessingTask,
    *,
    step: PipelineStep,
    file_id: str,
    task_id: str,
):
    """把某个单阶段任务加入 Celery 队列。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        step: 要入队的三阶段。
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。

    返回:
        Celery 入队结果对象。
    """

    # 阶段任务单独入队，便于暂停/重试时只重跑当前阶段而非整条流水线。
    if step == PipelineStep.mineru:
        result = parse_mineru_task.delay(file_id, task_id)
    elif step == PipelineStep.split:
        result = split_questions_task.delay(file_id, task_id)
    elif step == PipelineStep.classify:
        result = classify_drafts_task.delay(file_id, task_id)
    else:
        raise ValueError(f"Unsupported next step: {step}")
    task.celery_task_id = result.id
    _set_stage(
        session,
        task,
        step,
        status=TaskStatus.queued,
        celery_task_id=result.id,
    )
    session.commit()
    return result


def _queue_dispatcher(
    session,
    task: ProcessingTask,
    *,
    file_id: str,
    task_id: str,
):
    """把调度任务加入 Celery 队列。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。

    返回:
        Celery 入队结果对象。
    """

    # dispatcher 用来串联三阶段；阶段任务完成后会再次入队 dispatcher 决定下一步。
    result = dispatch_import_pipeline.delay(file_id, task_id)
    task.celery_task_id = result.id
    session.commit()
    return result


def _run_pipeline_compat(file_id: str, task_id: str) -> None:
    """顺序执行完整导入流水线的兼容入口。

    参数:
        file_id: 要解析的文件 id。
        task_id: 对应的处理任务 id。
    """

    # 兼容旧的顺序执行入口，E2E 和本地调试仍可一次跑完整链路。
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

        _mark_task_running(session, task, step=PipelineStep.mineru)
        storage_root = settings.STORAGE_ROOT / str(file_uuid)
        storage_root.mkdir(parents=True, exist_ok=True)

        _run_mineru_stage(session, file_uuid=file_uuid, task=task, file=file)
        drafts = _run_split_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
        )
        _run_classify_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
            draft_ids=[str(draft.id) for draft in drafts],
        )
        logger.info("Pipeline completed for file %s: %d drafts created", file_id, len(drafts))
    except PipelineCanceled:
        logger.info("Pipeline canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                step = coarse_step(task.current_stage)
                if step is not None:
                    _set_stage(
                        session,
                        task,
                        step,
                        status=TaskStatus.canceled,
                        error="用户取消导入",
                    )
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


@celery_app.task(bind=True, name="app.tasks.dispatch_import_pipeline")
def dispatch_import_pipeline(self, file_id: str, task_id: str):
    """Celery 调度入口，决定下一阶段并入队。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 调度任务只做“下一步该跑什么”的决策，真正业务执行交给单阶段 Celery task。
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
            logger.info("Dispatcher canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_dispatcher_active(session, task, celery_task_id=current_celery_id)
        _raise_if_canceled(session, task)

        next_step = _resolve_dispatch_step(session, task, file_uuid)
        if next_step is None:
            logger.info("Dispatcher found no remaining steps for file %s", file_id)
            return

        _queue_stage_task(
            session,
            task,
            step=next_step,
            file_id=file_id,
            task_id=task_id,
        )
    except PipelineCanceled:
        logger.info("Dispatcher canceled for file %s", file_id)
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
    except Exception as exc:
        logger.exception("Dispatcher failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "DISPATCH_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.parse_mineru_task")
def parse_mineru_task(self, file_id: str, task_id: str):
    """Celery 单阶段入口，执行 MinerU 解析。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 单独运行 MinerU 阶段，完成后按 target_step 决定停住还是回到 dispatcher。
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
            logger.info("MinerU stage canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_task_running(
            session,
            task,
            step=PipelineStep.mineru,
            celery_task_id=current_celery_id,
        )

        _run_mineru_stage(session, file_uuid=file_uuid, task=task, file=file)
        if task.status in {TaskStatus.failed, TaskStatus.canceled}:
            return
        if _target_step_reached(task, PipelineStep.mineru):
            # 目标只到 MinerU 时，文件保持 uploaded，等待用户在切题阶段继续。
            logger.info("MinerU target reached for file %s", file_id)
            file.parse_status = ParseStatus.uploaded
            file.error_code = None
            file.error_message = None
            task.status = TaskStatus.succeeded
            task.progress = 1.0
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
            return
        _queue_dispatcher(
            session,
            task,
            file_id=file_id,
            task_id=task_id,
        )
    except PipelineCanceled:
        logger.info("MinerU stage canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                _set_stage(
                    session,
                    task,
                    PipelineStep.mineru,
                    status=TaskStatus.canceled,
                    error="用户取消导入",
                )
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
    except Exception as exc:
        logger.exception("MinerU stage failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "MINERU_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.split_questions_task")
def split_questions_task(self, file_id: str, task_id: str):
    """Celery 单阶段入口，执行切题并生成草稿。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 单独运行切题阶段，要求数据库已有 MinerU 产物。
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
            logger.info("Split stage canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_task_running(
            session,
            task,
            step=PipelineStep.split,
            celery_task_id=current_celery_id,
        )

        _run_split_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
        )
        if task.status in {TaskStatus.failed, TaskStatus.canceled}:
            return
        if _target_step_reached(task, PipelineStep.split):
            # 目标只到切题时，草稿已生成但还没分类，文件仍等待后续分类阶段。
            logger.info("Split target reached for file %s", file_id)
            file.parse_status = ParseStatus.uploaded
            file.error_code = None
            file.error_message = None
            task.status = TaskStatus.succeeded
            task.progress = 1.0
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
            return
        _queue_dispatcher(
            session,
            task,
            file_id=file_id,
            task_id=task_id,
        )
    except PipelineCanceled:
        logger.info("Split stage canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                _set_stage(
                    session,
                    task,
                    PipelineStep.split,
                    status=TaskStatus.canceled,
                    error="用户取消导入",
                )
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
        logger.exception("Split stage failed during LLM splitting for file %s", file_id)
        try:
            _fail_task(session, task, file, "LLM_SPLIT_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except Exception as exc:
        logger.exception("Split stage failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "SPLIT_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.classify_drafts_task")
def classify_drafts_task(self, file_id: str, task_id: str):
    """Celery 单阶段入口，执行草稿分类。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 单独运行分类阶段，处理已有草稿并在完成后把文件推进到待审核。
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
            logger.info("Classify stage canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_task_running(
            session,
            task,
            step=PipelineStep.classify,
            celery_task_id=current_celery_id,
        )
        _update_stage(session, task, file, TaskStage.classifying, 0.95, ParseStatus.classifying)

        draft_ids = _load_draft_ids(session, file_uuid)
        _run_classify_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
            draft_ids=draft_ids,
        )
    except PipelineCanceled:
        logger.info("Classify stage canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                _set_stage(
                    session,
                    task,
                    PipelineStep.classify,
                    status=TaskStatus.canceled,
                    error="用户取消导入",
                )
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
    except Exception as exc:
        logger.exception("Classify stage failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "CLASSIFY_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.parse_file_pipeline")
def parse_file_pipeline(self, file_id: str, task_id: str):
    """兼容旧版顺序流水线入口。

    参数:
        file_id: 要解析的文件 id。
        task_id: 对应的处理任务 id。
    """

    # 旧入口保留给测试和本地兼容，新导入页默认走 dispatcher + 单阶段任务。
    _run_pipeline_compat(file_id, task_id)


@celery_app.task(bind=True, name="app.tasks.llm_correct_draft")
def llm_correct_draft(self, draft_id: str, task_id: str):
    """Run LLM correction on a single draft (triggered manually)."""
    # 单题纠错是人工触发的后处理任务，不参与文件三阶段导入进度。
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

        # 调用建议模式纠错器，返回 auto_apply 和 suggestions 两类字段。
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

        # LLM 输出字段名来自不可信题面，只允许写题目内容字段，不能写 workflow/state 列。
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

        # 人工已编辑字段只进入 llm_suggestions，审核员可手动采纳。
        draft.llm_suggestions = result.get("suggestions", {})
        draft.llm_status = LlmStatus.corrected

        # 内容变化后重新计算 hash 和质检问题，避免纠错后仍沿用旧质量结论。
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
