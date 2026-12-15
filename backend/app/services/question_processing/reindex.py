"""显式重建已索引的派生投影，验证同空间查询后原子发布。"""

import uuid
from collections import Counter

from sqlalchemy import select, text, update

from app.clients.split_constants import QUESTION_RETRIEVAL_EMBEDDING_PURPOSE
from app.models import ModelBinding, ModelProvider
from app.models.question_processing import QuestionProcessingResult
from app.services.metadata.snapshot import MetadataRunFailure, canonical_hash
from app.services.question_processing.jobs import freeze_binding_sync
from app.services.question_processing.pipeline import embed_text
from app.services.question_processing.search import in_retrieval_space, valid_projection
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import new_trace_id, trace_context


async def _target(db):
    config = await db.run_sync(lambda sync: freeze_binding_sync(sync, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE))
    if config is None:
        raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_MODEL_UNAVAILABLE, "当前向量模型不可用")
    return config


async def _outdated_projections(db, space):
    result = QuestionProcessingResult
    rows = await db.execute(
        select(result.question_id, result.run_id, result.content_hash, result.search_text, result.embedding_space)
        .where(valid_projection(), result.embedding.is_not(None), result.embedding_space.is_distinct_from(space))
        .order_by(result.question_id)
    )
    return rows.all()


async def reindex(db, *, confirmation=None):
    """预览不出站；确认目标后生成派生文档向量，失败或中断时保留原有投影。"""
    config = await _target(db)
    space = config["embedding_space"]
    rows = await _outdated_projections(db, space)
    plan = canonical_hash({
        "target": config,
        "projections": [
            (str(row.question_id), str(row.run_id), row.content_hash, row.embedding_space)
            for row in rows
        ],
    })
    summary = {
        "target_space": space,
        "model_name": config["model_name"],
        "source_spaces": dict(Counter(row.embedding_space or "" for row in rows)),
        "projection_count": len(rows),
    }
    if confirmation is None:
        return {**summary, "status": "preview", "confirmation": plan}
    if plan != confirmation:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "派生索引目标或范围已改变，请重新预览")
    if not rows:
        return {**summary, "status": "up_to_date"}

    # 模型出站期间没有业务写入。生成的向量暂存在本进程，取消、异常均不可见。
    await db.commit()
    trace_id = new_trace_id()
    with trace_context(trace_id, stage="question_retrieval.reindex"):
        vectors = {}
        for row in rows:
            try:
                vectors[row.question_id] = await embed_text(db, row.search_text, config)
            except MetadataRunFailure as exc:
                raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_QUERY_FAILED, exc.message) from exc
            await db.commit()

        async with db.begin():
            # 与原题重建使用相同的绑定 → 服务商锁序。投影锁只覆盖校验和最终写入。
            await db.get(ModelBinding, uuid.UUID(config["binding_id"]), with_for_update=True, populate_existing=True)
            await db.get(ModelProvider, uuid.UUID(config["provider_id"]), with_for_update=True, populate_existing=True)
            if await _target(db) != config:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "向量模型已改变，派生索引未切换")
            await db.execute(text("LOCK TABLE question_processing_results IN SHARE ROW EXCLUSIVE MODE"))
            if await _outdated_projections(db, space) != rows:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "派生文档集已改变，索引未切换")
            result = QuestionProcessingResult
            await db.execute(
                update(result),
                [
                    {"question_id": question_id, "embedding": vector, "embedding_space": space, "index_error": None}
                    for question_id, vector in vectors.items()
                ],
            )
            # 在提交前走同一过滤与余弦比较，确认新空间可以命中。
            first_vector = next(iter(vectors.values()))
            hit = await db.scalar(
                select(result.question_id).where(in_retrieval_space(space))
                .order_by(result.embedding.cosine_distance(first_vector)).limit(1)
            )
            if hit is None:
                raise BusinessError(ErrorCode.QUESTION_RETRIEVAL_INDEX_UNAVAILABLE, "无法查询新派生索引")
    return {**summary, "status": "completed"}
