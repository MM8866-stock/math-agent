"""上海高中物理（高一至高三）收卷边界、题组识别、统一自动审核与缓存隔离单测。"""

from __future__ import annotations

from types import SimpleNamespace
import pytest

from app.models.question import QuestionType
from app.services.imports.ai_review_materials import source_context
from app.services.imports.ai_review_safeguards import build_verification_request
from app.services.imports.ai_review_transcription_v7 import (
    resolved_problem_codes,
    transcription_v7_system_prompt,
)
from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.layout_labels_v6 import (
    LABEL_CONTRACT_SOURCE_COMPLETE,
    validate_block_labels_v6,
)
from app.services.imports.physics_recognition import (
    PHYSICS_AI_REVIEW_SUPPLEMENT,
    PHYSICS_SUBJECT,
    PHYSICS_VERIFY_SUPPLEMENT,
    extract_physics_layout_metadata,
    physics_candidate_evidence,
    physics_pdf_input_fingerprint,
    physics_zjw_fingerprint_fields,
    resolve_bundle_physics_meta,
    resolve_physics_question_type,
    validate_physics_extract_fields,
    validate_physics_layout_payload,
)
from app.services.imports.stages.extract import build_extract_schema, validate_visual_result
from app.services.subjects import (
    find_shanghai_region_conflict,
    find_source_grade_conflict,
    is_math_subject,
    is_physics_subject,
    is_shanghai_rollout_subject,
    normalize_batch_grade,
    normalize_shanghai_high_school_grade,
    normalize_shanghai_high_school_stage,
    normalize_shanghai_region,
    normalize_subject_code,
)
from app.utils.errors import BusinessError


def test_shanghai_physics_scope_normalization_and_conflict_checks() -> None:
    assert normalize_subject_code("物理") == "physics"
    assert normalize_subject_code("PHYSICS") == "physics"
    assert is_physics_subject("物理") is True
    assert is_shanghai_rollout_subject("physics") is True
    assert is_shanghai_rollout_subject("english") is True
    assert is_shanghai_rollout_subject("math") is False
    assert is_math_subject("physics") is False
    assert is_math_subject(None) is True

    for grade in ("高一", "高二", "高三"):
        assert normalize_shanghai_high_school_grade(grade, subject="physics") == grade
        assert normalize_batch_grade("physics", grade) == grade

    with pytest.raises(BusinessError, match="上海高中物理导入必须指定高一、高二或高三年级"):
        normalize_batch_grade("physics", None)
    with pytest.raises(BusinessError, match="上海高中物理导入仅支持高中学段"):
        normalize_shanghai_high_school_stage("middle_school", subject="physics")
    with pytest.raises(BusinessError, match="上海高中物理导入仅支持上海地区试卷"):
        normalize_shanghai_region("江苏南京", subject="physics")

    assert normalize_shanghai_region("上海市", subject="physics") == "上海"
    assert normalize_shanghai_region("上海徐汇区", subject="physics") == "上海徐汇区"
    assert find_shanghai_region_conflict(title="2026年江苏省南京市高二物理期末试卷") == "江苏"
    assert find_shanghai_region_conflict(title="上海市浦东新区2026届高三一模物理试卷") is None
    # 只见“一模/高考”字样不直接推断年级冲突，明确写高三才与高二冲突
    assert find_source_grade_conflict("高二", title="上海市徐汇区物理一模试卷") is None
    assert find_source_grade_conflict("高二", title="上海市徐汇区高三物理一模试卷") == "高三"


def test_physics_v6_layout_preserves_comprehensive_group_and_rejects_top_options() -> None:
    from app.services.imports.stages.extract import _split_evidence
    from tests.test_layout_text_bindings import assembly_sample, wire

    blocks, payload = wire()
    owner = payload["questions"][0]
    owner.update(physics_question_kind="comprehensive_group", physics_problems=[])
    contract = LABEL_CONTRACT_SOURCE_COMPLETE
    err = validate_block_labels_v6(
        payload,
        blocks,
        label_contract_version=contract,
        subject=PHYSICS_SUBJECT,
    )[-1]
    assert err is not None and "禁止使用 blocks.option" in err

    blocks[0]["text"] = "五、电磁感应实验（共18分）如图甲所示，导轨间距 L = 0.50 m。"
    blocks[1]["text"] = "(1) 闭合开关瞬间电流方向为（   ）A. a到b  B. b到a\n(2) 稳定时速度大小为 ___ m/s。"
    owner["blocks"] = {"question_start": ["start"], "subquestion": ["mixed"]}
    owner["text_bindings"] = [
        {"block_id": row["id"], "segments": [{"field": "stem", "source_text": row["text"]}]}
        for row in blocks
    ]
    labels, _questions, _shared, err2 = validate_block_labels_v6(
        payload,
        blocks,
        label_contract_version=contract,
        subject=PHYSICS_SUBJECT,
    )
    assert err2 is None and labels is not None
    assert validate_physics_layout_payload(payload) is None

    bundle, content = assembly_sample((blocks, payload), contract=contract)
    manifest = {"questions": [{**owner, "parts": bundle["parts"]}]}
    meta_map = extract_physics_layout_metadata(payload, manifest)
    job = SimpleNamespace(
        id="test-physics-job",
        stage_inputs={"subject": PHYSICS_SUBJECT},
        stage_outputs={"regions": {"physics_questions": meta_map}},
    )
    meta = resolve_bundle_physics_meta(job, bundle)
    assert meta["verified"] is True
    assert meta["physics_question_kind"] == "comprehensive_group"

    bundle["_physics_meta"] = meta
    assembled = assemble_fields(bundle, content, source_edition="student", subject=PHYSICS_SUBJECT)
    assert not assembled["options"]
    assert "0.50 m" in assembled["stem_markdown"]
    assert "A. a到b" in assembled["stem_markdown"]

    validated = validate_visual_result(
        bundle,
        assembled,
        source_order=1,
        source_edition="student",
        preserve_source_text=True,
        subject=PHYSICS_SUBJECT,
    )
    assert validated["resolved_question_type"] == "subjective"
    assert not validated.get("requires_human_review")
    assert physics_candidate_evidence(validated) == {
        "subject": "physics",
        "physics_question_kind": "comprehensive_group",
    }
    evidence = _split_evidence(job, validated, [], candidate_id="test-phy")
    assert evidence["physics_question_kind"] == "comprehensive_group"
    assert not evidence.get("requires_human_review")
    for problem in (
        "shared_material_missing",
        "required_diagram_or_table_missing",
        "cross_source_ownership_unresolved",
        "physics_question_kind_unverified",
    ):
        flagged = _split_evidence(job, {**validated, "problems": [problem]}, [], candidate_id="test-phy")
        assert flagged["requires_human_review"] is True
    bundle["parts"][1]["source"] = "manual"
    assert resolve_bundle_physics_meta(job, bundle)["verified"] is False


def test_physics_extract_preserves_multipart_answers_and_isolates_fingerprints() -> None:
    bundle = {
        "question_key": "q1",
        "question_no": "12",
        "bundle_hash": "a" * 64,
        "parts": [
            {"part_id": "p1", "role": "question", "page_no": 1},
            {"part_id": "p2", "role": "answer", "page_no": 2},
        ],
        "figure_assets": [],
        "answer_state": "selected",
        "solution_state": "source_absent",
    }
    schema = build_extract_schema(bundle, subject=PHYSICS_SUBJECT)
    assert '"physics_question_kind":""' in schema
    assert '"english_question_kind"' not in build_extract_schema(bundle, subject="math")

    raw = {
        "question_key": "q1",
        "question_no": "12",
        "physics_question_kind": "experiment",
        "stem_markdown": "(1) 按电路图连接实物；(2) 测得电阻 $R_x = 2.00\\,\\Omega$。",
        "options": [],
        "answer": "如图所示；(2) 2.00 Ω",
        "solution": "",
        "formulas": [r"R_x = 2.00\,\Omega"],
        "figure_refs": [],
        "source_refs": {
            "stem_markdown": ["p1"],
            "options": [],
            "answer": ["p2"],
            "solution": [],
            "formulas": ["p1"],
        },
        "problems": [],
    }
    result = validate_visual_result(bundle, raw, source_order=1, subject=PHYSICS_SUBJECT)
    # 物理多问答案首词含“如图所示”时，绝不能被数学证明题规则改写清空为“见解析”
    assert result["answer"] == "如图所示；(2) 2.00 Ω"
    assert result["resolved_question_type"] == "subjective"

    # 多选题契约与题型映射
    mc_kind, probs = validate_physics_extract_fields({
        "physics_question_kind": "multiple_choice",
        "stem_markdown": "关于静电场，下列说法正确的是（   ）",
        "options": [{"label": "A", "text": "场强方向"}, {"label": "B", "text": "电势高低"}, {"label": "C", "text": "电势能"}],
        "figure_refs": [],
    })
    assert mc_kind == "multiple_choice" and probs == []
    assert resolve_physics_question_type(mc_kind, has_options=True) == QuestionType.choice
    assert resolve_physics_question_type("graph_fill", has_options=False) == QuestionType.fill_blank

    # 缺必需图表时强制保留人工核对
    missing_diag_ev = physics_candidate_evidence({
        "physics_question_kind": "experiment",
        "problems": ["required_diagram_or_table_missing"],
    })
    assert missing_diag_ev["requires_human_review"] is True

    # 缓存指纹严格按学科隔离，不改变数学与英语已有哈希
    assert physics_pdf_input_fingerprint("base-fp", {"subject": "math"}) == "base-fp"
    assert physics_pdf_input_fingerprint("base-fp", {"subject": "english"}) == "base-fp"
    assert physics_pdf_input_fingerprint("base-fp", {"subject": "physics"}) != "base-fp"
    assert physics_zjw_fingerprint_fields({"subject": "math"}) == {}
    assert physics_zjw_fingerprint_fields({"subject": "physics"})["subject"] == "physics"


def test_physics_ai_review_and_secondary_verify_isolation() -> None:
    math_job = SimpleNamespace(stage_inputs={"pipeline_version": "zjw-question-llm-v1", "source_edition": "annotated"})
    phy_job = SimpleNamespace(stage_inputs={"pipeline_version": "zjw-question-llm-v1", "source_edition": "annotated", "subject": "physics"})
    assert "subject" not in source_context(math_job)
    assert source_context(phy_job)["subject"] == "physics"

    math_prompt = transcription_v7_system_prompt(pdf_mode=False, source_context=source_context(math_job))
    phy_prompt = transcription_v7_system_prompt(pdf_mode=False, source_context=source_context(phy_job))
    assert PHYSICS_AI_REVIEW_SUPPLEMENT not in math_prompt
    assert PHYSICS_AI_REVIEW_SUPPLEMENT in phy_prompt
    assert 'option_label=null' in phy_prompt

    # 受保护的物理缺图状态码不会被 AI 初审自动消解
    protected = resolved_problem_codes(
        {"content_checks": {"source_completeness": "complete", "transcription": "consistent", "figure_correspondence": "not_applicable"},
         "field_checks": {"stem_text": "ok"}, "unresolved": []},
        {"stem_text": "如图所示", "figures": []},
        {},
        bundle={"parts": [{"part_id": "p1", "role": "question"}], "figure_assets": []},
        images=[],
        source_context={"subject": "physics"},
    )
    assert "required_diagram_or_table_missing" not in protected

    base_request = {
        "candidate_id": "00000000-0000-0000-0000-000000000001",
        "bundle_hash": "b" * 64,
        "input_content_hash": "c" * 64,
        "candidate": {"question_type": "choice", "stem_text": "原题", "options_json": {"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]},
                      "answer_text": "AC", "solution_text": None, "formulas": None, "figures": None},
        "bundle": {"parts": [{"part_id": "p1", "role": "question"}], "figure_assets": []},
        "images": [{"image_id": "part:p1", "role": "question", "sha256": "d" * 64}],
        "source_context": {"subject": "physics"},
        "messages": [{"role": "system", "content": phy_prompt}, {"role": "user", "content": [{"type": "text", "text": "input"}]}],
    }
    ver_req = build_verification_request(
        base_request,
        original=base_request["candidate"],
        corrections={"stem_text": "修后物理题干"},
        reasons=["stem_modified"],
    )
    assert PHYSICS_VERIFY_SUPPLEMENT in ver_req["messages"][0]["content"]
