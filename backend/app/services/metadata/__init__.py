"""题库元数据分析领域包。

导入本包不建立数据库连接、不读取种子文件、不发起任何模型请求。
"""

from app.services.metadata.catalog import (
    ALLOWED_ENTRY_SCOPES,
    CATALOG_SEED_PATH,
    REQUIRED_THEME_IDS,
    RUBRIC_SEED_PATH,
    TAXONOMY_COURSE_SCOPES,
    CatalogEntry,
    CatalogSeed,
    RubricDimension,
    RubricLevel,
    RubricSeed,
    load_catalog_seed,
    load_rubric_seed,
    validate_catalog_payload,
    validate_rubric_payload,
)
from app.services.metadata.scoring import (
    DIMENSION_SCORE_LEVELS,
    DimensionScore,
    ScoreSummary,
    level_score,
    round_total,
    summarize_scores,
)

__all__ = [
    "ALLOWED_ENTRY_SCOPES",
    "CATALOG_SEED_PATH",
    "DIMENSION_SCORE_LEVELS",
    "REQUIRED_THEME_IDS",
    "RUBRIC_SEED_PATH",
    "TAXONOMY_COURSE_SCOPES",
    "CatalogEntry",
    "CatalogSeed",
    "DimensionScore",
    "RubricDimension",
    "RubricLevel",
    "RubricSeed",
    "ScoreSummary",
    "level_score",
    "load_catalog_seed",
    "load_rubric_seed",
    "round_total",
    "summarize_scores",
    "validate_catalog_payload",
    "validate_rubric_payload",
]
