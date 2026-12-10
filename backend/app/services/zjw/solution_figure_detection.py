"""组卷网解析原图中独立配图的视觉声明与确定性坐标校验。"""

from __future__ import annotations


SOLUTION_PART_ROLES = frozenset({"solution", "answer_solution"})
ZJW_SOLUTION_CROP = "zjw_solution_crop"
MAX_SOLUTION_FIGURES = 32
SOLUTION_IMAGE_RECT = [0, 0, 1000, 1000]
SOLUTION_FIGURE_FIELD = "solution_figure_detection"
SOLUTION_FIGURE_REVIEW_REASON = "solution_figure_detection_uncertain"

SOLUTION_FIGURE_PROMPT = (
    "另核对每张 role 为 solution 或 answer_solution 的原图，仅框选其中属于解析步骤的真实图形或示意图。"
    "普通文字、行内或独立公式、纯表格和题干配图不属于此字段。图内的线条、坐标轴、标签等标注须一起框住，"
    "不要框进上下的解析段落。按原卷解析中的出现顺序列出 regions，勿合并原文中独立的不同配图。"
    "每个图框用 source_part_id 引用所属原图，用 rect=[左,上,右,下] 给出该张完整原图的千分比坐标，"
    "左上角是 (0,0)，右下角是 (1000,1000)，横纵分别按整张原图宽高换算。"
    "找到且能框全时 status=found，例如 regions=[{\"source_part_id\":\"answer\",\"rect\":[50,200,300,350]}]，示例坐标不得照抄。"
    "确认没有解析配图才返回 status=none，regions=[]。有图而无法完整定位、分组或归属不确定时返回 status=uncertain，regions=[]。"
    "这是独立的 solution_figure_detection 字段，不得把这些图框或自行生成的 ID 放进 figure_refs 或 asset_decisions。"
)


def uncertain_solution_figures(reason: str) -> dict:
    return {"status": "uncertain", "regions": [], "reason": reason}


def validate_solution_figure_detection(bundle: dict, raw: object) -> dict:
    """以当前解析原图为坐标空间。任何不全或不合法的声明交由人工处理。"""
    if raw is None:
        return uncertain_solution_figures("missing_declaration")
    if not isinstance(raw, dict) or set(raw) != {"status", "regions"}:
        return uncertain_solution_figures("invalid_declaration")
    status, regions = raw["status"], raw["regions"]
    if not isinstance(regions, list):
        return uncertain_solution_figures("invalid_regions")
    if status == "none" and not regions:
        return {"status": "none", "regions": []}
    if status == "uncertain" and not regions:
        return uncertain_solution_figures("model_uncertain")
    if status != "found" or not 1 <= len(regions) <= MAX_SOLUTION_FIGURES:
        return uncertain_solution_figures("invalid_regions")

    source_ids = {part["part_id"] for part in bundle["parts"] if part.get("role") in SOLUTION_PART_ROLES}
    checked: list[dict] = []
    for region in regions:
        if not isinstance(region, dict) or set(region) != {"source_part_id", "rect"}:
            return uncertain_solution_figures("invalid_region")
        part_id, rect = region["source_part_id"], region["rect"]
        if not isinstance(part_id, str) or part_id not in source_ids:
            return uncertain_solution_figures("invalid_source_part")
        if (
            not isinstance(rect, list) or len(rect) != 4
            or any(type(n) not in {int, float} or not 0 <= n <= 1000 for n in rect)
            or rect[0] >= rect[2] or rect[1] >= rect[3]
        ):
            return uncertain_solution_figures("invalid_rect")
        if any(prior["source_part_id"] == part_id and _intersects(prior["rect"], rect) for prior in checked):
            return uncertain_solution_figures("overlapping_regions")
        checked.append({"source_part_id": part_id, "rect": [float(coordinate) for coordinate in rect]})
    return {"status": "found", "regions": checked}


def _intersects(a: list[float], b: list[float]) -> bool:
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])
