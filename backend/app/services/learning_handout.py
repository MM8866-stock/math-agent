"""上海高三题位专项多日提分讲义生成服务。

支持按原卷题号精确挑选填空 1–8 / 9–12、选择 13–16、解答 17–19、解答 20/21 前两问，
安全截去第 20/21 题第（3）问压轴，自动排除该生近半年已做原题，并显式报告缺口与回退。
"""

import re
from uuid import UUID

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import Paper, PaperQuestion, Question
from app.models.question import QuestionQuality, QuestionType
from app.schemas.learning_handout import (
    HandoutBand,
    HandoutDayPlan,
    HandoutPlanRequest,
    HandoutPlanResponse,
    HandoutQuestionItem,
)
from app.schemas.learning_insights import MistakeFigure
from app.services import learning
from app.services.paper_composer.previews import _student_done_question_ids
from app.services.questions.figure_duplicates import effective_figures

_BAND_CONFIG: dict[HandoutBand, tuple[str, set[QuestionType], set[int], bool]] = {
    "fill_1_8": ("填空 1–8", {QuestionType.fill_blank}, set(range(1, 9)), False),
    "fill_9_12": ("填空 9–12", {QuestionType.fill_blank}, set(range(9, 13)), False),
    "choice_13_16": ("选择 13–16", {QuestionType.choice}, set(range(13, 17)), False),
    "subj_17_19": ("解答 17–19", {QuestionType.subjective, QuestionType.proof}, {17, 18, 19}, False),
    "subj_20_early": ("解答 20 前两问", {QuestionType.subjective, QuestionType.proof}, {20}, True),
    "subj_21_early": ("解答 21 前两问", {QuestionType.subjective, QuestionType.proof}, {21}, True),
}
_OBJ_BANDS = {"fill_1_8", "fill_9_12", "choice_13_16"}
_SUBJ_BANDS = {"subj_17_19", "subj_20_early", "subj_21_early"}
_MAIN_NO_RE = re.compile(r"(\d+)")
_PART1_RE = re.compile(r"(?:^|\n|\s)(?:[（(]\s*1\s*[）)]|①|第\s*1\s*问)")
_PART2_RE = re.compile(r"(?:^|\n|\s)(?:[（(]\s*2\s*[）)]|②|第\s*2\s*问)")
_PART3_RE = re.compile(r"(?:^|\n|\s)(?:[（(]\s*3\s*[）)]|③|第\s*3\s*问)")


def truncate_third_subquestion(stem: str) -> tuple[str, bool]:
    """仅当题干明确包含第(1)(2)问时，确定性截去第(3)问及之后内容。"""
    if not stem or not (_PART1_RE.search(stem) and _PART2_RE.search(stem)):
        return stem, False
    m2 = _PART2_RE.search(stem)
    assert m2 is not None
    m3 = _PART3_RE.search(stem, pos=m2.end())
    if m3 is None:
        return stem, False
    cut = stem[: m3.start()].rstrip()
    if not cut:
        return stem, False
    return f"{cut}\n【战略截选：本讲义仅训练前两问】", True


def _extract_main_no(question_no: str | None) -> int | None:
    if not question_no:
        return None
    match = _MAIN_NO_RE.search(question_no)
    return int(match.group(1)) if match else None


def _stem_figures(raw_figures: object) -> list[MistakeFigure]:
    figures = effective_figures(raw_figures) or []
    result: list[MistakeFigure] = []
    for fig in figures:
        if not isinstance(fig, dict) or fig.get("role") == "solution":
            continue
        artifact_id = fig.get("artifact_id")
        path = fig.get("path")
        if artifact_id and path:
            result.append(MistakeFigure(
                artifact_id=str(artifact_id),
                path=str(path),
                role=str(fig["role"]) if fig.get("role") is not None else None,
            ))
    return result


def _fill_band_type_filter():
    """上海卷历史入库常将 1–12 填空题标为 subjective，结合同卷 13–16 选择题结构精准识别。"""
    pq_choice = aliased(PaperQuestion)
    q_choice = aliased(Question)
    has_shanghai_choice = exists(
        select(1)
        .select_from(pq_choice)
        .join(q_choice, q_choice.id == pq_choice.question_id)
        .where(
            pq_choice.paper_id == Paper.id,
            pq_choice.question_no.in_(("13", "14", "15", "16")),
            q_choice.question_type == QuestionType.choice,
        )
    )
    return or_(
        Question.question_type == QuestionType.fill_blank,
        and_(
            Question.question_type == QuestionType.subjective,
            has_shanghai_choice,
        ),
    )


async def _query_band_pool(
    db: AsyncSession,
    band: HandoutBand,
    *,
    limit: int,
    exclude_ids: set[UUID],
    region_filter: str | None,
    grade_filter: bool,
    truncate_final: bool,
) -> list[HandoutQuestionItem]:
    label, qtypes, numbers, allow_truncate = _BAND_CONFIG[band]
    no_candidates: list[str] = []
    for num in sorted(numbers):
        no_candidates.extend((str(num), f"{num}.", f"第{num}题"))
    type_clause = (
        _fill_band_type_filter()
        if band in ("fill_1_8", "fill_9_12")
        else Question.question_type.in_(qtypes)
    )
    stmt = (
        select(Question, PaperQuestion.question_no, Paper.paper_title, Paper.region, Paper.exam_year)
        .join(PaperQuestion, PaperQuestion.question_id == Question.id)
        .join(Paper, Paper.id == PaperQuestion.paper_id)
        .where(
            Question.subject == "math",
            Question.quality_status == QuestionQuality.active,
            Question.merged_into_id.is_(None),
            type_clause,
            PaperQuestion.question_no.in_(no_candidates),
        )
    )
    if region_filter:
        stmt = stmt.where(Paper.region.ilike(f"%{region_filter}%"))
    if grade_filter:
        stmt = stmt.where(Paper.grade.ilike("%高三%"))
    stmt = stmt.order_by(
        Question.has_solution_text.desc(),
        Question.has_answer_text.desc(),
        Paper.exam_year.desc().nullslast(),
        Question.created_at.desc(),
    ).limit(max(limit * 4, 80))
    rows = (await db.execute(stmt)).all()

    picked: list[HandoutQuestionItem] = []
    seen_qids: set[UUID] = set(exclude_ids)
    for question, question_no, paper_title, region, exam_year in rows:
        if question.id in seen_qids:
            continue
        main_no = _extract_main_no(question_no)
        if main_no not in numbers:
            continue
        seen_qids.add(question.id)
        raw_stem = (question.stem_text or "").strip()
        if not raw_stem:
            continue
        stem_student, truncated = (
            truncate_third_subquestion(raw_stem)
            if (truncate_final and allow_truncate)
            else (raw_stem, False)
        )
        solution_text = (question.solution_text or question.analysis_text or "").strip() or None
        picked.append(HandoutQuestionItem(
            question_id=question.id,
            band=band,
            band_label=label,
            question_type=question.question_type.value,
            source_paper=paper_title,
            region=region,
            exam_year=exam_year,
            question_no=question_no,
            stem_student=stem_student,
            truncated_third_part=truncated,
            answer_text=(question.answer_text or "").strip() or None,
            solution_text=solution_text,
            stem_figures=_stem_figures(question.figures),
        ))
        if len(picked) >= limit:
            break
    return picked


async def build_handout_plan(
    db: AsyncSession, owner_id: UUID, student_id: UUID, body: HandoutPlanRequest,
) -> HandoutPlanResponse:
    student = await learning._owned_student(db, owner_id, student_id, read=True)
    done_ids = (
        await _student_done_question_ids(db, owner_id=owner_id, student_id=student_id)
        if body.exclude_done else set()
    )
    unique_bands = list(dict.fromkeys(body.target_bands))
    obj_bands = [b for b in unique_bands if b in _OBJ_BANDS]
    subj_bands = [b for b in unique_bands if b in _SUBJ_BANDS]

    # 计算每个题段的需求总量：每天常规最多 3 客观 + 2 解答
    per_obj_target = max(2, round(body.days * 3 / len(obj_bands))) if obj_bands else 0
    per_subj_target = max(2, round(body.days * 2 / len(subj_bands))) if subj_bands else 0

    pools: dict[HandoutBand, list[HandoutQuestionItem]] = {}
    used_ids: set[UUID] = set(done_ids)
    region_fallback = False
    shortfall_notes: list[str] = []

    for band in unique_bands:
        need = per_obj_target if band in _OBJ_BANDS else per_subj_target
        items = await _query_band_pool(
            db, band, limit=need, exclude_ids=used_ids,
            region_filter=body.region_filter, grade_filter=True,
            truncate_final=body.truncate_final_subquestion,
        )
        if len(items) < need and body.region_filter:
            region_fallback = True
            extra = await _query_band_pool(
                db, band, limit=need - len(items),
                exclude_ids=used_ids | {it.question_id for it in items},
                region_filter=None, grade_filter=False,
                truncate_final=body.truncate_final_subquestion,
            )
            items.extend(extra)
        label = _BAND_CONFIG[band][0]
        if len(items) < need:
            shortfall_notes.append(f"{label}题库可用新题共 {len(items)} 道（目标 {need} 道），已按实际题量编排。")
        for it in items:
            used_ids.add(it.question_id)
        pools[band] = items

    # 轮询分配到每天，第 7、14 天标为限时复测
    obj_queue: list[HandoutQuestionItem] = []
    subj_queue: list[HandoutQuestionItem] = []
    max_obj = max((len(pools[b]) for b in obj_bands), default=0)
    for idx in range(max_obj):
        for b in obj_bands:
            if idx < len(pools[b]):
                obj_queue.append(pools[b][idx])
    max_subj = max((len(pools[b]) for b in subj_bands), default=0)
    for idx in range(max_subj):
        for b in subj_bands:
            if idx < len(pools[b]):
                subj_queue.append(pools[b][idx])

    schedule: list[HandoutDayPlan] = []
    total_questions = 0
    for day in range(1, body.days + 1):
        is_checkpoint = day in (7, 14)
        day_items: list[HandoutQuestionItem] = []
        if obj_queue:
            take_obj = min(len(obj_queue), 4 if is_checkpoint else 3)
            day_items.extend(obj_queue[:take_obj])
            obj_queue = obj_queue[take_obj:]
        if subj_queue:
            take_subj = min(len(subj_queue), 2)
            day_items.extend(subj_queue[:take_subj])
            subj_queue = subj_queue[take_subj:]
        if not day_items and (obj_queue or subj_queue):
            continue
        if not day_items:
            break
        minutes = 45 if is_checkpoint else (12 if not any(i.band in _SUBJ_BANDS for i in day_items) else 40)
        label = f"第 {day:02d} 天 · 阶段限时复测" if is_checkpoint else f"第 {day:02d} 天 · 题位专项训练"
        schedule.append(HandoutDayPlan(
            day=day, label=label, is_checkpoint=is_checkpoint, minutes=minutes, items=day_items,
        ))
        total_questions += len(day_items)

    return HandoutPlanResponse(
        title=body.title,
        student_name=student.name,
        days=len(schedule),
        total_questions=total_questions,
        excluded_done_count=len(done_ids),
        region_fallback=region_fallback,
        shortfall_notes=shortfall_notes,
        schedule=schedule,
    )
