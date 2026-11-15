"""模块职责：为浏览器 E2E 专用库 questionbank_e2e 写入参考批次候选种子。

只在显式开关 E2E_DIFFICULTY_REFERENCE=1、ENV=testing、连接与目标都是本机
questionbank_e2e、storage 位于真实临时目录（math-agent-e2e-*）时执行；
不导入 tests.conftest 等 questionbank_test 支架，不调用模型，不修改生产题，
也不预建参考批次或人工标签——真实创建必须由浏览器按钮调用真实 HTTP。

种子包含四种题型的真实候选、一组固定最小 UUID 的指纹重复、未知/显式多小问
元数据、真实题干/纯图选项/解答 PNG、三类排除反例，以及 full/shortfall/empty
三种真实候选池状态，便于独立核对资格统计。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import struct
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import gettempdir
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import Connection, Engine, URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.models.file import File
from app.models.import_batch import ImportBatch
from app.models.import_job import ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.models.paper import Paper
from app.models.paper_question import PaperQuestion
from app.models.processing_artifact import ProcessingArtifact
from app.models.question import Question, QuestionQuality, QuestionType
from app.models.question_figure_reference import QuestionFigureReference
from app.models.question_metadata import (
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    QuestionMetadataAssessment,
)
from app.services.metadata.snapshot import current_snapshot_hash

E2E_DATABASE_NAME = "questionbank_e2e"
STORAGE_ROOT_PREFIX = "math-agent-e2e-"
LOCAL_DATABASE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
TEMPORARY_DIRECTORIES = (Path("/tmp"), Path("/private/tmp"))

SEED_FLAG = "E2E_DIFFICULTY_REFERENCE"
POOL_ENV = "E2E_DIFFICULTY_REFERENCE_POOL"
POOL_MODES = ("full", "shortfall", "empty")
DEFAULT_POOL_MODE = "full"
SHORTFALL_ROWS = 7
TARGET_COUNT = 20

HS_REQUIRED = "hs_required"
HS_REQUIRED_PLUS_SELECTIVE = "hs_required_plus_selective"

TAXONOMY_VERSION_ID = UUID("e2e10000-0000-4000-8000-000000000010")
REQUIRED_ENTRY_ID = UUID("e2e10000-0000-4000-8000-000000000011")
REQUIRED_SECOND_ENTRY_ID = UUID("e2e10000-0000-4000-8000-000000000012")
SELECTIVE_ENTRY_ID = UUID("e2e10000-0000-4000-8000-000000000013")
REQUIRED_STABLE_ID = "e2e-reference-required"
REQUIRED_SECOND_STABLE_ID = "e2e-reference-required-b"
SELECTIVE_STABLE_ID = "e2e-reference-selective"
VERSION_KEY = "e2e-reference-2026"
TAXONOMY_CONTENT_HASH = hashlib.sha256(b"difficulty-reference-e2e-taxonomy-v1").hexdigest()
PUBLISHED_AT = datetime(2026, 2, 1, 9, 0, tzinfo=UTC)

IMPORT_BATCH_ID = UUID("e2e10000-0000-4000-8000-000000000020")
PAPER_ID = UUID("e2e10000-0000-4000-8000-000000000021")
IMPORT_JOB_ID = UUID("e2e10000-0000-4000-8000-000000000022")
SEED_USER_ID = UUID("e2e10000-0000-4000-8000-000000000023")

_TITLE = "E2E 参考批次候选题集"


def _question_id(index: int) -> UUID:
    """固定题号 ID；同指纹重复时保留数值最小者。"""

    return UUID(f"e2e10000-0000-4000-8000-{index:012d}")


ELIGIBLE_IDS = tuple(_question_id(index) for index in range(1, 25))
SELECTIVE_ONLY_ID = _question_id(25)
EXCLUDED_STAGE_ID = _question_id(90)
EXCLUDED_SUBJECT_ID = _question_id(91)
EXCLUDED_QUALITY_ID = _question_id(92)
DUPLICATE_FINGERPRINT = hashlib.sha256(b"difficulty-reference-e2e-duplicate").hexdigest()
SOURCE_ONLY_SENTINEL = "SOURCE_ONLY_SENTINEL_DO_NOT_EXPOSE"
MODEL_ONLY_SENTINEL = "MODEL_ONLY_SENTINEL_DO_NOT_EXPOSE"


@dataclass(frozen=True)
class FigureSpec:
    """单张真实 PNG 的角色与来源字节配置。"""

    role: Literal["stem", "solution"]
    option_label: str | None
    rgb: tuple[int, int, int]


@dataclass(frozen=True)
class MetadataSpec:
    """显式人工知识证据；只有真实 input_hash 一致时才会被生产代码采信。"""

    course_scope: str
    entries: tuple[tuple[str, str, str | None], ...]


@dataclass(frozen=True)
class QuestionSpec:
    """一道真实候选或排除反例的完整声明。"""

    question_id: UUID
    question_type: QuestionType
    stem_text: str
    fingerprint: str
    options: dict[str, object] | None = None
    formulas: dict[str, object] | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    difficulty_score: int | None = None
    figures: tuple[FigureSpec, ...] = ()
    metadata: MetadataSpec | None = None
    subject: str = "math"
    stage: str | None = "high_school"
    grade: str | None = "grade_10"
    quality: QuestionQuality = QuestionQuality.active


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _build_specs() -> tuple[QuestionSpec, ...]:
    """构造 24 道主池候选、1 道仅选择性口径候选和 3 道排除反例。"""

    types = (
        (QuestionType.choice,) * 6
        + (QuestionType.fill_blank,) * 6
        + (QuestionType.subjective,) * 6
        + (QuestionType.proof,) * 6
    )
    specs: list[QuestionSpec] = []
    for index, question_type in enumerate(types, start=1):
        duplicate = index in (1, 2)
        fingerprint = DUPLICATE_FINGERPRINT if duplicate else _digest(f"e2e-reference-{index}")
        options: dict[str, object] | None = None
        formulas: dict[str, object] | None = None
        if question_type is QuestionType.choice:
            if index == 6:
                options = {"A": "", "B": "", "C": "", "D": ""}
            elif index == 1:
                options = {"options": [
                    {"label": "A", "text": "选项 A", "source_sentinel": SOURCE_ONLY_SENTINEL},
                    {"label": "B", "text": "选项 B", "source_sentinel": SOURCE_ONLY_SENTINEL},
                    {"label": "C", "text": "选项 C", "source_sentinel": SOURCE_ONLY_SENTINEL},
                    {"label": "D", "text": "选项 D", "source_sentinel": SOURCE_ONLY_SENTINEL},
                ]}
                formulas = {
                    "inline": ["x^2-3x+2=0"],
                    "block": [r"\frac{1}{2}"],
                    "model": {"source_sentinel": MODEL_ONLY_SENTINEL},
                }
            else:
                options = {"A": "选项 A", "B": "选项 B", "C": "选项 C", "D": "选项 D"}
        figures: tuple[FigureSpec, ...] = ()
        if index == 1:
            figures = (FigureSpec("stem", None, (210, 70, 70)),)
        elif index == 6:
            figures = (
                FigureSpec("stem", None, (70, 70, 210)),
                FigureSpec("stem", "A", (70, 160, 70)),
                FigureSpec("stem", "B", (160, 70, 160)),
                FigureSpec("stem", "C", (160, 160, 70)),
                FigureSpec("stem", "D", (70, 160, 160)),
                FigureSpec("solution", None, (90, 90, 90)),
            )
        metadata: MetadataSpec | None = None
        if index == 3:
            metadata = MetadataSpec(
                HS_REQUIRED,
                ((REQUIRED_STABLE_ID, "core", "1"),),
            )
        elif index == 4:
            metadata = MetadataSpec(
                HS_REQUIRED,
                (
                    (REQUIRED_STABLE_ID, "core", "1"),
                    (REQUIRED_SECOND_STABLE_ID, "auxiliary", "2"),
                ),
            )
        elif index == 5:
            metadata = MetadataSpec(
                HS_REQUIRED,
                ((REQUIRED_STABLE_ID, "core", None),),
            )
        score = {1: 100, 3: 50, 4: 50, 5: 50, 6: 0}.get(index)
        specs.append(
            QuestionSpec(
                question_id=_question_id(index),
                question_type=question_type,
                stem_text="" if index == 6 else f"E2E 参考候选第 {index} 题：求函数的零点。",
                fingerprint=fingerprint,
                options=options,
                formulas=formulas,
                answer_text="见解答",
                solution_text="令 f(x)=0，解得 x=1 或 x=2。",
                difficulty_score=score,
                figures=figures,
                metadata=metadata,
            )
        )
    specs.append(
        QuestionSpec(
            question_id=SELECTIVE_ONLY_ID,
            question_type=QuestionType.choice,
            stem_text="E2E 选择性课程候选：判断函数单调性。",
            fingerprint=_digest("e2e-reference-selective-only"),
            options={"A": "递增", "B": "递减", "C": "先增后减", "D": "无法判断"},
            answer_text="A",
            solution_text="由导数恒正可知函数递增。",
            metadata=MetadataSpec(
                HS_REQUIRED_PLUS_SELECTIVE,
                ((SELECTIVE_STABLE_ID, "core", "1"),),
            ),
        )
    )
    specs.extend(
        (
            QuestionSpec(
                question_id=EXCLUDED_STAGE_ID,
                question_type=QuestionType.choice,
                stem_text="E2E 排除反例：学段为空的题目。",
                fingerprint=_digest("e2e-reference-excluded-stage"),
                stage="",
            ),
            QuestionSpec(
                question_id=EXCLUDED_SUBJECT_ID,
                question_type=QuestionType.choice,
                stem_text="E2E 排除反例：非数学题目。",
                fingerprint=_digest("e2e-reference-excluded-subject"),
                subject="english",
            ),
            QuestionSpec(
                question_id=EXCLUDED_QUALITY_ID,
                question_type=QuestionType.choice,
                stem_text="E2E 排除反例：非正式状态题目。",
                fingerprint=_digest("e2e-reference-excluded-quality"),
                quality=QuestionQuality.provisional,
            ),
        )
    )
    return tuple(specs)


def _eligible_specs() -> tuple[QuestionSpec, ...]:
    return tuple(spec for spec in _build_specs() if spec.question_id != EXCLUDED_STAGE_ID
                 and spec.question_id != EXCLUDED_SUBJECT_ID
                 and spec.question_id != EXCLUDED_QUALITY_ID)


def _excluded_specs() -> tuple[QuestionSpec, ...]:
    return tuple(spec for spec in _build_specs() if spec.question_id in {
        EXCLUDED_STAGE_ID, EXCLUDED_SUBJECT_ID, EXCLUDED_QUALITY_ID,
    })


def _pool_mode() -> str:
    mode = os.environ.get(POOL_ENV, DEFAULT_POOL_MODE).strip().lower()
    if mode not in POOL_MODES:
        raise RuntimeError(
            f"Difficulty reference E2E seed requires {POOL_ENV} in {POOL_MODES}"
        )
    return mode


def _selected_specs(mode: str) -> tuple[QuestionSpec, ...]:
    """返回该池状态下应写入的真实候选；empty 只保留排除反例。"""

    if mode not in POOL_MODES:
        raise RuntimeError(f"Unsupported difficulty reference E2E pool mode: {mode}")
    eligible = _eligible_specs()
    if mode == "full":
        return eligible
    if mode == "shortfall":
        allowed = set(ELIGIBLE_IDS[:SHORTFALL_ROWS])
        return tuple(spec for spec in eligible if spec.question_id in allowed)
    return ()


def seeded_specs(mode: str) -> tuple[QuestionSpec, ...]:
    """实际写入的题目：当前池状态候选 + 始终存在的三类排除反例。"""

    return _selected_specs(mode) + _excluded_specs()


def _unique_fingerprints(specs: tuple[QuestionSpec, ...]) -> set[str]:
    return {spec.fingerprint for spec in specs}


def expected_counts(mode: str) -> dict[str, int]:
    """独立统计资格，不调用生产抽样或仓储实现。"""

    rows = _selected_specs(mode)
    required_rows = tuple(
        spec for spec in rows
        if not (spec.metadata is not None
                and spec.metadata.course_scope == HS_REQUIRED_PLUS_SELECTIVE)
    )
    required = len(_unique_fingerprints(required_rows))
    selective = len(_unique_fingerprints(rows))
    return {
        "eligible_rows": len(rows),
        "eligible_fingerprints": selective,
        "hs_required_candidates": required,
        "selective_candidates": selective,
        "expected_actual_hs_required": min(TARGET_COUNT, required),
        "expected_actual_selective": min(TARGET_COUNT, selective),
    }


def require_seed_environment(engine: Engine, storage_root: Path | str) -> Path:
    """校验种子执行环境；任何一项不满足都在连接数据库之前拒绝。"""

    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("Difficulty reference E2E seed requires ENV=testing")
    if os.environ.get(SEED_FLAG, "").strip() != "1":
        raise RuntimeError(
            f"Difficulty reference E2E seed requires {SEED_FLAG}=1"
        )
    _require_local_e2e_database(engine)
    _pool_mode()
    return _require_temporary_storage_root(storage_root)


def _require_local_e2e_database(engine: Engine) -> URL:
    """只接受本机 PostgreSQL 上的 questionbank_e2e。"""

    try:
        url = engine.url if isinstance(engine.url, URL) else make_url(str(engine.url))
    except Exception as exc:  # noqa: BLE001 - 非法 URL 一律视为配置错误
        raise RuntimeError(
            "Difficulty reference E2E seed requires a valid PostgreSQL URL"
        ) from exc
    if (
        url.get_backend_name() != "postgresql"
        or url.host not in LOCAL_DATABASE_HOSTS
        or url.database != E2E_DATABASE_NAME
    ):
        raise RuntimeError(
            "Difficulty reference E2E seed must target the local "
            f"{E2E_DATABASE_NAME} database"
        )
    return url


def _require_temporary_storage_root(storage_root: Path | str) -> Path:
    """只接受真实临时目录下、名为 math-agent-e2e-* 的 storage 根。"""

    candidate = Path(storage_root)
    if not candidate.is_absolute():
        raise RuntimeError("Difficulty reference E2E storage root must be an absolute path")
    resolved = candidate.resolve()
    if not resolved.name.startswith(STORAGE_ROOT_PREFIX):
        raise RuntimeError(
            f"Difficulty reference E2E storage root must be named {STORAGE_ROOT_PREFIX}*"
        )
    allowed_roots = {
        Path(gettempdir()).resolve(),
        *(root.resolve() for root in TEMPORARY_DIRECTORIES),
    }
    if not any(resolved == root or root in resolved.parents for root in allowed_roots):
        raise RuntimeError(
            "Difficulty reference E2E storage root must live inside the system "
            "temporary directory"
        )
    return resolved


def _assert_connected_database(connection: Connection) -> None:
    """连接建立后再次确认实际库名，避免配置被替换成其他库。"""

    connected = connection.execute(text("SELECT current_database()")).scalar_one()
    if connected != E2E_DATABASE_NAME:
        raise RuntimeError(
            "Refusing to seed a database other than "
            f"{E2E_DATABASE_NAME} (connected: {connected})"
        )


def seed_difficulty_reference_e2e(
    engine: Engine, storage_root: Path,
) -> dict[str, str]:
    """写入浏览器 E2E 所需的参考候选种子并返回固定 ID 与独立统计。"""

    resolved_root = require_seed_environment(engine, storage_root)
    mode = _pool_mode()
    specs = seeded_specs(mode)
    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            _insert_catalog(session)
            _insert_source(session)
            _insert_questions(session, resolved_root, specs)
    _attach_metadata(engine, specs)
    return _result_payload(mode)


def _result_payload(mode: str) -> dict[str, str]:
    counts = expected_counts(mode)
    return {
        "pool_mode": mode,
        "eligible_rows": str(counts["eligible_rows"]),
        "eligible_fingerprints": str(counts["eligible_fingerprints"]),
        "hs_required_candidates": str(counts["hs_required_candidates"]),
        "selective_candidates": str(counts["selective_candidates"]),
        "expected_actual_hs_required": str(counts["expected_actual_hs_required"]),
        "expected_actual_selective": str(counts["expected_actual_selective"]),
        "duplicate_representative": str(ELIGIBLE_IDS[0]),
        "duplicate_dropped": str(ELIGIBLE_IDS[1]),
        "selective_only_question": str(SELECTIVE_ONLY_ID),
        "pure_image_question": str(ELIGIBLE_IDS[5]),
        "unknown_knowledge_question": str(ELIGIBLE_IDS[0]),
        "explicit_multi_question": str(ELIGIBLE_IDS[3]),
        "excluded_stage": str(EXCLUDED_STAGE_ID),
        "excluded_subject": str(EXCLUDED_SUBJECT_ID),
        "excluded_quality": str(EXCLUDED_QUALITY_ID),
        "source_paper": str(PAPER_ID),
        "import_job": str(IMPORT_JOB_ID),
        "taxonomy_version": str(TAXONOMY_VERSION_ID),
        "required_entry": str(REQUIRED_ENTRY_ID),
        "selective_entry": str(SELECTIVE_ENTRY_ID),
    }


def _insert_catalog(session: Session) -> None:
    """写入一份已发布的高中数学目录及必修/选择性知识点。"""

    version = MetadataTaxonomyVersion(
        id=TAXONOMY_VERSION_ID,
        version_key=VERSION_KEY,
        subject="math",
        title="E2E 参考批次高中数学目录",
        description="浏览器 E2E 专用的已发布高中数学目录。",
        status="published",
        course_scopes=[HS_REQUIRED, HS_REQUIRED_PLUS_SELECTIVE],
        source_manifest={"source": "difficulty_reference_e2e_seed", "version": 1},
        content_hash=TAXONOMY_CONTENT_HASH,
        published_at=PUBLISHED_AT,
    )
    session.add(version)
    # 目录版本与条目只有裸外键、没有 ORM relationship，先显式落版本行。
    session.flush()
    session.add_all(
        [
            MetadataTaxonomyEntry(
                id=REQUIRED_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=REQUIRED_STABLE_ID,
                name="函数零点（必修）",
                category="knowledge",
                parent_stable_id=None,
                course_scope=HS_REQUIRED,
                aliases=["零点"],
                source_refs=[{"source": "difficulty_reference_e2e_seed", "ref": "kp-1"}],
                description="必修课程中的函数零点知识。",
                sort_order=0,
            ),
            MetadataTaxonomyEntry(
                id=REQUIRED_SECOND_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=REQUIRED_SECOND_STABLE_ID,
                name="方程求解（必修）",
                category="knowledge",
                parent_stable_id=None,
                course_scope=HS_REQUIRED,
                aliases=["方程"],
                source_refs=[{"source": "difficulty_reference_e2e_seed", "ref": "kp-2"}],
                description="必修课程中的方程求解知识。",
                sort_order=1,
            ),
            MetadataTaxonomyEntry(
                id=SELECTIVE_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=SELECTIVE_STABLE_ID,
                name="单调性（选择性）",
                category="knowledge",
                parent_stable_id=None,
                course_scope=HS_REQUIRED_PLUS_SELECTIVE,
                aliases=["单调"],
                source_refs=[{"source": "difficulty_reference_e2e_seed", "ref": "kp-3"}],
                description="只属于选择性课程的知识点。",
                sort_order=2,
            ),
        ]
    )


def _insert_source(session: Session) -> None:
    """写入真实来源批次、试卷与导入任务，供来源分层与快照引用。"""

    batch = ImportBatch(
        id=IMPORT_BATCH_ID,
        created_by=SEED_USER_ID,
        source="difficulty_reference_e2e_seed",
        input_payload={},
    )
    paper = Paper(
        id=PAPER_ID,
        paper_title=_TITLE,
        source_provider="difficulty_reference_e2e_seed",
        exam_year=2026,
        region="上海",
        exam_type="模拟",
    )
    session.add_all([batch, paper])
    session.flush()
    session.add(
        ImportJob(
            id=IMPORT_JOB_ID,
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
        )
    )
    session.flush()


def _insert_questions(
    session: Session, storage_root: Path, specs: tuple[QuestionSpec, ...],
) -> None:
    """写入真实题目、来源关联与题图引用。"""

    for order, spec in enumerate(specs, start=1):
        question = Question(
            id=spec.question_id,
            question_type=spec.question_type,
            stem_text=spec.stem_text,
            options_json=spec.options,
            formulas=spec.formulas,
            answer_text=spec.answer_text,
            solution_text=spec.solution_text,
            figures=None,
            content_provenance={"provider": "difficulty_reference_e2e_seed", "page": 1},
            content_fingerprint=spec.fingerprint,
            subject=spec.subject,
            stage=spec.stage,
            grade=spec.grade,
            quality_status=spec.quality,
            difficulty_score=spec.difficulty_score,
            created_by_job_id=IMPORT_JOB_ID,
        )
        session.add(question)
        session.flush()
        session.add(
            PaperQuestion(
                paper_id=PAPER_ID,
                question_id=spec.question_id,
                source_order=order,
                question_no=str(order),
                linked_by_job_id=IMPORT_JOB_ID,
            )
        )
        for position, figure in enumerate(spec.figures):
            _attach_figure(session, storage_root, spec.question_id, position, figure)
    session.flush()


def _attach_figure(
    session: Session,
    storage_root: Path,
    question_id: UUID,
    position: int,
    figure: FigureSpec,
) -> None:
    """写入真实 PNG 文件、File/ProcessingArtifact 与题图引用。"""

    raw = _png_bytes(rgb=figure.rgb)
    digest = hashlib.sha256(raw).hexdigest()
    storage_key = f"e2e/{question_id.hex}-{position}.png"
    target = storage_root / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    file_record = File(
        storage_key=storage_key,
        original_filename=f"e2e-reference-{question_id.hex}-{position}.png",
        mime_type="image/png",
        size_bytes=len(raw),
        sha256=digest,
        file_type="artifact",
    )
    session.add(file_record)
    session.flush()
    artifact = ProcessingArtifact(
        import_job_id=IMPORT_JOB_ID,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version=f"e2e-{question_id.hex[-12:]}-v{position}",
        checksum=digest,
        artifact_metadata=None,
    )
    session.add(artifact)
    session.flush()
    session.add(
        QuestionFigureReference(
            question_id=question_id,
            position=position,
            artifact_id=artifact.id,
            path=f"images/e2e-reference-{question_id.hex}-{position}.png",
            role=figure.role,
            option_label=figure.option_label,
        )
    )
    session.flush()


def _png_bytes(*, width: int = 8, height: int = 8, rgb: tuple[int, int, int]) -> bytes:
    """生成可被真实解码的 RGB PNG，避免使用虚构摘要。"""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _attach_metadata(engine: Engine, specs: tuple[QuestionSpec, ...]) -> None:
    """用生产快照实现计算真实 input_hash，再写 confirmed/current 人工证据。"""

    metadata_specs = tuple(spec for spec in specs if spec.metadata is not None)
    if not metadata_specs:
        return
    hashes = _snapshot_hashes(engine.url, metadata_specs)
    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            for spec in metadata_specs:
                assert spec.metadata is not None
                question = session.get(Question, spec.question_id)
                if question is None:
                    raise RuntimeError(
                        f"E2E seed question {spec.question_id} disappeared before "
                        "knowledge evidence was attached"
                    )
                assessment = QuestionMetadataAssessment(
                    question_id=spec.question_id,
                    run_id=None,
                    parent_assessment_id=None,
                    source="manual",
                    question_version=question.version,
                    input_hash=hashes[spec.question_id],
                    knowledge_result={
                        "entries": [
                            {
                                "stable_id": stable_id,
                                "category": "knowledge",
                                "role": role,
                                "course_scope": spec.metadata.course_scope,
                                **({"sub_question": sub_question}
                                   if sub_question is not None else {}),
                            }
                            for stable_id, role, sub_question in spec.metadata.entries
                        ]
                    },
                    computed_result={
                        "course_scope": spec.metadata.course_scope,
                        "manual": True,
                    },
                    taxonomy_version_id=TAXONOMY_VERSION_ID,
                    taxonomy_content_hash=TAXONOMY_CONTENT_HASH,
                )
                session.add(assessment)
                session.flush()
                question.current_knowledge_assessment_id = assessment.id
                question.knowledge_review_status = "confirmed"
                question.knowledge_applicability = "current"
            session.flush()


def _snapshot_hashes(
    url: URL, specs: tuple[QuestionSpec, ...],
) -> dict[UUID, str]:
    """复用生产快照实现计算 input_hash，而不是复制或伪造摘要。"""

    async def run() -> dict[UUID, str]:
        async_engine = create_async_engine(
            url.set(drivername="postgresql+asyncpg"), poolclass=NullPool
        )
        session_factory = async_sessionmaker(
            async_engine, class_=AsyncSession, expire_on_commit=False
        )
        try:
            async with session_factory() as session:
                hashes: dict[UUID, str] = {}
                for spec in specs:
                    question = await session.get(Question, spec.question_id)
                    if question is None or spec.metadata is None:
                        raise RuntimeError(
                            f"E2E seed question {spec.question_id} disappeared before "
                            "its snapshot hash was computed"
                        )
                    hashes[spec.question_id] = await current_snapshot_hash(
                        session, question, course_scope=spec.metadata.course_scope,
                    )
                return hashes
        finally:
            await async_engine.dispose()

    return asyncio.run(run())


def _seed_ids() -> tuple[UUID, ...]:
    return tuple(spec.question_id for spec in seeded_specs(DEFAULT_POOL_MODE))


def _async_url(url: URL) -> URL:
    return url.set(drivername="postgresql+asyncpg")


def inspect_seeded_reference_pool(engine: Engine, storage_root: Path | str) -> dict[str, str]:
    """只读核对实际库：三排除题存在且被排除，生产资格计数与声明一致。"""

    require_seed_environment(engine, storage_root)

    async def _inspect() -> dict[str, str]:
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from app.services.difficulty_calibration.repository import reference_candidate
        from app.services.paper_composer.eligibility import base_exclusion_reason

        async_engine = create_async_engine(_async_url(engine.url), poolclass=NullPool)
        try:
            async with async_engine.connect() as connection:
                connected = (await connection.execute(text("SELECT current_database()"))).scalar_one()
                if connected != E2E_DATABASE_NAME:
                    raise RuntimeError("Refusing to inspect a database other than questionbank_e2e")
            async with async_sessionmaker(async_engine, expire_on_commit=False)() as db:
                questions = (await db.scalars(
                    select(Question).where(Question.id.in_(_seed_ids())),
                )).all()
                by_id = {question.id: question for question in questions}
                qualified: dict[str, list[Question]] = {HS_REQUIRED: [], HS_REQUIRED_PLUS_SELECTIVE: []}
                for question in questions:
                    for scope in qualified:
                        if await reference_candidate(db, question=question, course_scope=scope) is not None:
                            qualified[scope].append(question)
                exclusions = {
                    EXCLUDED_STAGE_ID: "stage_not_explicit_high_school",
                    EXCLUDED_SUBJECT_ID: "subject_not_math",
                    EXCLUDED_QUALITY_ID: "quality_not_active",
                }
                observed = {
                    question_id: base_exclusion_reason(by_id[question_id])
                    if question_id in by_id else None
                    for question_id in exclusions
                }
                fingerprints = {
                    scope: {question.content_fingerprint for question in rows}
                    for scope, rows in qualified.items()
                }
                payload = {
                    "found_rows": str(len(questions)),
                    "expected_rows": str(len(_seed_ids())),
                    "qualified_rows_hs_required": str(len(qualified[HS_REQUIRED])),
                    "qualified_rows_selective": str(len(qualified[HS_REQUIRED_PLUS_SELECTIVE])),
                    "qualified_fingerprints_hs_required": str(len(fingerprints[HS_REQUIRED])),
                    "qualified_fingerprints_selective": str(len(fingerprints[HS_REQUIRED_PLUS_SELECTIVE])),
                }
                for question_id, reason in observed.items():
                    payload[f"excluded_{question_id}"] = reason or "NOT_EXCLUDED"
                return payload
        finally:
            await async_engine.dispose()

    return asyncio.run(_inspect())


def reference_source_digest(
    engine: Engine, storage_root: Path | str, question_id: UUID, *,
    course_scope: str = HS_REQUIRED,
) -> dict[str, str]:
    """只读导出全字段快照摘要与配图资源摘要，供源改删/GC 前后对比。"""

    require_seed_environment(engine, storage_root)
    if question_id not in _seed_ids():
        raise ValueError("question_id must belong to the fixed difficulty-reference seed")
    if course_scope not in {HS_REQUIRED, HS_REQUIRED_PLUS_SELECTIVE}:
        raise ValueError("course_scope must be hs_required or hs_required_plus_selective")

    async def _digest() -> dict[str, str]:
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from app.models.file import File
        from app.models.processing_artifact import ProcessingArtifact
        from app.models.question_figure_reference import QuestionFigureReference
        from app.services.metadata.snapshot import build_question_snapshot, canonical_hash

        async_engine = create_async_engine(_async_url(engine.url), poolclass=NullPool)
        try:
            async with async_sessionmaker(async_engine, expire_on_commit=False)() as db:
                question = await db.get(Question, question_id)
                if question is None:
                    raise RuntimeError(f"seeded question {question_id} is missing")
                snapshot = await build_question_snapshot(db, question, course_scope=course_scope)
                references = (await db.scalars(
                    select(QuestionFigureReference)
                    .where(QuestionFigureReference.question_id == question_id)
                    .order_by(QuestionFigureReference.position),
                )).all()
                sha256s: list[str] = []
                keys: list[str] = []
                sizes: list[str] = []
                for reference in references:
                    artifact = await db.get(ProcessingArtifact, reference.artifact_id)
                    file_record = await db.get(File, artifact.file_id) if artifact is not None else None
                    if file_record is None:
                        raise RuntimeError("seeded figure is missing its file record")
                    sha256s.append(file_record.sha256)
                    keys.append(file_record.storage_key)
                    sizes.append(str(file_record.size_bytes))
                return {
                    "question_id": str(question.id),
                    "course_scope": course_scope,
                    "snapshot_input_hash": snapshot.input_hash,
                    "snapshot_payload_hash": canonical_hash(snapshot.payload),
                    "snapshot_fields": ",".join(sorted(snapshot.payload)),
                    "figure_count": str(len(references)),
                    "figure_sha256s": ",".join(sha256s),
                    "figure_storage_keys": ",".join(keys),
                    "figure_sizes": ",".join(sizes),
                }
        finally:
            await async_engine.dispose()

    return asyncio.run(_digest())


def update_seeded_source_stem(
    engine: Engine, storage_root: Path | str, *, question_id: UUID, stem_text: str,
) -> dict[str, str]:
    """受 guard 控制的源题改写入口，用于验证参考批次仍保留旧快照。"""

    require_seed_environment(engine, storage_root)
    if question_id not in _seed_ids():
        raise ValueError("question_id must belong to the fixed difficulty-reference seed")
    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            question = session.get(Question, question_id)
            if question is None:
                raise RuntimeError(f"seeded question {question_id} is missing")
            question.stem_text = stem_text
    return {"updated_question": str(question_id)}


def delete_seeded_source(engine: Engine, storage_root: Path | str) -> dict[str, str]:
    """受 guard 控制的源题/来源卷删除入口，不触碰参考批次与快照。"""

    require_seed_environment(engine, storage_root)
    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            paper = session.get(Paper, PAPER_ID)
            if paper is not None:
                session.delete(paper)
            questions = session.query(Question).filter(Question.id.in_(_seed_ids())).all()
            for question in questions:
                session.delete(question)
            deleted_questions = len(questions)
    return {"deleted_paper": str(PAPER_ID), "deleted_questions": str(deleted_questions)}


def restore_seeded_reference_sources(
    engine: Engine, storage_root: Path | str,
) -> dict[str, str]:
    """幂等恢复固定 seed 源题/元数据/图引用与 full 池，不触碰参考批次与快照。"""

    require_seed_environment(engine, storage_root)
    root = Path(storage_root).resolve()
    specs = seeded_specs("full")
    restored = 0
    recreated = 0
    figure_count = 0

    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            from app.models.import_batch import ImportBatch
            from app.models.import_job import ImportJob, ImportJobStatus, ImportJobType

            if session.get(ImportBatch, IMPORT_BATCH_ID) is None:
                session.add(ImportBatch(
                    id=IMPORT_BATCH_ID, created_by=SEED_USER_ID,
                    source="difficulty_reference_e2e_seed", input_payload={},
                ))
                session.flush()
            if session.get(Paper, PAPER_ID) is None:
                session.add(Paper(
                    id=PAPER_ID, paper_title=_TITLE,
                    source_provider="difficulty_reference_e2e_seed",
                    exam_year=2026, region="上海", exam_type="模拟",
                ))
                session.flush()
            if session.get(ImportJob, IMPORT_JOB_ID) is None:
                session.add(ImportJob(
                    id=IMPORT_JOB_ID, batch_id=IMPORT_BATCH_ID, paper_id=PAPER_ID,
                    job_type=ImportJobType.initial_import, status=ImportJobStatus.succeeded,
                ))
                session.flush()

            for order, spec in enumerate(specs, start=1):
                question = session.get(Question, spec.question_id)
                if question is None:
                    question = Question(
                        id=spec.question_id,
                        question_type=spec.question_type,
                        stem_text=spec.stem_text,
                        options_json=spec.options,
                        formulas=spec.formulas,
                        answer_text=spec.answer_text,
                        solution_text=spec.solution_text,
                        figures=None,
                        content_provenance={"provider": "difficulty_reference_e2e_seed", "page": 1},
                        content_fingerprint=spec.fingerprint,
                        subject=spec.subject,
                        stage=spec.stage,
                        grade=spec.grade,
                        quality_status=spec.quality,
                        difficulty_score=spec.difficulty_score,
                        created_by_job_id=IMPORT_JOB_ID,
                    )
                    session.add(question)
                    session.flush()
                    recreated += 1
                else:
                    changed = False
                    for field, value in (
                        ("question_type", spec.question_type), ("stem_text", spec.stem_text),
                        ("options_json", spec.options), ("formulas", spec.formulas),
                        ("answer_text", spec.answer_text), ("solution_text", spec.solution_text),
                        ("content_fingerprint", spec.fingerprint), ("subject", spec.subject),
                        ("stage", spec.stage), ("grade", spec.grade),
                        ("quality_status", spec.quality), ("difficulty_score", spec.difficulty_score),
                    ):
                        if getattr(question, field) != value:
                            setattr(question, field, value)
                            changed = True
                    if question.created_by_job_id != IMPORT_JOB_ID:
                        question.created_by_job_id = IMPORT_JOB_ID
                        changed = True
                    if changed:
                        restored += 1

                paper_question = session.scalar(select(PaperQuestion).where(
                    PaperQuestion.question_id == spec.question_id,
                ))
                if paper_question is None:
                    session.add(PaperQuestion(
                        paper_id=PAPER_ID, question_id=spec.question_id,
                        source_order=order, question_no=str(order),
                        linked_by_job_id=IMPORT_JOB_ID,
                    ))
                else:
                    paper_question.paper_id = PAPER_ID
                    paper_question.source_order = order
                    paper_question.question_no = str(order)
                    paper_question.linked_by_job_id = IMPORT_JOB_ID

                for position, figure in enumerate(spec.figures):
                    _restore_figure(session, root, spec.question_id, position, figure)
                    figure_count += 1
                session.execute(delete(QuestionFigureReference).where(
                    QuestionFigureReference.question_id == spec.question_id,
                    QuestionFigureReference.position >= len(spec.figures),
                ))
            session.flush()

    metadata_specs = tuple(spec for spec in specs if spec.metadata is not None)
    hashes = _snapshot_hashes(engine.url, metadata_specs)
    rebuilt = 0
    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            for spec in specs:
                question = session.get(Question, spec.question_id)
                assert question is not None
                assessment = (
                    session.get(QuestionMetadataAssessment, question.current_knowledge_assessment_id)
                    if question.current_knowledge_assessment_id else None
                )
                if spec.metadata is None:
                    if assessment is not None or question.knowledge_review_status is not None:
                        session.execute(delete(QuestionMetadataAssessment).where(
                            QuestionMetadataAssessment.question_id == spec.question_id,
                        ))
                        question.current_knowledge_assessment_id = None
                        question.knowledge_review_status = None
                        question.knowledge_applicability = None
                        rebuilt += 1
                    continue
                expected = hashes[spec.question_id]
                if (
                    assessment is not None
                    and assessment.input_hash == expected
                    and question.knowledge_review_status == "confirmed"
                    and question.knowledge_applicability == "current"
                ):
                    continue
                session.execute(delete(QuestionMetadataAssessment).where(
                    QuestionMetadataAssessment.question_id == spec.question_id,
                ))
                question.current_knowledge_assessment_id = None
                question.knowledge_review_status = None
                question.knowledge_applicability = None
                session.flush()
                fresh = QuestionMetadataAssessment(
                    question_id=spec.question_id,
                    run_id=None,
                    parent_assessment_id=None,
                    source="manual",
                    question_version=question.version,
                    input_hash=expected,
                    knowledge_result={"entries": [
                        {
                            "stable_id": stable_id,
                            "category": "knowledge",
                            "role": role,
                            "course_scope": spec.metadata.course_scope,
                            **({"sub_question": sub_question} if sub_question is not None else {}),
                        }
                        for stable_id, role, sub_question in spec.metadata.entries
                    ]},
                    computed_result={"course_scope": spec.metadata.course_scope, "manual": True},
                    taxonomy_version_id=TAXONOMY_VERSION_ID,
                    taxonomy_content_hash=TAXONOMY_CONTENT_HASH,
                )
                session.add(fresh)
                session.flush()
                question.current_knowledge_assessment_id = fresh.id
                question.knowledge_review_status = "confirmed"
                question.knowledge_applicability = "current"
                rebuilt += 1
            session.flush()

    with engine.begin() as connection:
        _assert_connected_database(connection)
        with Session(bind=connection) as session:
            for spec in specs:
                session.execute(update(Question).where(
                    Question.id == spec.question_id,
                ).values(quality_status=spec.quality))
            session.flush()

    return {
        "restored_questions": str(restored),
        "recreated_questions": str(recreated),
        "restored_figures": str(figure_count),
        "metadata_rebuilt": str(rebuilt),
        "pool_mode": "full",
        "canonical_question_count": str(len(specs)),
    }


def _restore_figure(
    session: Session, storage_root: Path, question_id: UUID, position: int, figure: FigureSpec,
) -> None:
    """按固定 storage key 幂等恢复 PNG/File/Artifact/题图引用，避免重复或漂移。"""

    raw = _png_bytes(rgb=figure.rgb)
    digest = hashlib.sha256(raw).hexdigest()
    storage_key = f"e2e/{question_id.hex}-{position}.png"
    target = storage_root / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or target.read_bytes() != raw:
        target.write_bytes(raw)
    file_record = session.scalar(select(File).where(File.storage_key == storage_key))
    if file_record is None:
        file_record = File(
            storage_key=storage_key,
            original_filename=f"e2e-reference-{question_id.hex}-{position}.png",
            mime_type="image/png", size_bytes=len(raw), sha256=digest, file_type="artifact",
        )
        session.add(file_record)
        session.flush()
    else:
        if (file_record.size_bytes, file_record.sha256, file_record.mime_type) != (
            len(raw), digest, "image/png",
        ):
            file_record.size_bytes = len(raw)
            file_record.sha256 = digest
            file_record.mime_type = "image/png"
    version = f"e2e-{question_id.hex[-12:]}-v{position}"
    artifact = session.scalar(select(ProcessingArtifact).where(
        ProcessingArtifact.import_job_id == IMPORT_JOB_ID,
        ProcessingArtifact.artifact_type == "mineru_image",
        ProcessingArtifact.artifact_version == version,
    ))
    if artifact is None:
        artifact = ProcessingArtifact(
            import_job_id=IMPORT_JOB_ID, file_id=file_record.id,
            stage=ImportJobStage.mineru, artifact_type="mineru_image",
            artifact_version=version, checksum=digest, artifact_metadata=None,
        )
        session.add(artifact)
        session.flush()
    elif (artifact.file_id, artifact.checksum) != (file_record.id, digest):
        artifact.file_id = file_record.id
        artifact.checksum = digest
    reference = session.get(QuestionFigureReference, (question_id, position))
    path = f"images/e2e-reference-{question_id.hex}-{position}.png"
    if reference is None:
        session.add(QuestionFigureReference(
            question_id=question_id, position=position, artifact_id=artifact.id,
            path=path, role=figure.role, option_label=figure.option_label,
        ))
    else:
        reference.artifact_id = artifact.id
        reference.path = path
        reference.role = figure.role
        reference.option_label = figure.option_label
    session.flush()


def run_reference_only_gc(
    engine: Engine, storage_root: Path | str, *, now: datetime,
) -> dict[str, str]:
    """以超宽限期真实调用清理，验证仅有参考引用的快照不会被回收。"""

    require_seed_environment(engine, storage_root)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("GC now must be timezone-aware")

    async def _run() -> dict[str, str]:
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from app.services.paper_composer.cleanup import cleanup_expired

        async_engine = create_async_engine(_async_url(engine.url), poolclass=NullPool)
        try:
            async with async_sessionmaker(async_engine, expire_on_commit=False)() as db:
                counts = await cleanup_expired(db, now=now, storage_root=Path(storage_root))
                await db.commit()
                return {key: str(value) for key, value in counts.items()}
        finally:
            await async_engine.dispose()

    return asyncio.run(_run())


__all__ = [
    "DUPLICATE_FINGERPRINT",
    "E2E_DATABASE_NAME",
    "ELIGIBLE_IDS",
    "EXCLUDED_QUALITY_ID",
    "EXCLUDED_STAGE_ID",
    "EXCLUDED_SUBJECT_ID",
    "POOL_ENV",
    "POOL_MODES",
    "SELECTIVE_ONLY_ID",
    "PAPER_ID",
    "REQUIRED_ENTRY_ID",
    "SELECTIVE_ENTRY_ID",
    "TAXONOMY_VERSION_ID",
    "expected_counts",
    "require_seed_environment",
    "seed_difficulty_reference_e2e",
    "delete_seeded_source",
    "inspect_seeded_reference_pool",
    "reference_source_digest",
    "run_reference_only_gc",
    "seeded_specs",
    "update_seeded_source_stem",
]
