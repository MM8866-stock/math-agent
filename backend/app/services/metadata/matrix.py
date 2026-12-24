"""高中数学三维难度。两次查表得到教学等级，不预测得分率。"""

from decimal import Decimal

from app.services.metadata.catalog import (
    LEVEL_ORDER,
    RubricDimension,
    RubricLevel,
    RubricSeed,
    _canonical_hash,
    catalog_error,
)

MATRIX_VERSION = "hs_math_matrix_v2"
MATRIX_VERSION_V2_1 = "hs_math_matrix_v2_1"
MATRIX_SCHEME = "matrix_v2"
MATRIX_KEYS = ("knowledge", "computation", "thinking")
_LABELS = ("简单", "中等", "较难", "极难")
# 行为思维等级，列为运算等级。单元格为基础难度在 _LABELS 的下标。
_BASE = ("00122", "00122", "11123", "22233", "33333")
# 行为基础难度，列为知识广度。单元格为最终难度在 _LABELS 的下标。
_ADJUST = ("00012", "11122", "22223", "33333")
_DIMENSIONS = (
    ("知识广度", "只计解题必需且独立的知识点，重复使用只计一次。", (
        "仅需基础数学常识", "运用单一知识点", "联合运用多个相关知识点",
        "必须跨章节综合运用知识", "多个知识领域深度融合，缺一不可",
    )),
    ("运算复杂度", "按合理高效的高中解法评价必要运算的长度、技巧与中间式控制。", (
        "无实质运算", "简单代入或一步化简", "多步常规运算，按已知流程可完成",
        "较长的含参运算、消元或复杂式子化简", "必须运用高难度运算技巧并持续控制式子结构",
    )),
    ("数学思维难度", "评价条件转化、抽象与提炼所需的关键突破。", (
        "条件直接可用", "识别常规题型即可入手", "需要整合条件并完成常规转化",
        "需要挖掘隐含条件或发现非显然关系", "必须高度抽象或自主构造关键对象、关系或模型",
    )),
)

# v2.1 仅供离线对照。保留 v2 原文及其内容摘要，两版共用查表逻辑。
_V2_1_LEVELS = {
    ("knowledge", "L2"): "联合运用多个相关知识点，常规代数整理、条件改写、逻辑问法不另计知识领域",
    ("knowledge", "L3"): "必须跨章节综合，其他章节须提供不可替代的独立结论，并与原有条件共同约束解答",
    ("computation", "L1"): "得出结论只需简单代入或一步化简，不计额外验算或其他解法的运算",
    ("computation", "L2"): "得出结论必须完成多步常规运算，只计所选解法中不可省略的运算",
    ("thinking", "L1"): "识别常规题型、套用熟悉判据、直接排除或举常规反例即可判断",
    ("thinking", "L2"): "需要整合多条条件并完成常规转化，已有明确的推理路径",
    ("thinking", "L3"): "需要自主发现隐含关系、构造非常规例子或建立递推关系才能推进",
}


def _dimensions(version: str) -> tuple:
    if version == MATRIX_VERSION:
        return _DIMENSIONS
    if version != MATRIX_VERSION_V2_1:
        raise catalog_error("未知的高中数学三维难度版本", version=version)
    return tuple(
        (name, focus, tuple(
            _V2_1_LEVELS.get((key, level), description)
            for level, description in zip(LEVEL_ORDER, levels, strict=True)
        ))
        for key, (name, focus, levels) in zip(MATRIX_KEYS, _DIMENSIONS, strict=True)
    )


def matrix_label(knowledge: str, computation: str, thinking: str) -> str:
    try:
        k, c, t = (LEVEL_ORDER.index(level) for level in (knowledge, computation, thinking))
    except ValueError as exc:
        raise catalog_error("三维难度等级必须为 L0 至 L4") from exc
    base = int(_BASE[t][c])
    return _LABELS[int(_ADJUST[base][k])]


def matrix_snapshot(*, version: str = MATRIX_VERSION) -> dict:
    return {
        key: {"name": name, "levels": dict(zip(LEVEL_ORDER, levels, strict=True))}
        for key, (name, _, levels) in zip(MATRIX_KEYS, _dimensions(version), strict=True)
    }


def load_matrix_seed(*, version: str = MATRIX_VERSION) -> RubricSeed:
    definitions = _dimensions(version)
    manifest = {
        "scheme": MATRIX_SCHEME, "labels": list(_LABELS), "keys": list(MATRIX_KEYS),
        "thinking_by_computation": list(_BASE), "base_by_knowledge": list(_ADJUST),
    }
    # 旧表的分值列非空，0 仅为占位。评估与接口中的所有分值均为 null。
    dimensions = tuple(
        RubricDimension(
            key=key, name=name, max_score=Decimal(0), sort_order=index, focus=focus,
            levels=tuple(
                RubricLevel(value, description, description, (), "", Decimal(0))
                for value, description in zip(LEVEL_ORDER, levels, strict=True)
            ),
        )
        for index, (key, (name, focus, levels)) in enumerate(zip(MATRIX_KEYS, definitions, strict=True))
    )
    return RubricSeed(
        version_key=version, subject="math", name="高中数学三维难度",
        description="先按数学思维和运算复杂度查表，再按知识广度调整等级。",
        total_score=0, calibration_status="uncalibrated", grade_mapping_status="uncalibrated",
        level_ratio={}, level_order=LEVEL_ORDER, source_manifest=manifest, dimensions=dimensions,
        content_hash=_canonical_hash([version, manifest, LEVEL_ORDER, definitions]),
    )
