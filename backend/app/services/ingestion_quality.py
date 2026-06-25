"""题目导入后的内容质量检查。"""

from typing import Any

from sqlalchemy.orm import Session

from app.models.question_draft import (
    BindingStatus,
    ContentStatus,
    QuestionDraft,
    QuestionType,
)
from app.models.question_ingestion_issue import (
    IngestionIssueSeverity,
    QuestionIngestionIssue,
)


def evaluate_content_quality(draft: QuestionDraft) -> tuple[ContentStatus, list[dict[str, Any]]]:
    """评估单个草稿的内容质量状态。

    参数:
    draft: 待评估的题目草稿。

    返回:
    推导出的内容状态，以及可写入问题表的问题描述列表。
    """
    # 内容质检只判断“是否需要人工复核”，不直接删除草稿；
    # 有 error/warning/info 都会进入问题表，供审核页和导入报告展示。
    issues: list[dict[str, Any]] = []

    stem = (draft.stem_text or "").strip()
    if not stem:
        issues.append(
            {
                "issue_type": "empty_stem",
                "severity": IngestionIssueSeverity.error,
                "message": "题干为空",
            }
        )
    elif len(stem) < 8:
        issues.append(
            {
                "issue_type": "short_stem",
                "severity": IngestionIssueSeverity.warning,
                "message": "题干过短，可能切题不完整",
            }
        )

    if not draft.question_type or draft.question_type == QuestionType.unknown:
        issues.append(
            {
                "issue_type": "unknown_question_type",
                "severity": IngestionIssueSeverity.error,
                "message": "题型未识别",
            }
        )

    if draft.question_type == QuestionType.choice:
        option_count = len(draft.options_json or {})
        if option_count < 2:
            issues.append(
                {
                    "issue_type": "choice_options_missing",
                    "severity": IngestionIssueSeverity.error,
                    "message": "选择题选项不足",
                    "details": {"option_count": option_count},
                }
            )

    if draft.answer_text is None or not str(draft.answer_text).strip():
        issues.append(
            {
                "issue_type": "missing_answer",
                "severity": IngestionIssueSeverity.warning,
                "message": "答案为空",
            }
        )

    binding_detail = draft.binding_detail or {}
    page_constrained_binding = bool(binding_detail.get("page_constrained"))
    if draft.binding_status == BindingStatus.failed or (
        draft.binding_status == BindingStatus.low_confidence and not page_constrained_binding
    ):
        issues.append(
            {
                "issue_type": "binding_low_confidence",
                "severity": IngestionIssueSeverity.warning,
                "message": "题目与 OCR 块绑定置信度偏低",
                "details": {
                    "binding_status": draft.binding_status.value if draft.binding_status else None,
                    "binding_score": draft.binding_score,
                },
            }
        )

    if draft.confidence is not None and draft.confidence < 0.65:
        issues.append(
            {
                "issue_type": "low_parse_confidence",
                "severity": IngestionIssueSeverity.warning,
                "message": "解析置信度偏低",
                "details": {"confidence": draft.confidence},
            }
        )

    pages = draft.source_pages or []
    if isinstance(pages, list):
        page_numbers = {
            item.get("page_no")
            for item in pages
            if isinstance(item, dict) and item.get("page_no") is not None
        }
        if len(page_numbers) > 1 and (
            not page_constrained_binding
            or max(page_numbers) - min(page_numbers) + 1 == len(page_numbers)
        ):
            issues.append(
                {
                    "issue_type": "multi_page_question",
                    "severity": IngestionIssueSeverity.info,
                    "message": "题目来源跨页，需要审核题干是否完整",
                    "details": {"page_numbers": sorted(page_numbers)},
                }
            )

    has_error = any(item["severity"] == IngestionIssueSeverity.error for item in issues)
    # 当前业务口径很保守：只要存在任何问题，就不自动判为 ready。
    # 后续可按 severity 细分，但现阶段优先降低误入库风险。
    if has_error:
        return ContentStatus.needs_review, issues
    if issues:
        return ContentStatus.needs_review, issues
    return ContentStatus.ready, issues


def apply_content_quality(draft: QuestionDraft, *, force: bool = False) -> list[dict[str, Any]]:
    """把内容质量评估结果应用到草稿。

    参数:
    draft: 待更新的题目草稿。
    force: 是否强制覆盖已拒绝或已发布等终态。

    返回:
    本次评估得到的问题描述列表。
    """
    status, issues = evaluate_content_quality(draft)
    if force or draft.content_status not in (ContentStatus.rejected, ContentStatus.published):
        draft.content_status = status
    return issues


def record_ingestion_issues(
    session: Session,
    draft: QuestionDraft,
    issues: list[dict[str, Any]],
    *,
    stage: str = "content",
) -> None:
    """持久化导入质量问题。

    参数:
    session: 同步数据库会话。
    draft: 问题所属草稿。
    issues: evaluate_content_quality 产出的问题列表。
    stage: 问题所属导入阶段。
    """
    for item in issues:
        session.add(
            QuestionIngestionIssue(
                file_id=draft.file_id,
                draft_id=draft.id,
                stage=stage,
                issue_type=item["issue_type"],
                severity=item["severity"],
                message=item["message"],
                details=item.get("details"),
            )
        )
