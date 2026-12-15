"""Independent composer question snapshots: byte, hash and persistence contracts."""

from __future__ import annotations

import copy
import hashlib
import json
import runpy
import struct
import uuid
import zlib
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import (
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionFigureReference,
    QuestionType,
)
from app.services.composer_snapshots.capture import capture_question, current_source_hash
from app.services.composer_snapshots.storage import (
    check_paper_image_budget,
    copy_verified_image,
)
from app.services.composer_snapshots.types import (
    CapturedFigure,
    CapturedQuestion,
    CopiedImage,
)
from app.utils.errors import BusinessError
from tests.conftest import USER_ID, TestSessionLocal

MIB = 1024 * 1024
MAX_IMAGE_BYTES = 8 * MIB

PAYLOAD_KEYS = {
    "question_number",
    "question_type",
    "subject",
    "stage",
    "grade",
    "stem_text",
    "options_json",
    "answer_text",
    "solution_text",
    "notes_text",
    "formulas",
    "content_provenance",
    "figures",
    "metadata",
    "sources",
    "matching_basis",
}

MATCHING_BASIS = {"rule": "knowledge_or", "knowledge_ids": ["kp-1"]}


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _png(width: int = 1, height: int = 1, color: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    """Build a real, decodable 8-bit RGB PNG without third-party image libraries."""
    scanline = b"\x00" + bytes(color) * width
    raw = scanline * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _composer_models():
    from app.models import (
        ComposerResource,
        ComposerSnapshot,
        ComposerSnapshotFigure,
    )

    return ComposerSnapshot, ComposerResource, ComposerSnapshotFigure


@dataclass
class FigureSpec:
    artifact_type: str = "mineru_image"
    role: str | None = "stem"
    option_label: str | None = None
    mirror_role: str | None = "stem"
    mirror_option_label: str | None = None
    raw: bytes | None = None
    metadata: dict[str, Any] | None = None
    checksum: str | None = None
    declared_size: int | None = None
    storage_key: str | None = None
    write_file: bool = True


@dataclass
class Seed:
    question: Question
    paper: Paper
    job: ImportJob
    artifacts: list[ProcessingArtifact]
    files: list[File]
    refs: list[QuestionFigureReference]
    paths: list[Path]
    raws: list[bytes]
    root: Path


async def _seed(
    db,
    root: Path,
    specs: list[FigureSpec] | None = None,
    *,
    mirror: list[dict[str, Any]] | None = None,
    references: bool = True,
    options_json: dict[str, str] | None = None,
    paper_title: str = "2026 上海高考数学模拟卷",
) -> Seed:
    specs = specs or [FigureSpec()]
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title=paper_title,
        source_provider="local_upload",
        exam_year=2026,
        region="上海",
        exam_type="模拟",
    )
    db.add_all([batch, paper])
    await db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db.add(job)
    await db.flush()

    artifacts: list[ProcessingArtifact] = []
    files: list[File] = []
    paths: list[Path] = []
    raws: list[bytes] = []
    reference_specs: list[tuple[ProcessingArtifact, str]] = []
    mirror_entries: list[dict[str, Any]] = []
    for index, spec in enumerate(specs):
        raw = spec.raw if spec.raw is not None else _png()
        digest = _sha(raw)
        storage_key = spec.storage_key or f"artifacts/{uuid.uuid4().hex}.png"
        file_record = File(
            storage_key=storage_key,
            original_filename="figure.png",
            mime_type="image/png",
            size_bytes=spec.declared_size if spec.declared_size is not None else len(raw),
            sha256=digest,
            file_type="artifact",
        )
        db.add(file_record)
        await db.flush()
        metadata = spec.metadata
        if metadata is None and spec.artifact_type == "question_figure":
            metadata = {
                "derived_from": "confirmed_part_png",
                "source_part_id": f"part-{index}",
                "bundle_hash": "b" * 64,
                "question_key": f"question-{index}",
            }
        artifact = ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_record.id,
            stage=ImportJobStage.mineru,
            artifact_type=spec.artifact_type,
            artifact_version=f"v-{uuid.uuid4().hex}",
            checksum=spec.checksum if spec.checksum is not None else digest,
            artifact_metadata=metadata,
        )
        db.add(artifact)
        await db.flush()
        path = root / storage_key
        if spec.write_file:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        files.append(file_record)
        artifacts.append(artifact)
        paths.append(path)
        raws.append(raw)
        reference_path = f"images/{uuid.uuid4().hex}.png"
        reference_specs.append((artifact, reference_path))
        mirror_entries.append(
            {
                "artifact_id": str(artifact.id),
                "path": reference_path,
                "role": spec.mirror_role,
                "option_label": spec.mirror_option_label,
            }
        )

    question = Question(
        question_type=QuestionType.choice,
        stem_text="已知函数 f(x)=x^2，求 f(1) 的值。",
        options_json=options_json if options_json is not None else {"A": "1", "B": "2"},
        answer_text="1",
        solution_text="代入得 1。",
        notes_text="基础题",
        formulas={"inline": ["x^2"]},
        content_provenance={"provider": "local_upload", "page": 3},
        content_fingerprint="a" * 64,
        subject="math",
        stage="高中",
        grade="高一",
        knowledge_points=[{"name": "函数"}],
        difficulty_score=2,
        difficulty_label="easy",
        figures=mirror if mirror is not None else mirror_entries,
        created_by_job_id=job.id,
    )
    db.add(question)
    await db.flush()
    db.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            question_no="1",
        )
    )
    refs: list[QuestionFigureReference] = []
    if references:
        for position, (artifact, reference_path) in enumerate(reference_specs):
            spec = specs[position]
            refs.append(
                QuestionFigureReference(
                    question_id=question.id,
                    position=position,
                    artifact_id=artifact.id,
                    path=reference_path,
                    role=spec.role,
                    option_label=spec.option_label,
                )
            )
        db.add_all(refs)
    await db.flush()
    return Seed(
        question=question,
        paper=paper,
        job=job,
        artifacts=artifacts,
        files=files,
        refs=refs,
        paths=paths,
        raws=raws,
        root=root,
    )


async def _capture(seed: Seed, db, *, matching_basis: dict[str, Any] | None = None):
    return await capture_question(
        db,
        seed.question,
        matching_basis=dict(matching_basis or MATCHING_BASIS),
        storage_root=seed.root,
    )


@pytest.fixture
def storage_root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    return root


# ---------------------------------------------------------------------------
# Byte-level copy contract
# ---------------------------------------------------------------------------


def test_copy_verified_image_writes_identical_bytes_under_composer_namespace(tmp_path):
    raw = _png()
    digest = _sha(raw)

    copied = copy_verified_image(
        raw=raw,
        expected_sha256=digest,
        expected_size=len(raw),
        mime_type="image/png",
        storage_root=tmp_path,
    )

    assert isinstance(copied, CopiedImage)
    assert isinstance(copied.id, uuid.UUID)
    assert copied.mime_type == "image/png"
    assert copied.size_bytes == len(raw)
    assert copied.sha256 == digest
    assert copied.storage_key.startswith("composer/")
    stored = tmp_path / copied.storage_key
    assert stored.is_file()
    assert stored.read_bytes() == raw


def test_copy_verified_image_uses_distinct_server_generated_keys(tmp_path):
    raw = _png()
    digest = _sha(raw)
    kwargs = {
        "raw": raw,
        "expected_sha256": digest,
        "expected_size": len(raw),
        "mime_type": "image/png",
        "storage_root": tmp_path,
    }

    first = copy_verified_image(**kwargs)
    second = copy_verified_image(**kwargs)

    assert first.id != second.id
    assert first.storage_key != second.storage_key
    assert (tmp_path / first.storage_key).read_bytes() == raw
    assert (tmp_path / second.storage_key).read_bytes() == raw


def test_copy_rejects_declared_size_mismatch_without_writing(tmp_path):
    raw = _png()
    digest = _sha(raw)

    with pytest.raises(BusinessError):
        copy_verified_image(
            raw=raw,
            expected_sha256=digest,
            expected_size=len(raw) + 1,
            mime_type="image/png",
            storage_root=tmp_path,
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("declared_size", [True, 1.5, "8", -1], ids=["bool", "float", "str", "negative"])
def test_copy_rejects_non_integer_or_negative_declared_size(tmp_path, declared_size):
    raw = _png()

    with pytest.raises(BusinessError):
        copy_verified_image(
            raw=raw,
            expected_sha256=_sha(raw),
            expected_size=declared_size,
            mime_type="image/png",
            storage_root=tmp_path,
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "expected_sha256",
    ["A" * 64, "a" * 63, "g" * 64, "", None],
    ids=["uppercase", "too-short", "non-hex", "empty", "none"],
)
def test_copy_rejects_invalid_sha256(tmp_path, expected_sha256):
    raw = _png()

    with pytest.raises(BusinessError):
        copy_verified_image(
            raw=raw,
            expected_sha256=expected_sha256,
            expected_size=len(raw),
            mime_type="image/png",
            storage_root=tmp_path,
        )

    assert list(tmp_path.iterdir()) == []


def test_copy_rejects_bytes_over_eight_mib(tmp_path):
    raw = _png() + b"\x00" * MAX_IMAGE_BYTES

    with pytest.raises(BusinessError):
        copy_verified_image(
            raw=raw,
            expected_sha256=_sha(raw),
            expected_size=len(raw),
            mime_type="image/png",
            storage_root=tmp_path,
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("raw", "mime_type"),
    [
        (b"not-an-image", "image/png"),
        (_png(), "image/jpeg"),
        (b"%PDF-1.4\n%fake", "application/pdf"),
    ],
    ids=["corrupt-png", "mime-mismatch", "non-image-mime"],
)
def test_copy_rejects_corrupt_or_mismatched_images(tmp_path, raw, mime_type):
    with pytest.raises(BusinessError):
        copy_verified_image(
            raw=raw,
            expected_sha256=_sha(raw),
            expected_size=len(raw),
            mime_type=mime_type,
            storage_root=tmp_path,
        )

    assert list(tmp_path.iterdir()) == []


def test_copy_rejects_unwritable_storage_root_without_leaking_path(tmp_path):
    blocker = tmp_path / "storage"
    blocker.write_bytes(b"")
    raw = _png()

    with pytest.raises(BusinessError) as excinfo:
        copy_verified_image(
            raw=raw,
            expected_sha256=_sha(raw),
            expected_size=len(raw),
            mime_type="image/png",
            storage_root=blocker,
        )

    assert str(blocker) not in str(excinfo.value)


# ---------------------------------------------------------------------------
# Capture contract
# ---------------------------------------------------------------------------


async def test_capture_freezes_payload_rows_and_bytes(db_session, storage_root):
    Snapshot, Resource, SnapshotFigure = _composer_models()
    seed = await _seed(db_session, storage_root)

    captured = await _capture(seed, db_session)

    assert isinstance(captured, CapturedQuestion)
    assert captured.source_question_id == seed.question.id
    assert captured.source_version == seed.question.version
    assert captured.source_hash == captured.source_hash.lower()
    assert len(captured.source_hash) == 64

    payload = captured.payload
    assert set(payload) == PAYLOAD_KEYS
    assert payload["question_number"] == seed.question.question_number
    assert payload["question_type"] == "choice"
    assert payload["subject"] == "math"
    assert payload["stage"] == "高中"
    assert payload["grade"] == "高一"
    assert payload["stem_text"] == seed.question.stem_text
    assert payload["options_json"] == {"A": "1", "B": "2"}
    assert payload["answer_text"] == "1"
    assert payload["solution_text"] == "代入得 1。"
    assert payload["notes_text"] == "基础题"
    assert payload["formulas"] == {"inline": ["x^2"]}
    assert payload["content_provenance"] == {"provider": "local_upload", "page": 3}
    assert payload["matching_basis"] == MATCHING_BASIS
    assert isinstance(payload["metadata"], dict)
    assert payload["sources"]
    assert seed.paper.paper_title in json.dumps(payload["sources"], ensure_ascii=False)

    assert len(captured.figures) == 1
    figure = captured.figures[0]
    assert isinstance(figure, CapturedFigure)
    assert figure.position == 0
    assert figure.role == "stem"
    assert figure.option_label is None
    assert figure.mime_type == "image/png"
    assert figure.size_bytes == len(seed.raws[0])
    assert figure.sha256 == _sha(seed.raws[0])
    assert payload["figures"] == [
        {
            "artifact_id": str(figure.id),
            "path": "题图 1",
            "role": "stem",
            "option_label": None,
        }
    ]

    row = await db_session.get(Snapshot, captured.snapshot_id)
    assert row is not None
    assert row.source_question_id == seed.question.id
    assert row.source_version == seed.question.version
    assert row.schema_version == 1
    assert row.source_hash == captured.source_hash
    assert json.dumps(row.payload, sort_keys=True) == json.dumps(payload, sort_keys=True)

    resource = await db_session.get(Resource, figure.id)
    assert resource is not None
    assert resource.storage_key == figure.storage_key
    assert resource.sha256 == figure.sha256
    assert resource.size_bytes == figure.size_bytes
    assert resource.mime_type == "image/png"
    assert (storage_root / resource.storage_key).read_bytes() == seed.raws[0]

    figure_rows = (
        await db_session.scalars(
            select(SnapshotFigure)
            .where(SnapshotFigure.snapshot_id == captured.snapshot_id)
            .order_by(SnapshotFigure.position)
        )
    ).all()
    assert [item.position for item in figure_rows] == [0]
    assert figure_rows[0].resource_id == figure.id
    assert figure_rows[0].role == "stem"
    assert figure_rows[0].option_label is None


@pytest.mark.parametrize(
    "derived_from", ["confirmed_part_png", "zjw_content_asset"]
)
async def test_capture_accepts_verified_question_figure_sources(
    db_session, storage_root, derived_from
):
    spec = FigureSpec(
        artifact_type="question_figure",
        metadata={
            "derived_from": derived_from,
            "source_part_id": "part-1",
            "bundle_hash": "b" * 64,
            "question_key": "question-1",
        },
    )
    seed = await _seed(db_session, storage_root, [spec])

    captured = await _capture(seed, db_session)

    assert captured.figures[0].sha256 == _sha(seed.raws[0])
    assert captured.figures[0].size_bytes == len(seed.raws[0])
    assert captured.payload["figures"][0]["artifact_id"] == str(captured.figures[0].id)


async def test_capture_preserves_option_figure_order_and_labels(db_session, storage_root):
    specs = [
        FigureSpec(
            role="stem",
            option_label="A",
            mirror_role="stem",
            mirror_option_label="A",
            raw=_png(color=(255, 0, 0)),
        ),
        FigureSpec(
            role="stem",
            option_label="B",
            mirror_role="stem",
            mirror_option_label="B",
            raw=_png(color=(0, 0, 255)),
        ),
    ]
    seed = await _seed(
        db_session,
        storage_root,
        specs,
        options_json={"A": "题图A", "B": "题图B"},
    )

    captured = await _capture(seed, db_session)

    assert [figure.position for figure in captured.figures] == [0, 1]
    assert [figure.option_label for figure in captured.figures] == ["A", "B"]
    assert [entry["path"] for entry in captured.payload["figures"]] == ["题图 1", "题图 2"]
    assert [entry["option_label"] for entry in captured.payload["figures"]] == ["A", "B"]
    assert [entry["artifact_id"] for entry in captured.payload["figures"]] == [
        str(figure.id) for figure in captured.figures
    ]
    assert captured.payload["options_json"] == {"A": "题图A", "B": "题图B"}
    assert seed.raws[0] != seed.raws[1]


async def test_capture_keeps_unknown_role_as_explicit_null(db_session, storage_root):
    spec = FigureSpec(role=None, option_label=None, mirror_role=None, mirror_option_label=None)
    seed = await _seed(db_session, storage_root, [spec])

    captured = await _capture(seed, db_session)

    assert captured.figures[0].role is None
    entry = captured.payload["figures"][0]
    assert set(entry) == {"artifact_id", "path", "role", "option_label"}
    assert entry["role"] is None
    assert entry["option_label"] is None


async def test_capture_keeps_duplicate_option_labels_without_dedup(db_session, storage_root):
    specs = [
        FigureSpec(role="stem", option_label="A", mirror_role="stem", mirror_option_label="A"),
        FigureSpec(role="stem", option_label="A", mirror_role="stem", mirror_option_label="A"),
    ]
    seed = await _seed(db_session, storage_root, specs)

    captured = await _capture(seed, db_session)

    assert len(captured.figures) == 2
    assert [figure.option_label for figure in captured.figures] == ["A", "A"]
    assert captured.figures[0].id != captured.figures[1].id


@pytest.mark.parametrize(
    "case",
    ["mirror-extra-entry", "identity", "path", "role", "label", "missing-reference"],
)
async def test_capture_rejects_mirror_conflicts(db_session, storage_root, case):
    if case == "label":
        spec = FigureSpec(
            role="stem", option_label="A", mirror_role="stem", mirror_option_label="B"
        )
        seed = await _seed(db_session, storage_root, [spec])
    else:
        seed = await _seed(db_session, storage_root)
    if case == "missing-reference":
        for ref in seed.refs:
            await db_session.delete(ref)
        await db_session.flush()
    elif case != "label":
        mirror = copy.deepcopy(seed.question.figures)
        if case == "mirror-extra-entry":
            mirror.append(
                {
                    "artifact_id": str(uuid.uuid4()),
                    "path": "images/extra.png",
                    "role": "stem",
                    "option_label": None,
                }
            )
        elif case == "identity":
            mirror[0]["artifact_id"] = str(uuid.uuid4())
        elif case == "path":
            mirror[0]["path"] = "images/other.png"
        elif case == "role":
            mirror[0]["role"] = "solution"
        seed.question.figures = mirror
        await db_session.flush()

    with pytest.raises(BusinessError):
        await _capture(seed, db_session)


@pytest.mark.parametrize("case", ["parent-escape", "absolute", "outside-symlink"])
async def test_capture_rejects_source_paths_outside_storage_root(
    db_session, storage_root, tmp_path, case
):
    outside = tmp_path / "outside.png"
    outside.write_bytes(_png())
    if case == "parent-escape":
        specs = [FigureSpec(storage_key="../escape.png")]
    elif case == "absolute":
        specs = [FigureSpec(storage_key=str(outside))]
    else:
        link = storage_root / "artifacts" / "link.png"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(outside)
        specs = [FigureSpec(storage_key="artifacts/link.png", write_file=False)]
    seed = await _seed(db_session, storage_root, specs)

    with pytest.raises(BusinessError):
        await _capture(seed, db_session)


@pytest.mark.parametrize(
    "case",
    ["checksum", "file-sha", "size", "mime", "corrupt", "missing-file"],
)
async def test_capture_rejects_invalid_mineru_images(db_session, storage_root, case):
    seed = await _seed(db_session, storage_root)
    artifact = seed.artifacts[0]
    file_record = seed.files[0]
    path = seed.paths[0]
    if case == "checksum":
        artifact.checksum = "0" * 64
    elif case == "file-sha":
        file_record.sha256 = "0" * 64
    elif case == "size":
        file_record.size_bytes = len(seed.raws[0]) + 1
    elif case == "mime":
        file_record.mime_type = "image/jpeg"
    elif case == "corrupt":
        corrupt = b"not-an-image"
        path.write_bytes(corrupt)
        digest = _sha(corrupt)
        file_record.sha256 = digest
        file_record.size_bytes = len(corrupt)
        artifact.checksum = digest
    else:
        path.unlink()
    await db_session.flush()

    with pytest.raises(BusinessError):
        await _capture(seed, db_session)


@pytest.mark.parametrize(
    "case",
    ["derived-from", "source-part-id", "bundle-hash", "question-key", "checksum"],
)
async def test_capture_rejects_invalid_question_figure_sources(
    db_session, storage_root, case
):
    metadata: dict[str, Any] = {
        "derived_from": "confirmed_part_png",
        "source_part_id": "part-1",
        "bundle_hash": "b" * 64,
        "question_key": "question-1",
    }
    spec = FigureSpec(artifact_type="question_figure", metadata=metadata)
    seed = await _seed(db_session, storage_root, [spec])
    if case == "derived-from":
        seed.artifacts[0].artifact_metadata = {**metadata, "derived_from": "raw_crop"}
    elif case == "source-part-id":
        seed.artifacts[0].artifact_metadata = {**metadata, "source_part_id": ""}
    elif case == "bundle-hash":
        seed.artifacts[0].artifact_metadata = {**metadata, "bundle_hash": None}
    elif case == "question-key":
        seed.artifacts[0].artifact_metadata = {
            key: value for key, value in metadata.items() if key != "question_key"
        }
    else:
        seed.artifacts[0].checksum = "0" * 64
    await db_session.flush()

    with pytest.raises(BusinessError):
        await _capture(seed, db_session)


async def test_capture_rejects_source_image_over_eight_mib(db_session, storage_root):
    oversized = _png() + b"\x00" * MAX_IMAGE_BYTES
    seed = await _seed(db_session, storage_root, [FigureSpec(raw=oversized)])

    with pytest.raises(BusinessError):
        await _capture(seed, db_session)


async def test_capture_only_flushes_and_rolls_back_cleanly(db_session, storage_root):
    Snapshot, Resource, _ = _composer_models()
    seed = await _seed(db_session, storage_root)
    before = await db_session.scalar(select(func.count()).select_from(Snapshot))

    captured = await _capture(seed, db_session)

    after = await db_session.scalar(select(func.count()).select_from(Snapshot))
    assert after == before + 1
    assert await db_session.get(Snapshot, captured.snapshot_id) is not None

    await db_session.rollback()

    async with TestSessionLocal() as fresh:
        assert await fresh.get(Snapshot, captured.snapshot_id) is None
        for figure in captured.figures:
            assert await fresh.get(Resource, figure.id) is None


async def test_capture_keeps_source_version_and_is_stable_across_captures(
    db_session, storage_root
):
    seed = await _seed(db_session, storage_root)
    version = seed.question.version

    first = await _capture(seed, db_session)
    second = await _capture(seed, db_session)

    assert seed.question.version == version
    assert first.source_version == second.source_version == version
    assert first.source_hash == second.source_hash
    assert first.snapshot_id != second.snapshot_id
    assert [figure.id for figure in first.figures] != [figure.id for figure in second.figures]
    assert (
        first.payload["figures"][0]["artifact_id"]
        != second.payload["figures"][0]["artifact_id"]
    )


async def test_current_source_hash_matches_capture_without_side_effects(
    db_session, storage_root
):
    Snapshot, Resource, _ = _composer_models()
    seed = await _seed(db_session, storage_root)
    files_before = sorted(path for path in storage_root.rglob("*") if path.is_file())
    snapshots_before = await db_session.scalar(
        select(func.count()).select_from(Snapshot)
    )
    resources_before = await db_session.scalar(
        select(func.count()).select_from(Resource)
    )

    digest = await current_source_hash(
        db_session, seed.question, matching_basis=dict(MATCHING_BASIS)
    )

    files_after = sorted(path for path in storage_root.rglob("*") if path.is_file())
    assert files_after == files_before
    assert (
        await db_session.scalar(select(func.count()).select_from(Snapshot))
        == snapshots_before
    )
    assert (
        await db_session.scalar(select(func.count()).select_from(Resource))
        == resources_before
    )
    captured = await _capture(seed, db_session)
    assert captured.source_hash == digest


async def test_source_hash_tracks_every_source_change(db_session, storage_root):
    seed = await _seed(db_session, storage_root)
    seed.question.figures = None
    await db_session.flush()
    question = seed.question

    async def current() -> str:
        return await current_source_hash(
            db_session, question, matching_basis=dict(MATCHING_BASIS)
        )

    baseline = await current()
    mutations = [
        ("answer", lambda: setattr(question, "answer_text", "2")),
        ("solution", lambda: setattr(question, "solution_text", "另一种解法。")),
        ("notes", lambda: setattr(question, "notes_text", "拓展题")),
        ("formulas", lambda: setattr(question, "formulas", {"inline": ["x^3"]})),
        ("type", lambda: setattr(question, "question_type", QuestionType.fill_blank)),
        ("subject", lambda: setattr(question, "subject", "physics")),
        ("stage", lambda: setattr(question, "stage", "初中")),
        ("grade", lambda: setattr(question, "grade", "初二")),
        (
            "provenance",
            lambda: setattr(question, "content_provenance", {"provider": "zjw", "page": 9}),
        ),
        (
            "knowledge",
            lambda: setattr(question, "knowledge_points", [{"name": "导数"}]),
        ),
        ("difficulty", lambda: setattr(question, "difficulty_label", "hard")),
        ("paper", lambda: setattr(seed.paper, "paper_title", "另一份试卷")),
        ("figure-label", lambda: setattr(seed.refs[0], "option_label", "B")),
        (
            "figure-role",
            lambda: (
                setattr(seed.refs[0], "role", "solution"),
                setattr(seed.refs[0], "option_label", None),
            ),
        ),
    ]
    for name, mutate in mutations:
        mutate()
        await db_session.flush()
        updated = await current()
        assert updated != baseline, name
        baseline = updated

    other_basis = {**MATCHING_BASIS, "knowledge_ids": ["kp-2"]}
    assert (
        await current_source_hash(
            db_session, question, matching_basis=other_basis
        )
        != baseline
    )

    new_raw = _png(color=(0, 255, 0))
    seed.paths[0].write_bytes(new_raw)
    seed.files[0].sha256 = _sha(new_raw)
    seed.files[0].size_bytes = len(new_raw)
    seed.artifacts[0].checksum = _sha(new_raw)
    await db_session.flush()
    assert await current() != baseline


async def test_payload_excludes_paths_storage_keys_and_credentials(
    db_session, storage_root
):
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    serialized = json.dumps(captured.payload, ensure_ascii=False, sort_keys=True)

    assert str(storage_root) not in serialized
    assert seed.files[0].storage_key not in serialized
    lowered = serialized.lower()
    for banned in ("api_key", "password", "secret", "computed_result", "model_snapshot"):
        assert banned not in lowered
    for entry in captured.payload["figures"]:
        assert set(entry) == {"artifact_id", "path", "role", "option_label"}
        assert "storage_key" not in entry


async def test_payload_is_a_deep_freeze_of_the_question(db_session, storage_root):
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    frozen = json.loads(json.dumps(captured.payload))

    seed.question.answer_text = "changed after capture"
    seed.question.stem_text = "changed stem"
    await db_session.flush()

    assert json.dumps(captured.payload, sort_keys=True) == json.dumps(frozen, sort_keys=True)
    assert captured.payload["answer_text"] == "1"


# ---------------------------------------------------------------------------
# Persistence and relational contract
# ---------------------------------------------------------------------------


async def test_snapshot_survives_source_question_and_file_deletion(
    clean_business_tables, db_session, storage_root
):
    Snapshot, Resource, SnapshotFigure = _composer_models()
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    await db_session.commit()
    raw = seed.raws[0]
    source_path = seed.paths[0]
    snapshot_id = captured.snapshot_id

    await db_session.execute(
        delete(PaperQuestion).where(PaperQuestion.question_id == seed.question.id)
    )
    await db_session.delete(seed.question)
    await db_session.flush()
    for artifact in seed.artifacts:
        await db_session.delete(artifact)
    await db_session.flush()
    for file_record in seed.files:
        await db_session.delete(file_record)
    await db_session.commit()
    source_path.unlink(missing_ok=True)

    async with TestSessionLocal() as fresh:
        row = await fresh.get(Snapshot, snapshot_id)
        assert row is not None
        assert json.dumps(row.payload, sort_keys=True) == json.dumps(captured.payload, sort_keys=True)
        figure_rows = (
            await fresh.scalars(
                select(SnapshotFigure)
                .where(SnapshotFigure.snapshot_id == snapshot_id)
                .order_by(SnapshotFigure.position)
            )
        ).all()
        assert len(figure_rows) == 1
        resource = await fresh.get(Resource, figure_rows[0].resource_id)
        assert resource is not None
        assert (storage_root / resource.storage_key).read_bytes() == raw


async def test_resource_delete_is_restricted_while_referenced(db_session, storage_root):
    _, Resource, _ = _composer_models()
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    resource = await db_session.get(Resource, captured.figures[0].id)
    assert resource is not None

    with pytest.raises(IntegrityError):
        await db_session.delete(resource)
        await db_session.flush()

    await db_session.rollback()


async def test_snapshot_delete_cascades_figure_rows(
    clean_business_tables, db_session, storage_root
):
    Snapshot, _, SnapshotFigure = _composer_models()
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    await db_session.commit()

    snapshot = await db_session.get(Snapshot, captured.snapshot_id)
    await db_session.delete(snapshot)
    await db_session.commit()

    async with TestSessionLocal() as fresh:
        remaining = await fresh.scalar(
            select(func.count())
            .select_from(SnapshotFigure)
            .where(SnapshotFigure.snapshot_id == captured.snapshot_id)
        )
        assert remaining == 0


async def test_snapshot_figure_position_is_unique_per_snapshot(
    db_session, storage_root
):
    Snapshot, _, SnapshotFigure = _composer_models()
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    db_session.add(
        SnapshotFigure(
            snapshot_id=captured.snapshot_id,
            position=0,
            resource_id=captured.figures[0].id,
            role="stem",
            option_label=None,
        )
    )

    with pytest.raises(IntegrityError):
        await db_session.flush()

    await db_session.rollback()


async def test_composer_resource_storage_key_is_unique(db_session, storage_root):
    _, Resource, _ = _composer_models()
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)
    db_session.add(
        Resource(
            storage_key=captured.figures[0].storage_key,
            sha256="0" * 64,
            mime_type="image/png",
            size_bytes=1,
        )
    )

    with pytest.raises(IntegrityError):
        await db_session.flush()

    await db_session.rollback()


@pytest.mark.parametrize(
    ("position", "kwargs"),
    [
        (1, {"role": "answer", "option_label": None}),
        (2, {"role": "solution", "option_label": "A"}),
        (3, {"role": "stem", "option_label": "I"}),
        (-1, {"role": None, "option_label": None}),
    ],
    ids=["bad-role", "label-requires-stem", "bad-label", "negative-position"],
)
async def test_snapshot_figure_check_constraints(db_session, storage_root, position, kwargs):
    _, _, SnapshotFigure = _composer_models()
    seed = await _seed(db_session, storage_root)
    captured = await _capture(seed, db_session)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                SnapshotFigure(
                    snapshot_id=captured.snapshot_id,
                    position=position,
                    resource_id=captured.figures[0].id,
                    **kwargs,
                )
            )
            await db_session.flush()


async def test_composer_resource_rejects_negative_size(db_session):
    _, Resource, _ = _composer_models()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Resource(
                    storage_key=f"composer/negative-{uuid.uuid4().hex}.png",
                    sha256="0" * 64,
                    mime_type="image/png",
                    size_bytes=-1,
                )
            )
            await db_session.flush()


def test_snapshot_models_have_no_source_foreign_keys():
    Snapshot, Resource, SnapshotFigure = _composer_models()

    assert Snapshot.__table__.c.source_question_id.foreign_keys == set()
    assert not Resource.__table__.foreign_keys
    figure_table = SnapshotFigure.__table__
    snapshot_fk = next(iter(figure_table.c.snapshot_id.foreign_keys))
    resource_fk = next(iter(figure_table.c.resource_id.foreign_keys))
    assert snapshot_fk.ondelete == "CASCADE"
    assert resource_fk.ondelete == "RESTRICT"


def test_composer_models_are_registered_in_models_package():
    import app.models as models

    for name in ("ComposerSnapshot", "ComposerResource", "ComposerSnapshotFigure"):
        assert hasattr(models, name)


def test_migration_0048_revision_chain():
    migration = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0048_paper_composer.py"
    )
    assert migration.is_file()
    namespace = runpy.run_path(str(migration))
    assert namespace["revision"] == "0048_paper_composer"
    assert namespace["down_revision"] == "0047_question_processing"


def test_snapshot_value_types_are_frozen(tmp_path):
    raw = _png()
    copied = copy_verified_image(
        raw=raw,
        expected_sha256=_sha(raw),
        expected_size=len(raw),
        mime_type="image/png",
        storage_root=tmp_path,
    )
    with pytest.raises(FrozenInstanceError):
        copied.sha256 = "0" * 64

    captured = CapturedQuestion(
        snapshot_id=uuid.uuid4(),
        source_question_id=uuid.uuid4(),
        source_version=1,
        source_hash="a" * 64,
        payload={},
        figures=(),
    )
    with pytest.raises(FrozenInstanceError):
        captured.payload = {}
    assert isinstance(captured.figures, tuple)
    assert isinstance(captured.payload, dict)


# ---------------------------------------------------------------------------
# Paper image budget, storage namespace and mirror completion
# ---------------------------------------------------------------------------


def test_paper_image_budget_accepts_zero_and_exact_limit():
    check_paper_image_budget(0)
    check_paper_image_budget(128 * MIB)


def test_paper_image_budget_rejects_one_byte_over_limit():
    with pytest.raises(BusinessError):
        check_paper_image_budget(128 * MIB + 1)


@pytest.mark.parametrize(
    "total_bytes",
    [True, False, 1.5, "0", None, -1],
    ids=["true", "false", "float", "str", "none", "negative"],
)
def test_paper_image_budget_rejects_invalid_totals(total_bytes):
    with pytest.raises(BusinessError):
        check_paper_image_budget(total_bytes)


def test_copy_rejects_symlinked_composer_namespace(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "storage"
    root.mkdir()
    (root / "composer").symlink_to(outside, target_is_directory=True)
    raw = _png()

    with pytest.raises(BusinessError):
        copy_verified_image(
            raw=raw,
            expected_sha256=_sha(raw),
            expected_size=len(raw),
            mime_type="image/png",
            storage_root=root,
        )

    assert list(outside.iterdir()) == []


async def test_capture_rejects_explicit_empty_mirror_when_references_exist(
    db_session, storage_root
):
    seed = await _seed(db_session, storage_root)
    seed.question.figures = []
    await db_session.flush()

    with pytest.raises(BusinessError):
        await _capture(seed, db_session)


async def test_capture_uses_mirror_to_fill_missing_role_and_label(
    db_session, storage_root
):
    spec = FigureSpec(
        role=None, option_label=None, mirror_role="stem", mirror_option_label="A"
    )
    seed = await _seed(db_session, storage_root, [spec])

    captured = await _capture(seed, db_session)

    figure = captured.figures[0]
    assert figure.role == "stem"
    assert figure.option_label == "A"
    assert captured.payload["figures"][0]["role"] == "stem"
    assert captured.payload["figures"][0]["option_label"] == "A"
