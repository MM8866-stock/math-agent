"""仅为自动审核提供可验证的图文/选项冲突；不补写内容，不替代人工判断。"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

from app.services.questions.figure_duplicates import (
    effective_figures, explicit_figure_tokens, verified_figure_identities,
)
from app.services.questions.option_figures import OPTION_LABELS, structured_option_entries

PDF_ISSUES = {
    "missing_figure": "题目缺少配图",
    "figure_reference_invalid": "正文或选项引用的配图不存在或已排除，请核对原图",
    "option_figure_invalid": "选项与有效配图不对应，请核对标签和归属",
    "answer_option_invalid": "答案字母不在本题明确列出的选项中，请核对原卷",
    "solution_figure_required": "原卷明确需要独立解析图，当前未找到有效配图，请核对",
    "reprint_unresolved": "疑似重印内容尚未核清，请对照原题与解析区的图文",
    "figure_duplicate_invalid": "重复图与保留图的来源、选项或引用不一致，请人工核对",
}

_CONTENT_FIELDS = (
    "stem_text", "options_json", "answer_text", "analysis_text", "solution_text",
    "key_point_text", "notes_text", "formulas",
)


def pdf_issue_text(code: str) -> str:
    """只输出已知的检查提示，不回显未知原文或模型日志。"""
    return PDF_ISSUES.get(code, "题目结构或来源材料仍有疑问，请对照原图核对")


def _choice_letters(answer) -> set[str]:
    """只识别整项就是答案标签的形式。不解析式子、分问编号、推导或自然语言。"""
    if not isinstance(answer, str) or not 1 <= len(answer) <= 64:
        return set()
    value = unicodedata.normalize("NFKC", answer).strip()
    if re.fullmatch(r"[A-Z]|[A-H]{2,8}", value):
        return set(value)
    if re.fullmatch(r"[A-Z](?:[\s,;、]+[A-Z]){1,7}", value):
        return set(re.findall("[A-Z]", value))
    return set()


def automatic_content_issues(values: dict, *, figure_refs: list, auxiliary_required: bool = False) -> list[str]:
    """核对最终可见内容，不把“如图”、多张图、相似度或分问数量视作缺图证据。"""
    figures = values.get("figures")
    visible = effective_figures(figures) if isinstance(figures, list) else []
    visible = [row for row in visible or [] if isinstance(row, dict)]
    source = verified_figure_identities(figure_refs)
    counts = Counter(str(row.get("artifact_id")) for row in visible)
    available = {}
    for row in visible:
        artifact = str(row.get("artifact_id"))
        if artifact in source and counts[artifact] == 1:
            fid, part = source[artifact]
            if row.get("figure_id", fid) == fid and row.get("source_part_id", part) == part:
                available[artifact] = fid

    issues = []
    referenced = explicit_figure_tokens([values.get(key) for key in _CONTENT_FIELDS])
    if referenced - set(available) - set(available.values()):
        issues.append("figure_reference_invalid")

    # 只用真实 label，不能给旧版字符串选项按位置虚构 A/B/C。
    options = structured_option_entries(values.get("options_json")) or []
    labels = {entry["label"] for entry in options if entry["label"] in OPTION_LABELS}
    bound_labels = set()
    for row in visible:
        label = row.get("option_label")
        if label is None:
            continue
        if (not isinstance(label, str) or label not in labels or row.get("role") != "stem"
                or str(row.get("artifact_id")) not in available):
            issues.append("option_figure_invalid")
            break
        bound_labels.add(label)
    else:
        if any(not entry["text"].strip() and entry["label"] not in bound_labels for entry in options):
            issues.append("option_figure_invalid")

    if (values.get("question_type") == "choice" and labels and len(labels) == len(options)
            and _choice_letters(values.get("answer_text")) - labels):
        issues.append("answer_option_invalid")
    if auxiliary_required is True and not any(
        row.get("role") == "solution" and str(row.get("artifact_id")) in available for row in visible
    ):
        issues.append("solution_figure_required")
    return issues


def current_pdf_issue(candidate, job) -> str | None:
    """只约束新 PDF 任务的自动决策，不改变旧合同，也不阻止人工裁定。"""
    from app.services.imports.ai_review_config import PDF_CONTENT_POLICY
    from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE

    inputs = getattr(job, "stage_inputs", None) or {}
    evidence = getattr(candidate, "split_evidence", None) or {}
    if (inputs.get("pipeline_version") != "mineru-region-v1" or "recognition_review" in inputs
            or evidence.get("source_type") == "pdf_manual" or "recognition_review" in evidence):
        return None
    # AI 任务按独立冻结的审核策略判断；纯规则分流则按新定位协议。
    review = inputs.get("ai_review")
    if isinstance(review, dict):
        if review.get("content_consistency_policy") != PDF_CONTENT_POLICY:
            return None
    elif (inputs.get("layout_config") or {}).get("label_contract_version") != LABEL_CONTRACT_SOURCE_COMPLETE:
        return None
    values = {key: getattr(candidate, key, None) for key in (*_CONTENT_FIELDS, "figures", "question_type")}
    issues = automatic_content_issues(values, figure_refs=evidence.get("figure_refs") or [])
    return next(iter(issues), None)
