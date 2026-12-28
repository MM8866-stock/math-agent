"""基于离线派生关系与人工覆写的词族统计。无映射的新原形自动独立成族。"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
import gzip
import json
from pathlib import Path
import uuid

from sqlalchemy import ARRAY, Text, and_, delete, func, literal, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, aliased

from app.models import AuditEvent
from app.models.english_vocabulary import (
    EnglishFamilyOverride as FamilyOverride,
    EnglishWordOccurrence as Word,
)
from app.services.questions import english_vocabulary_store as store
from app.services.questions.english_curriculum import (
    EXCLUDED_STAGES,
    LEVEL_LABELS,
    CurriculumLevel,
    ExcludeLevel,
    curriculum_entry,
    curriculum_level,
    excluded_lemmas,
    load_curriculum_overrides,
)
from app.utils.errors import BusinessError, ErrorCode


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
        _, root, head, _, evidence = json.loads(self.records[word])
        return dict(root=root, head=head, evidence=evidence)


@dataclass(frozen=True)
class ResolvedFamilies:
    """合并离线词族森林与数据库人工覆写后的只读视图。"""

    heads: Mapping[str, str]
    groups: Mapping[str, list[str]]
    levels: Mapping[str, CurriculumLevel]
    base_links: FamilyLinks
    family_overrides: Mapping[str, str]
    curriculum_overrides: Mapping[str, CurriculumLevel]


@cache
def family_index():
    data_dir = Path(__file__).resolve().parents[2] / "data/english"
    path = data_dir / "word_families.jsonl.gz"
    with gzip.open(path, "rb") as stream:
        links = FamilyLinks(stream)
    with gzip.open(data_dir / "reviewed_families.json.gz", "rt", encoding="utf-8") as stream:
        table = json.load(stream)
    # 复判表是权威。表外新词沿词典父词逐级向上，遇到表内词即并入其词族，走不到则单独成族。
    heads = {word: head for word, head in table.items() if word != head}
    for lemma in links:
        if lemma in table:
            continue
        current = lemma
        while current not in table and current in links:
            current = links[current]["root"]
        if current in table:
            heads[lemma] = table[current]
    records = {}
    for lemma, head in heads.items():
        root, evidence = head, {}
        # 词典父词仍在本族时沿用父词与依据。
        if lemma in links:
            link = links[lemma]
            if heads.get(link["root"], link["root"]) == head:
                root, evidence = link["root"], link["evidence"]
        records[lemma] = json.dumps(
            [lemma, root, head, 1, evidence], separators=(",", ":")
        ).encode()
    links.heads, links.records = heads, records
    groups = defaultdict(list)
    for lemma, head in heads.items():
        groups[head].append(lemma)
    levels = {}
    for head, children in groups.items():
        level = curriculum_level(head)
        if level == "unlisted":
            level = min(map(curriculum_level, children), key=list(LEVEL_LABELS).index)
        levels[head] = level
    return links, groups, levels


def load_family_overrides(db: Session | None) -> dict[str, str]:
    """每次直接读取词族覆写小表，保证多进程即时一致。"""
    if db is None:
        return {}
    return {
        lemma: headword
        for lemma, headword in db.execute(
            select(FamilyOverride.lemma, FamilyOverride.headword)
        )
    }


def resolve_families(db: Session | None = None) -> ResolvedFamilies:
    """将离线词族与数据库中的人工词族/课标覆写合并为扁平一层森林。"""
    base_links, base_groups, base_levels = family_index()
    fam_overrides = load_family_overrides(db)
    curr_overrides = load_curriculum_overrides(db)
    if not fam_overrides and not curr_overrides:
        return ResolvedFamilies(
            heads=base_links.heads,
            groups=base_groups,
            levels=base_levels,
            base_links=base_links,
            family_overrides={},
            curriculum_overrides={},
        )

    if not fam_overrides:
        heads: dict[str, str] = base_links.heads
        groups: Mapping[str, list[str]] = base_groups
    else:
        raw_heads = dict(base_links.heads)
        for lemma, target in fam_overrides.items():
            if target == lemma:
                raw_heads.pop(lemma, None)
            else:
                raw_heads[lemma] = target

        # 扁平化至最终根词头；如出现异常环则断开回退为独立词头。
        heads = {}
        for lemma in raw_heads:
            current = lemma
            visited = {lemma}
            while current in raw_heads:
                nxt = raw_heads[current]
                if nxt == current:
                    break
                if nxt in visited:
                    current = lemma
                    break
                visited.add(nxt)
                current = nxt
            if current != lemma:
                heads[lemma] = current

        groups_map: dict[str, list[str]] = defaultdict(list)
        for lemma, head in heads.items():
            groups_map[head].append(lemma)
        groups = groups_map

    level_order = list(LEVEL_LABELS)
    levels: dict[str, CurriculumLevel] = {}
    for head in set(groups) | set(curr_overrides):
        if head in curr_overrides:
            # 词头人工课标等级永远优先（含显式设为 unlisted）。
            levels[head] = curr_overrides[head]
            continue
        level = curriculum_level(head, curr_overrides)
        if level == "unlisted":
            children = groups.get(head)
            if children:
                level = min(
                    (curriculum_level(child, curr_overrides) for child in children),
                    key=level_order.index,
                )
        levels[head] = level
    return ResolvedFamilies(
        heads=heads,
        groups=groups,
        levels=levels,
        base_links=base_links,
        family_overrides=fam_overrides,
        curriculum_overrides=curr_overrides,
    )


def family_level(head: str, resolved: ResolvedFamilies | None = None) -> CurriculumLevel:
    if resolved is None:
        return family_index()[2].get(head, curriculum_level(head))
    if head in resolved.curriculum_overrides:
        return resolved.curriculum_overrides[head]
    return resolved.levels.get(head, curriculum_level(head, resolved.curriculum_overrides))


@cache
def _base_excluded_heads(stage: ExcludeLevel) -> tuple[str, ...]:
    excluded = set(excluded_lemmas(stage))
    if stage != "none":
        for head, level in family_index()[2].items():
            if level == "primary" or (stage == "junior" and level == "junior"):
                excluded.add(head)
    return tuple(sorted(excluded))


def excluded_heads(
    stage: ExcludeLevel,
    resolved: ResolvedFamilies | None = None,
) -> list[str]:
    if resolved is None or (not resolved.family_overrides and not resolved.curriculum_overrides):
        return list(_base_excluded_heads(stage))
    if stage == "none":
        return []
    stages = EXCLUDED_STAGES[stage]
    excluded = set(excluded_lemmas(stage, resolved.curriculum_overrides))
    for head, level in resolved.levels.items():
        if level in stages:
            excluded.add(head)
        else:
            excluded.discard(head)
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
    resolved = resolve_families(db)
    mapping = func.jsonb_each_text(literal(dict(resolved.heads), type_=JSONB)).table_valued(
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
                func.unnest(
                    literal(excluded_heads(exclude_level, resolved=resolved), type_=ARRAY(Text))
                )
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
                "curriculum_level": family_level(row.headword, resolved=resolved),
                "curriculum_source": "manual"
                if row.headword in resolved.curriculum_overrides
                else "default",
            }
        )
    return dict(items=items, total=rows[0].total, excluded_count=rows[0].excluded_count)


def detail(db: Session, head: str, filters: store.RankingFilters, category: str | None):
    resolved = resolve_families(db)
    if head in resolved.heads:
        return None
    family = (head, *resolved.groups.get(head, ()))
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
        lemma = member["lemma"]
        is_manual_family = lemma in resolved.family_overrides
        member["family_source"] = "manual" if is_manual_family else "default"
        member["curriculum_source"] = (
            "manual" if lemma in resolved.curriculum_overrides else "default"
        )
        edge = resolved.base_links.get(lemma, {}) if lemma in resolved.base_links else {}
        if lemma == head:
            member["derived_from"] = None
            member["evidence"] = ["人工独立词族"] if is_manual_family else []
        elif is_manual_family:
            member["derived_from"] = resolved.family_overrides[lemma]
            member["evidence"] = ["人工归属"]
        elif edge and resolved.heads.get(edge.get("root", ""), edge.get("root", "")) == head:
            member["derived_from"] = edge.get("root")
            member["evidence"] = [
                f"{name}: {proof[0]} ({proof[1]})"
                for name, proof in edge.get("evidence", {}).items()
            ] or ["逐词复判"]
        else:
            member["derived_from"] = resolved.heads.get(lemma, head)
            member["evidence"] = ["跟随原词头并入"]
    return dict(
        headword=head,
        curriculum_level=family_level(head, resolved=resolved),
        curriculum_source="manual" if head in resolved.curriculum_overrides else "default",
        members=members,
        years={r.exam_year: r.paper_count for r in rows if r.exam_year is not None},
        collocations=store._ranking(db, words=False, group=category, **options),
        **{k: v for k, v in total.items() if k not in ("overall", "exam_year")},
    )


def _known_family_word(
    db: Session,
    word: str,
    resolved: ResolvedFamilies,
    *,
    allow_curriculum: bool = False,
) -> bool:
    if (
        word in resolved.base_links
        or word in resolved.groups
        or word in resolved.family_overrides
    ):
        return True
    if allow_curriculum and curriculum_entry(word, resolved.curriculum_overrides)[0] != "unlisted":
        return True
    return db.scalar(select(Word.lemma).where(Word.lemma == word).limit(1)) is not None


def set_family_override(
    db: Session,
    *,
    lemma: str,
    headword: str,
    actor_user_id: uuid.UUID | None,
) -> dict[str, object]:
    """写入或更新词族归属人工覆写，防成环并增量重建受影响题目的词族投影。"""
    key = lemma.strip().lower()
    target = headword.strip().lower()
    resolved = resolve_families(db)
    if not _known_family_word(db, key, resolved):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "未找到该单词")
    if target != key:
        parent = resolved.heads.get(target)
        if parent is not None:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                f"目标词头 {target} 当前归属于词族 {parent}，请直接归入 {parent} 或先将其拆分为独立词族",
            )
        if not _known_family_word(db, target, resolved, allow_curriculum=True):
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "未找到目标词头")

    old_head = resolved.heads.get(key, key)
    old_children = list(resolved.groups.get(key, ()))
    stmt = insert(FamilyOverride).values(
        lemma=key,
        headword=target,
        updated_by=actor_user_id,
        updated_at=func.now(),
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[FamilyOverride.lemma],
            set_=dict(
                headword=target,
                updated_by=actor_user_id,
                updated_at=func.now(),
            ),
        )
    )
    db.add(
        AuditEvent(
            entity_type="english_family_override",
            entity_id=uuid.uuid5(uuid.NAMESPACE_URL, f"english-family:{key}"),
            action="english_family_override.manual_set",
            actor_user_id=actor_user_id,
            actor_role="user",
            evidence={
                "lemma": key,
                "old_headword": old_head,
                "new_headword": target,
                "affected_children": old_children,
            },
        )
    )
    db.flush()
    from app.services.questions import english_rank_counts

    english_rank_counts.rebuild_families_for_lemmas(
        db, {key, old_head, target, *old_children}
    )
    return {
        "lemma": key,
        "headword": target,
        "family_source": "manual",
    }


def reset_family_override(
    db: Session,
    *,
    lemma: str,
    actor_user_id: uuid.UUID | None,
) -> dict[str, object]:
    """移除词族归属人工覆写，恢复默认词族归属并增量重建受影响词族投影。"""
    key = lemma.strip().lower()
    existing = db.get(FamilyOverride, key)
    if existing is None:
        resolved = resolve_families(db)
        return {
            "lemma": key,
            "headword": resolved.heads.get(key, key),
            "family_source": "default",
            "reset": False,
        }
    before = resolve_families(db)
    old_head = before.heads.get(key, key)
    old_children = list(before.groups.get(key, ()))
    db.execute(delete(FamilyOverride).where(FamilyOverride.lemma == key))
    db.flush()
    after = resolve_families(db)
    new_head = after.heads.get(key, key)
    db.add(
        AuditEvent(
            entity_type="english_family_override",
            entity_id=uuid.uuid5(uuid.NAMESPACE_URL, f"english-family:{key}"),
            action="english_family_override.manual_reset",
            actor_user_id=actor_user_id,
            actor_role="user",
            evidence={
                "lemma": key,
                "old_headword": old_head,
                "restored_headword": new_head,
                "affected_children": old_children,
            },
        )
    )
    db.flush()
    from app.services.questions import english_rank_counts

    english_rank_counts.rebuild_families_for_lemmas(
        db, {key, old_head, new_head, *old_children}
    )
    return {
        "lemma": key,
        "headword": new_head,
        "family_source": "default",
        "reset": True,
    }
