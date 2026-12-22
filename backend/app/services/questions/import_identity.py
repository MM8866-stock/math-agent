"""正式入库时只归档唯一、可逐项核对的同题。支持事务内整卷批量预取与去重阶段语义凭证锁内复核。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import md5, sha256
import json
import re
from uuid import UUID

from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session, aliased

from app.config import settings
from app.models import (
    File,
    ImportJob,
    Paper,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
    ReviewedFigurePairProof,
)
from app.services.composer_snapshots.storage import read_storage_bytes, validate_image
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.paper_composer.eligibility import explicit_high_school_math
from app.services.questions.figure_identity import (
    FIGURE_IDENTITY_VERSION,
    MathImageFingerprint,
    figure_policy,
    is_math_subject,
    math_image_fingerprint,
    png_over_math_pixel_limit,
)
from app.services.questions.merge_identity import (
    _skeleton_text,
    display_key,
    formal_identity,
    formal_stem_key,
    semantic_skeleton_key,
)
from app.services.questions.option_figures import require_option_figure_binding
from app.services.questions.preview_identity import candidate_display_key, preview_display_key
from app.utils.errors import BusinessError

IDENTITY_VERSION = "math-stem-v2"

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
# 0082 的粗筛索引只负责召回和串行化。等价方程可能改变数字，常用问法可能省略
# “已知/若”“试”“的值”及“还剩几个”后的对象。完整题面仍由两档键逐项比较。
_SEMANTIC_BUCKET_SQL_EXPR = (
    'md5(split_part(translate(regexp_replace(questions.stem_text COLLATE "C", '
    "'[^一-鿿]', '', 'g'), '已知若试的值', ''), '还', 1))"
)
_SEMANTIC_BUCKET = text(f"{_SEMANTIC_BUCKET_SQL_EXPR} = md5(:bucket)")
_SEMANTIC_BUCKET_ANY = text(f"{_SEMANTIC_BUCKET_SQL_EXPR} = ANY(:bucket_md5s)")
_WORDING_DROP = str.maketrans("", "", "已知若试的值")
_CTX_KEY = "_import_identity_ctx"


@dataclass
class _VerifiedGroup:
    baseline: str
    new_aliases: dict[UUID, tuple[int, str]] = field(default_factory=dict)


@dataclass
class _ImportIdentityContext:
    """绑定到当前事务的轻量缓存：去重锁往返、批量分桶预取与磁盘题图核验记忆化。"""

    transaction: object
    proof_matches: dict[tuple[str, UUID], tuple[UUID, UUID] | None] = field(default_factory=dict)
    locked_keys: set[int] = field(default_factory=set)
    # (import_job_id, target_id) -> 同一事务中本卷已通过锁内核验的归档
    verified_groups: dict[tuple[UUID, UUID], _VerifiedGroup] = field(default_factory=dict)
    pending_aliases: dict[Question, tuple[_VerifiedGroup, str]] = field(default_factory=dict)
    # bucket_md5 -> [(id, subject, question_type_value, stem_text, content_fingerprint), ...]
    prefetched_buckets: dict[str, list[tuple]] = field(default_factory=dict)
    # question_id -> list[figure join row]
    prefetched_fig_rows: dict[UUID, list] = field(default_factory=dict)
    # (storage_key, sha256, size_bytes, mime_type, math) -> (verified_ok, compact_pixel_fingerprint)
    verified_files: dict[
        tuple[str, str, int, str, bool], tuple[bool, MathImageFingerprint | None]
    ] = field(default_factory=dict)


@event.listens_for(Session, "pending_to_persistent")
def _record_inserted_alias(session: Session, instance: object) -> None:
    # 发布方在 find_exact_target 返回后才 flush。只登记真正写入的别名及其初始版本。
    ctx = session.info.get(_CTX_KEY)
    if ctx is not None and isinstance(instance, Question):
        pending = ctx.pending_aliases.pop(instance, None)
        if pending is not None:
            group, digest = pending
            group.new_aliases[instance.id] = (instance.version, digest)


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


def semantic_bucket(stem: str) -> str:
    return re.sub("[^一-鿿]", "", (stem or "").partition("还")[0]).translate(_WORDING_DROP)


def semantic_bucket_md5(stem: str) -> str:
    return md5(semantic_bucket(stem).encode("utf-8")).hexdigest()


def _lock_key_for_bucket(bucket: str) -> int:
    return int.from_bytes(sha256(("import-stem:" + bucket).encode("utf-8")).digest()[:8], signed=True)


def _has_nonempty_answer(q: object) -> bool:
    ans = q.get("answer_text") if isinstance(q, Mapping) else getattr(q, "answer_text", None)
    return bool(ans and str(ans).strip())


def eligible_target_for(question: object, target: object) -> bool:
    """保留组卷资格和英语细类。仅非数学科目沿用旧答案保护。"""
    if getattr(question, "english_question_kind", None) != getattr(target, "english_question_kind", None):
        return False
    if explicit_high_school_math(question) and not explicit_high_school_math(target):
        return False
    if (
        getattr(question, "subject", None) not in ("math", "数学")
        and _has_nonempty_answer(question)
        and not _has_nonempty_answer(target)
    ):
        return False
    return True


def _verified_image_digest(
    ctx: _ImportIdentityContext | None,
    *,
    storage_key: str,
    expected_sha256: str,
    expected_size: int,
    mime_type: str,
    math: bool,
) -> tuple[bool, MathImageFingerprint | None]:
    """一次读取内完成归属字节校验；常规单帧数学 PNG 同次生成紧凑像素/分块摘要。"""
    cache_key = (storage_key, expected_sha256, expected_size, mime_type, math)
    if ctx is not None and cache_key in ctx.verified_files:
        return ctx.verified_files[cache_key]
    try:
        data = read_storage_bytes(
            storage_root=settings.STORAGE_ROOT,
            storage_key=storage_key,
            max_bytes=MAX_ASSET_BYTES,
        )
        if math and png_over_math_pixel_limit(data):
            # 未经解码校验的超限图不能仅凭文件摘要参与归并。
            result: tuple[bool, MathImageFingerprint | None] = (False, None)
        else:
            validate_image(
                raw=data,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                mime_type=mime_type,
            )
            result = (True, math_image_fingerprint(data) if math else None)
    except BusinessError:
        result = (False, None)  # 缺件或存储校验失败只禁止复用，不能影响原发布门禁。
    if ctx is not None:
        ctx.verified_files[cache_key] = result
    return result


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


@dataclass(frozen=True)
class VerifiedQuestionImage:
    """已核验题干图：数学常规 PNG 含紧凑像素摘要与至多 8x8 分块哈希。"""

    option_label: str | None
    digest: str
    width: int = 0
    height: int = 0
    blocks: tuple[str, ...] = ()


def _verified_figure(
    option_label: str | None,
    *,
    raw_sha256: str,
    math: bool,
    fingerprint: MathImageFingerprint | None,
) -> VerifiedQuestionImage:
    if math and fingerprint is not None:
        return VerifiedQuestionImage(
            option_label=option_label,
            digest=fingerprint.digest,
            width=fingerprint.width,
            height=fingerprint.height,
            blocks=fingerprint.blocks,
        )
    # 非数学、非安全格式、多帧、EXIF 或无法归一时保留校验过的原字节哈希。
    return VerifiedQuestionImage(option_label=option_label, digest=raw_sha256)


def inspect_question_images(
    db: Session,
    q: Question,
    *,
    ctx: _ImportIdentityContext | None = None,
    prefetched_refs: list | None = None,
    prefetched_artifacts: dict[UUID, object] | None = None,
) -> tuple[VerifiedQuestionImage, ...] | None:
    """核验正式题或待发布题的配图引用一致性与真实字节，返回有序题干图详情。"""
    figures = q.figures if q.figures is not None else []
    if not isinstance(figures, list) or any(not isinstance(item, dict) for item in figures):
        return None
    math = is_math_subject(q.subject)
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
        result: list[VerifiedQuestionImage] = []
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
            verified, fingerprint = _verified_image_digest(
                ctx,
                storage_key=ref.storage_key,
                expected_sha256=ref.sha256,
                expected_size=ref.size_bytes,
                mime_type=ref.mime_type,
                math=math,
            )
            if not verified:
                return None
            result.append(
                _verified_figure(
                    ref.option_label,
                    raw_sha256=ref.sha256,
                    math=math,
                    fingerprint=fingerprint,
                )
            )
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
            or not isinstance(row.mime_type, str)
            or not row.mime_type.startswith("image/")
            or not row.sha256
            or row.sha256 != row.checksum
            or type(row.size_bytes) is not int
            or not 0 < row.size_bytes <= MAX_ASSET_BYTES
        ):
            return None
        verified, fingerprint = _verified_image_digest(
            ctx,
            storage_key=row.storage_key,
            expected_sha256=row.sha256,
            expected_size=row.size_bytes,
            mime_type=row.mime_type,
            math=math,
        )
        if not verified:
            return None
        option_label = item.get("option_label")
        result.append(
            _verified_figure(
                option_label,
                raw_sha256=row.sha256,
                math=math,
                fingerprint=fingerprint,
            )
        )
    return tuple(result)


def verify_question_images(
    db: Session,
    q: Question,
    *,
    ctx: _ImportIdentityContext | None = None,
    prefetched_refs: list | None = None,
    prefetched_artifacts: dict[UUID, object] | None = None,
) -> tuple[tuple[str | None, str], ...] | None:
    """核验配图引用一致性与真实字节，返回有序题干图签名。"""
    details = inspect_question_images(
        db,
        q,
        ctx=ctx,
        prefetched_refs=prefetched_refs,
        prefetched_artifacts=prefetched_artifacts,
    )
    if details is None:
        return None
    return tuple((item.option_label, item.digest) for item in details)


def lock_import_identity(db: Session, candidates: Iterable[QuestionCandidate | Question]) -> None:
    """按固定升序一次锁定整卷涉及的题干分桶，并批量预取唯一分桶的活跃候选以消除逐题 N+1 查询。"""
    cand_list = [c for c in candidates if getattr(c, "stem_text", None)]
    if not cand_list:
        return
    ctx = _get_ctx(db)
    buckets = [_bucket(c.stem_text) for c in cand_list]
    keys = {_lock_key_for_bucket(b) for b in buckets}
    # 整卷候选从试卷一次取学科，避免英文卷争用纯公式的空桶。单题发布直接读正式题学科。
    job_ids = {c.import_job_id for c in cand_list if isinstance(c, QuestionCandidate)}
    subjects = dict(db.execute(
        select(ImportJob.id, Paper.subject)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(ImportJob.id.in_(job_ids))
    ).all()) if job_ids else {}
    keys.update(
        _lock_key_for_bucket("semantic:" + semantic_bucket(c.stem_text))
        for c in cand_list
        if (subjects.get(c.import_job_id) if isinstance(c, QuestionCandidate) else c.subject)
        in (None, "math", "数学")
    )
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


def _strict_math_stem(stem: str) -> tuple | None:
    formal = formal_stem_key(stem)
    return preview_display_key(formal) if formal is not None else None


def semantic_stem_keys(stem: str) -> frozenset:
    """轻量预筛。两种完整候选键相交必然有对应的题干键相交。"""
    strict = _strict_math_stem(stem)
    if strict is None:
        return frozenset()
    return frozenset({("candidate", candidate_display_key(strict)), ("skeleton", _skeleton_text(stem))})


def _normalize_identity(key: tuple, normalize) -> tuple:
    subject, qtype, stem, options, images = key
    return subject, qtype, normalize(stem), tuple((label, normalize(body)) for label, body in options), images


def _row_dict(q: Question) -> dict:
    return dict(
        subject=q.subject,
        question_type=q.question_type,
        stem_text=q.stem_text,
        options_json=q.options_json,
    )


def _strict_identity(q: Question, images: tuple) -> tuple | None:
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
    key = formal_identity(_row_dict(q), images)
    if key is None or q.subject not in ("math", "数学"):
        return key
    return _normalize_identity(key, preview_display_key)


def _key(
    db: Session,
    q: Question,
    *,
    ctx: _ImportIdentityContext | None = None,
    prefetched_refs: list | None = None,
    images_override: tuple[tuple[str | None, str], ...] | None = None,
) -> tuple | None:
    images = (
        images_override
        if images_override is not None
        else verify_question_images(db, q, ctx=ctx, prefetched_refs=prefetched_refs)
    )
    return _strict_identity(q, images) if images is not None else None


def semantic_keys(q: Question, images: tuple) -> frozenset:
    """完整题面候选。保留有序选项与已验图签名，交集仅授权送审，不授权归并。"""
    if q.subject not in ("math", "数学"):
        return frozenset()
    strict = _strict_identity(q, images)
    if strict is None:
        return frozenset()
    keys = {("candidate", _normalize_identity(strict, candidate_display_key))}
    skeleton = semantic_skeleton_key(_row_dict(q), images)
    if skeleton is not None:
        keys.add(("skeleton", skeleton))
    return frozenset(keys)


def _snapshot(obj: Mapping | Question, images: tuple) -> dict:
    get = obj.get if isinstance(obj, Mapping) else lambda name: getattr(obj, name, None)
    qtype = get("question_type")
    return {
        "subject": get("subject"),
        "question_type": getattr(qtype, "value", str(qtype)),
        "stem_text": get("stem_text") or "",
        "options_json": get("options_json"),
        "stem_images": images,
    }


def _snapshot_hash(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def reviewed_figure_pair_digest(strict_key: tuple, left_images: tuple, right_images: tuple) -> str:
    """绑定完整严格题面和两套有序图签名；短序列在前，只对不同张数的核图记录签发。"""
    if (
        len(strict_key) != 5
        or not is_math_subject(strict_key[0])
        or len(left_images) == len(right_images)
        or any(figure_policy(side) not in ("none", "stem") for side in (left_images, right_images))
    ):
        raise ValueError("核图凭证仅适用于数学题干图张数不同的题对")
    return _snapshot_hash({
        "identity_version": IDENTITY_VERSION,
        "figure_version": FIGURE_IDENTITY_VERSION,
        "identity": strict_key[:-1],
        "ordered_images": sorted((left_images, right_images), key=len),
    })


def deterministic_keys_match(
    db: Session, ctx: _ImportIdentityContext, left: tuple | None, right: tuple | None, *, root_id: UUID,
    member_ids: set[UUID] | None = None,
) -> bool:
    """严格相等或有直接核图凭证；绝不由第三种图片组合推导等价。"""
    if left is None or right is None or left[:-1] != right[:-1]:
        return False
    if not is_math_subject(left[0]):
        return left == right
    a, b = left[-1], right[-1]
    if figure_policy(a) == "option" or figure_policy(b) == "option":
        return False
    if a == b:
        return True
    if len(a) == len(b):
        return False
    digest = reviewed_figure_pair_digest(left, a, b)
    cache_key = (digest, root_id)
    if cache_key not in ctx.proof_matches:
        short, long = aliased(Question), aliased(Question)
        proof = ReviewedFigurePairProof
        bound = (
            select(proof.short_question_id, proof.long_question_id)
            .join(short, short.id == proof.short_question_id)
            .join(long, long.id == proof.long_question_id)
            .where(
                proof.digest == digest,
                func.coalesce(short.merged_into_id, short.id) == root_id,
                func.coalesce(long.merged_into_id, long.id) == root_id,
            )
        )
        row = db.execute(bound.execution_options(include_merged_questions=True)).one_or_none()
        ctx.proof_matches[cache_key] = (row[0], row[1]) if row else None
    pair = ctx.proof_matches[cache_key]
    # 初筛与加锁之间可能发生撤销。复用查询结果时仍以本次取得的整组成员为准。
    return pair is not None and (member_ids is None or member_ids.issuperset(pair))


def unreviewed_figure_twin(
    candidate: tuple | None, other: tuple | None, *, matched: bool
) -> bool:
    """无图数学题与严格同文的带图主记录冲突时，不允许走语义归并。"""
    return (
        candidate is not None and other is not None and is_math_subject(candidate[0])
        and not candidate[-1] and bool(other[-1]) and candidate[:-1] == other[:-1]
        and not matched
    )


def candidate_snapshot_hash(q: Question, images: tuple) -> str:
    """绑定未经归一化的原题面，编辑答案、解析或派生资源不改变候选身份。"""
    return _snapshot_hash(_snapshot(q, images))


def compute_target_snapshot_hash(
    *,
    target: Mapping | Question,
    target_images: tuple[tuple[str | None, str], ...],
    aliases_with_images: list[tuple[Mapping | Question, tuple[tuple[str | None, str], ...]]],
) -> str:
    """对目标主记录及全部历史别名的题面、题图和版本计算锁内防漂移摘要。"""
    def _extract(obj: Mapping | Question, imgs: tuple) -> dict:
        get = obj.get if isinstance(obj, Mapping) else lambda name: getattr(obj, name, None)
        return {"id": str(get("id")), "version": int(get("version")), **_snapshot(obj, imgs)}

    return _snapshot_hash({
        "target": _extract(target, target_images),
        "aliases": sorted(
            (_extract(alias, a_imgs) for alias, a_imgs in aliases_with_images),
            key=lambda x: x["id"],
        ),
    })


def _locked_history(
    db: Session,
    ctx: _ImportIdentityContext,
    question: Question,
    target: Question,
    aliases: Sequence[Question],
    fig_map: Mapping[UUID, list],
    images: tuple,
    *,
    semantic: bool = False,
) -> tuple[list[Question], _VerifiedGroup] | None:
    """快照始终使用各自的真实图签名，语义回执额外要求全组无图。"""
    group = ctx.verified_groups.get((question.created_by_job_id, target.id))
    added = group.new_aliases if group is not None else {}
    if not added.keys() <= {alias.id for alias in aliases}:
        return None
    target_images = verify_question_images(db, target, ctx=ctx, prefetched_refs=fig_map[target.id])
    if target_images is None or (semantic and target_images):
        return None
    has_images = bool(target_images or images)
    history = []
    history_images = []
    for alias in aliases:
        actual = verify_question_images(db, alias, ctx=ctx, prefetched_refs=fig_map[alias.id])
        if actual is None or (semantic and actual):
            return None
        has_images = has_images or bool(actual)
        if alias.id not in added:
            history.append(alias)
            history_images.append((alias, actual))
        elif (
            alias.created_by_job_id != question.created_by_job_id
            or alias.quality_status != QuestionQuality.active
            or _strict_identity(alias, actual) is None
            or (alias.version, candidate_snapshot_hash(alias, actual)) != added[alias.id]
        ):
            return None
    baseline = compute_target_snapshot_hash(
        target=target, target_images=target_images, aliases_with_images=history_images
    )
    if group is not None and group.baseline != baseline:
        return None
    # 纯文字沿用已核验的同卷语义别名。含图组则连新增别名也须逐对验图，避免传递授权。
    return (list(aliases) if has_images else history), group or _VerifiedGroup(baseline)


def _remember_match(
    ctx: _ImportIdentityContext, group: _VerifiedGroup, question: Question, target: Question, images: tuple
) -> None:
    if question.created_by_job_id is not None and question.id is None:
        ctx.pending_aliases[question] = (group, candidate_snapshot_hash(question, images))
        ctx.verified_groups[question.created_by_job_id, target.id] = group


def deterministic_group_compatible(
    db: Session,
    *,
    question: Question,
    cand_key: tuple,
    target: Question,
    aliases: Sequence[Question],
    ctx: _ImportIdentityContext,
    fig_map: Mapping[UUID, list],
    cand_images: tuple[tuple[str | None, str], ...] | None = None,
) -> bool:
    """预筛与发布共用同一严格键。数学须逐项核验主记录和全部别名的题面与题图。"""
    if not eligible_target_for(question, target):
        return False
    if is_math_subject(question.subject):
        if cand_images is None:
            cand_images = verify_question_images(db, question, ctx=ctx)
        if cand_images is None or figure_policy(cand_images) == "option" or cand_key[-1] != cand_images:
            return False
        # 所有不同图序列须两两直接核过。相同图序列只去掉重复比较，逐题文件与题面仍分别校验。
        variants = {cand_key}
        member_ids = {target.id, *(alias.id for alias in aliases)}
        for member in (target, *aliases):
            key = _key(db, member, ctx=ctx, prefetched_refs=fig_map.get(member.id, []))
            if key is None:
                return False
            if key not in variants:
                if not all(
                    deterministic_keys_match(db, ctx, known, key, root_id=target.id, member_ids=member_ids)
                    for known in variants
                ):
                    return False
                variants.add(key)
        return True
    if _key(db, target, ctx=ctx, prefetched_refs=fig_map.get(target.id, [])) != cand_key:
        return False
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
    images = cand_images if cand_images is not None else verify_question_images(db, question, ctx=ctx)
    if images is None:
        return None
    if images:
        # 数学含题干图或选项图只允许确定性像素规则，禁止消费语义回执。
        return None
    cand_hash = candidate_snapshot_hash(question, images)
    # 只取本题当前生效的回执，避免反复读取整卷输出或消费会话内缓存的旧结果。
    output = ImportJob.stage_outputs["deduplicating"]
    receipt = db.scalar(
        select(output["semantic_matches"][cand_hash]).where(
            ImportJob.id == question.created_by_job_id,
            ImportJob.stage_states["deduplicating"]["status"].astext == "succeeded",
            output["identity_version"].astext == IDENTITY_VERSION,
        )
    )
    if (
        not isinstance(receipt, dict)
        or receipt.get("stem_relation") != "identical"
        or receipt.get("final_decision") != "auto_merge"
        or not isinstance(receipt.get("alias_versions"), dict)
        or type(receipt.get("target_version")) is not int
    ):
        return None
    try:
        target_id = UUID(str(receipt["target_question_id"]))
    except (KeyError, ValueError):
        return None
    expected_aliases = receipt["alias_versions"]
    if target_id == question.id or any(type(v) is not int for v in expected_aliases.values()):
        return None

    cand_keys = semantic_keys(question, images)
    if not cand_keys:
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
        or int(target.version) != receipt["target_version"]
        or semantic_bucket(target.stem_text) != semantic_bucket(question.stem_text)
        or not eligible_target_for(question, target)
    ):
        return None

    # 宽桶可能覆盖大量数字不同的题，先筛题干再读取选项及题图。两路召回取并集后须唯一。
    stem_keys = semantic_stem_keys(question.stem_text)
    rows = db.execute(
        select(Question.id, Question.stem_text)
        .where(
            Question.merged_into_id.is_(None),
            Question.quality_status == QuestionQuality.active,
            Question.subject == question.subject,
            Question.question_type == question.question_type,
            Question.id != target.id,
            _SEMANTIC_BUCKET.bindparams(bucket=semantic_bucket(question.stem_text)),
        )
    )
    other_ids = [
        row.id for row in rows
        if row.id != question.id and not stem_keys.isdisjoint(semantic_stem_keys(row.stem_text))
    ]
    if other_ids:
        other_fig_map = batch_load_figure_rows(db, other_ids)
        for other in db.scalars(
            select(Question).where(Question.id.in_(other_ids)).execution_options(populate_existing=True)
        ):
            other_images = verify_question_images(db, other, ctx=ctx, prefetched_refs=other_fig_map[other.id])
            if other_images == images and not cand_keys.isdisjoint(semantic_keys(other, other_images)):
                return None
            if other_images:
                left, right = _strict_identity(question, images), _strict_identity(other, other_images)
                matched = deterministic_keys_match(db, ctx, left, right, root_id=other.id)
                if matched or unreviewed_figure_twin(left, right, matched=matched):
                    # 已复核的竞争目标和未复核的同文带图题均阻断旧回执。
                    return None

    # PostgreSQL FOR SHARE 锁住全部归档别名，阻断并发编辑非键字段。
    aliases = db.scalars(
        select(Question)
        .where(Question.merged_into_id == target.id)
        .order_by(Question.id)
        .with_for_update(read=True)
        .execution_options(include_merged_questions=True, populate_existing=True)
    ).all()
    fig_map = batch_load_figure_rows(db, [target.id, *(a.id for a in aliases)])
    target_images = verify_question_images(db, target, ctx=ctx, prefetched_refs=fig_map[target.id])
    if target_images is None or target_images or target_images != images:
        return None
    target_keys = semantic_keys(target, images)
    if cand_keys.isdisjoint(target_keys):
        return None

    checked = _locked_history(db, ctx, question, target, aliases, fig_map, images, semantic=True)
    if checked is None:
        return None
    history, group = checked
    if (
        group.baseline != receipt.get("target_snapshot_hash")
        or {str(alias.id): int(alias.version) for alias in history} != expected_aliases
    ):
        return None
    # 每条别名须与主记录直接匹配，不允许依靠另一条候选或别名传递关联。
    if any(target_keys.isdisjoint(semantic_keys(alias, images)) for alias in aliases):
        return None

    _remember_match(ctx, group, question, target, images)
    return target, "semantic"


def find_exact_target(db: Session, question: Question) -> tuple[Question, str] | None:
    """在 READ COMMITTED 下先取事务锁，再用新快照查主记录；确定性优先，其次复核去重阶段语义凭证。"""
    if question.quality_status != QuestionQuality.active or not question.stem_text:
        return None
    ctx = _get_ctx(db)
    lock_import_identity(db, [question])

    math = question.subject in ("math", "数学")
    stem_key = _strict_math_stem if math else display_key
    stem = stem_key(question.stem_text)
    if stem is None:
        return None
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
    if math and figure_policy(cand_images) == "option":
        # 含选项图的数学候选直接跳过全部自动归并，确定性路径也不参与。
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
                    or not deterministic_keys_match(
                        db, ctx, key,
                        _key(db, candidate, ctx=ctx, prefetched_refs=ctx.prefetched_fig_rows.get(candidate.id, [])),
                        root_id=candidate.id,
                    )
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
                    group = None
                    if math:
                        checked = _locked_history(db, ctx, question, target, aliases, fig_map, cand_images)
                        if checked is None:
                            return None
                        aliases, group = checked
                    if deterministic_group_compatible(
                        db,
                        question=question,
                        cand_key=key,
                        target=target,
                        aliases=aliases,
                        ctx=ctx,
                        fig_map=fig_map,
                        cand_images=cand_images,
                    ):
                        if group is not None:
                            _remember_match(ctx, group, question, target, cand_images)
                        return (
                            target,
                            "fingerprint"
                            if target.content_fingerprint == question.content_fingerprint
                            else "normalized",
                        )
                    if math and any(ref.role == "stem" for refs in fig_map.values() for ref in refs):
                        # 无图候选的有图目标或别名未通过整组校验，不消费另一个主记录的语义回执。
                        return None

    if math and cand_images:
        # 含题干图的数学候选只走确定性像素规则，不消费语义凭证，也不回退模型。
        return None
    # 确定性未命中时，仅在存在去重阶段语义凭证且锁内全量复核通过时关联。
    return _try_semantic_receipt_target(db, question, ctx=ctx, cand_images=cand_images)
