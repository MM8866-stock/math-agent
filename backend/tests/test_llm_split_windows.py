"""B7: ownership is determined by source offsets, never by question numbers."""

from dataclasses import replace
import json

import pytest

from app.services.imports.source_spans import (
    SourceSpanValidationError,
    build_source_units,
    reconstruct_questions,
    validate_split_spans,
)
from app.services.imports.split_config import SplitLimits


def span(first, last=None, *, start=0, end=None, manifest):
    last = first if last is None else last
    return {
        "start_unit_id": f"u{first:06d}",
        "start_offset": start,
        "end_unit_id": f"u{last:06d}",
        "end_offset": len(manifest.units[last - 1].raw_text) if end is None else end,
    }


def question(identifier, source_range, *, contexts=(), complete=True, answer=None):
    return {
        "id": identifier,
        "question_no": "1",
        "stem_range": source_range,
        "answer_range": answer,
        "solution_range": None,
        "shared_context_ids": list(contexts),
        "complete": complete,
    }


def document(*questions, shared=(), excluded=(), answers=()):
    return {
        "schema_version": "production-split-v1",
        "questions": list(questions),
        "shared_contexts": list(shared),
        "excluded_ranges": list(excluded),
        "unmatched_answer_ranges": list(answers),
    }


def test_cross_window_question_has_one_owner():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("Intro\n1.A\nend\n2.B\n")
    limits = SplitLimits(core_tokens=10, context_tokens=10)
    plan = windows.plan_split_windows(manifest, limits)
    assert [(w.core_start, w.core_end) for w in plan.windows] == [(0, 10), (10, 18)]
    payload = document(
        question("a", span(2, 3, manifest=manifest)),
        question("b", span(4, manifest=manifest)),
        excluded=[{"range": span(1, manifest=manifest), "reason": "header"}],
    )
    first = windows.materialize_split_window(manifest, plan, 0, (), limits)
    r1 = windows.validate_split_window(manifest, first, payload)
    second = windows.materialize_split_window(manifest, plan, 1, (r1,), limits)
    r2 = windows.validate_split_window(manifest, second, payload, previous=(r1,))
    merged = windows.merge_split_windows(manifest, plan, (r1, r2), limits)
    result = reconstruct_questions(manifest, merged)
    assert len(result) == 2
    assert [r["markdown_span"] for r in result] == [
        {"start": 6, "end": 14},
        {"start": 14, "end": 18},
    ]
    assert result[0]["number"] == "1"
    assert result[1]["number"] == "2"  # Ignore the model's repeated question_no.


def test_conflicting_overlap_fails_without_text_dedup():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("1.A\nend\n1.B\n")
    limits = SplitLimits(core_tokens=8, context_tokens=20)
    plan = windows.plan_split_windows(manifest, limits)
    w0 = windows.materialize_split_window(manifest, plan, 0, (), limits)
    r0 = windows.validate_split_window(
        manifest, w0, document(question("a", span(1, 2, manifest=manifest)))
    )
    w1 = windows.materialize_split_window(manifest, plan, 1, (r0,), limits)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_BOUNDARY_CONFLICT"):
        windows.validate_split_window(
            manifest,
            w1,
            document(
                question("a", span(1, manifest=manifest)),
                question("b", span(2, 3, manifest=manifest)),
            ),
            previous=(r0,),
        )
    r1 = windows.validate_split_window(
        manifest,
        w1,
        document(question("b", span(3, manifest=manifest))),
        previous=(r0,),
    )
    result = reconstruct_questions(
        manifest, windows.merge_split_windows(manifest, plan, (r0, r1), limits)
    )
    assert len(result) == 2
    assert [q["number"] for q in result] == ["1", "1"]


def test_shared_context_registry_is_source_bound():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("Shared\n1.A\n2.B\n")
    limits = SplitLimits(core_tokens=11, context_tokens=20)
    plan = windows.plan_split_windows(manifest, limits)
    w0 = windows.materialize_split_window(manifest, plan, 0, (), limits)
    r0 = windows.validate_split_window(
        manifest,
        w0,
        document(
            question("a", span(2, manifest=manifest), contexts=["local"]),
            shared=[{"id": "local", "range": span(1, manifest=manifest)}],
        ),
    )
    w1 = windows.materialize_split_window(manifest, plan, 1, (r0,), limits)
    assert len(w1.context_ids) == 1
    assert "Shared" in json.dumps(w1.messages)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        windows.validate_split_window(
            manifest,
            w1,
            document(question("b", span(3, manifest=manifest), contexts=["foreign"])),
            previous=(r0,),
        )
    r1 = windows.validate_split_window(
        manifest,
        w1,
        document(question("b", span(3, manifest=manifest), contexts=w1.context_ids)),
        previous=(r0,),
    )
    result = reconstruct_questions(
        manifest, windows.merge_split_windows(manifest, plan, (r0, r1), limits)
    )
    assert [q["shared_context"] for q in result] == [["Shared\n"], ["Shared\n"]]
    other = build_source_units("Other!\n1.A\n2.B\n")
    assert windows.context_identifier(other, 0, 7) != w1.context_ids[0]


def test_separated_answers_are_associated_only_after_whole_document():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("1.A\n1.B\nAns1: X\n")
    limits = SplitLimits(core_tokens=8, context_tokens=0)
    plan = windows.plan_split_windows(manifest, limits)
    w0 = windows.materialize_split_window(manifest, plan, 0, (), limits)
    r0 = windows.validate_split_window(
        manifest,
        w0,
        document(
            question("a", span(1, manifest=manifest)),
            question("b", span(2, manifest=manifest)),
        ),
    )
    w1 = windows.materialize_split_window(manifest, plan, 1, (r0,), limits)
    r1 = windows.validate_split_window(
        manifest,
        w1,
        document(answers=[{"range": span(3, manifest=manifest), "question_no": "1"}]),
        previous=(r0,),
    )
    merged = windows.merge_split_windows(manifest, plan, (r0, r1), limits)
    assert len(merged.unmatched_answer_ranges) == 1
    assert [q["answer"] for q in reconstruct_questions(manifest, merged)] == [
        None,
        None,
    ]


def test_replan_invalidates_only_changed_dependencies():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("1.A\n2.B\ncontinued\n3.C\n")
    limits = SplitLimits(core_tokens=10, context_tokens=0)
    plan = windows.plan_split_windows(manifest, limits)
    first = windows.materialize_split_window(manifest, plan, 0, (), limits)
    plan = replace(plan, windows=(first, *plan.windows[1:]))
    current = windows.materialize_split_window(manifest, plan, 1, (), limits)
    plan = replace(plan, windows=(first, current, *plan.windows[2:]))
    replanned = windows.replan_split_window(manifest, plan, 1, limits)
    assert (
        replanned.windows[0].materialized_window_hash == first.materialized_window_hash
    )
    assert replanned.windows[1].core_start == current.core_start
    assert (
        replanned.windows[1].supersedes_window_hash == current.materialized_window_hash
    )
    assert replanned.windows[1].replan_index == 1
    assert replanned.planned_count == plan.planned_count + 1
    assert all(w.materialized_window_hash is None for w in replanned.windows[2:])
    expanded = windows.materialize_split_window(manifest, replanned, 1, (), limits)
    assert expanded.materialized_window_hash != current.materialized_window_hash
    assert expanded.visible_ranges[-1][1] > current.visible_ranges[-1][1]
    with pytest.raises(SourceSpanValidationError, match="SPLIT_BOUNDARY_UNRESOLVED"):
        windows.replan_split_window(manifest, replanned, 1, limits)


def test_input_budget_includes_all_serialized_messages_and_never_truncates_units():
    from app.services.imports import split_windows as windows
    from app.llm.execution import _input_units

    manifest = build_source_units(("甲" * 500 + "\r\n") * 8)
    limits = SplitLimits()
    plan = windows.plan_split_windows(manifest, limits, config_hash="a" * 64)
    assert plan.source_sha256 == manifest.source_sha256
    for index in range(len(plan.windows)):
        window = windows.materialize_split_window(manifest, plan, index, (), limits)
        encoded = json.dumps(window.messages, ensure_ascii=False, separators=(",", ":"))
        assert _input_units(encoded) <= limits.input_tokens
        assert all(u.raw_text.endswith("\r\n") for u in manifest.units)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_INPUT_TOO_LARGE"):
        windows.plan_split_windows(build_source_units("甲" * 5000), limits)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_WINDOW_LIMIT"):
        windows.plan_split_windows(manifest, replace_limits(limits, max_windows=1))


def replace_limits(limits, **values):
    return SplitLimits.model_validate({**limits.model_dump(), **values})


def test_window_validation_does_not_relax_sandbox_default_coverage():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("1.A\n2.B\n")
    payload = document(question("a", span(1, manifest=manifest)))
    with pytest.raises(SourceSpanValidationError, match="SPLIT_COVERAGE_GAP"):
        validate_split_spans(manifest, payload)
    limits = SplitLimits(core_tokens=4, context_tokens=0)
    plan = windows.plan_split_windows(manifest, limits)
    w = windows.materialize_split_window(manifest, plan, 0, (), limits)
    windows.validate_split_window(manifest, w, payload)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        windows.validate_split_window(
            manifest, w, document(question("b", span(2, manifest=manifest)))
        )


def test_redeclared_shared_material_reuses_its_source_identity():
    from app.services.imports import split_windows as windows

    manifest = build_source_units("Shared\n1.A\n2.B\n")
    limits = SplitLimits(core_tokens=11, context_tokens=20)
    plan = windows.plan_split_windows(manifest, limits)
    first = windows.materialize_split_window(manifest, plan, 0, (), limits)
    a = windows.validate_split_window(
        manifest,
        first,
        document(
            question("a", span(2, manifest=manifest), contexts=["local"]),
            shared=[{"id": "local", "range": span(1, manifest=manifest)}],
        ),
    )
    second = windows.materialize_split_window(manifest, plan, 1, (a,), limits)
    b = windows.validate_split_window(
        manifest,
        second,
        document(
            question("b", span(3, manifest=manifest), contexts=["renamed"]),
            shared=[{"id": "renamed", "range": span(1, manifest=manifest)}],
        ),
        previous=(a,),
    )
    merged = windows.merge_split_windows(manifest, plan, (a, b), limits)
    assert len(merged.shared_contexts) == 1
    assert len(reconstruct_questions(manifest, merged)) == 2
