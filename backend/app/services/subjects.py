"""学科代码规范化、上海高中英语收卷范围校验与来源冲突判定。"""

from __future__ import annotations

from collections.abc import Mapping
import re

from app.utils.errors import BusinessError, ErrorCode

MATH_SUBJECT = "math"
ENGLISH_SUBJECT = "english"
HIGH_SCHOOL_STAGE = "high_school"
SHANGHAI_REGION = "上海"
ENGLISH_HIGH_SCHOOL_GRADES: tuple[str, ...] = ("高一", "高二", "高三")

_ENGLISH_GRADE_SET = frozenset(ENGLISH_HIGH_SCHOOL_GRADES)
_HIGH_SCHOOL_STAGES = frozenset({"high_school", "高中"})
_CANONICAL_SUBJECTS = frozenset({"math", "english", "physics", "chemistry", "biology"})
_SUBJECT_ALIASES: dict[str, str] = {
    "数学": "math",
    "英语": "english",
    "物理": "physics",
    "化学": "chemistry",
    "生物": "biology",
}

_EXPLICIT_GRADE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"高一|十年级"), "高一"),
    (re.compile(r"高二|十一年级"), "高二"),
    (re.compile(r"高三|十二年级"), "高三"),
    (re.compile(r"初一|七年级"), "初一"),
    (re.compile(r"初二|八年级"), "初二"),
    (re.compile(r"初三|九年级|中考"), "初三"),
    (re.compile(r"初中"), "初中"),
    (re.compile(r"小学|(?<![高初十])[一二三四五六]年级"), "小学"),
)


def comparable_subject(value: object) -> str:
    """将学科字符串归一到可比口径；空白返回空串，已知中英文别名对齐规范码。"""
    if value is None:
        return ""
    cleaned = str(value).strip()
    if not cleaned:
        return ""
    if cleaned in _SUBJECT_ALIASES:
        return _SUBJECT_ALIASES[cleaned]
    lowered = cleaned.casefold()
    return lowered if lowered in _CANONICAL_SUBJECTS else cleaned


def is_english_subject(value: object) -> bool:
    """判断是否为英语学科。"""
    return comparable_subject(value) == ENGLISH_SUBJECT


def normalize_subject_code(value: object, *, default: str = MATH_SUBJECT) -> str:
    """校验并规范化学科代码：英语统一为 english，空白显式报错，其余学科保持原行为。"""
    if value is None:
        return default
    cleaned = str(value).strip()
    if not cleaned:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "subject must not be empty")
    comparable = comparable_subject(cleaned)
    if comparable == ENGLISH_SUBJECT:
        return ENGLISH_SUBJECT
    if comparable in _CANONICAL_SUBJECTS:
        return comparable
    return cleaned


def same_subject(left: object, right: object) -> bool:
    """判断两个实体的学科是否一致（缺省按历史默认 math 处理）。"""
    left_code = comparable_subject(left) or MATH_SUBJECT
    right_code = comparable_subject(right) or MATH_SUBJECT
    return left_code == right_code


def frozen_job_subject(stage_inputs: Mapping[str, object] | None) -> str | None:
    """读取导入任务冻结在 stage_inputs 中的显式学科；历史未记录时返回 None。"""
    if not isinstance(stage_inputs, Mapping):
        return None
    raw = stage_inputs.get("subject")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return normalize_subject_code(raw)


def normalize_english_grade(grade: str | None) -> str:
    """上海高中英语新收卷必须显式指定高一、高二或高三。"""
    cleaned = (grade or "").strip()
    if cleaned not in _ENGLISH_GRADE_SET:
        raise BusinessError(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            "上海高中英语导入必须指定高一、高二或高三年级",
        )
    return cleaned


def normalize_english_stage(stage: str | None) -> str:
    """上海高中英语学段统一为 high_school，明确非高中学段拒绝。"""
    cleaned = (stage or "").strip()
    if not cleaned or cleaned in _HIGH_SCHOOL_STAGES or cleaned.casefold() in _HIGH_SCHOOL_STAGES:
        return HIGH_SCHOOL_STAGE
    raise BusinessError(
        ErrorCode.METADATA_SCOPE_UNSUPPORTED,
        "上海高中英语导入仅支持高中学段（high_school）",
    )


def normalize_english_region(region: str | None) -> str:
    """上海高中英语地区默认上海，允许细化到上海各区，明确外省市拒绝。"""
    cleaned = (region or "").strip()
    if not cleaned or cleaned == "上海市":
        return SHANGHAI_REGION
    if cleaned.startswith(SHANGHAI_REGION):
        return cleaned
    raise BusinessError(
        ErrorCode.METADATA_SCOPE_UNSUPPORTED,
        "上海高中英语导入仅支持上海地区试卷",
    )


def normalize_batch_grade(subject: object, grade: str | None) -> str | None:
    """校验批次可选年级：英语必填高一至高三；其他学科未传保持 None，传入空白拒绝。"""
    if is_english_subject(subject):
        return normalize_english_grade(grade)
    if grade is None:
        return None
    cleaned = grade.strip()
    if not cleaned:
        raise BusinessError(ErrorCode.METADATA_SCOPE_UNSUPPORTED, "批次年级不能为空白")
    return cleaned


def extract_explicit_grades(text: str | None) -> tuple[str, ...]:
    """从来源字段或标题提取明确的学段年级标记，不按“一模/高考”猜测高三。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return ()
    found: list[str] = []
    for pattern, canonical in _EXPLICIT_GRADE_PATTERNS:
        if pattern.search(cleaned) and canonical not in found:
            found.append(canonical)
    return tuple(found)


def find_source_grade_conflict(
    expected_grade: str | None,
    *,
    title: str | None = None,
    raw_grade: str | None = None,
    existing_grade: str | None = None,
) -> str | None:
    """当批次或试卷已明确指定年级时，检查已有记录、来源信息栏和标题是否存在明确冲突。"""
    expected = (expected_grade or "").strip()
    if not expected:
        return None
    current = (existing_grade or "").strip()
    if current and current != expected:
        return current
    raw_matches = extract_explicit_grades(raw_grade)
    if raw_matches and expected not in raw_matches:
        return raw_matches[0]
    title_matches = extract_explicit_grades(title)
    if title_matches and expected not in title_matches:
        return title_matches[0]
    return None
