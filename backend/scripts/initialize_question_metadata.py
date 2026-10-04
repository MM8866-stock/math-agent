#!/usr/bin/env python
"""高中数学目录与难度规则种子的校验与显式发布入口。

用法（backend 目录下，用项目解释器执行）::

    python scripts/initialize_question_metadata.py --check-only
    python scripts/initialize_question_metadata.py --status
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
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.metadata.catalog import (  # noqa: E402
    REQUIRED_THEME_IDS,
    load_catalog_seed,
    load_rubric_seed,
)
from app.utils.errors import BusinessError  # noqa: E402


def _print(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _check_only() -> int:
    catalog = load_catalog_seed()
    rubric = load_rubric_seed()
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
                "total_score": rubric.total_score,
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


def _run_publish(args: argparse.Namespace) -> int:
    from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed

    if args.database_url:
        import os

        os.environ["DATABASE_URL_SYNC"] = args.database_url

    from app.database import SyncSessionLocal

    result: dict[str, object] = {"action": "publish", "status": "ok"}
    with SyncSessionLocal() as session:
        if args.publish_taxonomy:
            version = publish_taxonomy_seed(
                session,
                version_key=args.publish_taxonomy,
                actor_id=args.actor_id,
            )
            result["taxonomy"] = {
                "version_id": str(version.id),
                "version_key": version.version_key,
                "content_hash": version.content_hash,
                "entry_count": version.entry_count,
                "status": version.status.value,
            }
        if args.publish_rubric:
            rubric = publish_rubric_seed(session, version_key=args.publish_rubric)
            result["rubric"] = {
                "rubric_id": str(rubric.id),
                "version": rubric.version,
                "content_hash": rubric.content_hash,
                "calibration_status": rubric.calibration_status,
            }
        session.commit()
    _print(result)
    return 0


def _run_status(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from app.database import SyncSessionLocal
    from app.models import MetadataTaxonomyVersion

    if args.database_url:
        import os

        os.environ["DATABASE_URL_SYNC"] = args.database_url

    with SyncSessionLocal() as session:
        versions = (
            session.execute(
                select(MetadataTaxonomyVersion).order_by(
                    MetadataTaxonomyVersion.created_at.desc()
                )
            )
            .scalars()
            .all()
        )
    _print(
        {
            "action": "status",
            "status": "ok",
            "taxonomies": [
                {
                    "version_id": str(version.id),
                    "version_key": version.version_key,
                    "status": version.status.value,
                    "content_hash": version.content_hash,
                    "entry_count": version.entry_count,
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
    parser.add_argument("--publish-taxonomy", metavar="VERSION_KEY", default=None)
    parser.add_argument("--publish-rubric", metavar="VERSION_KEY", default=None)
    parser.add_argument("--database-url", default=None)
    parser.add_argument(
        "--actor-id",
        default="00000000-0000-0000-0000-000000000001",
        help="写入审计的操作用户 UUID",
    )
    args = parser.parse_args(argv)

    if not args.check_only and not args.status and not args.publish_taxonomy and not args.publish_rubric:
        parser.error("至少指定 --check-only、--status 或一个 --publish-* 参数")

    if args.check_only:
        try:
            return _check_only()
        except BusinessError as exc:
            _print(
                {
                    "action": "check_only",
                    "status": "failed",
                    "error": {"code": exc.code.value, "message": exc.message, "details": exc.details},
                }
            )
            return 1
    if args.publish_taxonomy or args.publish_rubric:
        return _run_publish(args)
    return _run_status(args)


if __name__ == "__main__":
    raise SystemExit(main())
