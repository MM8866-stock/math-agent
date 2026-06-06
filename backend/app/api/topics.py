"""Topic endpoints."""

from collections import OrderedDict

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.topic import Topic
from app.schemas.topic import TopicChapter, TopicItem, TopicListResponse
from app.services.classification_seed import TOPIC_SEED

router = APIRouter(prefix="/topics", tags=["topics"])


@router.get("", response_model=TopicListResponse)
async def list_topics(
    subject: str = Query("math"),
    db: AsyncSession = Depends(get_async_session),
):
    """List active topics grouped by chapter."""
    if subject == "math":
        existing = await db.execute(select(Topic).where(Topic.subject == subject).limit(1))
        if existing.scalar_one_or_none() is None:
            for chapter, name, sort_order in TOPIC_SEED:
                db.add(
                    Topic(
                        subject="math",
                        chapter=chapter,
                        name=name,
                        sort_order=sort_order,
                        is_active=True,
                    )
                )
            await db.flush()

    result = await db.execute(
        select(Topic)
        .where(Topic.subject == subject, Topic.is_active.is_(True))
        .order_by(Topic.sort_order)
    )
    chapters: OrderedDict[str, list[TopicItem]] = OrderedDict()
    for topic in result.scalars():
        chapters.setdefault(topic.chapter, []).append(
            TopicItem(
                id=topic.id,
                subject=topic.subject,
                chapter=topic.chapter,
                name=topic.name,
                sort_order=topic.sort_order,
            )
        )
    return TopicListResponse(
        chapters=[
            TopicChapter(chapter=chapter, topics=topics)
            for chapter, topics in chapters.items()
        ]
    )
