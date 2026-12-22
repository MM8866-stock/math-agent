"""One chapter predicate and projection for both detail and formal-bank filtering."""

from collections import defaultdict
from typing import cast

from sqlalchemy import select

from app.models.question import Question
from app.models.question_textbook import QuestionTextbookLink as Link, QuestionTextbookRevision as Revision
from app.schemas.textbook import LinkView, TextbookRole, TextbookScope, TextbookSource, TextbookState, TextbookView
from app.services.textbooks.catalog import CATALOG_KEY, CATALOG_VERSION, LEAF_TYPES, expand_nodes, load_catalog
from app.utils.errors import BusinessError, ErrorCode

ROLES: dict[TextbookScope, tuple[str, ...]] = {
    "primary": ("primary",),
    "supporting": ("primary", "supporting"),
    "all": ("primary", "supporting", "prerequisite"),
}


def current_revision():
    return (Revision.textbook_key == CATALOG_KEY, Revision.is_current.is_(True))


def textbook_predicate(ids: list[str], scope: TextbookScope, state: TextbookState | None):
    revision = select(Revision.id).where(
        *current_revision(), Revision.question_id == Question.id,
    )
    if ids:
        if state in ("unlinked", "skipped"):
            raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "未关联或暂不关联不能与指定章节同时筛选")
        try:
            leaves = expand_nodes(ids)
        except KeyError as exc:
            raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "教材节点不存在") from exc
        return revision.join(Link, Link.revision_id == Revision.id).where(
            Revision.state == "linked", Revision.catalog_version == CATALOG_VERSION,
            Link.node_id.in_(leaves), Link.role.in_(ROLES[scope]),
        ).exists()
    if state == "unlinked":
        return ~revision.exists()
    if state is not None:
        return revision.where(Revision.state == state).exists()
    return None


async def textbook_counts(db, base, scope: TextbookScope) -> dict[str, int]:
    """Distinct by question and node after expanding parents (not sum of the children)."""
    catalog = load_catalog()
    candidates = base.with_only_columns(Question.id, maintain_column_froms=True).order_by(None).subquery()
    rows = (await db.execute(
        select(Revision.question_id, Link.node_id).distinct()
        .join(Link, Link.revision_id == Revision.id)
        .where(*current_revision(), Revision.state == "linked", Revision.catalog_version == CATALOG_VERSION,
               Link.role.in_(ROLES[scope]), Revision.question_id.in_(select(candidates.c.id)))
    )).all()
    ancestors = {node.id: tuple(x.id for x in catalog.path(node.id))
                 for node in catalog.nodes if node.type in LEAF_TYPES}
    counts = defaultdict(set)
    for question_id, node_id in rows:
        for ancestor_id in ancestors.get(node_id, ()):
            counts[ancestor_id].add(question_id)
    return {node.id: len(counts[node.id]) for node in catalog.nodes}


def project_textbook_revision(revision: Revision, links: list[Link]) -> TextbookView:
    catalog = load_catalog()
    entries = []
    for link in links:
        # Do not silently relabel a historical catalogue snapshot on a future upgrade.
        node = catalog.by_id.get(link.node_id) if catalog.catalog_version == revision.catalog_version else None
        entries.append(LinkView(
            node_id=link.node_id, scope_key=link.scope_key, evidence=link.evidence,
            role=cast(TextbookRole, link.role),  # Constrained by ck_question_textbook_role.
            display_path=[n.title for n in catalog.path(node.id)] if node else [link.node_id],
            printed_page=node.printed_page if node else None,
        ))
    return TextbookView(
        catalog_version=revision.catalog_version, revision=revision.revision,
        state=cast(TextbookState, revision.state), source=cast(TextbookSource, revision.source),
        reason=revision.reason, links=entries,
    )


def unlinked() -> TextbookView:
    return TextbookView(catalog_version=CATALOG_VERSION, revision=0, state="unlinked")


async def textbook_views(db, ids, *, summary: bool = False) -> dict:
    if not ids:
        return {}
    projection = select(Revision, Link).where(
        *current_revision(), Revision.question_id.in_(ids),
    ).order_by(Link.scope_key, Link.role, Link.node_id)
    condition = Link.revision_id == Revision.id
    if summary:
        condition = condition & (Link.role == "primary")
    rows = (await db.execute(projection.outerjoin(Link, condition))).all()
    grouped: dict[object, tuple[Revision, list[Link]]] = {}
    for revision, link in rows:
        _, links = grouped.setdefault(revision.question_id, (revision, []))
        if link is not None:
            links.append(link)
    return {question_id: project_textbook_revision(revision, links) for question_id, (revision, links) in grouped.items()}
