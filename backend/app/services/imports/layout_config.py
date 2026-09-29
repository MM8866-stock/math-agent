"""冻结在任务中的布局与裁剪版本；历史清单的默认值在读取方显式处理。"""

from copy import deepcopy

LAYOUT_VERSION = "block-labels-v2"
GEOMETRY_VERSION = "content-envelope-v2"
CROP_PROFILE = "crop-v3-exact"
LEGACY_CROP_PROFILE = "crop-v2"
_DEFAULTS = {
    "layout_version": LAYOUT_VERSION,
    "geometry_version": GEOMETRY_VERSION,
    "coordinate_transform_version": "display-space-v1",
    "crop_profile": CROP_PROFILE,
    "crop_dpi": 170,
    "crop_padding": {"left": 8, "top": 8, "right": 20, "bottom": 24},
    "band_gap": 4,
}


def new_layout_config() -> dict:
    return deepcopy(_DEFAULTS)


def mineru_layout_config() -> dict:
    """新版独立冻结；不得用这些标识重解释历史区域任务。"""
    return {
        **new_layout_config(),
        "region_schema_version": "question-regions-v2",
        "block_schema_version": "mineru-page-blocks-v1",
        "label_schema_version": "question-block-labels-v3",
        "layout_version": "mineru-block-labels-v2",
        "geometry_version": "content-envelope-v3",
        "coordinate_transform_version": "mineru-display-space-v1",
        "review_policy": "two-human-gates-v1",
        "extract_schema_version": "question-visual-source-v1",
        "extract_prompt_version": "faithful-visual-v1",
        "budgets": {
            "max_pages": 40, "max_questions": 80, "max_parts": 6,
            "max_blocks": 400, "max_input_chars": 200000,
            "max_pixels": 9000000, "max_asset_bytes": 8 * 1024 * 1024,
            "max_reference_bytes": 8 * 1024 * 1024,
            "label_attempts": 3, "extract_attempts": 3,
        },
    }


def supported_mineru_layout_config(config: object) -> bool:
    """兼容旧任务的 24k 冻结预算；不改写其参数或已发布区域。"""
    current = mineru_layout_config()
    legacy = deepcopy(current)
    legacy["layout_version"] = "mineru-block-labels-v1"
    legacy["budgets"]["max_input_chars"] = 24000
    return config == current or config == legacy
