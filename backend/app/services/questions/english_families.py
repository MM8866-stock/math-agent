"""基于离线派生关系的词族统计。无映射的新原形自动独立成族。"""

from collections import defaultdict
from functools import cache
import gzip
from collections.abc import Mapping
import json
from pathlib import Path

from sqlalchemy import ARRAY, Text, and_, func, literal, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased

from app.models.english_vocabulary import EnglishWordOccurrence as Word
from app.services.questions import english_vocabulary_store as store
from app.services.questions.english_curriculum import (
    LEVEL_LABELS,
    curriculum_level,
    excluded_lemmas,
)


class FamilyLinks(Mapping):
    """只常驻词头和压缩前的行记录，详情按需解码证据。"""

    def __init__(self, stream):
        self.heads = {}
        self.records = {}
        for line in stream:
            word, _, head, _, _ = json.loads(line)
            self.heads[word] = head
            self.records[word] = line

    def __len__(self):
        return len(self.heads)

    def __iter__(self):
        return iter(self.heads)

    def __getitem__(self, word):
        _, root, head, depth, evidence = json.loads(self.records[word])
        return dict(root=root, head=head, depth=depth, evidence=evidence)


@cache
def family_index():
    data_dir = Path(__file__).resolve().parents[2] / "data/english"
    path = data_dir / "word_families.jsonl.gz"
    with gzip.open(path, "rb") as stream:
        links = FamilyLinks(stream)
    compiled_records = dict(links.records)
    # 逐词复判结果是最高优先级。未复判词沿用离线词典，若其词头已复判则跟随复判词头。
    with gzip.open(data_dir / "reviewed_families.json.gz", "rt", encoding="utf-8") as stream:
        reviewed = json.load(stream)
    for lemma, head in reviewed.items():
        if lemma == head:
            links.heads.pop(lemma, None)
            links.records.pop(lemma, None)
        else:
            links.heads[lemma] = head
            old = json.loads(compiled_records[lemma]) if lemma in compiled_records else None
            old_root = old[1] if old else None
            old_head = old[2] if old else None
            if old and (old_head == head or reviewed.get(old_head) == head):
                payload = [lemma, old_root, head, old[3], old[4]]
            else:
                payload = [lemma, head, head, 1, {"audit": ["reviewed"]}]
            links.records[lemma] = json.dumps(payload).encode()
    # 未复判词只能沿离线词典的逐级父词向上，直到遇到复判成员；否则保持独立词头。
    for lemma in list(links.heads):
        if lemma in reviewed:
            continue
        current = lemma
        seen = set()
        while current in links.records and current not in reviewed and current not in seen:
            seen.add(current)
            current = json.loads(links.records[current])[1]
        if current in reviewed:
            links.heads[lemma] = reviewed[current]
        else:
            links.heads.pop(lemma, None)
            links.records.pop(lemma, None)
    # 对外只保留最终词头和直接证据，避免把压缩文件内部链条暴露为词头。
    for lemma, head in links.heads.items():
        record = json.loads(links.records[lemma])
        links.records[lemma] = json.dumps(
            [lemma, record[1], head, 1, record[4]], separators=(",", ":")
        ).encode()
    groups = defaultdict(list)
    for lemma, head in reviewed.items():
        groups[head].append(lemma)
    for lemma, head in links.heads.items():
        groups[head].append(lemma)
    levels = {}
    for head, children in groups.items():
        level = curriculum_level(head)
        if level == "unlisted":
            level = min(map(curriculum_level, children), key=list(LEVEL_LABELS).index)
        levels[head] = level
    return links, groups, levels


def family_level(head):
    return family_index()[2].get(head, curriculum_level(head))


@cache
def excluded_heads(stage):
    excluded = set(excluded_lemmas(stage))
    if stage != "none":
        for head, level in family_index()[2].items():
            if level == "primary" or (stage == "junior" and level == "junior"):
                excluded.add(head)
    return sorted(excluded)


def counts(scope, word=Word):
    first = scope.c.rn == 1
    return (
        func.count(func.distinct(scope.c.paper_id)).label("paper_count"),
        func.count(func.distinct(word.question_id)).label("question_count"),
        func.count().filter(first).label("total_count"),
        func.count()
        .filter(and_(first, word.segment_role.in_(store.TESTED_ROLES)))
        .label("tested_count"),
    )


def ranking(db: Session, *, filters, sort_by, limit, offset, pos, exclude_level):
    links, _, _ = family_index()
    mapping = func.jsonb_each_text(literal(links.heads, type_=JSONB)).table_valued(
        "key", "value"
    )
    head = func.coalesce(mapping.c.value, Word.lemma).collate("C").label("headword")
    scope = store._scope(filters)
    stmt = (
        select(
            head,
            *counts(scope),
            func.array_agg(func.distinct(Word.lemma.collate("C"))).label("members"),
        )
        .select_from(Word)
        .join(scope, scope.c.qid == Word.question_id)
        .outerjoin(mapping, mapping.c.key == Word.lemma)
        .group_by(head)
    )
    if filters.tested_only:
        stmt = stmt.where(Word.segment_role.in_(store.TESTED_ROLES))
    if pos:
        stmt = stmt.having(func.bool_or(Word.pos == pos))
    if filters.prefix:
        stmt = stmt.having(
            or_(
                head.startswith(filters.prefix, autoescape=True),
                func.bool_or(Word.lemma.startswith(filters.prefix, autoescape=True)),
            )
        )
    stats = stmt.cte("families")
    allowed = true()
    if exclude_level != "none":
        allowed = stats.c.headword.not_in(
            select(
                func.unnest(literal(excluded_heads(exclude_level), type_=ARRAY(Text)))
            )
        )
    totals = (
        select(
            func.count().filter(allowed).label("total"),
            func.count().filter(~allowed).label("excluded_count"),
        )
        .select_from(stats)
        .subquery()
    )

    def order(c):
        return [x.desc() for x in store.frequency_order(c, sort_by)] + [c.headword]

    page = (
        select(stats)
        .where(allowed)
        .order_by(*order(stats.c))
        .offset(offset)
        .limit(limit)
        .subquery()
    )
    rows = (
        db.execute(
            select(totals, page)
            .select_from(totals.outerjoin(page, true()))
            .order_by(*order(page.c))
        )
        .mappings()
        .all()
    )
    items = []
    for row in rows:
        if row.headword is None:
            continue
        item = dict(row)
        item.pop("total")
        item.pop("excluded_count")
        members = sorted(row.members, key=lambda w: (w != row.headword, w))
        items.append(
            {
                **item,
                "members": members,
                "derived_count": len(set(members) - {row.headword}),
                "curriculum_level": family_level(row.headword),
            }
        )
    return dict(items=items, total=rows[0].total, excluded_count=rows[0].excluded_count)


def detail(db: Session, head: str, filters: store.RankingFilters, category: str | None):
    links, groups, _ = family_index()
    if head in links:
        return None
    family = (head, *groups.get(head, ()))
    scope = store._scope(filters)
    matched = select(Word.question_id, Word.segment_role).where(Word.lemma.in_(family))
    if filters.tested_only:
        matched = matched.where(Word.segment_role.in_(store.TESTED_ROLES))
    word = aliased(Word, matched.cte("matched").prefix_with("MATERIALIZED"))
    stmt = (
        select(
            scope.c.exam_year,
            func.grouping(scope.c.exam_year).label("overall"),
            *counts(scope, word),
        )
        .select_from(word)
        .join(scope, scope.c.qid == word.question_id)
        .group_by(func.rollup(scope.c.exam_year))
    )
    rows = db.execute(stmt).mappings().all()
    total = next(r for r in rows if r.overall)
    if not total.total_count and not db.scalar(
        select(Word.question_id)
        .join(store.Question, store.Question.id == Word.question_id)
        .where(Word.lemma.in_(family), *store._eligible_question_clause())
        .limit(1)
    ):
        return None
    options = dict(
        filters=filters,
        sort_by="papers",
        limit=None,
        offset=0,
        include="all",
        family=family,
    )
    members = store._ranking(db, words=True, group=None, **options)
    for member in members:
        edge = links.get(member["lemma"], {})
        member["derived_from"] = edge.get("root")
        evidence = edge.get("evidence", {})
        if isinstance(evidence, dict):
            member["evidence"] = [
                f"{name}: {proof[0]} ({proof[1]})" if isinstance(proof, (list, tuple)) and len(proof) >= 2 else f"{name}: {proof}"
                for name, proof in evidence.items()
            ]
        else:
            member["evidence"] = [
                f"{item[0]}: {item[1]}" if isinstance(item, (list, tuple)) and len(item) >= 2 else str(item)
                for item in evidence
            ]
    return dict(
        headword=head,
        curriculum_level=family_level(head),
        members=members,
        years={r.exam_year: r.paper_count for r in rows if r.exam_year is not None},
        collocations=store._ranking(db, words=False, group=category, **options),
        **{k: v for k, v in total.items() if k not in ("overall", "exam_year")},
    )
