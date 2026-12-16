#!/usr/bin/env python
"""高中数学目录与难度规则种子的校验与显式发布入口。

用法（backend 目录下，用项目解释器执行）::

    python scripts/initialize_question_metadata.py --check-only
    python scripts/initialize_question_metadata.py --status
    python scripts/initialize_question_metadata.py --publish --version hs_math_v1
    python scripts/initialize_question_metadata.py \\
        --publish-taxonomy hs_math_v1 --publish-rubric hs_math_rubric_v1

约束：

* 应用启动不会自动改目录或评分规则，发布必须走本命令。
* 已发布版本不允许被覆盖；需要修订时使用新的版本标识。
* 种子来源登记为「拟采用、未联网核验」，输出中始终保留该状态，不得写成已校对。
* `--database-url` 只用于显式指定目标库；默认读取应用配置的同步连接。
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.metadata.catalog import (  # noqa: E402
    REQUIRED_THEME_IDS,
    load_catalog_seed,
    load_rubric_seed,
)
from app.services.metadata.matrix import MATRIX_VERSION, load_matrix_seed  # noqa: E402
from app.utils.errors import BusinessError, ErrorCode  # noqa: E402

CATALOG_SEED_VERSION_KEY = load_catalog_seed().version_key
RUBRIC_SEED_VERSION_KEY = load_rubric_seed().version_key


def _print(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _check_only(version_key: str | None = None) -> int:
    catalog = load_catalog_seed()
    rubric = load_matrix_seed() if version_key == MATRIX_VERSION else load_rubric_seed()
    categories: dict[str, int] = {}
    for entry in catalog.entries:
        categories[entry.category] = categories.get(entry.category, 0) + 1
    _print(
        {
            "action": "check_only",
            "status": "ok",
            "taxonomy": {
                "version_key": catalog.version_key,
                "content_hash": catalog.content_hash,
                "entry_count": len(catalog.entries),
                "categories": categories,
                "coverage_roots": [
                    theme
                    for theme in REQUIRED_THEME_IDS
                    if theme in catalog.entry_ids()
                ],
                "course_scopes": list(catalog.course_scopes),
                "source_verification": catalog.source_manifest.get("status"),
            },
            "rubric": {
                "version_key": rubric.version_key,
                "content_hash": rubric.content_hash,
                "dimension_count": len(rubric.dimensions),
                "total_score": None if version_key == MATRIX_VERSION else rubric.total_score,
                "calibration_status": rubric.calibration_status,
                "grade_mapping_status": rubric.grade_mapping_status,
                "levels_per_dimension": {
                    dimension.key: [level.value for level in dimension.levels]
                    for dimension in rubric.dimensions
                },
                "source_verification": rubric.source_manifest.get("status"),
            },
            "review_required": True,
            "note": "结构校验通过；目录内容正确性与来源核验仍需人工审阅。",
        }
    )
    return 0


def _session_factory(database_url: str | None):
    """显式指定目标库时自建引擎，避免改环境变量对已导入的 settings 无效。"""

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.config import settings

    url = database_url or settings.DATABASE_URL_SYNC
    engine = create_engine(url, pool_pre_ping=True)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _target_versions(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """把 --publish --version 的显式写法解析成 (目录版本, 规则版本)。"""

    taxonomy = args.publish_taxonomy
    rubric = args.publish_rubric
    for value in args.version or []:
        for key in value.split(","):
            key = key.strip()
            if not key:
                continue
            if key == CATALOG_SEED_VERSION_KEY:
                taxonomy = taxonomy or key
            elif key in (RUBRIC_SEED_VERSION_KEY, MATRIX_VERSION):
                if rubric and rubric != key:
                    raise BusinessError(ErrorCode.METADATA_CATALOG_INVALID, "一次只能指定一个难度规则版本")
                rubric = key
            else:
                raise BusinessError(
                    ErrorCode.METADATA_CATALOG_INVALID,
                    "版本 key 既不是目录种子也不是规则种子",
                    details={"version_key": key},
                )
    return taxonomy, rubric


def _run_publish(args: argparse.Namespace) -> int:
    from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed

    taxonomy_key, rubric_key = _target_versions(args)
    if taxonomy_key is None and rubric_key is None:
        raise BusinessError(
            ErrorCode.METADATA_CATALOG_INVALID,
            "--publish 需要 --version 或 --publish-taxonomy/--publish-rubric",
        )
    engine, factory = _session_factory(args.database_url)
    result: dict[str, object] = {"action": "publish", "status": "ok"}
    try:
        with factory() as session:
            if taxonomy_key is not None:
                version = publish_taxonomy_seed(
                    session,
                    version_key=taxonomy_key,
                    actor_id=uuid.UUID(str(args.actor_id)),
                )
                result["taxonomy"] = {
                    "version_id": str(version.id),
                    "version_key": version.version_key,
                    "content_hash": version.content_hash,
                    "entry_count": version.entry_count,
                    "status": version.status,
                    "created": version.created,
                }
            if rubric_key is not None:
                rubric = publish_rubric_seed(
                    session,
                    version_key=rubric_key,
                    actor_id=uuid.UUID(str(args.actor_id)),
                )
                result["rubric"] = {
                    "rubric_id": str(rubric.id),
                    "version": rubric.version,
                    "content_hash": rubric.content_hash,
                    "calibration_status": rubric.calibration_status,
                    "dimension_count": rubric.dimension_count,
                    "created": rubric.created,
                }
            session.commit()
    finally:
        engine.dispose()
    _print(result)
    return 0


def _run_status(args: argparse.Namespace) -> int:
    from sqlalchemy import func, select

    from app.models import MetadataTaxonomyEntry, MetadataTaxonomyVersion

    engine, factory = _session_factory(args.database_url)
    with factory() as session:
        versions = (
            session.execute(
                select(MetadataTaxonomyVersion).order_by(
                    MetadataTaxonomyVersion.created_at.desc()
                )
            )
            .scalars()
            .all()
        )
        counts = dict(
            session.execute(
                select(
                    MetadataTaxonomyEntry.taxonomy_version_id,
                    func.count(MetadataTaxonomyEntry.id),
                ).group_by(MetadataTaxonomyEntry.taxonomy_version_id)
            ).all()
        )
    engine.dispose()
    _print(
        {
            "action": "status",
            "status": "ok",
            "taxonomies": [
                {
                    "version_id": str(version.id),
                    "version_key": version.version_key,
                    "status": version.status,
                    "content_hash": version.content_hash,
                    "entry_count": int(counts.get(version.id, 0)),
                    "published_at": (
                        version.published_at.isoformat()
                        if version.published_at is not None
                        else None
                    ),
                }
                for version in versions
            ],
        }
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="高中数学目录与难度规则初始化")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="只校验种子结构，不写任何数据库内容",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="列出已登记的目录版本及其发布状态",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="显式发布目录与规则（需配合 --version）",
    )
    parser.add_argument(
        "--version",
        action="append",
        default=None,
        help="要发布的版本 key，可重复或用逗号分隔",
    )
    parser.add_argument("--publish-taxonomy", metavar="VERSION_KEY", default=None)
    parser.add_argument("--publish-rubric", metavar="VERSION_KEY", default=None)
    parser.add_argument("--database-url", default=None)
    parser.add_argument(
        "--actor-id",
        default="00000000-0000-0000-0000-000000000001",
        help="写入审计的操作用户 UUID",
    )
    args = parser.parse_args(argv)

    if (
        not args.check_only
        and not args.status
        and not args.publish
        and not args.publish_taxonomy
        and not args.publish_rubric
    ):
        parser.error("至少指定 --check-only、--status 或一个 --publish-* 参数")
    if args.publish and not (args.version or args.publish_taxonomy or args.publish_rubric):
        parser.error("--publish 需要 --version 指定版本 key")

    if args.check_only:
        try:
            return _check_only(_target_versions(args)[1])
        except BusinessError as exc:
            _print(
                {
                    "action": "check_only",
                    "status": "failed",
                    "error": {"code": exc.code.value, "message": exc.message, "details": exc.details},
                }
            )
            return 1
    if args.publish or args.publish_taxonomy or args.publish_rubric:
        try:
            return _run_publish(args)
        except BusinessError as exc:
            _print(
                {
                    "action": "publish",
                    "status": "failed",
                    "error": {
                        "code": exc.code.value,
                        "message": exc.message,
                        "details": exc.details,
                    },
                }
            )
            return 1
    try:
        return _run_status(args)
    except BusinessError as exc:
        _print(
            {
                "action": "status",
                "status": "failed",
                "error": {
                    "code": exc.code.value,
                    "message": exc.message,
                    "details": exc.details,
                },
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
