"""仅查询已持久化的词次、搭配和原句，不调用分析器。"""

from collections import defaultdict

from sqlalchemy import ARRAY, Text, and_, any_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Paper, PaperQuestion, Question
from app.models.english_vocabulary import (
    EnglishCollocationOccurrence as Colloc,
    EnglishQuestionSentence as Sentence,
    EnglishWordOccurrence as Word,
)
from app.schemas.english_vocabulary import (
    Example,
    Examples,
    Hit,
    Position,
    Sort,
    Source,
    Suggestion,
    WordPos,
)
from app.services.questions.english_passage import READING, formal_reading_passages
from app.services.questions.english_vocabulary_store import (
    _eligible_question_clause,
    collocation_display_expression,
)

_TESTED = ("option", "word_bank", "given_word")
_VALID_KEY = r"^[a-z ’'-]*[a-z][a-z ’'-]*$"


def _eligible(occ, *columns):
    return (
        select(*columns)
        .select_from(occ)
        .join(Question, Question.id == occ.question_id)
        .where(*_eligible_question_clause())
    )


def _collocations(q: str, *, prefix: bool):
    # 先缩小候选键范围，再从完整命中计算展示众数，避免输入前缀改变展示写法。
    key = Colloc.collocation_key
    pattern = q + "%" if prefix else q
    candidates = select(func.array_agg(func.distinct(key))).where(
        or_(
            key.like(pattern),
            Colloc.display.like(pattern),
            func.lower(Colloc.matched_text).like(pattern),
        )
    )
    display = func.mode().within_group(collocation_display_expression())
    return (
        _eligible(
            Colloc,
            key.label("key"),
            display.label("display"),
            func.count(func.distinct(Colloc.question_id)).label("question_count"),
            or_(key == q, display == q).label("exact"),
        )
        .where(
            key == any_(candidates.scalar_subquery().cast(ARRAY(Text))),
            key.op("~")(_VALID_KEY),
            func.length(key) <= 100,
        )
        .group_by(key)
        .having(or_(key.like(pattern), display.like(pattern)))
    )


async def suggestions(db: AsyncSession, q: str, limit: int) -> list[Suggestion]:
    result = []
    if " " not in q:
        pattern = q + "%"
        candidates = (
            _eligible(
                Word,
                Word.lemma,
                Word.pos,
                func.bool_or(or_(Word.surface == q, Word.lemma == q)).label("exact"),
            )
            .where(or_(Word.lemma.like(pattern), Word.surface.like(pattern)))
            .group_by(Word.lemma, Word.pos)
            .subquery()
        )
        count = func.count(func.distinct(Word.question_id))
        words = (
            _eligible(Word, Word.lemma, Word.pos, candidates.c.exact, count)
            .join(
                candidates,
                and_(Word.lemma == candidates.c.lemma, Word.pos == candidates.c.pos),
            )
            .where(Word.lemma.op("~")(_VALID_KEY), func.length(Word.lemma) <= 100)
            .group_by(Word.lemma, Word.pos, candidates.c.exact)
            .order_by(candidates.c.exact.desc(), count.desc(), Word.lemma, Word.pos)
            .limit(limit)
        )
        for key, pos, exact, n in await db.execute(words):
            result.append(
                Suggestion(
                    kind="word",
                    key=key,
                    display=key,
                    pos=pos,
                    exact=exact,
                    question_count=n,
                )
            )
    collocs = _collocations(q, prefix=True).subquery()
    rows = await db.execute(
        select(collocs)
        .order_by(
            collocs.c.exact.desc(), collocs.c.question_count.desc(), collocs.c.key
        )
        .limit(limit)
    )
    result.extend(Suggestion(kind="collocation", **r) for r in rows.mappings())
    return sorted(
        result, key=lambda x: (not x.exact, -x.question_count, x.key, x.pos or "")
    )[:limit]


async def examples(
    db: AsyncSession,
    *,
    lemma: str | None,
    collocation_key: str | None,
    pos: WordPos | None,
    year: int | None,
    kind: str | None,
    position: Position | None,
    sort: Sort,
    page: int,
    page_size: int,
) -> Examples:
    occ = Word if lemma else Colloc
    key = Word.lemma if lemma else Colloc.collocation_key
    query = _eligible(
        occ,
        occ.question_id,
        Question.question_number,
        Question.english_question_kind,
        occ.sentence_index,
        Sentence.text,
        occ.char_start,
        occ.char_end,
        occ.segment_role,
    ).join(
        Sentence,
        and_(
            Sentence.question_id == occ.question_id,
            Sentence.sentence_index == occ.sentence_index,
        ),
    )
    if pos:
        query = query.where(Word.pos == pos)
    # 原形存在时只取该原形，避免 saw 等既是原形又是其他词的过去式时混入别的词。
    direct = _eligible(occ, key).where(key == (lemma or collocation_key))
    if pos:
        direct = direct.where(Word.pos == pos)
    if await db.scalar(direct.limit(1)):
        query = query.where(key == (lemma or collocation_key))
    elif lemma:
        forms = (
            _eligible(Word, Word.lemma, Word.pos)
            .where(Word.surface == lemma)
            .distinct()
            .subquery()
        )
        query = query.join(
            forms, and_(Word.lemma == forms.c.lemma, Word.pos == forms.c.pos)
        )
    else:
        assert collocation_key
        query = query.where(
            key.in_(
                select(_collocations(collocation_key, prefix=False).subquery().c.key)
            )
        )
    if kind:
        query = query.where(Question.english_question_kind == kind)
    if position:
        tested = occ.segment_role.in_(_TESTED)
        query = query.where(tested if position == "tested" else ~tested)

    # 按命中取一次、出处另取一次，避免卷关联倍增。仅为当前页解析阅读篇标。
    rows = (await db.execute(query.order_by(occ.char_start, occ.char_end))).all()
    sources = defaultdict(list)
    years = set()
    papers = set()
    if rows:
        stmt = (
            select(
                PaperQuestion.question_id,
                PaperQuestion.paper_id,
                Paper.paper_title,
                Paper.exam_year,
                Paper.exam_type,
                Paper.region,
                PaperQuestion.question_no,
                PaperQuestion.source_order,
            )
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .where(PaperQuestion.question_id.in_({r.question_id for r in rows}))
        )
        order = (Paper.paper_title, Paper.id, PaperQuestion.source_order)
        if sort == "year":
            order = (Paper.exam_year.desc().nulls_last(), *order)
        for source in (await db.execute(stmt.order_by(*order))).mappings():
            if source.exam_year is not None:
                years.add(source.exam_year)
            if year is None or source.exam_year == year:
                sources[source.question_id].append(Source.model_validate(source))
                papers.add(source.paper_id)

    grouped = {}
    tested_count = context_count = 0
    for row in rows:
        if year is not None and row.question_id not in sources:
            continue
        index = (row.question_id, row.sentence_index)
        if index not in grouped:
            grouped[index] = Example(
                question_id=row.question_id,
                question_number=row.question_number,
                english_question_kind=row.english_question_kind,
                sentence_index=row.sentence_index,
                text=row.text,
                hits=[],
                sources=sources[row.question_id],
            )
        is_tested = row.segment_role in _TESTED
        tested_count += int(is_tested)
        context_count += int(not is_tested)
        grouped[index].hits.append(
            Hit(
                char_start=row.char_start,
                char_end=row.char_end,
                segment_role=row.segment_role,
                position="tested" if is_tested else "context",
            )
        )

    # 首个出处的插入顺序就是本题在所选排序下的位置，无卷题最后按题库编号排。
    rank = {
        qid: i for i, qid in enumerate(qid for qid, links in sources.items() if links)
    }
    ordered = sorted(
        grouped.values(),
        key=lambda x: (
            rank.get(x.question_id, len(rank)),
            x.question_number,
            x.sentence_index,
        ),
    )
    items = ordered[(page - 1) * page_size : page * page_size]
    passages = await formal_reading_passages(
        db, list({x.question_id for x in items if x.english_question_kind == READING})
    )
    for item in items:
        item.reading_passage = passages.get(item.question_id)
    return Examples(
        paper_count=len(papers),
        question_count=len({x.question_id for x in ordered}),
        occurrence_count=tested_count + context_count,
        tested_count=tested_count,
        context_count=context_count,
        years=sorted(years, reverse=True),
        items=items,
        total=len(ordered),
        page=page,
        page_size=page_size,
    )
