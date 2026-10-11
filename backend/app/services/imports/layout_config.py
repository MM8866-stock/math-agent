"""冻结在任务中的布局与裁剪版本；历史清单的默认值在读取方显式处理。"""

from copy import deepcopy

from app.services.imports.limits import (
    CROP_DPI,
    MAX_ASSET_BYTES,
    MAX_LAYOUT_BLOCKS,
    MAX_LAYOUT_INPUT_CHARS,
    MAX_PDF_PAGES,
    MAX_QUESTIONS,
    MAX_RENDER_PIXELS,
    PREVIOUS_MAX_LAYOUT_BLOCKS,
)

LAYOUT_VERSION = "block-labels-v2"
GEOMETRY_VERSION = "content-envelope-v2"
CROP_PROFILE = "crop-v3-exact"
LEGACY_CROP_PROFILE = "crop-v2"
_DEFAULTS = {
    "layout_version": LAYOUT_VERSION,
    "geometry_version": GEOMETRY_VERSION,
    "coordinate_transform_version": "display-space-v1",
    "crop_profile": CROP_PROFILE,
    "crop_dpi": CROP_DPI,
    "crop_padding": {"left": 8, "top": 8, "right": 20, "bottom": 24},
    "band_gap": 4,
}


def new_layout_config() -> dict:
    """返回默认版面配置的深拷贝，避免调用方改到共享默认值。"""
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
            "max_pages": MAX_PDF_PAGES, "max_questions": MAX_QUESTIONS,
            "max_blocks": MAX_LAYOUT_BLOCKS, "max_input_chars": MAX_LAYOUT_INPUT_CHARS,
            "max_pixels": MAX_RENDER_PIXELS, "max_asset_bytes": MAX_ASSET_BYTES,
            "max_reference_bytes": MAX_ASSET_BYTES,
            "label_attempts": 3, "extract_attempts": 3,
        },
    }


def supported_mineru_layout_config(config: object) -> bool:
    """仅忽略废弃片段预算；历史布局版本、24k 定位预算与旧内容块上限仍按原值受支持。"""
    if not isinstance(config, dict) or not isinstance(config.get("budgets"), dict):
        return False
    config = deepcopy(config)
    config["budgets"].pop("max_parts", None)
    current = mineru_layout_config()
    legacy = deepcopy(current)
    legacy["layout_version"] = "mineru-block-labels-v1"
    legacy["budgets"]["max_input_chars"] = 24000
    for template in (current, legacy):
        if config == template:
            return True
        # 提高内容块上限前冻结的任务仍须可重处理，不能因新预算把它们判为不支持。
        previous = deepcopy(template)
        previous["budgets"]["max_blocks"] = PREVIOUS_MAX_LAYOUT_BLOCKS
        if config == previous:
            return True
    return False
