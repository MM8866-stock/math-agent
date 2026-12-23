"""学科代码规范化、上海高中新推学科（英语、物理）收卷范围校验与来源冲突判定。"""

from __future__ import annotations

from collections.abc import Mapping
import re

from app.utils.errors import BusinessError, ErrorCode

MATH_SUBJECT = "math"
ENGLISH_SUBJECT = "english"
PHYSICS_SUBJECT = "physics"
HIGH_SCHOOL_STAGE = "high_school"
SHANGHAI_REGION = "上海"
SHANGHAI_HIGH_SCHOOL_GRADES: tuple[str, ...] = ("高一", "高二", "高三")
ENGLISH_HIGH_SCHOOL_GRADES: tuple[str, ...] = SHANGHAI_HIGH_SCHOOL_GRADES
SHANGHAI_ROLLOUT_SUBJECTS: frozenset[str] = frozenset({ENGLISH_SUBJECT, PHYSICS_SUBJECT})

_SHANGHAI_GRADE_SET = frozenset(SHANGHAI_HIGH_SCHOOL_GRADES)
_ENGLISH_GRADE_SET = _SHANGHAI_GRADE_SET
_HIGH_SCHOOL_STAGES = frozenset({"high_school", "高中"})
_CANONICAL_SUBJECTS = frozenset({"math", "english", "physics", "chemistry", "biology"})
_SUBJECT_ALIASES: dict[str, str] = {
    "数学": "math",
    "英语": "english",
    "物理": "physics",
    "化学": "chemistry",
    "生物": "biology",
}
_SUBJECT_ZH_LABELS: dict[str, str] = {
    "math": "数学",
    "english": "英语",
    "physics": "物理",
    "chemistry": "化学",
    "biology": "生物",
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

_INFO_DATE_OR_YEAR_RE = re.compile(r"^\d{4}(?:[/-]\d{1,2}(?:[/-]\d{1,2})?|年?)$")
_NON_REGION_INFO_TOKENS = frozenset({
    "高中", "初中", "小学", "学前", "中职",
    "高一", "高二", "高三", "初一", "初二", "初三",
    "数学", "英语", "物理", "化学", "生物", "语文", "历史", "地理", "政治",
    "道德与法治", "科学", "信息技术", "通用技术",
    "不限", "未知", "其他", "综合",
    "期末", "期中", "一模", "二模", "三模", "月考", "周练",
    "单元测试", "同步练习", "阶段检测", "模拟预测", "高考真题",
    "开学考试", "学业水平考试", "合格考", "春考", "秋考",
    "一轮复习", "二轮复习", "专题练习", "强基计划",
})

_NON_SHANGHAI_TITLE_MARKERS: tuple[tuple[str, str], ...] = (
    ("北京", "北京"),
    ("天津", "天津"),
    ("重庆", "重庆"),
    ("河北", "河北"),
    ("山西", "山西"),
    ("内蒙古", "内蒙古"),
    ("辽宁", "辽宁"),
    ("吉林", "吉林"),
    ("黑龙江", "黑龙江"),
    ("江苏", "江苏"),
    ("浙江", "浙江"),
    ("安徽", "安徽"),
    ("福建", "福建"),
    ("江西", "江西"),
    ("山东", "山东"),
    ("河南", "河南"),
    ("湖北", "湖北"),
    ("湖南", "湖南"),
    ("广东", "广东"),
    ("广西", "广西"),
    ("海南", "海南"),
    ("四川", "四川"),
    ("贵州", "贵州"),
    ("云南", "云南"),
    ("西藏", "西藏"),
    ("陕西", "陕西"),
    ("甘肃", "甘肃"),
    ("青海", "青海"),
    ("宁夏", "宁夏"),
    ("新疆", "新疆"),
    ("香港", "香港"),
    ("澳门", "澳门"),
    ("台湾", "台湾"),
    ("武汉", "湖北武汉"),
    ("南京", "江苏南京"),
    ("苏州", "江苏苏州"),
    ("无锡", "江苏无锡"),
    ("常州", "江苏常州"),
    ("南通", "江苏南通"),
    ("杭州", "浙江杭州"),
    ("宁波", "浙江宁波"),
    ("温州", "浙江温州"),
    ("广州", "广东广州"),
    ("深圳", "广东深圳"),
    ("成都", "四川成都"),
    ("西安", "陕西西安"),
    ("郑州", "河南郑州"),
    ("长沙", "湖南长沙"),
    ("济南", "山东济南"),
    ("青岛", "山东青岛"),
    ("福州", "福建福州"),
    ("厦门", "福建厦门"),
    ("合肥", "安徽合肥"),
    ("石家庄", "河北石家庄"),
    ("太原", "山西太原"),
    ("沈阳", "辽宁沈阳"),
    ("大连", "辽宁大连"),
    ("长春", "吉林长春"),
    ("哈尔滨", "黑龙江哈尔滨"),
    ("南昌", "江西南昌"),
    ("南宁", "广西南宁"),
    ("海口", "海南海口"),
    ("贵阳", "贵州贵阳"),
    ("昆明", "云南昆明"),
    ("兰州", "甘肃兰州"),
    ("西宁", "青海西宁"),
    ("银川", "宁夏银川"),
    ("乌鲁木齐", "新疆乌鲁木齐"),
    ("拉萨", "西藏拉萨"),
    ("呼和浩特", "内蒙古呼和浩特"),
    ("全国甲卷", "全国"),
    ("全国乙卷", "全国"),
    ("全国I卷", "全国"),
    ("全国II卷", "全国"),
    ("全国Ⅰ卷", "全国"),
    ("全国Ⅱ卷", "全国"),
    ("全国一卷", "全国"),
    ("全国二卷", "全国"),
    ("新课标I卷", "全国"),
    ("新课标II卷", "全国"),
    ("新课标Ⅰ卷", "全国"),
    ("新课标Ⅱ卷", "全国"),
    ("新高考I卷", "全国"),
    ("新高考II卷", "全国"),
    ("新高考Ⅰ卷", "全国"),
    ("新高考Ⅱ卷", "全国"),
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


def is_math_subject(value: object) -> bool:
    """判断是否为数学学科（空白或 None 按历史默认 math 处理）。"""
    return (comparable_subject(value) or MATH_SUBJECT) == MATH_SUBJECT


def is_english_subject(value: object) -> bool:
    """判断是否为英语学科。"""
    return comparable_subject(value) == ENGLISH_SUBJECT


def is_physics_subject(value: object) -> bool:
    """判断是否为物理学科。"""
    return comparable_subject(value) == PHYSICS_SUBJECT


def shanghai_rollout_subject_code(value: object) -> str | None:
    """若属于已开放上海高中收卷与组卷的新学科（english / physics），返回规范代码，否则返回 None。"""
    code = comparable_subject(value)
    return code if code in SHANGHAI_ROLLOUT_SUBJECTS else None


def is_shanghai_rollout_subject(value: object) -> bool:
    """判断是否为采用上海高中高一至高三统一收卷边界的新推学科（英语、物理）。"""
    return shanghai_rollout_subject_code(value) is not None


def subject_zh_name(value: object, *, default: str = "该学科") -> str:
    """返回学科中文简称，用于错误提示与状态说明。"""
    code = comparable_subject(value)
    return _SUBJECT_ZH_LABELS.get(code, str(value).strip() if value else default)


def shanghai_rollout_label(value: object) -> str:
    """返回上海高中新推学科全称（如「上海高中英语」「上海高中物理」）。"""
    code = shanghai_rollout_subject_code(value)
    if code == PHYSICS_SUBJECT:
        return "上海高中物理"
    if code == ENGLISH_SUBJECT:
        return "上海高中英语"
    return f"上海高中{subject_zh_name(value)}"


def normalize_subject_code(value: object, *, default: str = MATH_SUBJECT) -> str:
    """校验并规范化学科代码：已知规范学科统一为英文小写码，空白显式报错，其余学科保持原行为。"""
    if value is None:
        return default
    cleaned = str(value).strip()
    if not cleaned:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "subject must not be empty")
    comparable = comparable_subject(cleaned)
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


def normalize_shanghai_high_school_grade(
    grade: str | None, *, subject: object = ENGLISH_SUBJECT,
) -> str:
    """上海高中新推学科（英语、物理）收卷必须显式指定高一、高二或高三。"""
    cleaned = (grade or "").strip()
    if cleaned not in _SHANGHAI_GRADE_SET:
        raise BusinessError(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            f"{shanghai_rollout_label(subject)}导入必须指定高一、高二或高三年级",
        )
    return cleaned


def normalize_shanghai_high_school_stage(
    stage: str | None, *, subject: object = ENGLISH_SUBJECT,
) -> str:
    """上海高中新推学科学段统一为 high_school，明确非高中学段拒绝。"""
    cleaned = (stage or "").strip()
    if not cleaned or cleaned in _HIGH_SCHOOL_STAGES or cleaned.casefold() in _HIGH_SCHOOL_STAGES:
        return HIGH_SCHOOL_STAGE
    raise BusinessError(
        ErrorCode.METADATA_SCOPE_UNSUPPORTED,
        f"{shanghai_rollout_label(subject)}导入仅支持高中学段（high_school）",
    )


def normalize_shanghai_region(
    region: str | None, *, subject: object = ENGLISH_SUBJECT,
) -> str:
    """上海高中新推学科地区默认上海，允许细化到上海各区，明确外省市拒绝。"""
    cleaned = (region or "").strip()
    if not cleaned or cleaned == "上海市":
        return SHANGHAI_REGION
    if cleaned.startswith(SHANGHAI_REGION):
        return cleaned
    raise BusinessError(
        ErrorCode.METADATA_SCOPE_UNSUPPORTED,
        f"{shanghai_rollout_label(subject)}导入仅支持上海地区试卷",
    )


def normalize_english_grade(grade: str | None) -> str:
    """上海高中英语新收卷必须显式指定高一、高二或高三。"""
    return normalize_shanghai_high_school_grade(grade, subject=ENGLISH_SUBJECT)


def normalize_english_stage(stage: str | None) -> str:
    """上海高中英语学段统一为 high_school，明确非高中学段拒绝。"""
    return normalize_shanghai_high_school_stage(stage, subject=ENGLISH_SUBJECT)


def normalize_english_region(region: str | None) -> str:
    """上海高中英语地区默认上海，允许细化到上海各区，明确外省市拒绝。"""
    return normalize_shanghai_region(region, subject=ENGLISH_SUBJECT)


def normalize_batch_grade(subject: object, grade: str | None) -> str | None:
    """校验批次可选年级：上海高中英语/物理必填高一至高三；其他学科未传保持 None，传入空白拒绝。"""
    if is_shanghai_rollout_subject(subject):
        return normalize_shanghai_high_school_grade(grade, subject=subject)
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
    """核对已有年级与批次范围；信息栏有明确年级时不再用标题否决。"""
    expected = (expected_grade or "").strip()
    if not expected:
        return None
    current = (existing_grade or "").strip()
    if current and current != expected:
        return current
    raw_matches = extract_explicit_grades(raw_grade)
    if raw_matches and expected not in raw_matches:
        return raw_matches[0]
    if len(raw_matches) == 1:
        return None
    title_matches = extract_explicit_grades(title)
    if title_matches and expected not in title_matches:
        return title_matches[0]
    return None


def _is_non_region_info_token(value: str) -> bool:
    """识别组卷网信息栏缺省省份时错位落入首项的年级、日期、学科或考试类型。"""
    if value in _NON_REGION_INFO_TOKENS or _INFO_DATE_OR_YEAR_RE.match(value):
        return True
    return bool(extract_explicit_grades(value))


def find_shanghai_region_conflict(
    *,
    title: str | None = None,
    province: str | None = None,
    existing_region: str | None = None,
) -> str | None:
    """检查上海高中收卷的明确外省市证据；无地区证据时返回 None。"""
    return find_english_region_conflict(
        title=title,
        province=province,
        existing_region=existing_region,
    )


def find_english_region_conflict(
    *,
    title: str | None = None,
    province: str | None = None,
    existing_region: str | None = None,
) -> str | None:
    """检查上海高中英语收卷的明确外省市证据；无地区证据时返回 None。"""
    existing = (existing_region or "").strip()
    if existing and existing != "上海市" and not existing.startswith(SHANGHAI_REGION):
        return existing

    prov = (province or "").strip()
    if prov and prov != "上海市" and not prov.startswith(SHANGHAI_REGION):
        if not _is_non_region_info_token(prov):
            return prov

    text = (title or "").strip()
    if not text:
        return None

    try:
        from app.services.papers.metadata_inference import infer_paper_region
    except ImportError:
        infer_paper_region = None

    inferred = infer_paper_region(text) if infer_paper_region is not None else None
    if inferred and inferred != "上海市" and not inferred.startswith(SHANGHAI_REGION):
        return inferred

    sh_pos = text.find(SHANGHAI_REGION)
    if inferred and inferred.startswith(SHANGHAI_REGION) and sh_pos == -1:
        for marker, canonical in _NON_SHANGHAI_TITLE_MARKERS:
            if text.startswith(marker):
                return canonical
        return None

    earliest_conflict: tuple[int, str] | None = None
    for marker, canonical in _NON_SHANGHAI_TITLE_MARKERS:
        pos = text.find(marker)
        if pos != -1 and (sh_pos == -1 or pos < sh_pos):
            if earliest_conflict is None or pos < earliest_conflict[0]:
                earliest_conflict = (pos, canonical)
    return earliest_conflict[1] if earliest_conflict is not None else None
