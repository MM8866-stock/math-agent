"""仅为本机历史试评解答提供只读展示。

本模块的私有模型只用于校验存量文件，禁止用作新解答的生成或导入格式。
新解答使用 question_processing 的 TeachingSolutionCard，独立分析使用 metadata 的 AnalysisPayload。
"""

import asyncio
from contextlib import ExitStack
from decimal import Decimal
import logging
import os
from pathlib import Path
from stat import S_IMODE, S_ISREG
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select

from app.auth.identity import Identity, UserRole
from app.config import settings
from app.models import PaperQuestion, Question
from app.models.question import QuestionQuality
from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.scoring import level_score, round_total
from app.services.metadata.snapshot import canonical_hash
from app.services.question_processing.jobs import snapshot_sync
from app.services.questions.content_provenance import field_content_hash, question_content_provenance
from app.services.questions.figure_references import question_figure_values
from app.services.questions.normalization import strip_original_question_no

_LOG = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[4] / ".runtime" / "paper-pilot"
_MAX_BYTES = 8 * 1024 * 1024
Text = Annotated[str, Field(min_length=1, max_length=32768, pattern=r"\S")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Method(_Record):
    name: Text
    note: Text


class _Knowledge(_Method):
    role: Literal["core", "auxiliary", "tool"]


class _Dimension(_Method):
    key: Text
    level: Literal["L0", "L1", "L2", "L3", "L4"] | None
    score: float | None
    max_score: float
    evidence_ref: Text


class _Correction(_Record):
    title: Text
    problem: Text
    fix: Text
    explanation: Text
    verification: Text


class _Solution(_Record):
    n: int = Field(gt=0)
    batch: Text
    answer: Text
    entry: Text
    steps: list[Text] = Field(min_length=1, max_length=64)
    verification: Text
    pitfall: Text
    recheck: Text
    knowledge: list[_Knowledge]
    methods: list[_Method]
    difficulty: list[_Dimension] = Field(min_length=8, max_length=8)
    score: int | None
    correction: _Correction | None
    review_owner: Text | None
    review_reasons: list[Text]

    @model_validator(mode="after")
    def validate_evidence(self):
        if {d.key for d in self.difficulty} != set(REQUIRED_DIMENSION_MAX_SCORES):
            raise ValueError("Invalid dimension set")
        refs = {f"step:{i}" for i in range(1, len(self.steps) + 1)}
        total = Decimal(0)
        for d in self.difficulty:
            maximum = Decimal(REQUIRED_DIMENSION_MAX_SCORES[d.key])
            if d.max_score != maximum or d.evidence_ref not in refs:
                raise ValueError("Invalid rubric or evidence")
            expected = level_score(maximum, d.level) if d.level is not None else None
            if d.score != expected:
                raise ValueError("Inconsistent dimension score")
            if expected is not None:
                total += expected
        if self.score != (None if any(d.level is None for d in self.difficulty) else round_total(total)):
            raise ValueError("Inconsistent score")
        if bool(self.review_reasons) != bool(self.review_owner):
            raise ValueError("Inconsistent review notice")
        return self


class _Entry(_Record):
    question_id: UUID
    source_order: int = Field(gt=0)
    version: int = Field(ge=0)
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    option_labels: list[Text | None] = Field(default_factory=list)
    solution: _Solution


class _Bundle(_Record):
    format: Literal[1]
    paper_id: UUID
    items: list[_Entry] = Field(max_length=500)


def _private_bytes(root: Path, owner: UUID, paper_id: UUID) -> bytes:
    with ExitStack() as stack:
        parent = None
        for part in (root, str(owner)):
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
            st = os.fstat(parent)
            if st.st_uid != os.geteuid() or S_IMODE(st.st_mode) != 0o700:
                raise PermissionError
        fd = os.open(f"{paper_id}.json", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            st = os.fstat(fd)
            if (not S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or
                    S_IMODE(st.st_mode) != 0o600 or st.st_size > _MAX_BYTES):
                raise PermissionError
            data = source.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError
    return data


def _read_bundle(owner: UUID, paper_id: UUID) -> dict[tuple[UUID, int], _Entry]:
    """只读当前账户私有文件。无文件是普通试卷；脏数据只停用该卷的附加展示。"""
    try:
        data = _private_bytes(_ROOT, owner, paper_id)
        bundle = _Bundle.model_validate_json(data)
        if bundle.paper_id != paper_id or len({i.source_order for i in bundle.items}) != len(bundle.items):
            raise ValueError
        return {(i.question_id, i.source_order): i for i in bundle.items}
    except FileNotFoundError:
        return {}
    except (OSError, ValidationError, ValueError):
        # Do not print ValidationError, file paths, credentials or question text.
        _LOG.warning("本机试评文件的访问权限或内容校验失败，保留原试卷。")
        return {}


class _ReadingHint(_Record):
    source_order: int = Field(gt=0)
    binding: str = Field(pattern=r"^[0-9a-f]{64}$")
    basis: Literal["historical", "default", "alias"]
    required_too: bool
    answer: Literal["original", "human"] | None
    solution: Literal["original", "human"] | None


class _ReadingIndex(_Record):
    format: Literal[1]
    paper_id: UUID
    items: list[_ReadingHint] = Field(max_length=500)


def _read_hints(owner: UUID, paper_id: UUID) -> dict[int, _ReadingHint]:
    """只读同一管理员的补充索引。索引缺失或不合规时沿用原展示。"""
    try:
        data = _private_bytes(_ROOT.with_name("paper-pilot-reading"), owner, paper_id)
        index = _ReadingIndex.model_validate_json(data)
        by_order = {i.source_order: i for i in index.items}
        if index.paper_id != paper_id or len(by_order) != len(index.items):
            raise ValueError
        return by_order
    except FileNotFoundError:
        return {}
    except (OSError, ValidationError, ValueError):
        _LOG.warning("试评阅读附注校验失败，保留原展示。")
        return {}


def _reading_note(paper_id: UUID, entry: _Entry, hint: _ReadingHint, question: Question, snap: dict) -> dict | None:
    # 附注与卷、题次、题 ID、版本、输入、图片标签及完整试评内容共同绑定。
    if hint.source_order != entry.source_order or hint.binding != canonical_hash({
        "paper_id": str(paper_id), "entry": entry.model_dump(mode="json"),
        "note": hint.model_dump(exclude={"binding"}),
    }):
        return None
    # 旧试评索引仅记录是否也适用必修，取可解本题的最小课程范围。
    scope = "hs_required" if hint.required_too else "hs_required_plus_selective"
    provenance = {}
    if hint.answer or hint.solution:
        current = question_content_provenance(question)
        for name in ("answer", "solution"):
            kind = getattr(hint, name)
            text = snap.get(f"{name}_text")
            field = current.get(name)
            if (kind and text and field and field.get("source") == kind
                    and field.get("content_hash") == field_content_hash(text)):
                provenance[name] = {"source": kind, "content_hash": field["content_hash"]}
    return {"assessment_scope": scope, "provenance": provenance}


def _pilot_eligible(identity: Identity, host: str | None) -> bool:
    return (
        identity.role is UserRole.admin
        and host == "127.0.0.1"
        and settings.ENV.strip().lower() == "development"
        and os.environ.get("AUTH_BYPASS_FOR_TEST", settings.AUTH_BYPASS_FOR_TEST) != "1"
    )


async def attach_pilot_solutions(db, paper_id: UUID, items: list[dict], identity: Identity, host: str | None) -> None:
    """只接受本机开发端的已认证管理员，并以该管理员自己的目录为授权边界。"""
    if not _pilot_eligible(identity, host):
        return
    bundle = await asyncio.to_thread(_read_bundle, identity.user_id, paper_id)
    if not bundle:
        return
    targets = {(item["question_id"], item["source_order"]): item for item in items
               if (item["question_id"], item["source_order"]) in bundle}
    if not targets:
        return
    hints = await asyncio.to_thread(_read_hints, identity.user_id, paper_id)
    # Only authorize occurrences still on this paper. Refresh fields omitted by the summary query.
    statement = (
        select(Question, PaperQuestion.source_order, PaperQuestion.question_no)
        .join(PaperQuestion, PaperQuestion.question_id == Question.id)
        .where(PaperQuestion.paper_id == paper_id, Question.quality_status == QuestionQuality.active,
               Question.id.in_({key[0] for key in targets}))
        .execution_options(populate_existing=True)
    )
    for question, order, number in (await db.execute(statement)).all():
        key = (question.id, order)
        item = targets.get(key)
        if item is None or item["question_no"] != number:
            continue
        entry = bundle[key]
        if (question.version != entry.version
                or strip_original_question_no(question.stem_text, number) != item["stem_text"]):
            continue
        # Use the real source protocol, including provenance filtering and normalized figure checksums.
        snap = await db.run_sync(snapshot_sync, question)
        if canonical_hash(snap) != entry.input_hash:
            continue
        figures = await question_figure_values(db, question.id) if snap["figures"] else []
        # The processing snapshot omits option labels; bind them separately to the exact preview.
        if [(g["artifact_id"], g["path"], g.get("role")) for g in figures] != [
            (g["artifact_id"], g["path"], g.get("role")) for g in snap["figures"]
        ] or [g.get("option_label") for g in figures] != entry.option_labels:
            continue
        item["pilot_solution"] = {
            **entry.solution.model_dump(),
            "version": question.version,
            "options_json": snap["options_json"],
            "answer_text": snap["answer_text"],
            "solution_text": snap["solution_text"],
            "figures": figures,
        }
        if hint := hints.get(order):
            if note := _reading_note(paper_id, entry, hint, question, snap):
                item["pilot_solution"]["assessment_scope"] = note["assessment_scope"]
                item["pilot_reading"] = {"provenance": note["provenance"]}


async def attach_question_pilot_solution(
    db,
    question_id: UUID,
    detail: dict,
    identity: Identity,
    host: str | None,
    *,
    paper_id: UUID | None = None,
    source_order: int | None = None,
) -> None:
    """按本题实际关联试卷复用按卷试评校验，仅在来源精确匹配或唯一有效时附加只读展示。"""
    if (
        not _pilot_eligible(identity, host)
        or (source_order is not None and (paper_id is None or source_order <= 0))
        or detail.get("id") not in (question_id, str(question_id))
        or detail.get("quality_status") != QuestionQuality.active.value
    ):
        return
    statement = (
        select(
            PaperQuestion.paper_id,
            PaperQuestion.source_order,
            PaperQuestion.question_no,
            Question.stem_text,
            Question.version,
        )
        .join(Question, Question.id == PaperQuestion.question_id)
        .where(
            PaperQuestion.question_id == question_id,
            Question.quality_status == QuestionQuality.active,
        )
        .order_by(PaperQuestion.paper_id, PaperQuestion.source_order)
    )
    if paper_id is not None:
        statement = statement.where(PaperQuestion.paper_id == paper_id)
        if source_order is not None:
            statement = statement.where(PaperQuestion.source_order == source_order)
    by_paper: dict[UUID, list[dict]] = {}
    detail_stem = detail.get("stem_text")
    detail_version = detail.get("version")
    for occ_paper_id, order, number, stem_text, version in (await db.execute(statement)).all():
        if version != detail_version:
            continue
        stripped = strip_original_question_no(stem_text, number)
        if detail_stem not in (stem_text, stripped):
            continue
        by_paper.setdefault(occ_paper_id, []).append(
            {
                "question_id": question_id,
                "source_order": order,
                "question_no": number,
                "stem_text": stripped,
            }
        )
    matched: list[dict] = []
    for occ_paper_id, probes in by_paper.items():
        await attach_pilot_solutions(db, occ_paper_id, probes, identity, host)
        for probe in probes:
            if "pilot_solution" in probe:
                matched.append(probe["pilot_solution"])
                if len(matched) > 1:
                    return
    if len(matched) == 1:
        detail["pilot_solution"] = matched[0]
