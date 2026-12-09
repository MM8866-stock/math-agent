"""上游显式图片归属合同：纯函数、无数据库/模型/服务副作用。"""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from app.services.imports.block_field_assembly import assemble_fields, assembled_source_states
from app.services.imports.layout_config import (
    mineru_layout_config, mineru_layout_config_v4, supported_mineru_layout_config,
)
from app.services.imports.layout_graphic_semantics import (
    GRAPHIC_SEMANTICS_VERSION as MARKER, LABEL_SCHEMA_VERSION_V5 as V5,
    GraphicSemanticsVersionError, labels_graphic_semantics_version,
    revise_manual_graphic_binding,
)
from app.services.imports.layout_labels import manifest_from_block_labels, validate_block_labels_v4
from app.services.imports.layout_labels_v5 import V5_INSTRUCTION, validate_block_labels_v5
from app.services.imports.mineru_reuse_content import ReuseUnavailable
from app.services.imports.stages.prepare_pdf import ImportStageError
from tests.test_block_role_cross_part_image_options import sample as option_sample, publish_gate
from tests.test_block_role_solution_figures import sample as solution_sample
from tests.test_region_layout_labels import _label_gateway, _locate_env, v4_sample


def wire_sample():
    blocks, payload = v4_sample()
    payload["schema_version"] = V5
    for key in ("questions", "shared_materials"):
        for owner in payload[key]:
            owner["graphic_bindings"] = []
    payload["questions"][0]["graphic_bindings"] = [{"block_id": "f", "field": "solution"}]
    return blocks, payload


def explicit_sample(factory=solution_sample, *, field="solution"):
    bundle, content = factory()
    bundle["graphic_semantics_version"] = content["graphic_semantics_version"] = MARKER
    rows = {(row["part_id"], row["block_id"]): row for row in bundle["block_roles"]}
    for block in content["blocks"]:
        if block["role"] not in {"figure", "table"}:
            continue
        updates = {"graphic_field": field}
        if field == "option":
            updates["option_label"] = block["block_id"].removeprefix("f-").upper()
        block.update(updates)
        rows[(block["part_id"], block["block_id"])].update(updates)
    return bundle, content


def no_legacy_guesses(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("新通道不得调用历史图片语义猜测")
    for name in ("_graphic_option_segments", "_cross_part_graphic_bindings", "_solution_graphic_segments"):
        monkeypatch.setattr(f"app.services.imports.block_field_assembly.{name}", forbidden)


def test_current_only_changes_schema_and_keeps_frozen_v4_parameters():
    old, current = mineru_layout_config_v4(), mineru_layout_config()
    assert current == {
        **old,
        "label_schema_version": "question-block-labels-v6",
        "label_contract_version": "source-complete-v2",
    }
    assert old["label_schema_version"] == "question-block-labels-v4"
    assert supported_mineru_layout_config(old) and supported_mineru_layout_config(current)
    changed = deepcopy(current)
    changed["budgets"]["label_attempts"] += 1
    assert not supported_mineru_layout_config(changed)
    current["crop_padding"]["right"] = -1
    assert mineru_layout_config_v4()["crop_padding"]["right"] == 20


def test_v5_exact_binding_and_v4_stays_a_separate_wire():
    blocks, payload = wire_sample()
    labels, _, _, error = validate_block_labels_v5(payload, blocks)
    assert error is None
    assert {row["label_schema_version"] for row in labels.values()} == {V5}
    assert labels["f"]["graphic_field"] == "solution"
    assert "graphic_field" not in labels["a"]
    assert validate_block_labels_v4(payload, blocks)[0] is None
    old_blocks, old_payload = v4_sample()
    old = validate_block_labels_v4(old_payload, old_blocks)[0]
    assert all("label_schema_version" not in row and "graphic_field" not in row for row in old.values())
    assert labels_graphic_semantics_version(old) is None
    assert labels_graphic_semantics_version(labels) == MARKER


@pytest.mark.parametrize("case", ["owner_list_missing", "omitted", "duplicate", "foreign", "non_graphic",
                                  "bad_field", "missing_label", "bad_label", "stray_label", "coordinate", "shared_solution"])
def test_v5_rejects_incomplete_or_fabricated_graphic_relations(case):
    blocks, payload = wire_sample()
    owner = payload["questions"][0]
    binding = owner["graphic_bindings"][0]
    if case == "owner_list_missing":
        owner.pop("graphic_bindings")
    elif case == "omitted":
        owner["graphic_bindings"] = []
    elif case == "duplicate":
        owner["graphic_bindings"].append(deepcopy(binding))
    elif case == "foreign":
        owner["graphic_bindings"] = []
        payload["questions"][1]["graphic_bindings"] = [binding]
    elif case == "non_graphic":
        owner["graphic_bindings"].append({"block_id": "a", "field": "stem"})
    elif case == "bad_field":
        binding["field"] = "answer"
    elif case in {"missing_label", "bad_label"}:
        binding["field"] = "option"
        if case == "bad_label":
            binding["option_label"] = "I"
    elif case == "stray_label":
        binding["option_label"] = "A"
    elif case == "coordinate":
        binding["rect"] = [0, 0, 10, 10]
    else:
        payload["shared_materials"][0]["blocks"]["figure"] = owner["blocks"].pop("figure")
        owner["graphic_bindings"] = []
        payload["shared_materials"][0]["graphic_bindings"] = [binding]
    assert validate_block_labels_v5(payload, blocks)[0] is None


def test_v5_allows_multiple_images_for_one_option_and_keeps_unknown_explicit():
    blocks, payload = wire_sample()
    graphic = deepcopy(blocks[2])
    graphic.update(id="f2", block_id="f2")
    blocks.append(graphic)
    owner = payload["questions"][0]
    owner["blocks"]["figure"].append("f2")
    owner["graphic_bindings"] = [{"block_id": key, "field": "option", "option_label": "A"} for key in ("f", "f2")]
    labels, _, _, error = validate_block_labels_v5(payload, blocks)
    assert error is None and labels["f"]["option_label"] == labels["f2"]["option_label"] == "A"
    owner["graphic_bindings"][1] = {"block_id": "f2", "field": "unknown"}
    assert validate_block_labels_v5(payload, blocks)[0]["f2"]["graphic_field"] == "unknown"


def test_v5_geometry_does_not_assign_unresolved_figures(monkeypatch):
    blocks, payload = wire_sample()
    payload["questions"][0]["blocks"].pop("figure")
    payload["questions"][0]["graphic_bindings"] = []
    payload["unresolved"].append({"block_id": "f", "role": "unknown"})
    monkeypatch.setattr("app.services.imports.layout_geometry._assign_unique_figures",
                        lambda *args, **kwargs: pytest.fail("v5不应猜测未归属图片"))
    manifest, extra = manifest_from_block_labels(payload, blocks, label_schema_version=V5)
    assert manifest is not None
    assert extra["labels"]["f"]["owner_type"] == "unresolved"
    assert extra["labels"]["f"]["graphic_field"] == "unknown"
    assert not any("f" in part["block_ids"] for question in manifest["questions"] for part in question["parts"])


@pytest.mark.parametrize("version", [None, "question-block-labels-v9"])
def test_mixed_or_unknown_verified_label_versions_are_rejected(version):
    labels = {"a": {"label_schema_version": V5}, "f": {"label_schema_version": version}}
    with pytest.raises(GraphicSemanticsVersionError):
        labels_graphic_semantics_version(labels)


def test_v5_solution_figure_uses_binding_not_page_geometry_or_list_order(monkeypatch):
    no_legacy_guesses(monkeypatch)
    bundle, content = explicit_sample()
    content["blocks"].reverse()
    bundle["parts"].reverse()
    out = assemble_fields(bundle, content)
    assert out["figure_refs"] == [{"figure_id": "f1", "source_part_id": "p-fig", "role": "solution"}]
    assert "p-fig" in out["source_refs"]["solution"] and "p-fig" not in out["source_refs"]["stem_markdown"]
    assert out["assembly"]["model_calls"] == 0
    assert any(row["field"] == "solution" and row["block_id"] == "b-fig" for row in out["assembly"]["field_sources"])
    student = assemble_fields(bundle, content, source_edition="student")
    assert student["figure_refs"] == [] and student["solution"] == ""


def test_explicit_solution_graphic_can_correct_only_coarse_absent_state():
    bundle, content = explicit_sample()
    bundle["solution_state"] = "source_absent"
    out = assemble_fields(bundle, content)
    assert assembled_source_states(bundle, out["assembly"], out["source_refs"])["solution"] == "selected"
    bundle["solution_state"] = "not_selected"
    assert assembled_source_states(bundle, out["assembly"], out["source_refs"])["solution"] == "not_selected"


def test_v5_four_options_bind_by_label_even_with_shuffled_parts_and_assets(monkeypatch):
    no_legacy_guesses(monkeypatch)
    bundle, content = explicit_sample(option_sample, field="option")
    content["blocks"] = [row for row in content["blocks"] if row["role"] != "option"]
    content["blocks"].reverse()
    bundle["parts"].reverse()
    bundle["figure_assets"].reverse()
    out = assemble_fields(bundle, content)
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    assert {row["option_label"]: row["figure_id"] for row in out["figure_refs"]} == {
        label: f"fig-{label.lower()}" for label in "ABCD"}
    assert all(row["role"] == "stem" for row in out["figure_refs"])
    _, _, blocked = publish_gate(out, bundle)
    assert blocked is None


@pytest.mark.parametrize("case", ["unknown", "wrong_owner", "outside_selection", "content_conflict", "missing_binding"])
def test_v5_unsafe_or_unknown_graphics_never_default_to_stem(case):
    bundle, content = explicit_sample()
    row = next(row for row in bundle["block_roles"] if row["block_id"] == "b-fig")
    block = next(row for row in content["blocks"] if row["block_id"] == "b-fig")
    if case == "unknown":
        row["graphic_field"] = block["graphic_field"] = "unknown"
    elif case == "wrong_owner":
        row["owner_key"] = block["owner_key"] = "other-question"
    elif case == "outside_selection":
        row["selection_rect"] = block["selection_rect"] = [186.87, 287.84, 200.0, 300.0]
    elif case == "content_conflict":
        block["graphic_field"] = "stem"
    else:
        row.pop("graphic_field")
        block.pop("graphic_field")
    out = assemble_fields(bundle, content)
    assert out["figure_refs"] == []
    assert "figure_binding_unresolved" in out["problems"]
    assert "p-fig" not in out["source_refs"]["stem_markdown"]


@pytest.mark.parametrize("case", ["bundle_marker", "content_marker", "missing_marker", "hash"])
def test_v5_marker_or_hash_conflicts_do_not_downgrade_to_legacy(case):
    bundle, content = explicit_sample()
    if case == "bundle_marker":
        bundle["graphic_semantics_version"] = "llm-graphic-bindings-v2"
    elif case == "content_marker":
        content.pop("graphic_semantics_version")
    elif case == "missing_marker":
        bundle.pop("graphic_semantics_version")
        content.pop("graphic_semantics_version")
    else:
        content["bundle_hash"] = "00" * 32
    with pytest.raises(ReuseUnavailable) as caught:
        assemble_fields(bundle, content)
    assert caught.value.code == "REUSE_VERSION_INVALID"


def test_text_block_with_embedded_image_preserves_text_without_inventing_a_binding():
    bundle, content = explicit_sample()
    row = next(row for row in bundle["block_roles"] if row["block_id"] == "b-fig")
    block = next(row for row in content["blocks"] if row["block_id"] == "b-fig")
    row["role"] = block["role"] = "question_body"
    row.pop("graphic_field")
    block.pop("graphic_field")
    prefix = "必要的题干正文。"
    block["markdown"] = prefix + block["markdown"]
    image = block["spans"][0]
    image["start"] += len(prefix)
    image["end"] += len(prefix)
    block["spans"].insert(0, {**image, "start": 0, "end": len(prefix), "type": "text", "figure_id": None,
                              "source_atom": "text-atom"})
    out = assemble_fields(bundle, content)
    assert prefix in out["stem_markdown"]
    assert out["figure_refs"] == [] and "figure_binding_unresolved" in out["problems"]


@pytest.mark.parametrize("role,expected", [("solution", "solution"), ("answer", "solution"), ("question_body", "stem"), ("figure", "unknown")])
def test_manual_semantic_role_changes_clear_stale_option_label(role, expected):
    previous = {"label_schema_version": V5, "owner_type": "question", "owner_key": "q0001",
                "role": "figure", "graphic_field": "option", "option_label": "A"}
    label = {**previous, "role": role}
    revise_manual_graphic_binding(label, previous, graphic=True, role_changed=True)
    assert label["graphic_field"] == expected and "option_label" not in label
    untouched = deepcopy(previous)
    revise_manual_graphic_binding(untouched, previous, graphic=True)
    assert untouched == previous


def test_v5_truncation_stops_after_one_request(monkeypatch):
    blocks, payload = wire_sample()
    gateway = _label_gateway(json.dumps(payload)[:40], finish_reason="length")
    layout, attempt = _locate_env(monkeypatch, blocks, gateway, label_attempts=3)
    attempt["stage_inputs"]["layout_config"]["label_schema_version"] = V5
    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")
    assert caught.value.code == "REGION_LAYOUT_OUTPUT_TOO_LARGE" and not caught.value.retryable
    assert gateway.instructions == [V5_INSTRUCTION] and attempt["external_calls"] == 1


def test_manual_part_roundtrip_keeps_revision_evidence_without_client_source():
    from app.services.imports.layout_evidence import recompute_effective_regions
    from app.services.imports.mineru_reuse_labels import question_block_roles
    from app.services.imports.question_regions import parse_region_manifest

    blocks = [
        {"id": "b0", "kind": "text", "page_no": 1, "rect": [100, 100, 400, 200], "text": "1. statement"},
        {"id": "b1", "kind": "figure", "page_no": 1, "rect": [600, 600, 800, 800], "text": ""},
    ]
    payload = {"schema_version": V5, "questions": [{"question_key": "q1", "question_no": "1",
               "shared_material_keys": [], "blocks": {"question_start": ["b0"], "figure": ["b1"]},
               "graphic_bindings": [{"block_id": "b1", "field": "option", "option_label": "C"}]}],
               "shared_materials": [], "excluded": [], "unresolved": []}
    initial, extras = manifest_from_block_labels(payload, blocks, label_schema_version=V5)
    labels = extras["labels"]

    def binding(manifest):
        question = manifest["questions"][0]
        return next(row for row in question_block_roles(question, question["parts"], labels, manifest)
                    if row["block_id"] == "b1")

    def revised(previous, *, role=None):
        requested = deepcopy(previous)
        part = next(part for part in requested["questions"][0]["parts"] if "b1" in part["block_ids"])
        part.pop("source", None)
        part.pop("manual_role", None)
        if role is not None:
            part["role"] = role
        part["rect"][2] -= 1
        parsed = parse_region_manifest(requested, page_count=1)
        return recompute_effective_regions(parsed, blocks, labels, page_count=1,
                                           previous_manifest=previous)["manifest"]

    geometry = revised(initial)
    assert binding(geometry)["option_label"] == "C"
    solution = revised(geometry, role="solution")
    assert binding(solution)["graphic_field"] == "solution"
    returned = revised(solution, role="figure")
    assert binding(returned)["graphic_field"] == "unknown" and "option_label" not in binding(returned)
    reopened = recompute_effective_regions(returned, blocks, labels, page_count=1,
                                          previous_manifest=returned)["manifest"]
    final = revised(reopened)
    assert binding(final)["graphic_field"] == "unknown"
    part = next(part for part in final["questions"][0]["parts"] if "b1" in part["block_ids"])
    assert part["manual_role"] == "figure"
    override = deepcopy(final)
    override["block_overrides"] = [{"block_id": "b1", "role": "solution", "reason": "人工明确归解析"}]
    effective = recompute_effective_regions(override, blocks, labels, page_count=1,
                                            previous_manifest=final)
    question = effective["manifest"]["questions"][0]
    row = next(row for row in question_block_roles(question, question["parts"], effective["labels"],
                                                  effective["manifest"]) if row["block_id"] == "b1")
    assert row["graphic_field"] == "solution" and "option_label" not in row


def _private_explicit_fixture(variable, *, option_labels=None):
    path = os.environ.get(variable)
    if not path:
        pytest.skip(f"需要私有离线材料环境变量 {variable}")
    data = json.loads(Path(path).read_text())
    bundle, content = deepcopy(data["bundle"]), deepcopy(data["content"])
    bundle["graphic_semantics_version"] = content["graphic_semantics_version"] = MARKER
    rows = {(row["part_id"], row["block_id"]): row for row in bundle["block_roles"]}
    for block in content["blocks"]:
        if block["role"] not in {"figure", "table"}:
            continue
        # 离线注入已经人工核对的上游声明，验证消费而非宣称模型准确率。
        update = {"graphic_field": "solution"}
        if option_labels is not None:
            figure_id = next(span["figure_id"] for span in block["spans"] if span.get("figure_id"))
            update = {"graphic_field": "option", "option_label": option_labels[figure_id]}
        block.update(update)
        rows[(block["part_id"], block["block_id"])].update(update)
    from app.services.imports.question_source_bundle import compute_bundle_hash
    bundle["bundle_hash"] = compute_bundle_hash(bundle)
    content["bundle_hash"] = bundle["bundle_hash"]
    return bundle, content


def test_private_q12_uses_upstream_solution_binding_and_hides_for_student(monkeypatch):
    no_legacy_guesses(monkeypatch)
    bundle, content = _private_explicit_fixture("MATHAGENT_SOLUTION_FIGURE_FIXTURE")
    expected = {row["figure_id"] for row in bundle["figure_assets"]}
    teacher = assemble_fields(bundle, content, source_edition="teacher")
    assert {row["figure_id"] for row in teacher["figure_refs"]} == expected
    assert all(row["role"] == "solution" for row in teacher["figure_refs"])
    source_part = content["figure_sources"][0]["part_id"]
    assert source_part in teacher["source_refs"]["solution"]
    assert source_part not in teacher["source_refs"]["stem_markdown"]
    assert teacher["problems"] == [] and teacher["assembly"]["model_calls"] == 0
    student = assemble_fields(bundle, content, source_edition="student")
    assert student["figure_refs"] == [] and student["answer"] == student["solution"] == ""


def test_private_four_option_figures_use_explicit_labels_not_reading_order(monkeypatch):
    no_legacy_guesses(monkeypatch)
    expected = {"fbd4a693163e20836": "A", "f6cf784980870893d": "B",
                "fe1f55c61d53bd3f1": "C", "f9a190a8bbb91a209": "D"}
    bundle, content = _private_explicit_fixture("MATHAGENT_OPTION_FIXTURE", option_labels=expected)
    baseline = assemble_fields(bundle, content, source_edition="teacher")
    bundle["parts"].reverse()
    bundle["figure_assets"].reverse()
    bundle["block_roles"].reverse()
    shuffled = assemble_fields(bundle, content, source_edition="teacher")
    assert {row["figure_id"]: row["option_label"] for row in shuffled["figure_refs"]} == expected
    assert shuffled["stem_markdown"] == baseline["stem_markdown"]
    assert shuffled["answer"] == baseline["answer"] and shuffled["solution"] == baseline["solution"]
    _, _, error = publish_gate(shuffled, bundle)
    assert error is None and shuffled["problems"] == []
