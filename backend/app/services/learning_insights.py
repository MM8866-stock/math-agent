"""错题本、学情统计与高三冲刺一对一分析。

学生端与原有 /summary 接口只读取已发布给学生的学生上传。
教师端冲刺分析与错题本融合“已发布的学生上传”与“已确认入档的正式考试”，按记录去重。
错题是判为错、部分对或未作答的题；待复核的题不进入错题本，也不计入任何分母。
"""

import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import re
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MetadataTaxonomyEntry, PaperQuestion, Question
from app.models.learning import LearningExam, LearningGrading, LearningStudent, LearningTask, MistakeMark
from app.schemas.learning_grading_items import GradeItem
from app.schemas.learning_insights import (
    ApplyRedoReviewInput,
    ArchiveIndexRow,
    BandCell,
    BandHighlight,
    BandKey,
    BandMatrixRow,
    EffectiveStrength,
    EvidenceRef,
    ExamDeltaSummary,
    ExamMatrix,
    ExamMatrixRow,
    ExamSlotBreakdown,
    ExamSlotZone,
    LossSplit,
    MasteryStatus,
    Mistake,
    MistakeFigure,
    PitfallStat,
    RecommendedCounts,
    RedoMatchItem,
    RedoReviewSuggestions,
    ReferenceExamRow,
    ReviewPlanRow,
    SlotStability,
    SlotTier,
    SlotZoneKey,
    SourceCounts,
    SprintInsights,
    Summary,
    Topic,
    TopicHealth,
    TopicHealthStatus,
    WeakPoint,
)
from app.schemas.learning_portal import PortalCheatSheet
from app.services import learning, learning_sheet_store as sheet_store
from app.services.questions.figure_duplicates import effective_figures
from app.utils.errors import BusinessError, ErrorCode

Range = Literal["30d", "90d", "all"]
MISTAKE_STATUSES = ("incorrect", "partial", "blank")
_JUDGED = ("correct", *MISTAKE_STATUSES)
_RECOVERABLE_CAUSES = ("calculation", "reading", "incomplete")
_CAPABILITY_CAUSES = ("concept", "method")
_DAYS = {"30d": 30, "90d": 90}
_RECENT_DAYS = 14
_WEAK_LIMIT = 10
_SLOT_FULL_THRESHOLD = 100.0
_STEM_SNIPPET_LEN = 180

_SLOT_META: tuple[tuple[SlotZoneKey, str, SlotTier], ...] = (
    ("basic_obj", "基础选填 1–8、13–14", "base"),
    ("mid_obj", "中档选填 9–10、15", "sprint"),
    ("hard_obj", "压轴选填 11–12、16", "stretch"),
    ("core_subj", "核心解答 17–19", "base"),
    ("hard_subj_early", "压轴大题前问 20–21(1)(2)", "sprint"),
    ("hard_subj_final", "压轴末问 20(3)、21(3)", "stretch"),
)
_SLOT_META_MAP = {key: (label, tier) for key, label, tier in _SLOT_META}
_OBJ_ZONES = {"basic_obj", "mid_obj", "hard_obj"}
_SUBJ_ZONES = {"core_subj", "hard_subj_early", "hard_subj_final"}
_STATUS_ORDER: dict[TopicHealthStatus, int] = {
    "stubborn": 0,
    "emerging": 1,
    "low_sample": 2,
    "improving": 3,
    "stable": 4,
}
_STATUS_BASE_SCORE: dict[TopicHealthStatus, float] = {
    "stubborn": 100.0,
    "emerging": 60.0,
    "low_sample": 20.0,
    "improving": 10.0,
    "stable": 0.0,
}
_SLOT_NUMBER_RE = re.compile(
    r"(\d+)(?:\s*(?:[（(]\s*(\d+)\s*[）)]|\.\s*(\d+)|[-—]\s*(\d+)|第\s*(\d+)\s*问))?"
)
_BAND_META: tuple[tuple[BandKey, str, int], ...] = (
    ("fill_1_8", "填空 1–8", 34),
    ("fill_9_12", "填空 9–12", 20),
    ("choice_13_16", "选择 13–16", 18),
    ("subj_17_19", "解答 17–19", 42),
    ("subj_20", "解答 20", 18),
    ("subj_21", "解答 21", 18),
)


def _parse_shanghai_band(number: str) -> BandKey | None:
    match = _SLOT_NUMBER_RE.search(number)
    if not match:
        return None
    main_num = int(match.group(1))
    if 1 <= main_num <= 8:
        return "fill_1_8"
    if 9 <= main_num <= 12:
        return "fill_9_12"
    if 13 <= main_num <= 16:
        return "choice_13_16"
    if 17 <= main_num <= 19:
        return "subj_17_19"
    if main_num == 20:
        return "subj_20"
    if main_num == 21:
        return "subj_21"
    return None


@dataclass(frozen=True)
class _RunRow:
    run: LearningGrading
    eff_date: date
    eff_title: str | None


def _published(student_id: UUID):
    return select(LearningGrading).where(
        LearningGrading.student_id == student_id,
        LearningGrading.work_kind.is_not(None),
        LearningGrading.published_at.is_not(None),
        LearningGrading.status.in_(("ready", "confirmed")),
    )


def _teacher_run_filter(student_id: UUID):
    return and_(
        LearningGrading.student_id == student_id,
        or_(
            and_(
                LearningGrading.work_kind.is_not(None),
                LearningGrading.published_at.is_not(None),
                LearningGrading.status.in_(("ready", "confirmed")),
            ),
            and_(
                LearningGrading.status == "confirmed",
                LearningGrading.exam_id.is_not(None),
            ),
        ),
    )


async def _teacher_runs(db: AsyncSession, student_id: UUID) -> list[_RunRow]:
    rows = await db.execute(
        select(LearningGrading, LearningExam.name, LearningExam.exam_date)
        .outerjoin(LearningExam, LearningExam.id == LearningGrading.exam_id)
        .where(_teacher_run_filter(student_id))
    )
    result = [
        _RunRow(
            run=run,
            eff_date=run.work_date or exam_date or run.created_at.date(),
            eff_title=run.work_title or exam_name or run.paper_title,
        )
        for run, exam_name, exam_date in rows.all()
    ]
    result.sort(key=lambda item: (item.eff_date, item.run.created_at, str(item.run.id)), reverse=True)
    return result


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


async def _mark_map(db: AsyncSession, runs: list[LearningGrading]) -> dict[tuple[UUID, int], tuple[MasteryStatus, int]]:
    if not runs:
        return {}
    rows = await db.execute(select(
        MistakeMark.grading_id, MistakeMark.item_index, MistakeMark.status, MistakeMark.fail_count,
    ).where(MistakeMark.grading_id.in_([run.id for run in runs])))
    return {(gid, idx): (status, fail_count) for gid, idx, status, fail_count in rows.all()}


def _try_uuid(value: str | None) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


async def _standard_paper_figures(
    db: AsyncSession, runs: list[LearningGrading],
) -> dict[UUID, tuple[UUID, list[MistakeFigure]]]:
    pq_ids: set[UUID] = set()
    for run in runs:
        if run.paper_id is None:
            continue
        for row in run.items:
            key = _try_uuid(row.get("key") if isinstance(row, dict) else None)
            if key is not None:
                pq_ids.add(key)
    if not pq_ids:
        return {}
    rows = await db.execute(
        select(PaperQuestion.id, Question.id, Question.figures)
        .join(Question, Question.id == PaperQuestion.question_id)
        .where(PaperQuestion.id.in_(pq_ids))
    )
    mapping: dict[UUID, tuple[UUID, list[MistakeFigure]]] = {}
    for pq_id, question_id, raw_figures in rows.all():
        figures = effective_figures(raw_figures) or []
        stem_figures: list[MistakeFigure] = []
        for fig in figures:
            if not isinstance(fig, dict):
                continue
            if fig.get("role") == "solution":
                continue
            artifact_id = fig.get("artifact_id")
            path = fig.get("path")
            if artifact_id and path:
                stem_figures.append(MistakeFigure(
                    artifact_id=str(artifact_id),
                    path=str(path),
                    role=str(fig["role"]) if fig.get("role") is not None else None,
                ))
        mapping[pq_id] = (question_id, stem_figures)
    return mapping


def _item_lost(item: GradeItem) -> float | None:
    if item.full_score is None or item.score is None:
        return None
    return round(max(0.0, float(item.full_score) - float(item.score)), 2)


def _stem_snippet(stem: str) -> str | None:
    cleaned = " ".join(stem.split())
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= _STEM_SNIPPET_LEN else cleaned[:_STEM_SNIPPET_LEN].rstrip() + "…"


def _parse_shanghai_slot(number: str) -> SlotZoneKey | None:
    match = _SLOT_NUMBER_RE.search(number)
    if not match:
        return None
    main_num = int(match.group(1))
    sub_str = next((group for group in match.groups()[1:] if group is not None), None)
    sub_num = int(sub_str) if sub_str is not None else None
    if main_num in range(1, 9) or main_num in (13, 14):
        return "basic_obj"
    if main_num in (9, 10, 15):
        return "mid_obj"
    if main_num in (11, 12, 16):
        return "hard_obj"
    if main_num in (17, 18, 19):
        return "core_subj"
    if main_num in (20, 21):
        if sub_num is not None and sub_num >= 3:
            return "hard_subj_final"
        return "hard_subj_early"
    return None


def _topic_keys_for_item(item: GradeItem, version: UUID | None, taxonomy: _Taxonomy) -> list[tuple]:
    if item.knowledge_ids:
        seen = []
        for key in dict.fromkeys(item.knowledge_ids):
            seen.append(("id", key, taxonomy.name(version, key), taxonomy.chapter(version, key), version))
        return seen
    if item.knowledge:
        return [("name", name, name, None, None) for name in dict.fromkeys(item.knowledge)]
    return []


def _classify_topic(
    total: int,
    wrong: int,
    recent_total: int,
    recent_wrong: int,
    earlier_wrong: int,
) -> TopicHealthStatus:
    if total < 2:
        return "low_sample"
    if wrong == 0:
        return "stable"
    if earlier_wrong >= 1 and recent_total >= 1 and recent_wrong == 0:
        return "improving"
    if (
        (earlier_wrong >= 1 and recent_wrong >= 1)
        or (wrong >= 2 and recent_wrong >= 2)
        or (recent_total == 0 and wrong >= 2)
    ):
        return "stubborn"
    return "emerging"


def _recommend_practice(
    total: int, wrong: int, kind_counts: Counter,
) -> tuple[Literal["estimated_easy", "estimated_medium", "estimated_hard"], RecommendedCounts]:
    wrong_rate = (wrong / total) if total > 0 else 0.5
    if wrong_rate >= 0.7:
        difficulty: Literal["estimated_easy", "estimated_medium", "estimated_hard"] = "estimated_easy"
    elif wrong_rate >= 0.35:
        difficulty = "estimated_medium"
    else:
        difficulty = "estimated_hard"

    obj_wrong = kind_counts["choice"] + kind_counts["fill_blank"]
    subj_wrong = kind_counts["subjective"] + kind_counts["proof"]
    if obj_wrong > subj_wrong:
        counts = RecommendedCounts(choice=2, fill_blank=3, subjective=1, proof=0)
    elif subj_wrong > obj_wrong:
        counts = RecommendedCounts(choice=1, fill_blank=2, subjective=3, proof=0)
    else:
        counts = RecommendedCounts(choice=1, fill_blank=3, subjective=2, proof=0)
    return difficulty, counts


def _compute_topic_health(
    entries: list[_RunRow],
    taxonomy: _Taxonomy,
    ref_today: date,
) -> list[TopicHealth]:
    recent_cutoff = ref_today - timedelta(days=_RECENT_DAYS)
    stats: dict[tuple[str, str], dict] = {}
    # 从旧到新遍历，确保名称、章节与目录版本取最近一次出现的记录。
    for entry in reversed(entries):
        run = entry.run
        is_recent = entry.eff_date > recent_cutoff
        for row in run.items:
            item = GradeItem.model_validate(row)
            if item.status not in _JUDGED:
                continue
            is_wrong = item.status in MISTAKE_STATUSES
            lost = _item_lost(item) or 0.0
            for kind, key, name, chapter, version in _topic_keys_for_item(item, run.taxonomy_version_id, taxonomy):
                bucket_key = (kind, key)
                bucket = stats.get(bucket_key)
                if bucket is None:
                    bucket = {
                        "id": key if kind == "id" else None,
                        "taxonomy_version_id": version if kind == "id" else None,
                        "name": name,
                        "chapter": chapter,
                        "total": 0,
                        "wrong": 0,
                        "recent_total": 0,
                        "recent_wrong": 0,
                        "earlier_total": 0,
                        "earlier_wrong": 0,
                        "lost_points": 0.0,
                        "kind_counts": Counter(),
                    }
                    stats[bucket_key] = bucket
                else:
                    bucket["name"] = name
                    if kind == "id":
                        bucket["chapter"] = chapter
                        bucket["taxonomy_version_id"] = version
                bucket["total"] += 1
                if is_wrong:
                    bucket["wrong"] += 1
                    bucket["lost_points"] += lost
                    bucket["kind_counts"][item.kind] += 1
                if is_recent:
                    bucket["recent_total"] += 1
                    if is_wrong:
                        bucket["recent_wrong"] += 1
                else:
                    bucket["earlier_total"] += 1
                    if is_wrong:
                        bucket["earlier_wrong"] += 1

    result: list[TopicHealth] = []
    for bucket in stats.values():
        status = _classify_topic(
            bucket["total"], bucket["wrong"],
            bucket["recent_total"], bucket["recent_wrong"], bucket["earlier_wrong"],
        )
        lost_points = round(bucket["lost_points"], 2)
        score = round(
            _STATUS_BASE_SCORE[status]
            + bucket["recent_wrong"] * 10.0
            + min(lost_points, 30.0) * 1.5
            + bucket["wrong"] * 4.0
            + (bucket["wrong"] / bucket["total"]) * 10.0,
            1,
        )
        rec_diff, rec_counts = _recommend_practice(
            bucket["total"], bucket["wrong"], bucket["kind_counts"],
        )
        result.append(TopicHealth(
            id=bucket["id"],
            taxonomy_version_id=bucket["taxonomy_version_id"],
            name=bucket["name"],
            chapter=bucket["chapter"],
            wrong=bucket["wrong"],
            total=bucket["total"],
            recent_wrong=bucket["recent_wrong"],
            recent_total=bucket["recent_total"],
            earlier_wrong=bucket["earlier_wrong"],
            earlier_total=bucket["earlier_total"],
            lost_points=lost_points,
            status=status,
            priority_score=score,
            recommended_difficulty=rec_diff,
            recommended_counts=rec_counts,
        ))
    result.sort(key=lambda t: (
        _STATUS_ORDER[t.status], -t.recent_wrong, -t.lost_points,
        -t.wrong, -(t.wrong / t.total if t.total else 0.0), t.name,
    ))
    return result


def _compute_exam_slots(entries: list[_RunRow], target_rate: float) -> ExamSlotBreakdown:
    full_included: list[tuple[_RunRow, list[GradeItem], float, float]] = []
    drill_included: list[tuple[_RunRow, list[GradeItem], str]] = []
    excluded_runs = 0
    for entry in entries:
        run = entry.run
        if (
            run.status != "confirmed"
            or run.exam_id is None
            or run.paper_mode == "custom"
            or run.completeness == "partial_reference"
        ):
            excluded_runs += 1
            continue
        items = [GradeItem.model_validate(row) for row in run.items]
        scored = [it for it in items if it.full_score is not None and it.score is not None]
        full_total = sum(float(it.full_score) for it in scored)
        mode = run.paper_mode or ("full_shanghai" if full_total >= _SLOT_FULL_THRESHOLD else None)
        if mode == "full_shanghai":
            if full_total < _SLOT_FULL_THRESHOLD:
                excluded_runs += 1
                continue
            score_total = sum(float(it.score) for it in scored)
            full_included.append((entry, scored, score_total, full_total))
        elif mode in ("obj_drill", "subj_drill") and scored:
            drill_included.append((entry, scored, mode))
        else:
            excluded_runs += 1

    if not full_included and not drill_included:
        return ExamSlotBreakdown(
            included_exams=0, drill_runs=0, excluded_runs=excluded_runs, unmatched_items=0,
            target_score=None, avg_full_score=None, recent_avg_score=None, gap_score=None,
            avg_recoverable_lost=0.0, avg_base_mid_lost=0.0, zones=[],
        )

    zone_totals: dict[SlotZoneKey, dict] = {
        key: {
            "exam_ids": set(),
            "exam_dates": {},
            "exam_scores": defaultdict(float),
            "exam_fulls": defaultdict(float),
            "item_count": 0,
            "score": 0.0,
            "full": 0.0,
            "lost": 0.0,
            "rec_lost": 0.0,
            "cap_lost": 0.0,
        }
        for key, _, _ in _SLOT_META
    }
    unmatched_items = 0
    total_rec_lost = 0.0
    total_base_mid_lost = 0.0

    def _accumulate(entry: _RunRow, item: GradeItem, zone: SlotZoneKey, *, is_full: bool) -> None:
        nonlocal total_rec_lost, total_base_mid_lost
        eid = entry.run.id
        full_val = float(item.full_score)
        score_val = float(item.score)
        lost_val = max(0.0, full_val - score_val)
        bucket = zone_totals[zone]
        bucket["exam_ids"].add(eid)
        bucket["exam_dates"][eid] = (entry.eff_date, entry.run.created_at, str(eid))
        bucket["exam_scores"][eid] += score_val
        bucket["exam_fulls"][eid] += full_val
        bucket["item_count"] += 1
        bucket["score"] += score_val
        bucket["full"] += full_val
        bucket["lost"] += lost_val
        if lost_val > 0 and item.status in MISTAKE_STATUSES:
            if item.status == "blank" or item.error_cause in _CAPABILITY_CAUSES:
                bucket["cap_lost"] += lost_val
            elif item.error_cause in _RECOVERABLE_CAUSES:
                bucket["rec_lost"] += lost_val
                if is_full:
                    total_rec_lost += lost_val
        if is_full and _SLOT_META_MAP[zone][1] in ("base", "sprint"):
            total_base_mid_lost += lost_val

    for entry, scored, _, _ in full_included:
        for item in scored:
            zone = _parse_shanghai_slot(item.number)
            if zone is None:
                unmatched_items += 1
                continue
            _accumulate(entry, item, zone, is_full=True)

    for entry, scored, mode in drill_included:
        allowed = _OBJ_ZONES if mode == "obj_drill" else _SUBJ_ZONES
        for item in scored:
            zone = _parse_shanghai_slot(item.number)
            if zone is None or zone not in allowed:
                unmatched_items += 1
                continue
            _accumulate(entry, item, zone, is_full=False)

    zones: list[ExamSlotZone] = []
    for key, label, tier in _SLOT_META:
        bucket = zone_totals[key]
        exam_count = len(bucket["exam_ids"])
        if exam_count == 0:
            continue
        ordered_eids = sorted(bucket["exam_ids"], key=lambda eid: bucket["exam_dates"][eid])
        ordered_rates = [
            bucket["exam_scores"][eid] * 100.0 / bucket["exam_fulls"][eid]
            for eid in ordered_eids
            if bucket["exam_fulls"][eid] > 0
        ]
        score_rate = round(bucket["score"] * 100.0 / bucket["full"], 1) if bucket["full"] > 0 else 0.0
        spread = (max(ordered_rates) - min(ordered_rates)) / 100.0 if len(ordered_rates) >= 2 else 0.0
        if score_rate >= 85.0 and spread <= 0.15:
            stability: SlotStability = "stable"
        elif spread >= 0.25:
            stability = "volatile"
        elif score_rate < 65.0:
            stability = "weak"
        elif spread >= 0.18:
            stability = "volatile"
        else:
            stability = "stable"

        latest_rate: float | None = round(ordered_rates[-1], 1) if ordered_rates else None
        if len(ordered_rates) >= 2:
            prev_avg_rate: float | None = round(sum(ordered_rates[:-1]) / len(ordered_rates[:-1]), 1)
            rate_delta: float | None = round(latest_rate - prev_avg_rate, 1) if latest_rate is not None else None
        else:
            prev_avg_rate = None
            rate_delta = None

        zones.append(ExamSlotZone(
            zone=key,
            label=label,
            tier=tier,
            exam_count=exam_count,
            item_count=bucket["item_count"],
            avg_score=round(bucket["score"] / exam_count, 2),
            avg_full=round(bucket["full"] / exam_count, 2),
            avg_lost=round(bucket["lost"] / exam_count, 2),
            score_rate=score_rate,
            recoverable_lost=round(bucket["rec_lost"] / exam_count, 2),
            capability_lost=round(bucket["cap_lost"] / exam_count, 2),
            stability=stability,
            latest_rate=latest_rate,
            prev_avg_rate=prev_avg_rate,
            rate_delta=rate_delta,
        ))

    count = len(full_included)
    if count > 0:
        avg_full: float | None = round(sum(full for _, _, _, full in full_included) / count, 2)
        avg_score: float | None = round(sum(score for _, _, score, _ in full_included) / count, 2)
        target_score: float | None = round(avg_full * target_rate / 100.0, 1)
        gap_score: float | None = round(max(0.0, target_score - avg_score), 1)
        avg_rec_lost = round(total_rec_lost / count, 2)
        avg_bm_lost = round(total_base_mid_lost / count, 2)
    else:
        avg_full = avg_score = target_score = gap_score = None
        avg_rec_lost = avg_bm_lost = 0.0

    return ExamSlotBreakdown(
        included_exams=count,
        drill_runs=len(drill_included),
        excluded_runs=excluded_runs,
        unmatched_items=unmatched_items,
        target_score=target_score,
        avg_full_score=avg_full,
        recent_avg_score=avg_score,
        gap_score=gap_score,
        avg_recoverable_lost=avg_rec_lost,
        avg_base_mid_lost=avg_bm_lost,
        zones=zones,
    )


def _aggregate_pitfalls(entries: list[_RunRow], ref_today: date) -> list[PitfallStat]:
    recent_cutoff = ref_today - timedelta(days=_RECENT_DAYS)
    pitfall_buckets: dict[str, dict] = {}
    for entry in entries:
        run = entry.run
        is_recent = entry.eff_date > recent_cutoff
        for row in run.items:
            item = GradeItem.model_validate(row)
            if item.status not in MISTAKE_STATUSES:
                continue
            pairs: list[tuple[str | None, str]] = (
                list(zip(item.pitfall_ids, item.pitfalls, strict=False))
                if item.pitfall_ids
                else [(None, name) for name in item.pitfalls]
            )
            for pid, pname in pairs:
                key = pid or f"name:{pname}"
                bucket = pitfall_buckets.get(key)
                if bucket is None:
                    bucket = {
                        "id": pid,
                        "name": pname,
                        "count": 0,
                        "recent_count": 0,
                        "sample_work_id": run.id,
                        "sample_number": item.number,
                        "sample_stem": _stem_snippet(item.stem),
                        "sample_date": entry.eff_date,
                    }
                    pitfall_buckets[key] = bucket
                bucket["count"] += 1
                if is_recent:
                    bucket["recent_count"] += 1
    return [
        PitfallStat(**bucket)
        for bucket in sorted(
            pitfall_buckets.values(),
            key=lambda b: (-b["count"], -b["recent_count"], b["name"]),
        )
    ]


async def mistakes(db: AsyncSession, student_id: UUID, today: date | None = None) -> list[Mistake]:
    ref_today = today or date.today()
    runs = (await db.scalars(_published(student_id).order_by(
        LearningGrading.work_date.desc(), LearningGrading.created_at.desc(), LearningGrading.id,
    ))).all()
    taxonomy = await _taxonomy(db, runs)
    marks = await _mark_map(db, runs)
    result = []
    for run in runs:
        photos = not await asyncio.to_thread(sheet_store.missing_pages, student_id, run.id, run.page_count)
        for index, row in enumerate(run.items):
            item = GradeItem.model_validate(row)
            if item.status not in MISTAKE_STATUSES:
                continue
            version = run.taxonomy_version_id
            mastery_status, fail_count = marks.get((run.id, index), ("todo", 0))
            days_open = max(0, (ref_today - run.work_date).days)
            result.append(Mistake(
                work_id=run.id, work_title=run.work_title, work_kind=run.work_kind, work_date=run.work_date,
                index=index, page_count=run.page_count,
                corrected=mastery_status != "todo",
                mastery_status=mastery_status,
                source_kind=run.work_kind,
                exam_id=run.exam_id,
                days_open=days_open,
                stubborn=(mastery_status != "mastered" and (fail_count > 0 or days_open >= _RECENT_DAYS)),
                fail_count=fail_count,
                photos=photos,
                topics=[Topic(id=key, name=taxonomy.name(version, key)) for key in item.knowledge_ids],
                chapters=list({chapter.id: chapter for chapter in
                               (taxonomy.chapter(version, key) for key in item.knowledge_ids)}.values()),
                **item.model_dump(include={
                    "number", "stem", "answer", "reference", "status", "score", "full_score", "error_cause",
                    "pitfalls", "knowledge", "diagnosis", "advice", "page",
                }),
            ))
    return result


async def teacher_mistakes(db: AsyncSession, student_id: UUID, today: date | None = None) -> list[Mistake]:
    ref_today = today or date.today()
    entries = await _teacher_runs(db, student_id)
    runs = [entry.run for entry in entries]
    taxonomy = await _taxonomy(db, runs)
    marks = await _mark_map(db, runs)
    figures_map = await _standard_paper_figures(db, runs)
    health = _compute_topic_health(entries, taxonomy, ref_today)
    stubborn_ids = {t.id for t in health if t.status == "stubborn" and t.id is not None}
    stubborn_names = {t.name for t in health if t.status == "stubborn" and t.id is None}

    result: list[Mistake] = []
    for entry in entries:
        run = entry.run
        photos = (
            not await asyncio.to_thread(sheet_store.missing_pages, student_id, run.id, run.page_count)
            if run.work_kind is not None else False
        )
        source_kind = run.work_kind if run.work_kind is not None else "exam"
        version = run.taxonomy_version_id
        for index, row in enumerate(run.items):
            item = GradeItem.model_validate(row)
            if item.status not in MISTAKE_STATUSES:
                continue
            mastery_status, fail_count = marks.get((run.id, index), ("todo", 0))
            days_open = max(0, (ref_today - entry.eff_date).days)
            has_stubborn_topic = any(key in stubborn_ids for key in item.knowledge_ids) or (
                not item.knowledge_ids and any(name in stubborn_names for name in item.knowledge)
            )
            topics = (
                [Topic(id=key, name=taxonomy.name(version, key)) for key in item.knowledge_ids]
                if item.knowledge_ids
                else [Topic(id=f"name:{name}", name=name) for name in dict.fromkeys(item.knowledge)]
            )
            chapters = list({
                chapter.id: chapter for chapter in (taxonomy.chapter(version, key) for key in item.knowledge_ids)
            }.values())
            pq_id = _try_uuid(item.key) if run.paper_id is not None else None
            fig_info = figures_map.get(pq_id) if pq_id is not None else None
            result.append(Mistake(
                work_id=run.id,
                work_title=entry.eff_title,
                work_kind=run.work_kind,
                work_date=entry.eff_date,
                page_count=run.page_count,
                index=index,
                corrected=mastery_status != "todo",
                mastery_status=mastery_status,
                source_kind=source_kind,
                exam_id=run.exam_id,
                days_open=days_open,
                stubborn=mastery_status != "mastered" and (
                    fail_count > 0 or has_stubborn_topic or days_open >= _RECENT_DAYS
                ),
                fail_count=fail_count,
                question_id=fig_info[0] if fig_info else None,
                stem_figures=fig_info[1] if fig_info else [],
                photos=photos,
                topics=topics,
                chapters=chapters,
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
    """重复标记或撤销都是幂等的。锁住记录，避免与老师重新批改或复验攻克交错。"""
    await _mistake_run(db, student_id, work_id, index)
    if corrected:
        await db.execute(
            insert(MistakeMark)
            .values(grading_id=work_id, item_index=index, status="corrected")
            .on_conflict_do_nothing()
        )
        return
    existing = await db.scalar(
        select(MistakeMark.status).where(MistakeMark.grading_id == work_id, MistakeMark.item_index == index)
    )
    if existing == "mastered":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "该题已由老师复验攻克，如需重开请联系老师")
    await db.execute(delete(MistakeMark).where(MistakeMark.grading_id == work_id, MistakeMark.item_index == index))


async def set_teacher_mistake_status(
    db: AsyncSession, student_id: UUID, work_id: UUID, index: int, status: MasteryStatus,
) -> None:
    run = await db.scalar(
        select(LearningGrading)
        .where(_teacher_run_filter(student_id), LearningGrading.id == work_id)
        .with_for_update()
    )
    if run is None or not 0 <= index < len(run.items) or run.items[index]["status"] not in MISTAKE_STATUSES:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "错题不存在或对应批改记录尚未发布/确认")
    if status == "todo":
        await db.execute(delete(MistakeMark).where(MistakeMark.grading_id == work_id, MistakeMark.item_index == index))
        return
    stmt = insert(MistakeMark).values(grading_id=work_id, item_index=index, status=status)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=["grading_id", "item_index"],
        set_={"status": status, "updated_at": func.now()},
    ))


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


async def sprint_insights(
    db: AsyncSession, student_id: UUID, period: Range, today: date | None = None,
) -> SprintInsights:
    ref_today = today or date.today()
    student = await db.get(LearningStudent, student_id)
    target_rate = float(student.target_rate) if student is not None else 85.0
    sprint_note = student.sprint_note if student is not None else None
    sprint_note_shared = bool(student.sprint_note_shared) if student is not None else False
    raw_plan = student.review_plan if student is not None and isinstance(student.review_plan, list) else []
    review_plan = [ReviewPlanRow.model_validate(row) for row in raw_plan]

    all_entries = await _teacher_runs(db, student_id)
    all_runs = [entry.run for entry in all_entries]
    all_marks = await _mark_map(db, all_runs)
    mistake_totals = {"todo": 0, "corrected": 0, "mastered": 0}
    for entry in all_entries:
        for idx, row in enumerate(entry.run.items):
            if GradeItem.model_validate(row).status in MISTAKE_STATUSES:
                status, _ = all_marks.get((entry.run.id, idx), ("todo", 0))
                mistake_totals[status] = mistake_totals.get(status, 0) + 1

    if period in _DAYS:
        cutoff = ref_today - timedelta(days=_DAYS[period])
        entries = [entry for entry in all_entries if entry.eff_date > cutoff]
    else:
        entries = all_entries

    runs = [entry.run for entry in entries]
    taxonomy = await _taxonomy(db, runs)

    exam_runs = sum(1 for run in runs if run.exam_id is not None)
    work_runs = len(runs) - exam_runs
    statuses, causes = Counter(), Counter()
    rec_count = cap_count = unc_count = scored_mistake_count = 0
    rec_lost = cap_lost = 0.0

    for entry in entries:
        run = entry.run
        for row in run.items:
            item = GradeItem.model_validate(row)
            if item.status not in _JUDGED:
                continue
            statuses[item.status] += 1
            if item.status not in MISTAKE_STATUSES:
                continue
            lost = _item_lost(item)
            if lost is not None:
                scored_mistake_count += 1
            if item.status == "blank":
                cap_count += 1
                if lost is not None:
                    cap_lost += lost
            else:
                cause = item.error_cause or "unclassified"
                causes[cause] += 1
                if cause in _RECOVERABLE_CAUSES:
                    rec_count += 1
                    if lost is not None:
                        rec_lost += lost
                elif cause in _CAPABILITY_CAUSES:
                    cap_count += 1
                    if lost is not None:
                        cap_lost += lost
                else:
                    unc_count += 1

    pitfalls = _aggregate_pitfalls(entries, ref_today)
    topics = _compute_topic_health(entries, taxonomy, ref_today)
    exam_slots = _compute_exam_slots(entries, target_rate)
    photos_map: dict[UUID, bool] = {}
    for entry in all_entries:
        if entry.run.work_kind is not None:
            photos_map[entry.run.id] = not await asyncio.to_thread(
                sheet_store.missing_pages, student_id, entry.run.id, entry.run.page_count,
            )
        else:
            photos_map[entry.run.id] = False
    exam_matrix = _compute_exam_matrix(entries, photos_map)
    effective_strengths = _compute_effective_strengths(topics, entries, taxonomy, photos_map)
    archive_index = await _compute_archive_index(db, student_id, photos_map)

    return SprintInsights(
        range=period,
        sources=SourceCounts(total_runs=len(runs), exam_runs=exam_runs, work_runs=work_runs),
        judged=sum(statuses.values()),
        correct=statuses["correct"],
        partial=statuses["partial"],
        incorrect=statuses["incorrect"],
        blank=statuses["blank"],
        loss_split=LossSplit(
            recoverable_count=rec_count,
            capability_count=cap_count,
            unclassified_count=unc_count,
            recoverable_lost=round(rec_lost, 2),
            capability_lost=round(cap_lost, 2),
            scored_mistake_count=scored_mistake_count,
        ),
        causes=dict(causes),
        pitfalls=pitfalls,
        topics=topics,
        exam_slots=exam_slots,
        sprint_note=sprint_note,
        sprint_note_shared=sprint_note_shared,
        mistake_totals=mistake_totals,
        exam_matrix=exam_matrix,
        effective_strengths=effective_strengths,
        archive_index=archive_index,
        review_plan=review_plan,
    )


def _compute_exam_matrix(entries: list[_RunRow], photos_map: dict[UUID, bool]) -> ExamMatrix:
    ordered = sorted(entries, key=lambda e: (e.eff_date, e.run.created_at, str(e.run.id)))
    complete_exams: list[ExamMatrixRow] = []
    reference_exams: list[ReferenceExamRow] = []
    band_cells: dict[BandKey, list[BandCell]] = {key: [] for key, _, _ in _BAND_META}
    band_totals: dict[BandKey, tuple[float, float]] = {key: (0.0, 0.0) for key, _, _ in _BAND_META}

    for entry in ordered:
        run = entry.run
        items = [GradeItem.model_validate(row) for row in run.items]
        scored = [it for it in items if it.full_score is not None and it.score is not None]
        full_total = sum(float(it.full_score) for it in scored)
        score_total = sum(float(it.score) for it in scored)
        is_complete_exam = (
            run.status == "confirmed"
            and run.exam_id is not None
            and run.completeness == "complete"
            and run.paper_mode not in ("custom", "obj_drill", "subj_drill")
            and full_total >= _SLOT_FULL_THRESHOLD
        )
        title = entry.eff_title or "未命名试卷"
        if not is_complete_exam:
            if run.completeness == "partial_reference" or (run.exam_id is not None and full_total < _SLOT_FULL_THRESHOLD):
                reference_exams.append(ReferenceExamRow(
                    run_id=run.id,
                    name=title,
                    exam_date=entry.eff_date,
                    completeness=run.completeness,
                    judged_count=sum(1 for it in items if it.status in _JUDGED),
                    estimated_score=round(score_total, 2) if scored else None,
                    page_count=run.page_count,
                    has_photos=photos_map.get(run.id, False),
                    page_roles=run.page_roles,
                ))
            continue

        fill_score = choice_score = subj_score = 0.0
        exam_band_score: dict[BandKey, float] = defaultdict(float)
        exam_band_full: dict[BandKey, float] = defaultdict(float)
        for item in scored:
            val = float(item.score)
            full_val = float(item.full_score)
            band = _parse_shanghai_band(item.number)
            if band in ("fill_1_8", "fill_9_12"):
                fill_score += val
            elif band == "choice_13_16":
                choice_score += val
            elif band in ("subj_17_19", "subj_20", "subj_21"):
                subj_score += val
            elif item.kind == "fill_blank":
                fill_score += val
            elif item.kind == "choice":
                choice_score += val
            else:
                subj_score += val
            if band is not None:
                exam_band_score[band] += val
                exam_band_full[band] += full_val

        obj_score = fill_score + choice_score
        complete_exams.append(ExamMatrixRow(
            run_id=run.id,
            exam_id=run.exam_id,
            name=title,
            exam_date=entry.eff_date,
            date_estimated=bool(run.date_estimated),
            fill_score=round(fill_score, 2),
            choice_score=round(choice_score, 2),
            objective_score=round(obj_score, 2),
            subjective_score=round(subj_score, 2),
            total_score=round(score_total, 2),
            total_full=round(full_total, 2),
            page_count=run.page_count,
            has_photos=photos_map.get(run.id, False),
            page_roles=run.page_roles,
        ))
        for key, _, _ in _BAND_META:
            bf = exam_band_full[key]
            if bf <= 0:
                continue
            bs = exam_band_score[key]
            rate = round(bs * 100.0 / bf, 1)
            band_cells[key].append(BandCell(
                run_id=run.id, exam_name=title, score=round(bs, 2), full=round(bf, 2), rate=rate,
            ))
            prev_s, prev_f = band_totals[key]
            band_totals[key] = (prev_s + bs, prev_f + bf)

    band_matrix: list[BandMatrixRow] = []
    for key, label, standard_full in _BAND_META:
        cells = band_cells[key]
        ts, tf = band_totals[key]
        if not cells or tf <= 0:
            continue
        agg_rate = round(ts * 100.0 / tf, 1)
        highlight: BandHighlight = "normal"
        if agg_rate < 35.0:
            highlight = "cliff"
        elif len(cells) >= 2 and (cells[-1].rate - cells[0].rate) >= 15.0:
            highlight = "progress"
        band_matrix.append(BandMatrixRow(
            band=key,
            label=label,
            standard_full=standard_full,
            per_exam=cells,
            total_score=round(ts, 2),
            total_full=round(tf, 2),
            aggregate_rate=agg_rate,
            highlight=highlight,
        ))

    delta_summary: ExamDeltaSummary | None = None
    if len(complete_exams) >= 2:
        first, latest = complete_exams[0], complete_exams[-1]
        delta_summary = ExamDeltaSummary(
            first_name=first.name,
            latest_name=latest.name,
            total_delta=round(latest.total_score - first.total_score, 2),
            objective_delta=round(latest.objective_score - first.objective_score, 2),
            subjective_delta=round(latest.subjective_score - first.subjective_score, 2),
        )

    return ExamMatrix(
        complete_exams=complete_exams,
        reference_exams=reference_exams,
        band_matrix=band_matrix,
        delta_summary=delta_summary,
    )


def _compute_effective_strengths(
    topics: list[TopicHealth],
    entries: list[_RunRow],
    taxonomy: _Taxonomy,
    photos_map: dict[UUID, bool],
) -> list[EffectiveStrength]:
    candidates = [t for t in topics if t.status in ("improving", "stable")][:6]
    if not candidates:
        return []
    result: list[EffectiveStrength] = []
    for topic in candidates:
        ev: list[EvidenceRef] = []
        seen_runs: set[UUID] = set()
        for entry in entries:
            if entry.run.id in seen_runs:
                continue
            hit_page: int | None = None
            for row in entry.run.items:
                item = GradeItem.model_validate(row)
                if item.status != "correct":
                    continue
                keys = _topic_keys_for_item(item, entry.run.taxonomy_version_id, taxonomy)
                if topic.id is not None and any(k[0] == "id" and k[1] == topic.id for k in keys):
                    hit_page = item.page
                    break
                if topic.id is None and any(k[0] == "name" and k[2] == topic.name for k in keys):
                    hit_page = item.page
                    break
            else:
                continue
            seen_runs.add(entry.run.id)
            ev.append(EvidenceRef(
                run_id=entry.run.id,
                title=entry.eff_title or "答卷记录",
                date=entry.eff_date,
                page=hit_page,
                has_photos=photos_map.get(entry.run.id, False),
            ))
            if len(ev) >= 3:
                break
        result.append(EffectiveStrength(
            id=topic.id,
            name=topic.name,
            chapter=topic.chapter,
            status=topic.status,  # type: ignore[arg-type]
            evidence=ev,
        ))
    return result


async def _compute_archive_index(
    db: AsyncSession, student_id: UUID, photos_map: dict[UUID, bool],
) -> list[ArchiveIndexRow]:
    rows = (await db.execute(
        select(LearningGrading, LearningExam.name, LearningExam.exam_date)
        .outerjoin(LearningExam, LearningExam.id == LearningGrading.exam_id)
        .where(
            LearningGrading.student_id == student_id,
            LearningGrading.status != "uploading",
        )
        .order_by(LearningGrading.work_date.desc().nulls_last(), LearningGrading.created_at.desc())
    )).all()
    index_rows: list[ArchiveIndexRow] = []
    for run, exam_name, exam_date in rows:
        has_photos = photos_map.get(run.id)
        if has_photos is None:
            has_photos = (
                not await asyncio.to_thread(sheet_store.missing_pages, student_id, run.id, run.page_count)
                if run.work_kind is not None else False
            )
        kind_label = "正式考试" if run.exam_id is not None else ("阶段测试" if run.work_kind == "test" else "作业/练习")
        index_rows.append(ArchiveIndexRow(
            run_id=run.id,
            date=run.work_date or exam_date or run.created_at.date(),
            title=run.work_title or exam_name or run.paper_title or "未命名记录",
            kind_label=kind_label,
            completeness=run.completeness,
            date_estimated=bool(run.date_estimated),
            page_count=run.page_count,
            has_photos=has_photos,
            page_roles=run.page_roles,
            status=run.status,
            published=run.published_at is not None,
        ))
    return index_rows


async def update_review_plan(
    db: AsyncSession, owner_id: UUID, student_id: UUID, items: list[ReviewPlanRow],
) -> list[ReviewPlanRow]:
    student = await learning._owned_student(db, owner_id, student_id)
    student.review_plan = [item.model_dump() for item in items]
    student.version += 1
    await db.flush()
    return items


async def update_sprint_note(
    db: AsyncSession,
    owner_id: UUID,
    student_id: UUID,
    sprint_note: str | None,
    sprint_note_shared: bool | None = None,
) -> tuple[str | None, bool]:
    student = await learning._owned_student(db, owner_id, student_id)
    student.sprint_note = sprint_note
    if sprint_note_shared is not None:
        student.sprint_note_shared = sprint_note_shared
    student.version += 1
    await db.flush()
    return student.sprint_note, bool(student.sprint_note_shared)


async def portal_cheat_sheet(
    db: AsyncSession, student: LearningStudent, period: Range = "90d", today: date | None = None,
) -> PortalCheatSheet:
    ref_today = today or date.today()
    query = _published(student.id)
    if period in _DAYS:
        query = query.where(LearningGrading.work_date > ref_today - timedelta(days=_DAYS[period]))
    runs = (await db.scalars(query.order_by(
        LearningGrading.work_date.desc(), LearningGrading.created_at.desc(), LearningGrading.id,
    ))).all()
    entries = [
        _RunRow(run=run, eff_date=run.work_date, eff_title=run.work_title)
        for run in runs
    ]
    taxonomy = await _taxonomy(db, runs)
    judged = 0
    for run in runs:
        for row in run.items:
            if GradeItem.model_validate(row).status in _JUDGED:
                judged += 1
    pitfalls = _aggregate_pitfalls(entries, ref_today)[:5]
    topics = _compute_topic_health(entries, taxonomy, ref_today)
    positive_topics = [t.name for t in topics if t.status in ("improving", "stable")][:6]
    shared = bool(student.sprint_note_shared)
    return PortalCheatSheet(
        range=period,
        works=len(runs),
        judged=judged,
        pitfalls=pitfalls,
        positive_topics=positive_topics,
        sprint_note=student.sprint_note if shared else None,
        sprint_note_shared=shared,
    )


def _match_redo_item(items: list[GradeItem], pos: int) -> GradeItem | None:
    target = str(pos)
    for item in items:
        match = _SLOT_NUMBER_RE.search(item.number)
        if match and match.group(1) == target:
            return item
    if 0 <= pos - 1 < len(items):
        return items[pos - 1]
    return None


async def redo_review_suggestions(
    db: AsyncSession, owner_id: UUID, student_id: UUID, run_id: UUID,
) -> RedoReviewSuggestions:
    await learning._owned_student(db, owner_id, student_id, read=True)
    run = await db.scalar(select(LearningGrading).where(
        LearningGrading.id == run_id, LearningGrading.student_id == student_id,
    ))
    if run is None:
        raise learning._missing()
    if run.task_id is None:
        return RedoReviewSuggestions(task_id=None, task_title=None, suggested_mastered=[], repeated_failed=[])
    task = await db.scalar(select(LearningTask).where(
        LearningTask.id == run.task_id, LearningTask.student_id == student_id,
    ))
    if task is None or not task.source_mistakes:
        return RedoReviewSuggestions(
            task_id=task.id if task else None,
            task_title=task.title if task else None,
            suggested_mastered=[],
            repeated_failed=[],
        )
    redo_items = [GradeItem.model_validate(row) for row in run.items]
    orig_ids = {UUID(ref["work_id"]) for ref in task.source_mistakes}
    marks_rows = await db.execute(select(
        MistakeMark.grading_id, MistakeMark.item_index, MistakeMark.status, MistakeMark.fail_count,
    ).where(MistakeMark.grading_id.in_(orig_ids)))
    marks = {(gid, idx): (status, fail_count) for gid, idx, status, fail_count in marks_rows.all()}

    suggested_mastered: list[RedoMatchItem] = []
    repeated_failed: list[RedoMatchItem] = []
    for pos, ref in enumerate(task.source_mistakes, start=1):
        matched = _match_redo_item(redo_items, pos)
        if matched is None or matched.status not in _JUDGED:
            continue
        wid = UUID(ref["work_id"])
        idx = int(ref["index"])
        current_mastery, fail_count = marks.get((wid, idx), ("todo", 0))
        entry = RedoMatchItem(
            work_id=wid,
            index=idx,
            original_number=str(ref["number"]),
            redo_number=matched.number,
            redo_status=matched.status,
            current_mastery=current_mastery,
            fail_count=fail_count,
        )
        if matched.status == "correct" and current_mastery != "mastered":
            suggested_mastered.append(entry)
        elif matched.status in MISTAKE_STATUSES:
            repeated_failed.append(entry)

    return RedoReviewSuggestions(
        task_id=task.id,
        task_title=task.title,
        suggested_mastered=suggested_mastered,
        repeated_failed=repeated_failed,
    )


async def apply_redo_review(
    db: AsyncSession, owner_id: UUID, student_id: UUID, run_id: UUID, body: ApplyRedoReviewInput,
) -> None:
    await learning._owned_student(db, owner_id, student_id)
    run = await db.scalar(select(LearningGrading.id).where(
        LearningGrading.id == run_id, LearningGrading.student_id == student_id,
    ))
    if run is None:
        raise learning._missing()
    for target in body.mastered:
        await set_teacher_mistake_status(db, student_id, target.work_id, target.index, "mastered")
    for target in body.failed:
        orig = await db.scalar(
            select(LearningGrading)
            .where(_teacher_run_filter(student_id), LearningGrading.id == target.work_id)
            .with_for_update()
        )
        if orig is None or not 0 <= target.index < len(orig.items) or orig.items[target.index]["status"] not in MISTAKE_STATUSES:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "错题不存在或对应批改记录尚未发布/确认")
        stmt = insert(MistakeMark).values(
            grading_id=target.work_id, item_index=target.index, status="corrected", fail_count=1,
        )
        await db.execute(stmt.on_conflict_do_update(
            index_elements=["grading_id", "item_index"],
            set_={
                "status": "corrected",
                "fail_count": MistakeMark.fail_count + 1,
                "updated_at": func.now(),
            },
        ))
