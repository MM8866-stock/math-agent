"""私有条件组卷的只读选项；与真实选题共用课程、目录和知识资格。"""

from collections import defaultdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.schemas.paper_composer import (
    ComposerTaxonomyEntryView,
    ComposerTaxonomyTreeView,
    ComposerTaxonomyView,
    OptionsDTO,
)
from app.services.paper_composer.repository import (
    is_eligible_knowledge_entry,
    is_eligible_taxonomy,
)
from app.services.paper_composer.types import (
    ENGLISH_QUESTION_KINDS,
    QUESTION_KINDS,
    ComposerSubject,
)
from app.utils.errors import BusinessError, ErrorCode


async def composer_options(
    db: AsyncSession, *, subject: ComposerSubject = "math",
) -> OptionsDTO:
    """返回真实发布目录，不从未校准分数推导可用难度选项。"""
    if subject in {"english", "physics"}:
        return OptionsDTO(
            subject=subject,
            stage="high_school",
            question_types=list(ENGLISH_QUESTION_KINDS),
            difficulty_options=["any"],
            taxonomies=[],
            scales=[],
        )
    if subject != "math":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "不支持的组卷学科")
    with db.no_autoflush:
        versions = (await db.scalars(
            select(MetadataTaxonomyVersion)
            .where(MetadataTaxonomyVersion.status == "published")
            .order_by(
                MetadataTaxonomyVersion.published_at.desc().nullslast(),
                MetadataTaxonomyVersion.id.desc(),
            )
        )).all()
        eligible = [version for version in versions if is_eligible_taxonomy(version)]
        entries_by_version: dict[UUID, list[MetadataTaxonomyEntry]] = defaultdict(list)
        if eligible:
            entries = (await db.scalars(
                select(MetadataTaxonomyEntry)
                .where(MetadataTaxonomyEntry.taxonomy_version_id.in_(
                    [version.id for version in eligible],
                ))
                .order_by(
                    MetadataTaxonomyEntry.taxonomy_version_id,
                    MetadataTaxonomyEntry.sort_order,
                    MetadataTaxonomyEntry.stable_id,
                )
            )).all()
            for entry in entries:
                entries_by_version[entry.taxonomy_version_id].append(entry)

        trees: list[ComposerTaxonomyTreeView] = []
        for version in eligible:
            rows = entries_by_version[version.id]
            trees.append(ComposerTaxonomyTreeView(
                taxonomy=ComposerTaxonomyView(
                    version_id=version.id,
                    version_key=version.version_key,
                    title=version.title,
                    content_hash=version.content_hash,
                    course_scopes=version.course_scopes,
                    entry_count=len(rows),
                    status=version.status,
                    published_at=version.published_at,
                ),
                entries=[ComposerTaxonomyEntryView(
                    stable_id=entry.stable_id,
                    name=entry.name,
                    category=entry.category,
                    parent_stable_id=entry.parent_stable_id,
                    course_scope=entry.course_scope,
                    aliases=entry.aliases,
                    description=entry.description,
                ) for entry in rows if is_eligible_knowledge_entry(entry)],
            ))
        return OptionsDTO(question_types=list(QUESTION_KINDS), taxonomies=trees)
