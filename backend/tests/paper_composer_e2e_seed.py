"""模块职责：为浏览器 E2E 专用库 questionbank_e2e 写入真实组卷种子。

只在显式开关 E2E_PAPER_COMPOSER=1、ENV=testing、连接与目标都是本机
questionbank_e2e、storage 位于真实临时目录（math-agent-e2e-*）时执行；
不导入 tests.conftest 等 questionbank_test 支架，不调用模型，不修改生产题。
种子包含四种题型的真实题目、两张纯图选项与一张解答图（两种真实来源引用）、
一份已发布高中数学知识目录，以及 confirmed/current 的题目知识证据，
使「生成 → 保存 → 列表 → 详情 → 删除来源后快照不变」的浏览器链路可断言。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import struct
import zlib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from tempfile import gettempdir
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.models.file import File
from app.models.import_batch import ImportBatch
from app.models.import_job import ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.models.paper import Paper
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

# 固定题目 ID：选择题指纹重复时保留 ID 最小者作代表，因此图题必须小于重复题。
CHOICE_FIGURE_ID = UUID("e2e00000-0000-4000-8000-000000000001")
CHOICE_DUPLICATE_ID = UUID("e2e00000-0000-4000-8000-000000000002")
CHOICE_SECOND_ID = UUID("e2e00000-0000-4000-8000-000000000003")
FILL_BLANK_ID = UUID("e2e00000-0000-4000-8000-000000000004")
SUBJECTIVE_ID = UUID("e2e00000-0000-4000-8000-000000000005")
PROOF_ID = UUID("e2e00000-0000-4000-8000-000000000006")

TAXONOMY_VERSION_ID = UUID("e2e00000-0000-4000-8000-000000000010")
QUADRATIC_ENTRY_ID = UUID("e2e00000-0000-4000-8000-000000000011")
EMPTY_ENTRY_ID = UUID("e2e00000-0000-4000-8000-000000000012")
SELECTIVE_ENTRY_ID = UUID("e2e00000-0000-4000-8000-000000000013")
METHOD_ENTRY_ID = UUID("e2e00000-0000-4000-8000-000000000014")
PITFALL_ENTRY_ID = UUID("e2e00000-0000-4000-8000-000000000015")

QUADRATIC_STABLE_ID = "e2e-kp-quadratic"
EMPTY_STABLE_ID = "e2e-kp-empty"
SELECTIVE_STABLE_ID = "e2e-kp-selective"
METHOD_STABLE_ID = "e2e-method-completing-square"
PITFALL_STABLE_ID = "e2e-pitfall-sign"

VERSION_KEY = "e2e-hs-math-2026"
E2E_SEED_USER_ID = UUID("00000000-0000-4000-8000-00000000e2e0")
COURSE_SCOPE = "hs_required"

_TITLE = "E2E 组卷种子题集"
_CHOICE_FIGURE_STEM = "E2E 选择题：二次函数 y=x²−4x+3 的图象的对称轴是（　）。"
_CHOICE_SECOND_STEM = "E2E 选择题：设集合 A={1,2,3}，B={2,3,4}，则 A∩B=（　）。"
_FILL_BLANK_STEM = "E2E 填空题：若 log₂ x = 3，则 x = ______。"
_SUBJECTIVE_STEM = (
    "E2E 解答题：某小组 5 名同学的身高（单位：cm）如下表。\n"
    "| 同学 | 甲 | 乙 | 丙 | 丁 | 戊 |\n"
    "| --- | --- | --- | --- | --- | --- |\n"
    "| 身高 | 170 | 172 | 168 | 175 | 165 |\n"
    "求这组数据的平均数与方差。"
)
_PROOF_STEM = "E2E 证明题：已知 a>0，b>0，且 a+b=1，求证：ab ≤ 1/4。"


def _digest(value: str) -> str:
    """返回固定 64 位十六进制摘要。"""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


CHOICE_FIGURE_FINGERPRINT = _digest("paper-composer-e2e-choice-figure")
CHOICE_SECOND_FINGERPRINT = _digest("paper-composer-e2e-choice-second")
FILL_BLANK_FINGERPRINT = _digest("paper-composer-e2e-fill-blank")
SUBJECTIVE_FINGERPRINT = _digest("paper-composer-e2e-subjective")
PROOF_FINGERPRINT = _digest("paper-composer-e2e-proof")

TAXONOMY_CONTENT_HASH = _digest("paper-composer-e2e-taxonomy-v1")
PUBLISHED_AT = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- #
# 纯函数护栏：不连接数据库即可验证。
# --------------------------------------------------------------------------- #
def require_seed_environment(sync_url: URL | str, storage_root: Path | str) -> Path:
    """校验种子执行环境；任何一项不满足都在连接数据库之前拒绝。"""

    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("Paper composer E2E seed requires ENV=testing")
    if (
        os.environ.get("E2E_PAPER_COMPOSER", "").strip() != "1"
    ):
        raise RuntimeError("Paper composer E2E seed requires E2E_PAPER_COMPOSER=1")
    _require_local_e2e_database(sync_url)
    return _require_temporary_storage_root(storage_root)


def _require_local_e2e_database(sync_url: URL | str) -> URL:
    """只接受本机 PostgreSQL 上的 questionbank_e2e。"""

    try:
        # 直接复用 URL 对象：str(URL) 会把密码渲染成 ***，再 make_url 会丢凭证。
        url = sync_url if isinstance(sync_url, URL) else make_url(sync_url)
    except Exception as exc:  # noqa: BLE001 - 非法 URL 一律视为配置错误
        raise RuntimeError(
            "Paper composer E2E seed requires a valid PostgreSQL URL"
        ) from exc
    if (
        url.get_backend_name() != "postgresql"
        or url.host not in LOCAL_DATABASE_HOSTS
        or url.database != E2E_DATABASE_NAME
    ):
        raise RuntimeError(
            "Paper composer E2E seed must target the local "
            f"{E2E_DATABASE_NAME} database"
        )
    return url


def _require_temporary_storage_root(storage_root: Path | str) -> Path:
    """只接受真实临时目录下、名为 math-agent-e2e-* 的 storage 根。"""

    candidate = Path(storage_root)
    if not candidate.is_absolute():
        raise RuntimeError("Paper composer E2E storage root must be an absolute path")
    resolved = candidate.resolve()
    if not resolved.name.startswith(STORAGE_ROOT_PREFIX):
        raise RuntimeError(
            f"Paper composer E2E storage root must be named {STORAGE_ROOT_PREFIX}*"
        )
    allowed_roots = {
        Path(gettempdir()).resolve(),
        *(root.resolve() for root in TEMPORARY_DIRECTORIES),
    }
    if not any(resolved == root or root in resolved.parents for root in allowed_roots):
        raise RuntimeError(
            "Paper composer E2E storage root must live inside the system temporary "
            "directory"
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


# --------------------------------------------------------------------------- #
# 真实种子写入。
# --------------------------------------------------------------------------- #
def seed_paper_composer_e2e(
    sync_url: URL | str, *, storage_root: Path | str
) -> dict[str, UUID]:
    """写入浏览器 E2E 所需的真实组卷种子并返回固定 ID 清单。"""

    resolved_root = require_seed_environment(sync_url, storage_root)
    # 保留原始凭证：str(URL) 会遮住密码，不能用来重建连接串。
    url = _require_local_e2e_database(sync_url)
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            _assert_connected_database(connection)
            with Session(bind=connection) as session:
                _insert_catalog(session)
                question_ids = _insert_questions(session, resolved_root)
        _attach_knowledge_evidence(url, question_ids)
    finally:
        engine.dispose()
    return {
        "choice_figure": CHOICE_FIGURE_ID,
        "choice_duplicate": CHOICE_DUPLICATE_ID,
        "choice_second": CHOICE_SECOND_ID,
        "fill_blank": FILL_BLANK_ID,
        "subjective": SUBJECTIVE_ID,
        "proof": PROOF_ID,
        "taxonomy_version": TAXONOMY_VERSION_ID,
        "entry_quadratic": QUADRATIC_ENTRY_ID,
        "entry_empty": EMPTY_ENTRY_ID,
        "entry_selective": SELECTIVE_ENTRY_ID,
    }


def _insert_catalog(session: Session) -> None:
    """写入一份已发布的高中数学目录（含方法/易错点负例条目）。"""

    version = MetadataTaxonomyVersion(
        id=TAXONOMY_VERSION_ID,
        version_key=VERSION_KEY,
        subject="math",
        title="E2E 高中数学知识目录",
        description="浏览器 E2E 专用的已发布高中数学目录。",
        status="published",
        course_scopes=[COURSE_SCOPE, "hs_required_plus_selective"],
        source_manifest={"source": "paper_composer_e2e_seed", "version": 1},
        content_hash=TAXONOMY_CONTENT_HASH,
        published_at=PUBLISHED_AT,
    )
    session.add(version)
    # 目录版本与条目之间只有裸外键、没有 ORM relationship，SQLAlchemy 2.0 的
    # UOW 不会据此排序，插入顺序取决于集合遍历，可能先插条目而触发外键错误；
    # 先显式落版本行再写条目。
    session.flush()
    session.add_all(
        [
            MetadataTaxonomyEntry(
                id=QUADRATIC_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=QUADRATIC_STABLE_ID,
                name="一元二次方程",
                category="knowledge",
                parent_stable_id=None,
                course_scope=COURSE_SCOPE,
                aliases=["二次函数", "对称轴"],
                source_refs=[{"source": "paper_composer_e2e_seed", "ref": "kp-1"}],
                description="二次函数与一元二次方程的基础知识。",
                sort_order=0,
            ),
            MetadataTaxonomyEntry(
                id=EMPTY_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=EMPTY_STABLE_ID,
                name="空知识点（E2E 无题）",
                category="knowledge",
                parent_stable_id=None,
                course_scope=COURSE_SCOPE,
                aliases=[],
                source_refs=[{"source": "paper_composer_e2e_seed", "ref": "kp-2"}],
                description="用于验证空结果；没有任何题目关联。",
                sort_order=1,
            ),
            MetadataTaxonomyEntry(
                id=SELECTIVE_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=SELECTIVE_STABLE_ID,
                name="选择性拓展（E2E）",
                category="knowledge",
                parent_stable_id=None,
                course_scope="hs_required_plus_selective",
                aliases=[],
                source_refs=[{"source": "paper_composer_e2e_seed", "ref": "kp-3"}],
                description="只属于选择性课程的知识点，不应被必修课程命中。",
                sort_order=2,
            ),
            MetadataTaxonomyEntry(
                id=METHOD_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=METHOD_STABLE_ID,
                name="配方法",
                category="method",
                parent_stable_id=None,
                course_scope=COURSE_SCOPE,
                aliases=[],
                source_refs=[{"source": "paper_composer_e2e_seed", "ref": "m-1"}],
                description="方法节点，不应进入知识树选项。",
                sort_order=3,
            ),
            MetadataTaxonomyEntry(
                id=PITFALL_ENTRY_ID,
                taxonomy_version_id=TAXONOMY_VERSION_ID,
                stable_id=PITFALL_STABLE_ID,
                name="符号易错",
                category="pitfall",
                parent_stable_id=None,
                course_scope=COURSE_SCOPE,
                aliases=[],
                source_refs=[{"source": "paper_composer_e2e_seed", "ref": "p-1"}],
                description="易错点节点，不应进入知识树选项。",
                sort_order=4,
            ),
        ]
    )


def _insert_questions(session: Session, storage_root: Path) -> tuple[UUID, ...]:
    """写入四种题型的真实题目，并为图题挂两种来源的题图。"""

    batch = ImportBatch(
        created_by=E2E_SEED_USER_ID,
        source="paper_composer_e2e_seed",
        input_payload={},
    )
    paper = Paper(
        paper_title=_TITLE,
        source_provider="paper_composer_e2e_seed",
        exam_year=2026,
        region="上海",
        exam_type="模拟",
    )
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    session.add(job)
    session.flush()

    session.add_all(
        [
            _question(
                CHOICE_FIGURE_ID,
                QuestionType.choice,
                _CHOICE_FIGURE_STEM,
                CHOICE_FIGURE_FINGERPRINT,
                options_json={
                    "A": "见图 A",
                    "B": "见图 B",
                    "C": "x=3",
                    "D": "x=4",
                },
                answer_text="B",
                solution_text="配方得 y=(x−2)²−1，所以图象的对称轴为 x=2。",
                formulas={"latex": ["y=x^2-4x+3", "y=(x-2)^2-1"]},
                created_by_job_id=job.id,
            ),
            _question(
                CHOICE_DUPLICATE_ID,
                QuestionType.choice,
                _CHOICE_FIGURE_STEM,
                CHOICE_FIGURE_FINGERPRINT,
                options_json={
                    "A": "见图 A",
                    "B": "见图 B",
                    "C": "x=3",
                    "D": "x=4",
                },
                answer_text="B",
                solution_text="配方得 y=(x−2)²−1，所以图象的对称轴为 x=2。",
                formulas={"latex": ["y=x^2-4x+3", "y=(x-2)^2-1"]},
                created_by_job_id=job.id,
            ),
            _question(
                CHOICE_SECOND_ID,
                QuestionType.choice,
                _CHOICE_SECOND_STEM,
                CHOICE_SECOND_FINGERPRINT,
                options_json={"A": "{2,3}", "B": "{1,4}", "C": "{1,2,3,4}", "D": "∅"},
                answer_text="A",
                solution_text="两个集合的公共元素是 2 和 3，所以 A∩B={2,3}。",
                created_by_job_id=job.id,
            ),
            _question(
                FILL_BLANK_ID,
                QuestionType.fill_blank,
                _FILL_BLANK_STEM,
                FILL_BLANK_FINGERPRINT,
                answer_text="8",
                solution_text="由对数的定义，2³=8，所以 x=8。",
                formulas={"latex": ["2^3=8"]},
                created_by_job_id=job.id,
            ),
            _question(
                SUBJECTIVE_ID,
                QuestionType.subjective,
                _SUBJECTIVE_STEM,
                SUBJECTIVE_FINGERPRINT,
                answer_text="平均数 170 cm，方差 11.6",
                solution_text=(
                    "平均数 = (170+172+168+175+165)/5 = 170；"
                    "方差 = ((0)²+(2)²+(−2)²+(5)²+(−5)²)/5 = 11.6。"
                ),
                formulas={"latex": ["\\bar{x}=170", "s^2=11.6"]},
                created_by_job_id=job.id,
            ),
            _question(
                PROOF_ID,
                QuestionType.proof,
                _PROOF_STEM,
                PROOF_FINGERPRINT,
                answer_text="证明略",
                solution_text=(
                    "由均值不等式，ab ≤ ((a+b)/2)² = 1/4，等号在 a=b=1/2 时成立。"
                ),
                created_by_job_id=job.id,
            ),
        ]
    )
    session.flush()

    _attach_figures(session, storage_root, job.id)
    return (
        CHOICE_FIGURE_ID,
        CHOICE_DUPLICATE_ID,
        CHOICE_SECOND_ID,
        FILL_BLANK_ID,
        SUBJECTIVE_ID,
        PROOF_ID,
    )


def _question(
    question_id: UUID,
    question_type: QuestionType,
    stem_text: str,
    fingerprint: str,
    *,
    options_json: dict[str, str] | None = None,
    answer_text: str | None = None,
    solution_text: str | None = None,
    formulas: dict[str, Any] | None = None,
    created_by_job_id: UUID | None = None,
) -> Question:
    """构造一道固定 ID 的高中数学 active 题目。"""

    return Question(
        id=question_id,
        question_type=question_type,
        stem_text=stem_text,
        options_json=options_json,
        answer_text=answer_text,
        solution_text=solution_text,
        formulas=formulas,
        figures=None,
        content_provenance={"provider": "paper_composer_e2e_seed", "page": 1},
        content_fingerprint=fingerprint,
        subject="math",
        stage="high_school",
        grade="grade_10",
        quality_status=QuestionQuality.active,
        created_by_job_id=created_by_job_id,
    )


def _attach_figures(session: Session, storage_root: Path, job_id: UUID) -> None:
    """为图题挂 A/B 纯图选项与解答图，分别使用两种真实来源引用。"""

    bundle_hash = _digest("paper-composer-e2e-bundle")
    question_key = "paper-composer-e2e-choice-figure"
    specs = (
        ("A", "stem", 0, "mineru_image", None),
        ("B", "stem", 1, "question_figure", "figure-option-b"),
        (None, "solution", 2, "mineru_image", None),
    )
    for option_label, role, position, artifact_type, figure_id in specs:
        raw = _png_bytes(rgb=(40 + position * 40, 90, 150))
        digest = hashlib.sha256(raw).hexdigest()
        storage_key = f"artifacts/{UUID(int=0xE2E00000000000000000000000001000 + position).hex}.png"
        target = storage_root / storage_key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        file_record = File(
            storage_key=storage_key,
            original_filename=f"e2e-{role}-{position}.png",
            mime_type="image/png",
            size_bytes=len(raw),
            sha256=digest,
            file_type="artifact",
        )
        session.add(file_record)
        session.flush()
        artifact = ProcessingArtifact(
            import_job_id=job_id,
            file_id=file_record.id,
            stage=(
                ImportJobStage.extracting_questions
                if artifact_type == "question_figure"
                else ImportJobStage.mineru
            ),
            artifact_type=artifact_type,
            artifact_version=f"e2e-v{position}",
            checksum=digest,
            artifact_metadata=(
                {
                    "question_key": question_key,
                    "figure_id": figure_id,
                    "source_part_id": f"p{position + 1:02d}",
                    "page_no": 1,
                    "rect": [0, 0, 10, 10],
                    "kind": "figure",
                    "source_sha256": digest,
                    "bundle_hash": bundle_hash,
                    "derived_from": "confirmed_part_png",
                }
                if artifact_type == "question_figure"
                else None
            ),
        )
        session.add(artifact)
        session.flush()
        session.add(
            QuestionFigureReference(
                question_id=CHOICE_FIGURE_ID,
                position=position,
                artifact_id=artifact.id,
                path=f"images/e2e-{role}-{position}.png",
                role=role,
                option_label=option_label,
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


def _attach_knowledge_evidence(url: URL, question_ids: Sequence[UUID]) -> None:
    """写入与真实快照摘要一致的 confirmed/current 人工知识证据。"""

    hashes = _snapshot_hashes(url, question_ids)
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            _assert_connected_database(connection)
            with Session(bind=connection) as session:
                for question_id in question_ids:
                    question = session.get(Question, question_id)
                    if question is None:
                        raise RuntimeError(
                            f"E2E seed question {question_id} disappeared before "
                            "knowledge evidence was attached"
                        )
                    assessment = QuestionMetadataAssessment(
                        question_id=question_id,
                        run_id=None,
                        parent_assessment_id=None,
                        source="manual",
                        question_version=question.version,
                        input_hash=hashes[question_id],
                        knowledge_result={
                            "entries": [
                                {
                                    "stable_id": QUADRATIC_STABLE_ID,
                                    "category": "knowledge",
                                    "role": "core",
                                    "course_scope": COURSE_SCOPE,
                                }
                            ]
                        },
                        computed_result={"course_scope": COURSE_SCOPE, "manual": True},
                        taxonomy_version_id=TAXONOMY_VERSION_ID,
                        taxonomy_content_hash=TAXONOMY_CONTENT_HASH,
                    )
                    session.add(assessment)
                    session.flush()
                    question.current_knowledge_assessment_id = assessment.id
                    question.knowledge_review_status = "confirmed"
                    question.knowledge_applicability = "current"
                session.flush()
    finally:
        engine.dispose()


def _snapshot_hashes(url: URL, question_ids: Sequence[UUID]) -> dict[UUID, str]:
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
                for question_id in question_ids:
                    question = await session.get(Question, question_id)
                    if question is None:
                        raise RuntimeError(
                            f"E2E seed question {question_id} disappeared before "
                            "its snapshot hash was computed"
                        )
                    hashes[question_id] = await current_snapshot_hash(
                        session, question, course_scope=COURSE_SCOPE
                    )
                return hashes
        finally:
            await async_engine.dispose()

    return asyncio.run(run())


__all__ = [
    "CHOICE_DUPLICATE_ID",
    "CHOICE_FIGURE_ID",
    "CHOICE_SECOND_ID",
    "EMPTY_STABLE_ID",
    "FILL_BLANK_ID",
    "PROOF_ID",
    "QUADRATIC_STABLE_ID",
    "SUBJECTIVE_ID",
    "TAXONOMY_CONTENT_HASH",
    "TAXONOMY_VERSION_ID",
    "VERSION_KEY",
    "require_seed_environment",
    "seed_paper_composer_e2e",
]
