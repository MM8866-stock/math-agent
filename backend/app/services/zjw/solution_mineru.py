"""组卷网解析 PNG 与 MinerU 扁平内容块之间的逐题映射。"""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
import pymupdf

from app.pipeline.mineru_client import MinerUResult
from app.services.imports.limits import (
    MAX_ASSET_BYTES,
    MAX_PDF_BYTES,
    MAX_PDF_PAGES,
    MAX_QUESTIONS,
    MAX_ZJW_IMAGE_PIXELS,
)
from app.services.imports.mineru_block_types import mineru_block_type
from app.services.zjw.solution_figure_detection import (
    MAX_SOLUTION_FIGURES,
    validate_solution_figure_detection,
)

_ANSWER_BUNDLE = {"parts": [{"part_id": "answer", "role": "answer_solution"}]}


@dataclass(frozen=True)
class SolutionPage:
    question_key: str
    source_order: int
    bundle_hash: str
    image_sha256: str


class SolutionRegion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_part_id: Literal["answer"]
    rect: list[float] = Field(min_length=4, max_length=4)


class SolutionDetection(BaseModel):
    """缓存重放也必须满足原图裁剪合同。无异常时省略 reason。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["found", "none", "uncertain"]
    regions: list[SolutionRegion] = Field(max_length=MAX_SOLUTION_FIGURES)
    reason: str | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_declaration(self) -> Self:
        if self.status == "uncertain":
            if self.regions or not self.reason:
                raise ValueError("待核实的解析配图须说明原因且不得含图框")
        elif self.reason is not None or validate_solution_figure_detection(
            _ANSWER_BUNDLE, self.model_dump()
        )["status"] != self.status:
            raise ValueError("解析配图声明无效")
        return self


def _ordered_pages(pages: Sequence[SolutionPage], limit: int) -> tuple[SolutionPage, ...]:
    if not 1 <= len(pages) <= limit:
        raise ValueError("解析图片页数超出范围")
    if any(not page.question_key or type(page.source_order) is not int or page.source_order < 1 for page in pages):
        raise ValueError("解析图片题键或题序无效")
    if len({page.question_key for page in pages}) != len(pages) or len({page.source_order for page in pages}) != len(pages):
        raise ValueError("解析图片题键或题序重复")
    return tuple(sorted(pages, key=lambda page: page.source_order))


class _BatchTooLarge(ValueError):
    """已写出的 PDF 超限，允许按原顺序拆分。"""


def write_batch(pages: Sequence[SolutionPage], read_png: Callable[[SolutionPage], bytes], path: Path) -> None:
    """只嵌入原图像素，PDF 不带题键、来源和原文件元数据。"""
    with pymupdf.open() as pdf:
        for page in _ordered_pages(pages, MAX_PDF_PAGES):
            png = read_png(page)
            if (
                not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > MAX_ASSET_BYTES
                or hashlib.sha256(png).hexdigest() != page.image_sha256
            ):
                raise ValueError("解析 PNG 无效或摘要不一致")
            width = int.from_bytes(png[16:20])
            height = int.from_bytes(png[20:24])
            if not 0 < width * height <= MAX_ZJW_IMAGE_PIXELS:
                raise ValueError("解析 PNG 像素尺寸无效")
            target = pdf.new_page(width=width / 2, height=height / 2)
            target.insert_image(target.rect, stream=png, keep_proportion=False)
        pdf.save(path, deflate=True, no_new_id=True)
    if path.stat().st_size > MAX_PDF_BYTES:
        path.unlink()
        raise _BatchTooLarge("解析 PDF 字节数超限")


def iter_batches(
    pages: Sequence[SolutionPage], read_png: Callable[[SolutionPage], bytes],
) -> Generator[tuple[tuple[SolutionPage, ...], Path]]:
    """按卷分批。每个文件仅在当前迭代内有效，提前退出可用 closing 关闭生成器。"""
    if not pages:
        return
    ordered = _ordered_pages(pages, MAX_QUESTIONS)
    with TemporaryDirectory(prefix="zjw-solutions-") as directory:
        path = Path(directory) / "solutions.pdf"
        start = 0
        while start < len(ordered):
            size = min(MAX_PDF_PAGES, len(ordered) - start)
            while True:
                batch = ordered[start:start + size]
                try:
                    write_batch(batch, read_png, path)
                    break
                except _BatchTooLarge:
                    if size == 1:
                        raise
                    size //= 2
            yield batch, path
            path.unlink(missing_ok=True)
            start += size


def _flat_blocks(result: MinerUResult) -> list:
    # 客户端可能先读到按页嵌套的 v2；只用携带明确 page_idx 的扁平列表。
    selected = result.content_list_path
    root = result.asset_dir or (selected.parent if selected else None)
    if root is not None:
        candidates = list(root.rglob("*content_list.json"))
        if len(candidates) > 1:
            raise ValueError("MinerU 扁平内容列表不唯一")
        if candidates:
            selected = candidates[0]
    if selected is None:
        blocks = result.content_list_v2
    else:
        if selected.is_symlink() or not selected.is_file():
            raise ValueError("MinerU 内容列表不可读")
        blocks = json.loads(selected.read_text(encoding="utf-8"))
    if not isinstance(blocks, list):
        raise ValueError("MinerU 内容列表格式错误")
    return blocks


def _detect_page(model_page: object, blocks: list[dict]) -> SolutionDetection:
    if not blocks or not isinstance(model_page, list) or not model_page or not all(
        isinstance(item, dict) and item for item in model_page
    ):
        return SolutionDetection(status="uncertain", regions=[], reason="missing_page_evidence")

    regions = []
    content = []
    for block in blocks:
        kind = mineru_block_type(block.get("type"))
        if kind is None or kind.flat is None:
            return SolutionDetection(status="uncertain", regions=[], reason="invalid_block_type")
        if kind.flat == "figure":
            regions.append({"source_part_id": "answer", "rect": block.get("bbox")})
        elif kind.flat == "content":
            content.append(block)
    if not regions:
        # model 只用于否决冲突和佐证正文，不能拿其坐标补框。页眉等装饰不能证明无图。
        model_types = [(item, mineru_block_type(item.get("type"))) for item in model_page]
        if any(kind and (kind.flat == "figure" or kind.layout == "figure") for _, kind in model_types):
            return SolutionDetection(status="uncertain", regions=[], reason="missing_figure_regions")
        if not content:
            return SolutionDetection(status="uncertain", regions=[], reason="missing_page_evidence")
        # 正文框只用于无图判定，缺失或畸形的正文框不能覆盖独立有效的图框。
        for block in content:
            region = {"source_part_id": "answer", "rect": block.get("bbox")}
            evidence = validate_solution_figure_detection(_ANSWER_BUNDLE, {"status": "found", "regions": [region]})
            if evidence["status"] != "found":
                return SolutionDetection.model_validate(evidence)
        content.extend(item for item, kind in model_types if kind and kind.flat == "content")
        if not any(
            isinstance(value, str) and value.strip()
            for item in content
            for value in (item.get("text"), item.get("content"))
        ):
            return SolutionDetection(status="uncertain", regions=[], reason="missing_page_evidence")
    try:
        return SolutionDetection.model_validate({"status": "found" if regions else "none", "regions": regions})
    except ValidationError:
        return SolutionDetection(status="uncertain", regions=[], reason="invalid_regions")


def parse_batch(pages: Sequence[SolutionPage], result: MinerUResult) -> dict[str, SolutionDetection]:
    """页数只由页表和逐页 model.json 确认。块的先后顺序只影响同题的配图顺序。"""
    ordered = _ordered_pages(pages, MAX_PDF_PAGES)
    if not isinstance(result.model_json, list) or len(result.model_json) != len(ordered):
        raise ValueError("MinerU model.json 页数与解析 PDF 不一致")
    grouped: list[list[dict]] = [[] for _ in ordered]
    for block in _flat_blocks(result):
        index = block.get("page_idx") if isinstance(block, dict) else None
        if type(index) is not int or not 0 <= index < len(ordered):
            raise ValueError("MinerU 解析块 page_idx 无效")
        grouped[index].append(block)
    return {
        page.question_key: _detect_page(result.model_json[index], grouped[index])
        for index, page in enumerate(ordered)
    }
