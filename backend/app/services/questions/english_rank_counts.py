"""可重建的逐题排行投影。试卷关联和正式题资格始终实时读取。"""

from dataclasses import replace

from sqlalchemy import (
    Integer,
    and_,
    case,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import BIT, JSONB, aggregate_order_by

from app.models.english_vocabulary import (
    EnglishCurriculumOverride as CurriculumOverride,
    EnglishFamilyOverride as FamilyOverride,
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
# 快照表无独立版本列，用 scope 行的 category 标记结构版本，避免误读旧结构。
_SNAPSHOT_SCHEMA = "v3"
# 词族快照按排除档位各存一份。整族被排除的行保留全族数值，用 category 标记。
_EXCLUDE_LEVELS = ("none", "primary", "junior")
_EXCLUDED_FAMILY = "excluded"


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
    positions = func.array_agg(func.distinct(w.c.pos))
    stmt = (
        select(
            w.c.question_id,
            head,
            w.c.lemma,
            func.count(),
            func.count().filter(tested),
            positions,
            positions.filter(tested),
        )
        .select_from(w.outerjoin(mapping, mapping.c.key == w.c.lemma))
        .group_by(w.c.question_id, head, w.c.lemma)
    )
    columns = ("question_id", "headword", "lemma", "total", "tested", "positions", "tested_positions")
    return db.execute(
        insert(Family.__table__).from_select(list(columns), stmt)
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


def family_stats(scope, filters, pos, excluded=frozenset()):
    """按词族聚合。指标、词性、前缀都只取存活成员行。

    没有任何存活成员的族改取全部行并记 alive=false，由调用方计入整族排除数。
    members 按题数、次数降序拼接，首个即主代表词。
    """
    f = Family
    positions = f.tested_positions if filters.tested_only else f.positions
    total = f.tested if filters.tested_only else f.total
    counted = [f.tested > 0] if filters.tested_only else []
    alive = literal(True)
    if excluded:
        kept = f.lemma.not_in(store.in_values(excluded))
        alive_heads = (
            select(f.headword)
            .join_from(f, scope, scope.c.qid == f.question_id)
            .where(*counted, kept)
            .distinct()
            .cte()
        )
        counted.append(or_(kept, f.headword.not_in(select(alive_heads.c.headword))))
        alive = func.bool_or(kept)

    def rows(*columns):
        return select(*columns).join_from(f, scope, scope.c.qid == f.question_id).where(*counted)

    lemmas = (
        rows(
            f.headword,
            f.lemma,
            func.count().label("questions"),
            func.sum(total).label("total"),
        )
        .group_by(f.headword, f.lemma)
        .subquery()
    )
    members = (
        select(
            lemmas.c.headword,
            func.string_agg(
                lemmas.c.lemma,
                aggregate_order_by(
                    literal(_SEPARATOR),
                    lemmas.c.questions.desc(),
                    lemmas.c.total.desc(),
                    lemmas.c.lemma,
                ),
            ).label("members"),
        )
        .group_by(lemmas.c.headword)
        .subquery()
    )
    # 题数 = 行数减去同题同族的多余原形行。多原形的题不到 5%，这样避免带着整卷位串
    # 做 count(distinct) 排序。
    pairs = (
        rows(f.headword, (func.count() - 1).label("extra"))
        .group_by(f.question_id, f.headword)
        .having(func.count() > 1)
        .subquery()
    )
    extras = (
        select(pairs.c.headword, func.sum(pairs.c.extra).label("extra"))
        .group_by(pairs.c.headword)
        .subquery()
    )
    metrics = rows(
        f.headword,
        func.bit_count(func.bit_or(scope.c.mask)).label("paper_count"),
        func.count().label("row_count"),
        func.sum(total).label("total_count"),
        func.sum(f.tested).label("tested_count"),
        alive.label("alive"),
    ).group_by(f.headword)
    if pos:
        metrics = metrics.having(func.bool_or(positions.any(pos)))
    metrics = metrics.subquery()
    stmt = (
        select(
            metrics.c.headword,
            metrics.c.paper_count,
            (metrics.c.row_count - func.coalesce(extras.c.extra, 0))
            .cast(Integer)
            .label("question_count"),
            metrics.c.total_count,
            metrics.c.tested_count,
            metrics.c.alive,
            members.c.members,
        )
        .join_from(metrics, members, members.c.headword == metrics.c.headword)
        .outerjoin(extras, extras.c.headword == metrics.c.headword)
    )
    if filters.prefix:
        stmt = stmt.where(
            or_(
                metrics.c.headword.startswith(filters.prefix, autoescape=True),
                member_prefix(members.c.members, filters.prefix),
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


def _fingerprint(expression, *order_by):
    return select(
        func.coalesce(
            func.string_agg(expression, aggregate_order_by(literal(","), *order_by)), ""
        )
    ).scalar_subquery()


def signature(scope):
    # 题与卷的精确对应关系检测改卷、合并及删题；两张覆写表决定各排除档位的成员，
    # 覆写提交后旧快照随即判为过期，覆写接口无需抢投影表锁。
    return func.concat(
        _fingerprint(
            func.concat(scope.c.qid, ":", scope.c.paper_id), scope.c.qid, scope.c.paper_id
        ),
        "|",
        _fingerprint(
            func.concat(CurriculumOverride.lemma, "=", CurriculumOverride.curriculum_level),
            CurriculumOverride.lemma,
        ),
        "|",
        _fingerprint(
            func.concat(FamilyOverride.lemma, "=", FamilyOverride.headword),
            FamilyOverride.lemma,
        ),
    )


def snapshot_current():
    """快照结构版本与题卷、覆写状态都与当前一致。"""
    return (
        select(Snapshot.detail == signature(store._scope(store.RankingFilters())))
        .where(Snapshot.kind == "scope", Snapshot.category == _SNAPSHOT_SCHEMA)
        .scalar_subquery()
    )


def _family_kind(exclude_level, tested_only):
    kind = "family_tested" if tested_only else "family"
    return kind if exclude_level == "none" else f"{kind}:{exclude_level}"


_SNAPSHOT_COLUMNS = (
    "kind", "term", "category", "detail",
    "paper_count", "question_count", "total_count", "tested_count",
)


def _insert_snapshot(db, stmt):
    db.execute(insert(Snapshot.__table__).from_select(list(_SNAPSHOT_COLUMNS), stmt))


def refresh_snapshot(db, *, force: bool = False, non_blocking: bool = False) -> bool:
    if non_blocking and not db.scalar(select(func.pg_try_advisory_xact_lock(6_210_024_017))):
        return False
    # 锁顺序与单题写入一致。先阻止投影变更，再检查是否已有其他任务完成刷新。
    db.execute(
        text(
            "LOCK TABLE english_family_counts, english_collocation_counts IN SHARE ROW EXCLUSIVE MODE"
        )
    )
    if not force and db.scalar(select(snapshot_current())):
        return True
    db.execute(delete(Snapshot))
    filters = store.RankingFilters()
    # 题卷签名必须最先写入：之后发生的改卷只会让快照判为过期。
    _insert_snapshot(
        db,
        select(
            literal("scope"),
            literal(""),
            literal(_SNAPSHOT_SCHEMA),
            signature(store._scope(filters)),
            *(literal(0) for _ in range(4)),
        ),
    )
    scope = paper_scope(filters)
    resolved = families.resolve_families(db)
    variants = [(filters, False), (replace(filters, tested_only=True), True)]
    for level in _EXCLUDE_LEVELS:
        excluded = families.excluded_lemmas(level, resolved)
        for variant, tested_only in variants:
            f = family_stats(scope, variant, None, excluded).subquery().c
            _insert_snapshot(
                db,
                select(
                    literal(_family_kind(level, tested_only)),
                    f.headword,
                    case((f.alive, ""), else_=_EXCLUDED_FAMILY),
                    f.members,
                    f.paper_count,
                    f.question_count,
                    f.total_count,
                    f.tested_count,
                ),
            )
    phrase_rows = []
    for variant, tested_only in variants:
        p = phrase_stats(scope, variant, None, "all").subquery().c
        phrase_rows.append(
            select(
                literal("phrase_tested" if tested_only else "phrase"),
                p.collocation_key,
                p.category,
                p.display,
                p.paper_count,
                p.question_count,
                p.total_count,
                p.tested_count,
            )
        )
    _insert_snapshot(db, union_all(*phrase_rows))
    return True


def snapshot_stats(
    phrases, category, include, prefix, *, tested_only: bool = False, exclude_level="none"
):
    t = Snapshot
    kind = (
        ("phrase_tested" if tested_only else "phrase")
        if phrases
        else _family_kind(exclude_level, tested_only)
    )
    keys = (
        (t.term.label("collocation_key"), t.category, t.detail.label("display"))
        if phrases
        else (
            t.term.collate("C").label("headword"),
            t.detail.label("members"),
            (t.category != _EXCLUDED_FAMILY).label("alive"),
        )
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
    excluded = frozenset() if phrases else families.excluded_lemmas(exclude_level, resolved)
    page_options = dict(
        phrases=phrases,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
        offset=offset,
        bounds=bounds,
        excluded=excluded,
        resolved=resolved,
    )
    use_snapshot = not pos and filters == store.RankingFilters(
        tested_only=filters.tested_only, prefix=filters.prefix
    )
    if use_snapshot:
        stmt = snapshot_stats(
            phrases,
            category,
            include,
            filters.prefix,
            tested_only=filters.tested_only,
            exclude_level=exclude_level,
        )
        result = _page(db, stmt, valid=snapshot_current(), **page_options)
        if result is not None:
            return result
    scope = paper_scope(filters)
    stmt = (
        phrase_stats(scope, filters, category, include)
        if phrases
        else family_stats(scope, filters, pos, excluded)
    )
    return _page(db, stmt, valid=true(), **page_options)


def _page(
    db, stmt, *, phrases, sort_by, sort_dir, limit, offset, bounds, valid, excluded, resolved
):
    stats = stmt.subquery()
    clauses = []
    for name, value in (bounds or {}).items():
        op, metric = name.split("_", 1)
        col = stats.c[METRICS[metric]]
        clauses.append(col >= value if op == "min" else col <= value)
    columns = [stats]
    allowed = true()
    if not phrases:
        representative = literal(None)
        if excluded:
            # 词头本身被排除时，用题数最多的存活成员代表该族。
            representative = case(
                (
                    stats.c.headword.in_(store.in_values(excluded)),
                    func.split_part(stats.c.members, _SEPARATOR, 1),
                )
            )
        columns.append(representative.label("representative"))
    data = select(*columns).where(*clauses).cte("ranked")
    if not phrases:
        allowed = data.c.alive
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
        if sort_by != "alphabetical":
            primary = c[METRICS[sort_by]]
        elif phrases:
            primary = ties[0]
        else:
            # 字母序按列表实际展示的词排列。
            primary = func.coalesce(c.representative, c.headword).collate("C")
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
            lead = row.representative or row.headword
            unique = row.members.split(_SEPARATOR)
            del item["alive"]
            item.update(
                members=sorted(unique, key=lambda w: (w != lead, w)),
                derived_count=len(set(unique) - {row.headword}),
                curriculum_level=families.member_level(lead, resolved),
                curriculum_source="manual"
                if lead in resolved.curriculum_overrides
                else "default",
            )
        items.append(item)
    return dict(items=items, total=rows[0].total, excluded_count=rows[0].excluded_count)
