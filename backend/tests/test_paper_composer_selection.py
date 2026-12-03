"""智能组卷任务1：严格输入、纯类型与确定性选题契约。

验收依据：`.superpowers/sdd/2026-11-06-smart-paper-composer/task-1-brief.md`。
只断言 brief 明示的可观察契约（拒绝语义、DTO 形状、选题计数与稳定顺序），
不锁死私有实现；本文件不依赖数据库 fixture，也不清库。
"""

import ast
import dataclasses
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.paper_composer import (
    ComposerConditions,
    Counts,
    GenerateInput,
    GenerationResult,
    PaperItemView,
    PaperListView,
    PaperSummaryView,
    PaperView,
    SaveInput,
)
from app.services.paper_composer.selection import select_candidates
from app.services.paper_composer.types import (
    Candidate,
    CandidatePool,
    CountRow,
    Selection,
)

KINDS = ("choice", "fill_blank", "subjective", "proof")
PREVIEW_HASH = "a" * 64


def _qid(value: int) -> uuid.UUID:
    """按整数构造稳定 UUID，便于在断言里固定最小代表。"""

    return uuid.UUID(int=value)


def _rank_key(seed: str, question_id: uuid.UUID) -> bytes:
    """独立 oracle：按 brief 公式重算排序键，不引用产品实现。"""

    return hashlib.sha256(
        f"composer-v1\0{seed}\0{question_id}".encode()
    ).digest()


def _expected_order(seed: str, question_ids) -> tuple[uuid.UUID, ...]:
    """给定 id 集合，按独立 oracle 返回期望顺序（与输入顺序无关）。"""

    return tuple(
        sorted(question_ids, key=lambda question_id: _rank_key(seed, question_id))
    )


def _row(
    requested: int = 1,
    available: int = 1,
    actual: int = 1,
    shortfall: int = 0,
) -> CountRow:
    return CountRow(
        requested=requested,
        available=available,
        actual=actual,
        shortfall=shortfall,
    )


def _counts_by_kind() -> dict[str, CountRow]:
    return {kind: _row() for kind in KINDS}


def _summary_kwargs() -> dict:
    created_at = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
    return {
        "id": _qid(1000),
        "state": "preview",
        "result_status": "complete",
        "title": None,
        "conditions": ComposerConditions(),
        "counts": _counts_by_kind(),
        "preview_hash": PREVIEW_HASH,
        "created_at": created_at,
        "expires_at": created_at + timedelta(days=1),
        "saved_at": None,
    }


# ---------------------------------------------------------------------------
# 输入 schema：Counts 的严格整数与总量约束
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", KINDS)
@pytest.mark.parametrize("bad", [True, False, "5", 5.0, -1, 201])
def test_counts_rejects_non_strict_or_out_of_range_int(field, bad):
    """bool / 数字字符串 / 小数 / 负数 / 单型 201 都必须被拒绝。"""

    with pytest.raises(ValidationError):
        Counts(**{field: bad})


@pytest.mark.parametrize("field", KINDS)
def test_counts_accepts_zero_for_single_type(field):
    """单型可以为 0，总量约束由其它字段共同满足。"""

    counts = Counts(**{field: 0})
    assert getattr(counts, field) == 0


def test_counts_accepts_boundary_200_total():
    counts = Counts(choice=200, fill_blank=0, subjective=0, proof=0)
    assert counts.choice == 200


def test_counts_rejects_zero_total_with_contract_message():
    with pytest.raises(ValidationError) as exc:
        Counts(choice=0, fill_blank=0, subjective=0, proof=0)
    assert "总题量必须为1～200" in str(exc.value)


def test_counts_rejects_total_over_200_with_contract_message():
    with pytest.raises(ValidationError) as exc:
        Counts(choice=200, fill_blank=1, subjective=0, proof=0)
    assert "总题量必须为1～200" in str(exc.value)


def test_counts_defaults_match_contract():
    counts = Counts()
    assert (counts.choice, counts.fill_blank, counts.subjective, counts.proof) == (
        5,
        5,
        2,
        0,
    )


def test_counts_forbids_extra_field():
    with pytest.raises(ValidationError):
        Counts(choice=1, extra=1)


# ---------------------------------------------------------------------------
# 输入 schema：ComposerConditions 的范围互斥与默认值
# ---------------------------------------------------------------------------


def test_conditions_defaults():
    conditions = ComposerConditions()
    assert conditions.knowledge_mode == "all"
    assert conditions.taxonomy_version_id is None
    assert conditions.knowledge_ids == []
    assert conditions.difficulty == "any"
    assert conditions.counts == Counts()


def test_conditions_defaults_are_not_shared_between_instances():
    first = ComposerConditions()
    second = ComposerConditions()
    first.knowledge_ids.append("kp:set")
    first.counts.choice = 1
    assert second.knowledge_ids == []
    assert second.counts.choice == 5


def test_all_scope_rejects_taxonomy_version():
    with pytest.raises(ValidationError) as exc:
        ComposerConditions(
            knowledge_mode="all", taxonomy_version_id=uuid.UUID(int=9)
        )
    assert "全范围不接受目录或知识ID" in str(exc.value)


def test_all_scope_rejects_knowledge_ids():
    with pytest.raises(ValidationError) as exc:
        ComposerConditions(knowledge_mode="all", knowledge_ids=["kp:set"])
    assert "全范围不接受目录或知识ID" in str(exc.value)


def test_selected_scope_requires_taxonomy_version():
    with pytest.raises(ValidationError) as exc:
        ComposerConditions(knowledge_mode="selected", knowledge_ids=["kp:set"])
    assert "指定范围必须选择目录与知识ID" in str(exc.value)


def test_selected_scope_requires_non_empty_knowledge_ids():
    with pytest.raises(ValidationError) as exc:
        ComposerConditions(
            knowledge_mode="selected",
            taxonomy_version_id=uuid.UUID(int=9),
            knowledge_ids=[],
        )
    assert "指定范围必须选择目录与知识ID" in str(exc.value)


def test_selected_scope_accepts_taxonomy_and_ids():
    taxonomy_version_id = uuid.UUID(int=9)
    conditions = ComposerConditions(
        knowledge_mode="selected",
        taxonomy_version_id=taxonomy_version_id,
        knowledge_ids=["kp:set", "kp:logic"],
    )
    assert conditions.knowledge_mode == "selected"
    assert conditions.taxonomy_version_id == taxonomy_version_id
    assert conditions.knowledge_ids == ["kp:set", "kp:logic"]


def test_conditions_accepts_estimated_difficulty_enum_only():
    for difficulty in (
        "any",
        "estimated_easy",
        "estimated_medium",
        "estimated_hard",
    ):
        assert ComposerConditions(difficulty=difficulty).difficulty == difficulty
    for bad in ("easy", "medium", "hard", "estimated_extreme", ""):
        with pytest.raises(ValidationError):
            ComposerConditions(difficulty=bad)


def test_conditions_rejects_unknown_knowledge_mode():
    with pytest.raises(ValidationError):
        ComposerConditions(knowledge_mode="some")


def test_conditions_forbids_extra_field():
    with pytest.raises(ValidationError):
        ComposerConditions(owner_id=uuid.UUID(int=1))


# ---------------------------------------------------------------------------
# 输入 schema：GenerateInput / SaveInput
# ---------------------------------------------------------------------------


def test_generate_input_accepts_uuid_and_conditions():
    request_key = uuid.UUID(int=7)
    payload = GenerateInput(
        request_key=request_key,
        conditions=ComposerConditions(knowledge_mode="all"),
    )
    assert payload.request_key == request_key
    assert payload.conditions.knowledge_mode == "all"


def test_generate_input_requires_request_key():
    with pytest.raises(ValidationError):
        GenerateInput(conditions=ComposerConditions())


def test_generate_input_rejects_invalid_request_key():
    with pytest.raises(ValidationError):
        GenerateInput(request_key="not-a-uuid", conditions=ComposerConditions())


def test_generate_input_forbids_extra_field():
    with pytest.raises(ValidationError):
        GenerateInput(
            request_key=uuid.UUID(int=7),
            conditions=ComposerConditions(),
            owner_id=uuid.UUID(int=1),
        )


def test_save_input_trims_title():
    payload = SaveInput(title="  期中试卷  ", preview_hash=PREVIEW_HASH)
    assert payload.title == "期中试卷"


def test_save_input_rejects_blank_title():
    with pytest.raises(ValidationError):
        SaveInput(title="   ", preview_hash=PREVIEW_HASH)


@pytest.mark.parametrize("bad_title", [123, 1.5, None, ["试卷"]])
def test_save_input_rejects_non_text_title(bad_title):
    with pytest.raises(ValidationError) as exc:
        SaveInput(title=bad_title, preview_hash=PREVIEW_HASH)
    assert "标题必须为文本" in str(exc.value)


def test_save_input_title_length_bounds():
    assert SaveInput(title="题" * 120, preview_hash=PREVIEW_HASH).title == "题" * 120
    with pytest.raises(ValidationError):
        SaveInput(title="题" * 121, preview_hash=PREVIEW_HASH)


@pytest.mark.parametrize(
    "bad_hash",
    [
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        "",
        "z" * 64,
        "a" * 63 + "-",
    ],
)
def test_save_input_rejects_invalid_preview_hash(bad_hash):
    with pytest.raises(ValidationError):
        SaveInput(title="试卷", preview_hash=bad_hash)


def test_save_input_accepts_lowercase_sha256_hex():
    payload = SaveInput(title="试卷", preview_hash="0123456789abcdef" * 4)
    assert payload.preview_hash == "0123456789abcdef" * 4


@pytest.mark.parametrize("extra", ["owner", "items", "state", "paper_id"])
def test_save_input_forbids_extra_field(extra):
    with pytest.raises(ValidationError):
        SaveInput(title="试卷", preview_hash=PREVIEW_HASH, **{extra: 1})


# ---------------------------------------------------------------------------
# 纯类型：frozen dataclass 与字段形状
# ---------------------------------------------------------------------------


def test_candidate_is_frozen_with_contract_fields():
    candidate = Candidate(
        question_id=_qid(1), question_type="choice", content_fingerprint=None
    )
    assert [field.name for field in dataclasses.fields(Candidate)] == [
        "question_id",
        "question_type",
        "content_fingerprint",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        candidate.question_type = "proof"


def test_count_row_is_frozen_with_contract_fields():
    row = _row()
    assert [field.name for field in dataclasses.fields(CountRow)] == [
        "requested",
        "available",
        "actual",
        "shortfall",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.actual = 0


def test_selection_is_frozen_with_contract_fields():
    selection = Selection(
        question_ids=(_qid(1),),
        counts={"choice": _row()},
        result_status="complete",
    )
    assert [field.name for field in dataclasses.fields(Selection)] == [
        "question_ids",
        "counts",
        "result_status",
    ]
    assert isinstance(selection.question_ids, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        selection.result_status = "partial"


def test_candidate_pool_is_frozen_with_contract_fields():
    pool = CandidatePool(
        candidates=(),
        expanded_scope={},
        matching_basis_by_question={},
        diagnostics={},
    )
    assert [field.name for field in dataclasses.fields(CandidatePool)] == [
        "candidates",
        "expanded_scope",
        "matching_basis_by_question",
        "diagnostics",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        pool.diagnostics = {"kept": 1}


def test_types_module_does_not_import_schema_layer():
    """types.py 是纯类型，不得反向依赖 app.schemas。"""

    import app.services.paper_composer.types as types_module

    tree = ast.parse(Path(types_module.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert not [name for name in imported if name.startswith("app.schemas")]


# ---------------------------------------------------------------------------
# 响应 DTO：字段形状与 json 序列化
# ---------------------------------------------------------------------------


def test_paper_summary_view_serializes_dataclass_counts_to_json():
    summary = PaperSummaryView(**_summary_kwargs())
    payload = summary.model_dump(mode="json")
    json.dumps(payload)
    assert set(payload) == {
        "id",
        "state",
        "result_status",
        "title",
        "conditions",
        "counts",
        "preview_hash",
        "created_at",
        "expires_at",
        "saved_at",
    }
    assert payload["counts"]["choice"] == {
        "requested": 1,
        "available": 1,
        "actual": 1,
        "shortfall": 0,
    }


def test_paper_summary_view_restricts_state_and_result_status():
    kwargs = _summary_kwargs()
    with pytest.raises(ValidationError):
        PaperSummaryView(**{**kwargs, "state": "draft"})
    with pytest.raises(ValidationError):
        PaperSummaryView(**{**kwargs, "result_status": "empty"})


def test_paper_item_view_keeps_snapshot_payload():
    item = PaperItemView(
        id=_qid(2),
        position=1,
        snapshot_id=_qid(3),
        source_question_id=_qid(4),
        source_available=True,
        snapshot={"stem": "已知集合 A={1,2}。"},
    )
    payload = item.model_dump(mode="json")
    assert payload["snapshot"] == {"stem": "已知集合 A={1,2}。"}
    assert payload["source_available"] is True
    assert payload["position"] == 1


def test_paper_view_serializes_items():
    item = PaperItemView(
        id=_qid(2),
        position=1,
        snapshot_id=_qid(3),
        source_question_id=_qid(4),
        source_available=False,
        snapshot={"stem": "题干"},
    )
    view = PaperView(**_summary_kwargs(), items=[item])
    payload = view.model_dump(mode="json")
    assert len(payload["items"]) == 1
    assert payload["items"][0]["source_available"] is False
    json.dumps(payload)


def test_generation_result_serializes_counts_and_optional_preview():
    empty_result = GenerationResult(
        result_status="empty", counts=_counts_by_kind(), preview=None
    )
    assert empty_result.model_dump(mode="json")["preview"] is None

    item = PaperItemView(
        id=_qid(2),
        position=1,
        snapshot_id=_qid(3),
        source_question_id=_qid(4),
        source_available=True,
        snapshot={"stem": "题干"},
    )
    preview = PaperView(**_summary_kwargs(), items=[item])
    payload = GenerationResult(
        result_status="partial", counts=_counts_by_kind(), preview=preview
    ).model_dump(mode="json")
    assert payload["preview"]["items"][0]["snapshot"] == {"stem": "题干"}
    assert payload["counts"]["proof"] == {
        "requested": 1,
        "available": 1,
        "actual": 1,
        "shortfall": 0,
    }
    json.dumps(payload)


def test_paper_list_view_serializes_pagination_and_items():
    summary = PaperSummaryView(**_summary_kwargs())
    listing = PaperListView(items=[summary], total=1, page=1, page_size=20)
    payload = listing.model_dump(mode="json")
    assert (payload["total"], payload["page"], payload["page_size"]) == (1, 1, 20)
    assert payload["items"][0]["preview_hash"] == PREVIEW_HASH
    json.dumps(payload)


# ---------------------------------------------------------------------------
# 选题算法：指纹代表、计数、状态与稳定顺序
# ---------------------------------------------------------------------------


def test_fingerprint_representative_keeps_min_uuid_type_and_reports_shortfall():
    """brief 的必需用例：同指纹只保留最小 UUID 代表，题型由代表决定。"""

    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    pool = [
        Candidate(a, "choice", "same"),
        Candidate(b, "fill_blank", "same"),
    ]
    result = select_candidates(
        pool,
        Counts(choice=2, fill_blank=1, subjective=0, proof=0),
        seed="fixed",
    )
    assert result.question_ids == (a,)
    assert result.counts["choice"].actual == 1
    assert result.counts["choice"].available == 1
    assert result.counts["fill_blank"].actual == 0
    assert result.counts["fill_blank"].available == 0
    assert sum(row.shortfall for row in result.counts.values()) == 2
    assert result.result_status == "partial"


def test_representative_type_is_not_reassigned_by_request():
    """不按 request 改代表来补数：fill_blank 请求不会抢走 choice 代表。"""

    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    pool = [
        Candidate(a, "choice", "same"),
        Candidate(b, "fill_blank", "same"),
    ]
    result = select_candidates(
        pool,
        Counts(choice=0, fill_blank=1, subjective=0, proof=0),
        seed="fixed",
    )
    assert result.counts["choice"].available == 1
    assert result.counts["choice"].actual == 0
    assert result.counts["fill_blank"].available == 0
    assert result.counts["fill_blank"].actual == 0
    assert result.question_ids == ()
    assert result.result_status == "empty"


def test_complete_selection_returns_requested_counts_and_fixed_type_order():
    seed = "seed-complete"
    choice_ids = [_qid(10 + index) for index in range(3)]
    fill_ids = [_qid(20 + index) for index in range(2)]
    subjective_ids = [_qid(30)]
    pool = (
        [Candidate(question_id, "choice", None) for question_id in choice_ids]
        + [Candidate(question_id, "fill_blank", None) for question_id in fill_ids]
        + [Candidate(question_id, "subjective", None) for question_id in subjective_ids]
    )
    request = Counts(choice=2, fill_blank=2, subjective=1, proof=0)

    result = select_candidates(pool, request, seed=seed)

    expected = (
        _expected_order(seed, choice_ids)[:2]
        + _expected_order(seed, fill_ids)[:2]
        + _expected_order(seed, subjective_ids)[:1]
    )
    assert result.question_ids == expected
    assert result.result_status == "complete"
    assert result.counts["choice"].requested == 2
    assert result.counts["choice"].actual == 2
    assert result.counts["choice"].available == 3
    assert result.counts["fill_blank"].available == 2
    assert result.counts["subjective"].available == 1
    assert result.counts["proof"] == CountRow(
        requested=0, available=0, actual=0, shortfall=0
    )
    assert all(row.shortfall == 0 for row in result.counts.values())


def test_empty_pool_yields_empty_status_with_all_four_rows():
    result = select_candidates([], Counts(), seed="empty-seed")
    assert result.question_ids == ()
    assert result.result_status == "empty"
    assert set(result.counts) == set(KINDS)
    for row in result.counts.values():
        assert (row.available, row.actual) == (0, 0)
    assert sum(row.shortfall for row in result.counts.values()) == 12


def test_shortfall_is_requested_minus_actual_for_each_type():
    pool = [
        Candidate(_qid(1), "choice", None),
        Candidate(_qid(2), "fill_blank", None),
    ]
    result = select_candidates(
        pool,
        Counts(choice=3, fill_blank=2, subjective=1, proof=0),
        seed="shortfall-seed",
    )
    for row in result.counts.values():
        assert row.actual == min(row.requested, row.available)
        assert row.shortfall == row.requested - row.actual
    assert result.counts["subjective"] == CountRow(
        requested=1, available=0, actual=0, shortfall=1
    )
    assert result.result_status == "partial"


def test_duplicate_question_ids_are_deduped():
    question_id = _qid(5)
    pool = [
        Candidate(question_id, "choice", "fp-1"),
        Candidate(question_id, "choice", "fp-1"),
    ]
    result = select_candidates(pool, Counts(choice=5), seed="dup-seed")
    assert result.question_ids == (question_id,)
    assert result.counts["choice"].available == 1
    assert result.counts["choice"].actual == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(
            Candidate(_qid(1), "choice", "fp"),
            Candidate(_qid(1), "fill_blank", "fp"),
            id="question-type-conflict",
        ),
        pytest.param(
            Candidate(_qid(1), "choice", "fp-a"),
            Candidate(_qid(1), "choice", "fp-b"),
            id="fingerprint-conflict",
        ),
    ],
)
def test_same_id_conflicting_candidate_raises_value_error(first, second):
    """同ID的题型或非空精确指纹冲突必须显式报错，且与输入顺序无关。"""

    for pool in ([first, second], [second, first]):
        with pytest.raises(ValueError):
            select_candidates(pool, Counts(choice=1), seed="conflict-seed")


def test_same_id_none_and_empty_fingerprint_are_equivalent():
    """None 与空指纹等价，不构成同ID冲突。"""

    question_id = _qid(3)
    pool = [
        Candidate(question_id, "choice", None),
        Candidate(question_id, "choice", ""),
    ]
    result = select_candidates(pool, Counts(choice=1), seed="equiv-seed")
    assert result.counts["choice"].available == 1
    assert result.question_ids == (question_id,)


def test_repeated_identical_candidates_are_deduped():
    question_id = _qid(4)
    pool = [Candidate(question_id, "choice", "same")] * 3
    result = select_candidates(pool, Counts(choice=3), seed="dup-identical-seed")
    assert result.counts["choice"].available == 1
    assert result.counts["choice"].actual == 1
    assert result.question_ids == (question_id,)


@pytest.mark.parametrize("fingerprint", [None, ""])
def test_empty_fingerprint_dedupes_by_id_only(fingerprint):
    a, b = _qid(1), _qid(2)
    pool = [
        Candidate(a, "choice", fingerprint),
        Candidate(b, "choice", fingerprint),
    ]
    result = select_candidates(pool, Counts(choice=5), seed="no-fp-seed")
    assert result.counts["choice"].available == 2
    assert set(result.question_ids) == {a, b}


def test_distinct_non_empty_fingerprints_are_not_merged():
    a, b = _qid(1), _qid(2)
    pool = [
        Candidate(a, "choice", "fp-a"),
        Candidate(b, "choice", "fp-b"),
    ]
    result = select_candidates(pool, Counts(choice=1), seed="fp-seed")
    assert result.counts["choice"].available == 2
    assert len(result.question_ids) == 1
    assert result.result_status == "partial"


def test_two_hundred_candidates_fill_two_hundred_request():
    ids = [_qid(index + 1) for index in range(200)]
    pool = [Candidate(question_id, "choice", None) for question_id in ids]
    result = select_candidates(
        pool,
        Counts(choice=200, fill_blank=0, subjective=0, proof=0),
        seed="cap-seed",
    )
    assert result.counts["choice"].available == 200
    assert result.counts["choice"].actual == 200
    assert result.result_status == "complete"
    assert len(result.question_ids) == 200
    assert set(result.question_ids) == set(ids)


def test_available_is_independent_of_requested():
    ids = [_qid(index + 1) for index in range(10)]
    pool = [Candidate(question_id, "choice", None) for question_id in ids]
    small = select_candidates(pool, Counts(choice=1), seed="avail-seed")
    large = select_candidates(pool, Counts(choice=7), seed="avail-seed")
    assert small.counts["choice"].available == 10
    assert large.counts["choice"].available == 10
    assert small.counts["choice"].actual == 1
    assert large.counts["choice"].actual == 7


def test_selection_is_stable_under_input_permutation():
    seed = "perm-seed"
    ids = [_qid(index + 1) for index in range(12)]
    pool = [
        Candidate(question_id, KINDS[index % len(KINDS)], None)
        for index, question_id in enumerate(ids)
    ]
    request = Counts(choice=2, fill_blank=2, subjective=1, proof=1)

    first = select_candidates(pool, request, seed=seed)
    second = select_candidates(list(reversed(pool)), request, seed=seed)

    assert first.question_ids == second.question_ids
    assert first.counts == second.counts
    assert first.result_status == second.result_status


def test_replay_with_same_seed_is_identical():
    seed = "replay-seed"
    pool = [
        Candidate(_qid(index + 1), KINDS[index % len(KINDS)], None)
        for index in range(8)
    ]
    request = Counts(choice=1, fill_blank=1, subjective=1, proof=1)
    first = select_candidates(pool, request, seed=seed)
    second = select_candidates(pool, request, seed=seed)
    assert first == second


def test_order_matches_independent_sha256_rank():
    seed = "oracle-seed"
    ids = [_qid(value) for value in (101, 7, 55, 900, 3)]
    pool = [Candidate(question_id, "choice", None) for question_id in ids]
    result = select_candidates(pool, Counts(choice=5), seed=seed)
    assert result.question_ids == _expected_order(seed, ids)


def test_question_ids_are_concatenated_in_fixed_type_order():
    seed = "concat-seed"
    ids_by_kind = {
        "choice": [_qid(1), _qid(2)],
        "fill_blank": [_qid(3)],
        "subjective": [_qid(4)],
        "proof": [_qid(5)],
    }
    pool = [
        Candidate(question_id, kind, None)
        for kind, ids in ids_by_kind.items()
        for question_id in ids
    ]
    pool.reverse()
    request = Counts(choice=1, fill_blank=1, subjective=1, proof=1)

    result = select_candidates(pool, request, seed=seed)

    expected = tuple(
        _expected_order(seed, ids_by_kind[kind])[0] for kind in KINDS
    )
    assert result.question_ids == expected
    assert len(set(result.question_ids)) == len(result.question_ids)


def test_selected_ids_belong_to_original_pool_and_keep_rank_order():
    seed = "pool-seed"
    ids = [_qid(index + 1) for index in range(6)]
    pool = [Candidate(question_id, "choice", None) for question_id in ids]
    result = select_candidates(pool, Counts(choice=4), seed=seed)
    assert set(result.question_ids) <= set(ids)
    assert result.question_ids == _expected_order(seed, ids)[:4]
