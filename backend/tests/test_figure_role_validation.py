"""配图角色安全归一化：来源片段角色别名只在唯一且归属明确时归一化。

覆盖实际第2题材料形态（单一 question 片段承载四张题干图）以及别名、shared 归属、
未知值与类型、来源不匹配、重复片段，并确认规范角色与省略角色行为不变。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import uuid

import pytest

from app.models import CandidateStatus
from app.services.imports.mineru_reuse import TEXT_PROMPT
from app.services.imports.stages.extract import _strict_figure_refs, validate_visual_result
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions import review
from app.services.questions.source_review import content_hash_of
from tests.mineru_region_fixtures import candidate

HASH = "ab" * 32
PARTS = [
    {"part_id": "pstem", "role": "question", "page_no": 1},
    {"part_id": "panswer", "role": "answer", "page_no": 1},
    {"part_id": "psolution", "role": "solution", "page_no": 1},
]


def _asset(figure_id: str, source_part_id: str, **overrides) -> dict:
    asset = {
        "figure_id": figure_id,
        "source_part_id": source_part_id,
        "artifact_id": str(uuid.uuid4()),
        "sha256": HASH,
        "path": f"/api/v1/imports/job/question-source-bundles/q0002/figures/{figure_id}",
    }
    asset.update(overrides)
    return asset


def _bundle(**overrides) -> dict:
    """第2题形态：question 片段承载四张题干图，另有答案与解析片段。"""
    bundle = {
        "question_key": "q0002",
        "question_no": "2",
        "bundle_hash": HASH,
        "region_revision": 1,
        "answer_state": "selected",
        "solution_state": "selected",
        "parts": [dict(part) for part in PARTS],
        "figure_assets": [_asset(f"f{i}", "pstem") for i in range(4)],
    }
    bundle.update(overrides)
    return bundle


def _raw(**overrides) -> dict:
    raw = {
        "question_key": "q0002",
        "question_no": "2",
        "stem_markdown": "能正确表示集合 $M$ 和集合 $N$ 关系的Venn图(   ) .",
        "options": [],
        "answer": "B",
        "solution": "由 $x^{2}-x=0$ 得 $N=\\{0,1\\}$。",
        "formulas": [],
        "figure_refs": [],
        "source_refs": {
            "stem_markdown": ["pstem"],
            "options": [],
            "answer": ["panswer"],
            "solution": ["psolution"],
            "formulas": [],
        },
        "problems": [],
    }
    raw.update(overrides)
    return raw


def _reject(bundle: dict, raw: dict) -> ImportStageError:
    with pytest.raises(ImportStageError) as caught:
        validate_visual_result(bundle, raw, source_order=2)
    assert caught.value.code == "QUESTION_EXTRACT_INVALID"
    assert caught.value.safe_message in {"题目配图归属无效", "题目配图引用无效"}
    return caught.value


def test_question_alias_keeps_stem_text_and_all_four_figures():
    """题干图声明来源角色 question 时归一化为 stem，题干不占位、四图全保留。"""
    bundle = _bundle()
    refs = [
        {"figure_id": asset["figure_id"], "source_part_id": asset["source_part_id"], "role": "question"}
        for asset in bundle["figure_assets"]
    ]
    result = validate_visual_result(bundle, _raw(figure_refs=refs), source_order=2)
    assert len(result["figure_refs"]) == 4
    assert [ref["role"] for ref in result["figure_refs"]] == ["stem"] * 4
    assert result["stem_markdown"].startswith("能正确表示集合")
    assert result["stem_markdown"] != "（题干未识别）"
    assert [ref["figure_id"] for ref in result["figure_refs"]] == ["f0", "f1", "f2", "f3"]


def test_answer_alias_normalizes_to_solution():
    """答案片段承载的配图声明来源角色 answer 时归一化为 solution。"""
    bundle = _bundle(
        parts=[{"part_id": "panswer", "role": "answer", "page_no": 1}],
        figure_assets=[_asset("fa", "panswer")],
    )
    raw = _raw(
        figure_refs=[{"figure_id": "fa", "source_part_id": "panswer", "role": "answer"}],
        source_refs={"stem_markdown": [], "options": [], "answer": ["panswer"], "solution": [], "formulas": []},
    )
    result = validate_visual_result(bundle, raw, source_order=2)
    assert result["figure_refs"][0]["role"] == "solution"


def test_shared_alias_normalizes_only_with_single_attribution():
    """shared 片段仅在来源引用唯一归属时才归一化。"""
    bundle = _bundle(
        parts=[{"part_id": "pshared", "role": "shared", "page_no": 1}],
        figure_assets=[_asset("fs", "pshared")],
    )
    raw = _raw(
        figure_refs=[{"figure_id": "fs", "source_part_id": "pshared", "role": "shared"}],
        source_refs={"stem_markdown": ["pshared"], "options": [], "answer": [], "solution": [], "formulas": []},
    )
    result = validate_visual_result(bundle, raw, source_order=2)
    assert result["figure_refs"][0]["role"] == "stem"


def test_shared_conflict_or_missing_attribution_is_rejected():
    """shared 归属冲突或没有引用归属时拒绝，不臆测角色。"""
    bundle = _bundle(
        parts=[{"part_id": "pshared", "role": "shared", "page_no": 1}],
        figure_assets=[_asset("fs", "pshared")],
    )
    conflict = _raw(
        figure_refs=[{"figure_id": "fs", "source_part_id": "pshared", "role": "shared"}],
        source_refs={"stem_markdown": ["pshared"], "options": [], "answer": ["pshared"], "solution": [], "formulas": []},
    )
    _reject(bundle, conflict)
    orphan = _raw(
        figure_refs=[{"figure_id": "fs", "source_part_id": "pshared", "role": "shared"}],
        source_refs={"stem_markdown": [], "options": [], "answer": [], "solution": [], "formulas": []},
    )
    _reject(bundle, orphan)


def test_alias_must_match_unique_confirmed_source_role():
    """别名与唯一确认片段角色不一致时拒绝。"""
    bundle = _bundle(
        parts=[{"part_id": "p1", "role": "answer", "page_no": 1}],
        figure_assets=[_asset("f1", "p1")],
    )
    raw = _raw(
        figure_refs=[{"figure_id": "f1", "source_part_id": "p1", "role": "question"}],
        source_refs={"stem_markdown": [], "options": [], "answer": ["p1"], "solution": [], "formulas": []},
    )
    _reject(bundle, raw)


def test_unknown_role_values_are_rejected():
    """非来源角色的未知取值继续拒绝。"""
    bundle = _bundle()
    for value in ("figure", "continuation", "answer_solution", "Question", "stem_figure", "stem "):
        raw = _raw(figure_refs=[{"figure_id": "f0", "source_part_id": "pstem", "role": value}])
        _reject(bundle, raw)


def test_non_string_role_values_are_rejected():
    """非字符串角色继续拒绝。"""
    bundle = _bundle()
    for value in (123, True, ["stem"], {"role": "stem"}):
        raw = _raw(figure_refs=[{"figure_id": "f0", "source_part_id": "pstem", "role": value}])
        _reject(bundle, raw)


def test_alias_does_not_bypass_unknown_or_mismatched_reference():
    """别名不放过未知图、来源不匹配或跨题引用。"""
    bundle = _bundle()
    _reject(bundle, _raw(figure_refs=[{"figure_id": "not-confirmed", "source_part_id": "pstem", "role": "question"}]))
    _reject(bundle, _raw(figure_refs=[{"figure_id": "q0001-f1", "source_part_id": "pstem", "role": "question"}]))
    _reject(bundle, _raw(figure_refs=[{"figure_id": "f0", "source_part_id": "panswer", "role": "question"}]))


def test_duplicate_source_part_is_rejected_even_with_alias():
    """同一 part_id 出现多个片段时归属不唯一，别名也不接受。"""
    bundle = _bundle(
        parts=[{"part_id": "pstem", "role": "question", "page_no": 1},
               {"part_id": "pstem", "role": "question", "page_no": 1}],
        figure_assets=[_asset("f0", "pstem")],
    )
    raw = _raw(
        figure_refs=[{"figure_id": "f0", "source_part_id": "pstem", "role": "question"}],
        source_refs={"stem_markdown": ["pstem"], "options": [], "answer": [], "solution": [], "formulas": []},
    )
    _reject(bundle, raw)


def test_canonical_and_omitted_roles_are_unchanged():
    """规范角色 stem/solution 与省略角色的既有行为保持不变。"""
    bundle = _bundle()
    omitted = validate_visual_result(
        bundle, _raw(figure_refs=[{"figure_id": "f0", "source_part_id": "pstem"}]), source_order=2
    )
    assert omitted["figure_refs"][0]["role"] == "stem"
    canonical = validate_visual_result(
        bundle, _raw(figure_refs=[{"figure_id": "f0", "source_part_id": "pstem", "role": "stem"}]), source_order=2
    )
    assert canonical["figure_refs"][0]["role"] == "stem"
    solution_bundle = _bundle(
        parts=[{"part_id": "psolution", "role": "solution", "page_no": 1}],
        figure_assets=[_asset("fs", "psolution")],
    )
    solved = validate_visual_result(
        solution_bundle,
        _raw(
            figure_refs=[{"figure_id": "fs", "source_part_id": "psolution", "role": "solution"}],
            source_refs={"stem_markdown": [], "options": [], "answer": [], "solution": ["psolution"], "formulas": []},
        ),
        source_order=2,
    )
    assert solved["figure_refs"][0]["role"] == "solution"


def test_strict_figure_refs_normalizes_alias_in_place():
    """共用校验器 _strict_figure_refs 直接接受别名并给出规范角色。"""
    bundle = _bundle()
    refs, missing = _strict_figure_refs(
        [{"figure_id": "f0", "source_part_id": "pstem", "role": "question"}],
        bundle,
        {part["part_id"] for part in bundle["parts"]},
        {"stem_markdown": ["pstem"], "options": [], "answer": [], "solution": [], "formulas": []},
    )
    assert missing is False
    assert refs == [{
        "figure_id": "f0",
        "source_part_id": "pstem",
        "artifact_id": bundle["figure_assets"][0]["artifact_id"],
        "role": "stem",
        "path": bundle["figure_assets"][0]["path"],
    }]


def test_text_prompt_separates_source_and_figure_roles():
    """文本结构化提示词区分来源片段角色与配图角色，配图只输出 stem/solution。"""
    assert "figure_refs.role 只用 stem 或 solution" in TEXT_PROMPT
    assert "来源片段角色" in TEXT_PROMPT
    assert "parts" in TEXT_PROMPT


class _FakeDB:
    """记录执行过的语句，模拟异步数据库会话。"""

    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        """记录传入的语句。"""
        self.statements.append(statement)

    async def flush(self):
        """flush 为空实现，仅满足会话接口。"""
        pass


def test_role_only_edit_preserves_vector_but_revokes_approval(monkeypatch):
    """校验只改图片角色时保留向量但撤销人工审批。"""
    row = candidate()
    db = _FakeDB()

    async def authorize(*args):
        pass

    async def validate(*args, **kwargs):
        return args[1]

    async def audit(*args, **kwargs):
        pass

    monkeypatch.setattr(review, "authorize_review_candidate", authorize)
    monkeypatch.setattr(review, "validate_question_figures", validate)
    monkeypatch.setattr(review, "append_review_audit", audit)
    changed = [{**row.figures[0], "role": "solution"}]
    _, vector_changed = asyncio.run(
        review.update_candidate(
            db, candidate=row, values={"figures": changed}, identity=SimpleNamespace()
        )
    )
    assert vector_changed is False
    assert db.statements == []
    assert row.embedding_status == "succeeded"
    assert row.content_fingerprint == "original-fingerprint"
    assert row.status is CandidateStatus.review_required
    assert "human_approval" not in row.split_evidence
    assert row.split_evidence["content_hash"] == content_hash_of(row)


def test_stem_edit_still_invalidates_vector(monkeypatch):
    """校验题干被修改时向量失效。"""
    row = candidate()
    db = _FakeDB()

    async def authorize(*args):
        pass

    async def audit(*args, **kwargs):
        pass

    monkeypatch.setattr(review, "authorize_review_candidate", authorize)
    monkeypatch.setattr(review, "append_review_audit", audit)
    _, vector_changed = asyncio.run(
        review.update_candidate(
            db, candidate=row, values={"stem_text": "新题干"}, identity=SimpleNamespace()
        )
    )
    assert vector_changed is True
    assert len(db.statements) == 1
    assert row.embedding_status == "stale"
    assert row.content_fingerprint != "original-fingerprint"
    assert row.status is CandidateStatus.review_required
