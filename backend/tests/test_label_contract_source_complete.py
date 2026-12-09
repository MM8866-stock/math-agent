"""定位来源完整契约与冻结版本回归。无模型调用。"""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services.imports.layout_config import (
    mineru_layout_config,
    mineru_layout_config_v4,
    mineru_layout_config_v5,
    mineru_layout_config_v6,
    supported_mineru_layout_config,
)
from app.services.imports.layout_label_diagnostics import (
    correction_feedback,
    label_result_diagnostics,
)
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.layout_labels_v6 import validate_block_labels_v6
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE as CONTRACT,
    LABEL_CONTRACT_SOURCE_COMPLETE_V1 as FROZEN_CONTRACT,
    LABEL_SCHEMA_VERSION_V6 as V6,
    binding_text,
    label_contract_supported,
)

START_TEXT = "1. 已知函数 f(x)=x+1，求 f(2)。"
BODY_TEXT = "（1）求定义域；（2）求值域。"
EMPTY_TEXT = ""


def blocks():
    return [
        {
            "id": "p1b0", "page_no": 1, "kind": "text", "text": START_TEXT,
            "rect": [10, 10, 300, 40], "reading_order": 0,
        },
        {
            "id": "p1b1", "page_no": 1, "kind": "text", "text": BODY_TEXT,
            "rect": [10, 50, 300, 90], "reading_order": 1,
        },
        {
            "id": "p2b0", "page_no": 2, "kind": "text", "text": EMPTY_TEXT,
            "rect": [10, 10, 300, 40], "reading_order": 2,
        },
    ]


def payload(*, body_segments=None, body_field="stem", extra_body_group=None):
    """v6 分组 + 文字绑定；默认三条文字块都被显式绑定。"""

    start, body, empty = blocks()
    text_bindings = [
        {"block_id": "p1b0", "segments": [{"field": "stem", "source_text": start["text"]}]},
        {
            "block_id": "p1b1",
            "segments": (
                [{"field": body_field, "source_text": body["text"]}]
                if body_segments is None
                else body_segments
            ),
        },
        {"block_id": "p2b0", "segments": None},
    ]
    groups = {"question_start": ["p1b0"], "question_body": ["p1b1", "p2b0"]}
    if extra_body_group:
        groups[extra_body_group] = ["p1b1"]
    return {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": groups,
                "graphic_bindings": [],
                "text_bindings": text_bindings,
            }
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }


def issue_codes(diagnostic):
    return [issue["code"] for issue in diagnostic["issues"]]


def test_current_template_freezes_contract_and_history_does_not():
    current = mineru_layout_config()
    assert current["label_schema_version"] == V6
    assert current["label_contract_version"] == CONTRACT
    for frozen in (mineru_layout_config_v6(), mineru_layout_config_v5(), mineru_layout_config_v4()):
        assert "label_contract_version" not in frozen
        assert supported_mineru_layout_config(frozen) is True
    assert supported_mineru_layout_config(current) is True
    assert supported_mineru_layout_config({**current, "label_contract_version": FROZEN_CONTRACT})
    # 缺字段不会被静默升级成 current：它精确等于历史 v6 冻结模板（null 仍是显式未知）。
    missing = {key: value for key, value in current.items() if key != "label_contract_version"}
    assert missing == mineru_layout_config_v6()
    assert supported_mineru_layout_config(missing) is True
    assert supported_mineru_layout_config({**current, "label_contract_version": "source-complete-v9"}) is False


def test_label_contract_support_is_limited_to_v6_source_complete():
    assert label_contract_supported(V6, None) is True
    assert label_contract_supported(V6, CONTRACT) is True
    assert label_contract_supported(V6, FROZEN_CONTRACT) is True
    assert label_contract_supported(V6, "source-complete-v9") is False
    assert label_contract_supported("question-block-labels-v5", CONTRACT) is False
    assert label_contract_supported("question-block-labels-v4", CONTRACT) is False


def test_source_complete_accepts_full_text_and_explicit_empty_source_null():
    start, body, empty = blocks()
    data = payload()
    labels, questions, shared, error = validate_block_labels_v6(
        data, blocks(), label_contract_version=CONTRACT
    )
    assert error is None
    assert labels["p1b0"]["text_segments"] == [{"field": "stem", "source_text": start["text"]}]
    assert labels["p1b1"]["text_segments"] == [{"field": "stem", "source_text": body["text"]}]
    # 空来源（binding_text 全空白）只能显式 null。
    assert labels["p2b0"]["text_segments"] is None
    assert labels["p2b0"]["label_schema_version"] == V6


@pytest.mark.parametrize(("collection", "role", "code"), [
    ("questions", "structure", "EXCLUDED_ROLE_IN_OWNER"),
    ("questions", "page_furniture", "EXCLUDED_ROLE_IN_OWNER"),
    ("shared_materials", "structure", "EXCLUDED_ROLE_IN_OWNER"),
    ("shared_materials", "page_furniture", "EXCLUDED_ROLE_IN_OWNER"),
    ("shared_materials", "question_body", "SHARED_MATERIAL_ROLE_INVALID"),
    ("shared_materials", "unknown", "SHARED_MATERIAL_ROLE_INVALID"),
])
def test_source_complete_rejects_invalid_owner_roles_in_full_and_window_labels(collection, role, code):
    from app.services.imports.layout_windowing import validate_window_payload_v6

    data = payload()
    question = data["questions"][0]
    question["blocks"]["question_body"].remove("p1b1")
    if collection == "shared_materials":
        question["shared_material_keys"] = ["m1"]
        data[collection].append({
            "material_key": "m1", "blocks": {}, "graphic_bindings": [],
            "text_bindings": [question["text_bindings"].pop(1)],
        })
    data[collection][0]["blocks"][role] = ["p1b1"]

    manifest, extras = manifest_from_block_labels(data, blocks(), label_schema_version=V6, label_contract_version=CONTRACT)
    assert manifest is None and code in extras["invalid_reason"]
    ok, message, window_diagnostic = validate_window_payload_v6(
        data, blocks(), prior_question_keys=set(), prior_material_keys=set(),
    )
    assert not ok and message == extras["invalid_reason"]
    expected = {
        "code": code, "count": 1,
        "examples": [{"path": f"$.{collection}[0].blocks.{role}", "block_ids": ["p1b1"]}],
    }
    assert expected in correction_feedback(extras["stats"]["label_diagnostic"])["issues"]
    assert expected in correction_feedback(window_diagnostic)["issues"]

    if (collection, role) != ("questions", "page_furniture"):
        # 页眉归题已被历史 v4 禁止。其他旧分组与既有产物保留冻结校验，包含原文覆盖。
        assert validate_block_labels_v6(data, blocks())[0]["p1b1"]["role"] == role
        options = {"label_schema_version": V6, "label_contract_version": CONTRACT, "replay_verified_artifact": True}
        assert manifest_from_block_labels(data, blocks(), **options)[0] is not None
        data[collection][0]["text_bindings"][1 if collection == "questions" else 0]["segments"] = None
        assert manifest_from_block_labels(data, blocks(), **options)[0] is None


def test_nonempty_source_with_null_segments_is_rejected_and_explained():
    data = payload(body_segments=None)
    data["questions"][0]["text_bindings"][1]["segments"] = None
    labels, _, _, error = validate_block_labels_v6(
        data, blocks(), label_contract_version=CONTRACT
    )
    assert labels is None
    assert "非空文字来源必须提供非空片段" in error
    assert "unknown" in error

    manifest, extras = manifest_from_block_labels(
        data, blocks(), label_schema_version=V6, label_contract_version=CONTRACT
    )
    assert manifest is None
    stats = extras["stats"]
    assert stats["invalid_reason"] == error
    diagnostic = stats["label_diagnostic"]
    assert diagnostic["code"] == "LABELS_INVALID"
    assert "NONEMPTY_SOURCE_NULL" in issue_codes(diagnostic)
    issue = next(item for item in diagnostic["issues"] if item["code"] == "NONEMPTY_SOURCE_NULL")
    assert issue["count"] == 1
    assert issue["examples"] == [
        {"block_id": "p1b1", "path": "$.questions[0].text_bindings[1].segments"}
    ]
    assert stats["text_binding_coverage"]["nonempty_source_null_blocks"] == 1
    assert stats["text_binding_coverage"]["source_unavailable_null_blocks"] == 1


def test_historical_v6_reads_the_same_null_without_the_frozen_contract():
    """旧读取路径与人工改归属的 null 不受新契约影响。"""

    data = payload(body_segments=None)
    data["questions"][0]["text_bindings"][1]["segments"] = None
    labels, _, _, error = validate_block_labels_v6(data, blocks())
    assert error is None
    assert labels["p1b1"]["text_segments"] is None
    manifest, _ = manifest_from_block_labels(data, blocks(), label_schema_version=V6)
    assert manifest is not None
    assigned = {
        block_id
        for part in manifest["questions"][0]["parts"]
        for block_id in part["block_ids"]
    }
    assert assigned == {"p1b0", "p1b1", "p2b0"}


def test_empty_source_with_segments_is_rejected():
    data = payload()
    data["questions"][0]["text_bindings"][2]["segments"] = [
        {"field": "unknown", "source_text": "  "}
    ]
    labels, _, _, error = validate_block_labels_v6(
        data, blocks(), label_contract_version=CONTRACT
    )
    assert labels is None
    assert "无可用文字来源必须显式返回 segments:null" in error


def test_unknown_field_keeps_the_full_source_text():
    data = payload(body_field="unknown")
    labels, _, _, error = validate_block_labels_v6(
        data, blocks(), label_contract_version=CONTRACT
    )
    assert error is None
    segments = labels["p1b1"]["text_segments"]
    assert segments == [{"field": "unknown", "source_text": BODY_TEXT}]
    # 原文完整覆盖：拼接结果与来源逐字相同。
    assert "".join(segment["source_text"] for segment in segments) == binding_text(blocks()[1])


def test_duplicate_block_across_owners_is_rejected_not_deduped():
    data = payload(extra_body_group="option")
    labels, _, _, error = validate_block_labels_v6(
        data, blocks(), label_contract_version=CONTRACT
    )
    assert labels is None
    assert "块编号重复" in error

    manifest, extras = manifest_from_block_labels(
        data, blocks(), label_schema_version=V6, label_contract_version=CONTRACT
    )
    assert manifest is None
    diagnostic = extras["stats"]["label_diagnostic"]
    assert "DUPLICATE_BLOCK_ID" in issue_codes(diagnostic)
    duplicate = next(item for item in diagnostic["issues"] if item["code"] == "DUPLICATE_BLOCK_ID")
    assert duplicate["count"] == 1
    assert duplicate["examples"] == [
        {
            "block_id": "p1b1",
            "paths": ["$.questions[0].blocks.question_body[0]", "$.questions[0].blocks.option[0]"],
        }
    ]


def test_listed_text_block_without_binding_is_reported_missing():
    data = payload()
    data["questions"][0]["text_bindings"] = [
        item for item in data["questions"][0]["text_bindings"] if item["block_id"] != "p1b1"
    ]
    labels, _, _, error = validate_block_labels_v6(
        data, blocks(), label_contract_version=CONTRACT
    )
    assert labels is None
    assert "文字绑定未精确覆盖所属文字块" in error
    manifest, extras = manifest_from_block_labels(
        data, blocks(), label_schema_version=V6, label_contract_version=CONTRACT
    )
    assert manifest is None
    diagnostic = extras["stats"]["label_diagnostic"]
    missing = next(item for item in diagnostic["issues"] if item["code"] == "TEXT_BINDING_MISSING")
    assert missing["block_ids"] == ["p1b1"]
    assert diagnostic["coverage"]["expected_text_blocks"] == 3
    assert diagnostic["coverage"]["bound_text_blocks"] == 2


def test_coverage_counts_unknown_and_unavailable_separately():
    data = payload(body_field="unknown")
    manifest, extras = manifest_from_block_labels(
        data, blocks(), label_schema_version=V6, label_contract_version=CONTRACT
    )
    assert manifest is not None
    coverage = extras["stats"]["text_binding_coverage"]
    assert coverage == {
        "expected_text_blocks": 3,
        "bound_text_blocks": 3,
        "source_available_blocks": 2,
        "source_unavailable_blocks": 1,
        "source_covered_blocks": 2,
        "nonempty_source_null_blocks": 0,
        "source_unavailable_null_blocks": 1,
        "unknown_segments": 1,
        "known_field_segments": 1,
    }
    diagnostic = extras["stats"]["label_diagnostic"]
    assert diagnostic["code"] == "LABELS_ACCEPTED"
    assert diagnostic["issues"] == []


def test_unknown_contract_fails_closed_before_any_binding_read():
    data = payload()
    labels, _, _, error = validate_block_labels_v6(
        data, blocks(), label_contract_version="source-complete-v9"
    )
    assert labels is None
    assert error == "任务冻结的定位契约不受支持"
    manifest, extras = manifest_from_block_labels(
        data, blocks(), label_schema_version=V6, label_contract_version="source-complete-v9"
    )
    assert manifest is None
    assert extras["invalid_reason"] == "任务冻结的定位契约不受支持"
    # 历史完整模板没有契约字段，继续可读。
    manifest, _ = manifest_from_block_labels(data, blocks(), label_schema_version=V6)
    assert manifest is not None


def test_diagnostics_and_feedback_never_carry_source_text():
    data = payload(body_segments=None)
    data["questions"][0]["text_bindings"][1]["segments"] = None
    diagnostic = label_result_diagnostics(data, blocks(), valid=False)
    serialized = json.dumps(diagnostic, ensure_ascii=False)
    assert START_TEXT not in serialized
    assert BODY_TEXT not in serialized
    feedback = correction_feedback(diagnostic)
    assert set(feedback) == {"code", "issues"}
    assert feedback["code"] == "LABELS_INVALID"
    assert BODY_TEXT not in json.dumps(feedback, ensure_ascii=False)
    # 只保留固定错误码、受信块 ID 与固定 JSON 路径。
    for issue in feedback["issues"]:
        assert issue["code"] in {
            "DUPLICATE_BLOCK_ID", "NONEMPTY_SOURCE_NULL",
            "TEXT_BINDING_MISSING", "TEXT_SOURCE_COVERAGE_INVALID",
        }


def test_unknown_model_generated_ids_do_not_enter_diagnostics():
    data = payload()
    data["questions"][0]["text_bindings"].append(
        {"block_id": "invented-999", "segments": [{"field": "stem", "source_text": "x"}]}
    )
    diagnostic = label_result_diagnostics(data, blocks(), valid=False)
    assert "invented-999" not in json.dumps(diagnostic, ensure_ascii=False)
    assert diagnostic["issues"] == []


@pytest.mark.parametrize("schema, version", [(V6, None), (V6, CONTRACT)])
def test_manifest_from_block_labels_keeps_contract_on_extras(schema, version):
    data = payload()
    manifest, extras = manifest_from_block_labels(
        data, blocks(), label_schema_version=schema, label_contract_version=version
    )
    assert manifest is not None
    assert extras["labels"]["p1b0"]["label_schema_version"] == V6
    assert extras["labels"]["p2b0"]["text_segments"] is None
    assert deepcopy(extras["labels"]) == extras["labels"]


class _Artifact:
    def __init__(self, payload):
        self.artifact_metadata = {"source_sha256": "sha", "revision": 1}
        self._raw = json.dumps(payload).encode()

    def __iter__(self):
        return iter(())


def _read_context(monkeypatch, *, config, labels_payload):
    """只替换产物读取边界，契约/版本核对仍走真实 read_label_context。"""

    from app.services.imports import mineru_reuse_labels

    evidence = {"artifact_hash": "hash", "source_artifact_id": "art"}

    def read_verified_artifact(db, job, pointer, **kwargs):
        payload = (
            {**labels_payload, "artifact_hash": "hash", "source_artifact_id": "art"}
            if kwargs.get("expected_types") == {"question_block_labels"}
            else evidence
        )
        return _Artifact(payload), None, json.dumps(payload).encode()

    monkeypatch.setattr(mineru_reuse_labels, "read_verified_artifact", read_verified_artifact)
    job = SimpleNamespace(stage_inputs={"layout_config": config})
    regions = {
        "label_artifact_id": "label", "evidence_artifact_id": "evidence",
        "source_sha256": "sha", "artifact_hash": "hash", "source_artifact_id": "art",
    }
    return mineru_reuse_labels.read_label_context(None, job, regions)


def test_old_v6_artifact_without_contract_stays_readable_for_historical_task(monkeypatch):
    from app.utils.errors import BusinessError

    historical = mineru_layout_config_v6()
    labels = {"schema_version": "question-block-labels-v9"}
    with pytest.raises(BusinessError) as info:
        _read_context(monkeypatch, config=historical, labels_payload=labels)
    # 契约核对通过，失败发生在更后的协议版本核对。
    assert info.value.message == "块标签版本与冻结定位协议不一致"


@pytest.mark.parametrize("old_contract", [None, FROZEN_CONTRACT])
def test_old_artifact_is_rejected_by_the_new_frozen_contract(monkeypatch, old_contract):
    from app.utils.errors import BusinessError

    labels = {"schema_version": V6}
    if old_contract is not None:
        labels["label_contract_version"] = old_contract
    with pytest.raises(BusinessError) as info:
        _read_context(monkeypatch, config=mineru_layout_config(), labels_payload=labels)
    assert info.value.message == "块标签契约与冻结定位配置不一致"


def test_new_artifact_contract_passes_the_gate_for_the_same_frozen_contract(monkeypatch):
    from app.utils.errors import BusinessError

    labels = {"schema_version": "question-block-labels-v9", "label_contract_version": CONTRACT}
    with pytest.raises(BusinessError) as info:
        _read_context(monkeypatch, config=mineru_layout_config(), labels_payload=labels)
    assert info.value.message == "块标签版本与冻结定位协议不一致"
