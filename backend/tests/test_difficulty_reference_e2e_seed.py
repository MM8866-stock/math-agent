"""无数据库单测：参考批次 E2E 种子的环境护栏、真实候选构成与独立统计。

本文件只验证纯函数与声明式种子数据；不建立连接、不启动服务、不写
questionbank_test 或 questionbank_e2e。pytest 会按仓库约定导入
tests/conftest.py，但不会执行其数据库 fixture。
"""

from __future__ import annotations

import ast
import struct
import uuid
from collections import Counter
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url

from app.services.difficulty_calibration.projection import project_blind_question
from tests.difficulty_reference_e2e_probe import _aging_flags, _fingerprint
from tests.difficulty_reference_e2e_seed import (
    DUPLICATE_FINGERPRINT,
    MODEL_ONLY_SENTINEL,
    SOURCE_ONLY_SENTINEL,
    ELIGIBLE_IDS,
    EXCLUDED_QUALITY_ID,
    EXCLUDED_STAGE_ID,
    EXCLUDED_SUBJECT_ID,
    POOL_ENV,
    SELECTIVE_ONLY_ID,
    _build_specs,
    _eligible_specs,
    _excluded_specs,
    _png_bytes,
    _pool_mode,
    _result_payload,
    _selected_specs,
    expected_counts,
    delete_seeded_source,
    inspect_seeded_reference_pool,
    restore_seeded_reference_sources,
    reference_source_digest,
    require_seed_environment,
    run_reference_only_gc,
    seeded_specs,
    update_seeded_source_stem,
)

LOCAL_E2E_URL = "postgresql+psycopg2://seed:secret@localhost:5432/questionbank_e2e"


class _FakeEngine:
    """只暴露 URL 的引擎替身，确保护栏不连接数据库。"""

    def __init__(self, url: str) -> None:
        self.url = make_url(url)

    def begin(self) -> None:
        raise AssertionError("guard tests must not open a database connection")


def _engine(url: str = LOCAL_E2E_URL) -> _FakeEngine:
    return _FakeEngine(url)


@pytest.fixture
def local_e2e(monkeypatch, tmp_path):
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.delenv(POOL_ENV, raising=False)
    root = tmp_path / "math-agent-e2e-storage"
    root.mkdir()
    return _engine(), root


def _spec(question_id):
    return next(spec for spec in _build_specs() if spec.question_id == question_id)


def test_guard_requires_testing_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    root = tmp_path / "math-agent-e2e-storage"
    root.mkdir()
    with pytest.raises(RuntimeError, match="ENV=testing"):
        require_seed_environment(_engine(), root)


def test_guard_requires_explicit_reference_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.delenv("E2E_DIFFICULTY_REFERENCE", raising=False)
    root = tmp_path / "math-agent-e2e-storage"
    root.mkdir()
    with pytest.raises(RuntimeError, match="E2E_DIFFICULTY_REFERENCE=1"):
        require_seed_environment(_engine(), root)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg2://seed:secret@localhost:5432/questionbank_test",
        "postgresql+psycopg2://seed:secret@localhost:5432/questionbank_production",
        "postgresql+psycopg2://seed:secret@db.internal:5432/questionbank_e2e",
        "sqlite:///questionbank_e2e.db",
    ],
)
def test_guard_rejects_non_local_or_non_e2e_database(monkeypatch, tmp_path, url):
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    root = tmp_path / "math-agent-e2e-storage"
    root.mkdir()
    with pytest.raises(RuntimeError, match="local questionbank_e2e"):
        require_seed_environment(_engine(url), root)


def test_guard_rejects_relative_storage_root(monkeypatch):
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    with pytest.raises(RuntimeError, match="absolute path"):
        require_seed_environment(_engine(), "math-agent-e2e-storage")


def test_guard_rejects_storage_root_without_e2e_prefix(monkeypatch, tmp_path):
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    root = tmp_path / "ordinary-storage"
    root.mkdir()
    with pytest.raises(RuntimeError, match="math-agent-e2e"):
        require_seed_environment(_engine(), root)


def test_guard_rejects_storage_root_outside_temporary_directory(monkeypatch):
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    root = Path.home() / "math-agent-e2e-storage"
    with pytest.raises(RuntimeError, match="system temporary directory"):
        require_seed_environment(_engine(), root)


def test_guard_accepts_local_e2e_and_temporary_storage(local_e2e):
    engine, root = local_e2e
    assert require_seed_environment(engine, root) == root.resolve()
    assert require_seed_environment(engine, root).name.startswith("math-agent-e2e-")


def test_pool_mode_defaults_to_full_and_rejects_unknown(monkeypatch):
    monkeypatch.delenv(POOL_ENV, raising=False)
    assert _pool_mode() == "full"
    monkeypatch.setenv(POOL_ENV, "shortfall")
    assert _pool_mode() == "shortfall"
    monkeypatch.setenv(POOL_ENV, "empty")
    assert _pool_mode() == "empty"
    monkeypatch.setenv(POOL_ENV, "partial")
    with pytest.raises(RuntimeError, match=POOL_ENV):
        _pool_mode()


def test_full_pool_has_twenty_four_four_type_candidates():
    specs = _eligible_specs()
    four_type_rows = [spec for spec in specs if spec.question_id in set(ELIGIBLE_IDS)]
    assert len(four_type_rows) == 24
    counts = {question_type: 0 for question_type in {spec.question_type for spec in four_type_rows}}
    for spec in four_type_rows:
        counts[spec.question_type] += 1
    assert set(counts.values()) == {6}
    assert SELECTIVE_ONLY_ID not in set(ELIGIBLE_IDS)


def test_duplicate_pair_keeps_smallest_uuid_representative():
    pair = [spec for spec in _eligible_specs() if spec.fingerprint == DUPLICATE_FINGERPRINT]
    assert [spec.question_id for spec in pair] == [ELIGIBLE_IDS[0], ELIGIBLE_IDS[1]]
    assert min(spec.question_id for spec in pair) == ELIGIBLE_IDS[0]
    counts = expected_counts("full")
    assert counts["eligible_rows"] == 25
    assert counts["eligible_fingerprints"] == 24
    assert counts["hs_required_candidates"] == 23
    assert counts["selective_candidates"] == 24


def test_unknown_metadata_and_explicit_multi_question_are_declared():
    unknown = _spec(ELIGIBLE_IDS[0])
    assert unknown.metadata is None
    multi = _spec(ELIGIBLE_IDS[3])
    assert multi.metadata is not None
    assert {entry[2] for entry in multi.metadata.entries} == {"1", "2"}
    single = _spec(ELIGIBLE_IDS[2])
    assert single.metadata is not None
    assert [entry[2] for entry in single.metadata.entries] == ["1"]
    selective = _spec(SELECTIVE_ONLY_ID)
    assert selective.metadata is not None
    assert selective.metadata.course_scope == "hs_required_plus_selective"


def test_figure_specs_include_pure_image_stem_options_and_solution():
    pure_image = _spec(ELIGIBLE_IDS[5])
    assert pure_image.stem_text == ""
    assert pure_image.options == {"A": "", "B": "", "C": "", "D": ""}
    assert {(figure.role, figure.option_label) for figure in pure_image.figures} == {
        ("stem", None),
        ("stem", "A"),
        ("stem", "B"),
        ("stem", "C"),
        ("stem", "D"),
        ("solution", None),
    }
    assert _spec(ELIGIBLE_IDS[0]).figures[0].role == "stem"


def test_png_bytes_are_real_decodable_png_chunks():
    raw = _png_bytes(width=3, height=2, rgb=(10, 20, 30))
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
    position = 8
    chunks: dict[bytes, bytes] = {}
    tags: list[bytes] = []
    while position < len(raw):
        length = struct.unpack(">I", raw[position:position + 4])[0]
        tag = raw[position + 4:position + 8]
        data = raw[position + 8:position + 8 + length]
        checksum = struct.unpack(">I", raw[position + 8 + length:position + 12 + length])[0]
        assert checksum == zlib.crc32(tag + data) & 0xFFFFFFFF
        chunks[tag] = data
        tags.append(tag)
        position += 12 + length
    assert tags == [b"IHDR", b"IDAT", b"IEND"]
    width, height = struct.unpack(">II", chunks[b"IHDR"][:8])
    assert (width, height) == (3, 2)
    assert len(zlib.decompress(chunks[b"IDAT"])) == 2 * (1 + 3 * 3)


def test_exclusions_cover_empty_stage_non_math_and_inactive_quality():
    exclusions = _excluded_specs()
    assert {spec.question_id for spec in exclusions} == {
        EXCLUDED_STAGE_ID, EXCLUDED_SUBJECT_ID, EXCLUDED_QUALITY_ID,
    }
    stage = _spec(EXCLUDED_STAGE_ID)
    assert stage.stage == ""
    subject = _spec(EXCLUDED_SUBJECT_ID)
    assert subject.subject == "english"
    quality = _spec(EXCLUDED_QUALITY_ID)
    assert quality.quality.value == "provisional"
    selected = {spec.question_id for spec in _selected_specs("full")}
    assert not selected & {spec.question_id for spec in exclusions}
    seeded = {spec.question_id for spec in seeded_specs("full")}
    assert {spec.question_id for spec in exclusions} <= seeded
    assert len(seeded_specs("full")) == 28


def test_empty_and_shortfall_modes_are_real_pool_states():
    empty = expected_counts("empty")
    assert empty == {
        "eligible_rows": 0,
        "eligible_fingerprints": 0,
        "hs_required_candidates": 0,
        "selective_candidates": 0,
        "expected_actual_hs_required": 0,
        "expected_actual_selective": 0,
    }
    assert _selected_specs("empty") == ()
    assert {spec.question_id for spec in seeded_specs("empty")} == {
        EXCLUDED_STAGE_ID, EXCLUDED_SUBJECT_ID, EXCLUDED_QUALITY_ID,
    }
    shortfall = expected_counts("shortfall")
    assert shortfall["eligible_rows"] == 7
    assert shortfall["eligible_fingerprints"] == 6
    assert shortfall["hs_required_candidates"] == 6
    assert shortfall["expected_actual_hs_required"] == 6
    assert shortfall["expected_actual_selective"] == 6
    assert len(_selected_specs("shortfall")) == 7


def test_result_payload_is_all_strings_and_has_fixed_anchors():
    payload = _result_payload("full")
    assert payload["pool_mode"] == "full"
    assert all(isinstance(value, str) for value in payload.values())
    assert payload["duplicate_representative"] == str(ELIGIBLE_IDS[0])
    assert payload["duplicate_dropped"] == str(ELIGIBLE_IDS[1])
    assert payload["pure_image_question"] == str(ELIGIBLE_IDS[5])
    assert payload["explicit_multi_question"] == str(ELIGIBLE_IDS[3])
    assert payload["hs_required_candidates"] == "23"
    assert payload["selective_candidates"] == "24"
    assert payload["expected_actual_hs_required"] == "20"
    assert payload["source_paper"]
    assert payload["taxonomy_version"]
    assert payload["required_entry"]
    assert payload["selective_entry"]


def test_duplicate_and_pure_image_own_exclusive_raw_score_bands():
    """Q1/Q6 各占一个独占 raw_score 分层，当前 sampler 不靠推断必入 20 样本。"""

    specs = {spec.question_id: spec for spec in _selected_specs("full")}

    def band(score):
        if score is None:
            return "unknown"
        return "0..33" if score <= 33 else "34..66" if score <= 66 else "67..100"

    bands = Counter(band(spec.difficulty_score) for spec in specs.values())
    assert specs[ELIGIBLE_IDS[0]].difficulty_score == 100
    assert specs[ELIGIBLE_IDS[5]].difficulty_score == 0
    assert bands["67..100"] == 1
    assert bands["0..33"] == 1
    assert bands["34..66"] >= 1
    assert bands["unknown"] >= 1


def test_probe_fingerprint_sorts_by_uuid_and_keeps_labels():
    """GC before/after 指纹按 UUID 排序，不随 DB 读序漂移，并保留 labels。"""

    def row(**values):
        return SimpleNamespace(**values)

    def build(reverse: bool):
        entries = [
            row(id=uuid.UUID(int=index), position=index, source_question_id=uuid.UUID(int=400 + index),
                snapshot_id=uuid.UUID(int=100 + index), content_fingerprint="a" * 64,
                label_version=0)
            for index in (1, 2, 3)
        ]
        snapshots = [
            row(id=uuid.UUID(int=100 + index), source_hash="b" * 64, payload={"index": index})
            for index in (1, 2, 3)
        ]
        resources = [
            row(id=uuid.UUID(int=200 + index), storage_key=f"e2e/{index}.png",
                sha256="c" * 64, size_bytes=index)
            for index in (1, 2, 3)
        ]
        labels = [
            row(id=uuid.UUID(int=300 + index), entry_id=uuid.UUID(int=index),
                version=1, grade="hard", disposition="usable_development", input_hash="d" * 64)
            for index in (1, 2, 3)
        ]
        if reverse:
            entries.reverse()
            snapshots.reverse()
            resources.reverse()
            labels.reverse()
        return _fingerprint(uuid.UUID(int=999), entries, snapshots, resources, labels)

    forward = build(False)
    backward = build(True)
    assert forward == backward
    assert [row["id"] for row in forward["entries"]] == sorted(
        row["id"] for row in forward["entries"]
    )
    assert [row["resource_id"] for row in forward["resources"]] == sorted(
        row["resource_id"] for row in forward["resources"]
    )
    assert len(forward["labels"]) == 3


def test_probe_aging_flags_report_created_at_and_mtime_separately():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    threshold = now - timedelta(hours=24)
    old = now - timedelta(days=3)
    fresh = now - timedelta(hours=1)
    assert _aging_flags(old, old, threshold) == {
        "created_at_older_than_24h": True,
        "mtime_older_than_24h": True,
    }
    assert _aging_flags(fresh, old, threshold) == {
        "created_at_older_than_24h": False,
        "mtime_older_than_24h": True,
    }


def test_seed_module_never_imports_test_support_or_production_databases():
    source = Path(__file__).with_name("difficulty_reference_e2e_seed.py").read_text()
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert not any(name == "tests" or name.startswith("tests.") for name in imported)
    docstring_node = tree.body[0].value if tree.body else None
    literals = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and node is not docstring_node
    ]
    forbidden = ("questionbank_test", "questionbank_production", "difficulty_reference_support")
    assert not any(term in value for value in literals for term in forbidden)


def test_invalid_environment_is_rejected_before_any_connection(monkeypatch, tmp_path):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    root = tmp_path / "math-agent-e2e-storage"
    root.mkdir()
    engine = SimpleNamespace(url=make_url(LOCAL_E2E_URL), begin=lambda: pytest.fail("connected"))
    from tests.difficulty_reference_e2e_seed import seed_difficulty_reference_e2e

    with pytest.raises(RuntimeError, match="ENV=testing"):
        seed_difficulty_reference_e2e(engine, root)

def _payload_for(spec) -> dict[str, object]:
    return {
        "question_number": 1,
        "question_type": spec.question_type.value,
        "subject": spec.subject,
        "stage": spec.stage,
        "grade": spec.grade,
        "stem_text": spec.stem_text,
        "options_json": spec.options,
        "answer_text": spec.answer_text,
        "solution_text": spec.solution_text,
        "notes_text": None,
        "formulas": spec.formulas,
        "content_provenance": {"provider": "e2e"},
        "figures": [],
        "metadata": {"source": "e2e"},
        "sources": [],
        "matching_basis": {},
    }


def test_source_sentinel_is_private_but_legal_formula_reaches_blind_dto():
    """源快照可含 sentinel；盲审投影只下发合法公式与选项文本。"""

    spec = next(row for row in _eligible_specs() if row.question_id == ELIGIBLE_IDS[0])
    assert SOURCE_ONLY_SENTINEL in str(spec.options)
    assert MODEL_ONLY_SENTINEL in str(spec.formulas)

    blind = project_blind_question(_payload_for(spec), course_scope="hs_required")

    dumped = blind.model_dump_json()
    assert SOURCE_ONLY_SENTINEL not in dumped
    assert MODEL_ONLY_SENTINEL not in dumped
    assert "x^2-3x+2=0" in dumped
    assert [option.text for option in blind.options] == ["选项 A", "选项 B", "选项 C", "选项 D"]


def test_pure_image_options_still_reach_blind_dto_without_sentinel():
    """纯图选项的文本为空，但标签/题图仍按白名单下发。"""

    from uuid import uuid4

    spec = next(row for row in _eligible_specs() if row.question_id == ELIGIBLE_IDS[5])
    payload = _payload_for(spec)
    payload["figures"] = [
        {"artifact_id": str(uuid4()), "role": "stem", "option_label": None},
        {"artifact_id": str(uuid4()), "role": "stem", "option_label": "A"},
        {"artifact_id": str(uuid4()), "role": "stem", "option_label": "B"},
        {"artifact_id": str(uuid4()), "role": "stem", "option_label": "C"},
        {"artifact_id": str(uuid4()), "role": "stem", "option_label": "D"},
        {"artifact_id": str(uuid4()), "role": "solution", "option_label": None},
    ]

    blind = project_blind_question(payload, course_scope="hs_required")

    dumped = blind.model_dump_json()
    assert SOURCE_ONLY_SENTINEL not in dumped
    assert MODEL_ONLY_SENTINEL not in dumped
    assert [option.text for option in blind.options] == ["", "", "", ""]
    assert {figure.option_label for figure in blind.figures} == {None, "A", "B", "C", "D"}


def _reference_probe_engine() -> _FakeEngine:
    return _FakeEngine(LOCAL_E2E_URL)


@pytest.mark.parametrize("helper", ("inspect", "digest", "update", "delete", "gc", "restore"))
def test_probe_helpers_require_the_same_environment_guard(monkeypatch, helper):
    """所有后续 E2E 入口都先过 ENV/开关/本地库/storage 守卫，不先连接。"""

    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    engine = _reference_probe_engine()
    storage = Path("/tmp/math-agent-e2e-probe")
    question_id = ELIGIBLE_IDS[0]

    calls = {
        "inspect": lambda: inspect_seeded_reference_pool(engine, storage),
        "digest": lambda: reference_source_digest(engine, storage, question_id),
        "update": lambda: update_seeded_source_stem(
            engine, storage, question_id=question_id, stem_text="新题干",
        ),
        "delete": lambda: delete_seeded_source(engine, storage),
        "gc": lambda: run_reference_only_gc(
            engine, storage, now=datetime.now(UTC),
        ),
        "restore": lambda: restore_seeded_reference_sources(engine, storage),
    }
    with pytest.raises(RuntimeError, match="ENV=testing"):
        calls[helper]()


def test_gc_helper_rejects_naive_now_before_connecting(monkeypatch):
    """guard 通过后仍先拒绝无时区 now，不建立连接。"""

    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv(POOL_ENV, "full")
    engine = _reference_probe_engine()
    storage = Path("/tmp/math-agent-e2e-probe")

    with pytest.raises(ValueError, match="timezone-aware"):
        run_reference_only_gc(engine, storage, now=datetime(2026, 1, 1))



def test_probe_cli_rejects_bad_environment_before_connecting(monkeypatch, tmp_path):
    """CLI 在创建连接前先拒绝非 testing 环境。"""

    from uuid import uuid4

    from tests import difficulty_reference_e2e_probe as probe

    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv("DATABASE_URL_SYNC", LOCAL_E2E_URL)
    monkeypatch.setenv(POOL_ENV, "full")
    storage = tmp_path / "math-agent-e2e-storage"

    with pytest.raises(RuntimeError, match="ENV=testing"):
        probe.main(["inspect", "--set-id", str(uuid4()), "--storage-root", str(storage)])


def test_probe_cli_rejects_bad_storage_before_connecting(monkeypatch, tmp_path):
    """CLI 的 storage 真实路径守卫也先于任何数据库连接。"""

    from tests import difficulty_reference_e2e_probe as probe

    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv("DATABASE_URL_SYNC", LOCAL_E2E_URL)
    monkeypatch.setenv(POOL_ENV, "full")
    storage = tmp_path / "plain-storage"

    with pytest.raises(RuntimeError, match="math-agent-e2e"):
        probe.main(["set-pool", "--mode", "shortfall", "--storage-root", str(storage)])

def test_source_helpers_reject_non_seed_question_ids_before_connecting(monkeypatch, tmp_path):
    """任意 question_id 的读/写入口在连接前被限缩到固定 seed namespace。"""

    from uuid import uuid4

    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv(POOL_ENV, "full")
    engine = _FakeEngine(LOCAL_E2E_URL)
    storage = tmp_path / "math-agent-e2e-storage"
    outsider = uuid4()

    with pytest.raises(ValueError, match="fixed difficulty-reference seed"):
        reference_source_digest(engine, storage, outsider)
    with pytest.raises(ValueError, match="fixed difficulty-reference seed"):
        update_seeded_source_stem(engine, storage, question_id=outsider, stem_text="越权")



def test_restore_sources_cli_is_registered_and_guarded_before_connecting(monkeypatch, tmp_path):
    """restore-sources 是公开 CLI 子命令，且同样先过 ENV/开关守卫。"""

    from tests import difficulty_reference_e2e_probe as probe

    parsed = probe._parser().parse_args(["restore-sources"])
    assert parsed.command == "restore-sources"

    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv("DATABASE_URL_SYNC", LOCAL_E2E_URL)
    storage = tmp_path / "math-agent-e2e-storage"

    with pytest.raises(RuntimeError, match="ENV=testing"):
        probe.main(["restore-sources", "--storage-root", str(storage)])


def test_pool_inspect_marks_missing_sources_without_treating_them_as_unchanged(
    monkeypatch, tmp_path,
):
    """删除过的源题以稳定 missing 标记参与 digest，仍对存在题输出全字段摘要。"""

    from tests import difficulty_reference_e2e_probe as probe

    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv(POOL_ENV, "full")
    engine = _FakeEngine(LOCAL_E2E_URL)
    storage = tmp_path / "math-agent-e2e-storage"
    deleted = ELIGIBLE_IDS[6]

    monkeypatch.setattr(probe, "inspect_seeded_reference_pool", lambda *_args: {"found_rows": "27"})
    monkeypatch.setattr(probe, "_table_counts", lambda *_args: {"questions": 27})

    def digest(_engine, _storage, question_id):
        if question_id == deleted:
            raise RuntimeError(f"seeded question {question_id} is missing")
        return {"question_id": str(question_id), "snapshot_payload_hash": "a" * 64}

    monkeypatch.setattr(probe, "reference_source_digest", digest)

    payload = probe._pool_inspect(engine, storage)

    assert payload["missing_source_ids"] == [str(deleted)]
    assert {"question_id": str(deleted), "missing": True} in payload["source_fields"]
    assert len(payload["source_fields"]) == len(seeded_specs("full"))
    assert payload["source_fields_digest"]
