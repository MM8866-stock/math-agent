"""目录与难度规则的显式发布：把校验过的种子写入数据库版本表。

只在显式命令（`scripts/initialize_question_metadata.py --publish`）里调用，应用启动
不会自动执行。已发布版本不允许被覆盖；同版本同 content_hash 重复执行是幂等的。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    DifficultyDimension,
    DifficultyLevel,
    DifficultyRubric,
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
)
from app.models.audit_event import AuditEvent
from app.services.metadata.matrix import MATRIX_VERSION, load_matrix_seed
from app.services.metadata.catalog import CatalogSeed, RubricSeed, load_catalog_seed, load_rubric_seed
from app.utils.errors import BusinessError, ErrorCode

# 同一版本的发布串行化；租约由事务结束时释放。
_TAXONOMY_PUBLISH_LOCK = 6_210_024_101
_RUBRIC_PUBLISH_LOCK = 6_210_024_102


@dataclass(frozen=True)
class TaxonomyPublishResult:
    """一次目录发布的结果；``created`` 表示本次是否新建了版本行。"""

    id: uuid.UUID
    version_key: str
    status: str
    content_hash: str
    entry_count: int
    created: bool


@dataclass(frozen=True)
class RubricPublishResult:
    id: uuid.UUID
    version_key: str
    version: str
    content_hash: str
    calibration_status: str | None
    dimension_count: int
    created: bool


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parent_first(seed: CatalogSeed) -> list:
    """父节点在前的稳定顺序；目录校验已保证无环，这里只做一次拓扑展开。"""

    remaining = list(seed.entries)
    resolved: set[str] = set()
    ordered: list = []
    while remaining:
        progressed = False
        for entry in list(remaining):
            if entry.parent_stable_id is None or entry.parent_stable_id in resolved:
                ordered.append(entry)
                resolved.add(entry.stable_id)
                remaining.remove(entry)
                progressed = True
        if not progressed:
            raise BusinessError(
                ErrorCode.METADATA_CATALOG_INVALID,
                "目录条目的父节点引用无法解析",
                details={"entries": sorted(entry.stable_id for entry in remaining)},
            )
    return ordered


def _audit(session: Session, *, entity_type: str, entity_id: uuid.UUID, action: str, actor_id, evidence: dict) -> None:
    session.add(
        AuditEvent(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor_user_id=actor_id,
            actor_role="admin" if actor_id is not None else "system",
            evidence=evidence,
        )
    )


def publish_taxonomy_seed(
    session: Session,
    *,
    version_key: str,
    actor_id: uuid.UUID | None = None,
    seed: CatalogSeed | None = None,
) -> TaxonomyPublishResult:
    """发布高中数学目录种子；只接受种子文件里的版本 key。"""

    catalog = seed or load_catalog_seed()
    if version_key != catalog.version_key:
        raise BusinessError(
            ErrorCode.METADATA_CATALOG_INVALID,
            "未知的目录版本 key",
            details={"version_key": version_key, "seed_version_key": catalog.version_key},
        )
    session.execute(select(func.pg_advisory_xact_lock(_TAXONOMY_PUBLISH_LOCK)))
    version = session.scalar(
        select(MetadataTaxonomyVersion)
        .where(MetadataTaxonomyVersion.version_key == version_key)
        .with_for_update()
    )
    created = False
    if version is not None:
        if version.content_hash != catalog.content_hash:
            raise BusinessError(
                ErrorCode.METADATA_CATALOG_INVALID,
                "同一版本号的目录内容与已登记版本不一致，拒绝覆盖",
                details={
                    "version_key": version_key,
                    "stored_hash": version.content_hash,
                    "seed_hash": catalog.content_hash,
                },
            )
        if version.status == "published":
            return TaxonomyPublishResult(
                id=version.id,
                version_key=version.version_key,
                status=version.status,
                content_hash=version.content_hash,
                entry_count=len(catalog.entries),
                created=False,
            )
    else:
        version = MetadataTaxonomyVersion(
            version_key=catalog.version_key,
            subject=catalog.subject,
            title=catalog.title,
            description=None,
            status="draft",
            course_scopes=list(catalog.course_scopes),
            source_manifest=catalog.source_manifest,
            content_hash=catalog.content_hash,
        )
        session.add(version)
        session.flush()
        created = True

    existing = {
        row.stable_id: row
        for row in session.scalars(
            select(MetadataTaxonomyEntry).where(
                MetadataTaxonomyEntry.taxonomy_version_id == version.id
            )
        )
    }
    for entry in _parent_first(catalog):
        if entry.stable_id in existing:
            continue
        session.add(
            MetadataTaxonomyEntry(
                taxonomy_version_id=version.id,
                stable_id=entry.stable_id,
                name=entry.name,
                category=entry.category,
                parent_stable_id=entry.parent_stable_id,
                course_scope=entry.course_scope,
                aliases=list(entry.aliases),
                source_refs=list(entry.source_refs),
                description=entry.description,
                sort_order=entry.sort_order,
            )
        )
    version.status = "published"
    version.published_at = version.published_at or _now()
    session.flush()
    _audit(
        session,
        entity_type="metadata_taxonomy_version",
        entity_id=version.id,
        action="metadata.taxonomy.published",
        actor_id=actor_id,
        evidence={
            "version_key": version.version_key,
            "content_hash": version.content_hash,
            "entry_count": len(catalog.entries),
            "source_verification": catalog.source_manifest.get("status"),
        },
    )
    session.flush()
    return TaxonomyPublishResult(
        id=version.id,
        version_key=version.version_key,
        status=version.status,
        content_hash=version.content_hash,
        entry_count=len(catalog.entries),
        created=created,
    )


def publish_rubric_seed(
    session: Session,
    *,
    version_key: str,
    actor_id: uuid.UUID | None = None,
    seed: RubricSeed | None = None,
) -> RubricPublishResult:
    """发布难度规则种子（维度与五级分值），未校准规则不建立分级映射。"""

    rubric_seed = seed or (load_matrix_seed() if version_key == MATRIX_VERSION else load_rubric_seed())
    if version_key != rubric_seed.version_key:
        raise BusinessError(
            ErrorCode.METADATA_CATALOG_INVALID,
            "未知的规则版本 key",
            details={
                "version_key": version_key,
                "seed_version_key": rubric_seed.version_key,
            },
        )
    session.execute(select(func.pg_advisory_xact_lock(_RUBRIC_PUBLISH_LOCK)))
    rubric = session.scalar(
        select(DifficultyRubric)
        .where(DifficultyRubric.version_key == version_key)
        .with_for_update()
    )
    created = False
    if rubric is not None:
        if rubric.content_hash != rubric_seed.content_hash:
            raise BusinessError(
                ErrorCode.METADATA_CATALOG_INVALID,
                "同一版本号的规则内容与已登记版本不一致，拒绝覆盖",
                details={
                    "version_key": version_key,
                    "stored_hash": rubric.content_hash,
                    "seed_hash": rubric_seed.content_hash,
                },
            )
        if rubric.is_published:
            return RubricPublishResult(
                id=rubric.id,
                version_key=version_key,
                version=rubric.version,
                content_hash=rubric.content_hash or rubric_seed.content_hash,
                calibration_status=rubric.calibration_status,
                dimension_count=len(rubric_seed.dimensions),
                created=False,
            )
    else:
        rubric = DifficultyRubric(
            subject=rubric_seed.subject,
            name=rubric_seed.name,
            version=rubric_seed.version_key,
            description=rubric_seed.description,
            total_score=rubric_seed.total_score,
            is_active=False,
            version_key=rubric_seed.version_key,
            source_manifest=rubric_seed.source_manifest,
            content_hash=rubric_seed.content_hash,
            calibration_status=rubric_seed.calibration_status,
            grade_mapping_status=rubric_seed.grade_mapping_status,
            is_published=False,
        )
        session.add(rubric)
        session.flush()
        created = True

    dimensions = {
        row.key: row
        for row in session.scalars(
            select(DifficultyDimension).where(DifficultyDimension.rubric_id == rubric.id)
        )
    }
    for dimension in rubric_seed.dimensions:
        row = dimensions.get(dimension.key)
        if row is None:
            row = DifficultyDimension(
                rubric_id=rubric.id,
                key=dimension.key,
                name=dimension.name,
                max_score=int(dimension.max_score),
                sort_order=dimension.sort_order,
            )
            session.add(row)
            session.flush()
        existing_levels = {
            level.value
            for level in session.scalars(
                select(DifficultyLevel).where(DifficultyLevel.dimension_id == row.id)
            )
        }
        for index, level in enumerate(dimension.levels):
            if level.value in existing_levels:
                continue
            session.add(
                DifficultyLevel(
                    dimension_id=row.id,
                    value=level.value,
                    label=level.label,
                    description=level.description,
                    score=level.score,
                    sort_order=index,
                )
            )
    rubric.is_published = True
    rubric.published_at = rubric.published_at or _now()
    session.flush()
    _audit(
        session,
        entity_type="difficulty_rubric",
        entity_id=rubric.id,
        action="metadata.rubric.published",
        actor_id=actor_id,
        evidence={
            "version_key": version_key,
            "content_hash": rubric.content_hash,
            "calibration_status": rubric.calibration_status,
            "dimension_count": len(rubric_seed.dimensions),
        },
    )
    session.flush()
    return RubricPublishResult(
        id=rubric.id,
        version_key=version_key,
        version=rubric.version,
        content_hash=rubric.content_hash or rubric_seed.content_hash,
        calibration_status=rubric.calibration_status,
        dimension_count=len(rubric_seed.dimensions),
        created=created,
    )
