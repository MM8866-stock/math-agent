"""Content quality checks for question ingestion."""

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
    """Return content status and issue descriptors for one draft."""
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
    """Apply derived content status unless the draft is already terminal."""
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
    """Persist detected issues for later quality analysis."""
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
