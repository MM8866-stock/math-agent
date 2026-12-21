"""阅读篇标属于原卷，不能按题库排序、组卷位置或固定题号推断。"""

import re
from collections import defaultdict
from typing import Literal
from uuid import UUID

from sqlalchemy import ARRAY, Uuid, any_, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models import CandidateStatus, ImportJob, Paper, PaperQuestion, Question, QuestionCandidate
from app.services.questions.english_group import _NUMBER, parse_english_group
from app.services.questions.normalization import strip_original_question_no

ReadingPassage = Literal["A", "B", "C"]
READING = "reading_comprehension"
# 只消费独立首行的篇标，绝不把 A. 选项、正文中间的 (B) 当成篇标。
_HEADING = re.compile(r"(?:\(([A-Z])\)|（([A-Z])）|(?i:passage)\s+([A-Z])|([A-Z])\s*篇)")
_CHOICE_MARK = re.compile(r"(?<!\w)(?:[A-H][.．、)）]|\([A-H]\)|（[A-H]）)")


def _separate_questions(stem: str) -> int | None:
    """另一个无选项题组须有正文和连续四道非空小题，残缺的选择题不作简答处理。"""
    marks = list(_NUMBER.finditer(stem))
    if len(marks) != 4 or not stem[:marks[0].start()].strip() or _CHOICE_MARK.search(stem):
        return None
    start = int(marks[0][1])
    for index, marker in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(stem)
        if int(marker[1]) != start + index or not stem[marker.end():end].strip():
            return None
    return start


def reading_passages(stems: dict, *, shanghai_exam: bool) -> dict:
    """优先保留明示篇标。上海高考的旧卷可另有第四篇选择或独立简答题组。"""
    explicit = {}
    fourth = set()
    for key, stem in stems.items():
        first, _, body = (stem or "").strip().partition("\n")
        heading = _HEADING.fullmatch(first.strip())
        if heading:
            letter = next(value for value in heading.groups() if value)
            if letter == "D" and body.strip():
                fourth.add(key)
                continue
            if letter not in "ABC" or not body.strip():
                return {}
            explicit[key] = letter
    if len(set(explicit.values())) != len(explicit):
        return {}
    if not shanghai_exam or len(stems) not in (3, 4):
        return explicit
    ranges = []
    separate_start = None
    for key, stem in stems.items():
        group = parse_english_group(READING, stem)
        if group is None:
            if len(stems) != 4 or separate_start is not None or not stem:
                return explicit
            separate_start = _separate_questions(stem)
            if separate_start is None:
                return explicit
            continue
        numbers = [int(item["number"]) for item in group["items"]]
        ranges.append((numbers, key))
    ranges.sort(key=lambda row: row[0][0])
    if [len(numbers) for numbers, _ in ranges] not in ([4, 3, 4], [4, 3, 4, 4]):
        return explicit
    ordered = [n for numbers, _ in ranges for n in numbers]
    if ordered != list(range(ordered[0], ordered[0] + len(ordered))):
        return explicit
    if separate_start is not None and separate_start <= ordered[-1]:
        return explicit
    inferred = {key: label for (_, key), label in zip(ranges[:3], "ABC", strict=True)}
    if fourth and (len(ranges) != 4 or fourth != {ranges[-1][1]}):
        return explicit
    if any(inferred.get(key) != label for key, label in explicit.items()):
        return explicit
    return inferred


def _shanghai_exam(region: str | None, exam_type: str | None) -> bool:
    return region in ("上海", "上海市") and exam_type == "高考真题"


async def candidate_reading_passage(db: AsyncSession, candidate: QuestionCandidate) -> ReadingPassage | None:
    """候选未定稿时没有 current_result_job_id，按自己的任务隔离重导版本。"""
    rows = (await db.execute(
        select(QuestionCandidate.id, QuestionCandidate.stem_text, Paper.region, Paper.exam_type)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(
            QuestionCandidate.import_job_id == candidate.import_job_id,
            QuestionCandidate.status.notin_([CandidateStatus.superseded, CandidateStatus.rejected]),
            QuestionCandidate.split_evidence["english_question_kind"].astext == READING,
            Paper.subject == "english",
        )
    )).all()
    if not rows:
        return None
    return reading_passages(
        {row.id: row.stem_text for row in rows},
        shanghai_exam=_shanghai_exam(rows[0].region, rows[0].exam_type),
    ).get(candidate.id)


def passage_filter(passages: dict[UUID, ReadingPassage], letter: ReadingPassage) -> ColumnElement[bool]:
    """整列 UUID 只绑定一个 PostgreSQL 数组参数，空数组自然匹配零条。"""
    ids = [key for key, value in passages.items() if value == letter]
    return Question.id == any_(literal(ids, type_=ARRAY(Uuid)))


async def formal_reading_passages(
    db: AsyncSession, question_ids: list[UUID], *, paper_id: UUID | None = None,
) -> dict[UUID, ReadingPassage]:
    """一次取齐所选题及其来源卷的阅读栏目。仅合并一致的来源篇标，不随分页改变。"""
    if not question_ids:
        return {}
    target = set(question_ids)
    requested = any_(literal(question_ids, type_=ARRAY(Uuid)))
    source_papers = select(PaperQuestion.paper_id).where(
        PaperQuestion.question_id == requested,
    ).correlate(None)
    stmt = (
        select(
            Question.id, Question.stem_text, PaperQuestion.id.label("occurrence"),
            PaperQuestion.paper_id, PaperQuestion.linked_by_job_id, PaperQuestion.question_no,
            Paper.subject, Paper.region, Paper.exam_type,
            QuestionCandidate.stem_text.label("original"), QuestionCandidate.import_job_id,
        )
        .select_from(Question)
        .outerjoin(PaperQuestion, PaperQuestion.question_id == Question.id)
        .outerjoin(Paper, Paper.id == PaperQuestion.paper_id)
        .outerjoin(QuestionCandidate, QuestionCandidate.id == PaperQuestion.candidate_id)
        .where(Question.subject == "english", Question.english_question_kind == READING)
    )
    if paper_id is not None:
        stmt = stmt.where(PaperQuestion.paper_id == paper_id)
    else:
        stmt = stmt.where(or_(Question.id == requested, PaperQuestion.paper_id.in_(source_papers)))
    groups = defaultdict(dict)
    occurrences = {}
    labels = defaultdict(set)
    # 同一正式题的任一来源缺证据或相互矛盾，都不能把另一卷的篇别带入全局筛选和组卷。
    uncertain = set()
    for row in (await db.execute(stmt)).all():
        if row.occurrence is None:
            explicit = reading_passages({row.id: row.stem_text}, shanghai_exam=False)
            if row.id in explicit:
                labels[row.id].add(explicit[row.id])
            continue
        if row.subject != "english" or (
            row.linked_by_job_id and row.import_job_id and row.linked_by_job_id != row.import_job_id
        ):
            uncertain.add(row.id)
            continue
        job_id = row.linked_by_job_id or row.import_job_id
        exam = job_id is not None and _shanghai_exam(row.region, row.exam_type)
        source = strip_original_question_no(row.original or row.stem_text, row.question_no)
        groups[row.paper_id, job_id, exam][row.occurrence] = source
        occurrences[row.occurrence] = row.id
        if row.id in target and row.original is not None:
            # 正式题可能已编辑，原卷推定的 B 不能覆盖正式正文中明示的 Passage C。
            current = strip_original_question_no(row.stem_text, row.question_no)
            declared = reading_passages({row.id: current}, shanghai_exam=False)
            if row.id in declared:
                labels[row.id].add(declared[row.id])
    for (_, _, exam), stems in groups.items():
        resolved = reading_passages(stems, shanghai_exam=exam)
        for occurrence in stems:
            question_id = occurrences[occurrence]
            if question_id not in target:
                continue
            if occurrence in resolved:
                labels[question_id].add(resolved[occurrence])
            else:
                uncertain.add(question_id)
    return {key: next(iter(values)) for key, values in labels.items() if key not in uncertain and len(values) == 1}


async def question_passage_fields(
    db: AsyncSession, question: Question, *, paper_id: UUID | None = None,
) -> dict[str, ReadingPassage]:
    """GET 和编辑返回同一份篇别投影；不修改正式题或来源证据。"""
    if question.english_question_kind != READING:
        return {}
    passages = await formal_reading_passages(db, [question.id], paper_id=paper_id)
    return {"english_reading_passage": passages[question.id]} if question.id in passages else {}
