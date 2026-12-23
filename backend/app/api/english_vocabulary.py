"""英语正式题例句与出处，只读已分析的命中。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_identity
from app.database import get_async_session
from app.models.question import EnglishWrittenKind
from app.schemas.english_vocabulary import Examples, Position, Sort, Suggestion, WordPos
from app.services.questions import english_lookup

router = APIRouter(
    prefix="/english-vocabulary",
    tags=["英语词汇"],
    dependencies=[Depends(get_current_identity)],
)


def normalize(value: str) -> str:
    if not any(c.isalpha() for c in value):
        raise ValueError("请输入英文单词或搭配")
    return " ".join(value.lower().replace("’", "'").split())


Term = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, pattern=r"^[a-zA-Z ’'-]+$"),
    AfterValidator(normalize),
]


@router.get("/suggestions")
async def suggestions(
    q: Term,
    limit: int = Query(12, ge=1, le=30),
    db: AsyncSession = Depends(get_async_session),
) -> list[Suggestion]:
    """按原形、原文词形、搭配键或展示写法前缀检索。题数覆盖候选的全部词形。"""
    return await english_lookup.suggestions(db, q, limit)


@router.get("/examples")
async def examples(
    lemma: Term | None = None,
    collocation_key: Term | None = None,
    pos: WordPos | None = None,
    year: int | None = Query(None, ge=1000, le=9999),
    english_question_kind: EnglishWrittenKind | None = None,
    position: Position | None = None,
    sort: Sort = "year",
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
) -> Examples:
    """原形或搭配键优先，未找到时反查原文词形或规范展示，歧义可先查建议。

    一题多卷列出全部符合年份的出处，卷、题分别去重，命中只计一次。
    未关联卷的题仅在不限年份时保留。按句分页，偏移是 Unicode 码点左闭右开区间。
    """
    if (lemma is None) == (collocation_key is None) or (pos and not lemma):
        raise HTTPException(422, "请指定单词或搭配其中之一，只有单词可以指定词性")
    return await english_lookup.examples(
        db,
        lemma=lemma,
        collocation_key=collocation_key,
        pos=pos,
        year=year,
        kind=english_question_kind,
        position=position,
        sort=sort,
        page=page,
        page_size=page_size,
    )
