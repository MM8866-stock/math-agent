"""批改用的知识目录：最新可用的已发布高中数学目录中的知识点叶子与易错点叶子。

模型只能从这里选编号，服务端据此校验并换成名称；统计按编号进行，历史记录保存目录版本。
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.services.paper_composer.repository import is_eligible_knowledge_entry, is_eligible_taxonomy
from app.utils.errors import BusinessError, ErrorCode


@dataclass(frozen=True)
class Catalog:
    version_id: UUID
    knowledge: dict[str, str]
    pitfalls: dict[str, str]

    def prompt(self) -> dict:
        # 每项为“编号 名称”，比对象数组短约四成，给关联标准卷的题目留出输入余量。
        return {
            "knowledge": [f"{key} {name}" for key, name in self.knowledge.items()],
            "pitfalls": [f"{key} {name}" for key, name in self.pitfalls.items()],
        }


async def load(db: AsyncSession) -> Catalog:
    versions = (await db.scalars(
        select(MetadataTaxonomyVersion).where(MetadataTaxonomyVersion.status == "published")
        .order_by(MetadataTaxonomyVersion.published_at.desc().nullslast(), MetadataTaxonomyVersion.id.desc())
    )).all()
    version = next((item for item in versions if is_eligible_taxonomy(item)), None)
    if version is None:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "没有可用的已发布高中数学知识目录，无法批改")
    entries = (await db.scalars(
        select(MetadataTaxonomyEntry).where(MetadataTaxonomyEntry.taxonomy_version_id == version.id)
        .order_by(MetadataTaxonomyEntry.sort_order, MetadataTaxonomyEntry.stable_id)
    )).all()
    parents = {entry.parent_stable_id for entry in entries}
    leaves = [entry for entry in entries if entry.stable_id not in parents]
    return Catalog(
        version_id=version.id,
        knowledge={entry.stable_id: entry.name for entry in leaves if is_eligible_knowledge_entry(entry)},
        pitfalls={entry.stable_id: entry.name for entry in leaves if entry.category == "pitfall"},
    )
