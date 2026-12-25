"""组卷网英语网页原文 HTML 确定性切块与行内标记转换。

不进行任何语义判断、关键词分类或坐标启发式；只按 DOM 出现顺序遍历，
确保题目 DOM 中每一段可见文字都落进且只落进一个块，每张已登记图片落进一个 img 块。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import re
from typing import Literal
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from app.services.imports.stages.prepare_pdf import ImportStageError

_DROP_TAGS = frozenset({"script", "style", "meta", "link", "noscript", "iframe", "object", "embed"})
_BLOCK_TAGS = frozenset({
    "article", "section", "div", "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "blockquote", "pre", "hr", "header", "footer", "main",
})
_PRESERVED_INLINE_TAGS = frozenset({"i", "sup", "sub"})
_NUMERIC_BLANK_RE = re.compile(r"^\s*([1-9][0-9]{0,2}|0)\s*$")
_SPACES_RE = re.compile(r"[ \t]+")
_BLANK_BEFORE_WORD_RE = re.compile(r"([A-Za-z0-9])(___\d+___)")
_BLANK_AFTER_WORD_RE = re.compile(r"(___\d+___)([A-Za-z0-9])")


@dataclass(frozen=True)
class Block:
    block_id: str
    kind: Literal["p", "cell", "img"]
    text: str
    row: int | None = None
    col: int | None = None
    figure_id: str | None = None
    table_id: int | None = None
    colspan: int = 1
    rowspan: int = 1
    header: bool = False


def _invalid_blocks(message: str) -> ImportStageError:
    return ImportStageError("ZJW_HTML_BLOCKS_INVALID", message, retryable=False)


def _normalize_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [_SPACES_RE.sub(" ", line).strip() for line in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        return ""
    joined = "\n".join(lines)
    joined = _BLANK_BEFORE_WORD_RE.sub(r"\1 \2", joined)
    joined = _BLANK_AFTER_WORD_RE.sub(r"\1 \2", joined)
    return joined


def _decode_data_uri_sha256(src: str) -> str | None:
    if not src.lower().startswith("data:") or ";base64," not in src:
        return None
    _, b64_payload = src.split(";base64,", 1)
    try:
        raw = base64.b64decode(b64_payload, validate=False)
    except (ValueError, TypeError):
        return None
    return hashlib.sha256(raw).hexdigest()


def _parse_span(value: object) -> int:
    if isinstance(value, str) and value.strip().isdigit():
        num = int(value.strip())
        if 1 <= num <= 100:
            return num
    return 1


class _AssetResolver:
    """确定性匹配 HTML 中的 <img> 到已登记 assets 项；仅按显式 ID、data URI 摘要或 URL 匹配，不按顺序猜。"""

    def __init__(self, assets: list[dict]) -> None:
        self._by_id: dict[str, dict] = {}
        self._by_sha256: dict[str, dict] = {}
        self._by_url: dict[str, dict] = {}
        for item in assets or []:
            if not isinstance(item, dict):
                continue
            fid = item.get("figure_id")
            if not isinstance(fid, str) or not fid.strip():
                continue
            self._by_id[fid] = item
            sha = item.get("sha256")
            if isinstance(sha, str) and sha.strip():
                self._by_sha256.setdefault(sha.strip(), item)
            for key in ("src", "url", "source_url"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    raw_url = val.strip()
                    self._by_url.setdefault(raw_url, item)
                    self._by_url.setdefault(urljoin("https://zujuan.xkw.com/", raw_url), item)

    def resolve(self, img: Tag) -> dict:
        if img.get("data-zjw-missing-asset"):
            raise _invalid_blocks("题目 HTML 包含缺失的图片资源")
        raw_fid = img.get("data-figure-id")
        if isinstance(raw_fid, str) and raw_fid.strip():
            matched = self._by_id.get(raw_fid.strip())
            if matched is None:
                raise _invalid_blocks(f"题目图片引用了未登记的 figure_id: {raw_fid.strip()}")
            return matched
        raw_src = img.get("src")
        if not isinstance(raw_src, str) or not raw_src.strip():
            raise _invalid_blocks("题目 HTML 中的图片缺少 src")
        src = raw_src.strip()
        if src.lower().startswith("data:"):
            digest = _decode_data_uri_sha256(src)
            if digest is None or digest not in self._by_sha256:
                raise _invalid_blocks("题目 HTML 中的内联图片未在 assets 中登记")
            return self._by_sha256[digest]
        abs_src = urljoin("https://zujuan.xkw.com/", src)
        matched = self._by_url.get(src) or self._by_url.get(abs_src)
        if matched is None:
            raise _invalid_blocks(f"题目 HTML 中的图片未在 assets 中登记: {src}")
        return matched


class _BlockBuilder:
    def __init__(self, assets: list[dict]) -> None:
        self._resolver = _AssetResolver(assets)
        self._table_seq = 0
        self._items: list[
            tuple[Literal["p", "cell", "img"], str, int | None, int | None, str | None, int | None, int, int, bool]
        ] = []

    def next_table_id(self) -> int:
        self._table_seq += 1
        return self._table_seq

    def emit_text(
        self,
        kind: Literal["p", "cell"],
        buf: list[str],
        *,
        row: int | None = None,
        col: int | None = None,
        table_id: int | None = None,
        colspan: int = 1,
        rowspan: int = 1,
        header: bool = False,
    ) -> None:
        if not buf:
            return
        text = _normalize_text("".join(buf))
        buf.clear()
        if text:
            self._items.append((kind, text, row, col, None, table_id, colspan, rowspan, header))

    def emit_img(
        self,
        img: Tag,
        *,
        row: int | None = None,
        col: int | None = None,
        table_id: int | None = None,
        colspan: int = 1,
        rowspan: int = 1,
        header: bool = False,
        buf: list[str] | None = None,
    ) -> None:
        asset = self._resolver.resolve(img)
        if asset.get("kind") == "formula_asset":
            latex = img.get("data-latex") or img.get("latex")
            if isinstance(latex, str) and latex.strip() and buf is not None:
                buf.append(latex.strip())
                return
            raise _invalid_blocks(f"题目 HTML 包含无法按文本表示的公式图片: {asset['figure_id']}")
        self._items.append(("img", "", row, col, asset["figure_id"], table_id, colspan, rowspan, header))

    def build(self) -> list[Block]:
        return [
            Block(
                block_id=f"b{idx:04d}",
                kind=kind,
                text=text,
                row=row,
                col=col,
                figure_id=figure_id,
                table_id=table_id,
                colspan=colspan,
                rowspan=rowspan,
                header=header,
            )
            for idx, (kind, text, row, col, figure_id, table_id, colspan, rowspan, header) in enumerate(
                self._items, start=1
            )
        ]


def _render_simple_inline(node: Tag | NavigableString) -> str:
    """渲染不含块级子元素或 <img> 的行内子树，保留 <u>/<i>/<sup>/<sub> 约定格式。"""
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        return str(node)
    name = (node.name or "").lower()
    if name in _DROP_TAGS:
        return ""
    if name == "br":
        return "\n"
    if name == "u":
        plain = node.get_text().replace("\xa0", " ")
        match = _NUMERIC_BLANK_RE.fullmatch(plain)
        if match:
            return f"___{match.group(1)}___"
        inner = "".join(_render_simple_inline(child) for child in node.children)
        normalized_inner = _SPACES_RE.sub(" ", inner.replace("\xa0", " ")).strip()
        if normalized_inner:
            return f"<u>{normalized_inner}</u>"
        if plain:
            return "______"
        return ""
    inner = "".join(_render_simple_inline(child) for child in node.children)
    if name in _PRESERVED_INLINE_TAGS:
        if inner.replace("\xa0", " ").strip():
            return f"<{name}>{inner}</{name}>"
        return inner
    return inner


def _has_structural_descendant(tag: Tag, *, inside_cell: bool) -> bool:
    for desc in tag.descendants:
        if not isinstance(desc, Tag):
            continue
        name = (desc.name or "").lower()
        if name in {"img", "table"}:
            return True
        if not inside_cell and (name in _BLOCK_TAGS or name == "br"):
            return True
    return False


def _walk_cell(
    cell: Tag,
    builder: _BlockBuilder,
    *,
    table_id: int,
    row: int,
    col: int,
) -> None:
    colspan = _parse_span(cell.get("colspan"))
    rowspan = _parse_span(cell.get("rowspan"))
    header = (cell.name or "").lower() == "th"
    buf: list[str] = []

    def _visit(node: Tag | NavigableString) -> None:
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            buf.append(str(node))
            return
        name = (node.name or "").lower()
        if name in _DROP_TAGS:
            return
        if name == "br":
            buf.append("\n")
            return
        if name == "img":
            builder.emit_text(
                "cell", buf, row=row, col=col, table_id=table_id,
                colspan=colspan, rowspan=rowspan, header=header,
            )
            builder.emit_img(
                node, row=row, col=col, table_id=table_id,
                colspan=colspan, rowspan=rowspan, header=header, buf=buf,
            )
            return
        if name == "table":
            builder.emit_text(
                "cell", buf, row=row, col=col, table_id=table_id,
                colspan=colspan, rowspan=rowspan, header=header,
            )
            _walk_table(node, builder)
            return
        if name in {"u", *_PRESERVED_INLINE_TAGS} and not _has_structural_descendant(node, inside_cell=True):
            buf.append(_render_simple_inline(node))
            return
        if name in _BLOCK_TAGS:
            if buf and not buf[-1].endswith("\n"):
                buf.append("\n")
            for child in node.children:
                _visit(child)
            if buf and not buf[-1].endswith("\n"):
                buf.append("\n")
            return
        for child in node.children:
            _visit(child)

    for child in cell.children:
        _visit(child)
    builder.emit_text(
        "cell", buf, row=row, col=col, table_id=table_id,
        colspan=colspan, rowspan=rowspan, header=header,
    )


def _walk_table(table: Tag, builder: _BlockBuilder) -> None:
    table_id = builder.next_table_id()
    rows: list[Tag] = []
    # 按 DOM 顺序收集直接行，并捕获 caption 或游离文本，避免静默丢字。
    for child in table.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            text = _normalize_text(str(child))
            if text:
                builder.emit_text("p", [text])
            continue
        name = (child.name or "").lower()
        if name == "tr":
            rows.append(child)
        elif name in {"thead", "tbody", "tfoot"}:
            for sub in child.children:
                if isinstance(sub, Comment):
                    continue
                if isinstance(sub, NavigableString):
                    text = _normalize_text(str(sub))
                    if text:
                        builder.emit_text("p", [text])
                elif isinstance(sub, Tag) and (sub.name or "").lower() == "tr":
                    rows.append(sub)
                else:
                    _walk_flow(sub, builder)
        elif name not in {"colgroup", "col"}:
            _walk_flow(child, builder)

    for row_idx, tr in enumerate(rows):
        col_idx = 0
        for child in tr.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                text = _normalize_text(str(child))
                if text:
                    builder.emit_text("p", [text])
                continue
            name = (child.name or "").lower()
            if name in {"td", "th"}:
                _walk_cell(child, builder, table_id=table_id, row=row_idx, col=col_idx)
                col_idx += 1
            else:
                _walk_flow(child, builder)


def _walk_flow(root: Tag | BeautifulSoup, builder: _BlockBuilder) -> None:
    buf: list[str] = []

    def _visit(node: Tag | NavigableString) -> None:
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            buf.append(str(node))
            return
        name = (node.name or "").lower()
        if name in _DROP_TAGS:
            return
        if name == "br":
            builder.emit_text("p", buf)
            return
        if name == "img":
            builder.emit_text("p", buf)
            builder.emit_img(node, buf=buf)
            return
        if name == "table":
            builder.emit_text("p", buf)
            _walk_table(node, builder)
            return
        if name in _BLOCK_TAGS:
            builder.emit_text("p", buf)
            for child in node.children:
                _visit(child)
            builder.emit_text("p", buf)
            return
        if name in {"u", *_PRESERVED_INLINE_TAGS} and not _has_structural_descendant(node, inside_cell=False):
            buf.append(_render_simple_inline(node))
            return
        for child in node.children:
            _visit(child)

    for child in root.children:
        _visit(child)
    builder.emit_text("p", buf)


def extract_blocks(content_html: str, assets: list[dict]) -> list[Block]:
    """将组卷网英语题目 HTML 确定性切分为有序块列表。"""
    soup = BeautifulSoup(content_html or "", "html.parser")
    builder = _BlockBuilder(assets)
    _walk_flow(soup, builder)
    return builder.build()
