"""题目草稿手动分类服务。"""

import asyncio
import uuid

from app.database import SyncSessionLocal
from app.models.question_draft import QuestionDraft
from app.schemas.draft import DraftClassifyResponse
from app.services.classification_service import (
    ClassificationError,
    apply_classification_to_draft,
)
from app.utils.errors import BusinessError, ErrorCode


async def classify_draft_in_thread(draft_id: uuid.UUID) -> DraftClassifyResponse:
    """手动重跑单个草稿的知识点和难度分类。

    参数:
        draft_id: 草稿编号。

    返回:
        最新分类状态、知识点、难度和错误信息。

    异常:
        BusinessError: 草稿不存在或分类服务失败。
    """

    def _classify_sync() -> DraftClassifyResponse:
        """在线程中执行同步分类服务。

        返回:
            分类后的草稿元数据响应。

        异常:
            BusinessError: 草稿不存在或分类服务失败。
        """

        # 同步数据库会话和同步 LLM 客户端带重试退避，必须放到线程里，避免阻塞异步接口事件循环。
        with SyncSessionLocal() as sync_session:
            draft = sync_session.get(QuestionDraft, draft_id)
            if not draft:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")
            try:
                apply_classification_to_draft(
                    sync_session,
                    draft,
                    file_id=draft.file_id,
                    task_id=None,
                    force_llm=False,
                )
            except ClassificationError as exc:
                sync_session.commit()
                raise BusinessError(
                    ErrorCode.LLM_SERVICE_UNAVAILABLE,
                    f"LLM classification failed: {str(exc) or type(exc).__name__}",
                ) from exc
            sync_session.commit()
            return DraftClassifyResponse(
                draft_id=draft.id,
                classification_status=draft.classification_status.value,
                metadata_status=draft.metadata_status.value,
                primary_topic_id=draft.primary_topic_id,
                knowledge_points=draft.knowledge_points,
                difficulty=draft.difficulty,
                difficulty_score=draft.difficulty_score,
                difficulty_label=draft.difficulty_label,
                difficulty_meta=draft.difficulty_meta,
                classification_error=draft.classification_error,
            )

    return await asyncio.to_thread(_classify_sync)
