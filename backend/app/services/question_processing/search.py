"""派生检索只消费当前有效投影，向量查询严格使用同一当前空间。"""

from sqlalchemy import select, func

from app.clients.split_constants import QUESTION_RETRIEVAL_EMBEDDING_PURPOSE
from app.models.question_processing import QuestionProcessingRun, QuestionProcessingResult
from app.services.question_processing.jobs import freeze_binding_sync
from app.services.question_processing.pipeline import embed_text
from app.services.metadata.snapshot import MetadataRunFailure
from app.utils.errors import BusinessError, ErrorCode


def latest_status(question_id):
    return (select(QuestionProcessingRun.status).where(QuestionProcessingRun.question_id == question_id)
        .order_by(QuestionProcessingRun.created_at.desc(), QuestionProcessingRun.id.desc()).limit(1)
        .correlate_except(QuestionProcessingRun).scalar_subquery())


async def semantic_query(db, text):
    config = await db.run_sync(lambda sync: freeze_binding_sync(sync, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE))
    if not config:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "语义检索尚未配置独立检索向量模型，请到模型服务中心配置")
    count = await db.scalar(select(func.count()).select_from(QuestionProcessingResult).where(
        QuestionProcessingResult.valid.is_(True), QuestionProcessingResult.embedding.is_not(None),
        QuestionProcessingResult.embedding_space == config["embedding_space"]))
    if not count:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前检索模型空间没有可用索引；请显式分析题目，不会回退为关键词检索")
    try:
        return await embed_text(db, text, config), config["embedding_space"]
    except Exception as exc:
        message = exc.message if isinstance(exc, MetadataRunFailure) else "语义查询模型暂不可用，未回退为关键词检索"
        raise BusinessError(ErrorCode.VALIDATION_ERROR, message) from exc
