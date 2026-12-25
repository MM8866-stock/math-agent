"""T2: 组卷网英语网页原文 HTML 切块与确定性转换测试。"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import re

from bs4 import BeautifulSoup
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw.english_html_blocks import Block, extract_blocks

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "zjw_english_html"
_TAG_STRIP_RE = re.compile(r"</?(?:u|i|sup|sub)>")
_BLANK_NUM_RE = re.compile(r"___(\d+)___")
_WS_RE = re.compile(r"\s+")


def _compact_dom_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    return _WS_RE.sub("", soup.get_text())


def _compact_blocks_text(blocks: list[Block]) -> str:
    parts = []
    for blk in blocks:
        if blk.kind == "img":
            continue
        plain = _TAG_STRIP_RE.sub("", blk.text)
        plain = _BLANK_NUM_RE.sub(r"\1", plain)
        parts.append(plain)
    return _WS_RE.sub("", "".join(parts))


def test_underline_blanks_and_inline_tags():
    html = (
        "<div class='exam-item__cnt'>"
        "<p>Fill <u>    21      </u> and <u>\n\xa0 22 \xa0\n</u> in the blank.</p>"
        "<p>The word <u>mint</u> in <i>The Fabelmans</i> uses H<sub>2</sub>O<sup>2</sup>.</p>"
        "</div>"
    )
    blocks = extract_blocks(html, [])
    assert [b.kind for b in blocks] == ["p", "p"]
    assert blocks[0].text == "Fill ___21___ and ___22___ in the blank."
    assert blocks[1].text == "The word <u>mint</u> in <i>The Fabelmans</i> uses H<sub>2</sub>O<sup>2</sup>."


def test_table_cells_keep_row_col_and_dom_order():
    html = (FIXTURE_DIR / "reading_comprehension.html").read_text(encoding="utf-8")
    blocks = extract_blocks(html, [])
    # 2 passage paragraphs, bare stem 56, 2x2 option table (4 cells), bare stem 57, 4x1 option table (4 cells)
    assert len(blocks) == 12
    assert blocks[0].kind == "p" and "<i>The Fabelmans</i>" in blocks[0].text and "<u>mint</u>" in blocks[0].text
    assert blocks[0].text.endswith("H<sub>2</sub>O<sup>2</sup> experiments.")
    assert blocks[2] == Block("b0003", "p", "56. How did Alex’s mom feel when she saw his behavior?")
    assert [(b.kind, b.row, b.col, b.text) for b in blocks[3:7]] == [
        ("cell", 0, 0, "A．Proud but upset."),
        ("cell", 0, 1, "B．Surprised but supportive."),
        ("cell", 1, 0, "C．Annoyed and desperate."),
        ("cell", 1, 1, "D．Worried and confused."),
    ]
    assert blocks[7].kind == "p" and blocks[7].text.startswith("57.")
    assert [(b.row, b.col) for b in blocks[8:12]] == [(0, 0), (1, 0), (2, 0), (3, 0)]


def test_cloze_span_item_numbers_captured_as_blocks():
    html = (FIXTURE_DIR / "cloze.html").read_text(encoding="utf-8")
    blocks = extract_blocks(html, [])
    # 3 passage paragraphs + 15 * (1 item number p block + 4 option cell blocks) = 78 blocks
    assert len(blocks) == 78
    assert "___41___" in blocks[0].text
    assert blocks[3] == Block("b0004", "p", "41.")
    assert blocks[4] == Block("b0005", "cell", "A．combination", row=0, col=0, table_id=1)
    assert blocks[7] == Block("b0008", "cell", "D．coincidence", row=0, col=3, table_id=1)
    assert blocks[8] == Block("b0009", "p", "42.")
    assert blocks[-5] == Block("b0074", "p", "55.")
    assert blocks[-1] == Block("b0078", "cell", "D．Instead", row=0, col=3, table_id=15)


def test_images_bind_to_assets_and_unregistered_raises():
    img1_bytes = b"\x89PNG\r\n\x1a\nimg1"
    img2_bytes = b"\x89PNG\r\n\x1a\nimg2"
    sha1 = hashlib.sha256(img1_bytes).hexdigest()
    sha2 = hashlib.sha256(img2_bytes).hexdigest()
    b64_1 = "data:image/png;base64," + base64.b64encode(img1_bytes).decode("ascii")
    b64_2 = "data:image/png;base64," + base64.b64encode(img2_bytes).decode("ascii")
    html = (
        f"<div><p>Look at the picture:</p><p><img src='{b64_1}'/></p>"
        f"<table><tbody><tr><td>A．<img src='{b64_2}'/></td></tr></tbody></table></div>"
    )
    assets = [
        {"figure_id": "q0018-f0001", "source_part_id": "stem", "sha256": sha1, "kind": "content_asset"},
        {"figure_id": "q0018-f0002", "source_part_id": "stem", "sha256": sha2, "kind": "content_asset"},
    ]
    blocks = extract_blocks(html, assets)
    assert blocks == [
        Block("b0001", "p", "Look at the picture:"),
        Block("b0002", "img", "", None, None, "q0018-f0001"),
        Block("b0003", "cell", "A．", 0, 0, None, table_id=1),
        Block("b0004", "img", "", 0, 0, "q0018-f0002", table_id=1),
    ]

    with pytest.raises(ImportStageError) as exc_info:
        extract_blocks(html, assets[:1])
    assert exc_info.value.code == "ZJW_HTML_BLOCKS_INVALID"
    assert exc_info.value.retryable is False

    # 不按出现顺序猜：即使传入了 asset，没有匹配的 URL 或 sha256 也必须报错。
    with pytest.raises(ImportStageError) as url_exc:
        extract_blocks(
            "<p><img src='https://staticzujuan.xkw.com/a.png'/></p>",
            [{"figure_id": "q0001-f0001", "source_part_id": "stem", "kind": "content_asset"}],
        )
    assert url_exc.value.code == "ZJW_HTML_BLOCKS_INVALID"


def test_table_blocks_preserve_table_id_spans_and_header():
    html = (
        "<table>"
        "<tr><th colspan='2'>Header</th></tr>"
        "<tr><td rowspan='2'>Left</td><td>Top</td></tr>"
        "<tr><td>Bottom</td></tr>"
        "</table>"
        "<table><tr><td>Second</td><td>Table</td></tr></table>"
    )
    blocks = extract_blocks(html, [])
    assert [(b.table_id, b.row, b.col, b.colspan, b.rowspan, b.header, b.text) for b in blocks] == [
        (1, 0, 0, 2, 1, True, "Header"),
        (1, 1, 0, 1, 2, False, "Left"),
        (1, 1, 1, 1, 1, False, "Top"),
        (1, 2, 0, 1, 1, False, "Bottom"),
        (2, 0, 0, 1, 1, False, "Second"),
        (2, 0, 1, 1, 1, False, "Table"),
    ]


def test_block_ids_are_deterministic():
    html = (FIXTURE_DIR / "vocabulary_bank.html").read_text(encoding="utf-8")
    first = extract_blocks(html, [])
    second = extract_blocks(html, [])
    assert first == second
    assert [b.block_id for b in first] == [f"b{i:04d}" for i in range(1, len(first) + 1)]
    assert "___31___" in first[-1].text and "___32___" in first[-1].text


@pytest.mark.parametrize(
    "fixture_name",
    ["cloze.html", "reading_comprehension.html", "vocabulary_bank.html", "single_choice.html"],
)
def test_every_visible_text_falls_into_exactly_one_block(fixture_name: str):
    html = (FIXTURE_DIR / fixture_name).read_text(encoding="utf-8")
    blocks = extract_blocks(html, [])
    assert _compact_blocks_text(blocks) == _compact_dom_text(html)


def test_real_samples_full_visible_text_coverage():
    sample_dir = Path("/Users/mac/Documents/project/MathAgent/.runtime/experiments/zjw_english_html/out")
    if not sample_dir.exists():
        pytest.skip("real sample dir not present")
    samples = sorted(sample_dir.glob("sample_*.html"))
    assert samples
    for path in samples:
        html = path.read_text(encoding="utf-8")
        soup = BeautifulSoup(html, "html.parser")
        assets = [
            {
                "figure_id": f"q0001-f{idx:04d}",
                "source_part_id": "stem",
                "kind": "content_asset",
                "url": img.get("src"),
            }
            for idx, img in enumerate(soup.select("img"), start=1)
        ]
        blocks = extract_blocks(html, assets)
        assert _compact_blocks_text(blocks) == _compact_dom_text(html), f"coverage mismatch on {path.name}"
