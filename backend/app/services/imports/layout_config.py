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
LABEL_SCHEMA_VERSION_V3 = "question-block-labels-v3"
LABEL_SCHEMA_VERSION_V4 = "question-block-labels-v4"
LEGACY_LAYOUT_VERSION = "mineru-block-labels-v1"
LEGACY_MAX_INPUT_CHARS = 24000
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
    """新建任务冻结的定位配置：v4 分组协议，其余字段与 v3 模板完全一致。"""

    return _mineru_layout_config(LABEL_SCHEMA_VERSION_V4)


def mineru_layout_config_v3() -> dict:
    """逐块协议的历史冻结模板；只用于识别已有任务，不得用这些标识重解释历史区域任务。"""

    return _mineru_layout_config(LABEL_SCHEMA_VERSION_V3)


def _mineru_layout_config(label_schema_version: str) -> dict:
    return {
        **new_layout_config(),
        "region_schema_version": "question-regions-v2",
        "block_schema_version": "mineru-page-blocks-v1",
        "label_schema_version": label_schema_version,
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
    """仅忽略废弃片段预算；接受当前 v4 与实际存在的 v3 历史整份模板。"""

    if not isinstance(config, dict) or not isinstance(config.get("budgets"), dict):
        return False
    config = deepcopy(config)
    config["budgets"].pop("max_parts", None)
    return config in _supported_mineru_templates()


def _supported_mineru_templates() -> list[dict]:
    """新 v4 当前模板及 v3 的当前/旧字符容量、旧块上限模板。"""

    templates = [mineru_layout_config()]
    current_v3 = mineru_layout_config_v3()
    legacy_v3 = deepcopy(current_v3)
    legacy_v3["layout_version"] = LEGACY_LAYOUT_VERSION
    legacy_v3["budgets"]["max_input_chars"] = LEGACY_MAX_INPUT_CHARS
    for template in (current_v3, legacy_v3):
        previous = deepcopy(template)
        previous["budgets"]["max_blocks"] = PREVIOUS_MAX_LAYOUT_BLOCKS
        templates.extend((template, previous))
    return templates


def mineru_layout_config_recoverable(config: object) -> bool:
    """显式容量恢复只认当前字符容量下的两种协议模板，不认旧字符上限或旧块上限。"""

    return config in (_mineru_layout_config(LABEL_SCHEMA_VERSION_V4), _mineru_layout_config(LABEL_SCHEMA_VERSION_V3))
