"""从完整私有快照只读投影独立盲审白名单，绝不透传元数据。"""

from typing import Any

from app.schemas.difficulty_reference import (
    BlindFigure,
    BlindOption,
    BlindQuestion,
    CourseScope,
)
from app.utils.errors import BusinessError, ErrorCode

OPTION_LABELS = tuple("ABCDEFGH")


def _text(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise ValueError("数学文本字段不是字符串")


def _options(value: object) -> list[BlindOption]:
    if value is None:
        return []
    if isinstance(value, dict) and "options" in value:
        value = value["options"]
    elif isinstance(value, dict):
        pairs = [(label, value[label]) for label in OPTION_LABELS if label in value]
        if value and not pairs:
            raise ValueError("选项结构不可识别")
        value = [{"label": label, "text": text} for label, text in pairs]
    if not isinstance(value, list):
        raise ValueError("选项不是列表")
    result: list[BlindOption] = []
    for row in value:
        if isinstance(row, str):
            result.append(BlindOption(label=None, text=row))
        elif isinstance(row, dict):
            result.append(BlindOption(label=row.get("label"), text=row.get("text")))
        else:
            raise ValueError("选项文本不可识别")
    labels = [row.label for row in result if row.label is not None]
    if len(labels) != len(set(labels)):
        raise ValueError("选项标签重复")
    return result


def _formulas(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        if not all(isinstance(row, str) for row in value):
            raise ValueError("公式列表含非字符串")
        return list(value)
    if not isinstance(value, dict):
        raise ValueError("公式结构不可识别")
    result: list[str] = []
    if "latex" in value:
        if not isinstance(value["latex"], str):
            raise ValueError("latex不是字符串")
        result.append(value["latex"])
    for key in ("inline", "block"):
        if key in value:
            rows = value[key]
            if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
                raise ValueError("公式分组含非字符串")
            result.extend(rows)
    return result


def project_blind_question(
    payload: dict[str, Any], *, course_scope: CourseScope
) -> BlindQuestion:
    try:
        if not isinstance(payload, dict):
            raise ValueError("快照不是对象")
        options = _options(payload.get("options_json"))
        figures_value = payload.get("figures")
        if not isinstance(figures_value, list):
            raise ValueError("配图不是列表")
        figures: list[BlindFigure] = []
        for position, row in enumerate(figures_value, 1):
            if not isinstance(row, dict):
                raise ValueError("配图记录不是对象")
            figure = BlindFigure(
                artifact_id=row.get("artifact_id"),
                path=f"题图 {position}",
                role=row.get("role"),
                option_label=row.get("option_label"),
            )
            if figure.option_label is not None and figure.role != "stem":
                raise ValueError("选项图没有明确题干角色")
            figures.append(figure)
        bound_labels = {row.option_label for row in figures if row.option_label is not None}
        option_labels = {row.label for row in options if row.label is not None}
        if not bound_labels.issubset(option_labels):
            raise ValueError("选项图没有对应的显式选项标签")
        if any(
            not row.text.strip() and (row.label is None or row.label not in bound_labels)
            for row in options
        ):
            raise ValueError("空文本选项没有明确绑定图片")
        stem = _text(payload.get("stem_text"))
        has_stem_figure = any(
            row.role == "stem" and row.option_label is None for row in figures
        )
        if not (stem and stem.strip()) and not has_stem_figure:
            raise ValueError("没有可读题干或独立题干图")
        return BlindQuestion(
            question_type=payload.get("question_type"),
            course_scope=course_scope,
            stem_text=stem,
            options=options,
            answer_text=payload.get("answer_text"),
            analysis_text=payload.get("analysis_text"),
            solution_text=payload.get("solution_text"),
            key_point_text=payload.get("key_point_text"),
            notes_text=payload.get("notes_text"),
            formulas=_formulas(payload.get("formulas")),
            figures=figures,
        )
    except (ValueError, TypeError) as exc:
        raise BusinessError(
            ErrorCode.INVALID_FILE, "参考题快照不符合盲审内容契约"
        ) from exc
