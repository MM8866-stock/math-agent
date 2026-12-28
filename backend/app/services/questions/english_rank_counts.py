"""可重建的逐题排行投影。试卷关联和正式题资格始终实时读取。"""

from sqlalchemy import (
    ARRAY,
    union_all,
    Integer,
    Text,
    and_,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import BIT, JSONB, aggregate_order_by

from app.models.english_vocabulary import (
    EnglishCollocationCount as Phrase,
    EnglishCollocationOccurrence as Collocation,
    EnglishCollocationGrade as Grade,
    EnglishFamilyCount as Family,
    EnglishRankSnapshot as Snapshot,
    EnglishWordOccurrence as Word,
)
from app.services.questions import (
    english_families as families,
    english_vocabulary_store as store,
)


# 原形不含控制字符。按成员边界匹配前缀，不允许词中子串命中。
_SEPARATOR = "\x1f"
# 快照表无独立版本列，用 scope 行的 category 标记结构版本，避免旧快照误命中 tested_only。
_SNAPSHOT_SCHEMA = "v2"


def member_prefix(members, prefix):
    return members.op("~")("(^|" + _SEPARATOR + ")" + prefix)


def clear(db, question_id):
    for table in (Family, Phrase):
        db.execute(delete(table).where(table.question_id == question_id))
    db.execute(delete(Snapshot).where(Snapshot.kind == "scope"))


def _insert_family_counts(db, *, question_ids=None, resolved=None) -> int:
    links = (resolved or families.resolve_families(db)).heads
    words = select(Word.lemma, Word.question_id, Word.segment_role, Word.pos)
    keys = select(Word.lemma).distinct()
    if question_ids is not None:
        if not question_ids:
            return 0
        words = words.where(Word.question_id.in_(question_ids))
        keys = keys.where(Word.question_id.in_(question_ids))
    # 映射覆盖全词典，数据库只接收本次实际命中的原形。
    heads = {w: links[w] for w in db.scalars(keys) if w in links}
    mapping = func.jsonb_each_text(literal(heads, type_=JSONB)).table_valued(
        "key", "value"
    )
    w = words.subquery()
    head = func.coalesce(mapping.c.value, w.c.lemma).collate("C")
    tested = w.c.segment_role.in_(store.TESTED_ROLES)
    members = func.array_agg(func.distinct(w.c.lemma))
    positions = func.array_agg(func.distinct(w.c.pos))
    stmt = (
        select(
            w.c.question_id,
            head,
            func.count(),
            func.count().filter(tested),
            members,
            members.filter(tested),
            positions,
            positions.filter(tested),
        )
        .select_from(w.outerjoin(mapping, mapping.c.key == w.c.lemma))
        .group_by(w.c.question_id, head)
    )
    return db.execute(
        insert(Family.__table__).from_select(list(Family.__table__.columns), stmt)
    ).rowcount


def rebuild_families_for_lemmas(db, lemmas) -> int:
    """词族人工覆写变更后，按受影响原形增量重建相关题目的词族投影并失效快照。"""
    targets = sorted({w for w in lemmas if w})
    if not targets:
        return 0
    db.flush()
    db.execute(text("LOCK TABLE english_family_counts IN SHARE ROW EXCLUSIVE MODE"))
    qids = list(
        db.scalars(
            select(Word.question_id).where(Word.lemma.in_(targets)).distinct()
        )
    )
    if not qids:
        return 0
    db.execute(delete(Family).where(Family.question_id.in_(qids)))
    db.execute(delete(Snapshot).where(Snapshot.kind == "scope"))
    return _insert_family_counts(db, question_ids=qids)


def rebuild(db, question_id=None):
    """全量重建与单题更新互斥，事务由调用方提交。"""
    db.flush()
    if question_id is None:
        db.execute(
            text(
                "LOCK TABLE english_family_counts, english_collocation_counts IN SHARE ROW EXCLUSIVE MODE"
            )
        )
        for table in (Family, Phrase):
            db.execute(delete(table))
    else:
        clear(db, question_id)

    count = _insert_family_counts(
        db, question_ids=None if question_id is None else [question_id]
    )
    c = Collocation
    displays = func.array_agg(store.collocation_display_expression())
    stmt = select(
        c.question_id,
        c.collocation_key,
        c.category,
        displays,
        displays.filter(c.segment_role.in_(store.TESTED_ROLES)),
    ).group_by(c.question_id, c.collocation_key, c.category)
    if question_id is not None:
        stmt = stmt.where(c.question_id == question_id)
    phrases = db.execute(
        insert(Phrase.__table__).from_select(list(Phrase.__table__.columns), stmt)
    ).rowcount
    if question_id is None:
        refresh_snapshot(db, force=True)
    return count, phrases


def paper_scope(filters):
    # 对当前范围的卷做稠密编号，按题合并为等长位串。无卷题用全零串。
    s = store._scope(filters)
    numbered = select(
        s.c.qid, s.c.paper_id, func.dense_rank().over(order_by=s.c.paper_id).label("n")
    ).subquery()
    bits = func.repeat("0", func.max(numbered.c.n).over().cast(Integer)).cast(
        BIT(varying=True)
    )
    mask = func.set_bit(
        bits,
        (numbered.c.n - 1).cast(Integer),
        numbered.c.paper_id.is_not(None).cast(Integer),
    )
    row = select(numbered.c.qid, mask.label("mask")).subquery()
    return (
        select(row.c.qid, func.bit_or(row.c.mask).label("mask"))
        .group_by(row.c.qid)
        .cte("paper_scope")
        .prefix_with("MATERIALIZED")
    )


def family_stats(scope, filters, pos):
    f = Family
    members = f.tested_members if filters.tested_only else f.members
    positions = f.tested_positions if filters.tested_only else f.positions
    total = f.tested if filters.tested_only else f.total
    stmt = (
        select(
            f.headword,
            func.bit_count(func.bit_or(scope.c.mask)).label("paper_count"),
            func.count().label("question_count"),
            func.sum(total).label("total_count"),
            func.sum(f.tested).label("tested_count"),
            func.string_agg(
                func.array_to_string(members, _SEPARATOR), _SEPARATOR
            ).label("members"),
        )
        .join_from(f, scope, scope.c.qid == f.question_id)
        .group_by(f.headword)
    )
    if filters.tested_only:
        stmt = stmt.where(f.tested > 0)
    if pos:
        stmt = stmt.having(func.bool_or(positions.any(pos)))
    if filters.prefix:
        stmt = stmt.having(
            or_(
                f.headword.startswith(filters.prefix, autoescape=True),
                func.bool_or(
                    member_prefix(
                        func.array_to_string(members, _SEPARATOR), filters.prefix
                    )
                ),
            )
        )
    return stmt


def phrase_stats(scope, filters, category, include):
    p = Phrase
    displays = p.tested_displays if filters.tested_only else p.displays
    forms = (
        func.unnest(displays).table_valued("form", with_ordinality="n").render_derived()
    )
    display = func.mode().within_group(forms.c.form)
    stmt = (
        select(
            p.collocation_key,
            p.category,
            display.label("display"),
            func.bit_count(func.bit_or(scope.c.mask)).label("paper_count"),
            func.count().filter(forms.c.n == 1).label("question_count"),
            func.count().label("total_count"),
            func.count()
            .filter(forms.c.n <= func.cardinality(p.tested_displays))
            .label("tested_count"),
            Grade.verdict.label("verdict"),
            Grade.source.label("grade_source"),
        )
        .join_from(p, scope, scope.c.qid == p.question_id)
        .join(forms, true())
        .outerjoin(
            Grade,
            and_(
                Grade.collocation_key == p.collocation_key,
                store.effective_grade_clause(Grade),
            ),
        )
        .group_by(p.collocation_key, p.category, Grade.verdict, Grade.source)
    )
    if category:
        stmt = stmt.where(p.category == category)
    if filters.prefix:
        stmt = stmt.having(
            or_(
                p.collocation_key.startswith(filters.prefix, autoescape=True),
                display.startswith(filters.prefix, autoescape=True),
            )
        )
    if include != "all":
        stmt = stmt.where(
            Grade.verdict.is_(None)
            if include == "ungraded"
            else Grade.verdict == include
        )
    return stmt


METRICS = {
    "papers": "paper_count",
    "questions": "question_count",
    "occurrences": "total_count",
    "tested": "tested_count",
}


def signature(scope):
    # 全范围不按年份分组，题与卷的精确对应关系即可检测改卷、合并及删题。
    pair = func.concat(scope.c.qid, ":", scope.c.paper_id)
    return select(
        func.coalesce(
            func.string_agg(
                pair, aggregate_order_by(literal(","), scope.c.qid, scope.c.paper_id)
            ),
            "",
        )
    ).scalar_subquery()


def _unique_members(cols):
    members = (
        func.unnest(func.string_to_array(cols.members, _SEPARATOR))
        .table_valued("lemma")
        .render_derived()
    )
    return (
        select(func.string_agg(func.distinct(members.c.lemma), _SEPARATOR))
        .select_from(members)
        .correlate(cols.headword.table)
        .scalar_subquery()
    )


def refresh_snapshot(db, *, force: bool = False, non_blocking: bool = False) -> bool:
    if non_blocking and not db.scalar(select(func.pg_try_advisory_xact_lock(6_210_024_017))):
        return False
    # 锁顺序与单题写入一致。先阻止投影变更，再检查是否已有其他任务完成刷新。
    db.execute(
        text(
            "LOCK TABLE english_family_counts, english_collocation_counts IN SHARE ROW EXCLUSIVE MODE"
        )
    )
    if not force and db.scalar(
        select(
            Snapshot.detail == signature(store._scope(store.RankingFilters()))
        ).where(Snapshot.kind == "scope", Snapshot.category == _SNAPSHOT_SCHEMA)
    ):
        return True
    db.execute(delete(Snapshot))
    filters = store.RankingFilters()
    tested_filters = store.RankingFilters(tested_only=True)
    scope = paper_scope(filters)
    f = family_stats(scope, filters, None).subquery().c
    ft = family_stats(scope, tested_filters, None).subquery().c
    p = phrase_stats(scope, filters, None, "all").subquery().c
    pt = phrase_stats(scope, tested_filters, None, "all").subquery().c
    # 同一条 SQL 读取同一 MVCC 快照，避免把另一个时点的题卷签名写入。
    stmt = union_all(
        select(
            literal("scope"),
            literal(""),
            literal(_SNAPSHOT_SCHEMA),
            signature(store._scope(filters)),
            literal(0),
            literal(0),
            literal(0),
            literal(0),
        ),
        select(
            literal("family"),
            f.headword,
            literal(""),
            _unique_members(f),
            f.paper_count,
            f.question_count,
            f.total_count,
            f.tested_count,
        ),
        select(
            literal("family_tested"),
            ft.headword,
            literal(""),
            _unique_members(ft),
            ft.paper_count,
            ft.question_count,
            ft.total_count,
            ft.tested_count,
        ),
        select(
            literal("phrase"),
            p.collocation_key,
            p.category,
            p.display,
            p.paper_count,
            p.question_count,
            p.total_count,
            p.tested_count,
        ),
        select(
            literal("phrase_tested"),
            pt.collocation_key,
            pt.category,
            pt.display,
            pt.paper_count,
            pt.question_count,
            pt.total_count,
            pt.tested_count,
        ),
    )
    db.execute(
        insert(Snapshot.__table__).from_select(list(Snapshot.__table__.columns), stmt)
    )
    return True


def snapshot_stats(phrases, category, include, prefix, *, tested_only: bool = False):
    t = Snapshot
    kind = (
        ("phrase_tested" if tested_only else "phrase")
        if phrases
        else ("family_tested" if tested_only else "family")
    )
    keys = (
        (t.term.label("collocation_key"), t.category, t.detail.label("display"))
        if phrases
        else (t.term.collate("C").label("headword"), t.detail.label("members"))
    )
    stmt = select(
        *keys,
        t.paper_count,
        t.question_count,
        t.total_count,
        t.tested_count,
        *((Grade.verdict.label("verdict"), Grade.source.label("grade_source")) if phrases else ()),
    ).where(t.kind == kind)
    if phrases:
        stmt = stmt.outerjoin(
            Grade,
            and_(
                Grade.collocation_key == t.term,
                store.effective_grade_clause(Grade),
            ),
        )
    if prefix:
        detail_match = (
            t.detail.startswith(prefix, autoescape=True)
            if phrases
            else member_prefix(t.detail, prefix)
        )
        stmt = stmt.where(or_(t.term.startswith(prefix, autoescape=True), detail_match))
    if category:
        stmt = stmt.where(t.category == category)
    if include != "all" and phrases:
        stmt = stmt.where(
            Grade.verdict.is_(None)
            if include == "ungraded"
            else Grade.verdict == include
        )
    return stmt


def ranking(
    db,
    *,
    filters,
    sort_by,
    limit,
    offset,
    sort_dir=None,
    bounds=None,
    phrases=False,
    pos=None,
    exclude_level="none",
    category=None,
    include="all",
):
    resolved = None if phrases else families.resolve_families(db)
    use_snapshot = not pos and filters == store.RankingFilters(
        tested_only=filters.tested_only, prefix=filters.prefix
    )
    if use_snapshot:
        stmt = snapshot_stats(
            phrases, category, include, filters.prefix, tested_only=filters.tested_only
        )
        valid = (
            select(Snapshot.detail == signature(store._scope(filters)))
            .where(Snapshot.kind == "scope", Snapshot.category == _SNAPSHOT_SCHEMA)
            .scalar_subquery()
        )
        result = _page(
            db,
            stmt,
            phrases,
            sort_by,
            sort_dir,
            limit,
            offset,
            bounds,
            exclude_level,
            valid,
            resolved=resolved,
        )
        if result is not None:
            return result
    scope = paper_scope(filters)
    stmt = (
        phrase_stats(scope, filters, category, include)
        if phrases
        else family_stats(scope, filters, pos)
    )
    return _page(
        db,
        stmt,
        phrases,
        sort_by,
        sort_dir,
        limit,
        offset,
        bounds,
        exclude_level,
        true(),
        resolved=resolved,
    )


def _page(
    db, stmt, phrases, sort_by, sort_dir, limit, offset, bounds, exclude_level, valid, *, resolved=None
):
    stats = stmt.subquery()
    clauses = []
    for name, value in (bounds or {}).items():
        op, metric = name.split("_", 1)
        col = stats.c[METRICS[metric]]
        clauses.append(col >= value if op == "min" else col <= value)
    data = select(stats).where(*clauses).cte("ranked")
    allowed = true()
    if exclude_level != "none":
        allowed = data.c.headword.not_in(
            select(
                func.unnest(
                    literal(
                        families.excluded_heads(exclude_level, resolved=resolved),
                        type_=ARRAY(Text),
                    )
                )
            )
        )
    totals = (
        select(
            func.count().filter(allowed).label("total"),
            func.count().filter(~allowed).label("excluded_count"),
        )
        .select_from(data)
        .subquery()
    )

    def order(c):
        ties = (
            [func.lower(c.display).collate("C"), c.collocation_key, c.category]
            if phrases
            else [c.headword]
        )
        primary = ties[0] if sort_by == "alphabetical" else c[METRICS[sort_by]]
        ascending = sort_dir == "asc" or (not sort_dir and sort_by == "alphabetical")
        return [primary.asc() if ascending else primary.desc(), *ties]

    page = (
        select(data)
        .where(allowed)
        .order_by(*order(data.c))
        .offset(offset)
        .limit(limit)
        .subquery()
    )
    rows = (
        db.execute(
            select(totals, page, valid.label("valid"))
            .select_from(totals.outerjoin(page, true()))
            .order_by(*order(page.c))
        )
        .mappings()
        .all()
    )
    if not rows[0].valid:
        return None
    items = []
    for row in rows:
        if row.total_count is None:
            continue
        item = dict(row)
        del item["valid"], item["total"], item["excluded_count"]
        if not phrases:
            unique = set(row.members.split(_SEPARATOR))
            curr_overrides = resolved.curriculum_overrides if resolved is not None else {}
            item.update(
                members=sorted(unique, key=lambda w: (w != row.headword, w)),
                derived_count=len(unique - {row.headword}),
                curriculum_level=families.family_level(row.headword, resolved=resolved),
                curriculum_source="manual" if row.headword in curr_overrides else "default",
            )
        items.append(item)
    return dict(items=items, total=rows[0].total, excluded_count=rows[0].excluded_count)
