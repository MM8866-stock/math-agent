"""派生检索只消费当前有效投影，向量查询严格使用同一当前空间。"""

from sqlalchemy import select, case, and_, or_

from app.clients.split_constants import QUESTION_RETRIEVAL_EMBEDDING_PURPOSE
from app.models.question import Question
from app.models.question_processing import QuestionProcessingRun, QuestionProcessingResult
from app.services.question_processing.jobs import SCHEMA_VERSION, freeze_binding_sync, published_run
from app.services.question_processing.pipeline import embed_text
from app.services.metadata.snapshot import MetadataRunFailure
from app.utils.errors import BusinessError, ErrorCode


def current_protocol():
    return QuestionProcessingRun.input_snapshot["schema_version"].astext == SCHEMA_VERSION


def valid_projection():
    return and_(QuestionProcessingResult.valid.is_(True), select(QuestionProcessingRun.id).where(
        QuestionProcessingRun.id == QuestionProcessingResult.run_id, current_protocol(),
    ).correlate(QuestionProcessingResult).exists())


def latest_status(question_id):
    # 历史 run 保留执行结论；正文编辑撤销投影时，列表与详情一致显示过期。
    invalid_projection = (select(QuestionProcessingResult.question_id).where(
        QuestionProcessingResult.question_id == QuestionProcessingRun.question_id,
        QuestionProcessingResult.valid.is_(False)).correlate(QuestionProcessingRun).exists())
    status = case((or_(~current_protocol(), and_(QuestionProcessingRun.status.in_(("ready", "needs_review")), invalid_projection)), "stale"),
                  else_=QuestionProcessingRun.status)
    return (select(status).where(QuestionProcessingRun.question_id == question_id, published_run())
        .order_by(QuestionProcessingRun.created_at.desc(), QuestionProcessingRun.id.desc()).limit(1)
        .correlate_except(QuestionProcessingRun).scalar_subquery())


def in_retrieval_space(space):
    return and_(
        valid_projection(),
        QuestionProcessingResult.embedding.is_not(None),
        QuestionProcessingResult.embedding_space == space,
    )


async def semantic_query(db, text):
    config = await db.run_sync(lambda sync: freeze_binding_sync(sync, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE))
    if not config:
        raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_MODEL_UNAVAILABLE, "向量模型不可用，请到模型服务中心检查配置")
    available = await db.scalar(select(
        select(QuestionProcessingResult.question_id)
        .join(Question, Question.id == QuestionProcessingResult.question_id)
        .where(Question.merged_into_id.is_(None), in_retrieval_space(config["embedding_space"])).exists()
    ))
    if not available:
        raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_INDEX_UNAVAILABLE, "当前检索模型空间没有可用索引；请显式分析题目，不会回退为关键词检索")
    try:
        vector = await embed_text(db, text, config)
    except Exception as exc:
        message = exc.message if isinstance(exc, MetadataRunFailure) else "语义查询模型暂不可用，未回退为关键词检索"
        raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_QUERY_FAILED, message) from exc
    current = await db.run_sync(lambda sync: freeze_binding_sync(sync, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE))
    if current is None or current["embedding_space"] != config["embedding_space"]:
        raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_QUERY_FAILED, "语义检索空间已变更，请重新查询")
    return vector, config["embedding_space"]
