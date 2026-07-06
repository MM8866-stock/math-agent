"""导入流水线的 MinerU 解析阶段。"""

import asyncio
import logging
import uuid
from pathlib import Path

from app.config import settings
from app.models.file import File, ParseStatus
from app.models.processing_task import PipelineStep, ProcessingTask, TaskStage, TaskStatus
from app.pipeline.docx_converter import DocxConversionError, convert_docx_to_pdf
from app.pipeline.normalizer import (
    clear_file_parse_artifacts,
    normalize_content_list,
    persist_blocks,
    persist_parsed_pages,
)
from app.services.files.stage_state import mark_mineru_external_call_started
from app.tasks.import_pipeline.stage_state import set_stage
from app.tasks.import_pipeline.task_state import fail_task, raise_if_canceled, update_stage
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)


def should_retry_docx_as_pdf(exc: BusinessError) -> bool:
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


def run_mineru_parse(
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
    update_stage(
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
        task.stages = mark_mineru_external_call_started(task.stages, batch_id=batch_id)
        session.commit()

        update_stage(session, task, file, TaskStage.mineru_polling, poll_progress)
        return loop.run_until_complete(client.poll_result(batch_id, output_dir))
    finally:
        loop.close()


def run_mineru_stage(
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

    update_stage(session, task, file, TaskStage.preprocessing, 0.05, ParseStatus.preprocessing)

    file_path = _resolve_import_file_path(file.storage_path)
    output_dir = storage_root / "mineru_output"
    try:
        result = run_mineru_parse(session, task, file, file_path, output_dir)
    except BusinessError as exc:
        if file.file_type.value != "docx" or not should_retry_docx_as_pdf(exc):
            raise
        # DOCX 原生解析失败时，只对“格式/转换类”错误兜底转 PDF；
        # 鉴权、额度、服务不可用这类错误不能靠转 PDF 解决。
        logger.warning(
            "MinerU native DOCX parse failed for file %s, retrying as converted PDF: %s",
            file_uuid,
            exc.message,
        )
        update_stage(session, task, file, TaskStage.preprocessing, 0.15, ParseStatus.preprocessing)
        try:
            fallback_path = convert_docx_to_pdf(file_path, storage_root / "preprocessed")
        except DocxConversionError as convert_exc:
            fail_task(session, task, file, "DOCX_CONVERSION_FAILED", str(convert_exc))
            return
        output_dir = storage_root / "mineru_output_pdf_fallback"
        result = run_mineru_parse(
            session,
            task,
            file,
            fallback_path,
            output_dir,
            submit_progress=0.18,
            poll_progress=0.25,
        )
    raise_if_canceled(session, task)

    file.total_pages = result.total_pages or len(result.content_list_v2)
    session.commit()

    update_stage(session, task, file, TaskStage.normalizing, 0.50, ParseStatus.normalizing)

    blocks = normalize_content_list(result.content_list_v2, file_uuid)
    raise_if_canceled(session, task)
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
    set_stage(session, task, PipelineStep.mineru, status=TaskStatus.succeeded, progress=1.0)
    session.commit()


def _resolve_import_file_path(raw_path: str) -> Path:
    """Resolve a stored import path, tolerating Windows separators in WSL."""

    path = Path(raw_path)
    if path.exists() or "\\" not in raw_path:
        return path

    posix_path = Path(raw_path.replace("\\", "/"))
    if posix_path.exists():
        return posix_path
    return path
