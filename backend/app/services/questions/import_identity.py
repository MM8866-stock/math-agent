"""正式入库时只归档唯一、可逐项核对的同题。索引和旧指纹均不作为同题证据。"""

from collections.abc import Iterable
from hashlib import sha256
import re
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    File,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from app.services.composer_snapshots.storage import read_storage_bytes, validate_image
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.questions.merge_identity import display_key, identity
from app.services.questions.option_figures import require_option_figure_binding
from app.utils.errors import BusinessError

# 与 0074 的表达式索引一致。只取规范化不改变的字符以缩小查询范围，
# 即使两个题干完全没有汉字或数字，最终仍逐项比较完整题面。
_BUCKET = text("""md5(regexp_replace(questions.stem_text COLLATE "C", '[^0-9一-鿿]', '', 'g')) = md5(:bucket)""")


def _bucket(stem: str) -> str:
    return re.sub("[^0-9一-鿿]", "", stem)


def lock_import_identity(db: Session, candidates: Iterable[QuestionCandidate | Question]) -> None:
    """按固定顺序先锁整卷涉及的题干，防止两份题序相反的卷互相等待。"""
    keys = {
        int.from_bytes(sha256(("import-stem:" + _bucket(q.stem_text)).encode()).digest()[:8], signed=True)
        for q in candidates
        if q.stem_text
    }
    if keys:
        db.execute(
            text("SELECT pg_advisory_xact_lock(k) FROM unnest(CAST(:keys AS bigint[])) AS k ORDER BY k"),
            {"keys": sorted(keys)},
        )


def _images(db: Session, q: Question) -> tuple | None:
    figures = q.figures if q.figures is not None else []
    if not isinstance(figures, list) or any(not isinstance(item, dict) for item in figures):
        return None
    if q.id is not None:
        refs = db.scalars(
            select(QuestionFigureReference)
            .where(
                QuestionFigureReference.question_id == q.id,
            )
            .order_by(QuestionFigureReference.position)
            .execution_options(populate_existing=True)
        ).all()
        if len(refs) != len(figures) or any(
            (n, item.get("artifact_id"), item.get("path"), item.get("role"), item.get("option_label"))
            != (ref.position, str(ref.artifact_id), ref.path, ref.role, ref.option_label)
            for n, (item, ref) in enumerate(zip(figures, refs, strict=True))
        ):
            return None
    result = []
    for item in figures:
        role = item.get("role")
        if role not in ("stem", "solution"):
            return None
        if role == "solution":
            continue
        try:
            artifact_id = UUID(str(item.get("artifact_id")))
        except ValueError:
            return None
        row = db.execute(
            select(File.storage_key, File.size_bytes, File.sha256, File.mime_type, ProcessingArtifact.checksum)
            .join(ProcessingArtifact, ProcessingArtifact.file_id == File.id)
            .where(ProcessingArtifact.id == artifact_id, ProcessingArtifact.import_job_id == q.created_by_job_id)
        ).one_or_none()
        if (
            not row
            or not row.mime_type.startswith("image/")
            or row.sha256 != row.checksum
            or not 0 < row.size_bytes <= MAX_ASSET_BYTES
        ):
            return None
        try:
            data = read_storage_bytes(
                storage_root=settings.STORAGE_ROOT, storage_key=row.storage_key, max_bytes=MAX_ASSET_BYTES
            )
            validate_image(
                raw=data, expected_sha256=row.sha256, expected_size=row.size_bytes, mime_type=row.mime_type
            )
        except BusinessError:
            return None  # 缺件或存储校验失败只禁止复用，不能影响原发布门禁。
        result.append((item.get("option_label"), row.sha256))
    return tuple(result)


def _key(db: Session, q: Question) -> tuple | None:
    if not q.subject or not q.stem_text or q.question_type in (None, QuestionType.unknown):
        return None
    options = q.options_json
    try:
        require_option_figure_binding(options, q.figures)
    except BusinessError:
        return None
    if q.question_type == QuestionType.choice:
        entries = options.get("options") if isinstance(options, dict) else options
        if (
            not isinstance(entries, list)
            or len(entries) < 2
            or any(isinstance(x, str) and not x.strip() for x in entries)
        ):
            return None
    images = _images(db, q)
    if images is None:
        return None
    return identity(
        dict(subject=q.subject, question_type=q.question_type, stem_text=q.stem_text, options_json=options),
        images,
    )


def _compatible(q: Question, other: Question) -> bool:
    # 独立提取的公式可能不在题干中。无法证明一致时，宁可保留两题。
    if q.formulas != other.formulas and (q.formulas or other.formulas):
        return False
    a, b = (q.answer_text or "").strip(), (other.answer_text or "").strip()
    return not a or not b or display_key(a) == display_key(b)


def find_exact_target(db: Session, question: Question) -> tuple[Question, str] | None:
    """在 READ COMMITTED 下先取事务锁，再用新快照查主记录。有歧义时不合并。"""
    if question.quality_status != QuestionQuality.active or not question.stem_text:
        return None
    lock_import_identity(db, [question])
    stem = display_key(question.stem_text)
    rows = db.execute(
        select(Question.id, Question.stem_text)
        .where(
            Question.merged_into_id.is_(None),
            Question.quality_status == QuestionQuality.active,
            Question.subject == question.subject,
            Question.question_type == question.question_type,
            _BUCKET.bindparams(bucket=_bucket(question.stem_text)),
        )
        .order_by((Question.content_fingerprint == question.content_fingerprint).desc())
    )
    # 高频题干也要检查所有可能的主记录，避免截断后遗漏冲突。只加载题面一致的完整记录。
    ids = [row.id for row in rows if display_key(row.stem_text) == stem]
    if not ids:
        return None
    key = _key(db, question)
    if key is None:
        return None
    target = None
    for question_id in ids:
        candidate = db.get(Question, question_id, populate_existing=True)
        if candidate is None or candidate.quality_status != QuestionQuality.active or _key(db, candidate) != key:
            continue
        if target is not None or not _compatible(question, candidate):
            return None
        target = candidate
    if target is None:
        return None
    # 防止同时改题、撤销或归并目标。加行锁后重新读取，不能相信会话缓存。
    target = db.scalar(
        select(Question)
        .where(
            Question.id == target.id,
            Question.quality_status == QuestionQuality.active,
            Question.merged_into_id.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if target is None or _key(db, target) != key or not _compatible(question, target):
        return None
    answers = db.scalars(
        select(Question.answer_text)
        .where(Question.merged_into_id == target.id, Question.answer_text.is_not(None))
        .execution_options(include_merged_questions=True)
    )
    if len({display_key(a) for a in (target.answer_text, question.answer_text, *answers) if a and a.strip()}) > 1:
        return None
    return target, "fingerprint" if target.content_fingerprint == question.content_fingerprint else "normalized"
