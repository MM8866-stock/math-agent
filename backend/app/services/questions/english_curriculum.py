"""按课标词头、别名、离线核验过的一层派生及人工覆写查询最低等级。"""

from collections.abc import Mapping
from functools import cache
import json
from pathlib import Path
from typing import Literal
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import AuditEvent
from app.models.english_vocabulary import (
    EnglishCurriculumOverride as CurriculumOverride,
    EnglishWordOccurrence as WordOccurrence,
)
from app.utils.errors import BusinessError, ErrorCode

CurriculumLevel = Literal[
    "primary", "junior", "senior_required", "senior_elective", "unlisted"
]
ExcludeLevel = Literal["none", "primary", "junior"]
LEVEL_LABELS = {
    "primary": "小学",
    "junior": "初中",
    "senior_required": "高中必修",
    "senior_elective": "高中选修",
    "unlisted": "未收录",
}
EXCLUDED_STAGES: dict[ExcludeLevel, frozenset[str]] = {
    "none": frozenset(),
    "primary": frozenset({"primary"}),
    "junior": frozenset({"primary", "junior"}),
}


@cache
def _index() -> dict[str, tuple[CurriculumLevel, str | None]]:
    path = Path(__file__).resolve().parents[2] / "data/english/curriculum_levels.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    index = {word: (level, None) for word, level in data["levels"].items()}
    for word, evidence in data["derivations"].items():
        index[word] = (evidence["level"], evidence["root"])
    return index


def load_curriculum_overrides(db: Session | None) -> dict[str, CurriculumLevel]:
    """每次直接读取覆写小表，保证多进程即时一致。"""
    if db is None:
        return {}
    return {
        lemma: level  # type: ignore[misc]
        for lemma, level in db.execute(
            select(CurriculumOverride.lemma, CurriculumOverride.curriculum_level)
        )
    }


def curriculum_entry(
    lemma: str,
    overrides: Mapping[str, CurriculumLevel] | None = None,
) -> tuple[CurriculumLevel, str | None]:
    key = lemma.lower()
    if overrides and key in overrides:
        return (overrides[key], None)
    return _index().get(key, ("unlisted", None))


def curriculum_level(
    lemma: str,
    overrides: Mapping[str, CurriculumLevel] | None = None,
) -> CurriculumLevel:
    return curriculum_entry(lemma, overrides)[0]


@cache
def _base_excluded_lemmas(level: ExcludeLevel) -> tuple[str, ...]:
    stages = EXCLUDED_STAGES[level]
    if not stages:
        return ()
    return tuple(word for word, (stage, _) in _index().items() if stage in stages)


def excluded_lemmas(
    level: ExcludeLevel,
    overrides: Mapping[str, CurriculumLevel] | None = None,
) -> tuple[str, ...]:
    base = _base_excluded_lemmas(level)
    if level == "none" or not overrides:
        return base
    stages = EXCLUDED_STAGES[level]
    excluded = set(base)
    for word, stage in overrides.items():
        if stage in stages:
            excluded.add(word)
        else:
            excluded.discard(word)
    return tuple(sorted(excluded))


def _known_curriculum_word(db: Session, lemma: str) -> bool:
    if lemma in _index():
        return True
    if db.get(CurriculumOverride, lemma) is not None:
        return True
    if db.scalar(select(WordOccurrence.lemma).where(WordOccurrence.lemma == lemma).limit(1)) is not None:
        return True
    from app.services.questions.english_families import family_index

    links, groups, _ = family_index()
    return lemma in links or lemma in groups


def set_curriculum_override(
    db: Session,
    *,
    lemma: str,
    curriculum_level_value: CurriculumLevel,
    actor_user_id: uuid.UUID | None,
) -> dict[str, str]:
    """写入或更新单词/词头的人工课标等级覆写并记录审计日志。"""
    key = lemma.strip().lower()
    if not _known_curriculum_word(db, key):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "未找到该单词")

    previous = db.get(CurriculumOverride, key)
    old_level = previous.curriculum_level if previous is not None else curriculum_level(key)
    old_source = "manual" if previous is not None else "default"

    stmt = insert(CurriculumOverride).values(
        lemma=key,
        curriculum_level=curriculum_level_value,
        updated_by=actor_user_id,
        updated_at=func.now(),
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[CurriculumOverride.lemma],
            set_=dict(
                curriculum_level=curriculum_level_value,
                updated_by=actor_user_id,
                updated_at=func.now(),
            ),
        )
    )
    db.add(
        AuditEvent(
            entity_type="english_curriculum_override",
            entity_id=uuid.uuid5(uuid.NAMESPACE_URL, f"english-curriculum:{key}"),
            action="english_curriculum_override.manual_set",
            actor_user_id=actor_user_id,
            actor_role="user",
            evidence={
                "lemma": key,
                "old_level": old_level,
                "old_source": old_source,
                "new_level": curriculum_level_value,
            },
        )
    )
    db.flush()
    return {
        "lemma": key,
        "curriculum_level": curriculum_level_value,
        "curriculum_source": "manual",
    }


def reset_curriculum_override(
    db: Session,
    *,
    lemma: str,
    actor_user_id: uuid.UUID | None,
) -> dict[str, str]:
    """清除人工课标等级覆写，恢复离线课标默认等级。"""
    key = lemma.strip().lower()
    existing = db.get(CurriculumOverride, key)
    if existing is not None:
        old_level = existing.curriculum_level
        db.execute(delete(CurriculumOverride).where(CurriculumOverride.lemma == key))
        db.add(
            AuditEvent(
                entity_type="english_curriculum_override",
                entity_id=uuid.uuid5(uuid.NAMESPACE_URL, f"english-curriculum:{key}"),
                action="english_curriculum_override.manual_reset",
                actor_user_id=actor_user_id,
                actor_role="user",
                evidence={
                    "lemma": key,
                    "old_level": old_level,
                    "restored_level": curriculum_level(key),
                },
            )
        )
        db.flush()
    return {
        "lemma": key,
        "curriculum_level": curriculum_level(key),
        "curriculum_source": "default",
    }
