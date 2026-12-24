"""三维难度比照实验。保留初始草案，实验只使用人工确认的版本。"""

from collections import Counter
from itertools import product
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    ValidationInfo,
    model_validator,
)

from app.services.metadata.catalog import LEVEL_ORDER, SEED_DIR
from app.services.metadata.matrix import MATRIX_KEYS, matrix_snapshot

ANCHOR_PATH = SEED_DIR / "difficulty_anchors_v1.json"
CONFIRMED_PATH = SEED_DIR / "difficulty_anchors_v1_1.json"


class DifficultyAnchor(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    question_id: UUID
    dimension: str
    level: str
    reason: str = Field(min_length=1, max_length=160)


class DifficultyAnchors(RootModel[list[DifficultyAnchor]]):
    @model_validator(mode="after")
    def validate_coverage(self, info: ValidationInfo):
        counts = Counter((a.dimension, a.level) for a in self.root)
        expected = {key: 3 for key in product(MATRIX_KEYS, LEVEL_ORDER)}
        if info.context and info.context["confirmed"]:
            # 2026-12-24 用户把第 5 题的知识广度由 L1 改为 L2。补选题尚未确认。
            expected["knowledge", "L1"] -= 1
            expected["knowledge", "L2"] += 1
        if counts != expected:
            raise ValueError("三维五级的锚题数量与标尺版本不符")
        if len({a.question_id for a in self.root}) != len(self.root):
            raise ValueError("锚题 ID 不得重复")
        return self


def load_anchors(*, confirmed: bool = False) -> list[DifficultyAnchor]:
    path = CONFIRMED_PATH if confirmed else ANCHOR_PATH
    return DifficultyAnchors.model_validate_json(
        path.read_bytes(), context={"confirmed": confirmed}
    ).root


def anchor_guidance(rubric: dict, *, thinking_only: bool = False) -> str:
    if rubric != matrix_snapshot():
        raise ValueError("锚题 v1 仅适用于现行高中数学三维量规")
    rows = load_anchors(confirmed=True)
    lines = [
        "锚题比照（人工确认 v1.1）。定级前，先按合理高效解法逐维与以下例子及相邻等级比较，再独立确定每维等级。"
        "只比较该维必要的知识、运算或思维要求，不能按题型、专题相似度套级。"
        "各维 note 简述本题与相邻级的区别。锚题不是本题证据，不得写入 evidence_refs。"
    ]
    if thinking_only:
        lines = [
            "锚题比照（人工确认 v1.1，仅数学思维）。按合理高效的高中解法，只在评定数学思维时与以下例子及相邻等级比较。"
            "思维维度的 note 简述本题与相邻级的区别，不能按题型、专题相似度套级。"
            "知识广度和运算复杂度各自沿用上方量规，不参照以下锚题。"
            "锚题不是本题证据，不得写入 evidence_refs。"
        ]
    for key in ("thinking",) if thinking_only else MATRIX_KEYS:
        lines.append(rubric[key]["name"])
        for level in LEVEL_ORDER:
            examples = [
                a.reason for a in rows if a.dimension == key and a.level == level
            ]
            lines.append(f"{level} " + " ".join(examples))
    return "\n".join(lines) + "\n"
