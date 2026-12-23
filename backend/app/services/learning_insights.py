"""错题本与学情统计。只读取已发布给学生的学生上传，学生端与老师端看到同一份数字。

错题是判为错、部分对或未作答的题；待复核的题不进入错题本，也不计入任何分母。
章节是知识点在记录所用目录版本中的最上级条目。历史结果没有知识点编号，只计入总数与错因。
"""

import asyncio
from collections import Counter
from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MetadataTaxonomyEntry
from app.models.learning import LearningGrading, MistakeMark
from app.schemas.learning_grading_items import GradeItem
from app.schemas.learning_insights import Mistake, Summary, Topic, WeakPoint
from app.services import learning_sheet_store as sheet_store
from app.utils.errors import BusinessError, ErrorCode

Range = Literal["30d", "90d", "all"]
MISTAKE_STATUSES = ("incorrect", "partial", "blank")
_JUDGED = ("correct", *MISTAKE_STATUSES)
_DAYS = {"30d": 30, "90d": 90}
_WEAK_LIMIT = 10


def _published(student_id: UUID):
    return select(LearningGrading).where(
        LearningGrading.student_id == student_id, LearningGrading.work_kind.is_not(None),
        LearningGrading.published_at.is_not(None), LearningGrading.status.in_(("ready", "confirmed")),
    )


class _Taxonomy:
    """按目录版本解释编号：名称与最上级章节。"""

    def __init__(self, rows) -> None:
        self._entries = {(version, stable_id): (name, parent) for version, stable_id, name, parent in rows}

    def name(self, version: UUID | None, stable_id: str) -> str:
        return self._entries.get((version, stable_id), (stable_id, None))[0]

    def chapter(self, version: UUID | None, stable_id: str) -> Topic:
        current, seen = stable_id, set()
        while (parent := self._entries.get((version, current), (None, None))[1]) and parent not in seen:
            seen.add(current)
            current = parent
        return Topic(id=current, name=self.name(version, current))


async def _taxonomy(db: AsyncSession, runs: list[LearningGrading]) -> _Taxonomy:
    versions = {run.taxonomy_version_id for run in runs if run.taxonomy_version_id}
    if not versions:
        return _Taxonomy([])
    rows = await db.execute(select(
        MetadataTaxonomyEntry.taxonomy_version_id, MetadataTaxonomyEntry.stable_id,
        MetadataTaxonomyEntry.name, MetadataTaxonomyEntry.parent_stable_id,
    ).where(MetadataTaxonomyEntry.taxonomy_version_id.in_(versions)))
    return _Taxonomy(rows.all())


async def mistakes(db: AsyncSession, student_id: UUID) -> list[Mistake]:
    runs = (await db.scalars(_published(student_id).order_by(
        LearningGrading.work_date.desc(), LearningGrading.created_at.desc(), LearningGrading.id,
    ))).all()
    taxonomy = await _taxonomy(db, runs)
    marks = set((await db.execute(select(MistakeMark.grading_id, MistakeMark.item_index).where(
        MistakeMark.grading_id.in_([run.id for run in runs]),
    ))).all()) if runs else set()
    result = []
    for run in runs:
        photos = not await asyncio.to_thread(sheet_store.missing_pages, student_id, run.id, run.page_count)
        for index, row in enumerate(run.items):
            item = GradeItem.model_validate(row)
            if item.status not in MISTAKE_STATUSES:
                continue
            version = run.taxonomy_version_id
            result.append(Mistake(
                work_id=run.id, work_title=run.work_title, work_kind=run.work_kind, work_date=run.work_date,
                index=index, page_count=run.page_count, corrected=(run.id, index) in marks, photos=photos,
                topics=[Topic(id=key, name=taxonomy.name(version, key)) for key in item.knowledge_ids],
                chapters=list({chapter.id: chapter for chapter in
                               (taxonomy.chapter(version, key) for key in item.knowledge_ids)}.values()),
                **item.model_dump(include={
                    "number", "stem", "answer", "reference", "status", "score", "full_score", "error_cause",
                    "pitfalls", "knowledge", "diagnosis", "advice", "page",
                }),
            ))
    return result


async def _mistake_run(db: AsyncSession, student_id: UUID, work_id: UUID, index: int) -> LearningGrading:
    run = await db.scalar(_published(student_id).where(LearningGrading.id == work_id).with_for_update())
    if run is None or not 0 <= index < len(run.items) or run.items[index]["status"] not in MISTAKE_STATUSES:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "错题不存在或结果已被老师撤回")
    return run


async def mark(db: AsyncSession, student_id: UUID, work_id: UUID, index: int, corrected: bool) -> None:
    """重复标记或撤销都是幂等的。锁住记录，避免与老师重新批改清除标记交错。"""
    await _mistake_run(db, student_id, work_id, index)
    if corrected:
        await db.execute(insert(MistakeMark).values(grading_id=work_id, item_index=index).on_conflict_do_nothing())
    else:
        await db.execute(delete(MistakeMark).where(MistakeMark.grading_id == work_id, MistakeMark.item_index == index))


async def clear_marks(db: AsyncSession, run_id: UUID) -> None:
    await db.execute(delete(MistakeMark).where(MistakeMark.grading_id == run_id))


async def summary(db: AsyncSession, student_id: UUID, period: Range, today: date | None = None) -> Summary:
    query = _published(student_id)
    if period in _DAYS:
        query = query.where(LearningGrading.work_date > (today or date.today()) - timedelta(days=_DAYS[period]))
    runs = (await db.scalars(query)).all()
    taxonomy = await _taxonomy(db, runs)
    statuses, causes, wrong, total = Counter(), Counter(), Counter(), Counter()
    # 编号跨目录版本稳定，按编号合并；名称与章节取最近一次作业所用版本。
    labels: dict[str, tuple[str, Topic]] = {}
    for run in sorted(runs, key=lambda run: (run.work_date, run.created_at)):
        for row in run.items:
            item = GradeItem.model_validate(row)
            if item.status not in _JUDGED:
                continue
            statuses[item.status] += 1
            if item.status in ("incorrect", "partial"):
                causes[item.error_cause or "unclassified"] += 1
            for key in dict.fromkeys(item.knowledge_ids):
                total[key] += 1
                wrong[key] += item.status in MISTAKE_STATUSES
                version = run.taxonomy_version_id
                labels[key] = taxonomy.name(version, key), taxonomy.chapter(version, key)
    weak = sorted((key for key in wrong if wrong[key]), key=lambda key: (-wrong[key], -wrong[key] / total[key], key))
    return Summary(
        range=period, works=len(runs), judged=sum(statuses.values()), correct=statuses["correct"],
        partial=statuses["partial"], incorrect=statuses["incorrect"], blank=statuses["blank"], causes=dict(causes),
        weak=[WeakPoint(id=key, name=labels[key][0], chapter=labels[key][1], wrong=wrong[key], total=total[key])
              for key in weak[:_WEAK_LIMIT]],
    )
