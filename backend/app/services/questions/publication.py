"""跨版本发布：锁外准备、锁内复核，并只写入当前向量空间。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import time
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies import Identity
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.embedding_validation import is_valid_embedding_vector
from app.models import (
    ImportJob,
    CandidateStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelPurposeControl,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    ReviewPolicy,
)
from app.services.questions.duplicate_matcher import DuplicateDecision, DuplicateMatch, decide_duplicate
from app.services.questions.embedding_text import build_embedding_text, embedding_content_hash
from app.services.questions.embeddings import find_similar_questions
from app.services.questions.publishing import Publication, publish_candidate
from app.services.questions.quality_router import ReviewPolicySnapshot, route_quality
from app.services.settings.binding_references import (
    ReferenceHandle,
    acquire_reference,
    check_reference,
    release_reference,
)
from app.services.settings.purpose_controls import PurposeSelection, check_admission, resolve_purpose
from app.utils.errors import BusinessError, ErrorCode

PUBLICATION_DEADLINE_SECONDS = 10.0


@dataclass(frozen=True)
class CandidatePublicationView:
    """P0 读取的不可变候选快照，锁外准备只使用此值对象。"""

    id: uuid.UUID
    import_job_id: uuid.UUID
    paper_id: uuid.UUID
    job_type: str
    version: int
    content_hash: str
    hard_gate_failed: bool
    status: str
    question_type: Any
    stem_text: str
    options_json: Any
    answer_text: str | None
    analysis_text: str | None
    solution_text: str | None
    key_point_text: str | None
    formulas: Any
    figures: Any
    source_order: int
    question_no: str | None
    page_range: Any
    markdown_span: Any
    block_ids: Any
    confidence: Decimal | None


@dataclass(frozen=True)
class PublicationInputs:
    """发布候选所需的输入集合：候选视图、策略、语料修订与既有向量。"""
    candidate: CandidatePublicationView
    selection: PurposeSelection
    policy: ReviewPolicySnapshot | None
    corpus_revision: int
    embedding_version: str | None
    existing_vector: tuple[float, ...] | None
    existing_vector_hash: str | None
    reference: ReferenceHandle | None = None


@dataclass(frozen=True)
class PublicationSnapshot:
    """发布快照：候选身份、绑定、策略版本、向量与证据。"""
    candidate_id: uuid.UUID
    import_job_id: uuid.UUID
    candidate_version: int
    content_hash: str
    purpose_mode: str
    binding_id: uuid.UUID | None
    provider_revision_id: uuid.UUID | None
    generation: int
    policy_version: int | None
    corpus_revision: int
    embedding_version: str | None
    vector: tuple[float, ...] | None
    evidence: dict[str, object]
    embedding_pending: bool = False
    human_approved: bool = False
    link_relation: bool = True
    reference: ReferenceHandle | None = None


def lock_question_embedding_purpose(db: Session) -> ModelPurposeControl:
    """加锁读取题目向量用途控制记录，缺失时抛配置不可用。"""
    control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == QUESTION_EMBEDDING_PURPOSE)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if control is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose control is missing",
        )
    return control


def bump_question_corpus_revision(db: Session) -> int:
    """Increment the revision while holding the shared embedding purpose lock."""

    control = lock_question_embedding_purpose(db)
    control.corpus_revision = int(control.corpus_revision) + 1
    db.flush()
    return int(control.corpus_revision)


def _stale(message: str) -> BusinessError:
    return BusinessError(ErrorCode.PUBLICATION_SNAPSHOT_STALE, message)


def _candidate_content(candidate: CandidatePublicationView | QuestionCandidate) -> dict[str, object]:
    question_type = candidate.question_type
    return {
        "question_type": getattr(question_type, "value", question_type),
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
        "formulas": candidate.formulas,
    }


def _legacy_embedding_version(job: ImportJob) -> str | None:
    snapshot = (job.stage_inputs or {}).get("embedding_binding_snapshot")
    version = snapshot.get("embedding_version") if isinstance(snapshot, dict) else None
    return version if isinstance(version, str) and version else None


def read_publication_inputs(
    db: Session,
    candidate_id: uuid.UUID,
    *,
    allow_missing_policy: bool = False,
    acquire_lease: bool = False,
) -> PublicationInputs:
    """读取发布输入后立刻放开候选题、任务和绑定上的锁。"""

    candidate = db.get(QuestionCandidate, candidate_id)
    if candidate is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
    job = db.get(ImportJob, candidate.import_job_id)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")

    selection = resolve_purpose(db, QUESTION_EMBEDDING_PURPOSE)
    control = db.get(ModelPurposeControl, QUESTION_EMBEDDING_PURPOSE)
    if control is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose control is missing",
        )
    policy_row = db.scalar(select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True)))
    if policy_row is None and not allow_missing_policy:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Current review policy is unavailable",
        )

    embedding_version = _legacy_embedding_version(job)
    if selection.mode == "managed":
        if selection.binding_id is None:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Managed purpose has no active binding",
            )
        binding = db.get(ModelBinding, selection.binding_id)
        if binding is None:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Managed purpose pointer is invalid",
            )
        embedding_version = binding.embedding_version
    elif embedding_version is None:
        # 旧审核沿用候选题已有的向量版本，兼容路径才能在同一事务里把向量带过去。
        embedding_version = db.scalar(
            select(QuestionEmbedding.embedding_version)
            .where(QuestionEmbedding.candidate_id == candidate.id)
            .order_by(QuestionEmbedding.created_at.desc(), QuestionEmbedding.id.desc())
            .limit(1)
        )

    existing_vector = None
    existing_hash = None
    if embedding_version is not None:
        stored = db.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id == candidate.id,
                QuestionEmbedding.embedding_version == embedding_version,
            )
        )
        if stored is not None:
            existing_vector = tuple(float(value) for value in stored.embedding)
            existing_hash = stored.content_hash

    view = CandidatePublicationView(
        id=candidate.id,
        import_job_id=candidate.import_job_id,
        paper_id=job.paper_id,
        job_type=job.job_type.value,
        version=candidate.version,
        content_hash=candidate.content_fingerprint,
        hard_gate_failed=bool(candidate.hard_gate_failed),
        status=candidate.status.value,
        question_type=candidate.question_type,
        stem_text=candidate.stem_text,
        options_json=candidate.options_json,
        answer_text=candidate.answer_text,
        analysis_text=candidate.analysis_text,
        solution_text=candidate.solution_text,
        key_point_text=candidate.key_point_text,
        formulas=candidate.formulas,
        figures=candidate.figures,
        source_order=candidate.source_order,
        question_no=candidate.question_no,
        page_range=candidate.page_range,
        markdown_span=candidate.markdown_span,
        block_ids=candidate.block_ids,
        confidence=candidate.confidence,
    )
    reference = None
    if acquire_lease and selection.binding_id is not None:
        reference = acquire_reference(
            db,
            binding_id=selection.binding_id,
            provider_revision_id=selection.provider_revision_id,
            owner_type="search",
            owner_id=uuid.uuid4(),
            execution_token=uuid.uuid4(),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=60),
        )
    return PublicationInputs(
        candidate=view,
        selection=selection,
        policy=(ReviewPolicySnapshot.from_policy(policy_row) if policy_row else None),
        corpus_revision=int(control.corpus_revision),
        embedding_version=embedding_version,
        existing_vector=existing_vector,
        existing_vector_hash=existing_hash,
        reference=reference,
    )


def _validated_generated_vector(raw_vector: Sequence[float]) -> tuple[float, ...]:
    try:
        vector = [float(value) for value in raw_vector]
    except (TypeError, ValueError) as exc:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Current embedding response is invalid",
            details={"retryable": True},
        ) from exc
    if not is_valid_embedding_vector(vector, dimension=1024):
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Current embedding response is invalid",
            details={"retryable": True},
        )
    return tuple(vector)


def prepare_publication(
    candidate_snapshot: CandidatePublicationView,
    selection: PurposeSelection,
    policy_snapshot: ReviewPolicySnapshot | None,
    corpus_revision: int,
    vectorizer: Callable[[str], Sequence[float]] | None,
    *,
    embedding_version: str | None = None,
    existing_vector: tuple[float, ...] | None = None,
    existing_vector_hash: str | None = None,
    embedding_pending: bool = False,
    human_approved: bool = False,
    link_relation: bool = True,
    reference: ReferenceHandle | None = None,
) -> PublicationSnapshot:
    """在任何写锁之外准备一份不可变的发布快照。"""

    content = _candidate_content(candidate_snapshot)
    expected_embedding_hash = embedding_content_hash(content)
    vector = None
    pending = embedding_pending
    evidence: dict[str, object] = {}

    has_current_vector = existing_vector is not None and (
        existing_vector_hash == expected_embedding_hash
        # 历史旧数据用的是正式题内容指纹，不是向量文本哈希。
        # 只有尚未托管用途时才认这种写法；托管发布不接受这种含糊匹配。
        or (
            selection.mode == "legacy"
            and existing_vector_hash == candidate_snapshot.content_hash
        )
    )
    if candidate_snapshot.hard_gate_failed and not human_approved:
        evidence["reason"] = "hard_gate_failed"
        # 硬门槛只复用已经核对过的当前向量做只读相似建议，不会为此发起付费生成。
        if has_current_vector:
            vector = existing_vector
    elif human_approved:
        if has_current_vector:
            vector = existing_vector
        else:
            pending = True
            evidence["embedding_pending"] = True
    elif not pending:
        if has_current_vector:
            vector = existing_vector
        elif vectorizer is not None:
            vector = _validated_generated_vector(vectorizer(build_embedding_text(content)))

    return PublicationSnapshot(
        candidate_id=candidate_snapshot.id,
        import_job_id=candidate_snapshot.import_job_id,
        candidate_version=candidate_snapshot.version,
        content_hash=candidate_snapshot.content_hash,
        purpose_mode=selection.mode,
        binding_id=selection.binding_id,
        provider_revision_id=selection.provider_revision_id,
        generation=selection.generation,
        policy_version=(policy_snapshot.version if policy_snapshot else None),
        corpus_revision=corpus_revision,
        embedding_version=embedding_version,
        vector=vector,
        evidence=evidence,
        embedding_pending=pending,
        human_approved=human_approved,
        link_relation=link_relation,
        reference=reference,
    )


def _lock_bindings(
    db: Session,
    *binding_ids: uuid.UUID | None,
) -> dict[uuid.UUID, ModelBinding]:
    locked: dict[uuid.UUID, ModelBinding] = {}
    for binding_id in sorted({value for value in binding_ids if value is not None}):
        binding = db.scalar(
            select(ModelBinding)
            .where(ModelBinding.id == binding_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if binding is not None:
            locked[binding_id] = binding
    return locked


def _validate_current_selection(
    db: Session,
    *,
    control: ModelPurposeControl,
    snapshot: PublicationSnapshot,
    locked_bindings: dict[uuid.UUID, ModelBinding],
) -> ModelBinding | None:
    if control.mode != snapshot.purpose_mode:
        raise _stale("Purpose mode changed")
    if snapshot.purpose_mode == "legacy":
        if snapshot.binding_id is not None or control.active_binding_id is not None:
            raise _stale("Legacy purpose pointer changed")
        return None

    if snapshot.purpose_mode != "managed":
        raise _stale("Unsupported purpose mode")
    if control.active_binding_id != snapshot.binding_id:
        raise _stale("Active embedding binding changed")
    active = locked_bindings.get(control.active_binding_id)
    if (
        active is None
        or active.status is not ModelBindingStatus.active
        or not active.is_enabled
        or active.provider_revision_id != snapshot.provider_revision_id
        or active.embedding_version != snapshot.embedding_version
        or active.vector_storage_state != "available"
    ):
        raise _stale("Active embedding binding changed")
    check_admission(
        db,
        PurposeSelection(
            purpose=QUESTION_EMBEDDING_PURPOSE,
            mode="managed",
            generation=control.generation,
            binding_id=active.id,
            provider_revision_id=active.provider_revision_id,
        ),
    )
    return active


def _publication_evidence(
    snapshot: PublicationSnapshot,
    evidence: dict[str, object] | None = None,
) -> dict[str, object]:
    result = dict(evidence or {})
    result.update(snapshot.evidence)
    result["publication_snapshot"] = {
        "binding_id": None if snapshot.binding_id is None else str(snapshot.binding_id),
        "provider_revision_id": (
            None
            if snapshot.provider_revision_id is None
            else str(snapshot.provider_revision_id)
        ),
        "generation": snapshot.generation,
        "policy_version": snapshot.policy_version,
        "content_hash": snapshot.content_hash,
        "candidate_version": snapshot.candidate_version,
        "corpus_revision": snapshot.corpus_revision,
        "embedding_pending": snapshot.embedding_pending,
        "human_approved": snapshot.human_approved,
    }
    return result


def _publish_formal_question(
    db: Session,
    *,
    candidate: QuestionCandidate,
    job: ImportJob,
    kind: str,
    snapshot: PublicationSnapshot,
    duplicate_evidence: dict[str, object],
    duplicate_question_id: uuid.UUID | None = None,
    copy_embedding: bool = False,
) -> Publication:
    return publish_candidate(
        db,
        candidate=candidate,
        paper_id=job.paper_id,
        job_id=job.id,
        kind=kind,
        embedding_version=snapshot.embedding_version,
        duplicate_question_id=duplicate_question_id,
        duplicate_evidence=duplicate_evidence,
        review_policy_version=snapshot.policy_version,
        link_relation=snapshot.link_relation,
        copy_embedding=copy_embedding,
        vector=None if copy_embedding else snapshot.vector,
    )


def frozen_duplicate_detection_enabled(
    job: ImportJob,
    policy: ReviewPolicy | None,
) -> bool:
    """优先采用导入任务冻结的审核策略快照，缺省时回退当前生效策略。

    任务开始后审核策略可能已被更新；发布必须遵守任务快照，避免同一批候选在
    判重开关上出现“执行时关闭、发布时又打开”的配置漂移。
    """
    snapshot = (job.stage_inputs or {}).get("review_policy_snapshot")
    if isinstance(snapshot, Mapping):
        value = snapshot.get("duplicate_detection_enabled")
        if isinstance(value, bool):
            return value
    if policy is not None:
        return policy.duplicate_detection_enabled
    return True


def commit_publication(
    db: Session,
    snapshot: PublicationSnapshot,
    actor: Identity | None,
    *,
    clock: Callable[[], float] = time.monotonic,
    deadline_at: float | None = None,
) -> Publication:
    """Run P2-P4 under the canonical lock order and leave commit to the caller."""

    del actor
    if deadline_at is None:
        deadline_at = clock() + PUBLICATION_DEADLINE_SECONDS
    if clock() >= deadline_at:
        raise _stale("Publication transaction exceeded its deadline")

    control = lock_question_embedding_purpose(db)
    if int(control.generation) != snapshot.generation:
        raise _stale("Purpose generation changed")
    if int(control.corpus_revision) != snapshot.corpus_revision:
        raise _stale("Question corpus revision changed")

    policy = None
    if snapshot.policy_version is not None:
        policy = db.scalar(
            select(ReviewPolicy)
            .where(ReviewPolicy.is_current.is_(True))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if policy is None or int(policy.version) != snapshot.policy_version:
            raise _stale("Review policy version changed")
    elif not snapshot.human_approved:
        raise _stale("Review policy is unavailable")

    job = db.scalar(
        select(ImportJob)
        .where(ImportJob.id == snapshot.import_job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    duplicate_detection_enabled = frozen_duplicate_detection_enabled(job, policy)

    locked_bindings = _lock_bindings(
        db,
        snapshot.binding_id,
        control.active_binding_id,
    )
    active = _validate_current_selection(
        db,
        control=control,
        snapshot=snapshot,
        locked_bindings=locked_bindings,
    )
    if snapshot.reference is not None:
        check_reference(db, snapshot.reference.id, snapshot.reference.execution_token)
    candidate = db.scalar(
        select(QuestionCandidate)
        .where(QuestionCandidate.id == snapshot.candidate_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if candidate is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
    if candidate.import_job_id != job.id:
        raise _stale("Candidate job assignment changed")
    replay = _committed_publication(db, candidate, snapshot)
    if replay is not None:
        return replay
    if (
        candidate.version != snapshot.candidate_version
        or candidate.content_fingerprint != snapshot.content_hash
    ):
        raise _stale("Candidate version or content hash changed")
    if clock() >= deadline_at:
        raise _stale("Publication transaction exceeded its deadline")

    existing_relation = db.scalar(
        select(PaperQuestion)
        .where(PaperQuestion.candidate_id == candidate.id)
        .with_for_update()
    )
    if existing_relation is not None:
        return Publication(existing_relation.question_id, existing_relation)

    evidence = _publication_evidence(snapshot)
    if candidate.hard_gate_failed and not snapshot.human_approved:
        if (active is not None and snapshot.vector is not None
            and duplicate_detection_enabled
            and "llm_split_requires_review" in (candidate.split_evidence or {}).get("hard_gate_reasons", [])):
            matches = _matches(db, snapshot.vector, active.embedding_version)
            if matches:
                best = max(matches, key=lambda match: match.score)
                evidence["suggested_duplicate"] = {"question_id": str(best.question_id), "similarity": best.score}
        return publish_candidate(
            db,
            candidate=candidate,
            paper_id=job.paper_id,
            job_id=job.id,
            kind="review_required",
            embedding_version=snapshot.embedding_version,
            duplicate_evidence=evidence,
            review_policy_version=snapshot.policy_version,
            link_relation=snapshot.link_relation,
            copy_embedding=False,
        )

    if snapshot.human_approved:
        publication = _publish_formal_question(
            db,
            candidate=candidate,
            job=job,
            kind="active",
            snapshot=snapshot,
            duplicate_evidence=evidence,
            # 保留托管之前的旧审核行为：那些向量可能早于当前校验约定。
            copy_embedding=snapshot.purpose_mode == "legacy" and snapshot.vector is not None,
        )
        if publication.question_id is not None:
            bump_question_corpus_revision(db)
        return publication

    if active is None or snapshot.vector is None:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Publication requires a current-namespace vector",
            details={"retryable": True},
        )
    assert policy is not None
    policy_snapshot = replace(
        ReviewPolicySnapshot.from_policy(policy),
        duplicate_detection_enabled=duplicate_detection_enabled,
    )
    if policy_snapshot.duplicate_detection_enabled:
        _require_complete_namespace(db, active.embedding_version)
        matches = _matches(db, snapshot.vector, active.embedding_version)
        duplicate = decide_duplicate(candidate, matches, policy=policy_snapshot)
    else:
        duplicate = DuplicateDecision(kind="new")
    if duplicate.kind == "must_review":
        return publish_candidate(
            db,
            candidate=candidate,
            paper_id=job.paper_id,
            job_id=job.id,
            kind="review_required",
            embedding_version=active.embedding_version,
            duplicate_evidence=_publication_evidence(
                snapshot,
                {"reason": duplicate.reason, **(duplicate.evidence or {})},
            ),
            review_policy_version=snapshot.policy_version,
            link_relation=snapshot.link_relation,
            copy_embedding=False,
        )
    if duplicate.kind == "duplicate":
        return publish_candidate(
            db,
            candidate=candidate,
            paper_id=job.paper_id,
            job_id=job.id,
            kind="duplicate",
            embedding_version=active.embedding_version,
            duplicate_question_id=duplicate.question_id,
            duplicate_evidence=_publication_evidence(snapshot, duplicate.evidence),
            review_policy_version=snapshot.policy_version,
            link_relation=snapshot.link_relation,
            copy_embedding=False,
        )

    decision = route_quality(candidate, policy_snapshot)
    publication = _publish_formal_question(
        db,
        candidate=candidate,
        job=job,
        kind=decision.kind,
        snapshot=snapshot,
        duplicate_evidence=_publication_evidence(
            snapshot,
            {"reason": decision.reason, **(duplicate.evidence or {})},
        ),
    )
    if decision.kind in {"active", "provisional"} and publication.question_id is not None:
        bump_question_corpus_revision(db)
    return publication


def _committed_publication(
    db: Session, candidate: QuestionCandidate, snapshot: PublicationSnapshot,
) -> Publication | None:
    """Recover a per-candidate commit even before reprocessing swaps source links."""
    evidence = candidate.duplicate_evidence or {}
    saved = evidence.get("publication_snapshot") or {}
    if (
        (saved.get("human_approved") is True) != snapshot.human_approved
        or saved.get("content_hash") != candidate.content_fingerprint
        or candidate.content_fingerprint != snapshot.content_hash
        or candidate.version != saved.get("candidate_version", -2) + 1
    ):
        return None
    if candidate.status is CandidateStatus.review_required:
        return Publication(None, None)
    if candidate.status is CandidateStatus.approved:
        raw_id = evidence.get("published_question_id")
    elif candidate.status is CandidateStatus.duplicate:
        raw_id = candidate.duplicate_of_question_id
    else:
        return None
    if raw_id is None:
        return None
    question_id = uuid.UUID(str(raw_id))
    if db.get(Question, question_id) is None:
        raise _stale("The committed publication target is unavailable")
    relation = db.scalar(select(PaperQuestion).where(
        PaperQuestion.candidate_id == candidate.id,
    ))
    return Publication(question_id, relation)


def _require_complete_namespace(db: Session, embedding_version: str) -> None:
    """Missing or outdated corpus vectors are not evidence of no duplicate."""
    rows = db.execute(
        select(Question, QuestionEmbedding)
        .outerjoin(QuestionEmbedding, (
            (QuestionEmbedding.question_id == Question.id)
            & (QuestionEmbedding.embedding_version == embedding_version)
        ))
    )
    for question, stored in rows:
        if (
            stored is None
            or stored.content_hash != embedding_content_hash(_candidate_content(question))
            or not is_valid_embedding_vector(list(stored.embedding), dimension=1024)
        ):
            raise BusinessError(
                ErrorCode.DRAFT_NOT_PUBLISHABLE,
                "Current embedding namespace requires vector refresh",
                details={"retryable": True},
            )


def _matches(
    db: Session,
    vector: tuple[float, ...],
    embedding_version: str,
) -> list[DuplicateMatch]:
    similar = find_similar_questions(
        db,
        list(vector),
        embedding_version=embedding_version,
    )
    ids = [item.question_id for item in similar]
    questions = (
        {
            question.id: question
            for question in db.scalars(
                select(Question).where(Question.id.in_(ids))
            ).all()
        }
        if ids
        else {}
    )
    return [
        DuplicateMatch(item.question_id, 1 - item.distance, questions[item.question_id])
        for item in similar
        if item.question_id in questions
    ]


def publish_candidate_with_retries(
    db: Session,
    candidate_id: uuid.UUID,
    *,
    vectorizer: Callable[[str], Sequence[float]] | None,
    actor: Identity | None = None,
    human_approved: bool = False,
    link_relation: bool = True,
    clock: Callable[[], float] = time.monotonic,
    max_attempts: int = 3,
) -> Publication:
    """Own fresh P0/P2 sessions; never commit the caller's unrelated work."""

    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    last_error: BusinessError | None = None
    for _attempt in range(min(max(max_attempts, 1), 3)):
        reference = None
        try:
            with factory() as reader:
                inputs = read_publication_inputs(
                    reader, candidate_id,
                    allow_missing_policy=human_approved,
                    acquire_lease=True,
                )
                reference = inputs.reference
                reader.commit()
            snapshot = prepare_publication(
                inputs.candidate,
                inputs.selection,
                inputs.policy,
                inputs.corpus_revision,
                vectorizer,
                embedding_version=inputs.embedding_version,
                existing_vector=inputs.existing_vector,
                existing_vector_hash=inputs.existing_vector_hash,
                human_approved=human_approved,
                link_relation=link_relation,
                reference=reference,
            )
            with factory() as writer:
                publication = commit_publication(writer, snapshot, actor, clock=clock)
                writer.commit()
            if not (db.new or db.dirty or db.deleted):
                db.expire_all()
            return publication
        except BusinessError as exc:
            last_error = exc
            if exc.code is not ErrorCode.PUBLICATION_SNAPSHOT_STALE:
                raise
        finally:
            if reference is not None:
                with factory() as cleanup:
                    release_reference(cleanup, reference.id, reference.execution_token, "publication_finished")
                    cleanup.commit()
    assert last_error is not None
    raise last_error
