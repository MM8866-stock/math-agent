"""智能组卷任务3：候选资格与真实候选收集（红阶段契约测试）。

验收依据：`.superpowers/sdd/2026-11-06-smart-paper-composer/task-3-brief.md`。

本文件分两层：
1. 纯资格契约：只调用 `explicit_high_school_math(question)`，不访问数据库，
   覆盖 subject/stage/grade 的规范化与反例，并锁定“不从题干、标题或高一猜高中”。
2. 真实数据库契约：用 conftest 的 `questionbank_test` 会话构造真实
   Question / 目录 / assessment / run / 图片引用，验证 all 模式、selected 知识
   OR 展开、当前 assessment、课程来源与快照摘要。数据库用例只在绿阶段执行。

红阶段：`app.services.paper_composer.eligibility` 与 `repository` 尚未实现，
模块级解析会抛 ImportError，pytest 在收集期即失败，不会建立数据库连接。
"""

from __future__ import annotations

import importlib
import json
import uuid
from decimal import Decimal

import pytest

from app.models import (
    File,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobStage,
    ImportJobType,
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    Paper,
    ProcessingArtifact,
    Question,
    QuestionFigureReference,
    QuestionMetadataAssessment,
    QuestionMetadataRun,
    QuestionQuality,
    QuestionType,
)
from app.schemas.paper_composer import ComposerConditions
from app.services.metadata.snapshot import current_snapshot_hash
from app.services.paper_composer.types import Candidate, CandidatePool
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import committed_module_baseline  # noqa: F401
from tests.conftest import USER_ID

_uses_candidates_baseline = pytest.mark.usefixtures("committed_module_baseline")

SCOPE = "hs_required"
PLUS_SCOPE = "hs_required_plus_selective"
TOOL_SCOPE = "tool_prerequisite"

_DEFAULT = object()


def _resolve_callable(name: str):
    """从任务约定的两个模块解析公开函数；模块缺失时保持收集期红。"""

    problems: list[str] = []
    for module_name in (
        "app.services.paper_composer.eligibility",
        "app.services.paper_composer.repository",
    ):
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:  # pragma: no cover - 红阶段即走这里
            problems.append(f"{module_name}: {exc}")
            continue
        target = getattr(module, name, None)
        if callable(target):
            return target
        problems.append(f"{module_name}: 未定义 {name}")
    raise ImportError(f"无法解析 {name}；" + "；".join(problems))


explicit_high_school_math = _resolve_callable("explicit_high_school_math")
eligible_candidates = _resolve_callable("eligible_candidates")


# ---------------------------------------------------------------------------
# 纯资格契约：不请求任何数据库 fixture
# ---------------------------------------------------------------------------


def _pure_question(
    *,
    subject: str | None = "math",
    stage: str | None = "high_school",
    grade: str | None = "grade_10",
    question_type: QuestionType = QuestionType.subjective,
    quality: QuestionQuality = QuestionQuality.active,
    stem_text: str = "设函数 f(x)=x^2，求 f(1)。",
) -> Question:
    """构造未落库的 Question，仅用于纯资格判断。"""

    return Question(
        question_type=question_type,
        stem_text=stem_text,
        content_fingerprint=uuid.uuid4().hex * 2,
        subject=subject,
        stage=stage,
        grade=grade,
        quality_status=quality,
    )


@pytest.mark.parametrize("stage", ["high_school", " HIGH_SCHOOL ", "High_School", "高中", " 高中 "])
def test_explicit_math_accepts_normalized_high_school_stage(stage: str) -> None:
    """brief：stage 仅 high_school/高中，strip + casefold 后判定。"""

    assert explicit_high_school_math(_pure_question(stage=stage)) is True


@pytest.mark.parametrize(
    "stage",
    [None, "", "   ", "unknown", "UNKNOWN", "高一", " 高一 ", "初中", "primary_school", "高四"],
)
def test_explicit_math_rejects_non_high_school_or_unknown_stage(stage: str | None) -> None:
    """brief：unknown/None/高一必须排除，不得借用旧宽松逻辑把高一当高中。"""

    assert explicit_high_school_math(_pure_question(stage=stage)) is False


@pytest.mark.parametrize("subject", ["math", " MATH ", "Math"])
def test_explicit_math_normalizes_math_subject(subject: str) -> None:
    """brief：subject 规范化后必须等于 math。"""

    assert explicit_high_school_math(_pure_question(subject=subject)) is True


@pytest.mark.parametrize("subject", [None, "", "   ", "physics", "数学", "mathematics"])
def test_explicit_math_rejects_non_math_or_blank_subject(subject: str | None) -> None:
    """brief：非 math 学科（含空值）不具备资格。"""

    assert explicit_high_school_math(_pure_question(subject=subject)) is False


@pytest.mark.parametrize(
    "grade",
    [None, "", "   ", "grade_10", "GRADE_11", " Grade_12 ", "高一", "高二", " 高三 "],
)
def test_explicit_math_accepts_controlled_high_school_grades(grade: str | None) -> None:
    """brief：grade 可空；非空仅 grade_10/11/12 或高一/高二/高三。"""

    assert explicit_high_school_math(_pure_question(grade=grade)) is True


@pytest.mark.parametrize("grade", ["grade_7", "grade_9", "grade_1", "七年级", "初中", "高四", "10"])
def test_explicit_math_rejects_other_grades(grade: str) -> None:
    """brief：grade_7 等其他年级必须排除，不能当作高中。"""

    assert explicit_high_school_math(_pure_question(grade=grade)) is False


def test_explicit_math_does_not_infer_high_school_from_text() -> None:
    """brief：不从题干、标题或“高一”猜高中；stage 缺失即排除。"""

    inferred_from_stem = _pure_question(
        stage=None,
        grade="高一",
        stem_text="这是一道高中一年级数学题：已知函数 f(x)=x+1，求 f(2)。",
    )
    inferred_from_grade = _pure_question(stage="unknown", grade="高一")
    explicit_high = _pure_question(stage="高中", grade="高一", stem_text="已知函数 f(x)=x+1。")

    assert explicit_high_school_math(inferred_from_stem) is False
    assert explicit_high_school_math(inferred_from_grade) is False
    assert explicit_high_school_math(explicit_high) is True


def test_explicit_math_requires_active_and_controlled_question_type() -> None:
    """brief：active 正式题且题型属于 choice/fill_blank/subjective/proof。"""

    for question_type in (
        QuestionType.choice,
        QuestionType.fill_blank,
        QuestionType.subjective,
        QuestionType.proof,
    ):
        assert explicit_high_school_math(_pure_question(question_type=question_type)) is True
    assert (
        explicit_high_school_math(_pure_question(quality=QuestionQuality.provisional)) is False
    )
    assert explicit_high_school_math(_pure_question(question_type=QuestionType.unknown)) is False


# ---------------------------------------------------------------------------
# 真实数据库夹具：只在绿阶段执行
# ---------------------------------------------------------------------------


def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


async def _seed_taxonomy(
    db_session,
    *,
    subject: str = "math",
    status: str = "published",
    course_scopes=(SCOPE, PLUS_SCOPE),
    content_hash: str | None | object = _DEFAULT,
    published_at: object = _DEFAULT,
):
    """插入一个真实目录版本；默认已发布、数学、同时支持两类课程范围。"""

    version = MetadataTaxonomyVersion(
        version_key=f"hs_math_{uuid.uuid4().hex[:12]}",
        subject=subject,
        title=f"高中数学目录-{uuid.uuid4().hex[:6]}",
        status=status,
        course_scopes=list(course_scopes),
        source_manifest={"title": "测试目录", "version": "v1"},
        content_hash=(uuid.uuid4().hex * 2 if content_hash is _DEFAULT else content_hash),
        published_at=(
            (_now() if status == "published" else None)
            if published_at is _DEFAULT
            else published_at
        ),
    )
    db_session.add(version)
    await db_session.flush()
    return version


async def _add_entry(
    db_session,
    version,
    stable_id: str,
    *,
    category: str = "knowledge",
    parent_stable_id: str | None = None,
    course_scope: str = SCOPE,
):
    """插入目录节点；stable_id 在同一版本内唯一。"""

    entry = MetadataTaxonomyEntry(
        taxonomy_version_id=version.id,
        stable_id=stable_id,
        name=stable_id,
        description=f"{stable_id} 的测试目录说明",
        category=category,
        parent_stable_id=parent_stable_id,
        course_scope=course_scope,
        aliases=[],
        source_refs=[],
        sort_order=0,
    )
    db_session.add(entry)
    await db_session.flush()
    return entry


async def _make_question(db_session, **overrides):
    """插入一道默认合格的高中数学正式题。"""

    values = {
        "question_type": QuestionType.subjective,
        "stem_text": f"设函数 f(x)=x^2，求 f(1)。{uuid.uuid4().hex[:6]}",
        "answer_text": "1",
        "solution_text": "代入 x=1 即可。",
        "content_fingerprint": uuid.uuid4().hex * 2,
        "subject": "math",
        "stage": "high_school",
        "grade": "grade_10",
        "quality_status": QuestionQuality.active,
    }
    values.update(overrides)
    question = Question(**values)
    db_session.add(question)
    await db_session.flush()
    return question


def _entry(stable_id: str, *, category: str = "knowledge", role: str = "core") -> dict:
    """assessment.knowledge_result.entries 的合法最小条目。"""

    return {
        "stable_id": stable_id,
        "category": category,
        "role": role,
        "sub_question": None,
        "evidence": [],
        "confidence": None,
    }


async def _attach_assessment(
    db_session,
    question,
    assessment,
    *,
    review_status: str = "confirmed",
    applicability: str = "current",
):
    """把 assessment 设为题目当前评估并写入审核状态。"""

    question.current_knowledge_assessment_id = assessment.id
    question.knowledge_review_status = review_status
    question.knowledge_applicability = applicability
    await db_session.flush()


async def _manual_assessment(
    db_session,
    question,
    version,
    entries: list[dict],
    *,
    course_scope: str = SCOPE,
    computed_course_scope: object = _DEFAULT,
    input_hash: str | None | object = _DEFAULT,
    taxonomy_version_id: object = _DEFAULT,
    taxonomy_content_hash: str | None | object = _DEFAULT,
    review_status: str = "confirmed",
    applicability: str = "current",
):
    """构造一份完整、可信、无 run 的人工 assessment（绿阶段应视为合格）。"""

    snapshot_hash = await current_snapshot_hash(db_session, question, course_scope=course_scope)
    computed: dict = {"course_scope": course_scope, "manual": True}
    if computed_course_scope is not _DEFAULT:
        if computed_course_scope is None:
            computed.pop("course_scope", None)
        else:
            computed["course_scope"] = computed_course_scope
    assessment = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=None,
        source="manual",
        question_version=question.version,
        input_hash=snapshot_hash if input_hash is _DEFAULT else input_hash,
        knowledge_result={"entries": entries},
        computed_result=computed,
        taxonomy_version_id=(
            version.id if taxonomy_version_id is _DEFAULT else taxonomy_version_id
        ),
        taxonomy_content_hash=(
            version.content_hash
            if taxonomy_content_hash is _DEFAULT
            else taxonomy_content_hash
        ),
    )
    db_session.add(assessment)
    await db_session.flush()
    await _attach_assessment(
        db_session,
        question,
        assessment,
        review_status=review_status,
        applicability=applicability,
    )
    return assessment


async def _model_assessment(
    db_session,
    question,
    version,
    entries: list[dict],
    *,
    run_scope: str = SCOPE,
    run_question=None,
    computed_course_scope: object = _DEFAULT,
    input_hash: str | None | object = _DEFAULT,
    taxonomy_version_id: object = _DEFAULT,
    taxonomy_content_hash: str | None | object = _DEFAULT,
    review_status: str = "confirmed",
    applicability: str = "current",
):
    """构造模型分析 assessment 及其 run，课程默认来自 run.course_scope。"""

    snapshot_hash = await current_snapshot_hash(db_session, question, course_scope=run_scope)
    run = QuestionMetadataRun(
        question_id=(run_question or question).id,
        question_version=question.version,
        course_scope=run_scope,
        input_snapshot={},
        input_hash=snapshot_hash,
        config_snapshot={"taxonomy_version_id": str(version.id)},
        status="succeeded",
        idempotency_key=uuid.uuid4().hex,
    )
    db_session.add(run)
    await db_session.flush()
    computed: dict = {"course_scope": run_scope, "stale_at_save": False}
    if computed_course_scope is not _DEFAULT:
        if computed_course_scope is None:
            computed.pop("course_scope", None)
        else:
            computed["course_scope"] = computed_course_scope
    assessment = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=run.id,
        source="model",
        question_version=question.version,
        input_hash=snapshot_hash if input_hash is _DEFAULT else input_hash,
        knowledge_result={"entries": entries},
        computed_result=computed,
        taxonomy_version_id=(
            version.id if taxonomy_version_id is _DEFAULT else taxonomy_version_id
        ),
        taxonomy_content_hash=(
            version.content_hash
            if taxonomy_content_hash is _DEFAULT
            else taxonomy_content_hash
        ),
    )
    db_session.add(assessment)
    await db_session.flush()
    await _attach_assessment(
        db_session,
        question,
        assessment,
        review_status=review_status,
        applicability=applicability,
    )
    return assessment, run


async def _legacy_assessment(db_session, question, version, entries: list[dict]):
    """构造迁移期 legacy assessment：无 run、computed_result 也没有可信课程。"""

    assessment = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=None,
        source="legacy",
        question_version=question.version,
        input_hash=await current_snapshot_hash(db_session, question, course_scope=SCOPE),
        knowledge_result={"entries": entries},
        computed_result={},
        taxonomy_version_id=version.id,
        taxonomy_content_hash=version.content_hash,
    )
    db_session.add(assessment)
    await db_session.flush()
    await _attach_assessment(db_session, question, assessment)
    return assessment


async def _seed_figure(db_session, question, *, role: str, option_label: str | None = None, path: str | None = None):
    """为题目插入一张真实图片引用，并同步 figures 镜像。"""

    marker = uuid.uuid4().hex
    path = path or f"artifacts/{marker}.png"
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title=f"组卷配图-{marker[:8]}",
        source_provider="local_upload",
        source_external_id=marker,
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db_session.add(job)
    await db_session.flush()
    file_record = File(
        storage_key=f"artifacts/{marker}",
        original_filename=f"{marker}.png",
        mime_type="image/png",
        size_bytes=8,
        sha256=marker.ljust(64, "0"),
        file_type="artifact",
    )
    db_session.add(file_record)
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version=f"1:{marker}",
        checksum=file_record.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path=path,
            role=role,
            option_label=option_label,
        )
    )
    question.figures = [
        {
            "artifact_id": str(artifact.id),
            "path": path,
            "role": role,
            "option_label": option_label,
        }
    ]
    await db_session.flush()
    return artifact


def _ids(pool) -> set:
    return {candidate.question_id for candidate in pool.candidates}


def _flatten(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _selected(version, knowledge_ids: list[str]) -> ComposerConditions:
    return ComposerConditions(
        knowledge_mode="selected",
        taxonomy_version_id=version.id,
        knowledge_ids=knowledge_ids,
    )


# --- all 模式 ---------------------------------------------------------------


@_uses_candidates_baseline
async def test_all_mode_collects_full_pool_without_tags_or_difficulty(db_session):
    """brief：all 模式不要求知识标签/assessment、不用难度过滤、不 LIMIT 截断。"""

    questions = [await _make_question(db_session) for _ in range(12)]
    difficulty_tagged = await _make_question(
        db_session, difficulty_score=Decimal("5"), difficulty_label="hard"
    )
    legacy_projection = await _make_question(
        db_session,
        knowledge_points={"entries": [{"stable_id": "hs.legacy", "category": "knowledge"}]},
    )
    expected = {question.id for question in questions}
    expected.update({difficulty_tagged.id, legacy_projection.id})

    pool = await eligible_candidates(db_session, ComposerConditions())

    assert isinstance(pool, CandidatePool)
    assert all(isinstance(candidate, Candidate) for candidate in pool.candidates)
    assert _ids(pool) == expected
    assert len(pool.candidates) == len(expected)
    scope_text = _flatten(pool.expanded_scope)
    for token in ("all", "math", "high_school"):
        assert token in scope_text
    for candidate in pool.candidates:
        basis = pool.matching_basis_by_question[candidate.question_id]
        assert isinstance(basis, dict) and basis
        assert candidate.question_type in {
            "choice",
            "fill_blank",
            "subjective",
            "proof",
        }
        assert candidate.content_fingerprint


@_uses_candidates_baseline
async def test_all_mode_excludes_ineligible_questions_with_reason_counts(db_session):
    """brief：非高中/非数学/非 active/非四型题目排除，diagnostics 记录原因计数。"""

    good = await _make_question(db_session)
    excluded = [
        await _make_question(db_session, stage="高一"),
        await _make_question(db_session, stage=None),
        await _make_question(db_session, stage="unknown"),
        await _make_question(db_session, grade="grade_7"),
        await _make_question(db_session, subject="physics"),
        await _make_question(db_session, quality_status=QuestionQuality.provisional),
        await _make_question(db_session, question_type=QuestionType.unknown),
    ]

    pool = await eligible_candidates(db_session, ComposerConditions())

    assert _ids(pool) == {good.id}
    assert pool.diagnostics
    assert all(isinstance(key, str) and key for key in pool.diagnostics)
    assert all(isinstance(value, int) and value >= 0 for value in pool.diagnostics.values())
    assert sum(pool.diagnostics.values()) >= len(excluded)
    assert all(question.id not in pool.matching_basis_by_question for question in excluded)


@_uses_candidates_baseline
async def test_diagnostics_do_not_leak_question_content(db_session):
    """brief：diagnostics 只有原因与计数，不含题文、题号或路径。"""

    marker = "独特题干标记-7f3a"
    bad = await _make_question(db_session, stage="高一", stem_text=f"{marker}：已知函数 f(x)=x。")
    await _make_question(db_session, subject="physics")

    pool = await eligible_candidates(db_session, ComposerConditions())

    serialized = _flatten(pool.diagnostics)
    assert marker not in serialized
    assert str(bad.id) not in serialized
    assert ".png" not in serialized
    assert all(isinstance(value, int) for value in pool.diagnostics.values())


# --- selected 模式：目录与知识 OR -------------------------------------------


@_uses_candidates_baseline
async def test_selected_expands_selected_node_descendants_and_or_semantics(db_session):
    """brief：同版本展开所选节点及后代；多选 OR 任一命中即可，不要求全 core。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.function", category="knowledge")
    await _add_entry(
        db_session, version, "hs.function.domain", parent_stable_id="hs.function"
    )
    await _add_entry(
        db_session,
        version,
        "hs.function.range",
        parent_stable_id="hs.function",
        course_scope=PLUS_SCOPE,
    )

    child_hit = await _make_question(db_session)
    await _manual_assessment(
        db_session, child_hit, version, [_entry("hs.function.domain", role="core")]
    )
    plus_child_aux = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        plus_child_aux,
        version,
        [_entry("hs.function.range", role="auxiliary")],
        course_scope=PLUS_SCOPE,
    )

    pool = await eligible_candidates(db_session, _selected(version, ["hs.function"]))

    assert _ids(pool) == {child_hit.id, plus_child_aux.id}
    basis_text = _flatten(
        {str(key): value for key, value in pool.matching_basis_by_question.items()}
    )
    assert "hs.function.domain" in basis_text
    assert "hs.function.range" in basis_text
    scope_text = _flatten(pool.expanded_scope)
    for token in (str(version.id), version.version_key, version.content_hash, "math", "high_school"):
        assert token in scope_text


@_uses_candidates_baseline
async def test_selected_rejects_invalid_taxonomy_or_knowledge_id(db_session):
    """brief：非法目录/知识ID/非 knowledge 节点 -> BusinessError，不得当零候选。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.knowledge.a")
    await _add_entry(db_session, version, "hs.method.b", category="method")
    draft = await _seed_taxonomy(db_session, status="draft")
    physics = await _seed_taxonomy(db_session, subject="physics")
    uncontrolled = await _seed_taxonomy(db_session, course_scopes=["hs_elective"])
    no_hash = await _seed_taxonomy(db_session, content_hash="")

    cases = [
        _selected_by_id(uuid.uuid4(), ["hs.knowledge.a"]),
        _selected(version, ["hs.unknown"]),
        _selected(version, ["hs.method.b"]),
        _selected(version, ["   "]),
        _selected(draft, ["hs.knowledge.a"]),
        _selected(physics, ["hs.knowledge.a"]),
        _selected(uncontrolled, ["hs.knowledge.a"]),
        _selected(no_hash, ["hs.knowledge.a"]),
    ]
    for conditions in cases:
        with pytest.raises(BusinessError) as excinfo:
            await eligible_candidates(db_session, conditions)
        assert excinfo.value.code == ErrorCode.VALIDATION_ERROR
        assert excinfo.value.message


def _selected_by_id(taxonomy_version_id, knowledge_ids: list[str]) -> ComposerConditions:
    return ComposerConditions(
        knowledge_mode="selected",
        taxonomy_version_id=taxonomy_version_id,
        knowledge_ids=knowledge_ids,
    )


@_uses_candidates_baseline
async def test_selected_ignores_method_and_pitfall_nodes(db_session):
    """brief：method/pitfall 不参加知识命中，即使 assessment 显式列了它们。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.knowledge.real")
    await _add_entry(db_session, version, "hs.method.substitution", category="method")
    await _add_entry(db_session, version, "hs.pitfall.sign", category="pitfall")

    method_only = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        method_only,
        version,
        [
            _entry("hs.method.substitution", category="method", role="auxiliary"),
            _entry("hs.pitfall.sign", category="pitfall", role="auxiliary"),
        ],
    )

    pool = await eligible_candidates(db_session, _selected(version, ["hs.knowledge.real"]))

    assert method_only.id not in _ids(pool)
    assert pool.diagnostics


@_uses_candidates_baseline
async def test_selected_does_not_match_same_stable_id_in_another_taxonomy(db_session):
    """brief：跨目录相同 stable_id 不命中。"""

    selected_version = await _seed_taxonomy(db_session)
    other_version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, selected_version, "hs.shared.topic")
    await _add_entry(db_session, other_version, "hs.shared.topic")

    other_taxonomy_question = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        other_taxonomy_question,
        other_version,
        [_entry("hs.shared.topic")],
    )
    same_taxonomy_question = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        same_taxonomy_question,
        selected_version,
        [_entry("hs.shared.topic")],
    )

    pool = await eligible_candidates(db_session, _selected(selected_version, ["hs.shared.topic"]))

    assert _ids(pool) == {same_taxonomy_question.id}


@_uses_candidates_baseline
async def test_duplicate_associations_and_auxiliary_roles_yield_single_candidate(db_session):
    """brief：重复关联只产生一个候选；core/tool/auxiliary 均可命中。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.k1")
    await _add_entry(db_session, version, "hs.k2")

    question = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        question,
        version,
        [
            _entry("hs.k1", role="core"),
            _entry("hs.k1", role="core"),
            _entry("hs.k2", role="tool"),
            _entry("hs.k2", role="auxiliary"),
        ],
    )

    pool = await eligible_candidates(db_session, _selected(version, ["hs.k1", "hs.k2"]))

    assert [candidate.question_id for candidate in pool.candidates].count(question.id) == 1


# --- 当前 assessment --------------------------------------------------------


@_uses_candidates_baseline
async def test_manual_assessment_without_run_is_eligible_when_course_and_hash_trusted(db_session):
    """brief：manual 无 run 本身不是拒绝原因；课程与摘要可信即合格。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.manual.topic")
    question = await _make_question(db_session)
    assessment = await _manual_assessment(
        db_session, question, version, [_entry("hs.manual.topic")]
    )

    expected_hash = await current_snapshot_hash(db_session, question, course_scope=SCOPE)
    pool = await eligible_candidates(db_session, _selected(version, ["hs.manual.topic"]))

    assert _ids(pool) == {question.id}
    basis = pool.matching_basis_by_question[question.id]
    assert basis.get("assessment_id") == assessment.id
    assert basis.get("source") == "manual"
    assert basis.get("input_hash") == expected_hash
    assert basis.get("course_scope") == SCOPE
    assert basis.get("taxonomy_version_id") == version.id
    assert basis.get("taxonomy_content_hash") == version.content_hash
    assert basis.get("review_status") == "confirmed"
    assert basis.get("knowledge_applicability") == "current"
    assert "hs.manual.topic" in _flatten(basis)


@_uses_candidates_baseline
async def test_manual_assessment_without_taxonomy_content_hash_is_excluded(db_session):
    """brief：既有 manual 未存 taxonomy_content_hash，缺可信摘要仍排除。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.manual.topic")
    question = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        question,
        version,
        [_entry("hs.manual.topic")],
        taxonomy_content_hash=None,
    )

    pool = await eligible_candidates(db_session, _selected(version, ["hs.manual.topic"]))

    assert _ids(pool) == set()
    assert pool.diagnostics


@_uses_candidates_baseline
async def test_assessment_pointing_to_another_question_is_excluded(db_session):
    """brief：current_knowledge_assessment_id 必须指向同题 assessment。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.topic")
    first = await _make_question(db_session)
    second = await _make_question(db_session)
    await _manual_assessment(db_session, first, version, [_entry("hs.topic")])
    second_assessment = await _manual_assessment(
        db_session, second, version, [_entry("hs.topic")]
    )
    first.current_knowledge_assessment_id = second_assessment.id
    await db_session.flush()

    pool = await eligible_candidates(db_session, _selected(version, ["hs.topic"]))

    assert _ids(pool) == {second.id}


@_uses_candidates_baseline
async def test_stale_hash_or_taxonomy_mismatch_is_excluded(db_session):
    """brief：旧 input_hash、目录 hash 不符、目录指错、review/applicability 不符均排除。"""

    version = await _seed_taxonomy(db_session)
    other_version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.topic")

    stale_hash = await _make_question(db_session)
    await _manual_assessment(
        db_session, stale_hash, version, [_entry("hs.topic")], input_hash="b" * 64
    )
    wrong_taxonomy_hash = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        wrong_taxonomy_hash,
        version,
        [_entry("hs.topic")],
        taxonomy_content_hash="c" * 64,
    )
    wrong_taxonomy = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        wrong_taxonomy,
        version,
        [_entry("hs.topic")],
        taxonomy_version_id=other_version.id,
    )
    suggested = await _make_question(db_session)
    await _manual_assessment(
        db_session, suggested, version, [_entry("hs.topic")], review_status="suggested"
    )
    stale_applicability = await _make_question(db_session)
    await _manual_assessment(
        db_session, stale_applicability, version, [_entry("hs.topic")], applicability="stale"
    )
    pending_review = await _make_question(db_session)
    await _manual_assessment(
        db_session,
        pending_review,
        version,
        [_entry("hs.topic")],
        review_status="needs_review",
    )

    pool = await eligible_candidates(db_session, _selected(version, ["hs.topic"]))

    assert _ids(pool) == set()
    assert sum(pool.diagnostics.values()) >= 6


@_uses_candidates_baseline
async def test_confirmed_assessment_survives_question_version_bump(db_session):
    """brief：确认过程递增 Question.version，但快照摘要不含 version，旧分析仍可用。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.version.topic")
    question = await _make_question(db_session)
    assessment = await _manual_assessment(
        db_session, question, version, [_entry("hs.version.topic")]
    )

    assert question.version > assessment.question_version
    first_pool = await eligible_candidates(
        db_session, _selected(version, ["hs.version.topic"])
    )
    assert _ids(first_pool) == {question.id}

    question.stem_text = question.stem_text + " 补充：求 f(2)。"
    await db_session.flush()
    second_pool = await eligible_candidates(
        db_session, _selected(version, ["hs.version.topic"])
    )
    assert question.id not in _ids(second_pool)


# --- 课程来源 ---------------------------------------------------------------


@_uses_candidates_baseline
async def test_model_course_scope_comes_from_run_and_conflict_is_excluded(db_session):
    """brief：model 课程取 run.course_scope；computed 冲突/不受控或 run 属别题则排除。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.course.topic")

    trusted = await _make_question(db_session)
    await _model_assessment(db_session, trusted, version, [_entry("hs.course.topic")])

    # 正例：computed_result 没有课程，但关联 run 的 course_scope 合法可信。
    run_course_only = await _make_question(db_session)
    await _model_assessment(
        db_session,
        run_course_only,
        version,
        [_entry("hs.course.topic")],
        run_scope=SCOPE,
        computed_course_scope=None,
    )

    conflicted = await _make_question(db_session)
    await _model_assessment(
        db_session,
        conflicted,
        version,
        [_entry("hs.course.topic")],
        run_scope=SCOPE,
        computed_course_scope=PLUS_SCOPE,
    )

    uncontrolled = await _make_question(db_session)
    await _model_assessment(
        db_session,
        uncontrolled,
        version,
        [_entry("hs.course.topic")],
        run_scope=SCOPE,
        computed_course_scope="college",
    )

    other_question = await _make_question(db_session)
    foreign_run = await _make_question(db_session)
    await _model_assessment(
        db_session,
        other_question,
        version,
        [_entry("hs.course.topic")],
        run_question=foreign_run,
    )

    # 负例：legacy 无关联 run 且 computed_result 也没有可信课程，不得猜课程。
    legacy_without_course = await _make_question(db_session)
    await _legacy_assessment(
        db_session, legacy_without_course, version, [_entry("hs.course.topic")]
    )

    pool = await eligible_candidates(db_session, _selected(version, ["hs.course.topic"]))

    assert _ids(pool) == {trusted.id, run_course_only.id}
    assert sum(pool.diagnostics.values()) >= 4


@_uses_candidates_baseline
async def test_required_course_scope_excludes_plus_only_knowledge(db_session):
    """brief：hs_required 不纳入只 plus 的关联；plus 可包含 required；tool_prerequisite 可用。"""

    version = await _seed_taxonomy(db_session)
    await _add_entry(db_session, version, "hs.req", course_scope=SCOPE)
    await _add_entry(db_session, version, "hs.plus", course_scope=PLUS_SCOPE)
    await _add_entry(db_session, version, "hs.tool", course_scope=TOOL_SCOPE)

    required_with_plus = await _make_question(db_session)
    await _manual_assessment(
        db_session, required_with_plus, version, [_entry("hs.plus")], course_scope=SCOPE
    )
    plus_with_plus = await _make_question(db_session)
    await _manual_assessment(
        db_session, plus_with_plus, version, [_entry("hs.plus")], course_scope=PLUS_SCOPE
    )
    plus_with_required = await _make_question(db_session)
    await _manual_assessment(
        db_session, plus_with_required, version, [_entry("hs.req")], course_scope=PLUS_SCOPE
    )
    required_with_tool = await _make_question(db_session)
    await _manual_assessment(
        db_session, required_with_tool, version, [_entry("hs.tool")], course_scope=SCOPE
    )

    pool = await eligible_candidates(
        db_session, _selected(version, ["hs.req", "hs.plus", "hs.tool"])
    )

    assert _ids(pool) == {plus_with_plus.id, plus_with_required.id, required_with_tool.id}
    assert required_with_plus.id not in _ids(pool)


# --- 题干与图片引用 ---------------------------------------------------------


@_uses_candidates_baseline
async def test_stem_figure_must_be_explicit_stem_role(db_session):
    """brief：非空可读题干或明确 stem 角色题干图才算题干；选项图/解答图不能冒充。"""

    text_question = await _make_question(db_session)

    stem_figure_question = await _make_question(db_session, stem_text="")
    await _seed_figure(db_session, stem_figure_question, role="stem")

    option_figure_question = await _make_question(db_session, stem_text="")
    await _seed_figure(db_session, option_figure_question, role="stem", option_label="A")

    solution_figure_question = await _make_question(db_session, stem_text="")
    await _seed_figure(db_session, solution_figure_question, role="solution")

    pool = await eligible_candidates(db_session, ComposerConditions())

    assert _ids(pool) == {text_question.id, stem_figure_question.id}
    assert option_figure_question.id not in _ids(pool)
    assert solution_figure_question.id not in _ids(pool)


@_uses_candidates_baseline
async def test_suspicious_figure_references_raise_business_error(db_session):
    """brief：必要图引用明显缺失或冲突 -> 内容完整性 BusinessError。"""

    await _make_question(
        db_session,
        stem_text="",
        figures=[
            {
                "artifact_id": str(uuid.uuid4()),
                "path": "artifacts/missing.png",
                "role": "stem",
                "option_label": None,
            }
        ],
    )

    with pytest.raises(BusinessError) as excinfo:
        await eligible_candidates(db_session, ComposerConditions())
    assert excinfo.value.code is not None
    assert excinfo.value.message

    conflicting = await _make_question(db_session, stem_text="")
    await _seed_figure(db_session, conflicting, role="stem", path="artifacts/real.png")
    conflicting.figures = [
        {
            "artifact_id": conflicting.figures[0]["artifact_id"],
            "path": "artifacts/other.png",
            "role": "stem",
            "option_label": None,
        }
    ]
    await db_session.flush()

    with pytest.raises(BusinessError):
        await eligible_candidates(db_session, ComposerConditions())
