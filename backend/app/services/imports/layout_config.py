"""冻结在任务中的布局与裁剪版本；历史清单的默认值在读取方显式处理。

定位执行只接受 current MinerU v6 来源完整契约或完整冻结 v4/v5/v6 模板。旧 region-v1 / 逐块 v3 的冻结配置仍保存在历史任务里，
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


def mineru_layout_config_v4() -> dict:
    """冻结 v4 整模板；历史任务继续按原值执行，不随 current 升级。"""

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


def mineru_layout_config_v5() -> dict:
    """历史 v5 冻结模板，不随新协议升级。"""
    from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5
    return {**mineru_layout_config_v4(), "label_schema_version": LABEL_SCHEMA_VERSION_V5}


def mineru_layout_config_v6() -> dict:
    """历史 v6 冻结模板；null 保留原来的显式未知语义。"""
    from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6
    return {**mineru_layout_config_v4(), "label_schema_version": LABEL_SCHEMA_VERSION_V6}


def mineru_layout_config() -> dict:
    """新任务显式冻结来源完整契约；不改变模型、容量、审核或重试参数。"""
    from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE
    return {**mineru_layout_config_v6(), "label_contract_version": LABEL_CONTRACT_SOURCE_COMPLETE}


def supported_mineru_layout_config(config: object) -> bool:
    """执行白名单：接受新契约与完整历史模板。"""
    from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE_V1, LABEL_CONTRACT_SOURCE_COMPLETE_V2

    return isinstance(config, dict) and config in (
        mineru_layout_config(),
        {**mineru_layout_config_v6(), "label_contract_version": LABEL_CONTRACT_SOURCE_COMPLETE_V2},
        {**mineru_layout_config_v6(), "label_contract_version": LABEL_CONTRACT_SOURCE_COMPLETE_V1},
        mineru_layout_config_v6(), mineru_layout_config_v5(), mineru_layout_config_v4(),
    )


def mineru_layout_config_recoverable(config: object) -> bool:
    """显式容量恢复只认受支持的完整冻结模板；退休协议或手改上限不能恢复。"""

    return supported_mineru_layout_config(config)
