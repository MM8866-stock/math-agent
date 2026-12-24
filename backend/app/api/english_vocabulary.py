"""英语词频词典、正式题例句与出处，只读已分析的命中。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_identity
from app.database import get_async_session
from app.models.question import EnglishWrittenKind
from app.schemas.english_vocabulary import Examples, Position, Sort, Suggestion, WordPos
from app.schemas.english_vocabulary import (
    CollocationRanking,
    FamilyRanking,
    FamilyDetail,
    RankingSummary,
    WordFrequency,
    WordRanking,
)
from app.services.questions.english_curriculum import ExcludeLevel
from app.services.questions import (
    english_lookup,
    english_rank_counts,
    english_families,
    english_dictionary as dictionary,
    english_vocabulary_store as store,
)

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


# 排行还会返回原卷中保留了行首项目符号的句型键。只有精确搭配键允许这个前缀。
CollocationKey = Annotated[
    str,
    StringConstraints(max_length=100, pattern=r"^(?:• )?[a-zA-Z ’'-]+$"),
    AfterValidator(normalize),
]


@router.get("/examples")
async def examples(
    lemma: Term | None = None,
    collocation_key: CollocationKey | None = None,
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


class ScopeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year_from: int | None = Field(None, ge=1000, le=9999)
    year_to: int | None = Field(None, ge=1000, le=9999)
    english_question_kind: EnglishWrittenKind | None = None

    @model_validator(mode="after")
    def validate_years(self):
        if self.year_from and self.year_to and self.year_from > self.year_to:
            raise ValueError("起始年份不能晚于结束年份")
        return self


class RankingParams(ScopeParams):
    prefix: Term | None = None
    tested_only: bool = False
    sort_by: store.TopWordsSortBy = "papers"
    page: int = Field(1, ge=1, le=1000000)
    page_size: int = Field(20, ge=1, le=100)
    format: Literal["json", "csv"] = "json"

    def options(self):
        export = self.format == "csv"
        return dict(
            filters=store.RankingFilters(
                self.year_from,
                self.year_to,
                self.english_question_kind,
                self.tested_only,
                self.prefix,
            ),
            sort_by=self.sort_by,
            limit=None if export else self.page_size,
            offset=0 if export else (self.page - 1) * self.page_size,
        )


class WordParams(RankingParams):
    exclude_level: ExcludeLevel = "none"
    pos: WordPos | None = None


CountBound = Annotated[int, Field(ge=0, le=9223372036854775807)]


class TableParams(RankingParams):
    sort_by: Literal["papers", "questions", "occurrences", "tested", "alphabetical"] = (
        "papers"
    )
    sort_dir: Literal["asc", "desc"] | None = None
    min_papers: CountBound | None = None
    max_papers: CountBound | None = None
    min_questions: CountBound | None = None
    max_questions: CountBound | None = None
    min_occurrences: CountBound | None = None
    max_occurrences: CountBound | None = None
    min_tested: CountBound | None = None
    max_tested: CountBound | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        for metric in english_rank_counts.METRICS:
            lower, upper = (
                getattr(self, "min_" + metric),
                getattr(self, "max_" + metric),
            )
            if lower is not None and upper is not None and lower > upper:
                raise ValueError(f"{metric} 最小值不能超过最大值")
        return self

    def options(self):
        bounds = {
            k: v
            for k, v in self.model_dump(exclude_none=True).items()
            if k.startswith(("min_", "max_"))
        }
        return dict(**super().options(), sort_dir=self.sort_dir, bounds=bounds)


class FamilyTableParams(TableParams):
    exclude_level: ExcludeLevel = "none"
    pos: WordPos | None = None


class CollocationParams(TableParams):
    category: str | None = None
    include: Literal["all", "gaokao", "rare", "ungraded"] = "all"


class SummaryParams(ScopeParams):
    exclude_level: ExcludeLevel = "none"
    pos: WordPos | None = None
    prefix: Term | None = None
    tested_only: bool = False


@router.get("/summary")
async def summary(
    params: Annotated[SummaryParams, Query()],
    db: AsyncSession = Depends(get_async_session),
) -> RankingSummary:
    """卷题数按年份和题型统计，排除数按当前单词筛选中的原形与词性组合计。"""
    result = await db.run_sync(
        store.vocabulary_summary,
        store.RankingFilters(**params.model_dump(exclude={"exclude_level", "pos"})),
        exclude_level=params.exclude_level,
        pos=params.pos,
    )
    return RankingSummary(**result, categories=dictionary.CATEGORIES)


async def _csv(items, words: bool, paper_total=None):
    filename = "words.csv" if words else "collocations.csv"
    return Response(
        await run_in_threadpool(dictionary.ranking_csv, items, words, paper_total),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/words", response_model=WordRanking)
async def words(
    params: Annotated[WordParams, Query()],
    db: AsyncSession = Depends(get_async_session),
):
    """原形与词性排行。format=csv 导出当前筛选的所有行，忽略分页。"""
    report = await db.run_sync(
        store.query_top_english_words,
        pos=params.pos,
        exclude_level=params.exclude_level,
        **params.options(),
    )
    items = [WordFrequency(**row) for row in report["items"]]
    if params.format == "csv":
        return await _csv(items, True)
    return WordRanking(
        items=items,
        total=report["distinct_words"],
        excluded_count=report["excluded_count"],
        page=params.page,
        page_size=params.page_size,
    )


@router.get("/collocations", response_model=CollocationRanking)
async def collocations(
    params: Annotated[CollocationParams, Query()],
    db: AsyncSession = Depends(get_async_session),
):
    """按搭配键和句中类别排行，默认全部分级。format=csv 忽略分页。"""
    if params.category is not None and params.category not in dictionary.CATEGORIES:
        raise HTTPException(422, "无效搭配类别")
    report = await db.run_sync(
        english_rank_counts.ranking,
        phrases=True,
        category=params.category,
        include=params.include,
        **params.options(),
    )
    items = await run_in_threadpool(dictionary.collocation_rows, report["items"])
    if params.format == "csv":
        return await _csv(items, False, await _paper_total(db, params))
    return CollocationRanking(
        items=items,
        total=report["total"],
        page=params.page,
        page_size=params.page_size,
    )


async def _paper_total(db, params):
    scope = store.RankingFilters(
        params.year_from, params.year_to, params.english_question_kind
    )
    return (await db.run_sync(store.vocabulary_summary, scope))["paper_count"]


async def _family_csv(items, paper_total, *, members=False):
    content = await run_in_threadpool(
        dictionary.family_csv, items, paper_total=paper_total, members=members
    )
    name = "members" if members else "families"
    return Response(
        content,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


@router.get("/families", response_model=FamilyRanking)
async def families(
    params: Annotated[FamilyTableParams, Query()],
    db: AsyncSession = Depends(get_async_session),
):
    """按词族去重。词性与前缀筛选词族，不缩减匹配词族内的其他成员。"""
    result = await db.run_sync(
        english_rank_counts.ranking,
        pos=params.pos,
        exclude_level=params.exclude_level,
        **params.options(),
    )
    ranking = FamilyRanking(**result, page=params.page, page_size=params.page_size)
    if params.format == "csv":
        return await _family_csv(ranking.items, await _paper_total(db, params))
    return ranking


class FamilyParams(ScopeParams):
    tested_only: bool = False
    category: str | None = None
    export: Literal["members", "collocations"] | None = None


@router.get("/families/{headword}", response_model=FamilyDetail)
async def family_detail(
    headword: Annotated[
        str, StringConstraints(pattern=r"^[a-zA-Z]+(?:-[a-zA-Z]+)*$", max_length=100)
    ],
    params: Annotated[FamilyParams, Query()],
    db: AsyncSession = Depends(get_async_session),
):
    """返回完整成员、年份和按搭配键词元匹配的搭配。类别只筛选搭配表。"""
    if params.category is not None and params.category not in dictionary.CATEGORIES:
        raise HTTPException(422, "无效搭配类别")
    filters = store.RankingFilters(**params.model_dump(exclude={"category", "export"}))
    result = await db.run_sync(
        english_families.detail, headword.lower(), filters, params.category
    )
    if result is None:
        raise HTTPException(404, "未找到该词族")
    result["collocations"] = await run_in_threadpool(
        dictionary.collocation_rows, result["collocations"]
    )
    detail = FamilyDetail(**result, paper_total=await _paper_total(db, params))
    if params.export == "members":
        return await _family_csv(detail.members, detail.paper_total, members=True)
    if params.export == "collocations":
        return await _csv(detail.collocations, False, detail.paper_total)
    return detail
