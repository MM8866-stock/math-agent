"""question-block-labels-v4 分组线协议、公共逐块校验核心与 question-regions-v2 的纯校验。

旧逐块 v3 线协议已退役：本文件只按 v4 提交标签，另外覆盖「旧协议响应一律拒绝」。
"""

from copy import deepcopy
import json
from types import SimpleNamespace
import pytest

from app.services.imports.layout_evidence import recompute_effective_regions
from app.services.imports.layout_labels import (
    LABEL_SCHEMA_VERSION_V4,
    V4_INSTRUCTION,
    manifest_from_block_labels,
    validate_label_assignments,
)
from app.services.imports.limits import MAX_LAYOUT_BLOCKS
from app.services.imports.question_regions import RegionManifestError, parse_region_manifest
from app.services.imports.stages.layout import _label_blocks_payload, _loads_object
from app.services.imports.stages.prepare_pdf import ImportStageError


def leaf(block_id, rect, text="Q1", kind="text", page=1):
    """构造带页码与坐标的文本或图形块输入。"""
    return {
        "id": block_id, "block_id": block_id, "page_no": page, "rect": rect, "text": text,
        "kind": kind, "image": kind != "text", "column": 0, "zone": 0, "reading_order": 0,
        "label_input": True,
    }


def labels_for(*rows, questions=None, shared=None):
    """按行元组构造 v4 分组标签输入，可指定题目列表与共享材料声明。

    行元组为 (block_id, owner_type, owner_key, role, reason)：题目/材料按角色分组，
    排除与未解决块按 v4 的逐块条目表达。
    """
    groups: dict[tuple, dict[str, list[str]]] = {}
    excluded: list[dict] = []
    unresolved: list[dict] = []
    for block_id, owner, key, role, reason in rows:
        if owner in {"question", "shared_material"}:
            kind = "question" if owner == "question" else "material"
            groups.setdefault((kind, key), {}).setdefault(role, []).append(block_id)
            continue
        entry = {"block_id": block_id, "role": role, **({"reason": reason} if reason else {})}
        (excluded if owner == "excluded" else unresolved).append(entry)
    question_rows = questions or [{"question_key": "q0001", "question_no": "1", "section_key": "s1"}]
    return {
        "schema_version": LABEL_SCHEMA_VERSION_V4,
        "questions": [
            {**question, "blocks": groups.get(("question", question["question_key"]), {})}
            for question in question_rows
        ],
        "shared_materials": [
            {**item, "blocks": groups.get(("material", item["material_key"]), {})}
            for item in (shared or [])
        ],
        "excluded": excluded,
        "unresolved": unresolved,
    }


def v4_sample() -> tuple[list[dict], dict]:
    """合法 v4 样本：跨页、重号、共享材料、配图、排除与未解决块齐全。"""

    blocks = [
        leaf("m", [60, 40, 800, 90], "材料"),
        leaf("a", [60, 100, 700, 160], "1."),
        leaf("f", [80, 170, 180, 230], "", kind="figure"),
        leaf("b", [60, 300, 700, 360], "1.", page=2),
        leaf("h", [60, 20, 800, 60], "页眉", page=2),
        leaf("u", [60, 400, 700, 460], "??", page=2),
    ]
    payload = labels_for(
        ("m", "shared_material", "m0001", "material", None),
        ("a", "question", "q0001", "question_start", None),
        ("f", "question", "q0001", "figure", None),
        ("b", "question", "q0002", "question_start", None),
        ("h", "excluded", None, "page_furniture", "页眉页码"),
        ("u", "unresolved", None, "unknown", None),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1", "shared_material_keys": ["m0001"]},
            {"question_key": "q0002", "question_no": "1", "section_key": "s2", "shared_material_keys": ["m0001"]},
        ],
        shared=[{"material_key": "m0001"}],
    )
    return blocks, payload


def test_public_core_validates_explicit_rows_without_a_wire_protocol():
    """公共校验核心直接吃逐块行：覆盖、未知/重复块、非法角色与理由都 fail-closed。"""
    blocks = [leaf("a", [60, 100, 700, 160]), leaf("b", [60, 180, 700, 240], "body")]
    questions = [{"question_key": "q0001", "question_no": "1", "section_key": "s1"}]
    rows = [
        {"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start"},
        {"block_id": "b", "owner_type": "question", "owner_key": "q0001", "role": "question_body"},
    ]
    labels, core_questions, shared, error = validate_label_assignments(questions, [], rows, blocks)
    assert error is None
    assert set(labels) == {"a", "b"} and shared == []
    assert [(row["question_key"], row["question_no"], row["section_key"]) for row in core_questions] == [
        ("q0001", "1", "s1")
    ]

    assert validate_label_assignments(questions, [], rows[:1], blocks)[3]
    assert validate_label_assignments(questions, [], [*rows, rows[0]], blocks)[3]
    assert validate_label_assignments(questions, [], [{**rows[0], "block_id": "zzz"}, rows[1]], blocks)[3]
    assert validate_label_assignments(questions, [], [{**rows[0], "role": "not_a_role"}, rows[1]], blocks)[3]
    assert validate_label_assignments(questions, [], [{**rows[0], "reason": "   "}, rows[1]], blocks)[3]
    assert validate_label_assignments(questions, [], [{**rows[0], "rect": [0, 0, 1, 1]}, rows[1]], blocks)[3]
    # 排除项必须写理由；未解决项理由可选。
    assert validate_label_assignments(questions, [], [{**rows[1], "owner_type": "excluded", "owner_key": None}, rows[0]], blocks)[3]
    assert validate_label_assignments(
        questions, [], [{**rows[1], "owner_type": "unresolved", "owner_key": None, "role": "unknown"}, rows[0]], blocks
    )[3] is None


def test_single_question_is_valid_but_zero_or_all_unknown_is_not():
    """验证单题标签可转成区域清单，空题目或全部未归属则校验失败。"""
    one = labels_for(("a", "question", "q0001", "question_start", None))
    manifest, _extras = manifest_from_block_labels(one, [leaf("a", [60, 100, 700, 160])])
    assert manifest["schema_version"] == "question-regions-v2"
    assert manifest["questions"][0]["question_no"] == "1"
    none = {**one, "questions": []}
    assert manifest_from_block_labels(none, [leaf("a", [60, 100, 700, 160])])[0] is None
    unknown = labels_for(
        ("a", "unresolved", None, "unknown", None),
        questions=[{"question_key": "q0001", "question_no": "1"}],
    )
    assert manifest_from_block_labels(unknown, [leaf("a", [60, 100, 700, 160])])[0] is None


def test_repeated_numbers_and_subquestions_do_not_invent_owners():
    """验证跨小节重号与小问不会凭空生成归属，题目按小节各自成条。"""
    blocks = [
        leaf("a", [60, 80, 400, 130], "1."),
        leaf("b", [60, 140, 400, 180], "(1)"),
        leaf("c", [60, 300, 400, 360], "1."),
    ]
    payload = labels_for(
        ("a", "question", "q0001", "question_start", None),
        ("b", "question", "q0001", "subquestion", None),
        ("c", "question", "q0002", "question_start", None),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "1", "section_key": "s2"},
        ],
    )
    manifest, _extras = manifest_from_block_labels(payload, blocks)
    assert [question["question_key"] for question in manifest["questions"]] == ["q0001", "q0002"]
    assert manifest["questions"][0]["section_key"] == "s1"
    assert len(manifest["questions"][0]["parts"]) == 1


def test_textbook_example_numbers_are_kept_and_not_read_as_missing():
    """验证教材例题编号原样保留，不被当作缺失或重复编号。"""
    blocks = [
        leaf("a", [60, 80, 400, 130], "例1 求函数的定义域。"),
        leaf("b", [60, 140, 400, 200], "解：由分母不为零得。"),
        leaf("c", [60, 80, 400, 160], "【例2】证明该数列单调递增。", page=2),
    ]
    payload = labels_for(
        ("a", "question", "q0001", "question_start", None),
        ("b", "question", "q0001", "solution", None),
        ("c", "question", "q0002", "question_start", None),
        questions=[
            {"question_key": "q0001", "question_no": "例1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "【例2】", "section_key": "s1"},
        ],
    )
    manifest, _extras = manifest_from_block_labels(payload, blocks)
    parsed = parse_region_manifest(manifest, page_count=2)
    assert [question["question_key"] for question in parsed["questions"]] == ["q0001", "q0002"]
    assert [question["question_no"] for question in parsed["questions"]] == ["例1", "【例2】"]
    assert [question["source_order"] for question in parsed["questions"]] == [1, 2]
    assert parsed["valid"] is True and parsed["errors"] == []
    assert [question["errors"] for question in parsed["questions"]] == [[], []]


def test_skipped_question_numbers_are_not_gaps_duplicates_or_merges():
    """验证跳号只按出现顺序编号，不补空号、不判重复也不合并。"""
    blocks = [
        leaf("a", [60, 80, 400, 130], "1.", page=1),
        leaf("b", [60, 80, 400, 130], "2.", page=2),
        leaf("c", [60, 80, 400, 130], "4.", page=3),
    ]
    payload = labels_for(
        ("a", "question", "q0001", "question_start", None),
        ("b", "question", "q0002", "question_start", None),
        ("c", "question", "q0003", "question_start", None),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
            {"question_key": "q0003", "question_no": "4", "section_key": "s1"},
        ],
    )
    manifest, _extras = manifest_from_block_labels(payload, blocks)
    parsed = parse_region_manifest(manifest, page_count=3)
    assert [question["question_no"] for question in parsed["questions"]] == ["1", "2", "4"]
    assert [question["source_order"] for question in parsed["questions"]] == [1, 2, 3]
    assert parsed["valid"] is True and parsed["errors"] == []
    owned = [{block_id for part in question["parts"] for block_id in part["block_ids"]} for question in parsed["questions"]]
    assert owned == [{"a"}, {"b"}, {"c"}]
    assert [[part["page_no"] for part in question["parts"]] for question in parsed["questions"]] == [[1], [2], [3]]


def test_shared_material_must_be_declared_and_referenced():
    """验证共享材料必须声明且被题目引用，否则校验失败。"""
    blocks = [leaf("m", [60, 40, 800, 90], "stem"), leaf("a", [60, 120, 400, 180], "1.")]
    dangling = labels_for(
        ("m", "shared_material", "m0001", "material", None),
        ("a", "question", "q0001", "question_start", None),
        shared=[],
    )
    assert manifest_from_block_labels(dangling, blocks)[0] is None
    payload = labels_for(
        ("m", "shared_material", "m0001", "material", None),
        ("a", "question", "q0001", "question_start", None),
        questions=[{"question_key": "q0001", "question_no": "1", "shared_material_keys": ["m0001"]}],
        shared=[{"material_key": "m0001"}],
    )
    manifest, extras = manifest_from_block_labels(payload, blocks)
    assert manifest["shared_materials"][0]["question_keys"] == ["q0001"]
    assert manifest["questions"][0]["parts"][0]["role"] == "material"
    assert extras["evidence"][0]["disposition"] == "shared"


def test_label_input_keeps_empty_figures_and_refuses_to_truncate():
    """验证定位输入保留空文本的图形块，超长时直接报错而不截断。"""
    blocks = [leaf("a", [60, 100, 200, 140], "1."), leaf("g", [80, 150, 160, 210], "", kind="figure")]
    payload = _label_blocks_payload(blocks, max_chars=5000)
    assert "g" in payload and '"text":""' in payload.replace(" ", "")
    with pytest.raises(ImportStageError, match="未截断"):
        _label_blocks_payload(blocks, max_chars=10)


def test_compact_input_encoding_keeps_every_id_and_every_character():
    """验证紧凑列式编码完整保留每个块编号、文本与坐标，超限时仍报错。"""
    blocks = [
        {**leaf(f"p1b{n}", [60, n * 10, 700, n * 10 + 5], "完整题干" * 20), "reading_order": n}
        for n in range(1, 8)
    ]
    verbose = _label_blocks_payload(blocks, max_chars=10000)
    payload = json.loads(_label_blocks_payload(blocks, max_chars=len(verbose) - 1))
    assert "columns" in payload
    decoded = [dict(zip(payload["columns"], row, strict=True)) for row in payload["blocks"]]
    assert [(b["id"], b["text"], b["rect"]) for b in decoded] == [(b["id"], b["text"], b["rect"]) for b in blocks]
    with pytest.raises(ImportStageError, match="未截断"):
        _label_blocks_payload(blocks, max_chars=100)


def test_v1_rejects_new_fields_but_accepts_frontend_round_trip_fields():
    """验证 v1 清单丢弃前端回传字段，但拒绝新增字段与未知版本号。"""
    base = {
        "schema_version": "question-regions-v1",
        "questions": [{
            "question_key": "q0001", "source_order": 1, "question_no": "1", "confidence": 0.95,
            "reviewed": True, "errors": [], "warnings": [], "valid": True, "preview_urls": ["/tmp/hidden"],
            "parts": [{"page_no": 1, "rect": [0, 0, 400, 400], "role": "question"}],
        }],
    }
    parsed = parse_region_manifest(base, page_count=1)
    assert parsed["questions"][0]["reviewed"] is True
    assert "preview_urls" not in parsed["questions"][0]
    with pytest.raises(RegionManifestError):
        parse_region_manifest({**base, "shared_materials": []}, page_count=1)
    with pytest.raises(RegionManifestError):
        parse_region_manifest({"schema_version": "question-regions-v9", "questions": []}, page_count=1)


def test_v2_keeps_extra_parts_and_reviewed_does_not_clear_hard_errors():
    """验证 v2 保留全部片段，且已复核标记不会清除矩形越界这类硬错误。"""
    parts = [
        {"part_id": f"q0001p{index:02d}", "page_no": 1, "rect": [0, index * 30, 200, index * 30 + 20], "role": "figure", "block_ids": [f"b{index}"], "source": "blocks", "column": 0}
        for index in range(7)
    ]
    parts[0]["role"] = "question"
    manifest = parse_region_manifest({
        "schema_version": "question-regions-v2",
        "questions": [{
            "question_key": "q0001", "source_order": 1, "question_no": "1", "confidence": 0.95,
            "reviewed": True, "section_key": "s1", "answer_status": "source_absent", "parts": parts,
        }],
    }, page_count=1)
    assert len(manifest["questions"][0]["parts"]) == 7
    assert manifest["questions"][0]["reviewed"] is True
    assert manifest["questions"][0]["valid"] is True
    assert manifest["questions"][0]["errors"] == []
    manifest["questions"][0]["parts"][0]["rect"] = [0, 0, 1001, 20]
    invalid = parse_region_manifest(manifest, page_count=1)
    assert invalid["questions"][0]["valid"] is False
    assert "invalid_rect" in invalid["questions"][0]["errors"]


def test_recompute_uses_manual_geometry_and_preserves_part_ids():
    """验证重算采用人工修正的几何，保留原有片段编号并标记人工修订来源。"""
    blocks = [leaf("a", [60, 100, 400, 160], "1."), leaf("g", [80, 170, 180, 230], "", kind="figure")]
    payload = labels_for(
        ("a", "question", "q0001", "question_start", None),
        ("g", "unresolved", None, "unknown", None),
    )
    manifest, extras = manifest_from_block_labels(payload, blocks)
    original_id = manifest["questions"][0]["parts"][0]["part_id"]
    manifest["questions"][0]["reviewed"] = True
    manifest["block_overrides"] = [{
        "block_id": "g", "owner_type": "question", "owner_key": "q0001", "role": "figure", "rect": [80, 300, 220, 360],
    }]
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    question = updated["manifest"]["questions"][0]
    assert question["reviewed"] is True
    assert any(part["part_id"] == original_id for part in question["parts"])
    figure = next(part for part in question["parts"] if "g" in part["block_ids"])
    assert figure["rect"][1] >= 292
    assert updated["labels"]["g"]["assignment_source"] == "manual_revision"


def test_mineru_image_failure_retries_the_same_binding_and_keeps_figures(monkeypatch):
    """验证图片标签失败后按同一绑定重试文本标签，图形块仍被保留。"""
    from app.services.imports.layout_config import mineru_layout_config_v4
    from app.services.imports.stages import layout

    blocks = [leaf("a", [60, 100, 700, 180], "1."), leaf("g", [80, 190, 200, 280], "", kind="figure")]
    good = labels_for(
        ("a", "question", "q0001", "question_start", None),
        ("g", "question", "q0001", "figure", None),
    )
    calls = []

    async def fake_request(model, sent, pages, *, max_chars, label_schema_version):
        calls.append((model.images, [block["id"] for block in sent], bool(pages), label_schema_version))
        if pages:
            raise ImportStageError("REGION_LABELS_INVALID", "image failed")
        return good

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *args, **kwargs: {
        "ok": True, "blocks": blocks, "diagnostics": [], "pages": [{"page_no": 1}],
        "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash",
        "source_artifact_id": "artifact", "coordinate_space": "mineru-page-points-3.4.4",
        "coordinate_transform_version": "mineru-display-space-v1", "page_count": 1, "parser": {},
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snapshot, *, purpose, images: SimpleNamespace(images=images, binding=snapshot, max_input_chars=32000))
    monkeypatch.setattr(layout, "_reference_pages", lambda *args, **kwargs: [b"png"])
    monkeypatch.setattr(layout, "_request_labels", fake_request)
    def fake_record(db, attempt, observation, stats, *, code):
        attempt.setdefault("label_attempt_diagnostics", []).append(
            {"code": code, "observation": observation,
             "diagnostic": stats.get("label_diagnostic") or {"code": code, "issues": []}}
        )

    monkeypatch.setattr(layout, "_record_label_diagnostic", fake_record)
    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": mineru_layout_config_v4(), "layout_binding": {"id": "same"}},
    }
    manifest = layout._locate_mineru(None, attempt, b"pdf")
    assert calls == [
        (True, ["a", "g"], True, LABEL_SCHEMA_VERSION_V4),
        (False, ["a", "g"], False, LABEL_SCHEMA_VERSION_V4),
    ]
    assert attempt["external_calls"] == 2
    assert [item["route"] for item in attempt["route_history"]] == ["mineru_block_labels", "mineru_text_labels"]
    assert manifest["schema_version"] == "question-regions-v2"
    assert attempt["route"] == "mineru_text_labels"


def test_mineru_label_budget_stops_at_three_without_coordinate_fallback(monkeypatch):
    """验证标签重试上限为三次，且不会退回坐标或视觉矩形方案。"""
    from app.services.imports.layout_config import mineru_layout_config_v4
    from app.services.imports.stages import layout

    async def always_fail(model, sent, pages, *, max_chars, label_schema_version):
        raise ImportStageError("REGION_LABELS_INVALID", "still invalid")

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *args, **kwargs: {
        "ok": True, "blocks": [leaf("a", [60, 100, 700, 180], "1.")], "diagnostics": [],
        "pages": [], "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash",
        "source_artifact_id": None, "coordinate_space": "mineru-page-points-3.4.4",
        "coordinate_transform_version": "mineru-display-space-v1", "page_count": 1,
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (False, "no images"))
    monkeypatch.setattr(layout, "load_frozen_model", lambda *args, **kwargs: SimpleNamespace(images=False, max_input_chars=32000))
    monkeypatch.setattr(layout, "_request_labels", always_fail)
    def fake_record(db, attempt, observation, stats, *, code):
        attempt.setdefault("label_attempt_diagnostics", []).append(
            {"code": code, "observation": observation,
             "diagnostic": stats.get("label_diagnostic") or {"code": code, "issues": []}}
        )

    monkeypatch.setattr(layout, "_record_label_diagnostic", fake_record)
    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": mineru_layout_config_v4(), "layout_binding": {}},
    }
    with pytest.raises(ImportStageError):
        layout._locate_mineru(None, attempt, b"pdf")
    assert attempt["external_calls"] == 3
    assert attempt["route_history"][0]["status"] == "unavailable"
    assert [item["route"] for item in attempt["route_history"][1:]] == ["mineru_text_labels"] * 3
    assert "vision_llm" not in {item["route"] for item in attempt["route_history"]}


def test_scanned_pdf_without_text_layer_still_uses_mineru_block_labels(monkeypatch):
    """T-01：无文本层扫描件也必须走整卷 MinerU 块标签，不退回视觉矩形或文本切分。"""
    from app.services.imports.layout_config import mineru_layout_config_v4
    from app.services.imports.stages import layout

    leaves = [
        leaf("p1b0", [60, 100, 700, 180], "", kind="figure", page=1),
        leaf("p1b1", [60, 200, 700, 260], "1.", page=1),
        leaf("p2b0", [60, 100, 700, 180], "2.", page=2),
    ]
    payload = labels_for(
        ("p1b0", "question", "q0001", "figure", None),
        ("p1b1", "question", "q0001", "question_start", None),
        ("p2b0", "question", "q0001", "question_body", None),
    )
    submitted, requests, published = [], [], []

    def fake_claim(db, job_id):
        return {
            "job_id": str(job_id), "token": "token", "external_calls": 0, "route_history": [],
            "stage_inputs": {
                "pipeline_version": "mineru-region-v1",
                "layout_config": mineru_layout_config_v4(),
            },
        }

    def fake_mineru(db, job_id, pdf_bytes, *, max_pages, max_blocks):
        submitted.append((pdf_bytes, max_pages, max_blocks))
        return {
            "ok": True, "blocks": leaves, "diagnostics": [], "pages": [{"page_no": 1}, {"page_no": 2}],
            "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash", "source_artifact_id": "artifact",
            "coordinate_space": "mineru-page-points-3.4.4", "coordinate_transform_version": "mineru-display-space-v1",
            "page_count": 2, "parser": {},
        }

    async def fake_labels(model, sent, pages, *, max_chars, label_schema_version):
        assert label_schema_version == LABEL_SCHEMA_VERSION_V4
        requests.append(([block["id"] for block in sent], [block["page_no"] for block in sent], [model.images, bool(pages)]))
        return payload

    monkeypatch.setattr(layout, "_claim", fake_claim)
    monkeypatch.setattr(layout, "_read_standard_pdf", lambda db, attempt: (b"%PDF-scanned", "sha"))
    monkeypatch.setattr(layout, "_page_count", lambda pdf_bytes: 2)
    monkeypatch.setattr(layout, "_fail", lambda db, attempt, exc: published.append(exc))
    monkeypatch.setattr(layout, "_publish", lambda db, attempt, pdf_bytes, source_sha, manifest: published.append((attempt, manifest)))
    monkeypatch.setattr(layout, "load_mineru_layout", fake_mineru)
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snapshot, *, purpose, images: SimpleNamespace(images=images, binding=snapshot, max_input_chars=32000))
    monkeypatch.setattr(layout, "_reference_pages", lambda *args, **kwargs: [b"png-1", b"png-2"])
    monkeypatch.setattr(layout, "_request_labels", fake_labels)
    def fake_record(db, attempt, observation, stats, *, code):
        attempt.setdefault("label_attempt_diagnostics", []).append(
            {"code": code, "observation": observation,
             "diagnostic": stats.get("label_diagnostic") or {"code": code, "issues": []}}
        )

    monkeypatch.setattr(layout, "_record_label_diagnostic", fake_record)
    layout.run_locating_questions(None, "job")
    assert len(published) == 1 and not isinstance(published[0], Exception)
    attempt, manifest = published[0]
    assert submitted == [(b"%PDF-scanned", 40, MAX_LAYOUT_BLOCKS)]
    assert requests == [(["p1b0", "p1b1", "p2b0"], [1, 1, 2], [True, True])]
    assert [item["route"] for item in attempt["route_history"]] == ["mineru_block_labels"]
    assert attempt["route"] == "mineru_block_labels" and "fallback_reason" not in attempt
    assert attempt["external_calls"] == 1
    assert "vision_llm" not in {item["route"] for item in attempt["route_history"]}
    assert manifest["schema_version"] == "question-regions-v2"
    assert {part["page_no"] for question in manifest["questions"] for part in question["parts"]} == {1, 2}


def test_v4_grouped_labels_expand_through_the_public_core():
    """合法 v4 分组展开后与直接交给公共逐块校验核心的等价行得到同一份清单与标签语义。"""

    blocks, payload = v4_sample()
    question_rows = [
        {key: value for key, value in question.items() if key != "blocks"}
        for question in payload["questions"]
    ]
    rows = [
        {"block_id": "m", "owner_type": "shared_material", "owner_key": "m0001", "role": "material"},
        {"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start"},
        {"block_id": "f", "owner_type": "question", "owner_key": "q0001", "role": "figure"},
        {"block_id": "b", "owner_type": "question", "owner_key": "q0002", "role": "question_start"},
        {"block_id": "h", "owner_type": "excluded", "owner_key": None, "role": "page_furniture", "reason": "页眉页码"},
        {"block_id": "u", "owner_type": "unresolved", "owner_key": None, "role": "unknown"},
    ]
    core_labels, _questions, _shared, error = validate_label_assignments(
        question_rows, [{"material_key": "m0001"}], rows, blocks
    )
    assert error is None
    manifest, extras = manifest_from_block_labels(payload, blocks)
    assert manifest is not None
    assert extras["labels"] == core_labels
    # 跨页、重号、共享材料与配图在展开结果里都保留。
    assert [question["question_key"] for question in manifest["questions"]] == ["q0001", "q0002"]
    assert [question["question_no"] for question in manifest["questions"]] == ["1", "1"]
    assert {part["page_no"] for question in manifest["questions"] for part in question["parts"]} == {1, 2}
    assert manifest["shared_materials"][0]["question_keys"] == ["q0001", "q0002"]
    assert extras["labels"]["f"]["role"] == "figure"
    assert extras["labels"]["h"]["owner_type"] == "excluded" and extras["labels"]["h"]["reason"] == "页眉页码"
    assert extras["labels"]["u"] == {
        "block_id": "u", "owner_type": "unresolved", "owner_key": None, "role": "unknown",
        "reason": None, "assignment_source": "model_label",
    }


def test_v4_grouped_sample_uses_only_the_grouped_root_keys():
    """v4 根对象只允许分组字段；样例本身不携带逐块 blocks 数组。"""

    blocks, payload = v4_sample()
    assert set(payload) == {"schema_version", "questions", "shared_materials", "excluded", "unresolved"}
    assert "blocks" not in payload
    assert payload["questions"][0]["blocks"] == {"question_start": ["a"], "figure": ["f"]}
    assert payload["shared_materials"][0]["blocks"] == {"material": ["m"]}
    manifest, _extras = manifest_from_block_labels(payload, blocks)
    assert manifest is not None


def test_v4_unresolved_without_reason_is_accepted_and_excluded_without_reason_is_not():
    """未解决条目的理由可选；排除条目必须写明理由。"""

    blocks, payload = v4_sample()
    assert manifest_from_block_labels(payload, blocks)[0] is not None
    without = deepcopy(payload)
    without["excluded"][0].pop("reason")
    assert manifest_from_block_labels(without, blocks)[0] is None
    blank = deepcopy(payload)
    blank["excluded"][0]["reason"] = "   "
    assert manifest_from_block_labels(blank, blocks)[0] is None
    too_long = deepcopy(payload)
    too_long["unresolved"][0]["reason"] = "长" * 81
    assert manifest_from_block_labels(too_long, blocks)[0] is None


def _v4_broken(name: str, payload: dict) -> dict:
    """按用例名破坏一份合法 v4 样本，返回被破坏的副本。"""

    if name == "same-group-duplicate":
        payload["questions"][0]["blocks"]["figure"].append("f")
    elif name == "cross-role-duplicate":
        payload["questions"][0]["blocks"]["question_body"] = ["f"]
    elif name == "cross-question-duplicate":
        payload["questions"][1]["blocks"]["question_start"].append("a")
    elif name == "question-material-duplicate":
        payload["questions"][0]["blocks"]["question_body"] = ["m"]
    elif name == "unknown-id":
        payload["questions"][0]["blocks"]["question_start"] = ["zzz"]
    elif name == "missing-id":
        payload["unresolved"] = []
    elif name == "root-extra-field":
        payload["notes"] = "多余"
    elif name == "question-extra-field":
        payload["questions"][0]["note"] = "多余"
    elif name == "material-extra-field":
        payload["shared_materials"][0]["note"] = "多余"
    elif name == "entry-extra-field":
        payload["excluded"][0]["note"] = "多余"
    elif name == "forbidden-coordinate":
        payload["questions"][0]["blocks"]["rect"] = [[0, 0, 10, 10]]
    elif name == "blocks-not-mapping":
        payload["questions"][0]["blocks"] = ["a"]
    elif name == "ids-not-list":
        payload["questions"][0]["blocks"]["question_start"] = "a"
    elif name == "id-not-text":
        payload["questions"][0]["blocks"]["question_start"] = [1]
    elif name == "excluded-not-list":
        payload["excluded"] = {"block_id": "h"}
    elif name == "unknown-role":
        payload["questions"][0]["blocks"]["start"] = ["f"]
        payload["questions"][0]["blocks"].pop("figure")
    elif name == "question-role-material":
        payload["questions"][0]["blocks"]["material"] = ["f"]
        payload["questions"][0]["blocks"].pop("figure")
    elif name == "material-role-question-start":
        payload["shared_materials"][0]["blocks"] = {"question_start": ["m"]}
    elif name == "two-starts-in-one-question":
        payload["questions"][0]["blocks"]["question_start"] = ["a", "f"]
        payload["questions"][0]["blocks"].pop("figure")
    elif name == "no-start":
        payload["questions"][0]["blocks"] = {"question_body": ["a", "f"]}
    elif name == "shared-not-declared":
        payload["shared_materials"] = []
        payload["questions"][0]["blocks"]["question_body"] = ["m"]
    elif name == "shared-not-referenced":
        payload["questions"][0]["shared_material_keys"] = []
        payload["questions"][1]["shared_material_keys"] = []
    elif name == "shared-without-blocks":
        payload["shared_materials"][0]["blocks"] = {}
        payload["questions"][0]["blocks"]["question_body"] = ["m"]
    elif name == "dangling-question-reference":
        payload["questions"][0]["shared_material_keys"] = ["m0002"]
    elif name == "no-questions":
        payload["questions"] = []
    elif name == "all-excluded":
        payload["questions"] = []
        payload["shared_materials"] = []
        payload["excluded"] = [
            {"block_id": block_id, "role": "structure", "reason": "非题内容"}
            for block_id in ("m", "a", "f", "b", "h", "u")
        ]
    else:  # pragma: no cover - 用例名写错时直接失败
        raise AssertionError(f"未知用例 {name}")
    return payload


@pytest.mark.parametrize(
    "name",
    [
        "same-group-duplicate", "cross-role-duplicate", "cross-question-duplicate",
        "question-material-duplicate", "unknown-id", "missing-id", "root-extra-field",
        "question-extra-field", "material-extra-field", "entry-extra-field",
        "forbidden-coordinate", "blocks-not-mapping", "ids-not-list", "id-not-text",
        "excluded-not-list", "unknown-role", "question-role-material",
        "material-role-question-start", "two-starts-in-one-question", "no-start",
        "shared-not-declared", "shared-not-referenced", "shared-without-blocks",
        "dangling-question-reference", "no-questions", "all-excluded",
    ],
)
def test_v4_strict_failures_never_yield_a_manifest(name):
    """分组缺失、重复、未知字段、错误类型、非法角色与引用不一致一律 fail-closed。"""

    blocks, payload = v4_sample()
    broken = _v4_broken(name, deepcopy(payload))
    stats = {}
    manifest, _extras = manifest_from_block_labels(broken, blocks, stats)
    assert manifest is None
    assert stats["invalid_reason"]
    # 冻结协议不是 v4 时同样拒绝，不会拿别的解码器兜住坏输入。
    assert manifest_from_block_labels(broken, blocks, label_schema_version="question-block-labels-v9")[0] is None


@pytest.mark.parametrize("collection", ["questions", "shared_materials"])
def test_v4_unknown_empty_role_is_rejected_before_expansion(collection):
    """空数组也不能使未知角色绕过展开后的逐块角色校验。"""
    blocks, payload = v4_sample()
    payload[collection][0]["blocks"]["not_a_role"] = []
    stats = {}
    manifest, _extras = manifest_from_block_labels(payload, blocks, stats)
    assert manifest is None
    assert stats["invalid_reason"]


def test_v4_rejects_a_duplicated_id_inside_one_group_without_deduplicating():
    """同组重复的块编号原样进入唯一性检查，不静默去重也不覆盖。"""

    blocks, payload = v4_sample()
    payload["questions"][1]["blocks"]["question_start"] = ["b", "b"]
    stats = {}
    assert manifest_from_block_labels(payload, blocks, stats)[0] is None
    assert "重复" in stats["invalid_reason"]


def test_only_the_v4_response_is_accepted_by_the_default_decoder():
    """默认解码器只接受 v4；已退役的逐块 v3 响应与未知版本一律拒绝。"""

    blocks, v4_payload = v4_sample()
    retired_v3 = {
        "schema_version": "question-block-labels-v3",
        "questions": [
            {"question_key": "q0001", "question_no": "1", "section_key": "s1", "shared_material_keys": ["m0001"]},
            {"question_key": "q0002", "question_no": "1", "section_key": "s2", "shared_material_keys": ["m0001"]},
        ],
        "shared_materials": [{"material_key": "m0001"}],
        "blocks": [
            {"block_id": "m", "owner_type": "shared_material", "owner_key": "m0001", "role": "material"},
            {"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start"},
            {"block_id": "f", "owner_type": "question", "owner_key": "q0001", "role": "figure"},
            {"block_id": "b", "owner_type": "question", "owner_key": "q0002", "role": "question_start"},
            {"block_id": "h", "owner_type": "excluded", "owner_key": None, "role": "page_furniture", "reason": "页眉页码"},
            {"block_id": "u", "owner_type": "unresolved", "owner_key": None, "role": "unknown"},
        ],
    }
    assert manifest_from_block_labels(v4_payload, blocks)[0] is not None
    assert manifest_from_block_labels(v4_payload, blocks, label_schema_version=LABEL_SCHEMA_VERSION_V4)[0] is not None
    assert manifest_from_block_labels(retired_v3, blocks)[0] is None
    assert manifest_from_block_labels(retired_v3, blocks, label_schema_version=LABEL_SCHEMA_VERSION_V4)[0] is None
    assert manifest_from_block_labels(v4_payload, blocks, label_schema_version="question-block-labels-v9")[0] is None


def test_v4_raw_json_duplicate_keys_are_rejected_before_expansion():
    """v4 原始 JSON 重复键必须拒绝；不带开关时仍按 json 的既有语义解析。"""

    text = (
        '{"schema_version":"wrong","schema_version":"question-block-labels-v4",'
        '"questions":[],"shared_materials":[],"excluded":[],"unresolved":[]}'
    )
    with pytest.raises(ImportStageError) as caught:
        _loads_object(text, reject_duplicate_keys=True)
    assert "重复键" in caught.value.safe_message
    assert _loads_object(text)["schema_version"] == "question-block-labels-v4"
    assert "question-block-labels-v4" in V4_INSTRUCTION and "question-block-labels-v3" not in V4_INSTRUCTION


def _label_gateway(content: str, *, finish_reason: str = "stop"):
    """记录系统指令的标签网关替身，用于验证提示词与解码器只按 v4 工作。"""

    class Gateway:
        def __init__(self):
            self.content = content
            self.finish_reason = finish_reason
            self.instructions: list[str] = []

        async def chat(self, **kwargs):
            self.instructions.append(kwargs["messages"][0]["content"])
            return {"choices": [{"finish_reason": self.finish_reason, "message": {"content": self.content}}]}

    return Gateway()


def _locate_env(monkeypatch, blocks, gateway, *, label_attempts: int = 1):
    """搭好只替换外部网关与 MinerU 读取的 v4 定位环境，返回 (layout, attempt)。"""

    from app.services.imports.layout_config import mineru_layout_config_v4
    from app.services.imports.stages import layout

    config = mineru_layout_config_v4()
    config = {**config, "budgets": {**config["budgets"], "label_attempts": label_attempts}}
    monkeypatch.setattr(layout, "load_mineru_layout", lambda *args, **kwargs: {
        "ok": True, "blocks": blocks, "diagnostics": [], "pages": [{"page_no": 1}, {"page_no": 2}],
        "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash", "source_artifact_id": "artifact",
        "coordinate_space": "mineru-page-points-3.4.4", "coordinate_transform_version": "mineru-display-space-v1",
        "page_count": 2, "parser": {},
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snapshot, *, purpose, images: _Model(images=images))
    monkeypatch.setattr(layout, "_reference_pages", lambda *args, **kwargs: [b"png-1", b"png-2"])
    monkeypatch.setattr(layout, "get_model_http_gateway", lambda: gateway)

    def fake_record(db, attempt, observation, stats, *, code):
        attempt.setdefault("label_attempt_diagnostics", []).append(
            {"code": code, "observation": observation,
             "diagnostic": stats.get("label_diagnostic") or {"code": code, "issues": []}}
        )

    monkeypatch.setattr(layout, "_record_label_diagnostic", fake_record)
    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": config, "layout_binding": {"id": "same"}},
    }
    return layout, attempt


class _Model:
    """`_chat` 需要的冻结模型字段；本文件只用它走提示词与解码器，不碰真实网关。"""

    def __init__(self, *, images: bool, max_input_chars: int = 32000):
        self.images = images
        self.max_input_chars = max_input_chars
        self.api_url = "https://models.example.invalid/v1/chat/completions"
        self.api_key = "sk-test-not-sent"
        self.model_name = "test/layout"
        self.temperature = 0.0
        self.top_p = 1.0
        self.max_output_tokens = 4096
        self.response_format = None
        self.api_path = "/chat/completions"
        self.timeout_seconds = 30
        self.api_style = "openai"
        self.custom_headers = None
        self.provider_id = None
        self.binding_id = None
        self.revision_id = None


def test_v4_prompt_is_used_and_a_retired_v3_response_is_rejected(monkeypatch):
    """只按 v4 提示词请求；已退役的逐块 v3 响应一律拒绝，不按响应自选协议。"""

    blocks, v4_payload = v4_sample()
    retired_v3 = {
        "schema_version": "question-block-labels-v3",
        "questions": [{"question_key": "q0001", "question_no": "1", "section_key": "s1"}],
        "shared_materials": [],
        "blocks": [{"block_id": "a", "owner_type": "question", "owner_key": "q0001", "role": "question_start"}],
    }

    gateway = _label_gateway(json.dumps(v4_payload, ensure_ascii=False))
    layout, attempt = _locate_env(monkeypatch, blocks, gateway)
    manifest = layout._locate_mineru(None, attempt, b"pdf")
    assert gateway.instructions == [V4_INSTRUCTION]
    assert manifest["schema_version"] == "question-regions-v2"
    assert attempt["raw_labels"] == v4_payload

    wrong = _label_gateway(json.dumps(retired_v3, ensure_ascii=False))
    layout, attempt = _locate_env(monkeypatch, blocks, wrong)
    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")
    # 失败原因是最后一次真实标签校验失败，而不是统一改写成调用预算耗尽。
    assert caught.value.code == "REGION_LABELS_INVALID"
    assert caught.value.retryable is False
    assert "标签协议版本不受支持" in caught.value.safe_message
    assert "预算" not in caught.value.safe_message
    assert wrong.instructions == [V4_INSTRUCTION]
    assert "raw_labels" not in attempt and "verified_labels" not in attempt


def test_truncated_labels_are_rejected_without_another_request(monkeypatch):
    """finish_reason=length 必须拒收，且不再追加请求。"""

    blocks, _payload = v4_sample()
    content = '{"schema_version":"question-block-labels-v4","questions":[{"question_key":"q0001",'
    gateway = _label_gateway(content, finish_reason="length")
    layout, attempt = _locate_env(monkeypatch, blocks, gateway, label_attempts=3)
    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")
    assert caught.value.code == "REGION_LAYOUT_OUTPUT_TOO_LARGE"
    assert caught.value.retryable is False
    assert gateway.instructions == [V4_INSTRUCTION]
    assert attempt["external_calls"] == 1


def test_v4_duplicate_raw_keys_are_never_accepted_by_the_stage(monkeypatch):
    """v4 响应里的重复键必须让整次定位失败，不能退回后值继续。"""

    blocks, payload = v4_sample()
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    duplicated = text.replace('"schema_version":"question-block-labels-v4"', '"schema_version":"wrong","schema_version":"question-block-labels-v4"', 1)
    assert duplicated.count('"schema_version"') == 2 and duplicated != text
    gateway = _label_gateway(duplicated)
    layout, attempt = _locate_env(monkeypatch, blocks, gateway)
    with pytest.raises(ImportStageError):
        layout._locate_mineru(None, attempt, b"pdf")
    assert "raw_labels" not in attempt
