"""Versioned Shanghai high-school mathematics table of contents."""

from collections import Counter, defaultdict
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

CATALOG_KEY = "sh-hs-math"
CATALOG_VERSION = "sh-hs-math-v1"
DATA = Path(__file__).resolve().parents[2] / "data" / "textbooks" / "sh_hs_math_v1.json"
NodeType = Literal["volume", "chapter", "section", "modeling_group", "activity"]
LEAF_TYPES = {"section", "activity"}
PARENT_TYPE = {"chapter": "volume", "section": "chapter", "modeling_group": "volume", "activity": "modeling_group"}


class Volume(BaseModel):
    id: str
    title: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(ge=1)
    contents_pdf_pages: list[int] = Field(min_length=1)


class Node(BaseModel):
    id: str = Field(max_length=80)
    parent_id: str | None
    type: NodeType
    title: str = Field(min_length=1)
    sort_order: int = Field(ge=1)
    printed_page: int | None = Field(ge=1)
    pdf_page: int | None = Field(ge=1)


class TextbookCatalog(BaseModel):
    catalog_version: Literal["sh-hs-math-v1"]
    volumes: list[Volume]
    nodes: list[Node]

    @cached_property
    def by_id(self) -> dict[str, Node]:
        return {node.id: node for node in self.nodes}

    @cached_property
    def descendants(self) -> dict[str, set[str]]:
        result = defaultdict(set)
        for node in self.nodes:
            if node.type in LEAF_TYPES:
                for ancestor in self.path(node.id):
                    result[ancestor.id].add(node.id)
        return dict(result)

    def path(self, node_id: str) -> list[Node]:
        node = self.by_id[node_id]
        result = [node]
        while node.parent_id is not None:
            node = self.by_id[node.parent_id]
            result.append(node)
        return result[::-1]

    @model_validator(mode="after")
    def check_tree(self):
        volumes = {volume.id: volume for volume in self.volumes}
        expected_volumes = {f"{kind}-{i}" for kind, size in (("required", 4), ("selective", 3))
                            for i in range(1, size + 1)}
        if set(volumes) != expected_volumes or len(volumes) != len(self.volumes):
            raise ValueError("教材必须正好包括指定七册")
        for volume in volumes.values():
            if len(set(volume.contents_pdf_pages)) != len(volume.contents_pdf_pages) or not all(
                1 <= page <= volume.page_count for page in volume.contents_pdf_pages
            ):
                raise ValueError("目录 PDF 页号无效")
        if len(self.by_id) != len(self.nodes) or len({n.sort_order for n in self.nodes}) != len(self.nodes):
            raise ValueError("教材节点 ID 或顺序重复")
        if Counter(n.type for n in self.nodes) != {
            "volume": 7, "chapter": 21, "section": 80, "modeling_group": 6, "activity": 20,
        }:
            raise ValueError("教材目录数量不符")
        for node in self.nodes:
            volume_id, _, _ = node.id.partition(":")
            if volume_id not in volumes or (node.pdf_page and node.pdf_page > volumes[volume_id].page_count):
                raise ValueError(f"节点不在册内：{node.id}")
            if node.type == "volume":
                if node.parent_id is not None or node.id != volume_id:
                    raise ValueError(f"册级目录无效：{node.id}")
            else:
                parent = self.by_id.get(node.parent_id or "")
                if (not parent or parent.type != PARENT_TYPE[node.type]
                        or parent.id.partition(":")[0] != volume_id or parent.sort_order >= node.sort_order):
                    raise ValueError(f"目录父子关系无效：{node.id}")
        if set(self.descendants) != set(self.by_id):
            raise ValueError("教材目录存在无末级节点的父项")
        return self


@lru_cache(maxsize=1)
def load_catalog() -> TextbookCatalog:
    return TextbookCatalog.model_validate_json(DATA.read_bytes())


def expand_nodes(ids: list[str]) -> set[str]:
    catalog = load_catalog()
    return set().union(*(catalog.descendants[node_id] for node_id in ids))
