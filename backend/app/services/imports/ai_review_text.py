"""审核结论的中文说明。只翻译已确认的结构化状态，不从说明反推审核资格。"""
from __future__ import annotations

_FIELD_LABELS = {
    "stem_text": "题干", "options_json": "选项", "answer_text": "答案", "analysis_text": "分析",
    "solution_text": "解析", "key_point_text": "点睛",
    "figures": "配图", "notes_text": "独立备注", "formulas": "公式", "transcription": "图文转写",
}
_CHECK_LABELS = {
    "source_completeness": "原图完整性", "question_completeness": "题干完整性",
    "figure_correspondence": "配图归属", "transcription": "图文转写", "options_and_formulas": "选项与公式",
    "answer_presence": "答案", "solution_presence": "解析", "notes_presence": "独立备注",
    "solvable": "题目可解性", "answer_correctness": "答案正确性", "solution_consistency": "解析一致性",
}
_STRUCTURAL_PROBLEMS = {
    "solution_figure_review_required": "请对照原解析确认是否有配图，并核对图的数量和位置",
    "missing_page_evidence": "缺少完整原页，无法确认解析是否含图",
    "option_figure_missing": "图片选项缺少对应配图，请逐项核对",
    "content_asset_formula_unconfirmed": "尚未确认图片是否为纯公式，请核对公式转写和配图",
    "missing_stem": "缺少题干，请对照原图补全",
    "missing_answer": "未识别到答案，请核对原图是否提供答案",
    "missing_solution": "未识别到解析，请核对原图是否提供解析",
    "missing_options": "选项不完整，请对照原图核对",
    "answer_expected_missing": "原卷有答案片段，但未识别出答案",
    "solution_expected_missing": "原卷有解析片段，但未识别出解析",
    "answer_source_state_conflict": "答案内容与原卷标注的答案状态不一致",
    "solution_source_state_conflict": "解析内容与原卷标注的解析状态不一致",
    "answer_source_ref_missing": "答案缺少对应的原卷片段",
    "solution_source_ref_missing": "解析缺少对应的原卷片段",
    "source_structure_conflict": "原卷片段的归属有冲突，请核对题干、答案和解析的分界",
    "source_crop_incomplete": "原图裁剪不完整，请检查是否截断题目",
    "source_content_unavailable": "原卷内容无法读取，请核对来源材料",
    "missing_local_image_artifact": "缺少已保存的原图，请核对来源材料",
    "missing_figure": "题目缺少配图",
    "figure_asset_missing": "原图中的配图未完整提取",
    "figure_asset_uncertain": "尚不能确定图片内容，请核对是否属于本题",
    "figure_role_unresolved": "配图归属不明，请核对属于题干、选项还是解析",
    "figure_binding_unresolved": "配图与题目内容的对应关系不明确",
    "block_role_unresolved": "原卷片段的归属不明确，请核对题干、选项、答案和解析",
    "text_binding_unresolved": "部分文字的归属不明确，请对照原图确认",
    "option_identity_invalid": "选项序号无效或重复，请对照原图确认",
    "option_labels_incomplete": "选项序号不完整，请对照原图补全",
    "option_labels_unresolved": "选项序号与内容的对应关系不明确",
    "option_prefix_unresolved": "无法区分选项序号和正文开头，请对照原图确认",
    "unknown_question_type": "题型尚未确定",
    "reparse_in_progress": "正在重新识别题目，请稍后核对",
    "ai_generated_provenance_invalid": "自动生成的内容与来源记录不一致，请核对",
    "unresolved_hard_gate": "题目仍有未核实的内容，请对照原图确认",
    # 英语、物理识别标记的材料与题型风险。
    "listening_audio_missing": "听力题目缺少必需音频材料，请人工核对",
    "shared_material_missing": "题目缺少所依赖的共享背景或语篇词库材料，请人工核对",
    "required_diagram_or_table_missing": "题目缺少所依赖的电路图、受力图、实验装置图或数据表格，请人工核对",
    "cross_source_ownership_unresolved": "跨来源片段归属无法唯一证明，请人工核对",
    "english_question_kind_unverified": "人工调整区域后英语题型待确认，请人工核对",
    "physics_question_kind_unverified": "人工调整区域后物理题型待确认，请人工核对",
    # 识别模型闭合清单（recognition_problems.MODEL_PROBLEM_CODES）中的其余代码。
    "stem_unreadable": "题干有缺字或模糊处，请对照原图逐字核对",
    "options_unreadable": "选项有缺字或模糊处，请对照原图逐字核对",
    "answer_unreadable": "答案或解析原图有缺字或模糊处，请对照原图逐字核对",
    "answer_source_unusable": "答案原图空白、无法打开或不属于本题，请核对答案来源",
    "content_cut_off": "原图疑似裁切不全，请检查题目是否被截断",
    "notes_uncertain": "备注看不清或归属不确定，请对照原图核对",
    "unclassified_problem": "识别模型报告了未归类的问题，请对照原图全面核对",
}
STRUCTURAL_FALLBACK = "题目结构或来源材料仍有疑问，请对照原图核对"


def field_label(field: str) -> str:
    return _FIELD_LABELS.get(field, "题目内容")


def structural_problem(code: str) -> str:
    return _STRUCTURAL_PROBLEMS.get(code, STRUCTURAL_FALLBACK)


def check_problem(name: str) -> str:
    return f"{_CHECK_LABELS.get(name, '题目内容')}仍需核对"


_FIELD_STATES = {
    "ok": "已核对", "missing": "有遗漏", "misplaced": "归属有误", "incorrect": "与原图有差异",
    "uncertain": "待确认", "not_applicable": "无需核对",
}
_MATERIAL = {"complete": "原图完整", "incomplete": "原图不完整", "uncertain": "原图是否完整尚不能确定"}
_TRANSCRIPTION = {"consistent": "图文转写一致", "needs_correction": "转写需修正", "uncertain": "转写待核对"}
_FIGURES = {"matched": "配图对应正确", "mismatched": "配图对应有误", "not_applicable": "无配图", "uncertain": "配图归属待确认"}
_ANSWER = {"correct": "答案正确", "incorrect": "答案有误", "uncertain": "答案待确认", "not_checked": "未检查答案正确性"}
_SOLUTION = {"consistent": "解析一致", "inconsistent": "解析不一致", "uncertain": "解析待确认", "not_checked": "未检查解析一致性"}


def _fields_summary(labels: tuple[str, ...], states: list[str]) -> str:
    groups: dict[str, list[str]] = {}
    for label, state in zip(labels, states, strict=True):
        groups.setdefault(state, []).append(label)
    return "，".join(
        "无" + "、".join(names) if state == "not_applicable" else "、".join(names) + _FIELD_STATES[state]
        for state, names in groups.items()
    )


def _check_evidence(name: str, states: list[str], *, field_names: tuple[str, ...] | list[str] | None = None) -> str:
    first = states[0]
    if name == "source_completeness":
        return _MATERIAL[first] + ("，来源标注与原图有冲突" if len(states) > 1 else "")
    if name == "question_completeness":
        return f"{_MATERIAL[first]}，题干{_FIELD_STATES[states[1]]}"
    if name == "figure_correspondence":
        if states[1] in ("ok", "not_applicable"):
            return _FIGURES[first]
        return f"{_FIGURES[first]}，配图内容{_FIELD_STATES[states[1]]}"
    if name in ("transcription", "options_and_formulas"):
        if name == "transcription" and field_names is not None:
            labels = tuple(_FIELD_LABELS[field] for field in field_names)
        else:
            labels = (("题干", "选项", "答案", "解析", "配图", "独立备注", "公式")
                      if name == "transcription" else ("题干", "选项", "公式"))[:len(states) - 1]
        return f"{_TRANSCRIPTION[first]}，{_fields_summary(labels, states[1:])}"
    if name.endswith("_presence"):
        label = _CHECK_LABELS[name]
        source = {"present": f"原图有{label}", "absent": f"原图无{label}", "uncertain": f"原图是否有{label}待确认"}
        detail = "" if states[1] == "not_applicable" else f"，{label}{_FIELD_STATES[states[1]]}"
        return source[first] + detail + ("，来源标注与原图有冲突" if len(states) > 2 else "")
    if name == "solvable":
        return f"{_MATERIAL[first]}，题干{_FIELD_STATES[states[1]]}，{_ANSWER[states[2]]}，{_SOLUTION[states[3]]}"
    return (_ANSWER if name == "answer_correctness" else _SOLUTION)[first]


def projected_check(name: str, status: str, states: list[str], *, field_names: tuple[str, ...] | list[str] | None = None) -> dict:
    # 原枚举只用于精确比对历史审核凭证，不投影给客户端。
    return {"status": status, "evidence": _check_evidence(name, states, field_names=field_names), "image_ids": [], "_states": states}


_LEGACY_PREFIXES = {
    "question-ai-review-compact-v2": "服务端 compact-v2 枚举投影（非模型逐项论证）：",
    "question-ai-review-transcription-v3": "服务端 transcription-v3 图文枚举投影（不含数学审核）：",
    **{f"question-ai-review-transcription-v{v}": f"服务端 transcription-v{v} 修后图文枚举投影（不含数学审核）："
       for v in range(4, 8)},
}


def review_checks_match(stored: object, current: dict, wire: str | None) -> bool:
    """仅允许整份旧格式或整份新格式，不能跳过历史 evidence、状态和图片的校验。"""
    if stored == current:
        return True
    prefix = _LEGACY_PREFIXES.get(wire or "question-ai-review-compact-v2")
    if not prefix or not isinstance(stored, dict):
        return False
    legacy = {}
    for key, check in current.items():
        old = dict(check)
        states = old.pop("_states", None)
        if states and check["status"] != "deferred":
            old["evidence"] = prefix + ", ".join(states)
        legacy[key] = old
    return stored == legacy


def verification_failure_code(record: dict) -> str | None:
    """旧版二审只在最后一条调用记录保存技术子码，未发出请求时仅有跳过原因。"""
    meta = record.get("post_repair_verification")
    if not isinstance(meta, dict) or meta.get("triggered") is not True or meta.get("verified") is not False:
        return None
    code = meta.get("failure_code") or meta.get("skip_reason")
    if not code:
        calls = record.get("_attempts")
        last = calls[-1] if isinstance(calls, list) and calls else None
        if isinstance(last, dict) and last.get("phase") == "verify" and last.get("status") == "failed":
            code = last.get("code")
    return code if isinstance(code, str) else None


def public_check_evidence(name: str, value: str) -> str:
    """历史枚举只按原格式解读，模型写的核对说明仍按原文展示。"""
    if not value.startswith("服务端 "):
        return value
    for prefix in _LEGACY_PREFIXES.values():
        if value.startswith(prefix):
            try:
                return _check_evidence(name, value[len(prefix):].split(", "))
            except (ValueError, KeyError, IndexError):
                return "此项核对说明不完整，请对照原图确认"
    return value
