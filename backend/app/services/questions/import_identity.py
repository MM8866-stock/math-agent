"""正式入库时只归档唯一、可逐项核对的同题。支持事务内整卷批量预取与去重阶段语义凭证锁内复核。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import md5, sha256
import json
import re
from uuid import UUID

from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    File,
    ImportJob,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from app.services.composer_snapshots.storage import read_storage_bytes, validate_image
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.paper_composer.eligibility import explicit_high_school_math
from app.services.questions.merge_identity import (
    display_key,
    extended_compatibility_issue,
    formal_display_key,
    formal_identity,
    has_hard_answer_conflict,
    semantic_skeleton_key,
)
from app.services.questions.option_figures import require_option_figure_binding
from app.utils.errors import BusinessError

# 与 0080_import_identity_bucket 表达式索引严格一致：显式列出 ASCII 空白、NBSP(\u00a0) 与全角空格(\u3000)，
# 先剔除显式排版宽度参数，再取汉字与阿拉伯数字，确保 Python 与 PostgreSQL COLLATE "C" 100% 同桶同锁。
_LAYOUT_WS = "[ \\t\\n\\r\\f\\v\u00a0\u3000]"
_STRIP_LAYOUT_LENGTHS_RE = re.compile(
    rf"\\(?:hspace\*?{_LAYOUT_WS}*\{{\[^{{}}\]*\}}|kern{_LAYOUT_WS}*[-+]?[0-9.]+{_LAYOUT_WS}*[a-zA-Z]{{2}})"
    .replace(r"\{\[", r"\{[")
    .replace(r"\]*\}", r"]*\}")
)
_BUCKET_SQL_EXPR = (
    'md5(regexp_replace('
    'regexp_replace(questions.stem_text COLLATE "C", '
    "'\\\\(hspace\\*?[ \\t\\n\\r\\f\\v\u00a0\u3000]*\\{[^{}]*\\}"
    "|kern[ \\t\\n\\r\\f\\v\u00a0\u3000]*[-+]?[0-9.]+[ \\t\\n\\r\\f\\v\u00a0\u3000]*[a-zA-Z]{2})', '', 'g'), "
    "'[^0-9一-鿿]', '', 'g'))"
)
_BUCKET = text(f"{_BUCKET_SQL_EXPR} = md5(:bucket)")
_BUCKET_ANY = text(f"{_BUCKET_SQL_EXPR} = ANY(:bucket_md5s)")
_CTX_KEY = "_import_identity_ctx"


@dataclass
class _ImportIdentityContext:
    """绑定到当前事务的轻量缓存：去重锁往返、批量分桶预取与磁盘题图核验记忆化。"""

    transaction: object
    locked_keys: set[int] = field(default_factory=set)
    # bucket_md5 -> [(id, subject, question_type_value, stem_text, content_fingerprint), ...]
    prefetched_buckets: dict[str, list[tuple]] = field(default_factory=dict)
    # question_id -> list[figure join row]
    prefetched_fig_rows: dict[UUID, list] = field(default_factory=dict)
    # (storage_key, sha256, size_bytes, mime_type) -> verified_ok
    verified_files: dict[tuple[str, str, int, str], bool] = field(default_factory=dict)


@event.listens_for(Session, "after_transaction_end")
def _clear_import_identity_context(session: Session, transaction) -> None:
    ctx = session.info.get(_CTX_KEY)
    if ctx is not None and ctx.transaction is transaction:
        session.info.pop(_CTX_KEY, None)


@event.listens_for(Session, "after_soft_rollback")
def _clear_import_identity_on_rollback(session: Session, previous_transaction) -> None:
    # 任意事务或 SAVEPOINT 回滚都会释放对应子事务内获取的 advisory lock，必须清空缓存重取。
    session.info.pop(_CTX_KEY, None)


def _get_ctx(db: Session) -> _ImportIdentityContext:
    if not db.in_transaction():
        db.connection()
    tx = db.get_transaction()
    ctx = db.info.get(_CTX_KEY)
    if ctx is None or ctx.transaction is not tx:
        ctx = _ImportIdentityContext(transaction=tx)
        db.info[_CTX_KEY] = ctx
    return ctx


def _bucket(stem: str) -> str:
    cleaned = _STRIP_LAYOUT_LENGTHS_RE.sub("", stem or "")
    return re.sub("[^0-9一-鿿]", "", cleaned)


def bucket_md5(stem: str) -> str:
    return md5(_bucket(stem).encode("utf-8")).hexdigest()


def _lock_key_for_bucket(bucket: str) -> int:
    return int.from_bytes(sha256(("import-stem:" + bucket).encode("utf-8")).digest()[:8], signed=True)


def _has_nonempty_answer(q: object) -> bool:
    ans = q.get("answer_text") if isinstance(q, Mapping) else getattr(q, "answer_text", None)
    return bool(ans and str(ans).strip())


def eligible_target_for(question: object, target: object) -> bool:
    """组卷资格与唯一答案保护：不能让缺学段或缺答案的旧主记录吞掉更有价值的新增题。"""
    if getattr(question, "english_question_kind", None) != getattr(target, "english_question_kind", None):
        return False
    if explicit_high_school_math(question) and not explicit_high_school_math(target):
        return False
    if _has_nonempty_answer(question) and not _has_nonempty_answer(target):
        return False
    return True


def _validate_file_memoized(
    ctx: _ImportIdentityContext | None,
    *,
    storage_key: str,
    expected_sha256: str,
    expected_size: int,
    mime_type: str,
) -> bool:
    cache_key = (storage_key, expected_sha256, expected_size, mime_type)
    if ctx is not None and cache_key in ctx.verified_files:
        return ctx.verified_files[cache_key]
    try:
        data = read_storage_bytes(
            storage_root=settings.STORAGE_ROOT,
            storage_key=storage_key,
            max_bytes=MAX_ASSET_BYTES,
        )
        validate_image(
            raw=data,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            mime_type=mime_type,
        )
        ok = True
    except BusinessError:
        ok = False  # 缺件或存储校验失败只禁止复用，不能影响原发布门禁。
    if ctx is not None:
        ctx.verified_files[cache_key] = ok
    return ok


def batch_load_figure_rows(db: Session, question_ids: Iterable[UUID]) -> dict[UUID, list]:
    """用单条 JOIN 查询批量拉取多道正式题的配图引用与文件元数据，消除 N+1 查询。"""
    unique_ids = list(dict.fromkeys(question_ids))
    if not unique_ids:
        return {}
    rows = db.execute(
        select(
            QuestionFigureReference.question_id,
            QuestionFigureReference.position,
            QuestionFigureReference.role,
            QuestionFigureReference.option_label,
            QuestionFigureReference.artifact_id,
            QuestionFigureReference.path,
            ProcessingArtifact.import_job_id,
            ProcessingArtifact.checksum,
            File.storage_key,
            File.size_bytes,
            File.sha256,
            File.mime_type,
        )
        .outerjoin(ProcessingArtifact, ProcessingArtifact.id == QuestionFigureReference.artifact_id)
        .outerjoin(File, File.id == ProcessingArtifact.file_id)
        .where(QuestionFigureReference.question_id.in_(unique_ids))
        .order_by(QuestionFigureReference.question_id, QuestionFigureReference.position)
    ).all()
    grouped: dict[UUID, list] = {qid: [] for qid in unique_ids}
    for row in rows:
        grouped[row.question_id].append(row)
    return grouped


def batch_load_artifact_rows(db: Session, artifact_ids: Iterable[UUID]) -> dict[UUID, object]:
    unique_ids = list(dict.fromkeys(artifact_ids))
    if not unique_ids:
        return {}
    rows = db.execute(
        select(
            ProcessingArtifact.id,
            ProcessingArtifact.import_job_id,
            ProcessingArtifact.checksum,
            File.storage_key,
            File.size_bytes,
            File.sha256,
            File.mime_type,
        )
        .join(File, File.id == ProcessingArtifact.file_id)
        .where(ProcessingArtifact.id.in_(unique_ids))
    ).all()
    return {row.id: row for row in rows}


def verify_question_images(
    db: Session,
    q: Question,
    *,
    ctx: _ImportIdentityContext | None = None,
    prefetched_refs: list | None = None,
    prefetched_artifacts: dict[UUID, object] | None = None,
) -> tuple[tuple[str | None, str], ...] | None:
    """核验正式题或待发布题的配图引用一致性与磁盘图像字节，返回有序题干图签名。"""
    figures = q.figures if q.figures is not None else []
    if not isinstance(figures, list) or any(not isinstance(item, dict) for item in figures):
        return None
    if not figures:
        if q.id is not None:
            refs = prefetched_refs if prefetched_refs is not None else batch_load_figure_rows(db, [q.id]).get(q.id, [])
            if refs:
                return None
        return ()

    if q.id is not None:
        refs = prefetched_refs if prefetched_refs is not None else batch_load_figure_rows(db, [q.id]).get(q.id, [])
        if len(refs) != len(figures):
            return None
        result: list[tuple[str | None, str]] = []
        for pos, (item, ref) in enumerate(zip(figures, refs, strict=True)):
            if (
                pos != ref.position
                or item.get("artifact_id") != str(ref.artifact_id)
                or item.get("path") != ref.path
                or item.get("role") != ref.role
                or item.get("option_label") != ref.option_label
                or ref.role not in ("stem", "solution")
            ):
                return None
            if ref.role == "solution":
                continue
            if (
                not ref.storage_key
                or not ref.mime_type
                or not ref.mime_type.startswith("image/")
                or not ref.sha256
                or ref.sha256 != ref.checksum
                or ref.import_job_id != q.created_by_job_id
                or not 0 < (ref.size_bytes or 0) <= MAX_ASSET_BYTES
            ):
                return None
            if not _validate_file_memoized(
                ctx,
                storage_key=ref.storage_key,
                expected_sha256=ref.sha256,
                expected_size=ref.size_bytes,
                mime_type=ref.mime_type,
            ):
                return None
            result.append((ref.option_label, ref.sha256))
        return tuple(result)

    # 待发布新题（尚无 q.id）：按 artifact_id 批量查一次元数据并验证磁盘字节。
    stem_items: list[tuple[dict, UUID]] = []
    for item in figures:
        role = item.get("role")
        if role not in ("stem", "solution"):
            return None
        if role == "solution":
            continue
        try:
            aid = UUID(str(item.get("artifact_id")))
        except ValueError:
            return None
        stem_items.append((item, aid))
    if not stem_items:
        return ()

    art_map = (
        prefetched_artifacts
        if prefetched_artifacts is not None
        else batch_load_artifact_rows(db, [aid for _, aid in stem_items])
    )
    result = []
    for item, aid in stem_items:
        row = art_map.get(aid)
        if (
            row is None
            or row.import_job_id != q.created_by_job_id
            or not row.mime_type.startswith("image/")
            or row.sha256 != row.checksum
            or not 0 < row.size_bytes <= MAX_ASSET_BYTES
        ):
            return None
        if not _validate_file_memoized(
            ctx,
            storage_key=row.storage_key,
            expected_sha256=row.sha256,
            expected_size=row.size_bytes,
            mime_type=row.mime_type,
        ):
            return None
        result.append((item.get("option_label"), row.sha256))
    return tuple(result)


def lock_import_identity(db: Session, candidates: Iterable[QuestionCandidate | Question]) -> None:
    """按固定升序一次锁定整卷涉及的题干分桶，并批量预取唯一分桶的活跃候选以消除逐题 N+1 查询。"""
    cand_list = [c for c in candidates if getattr(c, "stem_text", None)]
    if not cand_list:
        return
    ctx = _get_ctx(db)
    buckets = [_bucket(c.stem_text) for c in cand_list]
    keys = {_lock_key_for_bucket(b) for b in buckets}
    missing = sorted(keys - ctx.locked_keys)
    if missing:
        db.execute(
            text("SELECT pg_advisory_xact_lock(k) FROM unnest(CAST(:keys AS bigint[])) AS k ORDER BY k"),
            {"keys": missing},
        )
        ctx.locked_keys.update(missing)

    # 整卷批量调用时预取本卷内仅出现一次的分桶（同卷重复分桶留给实时查询以感知本卷首题落库）。
    if len(cand_list) > 1:
        md5_counts = Counter(md5(b.encode("utf-8")).hexdigest() for b in buckets)
        to_prefetch = [
            bmd5
            for bmd5, cnt in md5_counts.items()
            if cnt == 1 and bmd5 not in ctx.prefetched_buckets
        ]
        if to_prefetch:
            rows = db.execute(
                select(
                    Question.id,
                    Question.subject,
                    Question.question_type,
                    Question.stem_text,
                    Question.content_fingerprint,
                ).where(
                    Question.merged_into_id.is_(None),
                    Question.quality_status == QuestionQuality.active,
                    _BUCKET_ANY.bindparams(bucket_md5s=to_prefetch),
                )
            ).all()
            grouped: dict[str, list[tuple]] = {bmd5: [] for bmd5 in to_prefetch}
            hit_ids: list[UUID] = []
            for row in rows:
                qtype_val = getattr(row.question_type, "value", row.question_type)
                digest = bucket_md5(row.stem_text)
                grouped.setdefault(digest, []).append(
                    (row.id, row.subject, qtype_val, row.stem_text, row.content_fingerprint)
                )
                hit_ids.append(row.id)
            ctx.prefetched_buckets.update(grouped)
            if hit_ids:
                ctx.prefetched_fig_rows.update(batch_load_figure_rows(db, hit_ids))


def _key(
    db: Session,
    q: Question,
    *,
    ctx: _ImportIdentityContext | None = None,
    prefetched_refs: list | None = None,
    images_override: tuple[tuple[str | None, str], ...] | None = None,
) -> tuple | None:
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
    images = (
        images_override
        if images_override is not None
        else verify_question_images(db, q, ctx=ctx, prefetched_refs=prefetched_refs)
    )
    if images is None:
        return None
    return formal_identity(
        dict(subject=q.subject, question_type=q.question_type, stem_text=q.stem_text, options_json=options),
        images,
    )


def compute_candidate_snapshot_hash(
    *,
    question_type: object,
    stem_text: str,
    options_json: object,
    answer_text: str | None,
    solution_text: str | None = None,
    analysis_text: str | None = None,
    key_point_text: str | None = None,
    notes_text: str | None = None,
    formulas: object,
    stem_images: tuple[tuple[str | None, str], ...],
) -> str:
    """对候选题完整语义、解题信息与题图签名计算摘要，作为去重阶段语义凭证的防漂移键。"""
    payload = {
        "question_type": getattr(question_type, "value", str(question_type)),
        "stem_text": stem_text or "",
        "options_json": options_json,
        "answer_text": answer_text,
        "solution_text": solution_text,
        "analysis_text": analysis_text,
        "key_point_text": key_point_text,
        "notes_text": notes_text,
        "formulas": formulas,
        "stem_images": [list(item) for item in stem_images],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def compute_target_snapshot_hash(
    *,
    target: Mapping | Question,
    target_images: tuple[tuple[str | None, str], ...],
    aliases_with_images: list[tuple[Mapping | Question, tuple[tuple[str | None, str], ...]]],
) -> str:
    """对目标主记录及其全部历史别名的完整语义与题图计算摘要，用于锁内防漂移复核。"""
    def _extract(obj: Mapping | Question, imgs: tuple[tuple[str | None, str], ...]) -> dict:
        if isinstance(obj, Mapping):
            get = obj.get
        else:
            get = lambda k: getattr(obj, k, None)  # noqa: E731
        return {
            "id": str(get("id")),
            "version": int(get("version")),
            "question_type": getattr(get("question_type"), "value", str(get("question_type"))),
            "stem_text": get("stem_text") or "",
            "options_json": get("options_json"),
            "answer_text": get("answer_text"),
            "solution_text": get("solution_text"),
            "formulas": get("formulas"),
            "content_provenance": get("content_provenance"),
            "stem_images": [list(item) for item in imgs],
        }

    payload = {
        "target": _extract(target, target_images),
        "aliases": sorted(
            (_extract(alias, a_imgs) for alias, a_imgs in aliases_with_images),
            key=lambda x: x["id"],
        ),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def _row_dict(q: Question) -> dict:
    return dict(
        subject=q.subject,
        question_type=q.question_type,
        stem_text=q.stem_text,
        options_json=q.options_json,
        answer_text=q.answer_text,
        formulas=q.formulas,
    )


def deterministic_group_compatible(
    db: Session,
    *,
    question: Question,
    cand_key: tuple,
    target: Question,
    aliases: Sequence[Question],
    ctx: _ImportIdentityContext,
    fig_map: Mapping[UUID, list],
) -> bool:
    """预筛与发布锁内共用的确定性同题资格校验（主记录 + 全部历史别名 + 题图/答案/公式）。"""
    if not eligible_target_for(question, target):
        return False
    if _key(db, target, ctx=ctx, prefetched_refs=fig_map.get(target.id, [])) != cand_key:
        return False
    math = question.subject in ("math", "数学")
    if math:
        if any(
            _key(db, alias, ctx=ctx, prefetched_refs=fig_map.get(alias.id, [])) != cand_key
            for alias in aliases
        ):
            return False
        records = [_row_dict(q) for q in (target, question, *aliases)]
        if has_hard_answer_conflict(
            records,
            question_type=target.question_type,
            options_json=target.options_json,
        ):
            return False
        return (
            extended_compatibility_issue(
                records,
                question_type=target.question_type,
                options_json=target.options_json,
            )
            is None
        )
    if question.formulas != target.formulas and (question.formulas or target.formulas):
        return False
    answers = [
        target.answer_text,
        question.answer_text,
        *(alias.answer_text for alias in aliases),
    ]
    return len({display_key(a) for a in answers if a and a.strip()}) <= 1


def _try_semantic_receipt_target(
    db: Session,
    question: Question,
    *,
    ctx: _ImportIdentityContext,
    cand_images: tuple[tuple[str | None, str], ...] | None,
) -> tuple[Question, str] | None:
    """消费 deduplicating 阶段写入的语义等价凭证，并在行锁（FOR UPDATE + FOR SHARE）内复核版本、唯一性与完整快照。"""
    if question.created_by_job_id is None or question.subject not in ("math", "数学"):
        return None
    job = db.get(ImportJob, question.created_by_job_id)
    if job is None:
        return None
    dedup_output = (job.stage_outputs or {}).get("deduplicating")
    if not isinstance(dedup_output, dict):
        return None
    matches = dedup_output.get("semantic_matches")
    if not isinstance(matches, dict) or not matches:
        return None

    images = cand_images if cand_images is not None else verify_question_images(db, question, ctx=ctx)
    if images is None:
        return None
    cand_hash = compute_candidate_snapshot_hash(
        question_type=question.question_type,
        stem_text=question.stem_text,
        options_json=question.options_json,
        answer_text=question.answer_text,
        solution_text=question.solution_text,
        analysis_text=getattr(question, "analysis_text", None),
        key_point_text=getattr(question, "key_point_text", None),
        notes_text=getattr(question, "notes_text", None),
        formulas=question.formulas,
        stem_images=images,
    )
    receipt = matches.get(cand_hash)
    if not isinstance(receipt, dict):
        return None
    try:
        target_id = UUID(str(receipt["target_question_id"]))
        expected_version = int(receipt["target_version"])
        expected_aliases = dict(receipt.get("alias_versions") or {})
        expected_target_hash = str(receipt["target_snapshot_hash"])
    except (KeyError, TypeError, ValueError):
        return None
    if target_id == question.id:
        return None

    cand_skel = semantic_skeleton_key(_row_dict(question), images)
    if cand_skel is None:
        return None

    target = db.scalar(
        select(Question)
        .where(
            Question.id == target_id,
            Question.quality_status == QuestionQuality.active,
            Question.merged_into_id.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        target is None
        or target.subject != question.subject
        or target.question_type != question.question_type
        or int(target.version) != expected_version
        or not eligible_target_for(question, target)
    ):
        return None

    # 在已持有的分桶事务锁下，重验同桶内不存在第二个同骨架活跃主记录，避免并发新增歧义主记录后错挂旧目标。
    other_roots = db.scalars(
        select(Question)
        .where(
            Question.merged_into_id.is_(None),
            Question.quality_status == QuestionQuality.active,
            Question.subject == question.subject,
            Question.question_type == question.question_type,
            Question.id != target.id,
            _BUCKET.bindparams(bucket=_bucket(question.stem_text)),
        )
        .execution_options(populate_existing=True)
    ).all()
    if other_roots:
        other_fig_map = batch_load_figure_rows(db, [oq.id for oq in other_roots if oq.id != question.id])
        for oq in other_roots:
            if oq.id == question.id:
                continue
            try:
                require_option_figure_binding(oq.options_json, oq.figures)
            except BusinessError:
                continue
            oq_imgs = verify_question_images(db, oq, ctx=ctx, prefetched_refs=other_fig_map.get(oq.id, []))
            if oq_imgs is not None and oq_imgs == images and semantic_skeleton_key(_row_dict(oq), oq_imgs) == cand_skel:
                return None

    # PostgreSQL FOR SHARE 锁住全部归档别名，阻断并发编辑非键字段。
    aliases = db.scalars(
        select(Question)
        .where(Question.merged_into_id == target.id)
        .order_by(Question.id)
        .with_for_update(read=True)
        .execution_options(include_merged_questions=True, populate_existing=True)
    ).all()
    prior_aliases = [a for a in aliases if str(a.id) in expected_aliases or a.created_by_job_id != question.created_by_job_id]
    same_job_aliases = [a for a in aliases if a not in prior_aliases]
    if {str(a.id): int(a.version) for a in prior_aliases} != expected_aliases:
        return None

    fig_map = batch_load_figure_rows(db, [target.id, *(a.id for a in aliases)])
    try:
        require_option_figure_binding(target.options_json, target.figures)
    except BusinessError:
        return None
    target_images = verify_question_images(db, target, ctx=ctx, prefetched_refs=fig_map.get(target.id, []))
    if target_images is None or target_images != images:
        return None
    if semantic_skeleton_key(_row_dict(target), target_images) != cand_skel:
        return None

    prior_aliases_with_images: list[tuple[Question, tuple[tuple[str | None, str], ...]]] = []
    for alias in prior_aliases:
        try:
            require_option_figure_binding(alias.options_json, alias.figures)
        except BusinessError:
            return None
        a_imgs = verify_question_images(db, alias, ctx=ctx, prefetched_refs=fig_map.get(alias.id, []))
        if a_imgs is None or a_imgs != images:
            return None
        prior_aliases_with_images.append((alias, a_imgs))

    # 同卷内若由同一有效语义凭证刚归档过完全相同的候选，严格复核其快照摘要与题图一致后允许继续复用。
    for s_alias in same_job_aliases:
        try:
            require_option_figure_binding(s_alias.options_json, s_alias.figures)
        except BusinessError:
            return None
        s_imgs = verify_question_images(db, s_alias, ctx=ctx, prefetched_refs=fig_map.get(s_alias.id, []))
        if s_imgs is None or s_imgs != images:
            return None
        s_hash = compute_candidate_snapshot_hash(
            question_type=s_alias.question_type,
            stem_text=s_alias.stem_text,
            options_json=s_alias.options_json,
            answer_text=s_alias.answer_text,
            solution_text=s_alias.solution_text,
            analysis_text=getattr(s_alias, "analysis_text", None),
            key_point_text=getattr(s_alias, "key_point_text", None),
            notes_text=getattr(s_alias, "notes_text", None),
            formulas=s_alias.formulas,
            stem_images=s_imgs,
        )
        if s_hash != cand_hash:
            return None

    actual_target_hash = compute_target_snapshot_hash(
        target=target,
        target_images=target_images,
        aliases_with_images=prior_aliases_with_images,
    )
    if actual_target_hash != expected_target_hash:
        return None

    records = [_row_dict(q) for q in (target, question, *prior_aliases, *same_job_aliases)]
    if has_hard_answer_conflict(
        records,
        question_type=target.question_type,
        options_json=target.options_json,
    ):
        return None

    return target, "semantic"


def find_exact_target(db: Session, question: Question) -> tuple[Question, str] | None:
    """在 READ COMMITTED 下先取事务锁，再用新快照查主记录；确定性优先，其次复核去重阶段语义凭证。"""
    if question.quality_status != QuestionQuality.active or not question.stem_text:
        return None
    ctx = _get_ctx(db)
    lock_import_identity(db, [question])

    math = question.subject in ("math", "数学")
    stem_key = formal_display_key if math else display_key
    stem = stem_key(question.stem_text)
    bmd5 = bucket_md5(question.stem_text)
    qtype_val = getattr(question.question_type, "value", question.question_type)

    prefetched_rows = ctx.prefetched_buckets.pop(bmd5, None)
    if prefetched_rows is not None:
        bucket_rows = [
            (rid, rstem, rfp)
            for rid, rsubj, rqtype, rstem, rfp in prefetched_rows
            if rsubj == question.subject and rqtype == qtype_val
        ]
        bucket_rows.sort(key=lambda item: item[2] != question.content_fingerprint)
        ids = [rid for rid, rstem, _ in bucket_rows if stem_key(rstem) == stem]
    else:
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
        ids = [row.id for row in rows if stem_key(row.stem_text) == stem]

    cand_images = verify_question_images(db, question, ctx=ctx)
    if cand_images is None:
        return None

    if ids:
        key = _key(db, question, ctx=ctx, images_override=cand_images)
        if key is not None:
            # 批量加载候选完整记录与配图引用，避免逐条 db.get + 逐条查图。
            cand_questions = {
                q.id: q
                for q in db.scalars(
                    select(Question)
                    .where(Question.id.in_(ids))
                    .execution_options(populate_existing=True)
                ).all()
            }
            missing_fig_ids = [qid for qid in ids if qid not in ctx.prefetched_fig_rows]
            if missing_fig_ids:
                ctx.prefetched_fig_rows.update(batch_load_figure_rows(db, missing_fig_ids))

            target = None
            ambiguous = False
            for question_id in ids:
                candidate = cand_questions.get(question_id)
                if (
                    candidate is None
                    or candidate.quality_status != QuestionQuality.active
                    or candidate.merged_into_id is not None
                    or not eligible_target_for(question, candidate)
                    or _key(
                        db,
                        candidate,
                        ctx=ctx,
                        prefetched_refs=ctx.prefetched_fig_rows.get(candidate.id, []),
                    )
                    != key
                ):
                    continue
                if target is not None or candidate.id == question.id:
                    ambiguous = True
                    break
                target = candidate

            if ambiguous:
                # 确定性路径已发现多个合法同题主记录，严禁回退消费语义凭证。
                return None

            if target is not None:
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
                if target is not None and eligible_target_for(question, target):
                    aliases = db.scalars(
                        select(Question)
                        .where(Question.merged_into_id == target.id)
                        .order_by(Question.id)
                        .with_for_update(read=True)
                        .execution_options(include_merged_questions=True, populate_existing=True)
                    ).all()
                    fig_map = batch_load_figure_rows(db, [target.id, *(a.id for a in aliases)])
                    if deterministic_group_compatible(
                        db,
                        question=question,
                        cand_key=key,
                        target=target,
                        aliases=aliases,
                        ctx=ctx,
                        fig_map=fig_map,
                    ):
                        return (
                            target,
                            "fingerprint"
                            if target.content_fingerprint == question.content_fingerprint
                            else "normalized",
                        )

    # 确定性未命中时，仅在存在去重阶段语义凭证且锁内全量复核通过时关联。
    return _try_semantic_receipt_target(db, question, ctx=ctx, cand_images=cand_images)
