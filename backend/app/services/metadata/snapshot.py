"""正式题分析输入快照与 input_hash。

快照是分析输入的唯一事实源：题干、选项、答案、解析、公式、规范化附图引用与课程
范围。它**不**包含 question.version、元数据指针和审核状态，因此「确认知识点导致
题目版本递增」不会让同一份难度评估失效；也不复用相似题用的 content_fingerprint。

附图只读取规范化引用（artifact ID、角色、位置）、artifact 元数据白名单与内容摘要，
不读取图像字节、不写日志。模型提示词与图片 base64 组装属于后续批次。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select

from app.models import DifficultyDimension, DifficultyLevel, DifficultyRubric, File, ProcessingArtifact, Question, QuestionFigureReference
from app.models.question_metadata import QuestionMetadataRun
from app.services.metadata.catalog import TAXONOMY_COURSE_SCOPES
from app.services.metadata.matrix import MATRIX_VERSION
from app.utils.errors import BusinessError, ErrorCode

SNAPSHOT_SCHEMA_VERSION = 1
SUPPORTED_SUBJECT = "math"
# 首版只支持高中数学；这些是明确的非高中标记，未知阶段仍允许用户确认课程范围。
UNSUPPORTED_STAGE_MARKERS = (
    "初中",
    "小学",
    "大学",
    "竞赛",
    "junior",
    "primary",
    "college",
    "university",
    "contest",
)
_IMAGE_METADATA_KEYS = (
    "sha256",
    "bundle_hash",
    "source_part_id",
    "derived_from",
    "width",
    "height",
)


def metadata_error(code: ErrorCode, message: str, **details: object) -> BusinessError:
    """元数据领域共享的业务错误构造（放在最底层模块以避免循环导入）。"""

    return BusinessError(code, message, details or None)


class MetadataRunFailure(Exception):
    """一次 run 的失败原因：``error_code`` 写入 run.error_code 供对账与界面展示。"""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        details: dict | None = None,
        repairable: bool = False,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = details or {}
        self.repairable = repairable
        self.retryable = retryable

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class QuestionSnapshot:
    """一次分析的不可变输入。"""

    question_id: uuid.UUID
    course_scope: str
    payload: dict
    input_hash: str


def canonical_hash(payload: object) -> str:
    """规范化 JSON 摘要（排序键、紧凑分隔、非 ASCII 原样保留）。"""

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_jsonable,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _jsonable(value: object) -> object:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "value"):  # 枚举
        return value.value
    return str(value)


def normalize_course_scope(course_scope: object) -> str:
    """课程范围只接受首版两个受控值，不根据年级推断。"""

    if not isinstance(course_scope, str) or course_scope.strip() not in TAXONOMY_COURSE_SCOPES:
        raise metadata_error(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            "课程范围必须是受控值",
            allowed=list(TAXONOMY_COURSE_SCOPES),
        )
    return course_scope.strip()


def assert_question_supported(question: Question) -> None:
    """非数学题直接拒绝；明确的非高中阶段同样拒绝。"""

    subject = (question.subject or "").strip().lower()
    if subject != SUPPORTED_SUBJECT:
        raise metadata_error(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            "首版只支持数学题",
            subject=question.subject,
        )
    markers = " ".join(
        str(value).strip().lower()
        for value in (question.stage, question.grade)
        if value is not None and str(value).strip()
    )
    if markers and any(marker in markers for marker in UNSUPPORTED_STAGE_MARKERS):
        raise metadata_error(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            "首版不支持该学段或竞赛范围",
            stage=question.stage,
            grade=question.grade,
        )


async def resolve_course_scope(db, question_id: uuid.UUID) -> str | None:
    """取该题最近一次 run 的课程范围；没有任何 run 时返回 None。"""

    return await db.scalar(
        select(QuestionMetadataRun.course_scope)
        .where(QuestionMetadataRun.question_id == question_id)
        .order_by(
            QuestionMetadataRun.created_at.desc(),
            QuestionMetadataRun.enqueued_at.desc(),
        )
        .limit(1)
    )


def preferred_rubric_query(question: Question):
    return select(DifficultyRubric).where(
        DifficultyRubric.is_published.is_(True), DifficultyRubric.subject == "math",
        DifficultyRubric.version_key.is_not(None),
    ).order_by(
        (DifficultyRubric.version_key == MATRIX_VERSION).desc(),
        (DifficultyRubric.id == question.difficulty_rubric_id).desc(), DifficultyRubric.created_at.desc(),
    ).limit(1)


def freeze_rubric_sync(db, question: Question) -> dict:
    rubric = db.scalar(preferred_rubric_query(question))
    if rubric is None:
        return {}
    return {"rubric": {"version_key": rubric.version_key, "content_hash": rubric.content_hash}}


def rubric_snapshot_sync(db, rubric_id: uuid.UUID) -> dict:
    """完整生成与独立分析按同一规则版本读取各等级定义。"""
    dimensions = {}
    query = (
        select(DifficultyDimension, DifficultyLevel)
        .join(DifficultyLevel, DifficultyLevel.dimension_id == DifficultyDimension.id)
        .where(DifficultyDimension.rubric_id == rubric_id)
        .order_by(DifficultyDimension.sort_order, DifficultyLevel.sort_order)
    )
    for dimension, level in db.execute(query):
        row = dimensions.setdefault(dimension.key, {"name": dimension.name, "levels": {}})
        row["levels"][level.value] = level.description or level.label
    return dimensions


def allowed_source_refs(snapshot: dict) -> list[str]:
    """按冻结快照确定性计算本题合法原始来源引用列表（单一事实源）。"""
    refs = ["stem"]
    for field, ref in (("options_json", "options"), ("answer_text", "answer"), ("solution_text", "solution")):
        if snapshot.get(field):
            refs.append(ref)
    for entry in snapshot.get("figures") or []:
        ref = f"figure:{entry['position']}"
        if ref not in refs:
            refs.append(ref)
    return refs


def figure_snapshot_query(question_id: uuid.UUID):
    return (
        select(QuestionFigureReference, ProcessingArtifact, File.mime_type)
        .join(ProcessingArtifact, ProcessingArtifact.id == QuestionFigureReference.artifact_id)
        .join(File, File.id == ProcessingArtifact.file_id)
        .where(QuestionFigureReference.question_id == question_id)
        .order_by(QuestionFigureReference.position)
    )


def _serialize_figure_entries(rows) -> list[dict]:
    entries: list[dict] = []
    for reference, artifact, mime_type in rows:
        metadata = artifact.artifact_metadata if isinstance(artifact.artifact_metadata, dict) else {}
        entry = {
            "position": reference.position,
            "artifact_id": str(reference.artifact_id),
            "path": reference.path,
            "role": reference.role,
            "artifact_type": artifact.artifact_type,
            "mime_type": mime_type,
            "content_checksum": artifact.checksum,
            "artifact_metadata": {
                key: metadata[key] for key in _IMAGE_METADATA_KEYS if key in metadata
            },
        }
        entries.append(entry)
    return entries


async def figure_snapshot_entries(db, question_id: uuid.UUID) -> list[dict]:
    """规范化附图引用 + artifact 元数据白名单 + 内容摘要（不读图像字节）。"""
    return _serialize_figure_entries((await db.execute(figure_snapshot_query(question_id))).all())


def _question_snapshot(question: Question, *, course_scope: str, figures: list[dict]) -> QuestionSnapshot:
    """同步发布与异步手动分析共用唯一序列化和 hash 算法。"""
    scope = normalize_course_scope(course_scope)
    payload = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "question_id": str(question.id),
        "course_scope": scope,
        "subject": question.subject,
        "question_type": question.question_type,
        "stem_text": question.stem_text,
        "options_json": question.options_json,
        "answer_text": question.answer_text,
        "solution_text": question.solution_text,
        "formulas": question.formulas,
        "figures": figures,
    }
    return QuestionSnapshot(
        question_id=question.id,
        course_scope=scope,
        payload=payload,
        input_hash=canonical_hash(payload),
    )


async def build_question_snapshot(db, question: Question, *, course_scope: str) -> QuestionSnapshot:
    """构建快照；同一内容与范围必须得到同一个 input_hash。"""
    return _question_snapshot(question, course_scope=course_scope, figures=await figure_snapshot_entries(db, question.id))


def build_question_snapshot_sync(db, question: Question, *, course_scope: str) -> QuestionSnapshot:
    """发布事务内只读 SQL，不读取图片或访问网络。"""
    figures = _serialize_figure_entries(db.execute(figure_snapshot_query(question.id)).all())
    return _question_snapshot(question, course_scope=course_scope, figures=figures)


async def current_snapshot_hash(
    db,
    question: Question,
    *,
    course_scope: str,
) -> str:
    return (await build_question_snapshot(db, question, course_scope=course_scope)).input_hash
