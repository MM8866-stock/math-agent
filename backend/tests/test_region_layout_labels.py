"""question-block-labels-v3 与 question-regions-v2 的纯校验。"""

from types import SimpleNamespace
import pytest

from app.services.imports.layout_evidence import recompute_effective_regions
from app.services.imports.layout_labels import manifest_from_block_labels, validate_block_labels
from app.services.imports.limits import MAX_LAYOUT_BLOCKS
from app.services.imports.question_regions import RegionManifestError, parse_region_manifest
from app.services.imports.stages.layout import _v3_blocks_payload
from app.services.imports.stages.prepare_pdf import ImportStageError


def leaf(block_id, rect, text="Q1", kind="text", page=1):
    """构造带页码与坐标的文本或图形块输入。"""
    return {
        "id": block_id, "block_id": block_id, "page_no": page, "rect": rect, "text": text,
        "kind": kind, "image": kind != "text", "column": 0, "zone": 0, "reading_order": 0,
        "label_input": True,
    }


def labels_for(*rows, questions=None, shared=None):
    """按行元组构造 v3 标签输入，可指定题目列表与共享材料声明。"""
    return {
        "schema_version": "question-block-labels-v3",
        "questions": questions or [{"question_key": "q0001", "question_no": "1", "section_key": "s1"}],
        "shared_materials": shared or [],
        "blocks": [
            {"block_id": block_id, "owner_type": owner, "owner_key": key, "role": role, **({"reason": reason} if reason else {})}
            for block_id, owner, key, role, reason in rows
        ],
    }


def test_v3_rejects_coordinates_paths_and_incomplete_coverage():
    """验证 v3 标签不接受坐标与路径字段，块覆盖不完整时判定无效。"""
    blocks = [leaf("a", [60, 100, 700, 160]), leaf("b", [60, 180, 700, 240], "body")]
    payload = labels_for(("a", "question", "q0001", "question_start", None), ("b", "question", "q0001", "question_body", None))
    assert validate_block_labels(payload, blocks)[3] is None
    payload["blocks"][0]["rect"] = [0, 0, 10, 10]
    _labels, _questions, _shared, error = validate_block_labels(payload, blocks)
    assert error
    payload["blocks"][0].pop("rect")
    payload["blocks"][0]["image_path"] = "../secret.png"
    assert validate_block_labels(payload, blocks)[3]
    payload["blocks"][0].pop("image_path")
    payload["blocks"].pop()
    stats = {}
    assert manifest_from_block_labels(payload, blocks, stats)[0] is None
    assert stats["invalid_reason"]


def test_single_question_is_valid_but_zero_or_all_unknown_is_not():
    """验证单题标签可转成区域清单，空题目或全部未归属则校验失败。"""
    one = labels_for(("a", "question", "q0001", "question_start", None))
    manifest, _extras = manifest_from_block_labels(one, [leaf("a", [60, 100, 700, 160])])
    assert manifest["schema_version"] == "question-regions-v2"
    assert manifest["questions"][0]["question_no"] == "1"
    none = dict(one, questions=[])
    assert validate_block_labels(none, [leaf("a", [60, 100, 700, 160])])[3]
    unknown = labels_for(("a", "unresolved", None, "unknown", None), questions=[{"question_key": "q0001", "question_no": "1"}])
    # 没有题面起点，且如果去掉题目会先被题目校验拦住。这里保留题目但块全部未归属。
    unknown["questions"] = [{"question_key": "q0001", "question_no": "1"}]
    assert validate_block_labels(unknown, [leaf("a", [60, 100, 700, 160])])[3]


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
    assert validate_block_labels(dangling, blocks)[3]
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


def test_v3_input_keeps_empty_figures_and_refuses_to_truncate():
    """验证 v3 输入保留空文本的图形块，超长时直接报错而不截断。"""
    blocks = [leaf("a", [60, 100, 200, 140], "1."), leaf("g", [80, 150, 160, 210], "", kind="figure")]
    payload = _v3_blocks_payload(blocks, max_chars=5000)
    assert "g" in payload and '"text":""' in payload.replace(" ", "")
    with pytest.raises(ImportStageError, match="未截断"):
        _v3_blocks_payload(blocks, max_chars=10)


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
    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.stages import layout

    blocks = [leaf("a", [60, 100, 700, 180], "1."), leaf("g", [80, 190, 200, 280], "", kind="figure")]
    good = labels_for(
        ("a", "question", "q0001", "question_start", None),
        ("g", "question", "q0001", "figure", None),
    )
    calls = []

    async def fake_request(model, sent, pages, *, max_chars):
        calls.append((model.images, [block["id"] for block in sent], bool(pages)))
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
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snapshot, images: SimpleNamespace(images=images, binding=snapshot, max_input_chars=32000))
    monkeypatch.setattr(layout, "_reference_pages", lambda *args, **kwargs: [b"png"])
    monkeypatch.setattr(layout, "_request_v3_labels", fake_request)
    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": mineru_layout_config(), "layout_binding": {"id": "same"}},
    }
    manifest = layout._locate_mineru(None, attempt, b"pdf")
    assert calls == [(True, ["a", "g"], True), (False, ["a", "g"], False)]
    assert attempt["external_calls"] == 2
    assert [item["route"] for item in attempt["route_history"]] == ["mineru_block_labels", "mineru_text_labels"]
    assert manifest["schema_version"] == "question-regions-v2"
    assert attempt["route"] == "mineru_text_labels"


def test_mineru_label_budget_stops_at_three_without_coordinate_fallback(monkeypatch):
    """验证标签重试上限为三次，且不会退回坐标或视觉矩形方案。"""
    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.stages import layout

    async def always_fail(model, sent, pages, *, max_chars):
        raise ImportStageError("REGION_LABELS_INVALID", "still invalid")

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *args, **kwargs: {
        "ok": True, "blocks": [leaf("a", [60, 100, 700, 180], "1.")], "diagnostics": [],
        "pages": [], "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash",
        "source_artifact_id": None, "coordinate_space": "mineru-page-points-3.4.4",
        "coordinate_transform_version": "mineru-display-space-v1", "page_count": 1,
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (False, "no images"))
    monkeypatch.setattr(layout, "load_frozen_model", lambda *args, **kwargs: SimpleNamespace(images=False, max_input_chars=32000))
    monkeypatch.setattr(layout, "_request_v3_labels", always_fail)
    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": mineru_layout_config(), "layout_binding": {}},
    }
    with pytest.raises(ImportStageError):
        layout._locate_mineru(None, attempt, b"pdf")
    assert attempt["external_calls"] == 3
    assert attempt["route_history"][0]["status"] == "unavailable"
    assert [item["route"] for item in attempt["route_history"][1:]] == ["mineru_text_labels"] * 3
    assert "vision_llm" not in {item["route"] for item in attempt["route_history"]}

def test_scanned_pdf_without_text_layer_still_uses_mineru_block_labels(monkeypatch):
    """T-01：无文本层扫描件也必须走整卷 MinerU 块标签，不退回视觉矩形或文本切分。"""
    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.stages import layout

    leaves = [
        leaf("p1b0", [60, 100, 700, 180], "", kind="figure", page=1),
        leaf("p1b1", [60, 200, 700, 260], "1.", page=1),
        leaf("p2b0", [60, 100, 700, 180], "2.", page=2),
    ]
    good = labels_for(
        ("p1b0", "question", "q0001", "figure", None),
        ("p1b1", "question", "q0001", "question_start", None),
        ("p2b0", "question", "q0001", "question_body", None),
    )
    submitted, requests, probes, legacy, vision, failed, published = [], [], [], [], [], [], []

    def fake_claim(db, job_id):
        return {
            "job_id": str(job_id), "token": "token", "external_calls": 0, "route_history": [],
            "stage_inputs": {
                "pipeline_version": "mineru-region-v1",
                "layout_config": mineru_layout_config(),
                "layout_binding": {"id": "scan"},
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

    def scanned_text_probe(pdf_bytes, *, page_states=None):
        # 无文本层：抽不出任何文本块，所有页都是 no_text。
        probes.append(pdf_bytes)
        if page_states is not None:
            page_states.extend({"page_no": number, "text_layer": "no_text"} for number in (1, 2))
        return []

    async def fake_labels(model, sent, pages, *, max_chars):
        requests.append(([block["id"] for block in sent], [block["page_no"] for block in sent], [model.images, bool(pages)]))
        return good

    async def vision_rects(*args, **kwargs):
        vision.append(args)
        raise AssertionError("无文本层扫描件不能退回视觉矩形")

    monkeypatch.setattr(layout, "_claim", fake_claim)
    monkeypatch.setattr(layout, "_read_standard_pdf", lambda db, attempt: (b"%PDF-scanned", "sha"))
    monkeypatch.setattr(layout, "_page_count", lambda pdf_bytes: 2)
    monkeypatch.setattr(layout, "_fail", lambda db, attempt, exc: failed.append(exc))
    monkeypatch.setattr(layout, "_publish", lambda db, attempt, pdf_bytes, source_sha, manifest: published.append((attempt, manifest)))
    monkeypatch.setattr(layout, "_locate", lambda *args, **kwargs: legacy.append(args))
    monkeypatch.setattr(layout, "_page_text_blocks", scanned_text_probe)
    monkeypatch.setattr(layout, "_request_layout", vision_rects)
    monkeypatch.setattr(layout, "load_mineru_layout", fake_mineru)
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snapshot, images: SimpleNamespace(images=images, binding=snapshot, max_input_chars=32000))
    monkeypatch.setattr(layout, "_reference_pages", lambda *args, **kwargs: [b"png-1", b"png-2"])
    monkeypatch.setattr(layout, "_request_v3_labels", fake_labels)
    layout.run_locating_questions(None, "job")
    assert failed == []
    assert (legacy, probes, vision) == ([], [], [])
    assert len(published) == 1
    attempt, manifest = published[0]
    assert submitted == [(b"%PDF-scanned", 40, MAX_LAYOUT_BLOCKS)]
    assert requests == [(["p1b0", "p1b1", "p2b0"], [1, 1, 2], [True, True])]
    assert [item["route"] for item in attempt["route_history"]] == ["mineru_block_labels"]
    assert attempt["route"] == "mineru_block_labels" and "fallback_reason" not in attempt
    assert attempt["external_calls"] == 1
    assert "vision_llm" not in {item["route"] for item in attempt["route_history"]}
    assert manifest["schema_version"] == "question-regions-v2"
    assert {part["page_no"] for question in manifest["questions"] for part in question["parts"]} == {1, 2}
