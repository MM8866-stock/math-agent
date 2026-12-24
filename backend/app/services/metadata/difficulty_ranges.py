"""按专题和上海 21 题卷题位查询允许的难度档位。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.services.metadata.catalog import SEED_DIR

DIFFICULTY_RANGES_PATH = SEED_DIR / "difficulty_ranges_v1.json"
Grade = Literal["简单", "中等", "较难", "极难"]
DIFFICULTY_GRADES = get_args(Grade)

RuleKind = Literal["fill_blank", "choice", "subjective"]
Position = Annotated[int, Field(ge=1, le=21)]


def _ascending(bounds: tuple[Grade, Grade]) -> tuple[Grade, Grade]:
    if DIFFICULTY_GRADES.index(bounds[0]) > DIFFICULTY_GRADES.index(bounds[1]):
        raise ValueError("难度区间起点不得高于终点")
    return bounds


GradeRange = Annotated[tuple[Grade, Grade], AfterValidator(_ascending)]


class _RuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _TopicRule(_RuleModel):
    kinds: Annotated[tuple[RuleKind, ...], Field(min_length=1)] | None = None
    requires_final_position: bool = False
    grades: GradeRange | None = None
    parts: dict[Annotated[str, Field(pattern=r"^[1-9][0-9]*$")], GradeRange] = Field(
        default_factory=dict
    )
    after_first: GradeRange | None = None

    @model_validator(mode="after")
    def validate_parts(self) -> Self:
        if self.grades is None and not self.parts and self.after_first is None:
            raise ValueError("专题至少需要一个难度区间")
        if (self.parts or self.after_first is not None) and self.kinds != ("subjective",):
            raise ValueError("专题小问区间仅适用于解答题")
        return self


class _PositionRule(_RuleModel):
    start: Position
    end: Position
    kind: RuleKind
    grades: GradeRange
    final_position: bool = False
    last_part: GradeRange | None = None

    @model_validator(mode="after")
    def validate_position(self) -> Self:
        if self.start > self.end:
            raise ValueError("题位区间起点不得大于终点")
        if self.last_part is not None and self.kind != "subjective":
            raise ValueError("题位末问区间仅适用于解答题")
        return self


class DifficultyRanges(_RuleModel):
    version: Literal["difficulty_ranges_v1"]
    first_subjective_part: GradeRange
    topics: dict[Annotated[str, Field(min_length=1)], _TopicRule] = Field(min_length=1)
    positions: tuple[_PositionRule, ...]

    @model_validator(mode="after")
    def validate_coverage(self) -> Self:
        positions = [
            position
            for rule in self.positions
            for position in range(rule.start, rule.end + 1)
        ]
        if sorted(positions) != list(range(1, 22)):
            raise ValueError("上海卷题位须覆盖第 1 至 21 题且不得重复")
        return self


def load_difficulty_ranges(path: Path = DIFFICULTY_RANGES_PATH) -> DifficultyRanges:
    return DifficultyRanges.model_validate_json(path.read_bytes())


_RULES = load_difficulty_ranges()


@dataclass(frozen=True)
class DifficultyRangeMatch:
    allowed: frozenset[Grade] | None
    conflict: bool = False


def _allowed(bounds: GradeRange) -> frozenset[Grade]:
    start, end = (DIFFICULTY_GRADES.index(grade) for grade in bounds)
    return frozenset(DIFFICULTY_GRADES[start : end + 1])


def _topic_bounds(
    topic: str | None,
    part_index: int | None,
    kind: str | None,
    position: _PositionRule | None,
) -> GradeRange | None:
    rule = _RULES.topics.get(topic) if topic is not None else None
    if rule is not None and (
        (rule.kinds is not None and kind not in rule.kinds)
        or (rule.requires_final_position and (position is None or not position.final_position))
    ):
        rule = None
    if rule is not None and part_index is not None:
        specific = rule.parts.get(str(part_index))
        if specific is not None:
            return specific
        if part_index > 1 and rule.after_first is not None:
            return rule.after_first
    if part_index == 1 and kind == "subjective":
        return _RULES.first_subjective_part
    return rule.grades if rule is not None else None


def _position_bounds(
    position: _PositionRule | None, part_index: int | None, part_count: int | None
) -> GradeRange | None:
    if position is None:
        return None
    if (
        position.last_part is not None
        and part_count is not None
        and part_count > 1
        and part_index == part_count
    ):
        return position.last_part
    return position.grades


def explain_range(
    topic: str | None,
    paper_position: int | None,
    part_index: int | None,
    part_count: int | None,
    question_kind: str | None,
) -> DifficultyRangeMatch:
    """题位按原卷题号传入。整题的 part_index 传 None，明确小问从 1 起算。"""
    if part_count is not None and part_count < 1:
        raise ValueError("小问总数须为正数")
    if part_index is not None and (
        part_index < 1 or (part_count is not None and part_index > part_count)
    ):
        raise ValueError("小问序号须从 1 起算且不得超出小问总数")
    kind = "subjective" if question_kind == "proof" else question_kind
    position = next(
        (
            rule
            for rule in _RULES.positions
            if paper_position is not None
            and rule.kind == kind
            and rule.start <= paper_position <= rule.end
        ),
        None,
    )
    topic_bounds = _topic_bounds(topic, part_index, kind, position)
    position_bounds = _position_bounds(position, part_index, part_count)
    if topic_bounds is None:
        return DifficultyRangeMatch(_allowed(position_bounds) if position_bounds else None)
    topic_allowed = _allowed(topic_bounds)
    if position_bounds is None:
        return DifficultyRangeMatch(topic_allowed)
    common = topic_allowed & _allowed(position_bounds)
    return DifficultyRangeMatch(common or topic_allowed, conflict=not common)


def difficulty_range(
    topic: str | None,
    paper_position: int | None,
    part_index: int | None,
    part_count: int | None,
    question_kind: str | None,
) -> frozenset[Grade] | None:
    """返回按两类规则确定的允许档位，规则均不覆盖时返回 None。"""
    return explain_range(topic, paper_position, part_index, part_count, question_kind).allowed
