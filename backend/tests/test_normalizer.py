"""Unit tests for MinerU content_list_v2 normalization."""

import uuid

from app.models.ocr_block import BlockType
from app.pipeline.normalizer import normalize_content_list


def test_normalize_real_mineru_nested_content_shape():
    file_id = uuid.uuid4()
    content_list = [
        [
            {
                "type": "title",
                "content": {
                    "title_content": [{"type": "text", "content": "空间向量运算"}],
                    "level": 1,
                },
                "bbox": [390, 66, 609, 98],
            },
            {
                "type": "paragraph",
                "content": {
                    "paragraph_content": [
                        {"type": "text", "content": "字母表示法："},
                        {"type": "equation_inline", "content": "\\overrightarrow{a}"},
                    ]
                },
                "bbox": [94, 475, 323, 492],
            },
            {
                "type": "list",
                "content": {
                    "list_items": [
                        {
                            "item_type": "text",
                            "item_content": [
                                {"type": "text", "content": "1. 理解空间向量概念。"}
                            ],
                        }
                    ]
                },
                "bbox": [95, 166, 489, 235],
            },
            {
                "type": "image",
                "content": {
                    "image_source": {"path": "images/example.jpg"},
                    "content": "",
                    "image_caption": [],
                    "image_footnote": [],
                },
                "bbox": [97, 130, 127, 151],
            },
            {
                "type": "page_number",
                "content": {
                    "page_number_content": [{"type": "text", "content": "1 "}]
                },
                "bbox": [489, 968, 508, 980],
            },
        ]
    ]

    blocks = normalize_content_list(content_list, file_id)

    assert len(blocks) == 5
    assert blocks[0].text == "空间向量运算"
    assert blocks[0].markdown_text == "# 空间向量运算"
    assert blocks[1].text == "字母表示法：$\\overrightarrow{a}$"
    assert blocks[2].text == "1. 理解空间向量概念。"
    assert blocks[3].block_type == BlockType.image
    assert blocks[3].asset_path == "images/example.jpg"
    assert blocks[4].text == "1 "
