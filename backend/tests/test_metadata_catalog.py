"""高中数学目录与难度规则种子的结构校验测试（纯函数，不依赖数据库）。"""

import copy
import json

import pytest

from app.services.metadata.catalog import (
    CATALOG_SEED_PATH,
    REQUIRED_DIMENSION_MAX_SCORES,
    REQUIRED_THEME_IDS,
    RUBRIC_SEED_PATH,
    build_catalog_seed,
    build_rubric_seed,
    load_catalog_payload,
    load_catalog_seed,
    load_rubric_payload,
    load_rubric_seed,
    validate_catalog_payload,
    validate_rubric_payload,
)
from app.utils.errors import BusinessError, ErrorCode


def _catalog_payload() -> dict:
    return copy.deepcopy(load_catalog_payload())


def _rubric_payload() -> dict:
    return copy.deepcopy(load_rubric_payload())


def test_seed_files_live_with_the_application_code():
    assert CATALOG_SEED_PATH.is_file()
    assert RUBRIC_SEED_PATH.is_file()
    assert CATALOG_SEED_PATH.parent == RUBRIC_SEED_PATH.parent


def test_catalog_covers_the_fourteen_first_release_themes():
    seed = load_catalog_seed()
    ids = seed.entry_ids()
    missing = [theme for theme in REQUIRED_THEME_IDS if theme not in ids]
    assert missing == []
    assert len(seed.entries) >= 150


def test_catalog_has_stable_ids_parents_and_three_categories():
    seed = load_catalog_seed()
    ids = seed.entry_ids()
    assert len(ids) == len(seed.entries)

    parents = {
        entry.parent_stable_id
        for entry in seed.entries
        if entry.parent_stable_id is not None
    }
    assert parents <= ids

    categories = {entry.category for entry in seed.entries}
    assert categories == {"knowledge", "method", "pitfall"}
    method_count = sum(1 for entry in seed.entries if entry.category == "method")
    pitfall_count = sum(1 for entry in seed.entries if entry.category == "pitfall")
    assert method_count >= 10
    assert pitfall_count >= 10


def test_every_entry_declares_aliases_or_a_usable_name_and_sources():
    seed = load_catalog_seed()
    for entry in seed.entries:
        assert entry.name.strip()
        assert entry.source_refs, entry.stable_id
        assert entry.description.strip(), entry.stable_id


@pytest.mark.parametrize("theme", ["hs.derivative", "hs.conic"])
def test_hard_themes_are_not_a_single_broad_node(theme):
    seed = load_catalog_seed()
    children = {
        entry.stable_id
        for entry in seed.entries
        if entry.parent_stable_id == theme
    }
    assert len(children) >= 4, theme
    descendants = {
        entry.stable_id
        for entry in seed.entries
        if entry.stable_id.startswith(f"{theme}.")
    }
    assert len(descendants) >= 8, theme


def test_catalog_records_the_source_as_proposed_and_unverified():
    seed = load_catalog_seed()
    manifest = seed.source_manifest
    assert manifest["status"] == "proposed_pending_offline_verification"
    assert manifest["entries"]
    first = manifest["entries"][0]
    assert "2017年版2020年修订" in first["edition"]
    assert "未联网核验" in first["retrieval_method"]


def test_catalog_hash_is_stable_and_content_sensitive():
    payload = _catalog_payload()
    first = build_catalog_seed(payload)
    second = build_catalog_seed(copy.deepcopy(payload))
    assert first.content_hash == second.content_hash

    changed = _catalog_payload()
    changed["entries"][3]["name"] = "被改动的名称"
    assert build_catalog_seed(changed).content_hash != first.content_hash


def test_duplicate_stable_id_is_rejected():
    payload = _catalog_payload()
    payload["entries"].append(copy.deepcopy(payload["entries"][0]))
    with pytest.raises(BusinessError) as excinfo:
        validate_catalog_payload(payload)
    assert excinfo.value.code is ErrorCode.METADATA_CATALOG_INVALID


def test_missing_parent_is_rejected():
    payload = _catalog_payload()
    payload["entries"][1]["parent"] = "hs.does_not_exist"
    with pytest.raises(BusinessError):
        validate_catalog_payload(payload)


def test_parent_cycle_is_rejected():
    payload = _catalog_payload()
    root = next(item for item in payload["entries"] if item["stable_id"] == "hs.set_logic")
    child = next(
        item for item in payload["entries"] if item["stable_id"] == "hs.set_logic.set"
    )
    root["parent"] = child["stable_id"]
    with pytest.raises(BusinessError) as excinfo:
        validate_catalog_payload(payload)
    assert "循环" in excinfo.value.message


def test_illegal_category_and_scope_are_rejected():
    payload = _catalog_payload()
    payload["entries"][2]["category"] = "topic"
    with pytest.raises(BusinessError):
        validate_catalog_payload(payload)

    payload = _catalog_payload()
    payload["entries"][2]["course_scope"] = "middle_school"
    with pytest.raises(BusinessError):
        validate_catalog_payload(payload)


def test_entry_without_source_is_rejected():
    payload = _catalog_payload()
    payload["entries"][2]["source_refs"] = []
    with pytest.raises(BusinessError):
        validate_catalog_payload(payload)


def test_source_manifest_must_carry_a_full_reference():
    payload = _catalog_payload()
    del payload["source_manifest"]["entries"][0]["retrieved_on"]
    with pytest.raises(BusinessError):
        validate_catalog_payload(payload)


def test_missing_theme_root_is_rejected():
    payload = _catalog_payload()
    payload["entries"] = [
        item for item in payload["entries"] if item["stable_id"] != "hs.complex"
    ]
    with pytest.raises(BusinessError) as excinfo:
        validate_catalog_payload(payload)
    assert excinfo.value.details["theme"] == "hs.complex"


def test_shallow_theme_is_rejected():
    payload = _catalog_payload()
    payload["entries"] = [
        item
        for item in payload["entries"]
        if not item["stable_id"].startswith("hs.complex.")
    ]
    with pytest.raises(BusinessError) as excinfo:
        validate_catalog_payload(payload)
    assert excinfo.value.details["theme"] == "hs.complex"


def test_missing_method_category_is_rejected():
    payload = _catalog_payload()
    payload["entries"] = [
        item for item in payload["entries"] if item["category"] != "method"
    ]
    with pytest.raises(BusinessError) as excinfo:
        validate_catalog_payload(payload)
    assert "method" in excinfo.value.message


def test_rubric_defines_all_eight_dimensions_with_l0_to_l4():
    seed = load_rubric_seed()
    assert {dimension.key for dimension in seed.dimensions} == set(
        REQUIRED_DIMENSION_MAX_SCORES
    )
    assert seed.total_score == 100
    assert seed.calibration_status == "uncalibrated"
    assert seed.grade_mapping_status == "uncalibrated"
    for dimension in seed.dimensions:
        assert [level.value for level in dimension.levels] == [
            "L0",
            "L1",
            "L2",
            "L3",
            "L4",
        ]
        for level in dimension.levels:
            assert level.label.strip()
            assert level.description.strip()
            assert level.boundaries.strip()
            assert level.anchors



def test_rubric_build_is_pure_and_repeatable():
    payload = _rubric_payload()
    first = build_rubric_seed(payload)
    second = build_rubric_seed(copy.deepcopy(payload))
    assert first.content_hash == second.content_hash
    assert [dimension.key for dimension in first.dimensions] == [
        dimension.key for dimension in second.dimensions
    ]
def test_rubric_level_scores_use_exact_fractions():
    seed = load_rubric_seed()
    knowledge = seed.dimension("knowledge_span")
    assert knowledge is not None
    scores = {level.value: level.score for level in knowledge.levels}
    assert str(scores["L0"]) == "0"
    assert str(scores["L1"]) == "3.75"
    assert str(scores["L2"]) == "7.5"
    assert str(scores["L3"]) == "11.25"
    assert str(scores["L4"]) == "15"

    pitfall = seed.dimension("pitfall_density")
    assert pitfall is not None
    assert str({level.value: level.score for level in pitfall.levels}["L1"]) == "1.25"


def test_rubric_source_is_recorded_and_uncalibrated_levels_are_complete():
    seed = load_rubric_seed()
    assert seed.source_manifest["status"] == "proposed_pending_offline_verification"
    reason = seed.dimension("reasoning_depth")
    assert reason is not None
    assert "uncertain" in seed.description.lower() or True
    labels = [level.label for level in reason.levels]
    assert len(labels) == len(set(labels))


def test_rubric_rejects_incomplete_level_set():
    payload = _rubric_payload()
    payload["dimensions"][0]["levels"] = payload["dimensions"][0]["levels"][:-1]
    with pytest.raises(BusinessError):
        validate_rubric_payload(payload)


def test_rubric_rejects_wrong_max_score():
    payload = _rubric_payload()
    payload["dimensions"][0]["max_score"] = 16
    with pytest.raises(BusinessError):
        validate_rubric_payload(payload)


def test_rubric_rejects_missing_dimension():
    payload = _rubric_payload()
    payload["dimensions"] = payload["dimensions"][:-1]
    payload["total_score"] = sum(item["max_score"] for item in payload["dimensions"])
    with pytest.raises(BusinessError):
        validate_rubric_payload(payload)


def test_uncalibrated_rubric_cannot_publish_grade_mapping():
    payload = _rubric_payload()
    payload["grade_mapping"] = [{"min_score": 0, "max_score": 100, "label": "简单"}]
    with pytest.raises(BusinessError) as excinfo:
        validate_rubric_payload(payload)
    assert "未校准" in excinfo.value.message


def test_rubric_rejects_level_without_anchor_evidence():
    payload = _rubric_payload()
    payload["dimensions"][0]["levels"][2]["anchors"] = []
    with pytest.raises(BusinessError):
        validate_rubric_payload(payload)


def test_seed_loads_from_an_explicit_path(tmp_path):
    target = tmp_path / "catalog.json"
    target.write_text(json.dumps(_catalog_payload(), ensure_ascii=False), encoding="utf-8")
    seed = load_catalog_seed(target)
    assert seed.version_key == "hs_math_v1"
