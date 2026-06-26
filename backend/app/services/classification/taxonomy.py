"""分类服务的知识体系和难度规则读取。"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.difficulty import (
    DifficultyDimension,
    DifficultyGradeMapping,
    DifficultyLevel,
    DifficultyRubric,
)
from app.models.topic import Topic
from app.services.classification.errors import ClassificationError
from app.services.classification_seed import DEFAULT_DIFFICULTY_RUBRIC, TOPIC_SEED


def ensure_default_taxonomy(session: Session) -> None:
    """确保默认数学知识点和难度规则已写入数据库。

    参数:
        session: 同步数据库会话。

    说明:
        如果数据库里还没有数学知识点或默认难度规则，会按内置种子数据初始化。
    """

    existing_topics = session.execute(
        select(Topic).where(Topic.subject == "math").limit(1)
    ).scalar_one_or_none()
    if existing_topics is None:
        for chapter, name, sort_order in TOPIC_SEED:
            session.add(
                Topic(
                    subject="math",
                    chapter=chapter,
                    name=name,
                    sort_order=sort_order,
                    is_active=True,
                )
            )

    existing_rubric = session.execute(
        select(DifficultyRubric).where(
            DifficultyRubric.subject == "math",
            DifficultyRubric.version == DEFAULT_DIFFICULTY_RUBRIC["version"],
        )
    ).scalar_one_or_none()
    if existing_rubric is None:
        session.execute(
            select(DifficultyRubric).where(DifficultyRubric.subject == "math")
        )
        rubric = DifficultyRubric(
            subject="math",
            name=DEFAULT_DIFFICULTY_RUBRIC["name"],
            version=DEFAULT_DIFFICULTY_RUBRIC["version"],
            description=DEFAULT_DIFFICULTY_RUBRIC["description"],
            total_score=DEFAULT_DIFFICULTY_RUBRIC["total_score"],
            is_active=True,
        )
        session.add(rubric)
        session.flush()

        for dim_index, dimension in enumerate(DEFAULT_DIFFICULTY_RUBRIC["dimensions"], start=1):
            dim = DifficultyDimension(
                rubric_id=rubric.id,
                key=dimension["key"],
                name=dimension["name"],
                description=dimension["description"],
                max_score=dimension["max_score"],
                weight=float(dimension["max_score"]),
                sort_order=dim_index,
            )
            session.add(dim)
            session.flush()
            for value, label, description, score, sort_order in dimension["levels"]:
                session.add(
                    DifficultyLevel(
                        dimension_id=dim.id,
                        value=value,
                        label=label,
                        description=description,
                        score=score,
                        sort_order=sort_order,
                    )
                )

        for min_score, max_score, difficulty, label, fine_label, sort_order in DEFAULT_DIFFICULTY_RUBRIC[
            "grade_mapping"
        ]:
            session.add(
                DifficultyGradeMapping(
                    rubric_id=rubric.id,
                    min_score=min_score,
                    max_score=max_score,
                    difficulty=difficulty,
                    label=label,
                    fine_label=fine_label,
                    sort_order=sort_order,
                )
            )
    session.commit()


def load_topics(session: Session, subject: str = "math") -> list[Topic]:
    """加载指定学科的可用知识点。

    参数:
        session: 同步数据库会话。
        subject: 学科标识，默认 math。

    返回:
        按 sort_order 排序的启用知识点列表。
    """

    ensure_default_taxonomy(session)
    return list(
        session.execute(
            select(Topic)
            .where(Topic.subject == subject, Topic.is_active.is_(True))
            .order_by(Topic.sort_order)
        ).scalars()
    )


def load_active_rubric(session: Session, subject: str = "math") -> dict[str, Any]:
    """加载指定学科当前启用的难度评分规则。

    参数:
        session: 同步数据库会话。
        subject: 学科标识，默认 math。

    返回:
        包含维度、等级和分数映射的规则字典。

    异常:
        ClassificationError: 没有找到启用的难度规则。
    """

    ensure_default_taxonomy(session)
    rubric = session.execute(
        select(DifficultyRubric)
        .where(DifficultyRubric.subject == subject, DifficultyRubric.is_active.is_(True))
        .order_by(DifficultyRubric.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if rubric is None:
        raise ClassificationError("No active difficulty rubric")

    dimensions = list(
        session.execute(
            select(DifficultyDimension)
            .where(DifficultyDimension.rubric_id == rubric.id)
            .order_by(DifficultyDimension.sort_order)
        ).scalars()
    )
    dimension_items: list[dict[str, Any]] = []
    for dimension in dimensions:
        levels = list(
            session.execute(
                select(DifficultyLevel)
                .where(DifficultyLevel.dimension_id == dimension.id)
                .order_by(DifficultyLevel.sort_order)
            ).scalars()
        )
        dimension_items.append(
            {
                "id": dimension.id,
                "key": dimension.key,
                "name": dimension.name,
                "description": dimension.description,
                "max_score": dimension.max_score,
                "levels": [
                    {
                        "value": level.value,
                        "label": level.label,
                        "description": level.description,
                        "score": level.score,
                    }
                    for level in levels
                ],
            }
        )

    mappings = list(
        session.execute(
            select(DifficultyGradeMapping)
            .where(DifficultyGradeMapping.rubric_id == rubric.id)
            .order_by(DifficultyGradeMapping.sort_order)
        ).scalars()
    )
    return {
        "id": rubric.id,
        "name": rubric.name,
        "version": rubric.version,
        "description": rubric.description,
        "total_score": rubric.total_score,
        "dimensions": dimension_items,
        "grade_mapping": [
            {
                "min_score": item.min_score,
                "max_score": item.max_score,
                "difficulty": item.difficulty,
                "label": item.label,
                "fine_label": item.fine_label,
            }
            for item in mappings
        ],
    }
