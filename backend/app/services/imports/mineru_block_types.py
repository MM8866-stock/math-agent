"""MinerU 原始块类型在 layout.json 和扁平 content_list.json 中的用途。"""

from typing import Literal, NamedTuple


class MinerUBlockType(NamedTuple):
    layout: Literal["text", "formula", "figure", "table"] | None
    flat: Literal["content", "decoration", "figure"] | None


# None 表示该格式未声明此类块。PDF 保留原有的文本回退，解析配图不能据此判定无图。
_TYPES = {
    "text": MinerUBlockType("text", "content"),
    "title": MinerUBlockType("text", "content"),
    "paragraph": MinerUBlockType("text", "content"),
    "list": MinerUBlockType("text", "content"),
    "ref_text": MinerUBlockType("text", "content"),
    "header": MinerUBlockType("text", "decoration"),
    "footer": MinerUBlockType("text", "decoration"),
    "page_number": MinerUBlockType("text", "decoration"),
    "code": MinerUBlockType("text", "content"),
    "code_body": MinerUBlockType("text", None),
    "algorithm": MinerUBlockType("text", None),
    "interline_equation": MinerUBlockType("formula", "content"),
    "equation": MinerUBlockType("formula", "content"),
    "equation_interline": MinerUBlockType("formula", None),
    "formula": MinerUBlockType(None, "content"),
    "table": MinerUBlockType("table", "content"),
    "table_body": MinerUBlockType("table", None),
    "image": MinerUBlockType("figure", "figure"),
    "chart": MinerUBlockType("figure", "figure"),
    "chart_body": MinerUBlockType("figure", None),
    "image_body": MinerUBlockType("figure", None),
    "figure": MinerUBlockType("figure", None),
}


def mineru_block_type(value: object) -> MinerUBlockType | None:
    return _TYPES.get(value) if isinstance(value, str) else None
