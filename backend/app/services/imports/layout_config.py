"""冻结在任务中的布局与裁剪版本；历史清单的默认值在读取方显式处理。

定位执行只接受当前 MinerU v4 模板。旧 region-v1 / 逐块 v3 的冻结配置仍保存在历史任务里，
仅供读取、来源追溯和人工审核，不能再被当作可执行模板。
"""

from copy import deepcopy

from app.services.imports.limits import (
    CROP_DPI,
    MAX_ASSET_BYTES,
    MAX_LAYOUT_BLOCKS,
    MAX_LAYOUT_INPUT_CHARS,
    MAX_PDF_PAGES,
    MAX_QUESTIONS,
    MAX_RENDER_PIXELS,
)

# 旧 region-v1 冻结的布局版本；只用于识别和读取历史任务，不再新建或执行。
LAYOUT_VERSION = "block-labels-v2"
GEOMETRY_VERSION = "content-envelope-v2"
CROP_PROFILE = "crop-v3-exact"
LEGACY_CROP_PROFILE = "crop-v2"
LABEL_SCHEMA_VERSION_V4 = "question-block-labels-v4"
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
    """旧 region-v1 的历史布局默认值（深拷贝）；只供读取缺字段的历史快照，不得用于新执行。"""
    return deepcopy(_DEFAULTS)


def mineru_layout_config() -> dict:
    """新建任务冻结、且唯一可执行的定位配置：MinerU 块 + v4 分组标签协议。"""

    return {
        "crop_profile": CROP_PROFILE,
        "crop_dpi": CROP_DPI,
        "crop_padding": {"left": 8, "top": 8, "right": 20, "bottom": 24},
        "band_gap": 4,
        "region_schema_version": "question-regions-v2",
        "block_schema_version": "mineru-page-blocks-v1",
        "label_schema_version": LABEL_SCHEMA_VERSION_V4,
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
    """执行白名单：只接受与当前 v4 模板整份一致的冻结配置，旧协议或手改配置一律不可执行。"""

    return isinstance(config, dict) and config == mineru_layout_config()


def mineru_layout_config_recoverable(config: object) -> bool:
    """显式容量恢复只认当前 v4 模板；旧协议、旧字符或旧块上限都不能恢复执行。"""

    return supported_mineru_layout_config(config)
