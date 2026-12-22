"""仅使用合成 PDF，不依赖教材原件、模型、数据库或网络。"""

import json
from hashlib import sha256

import pymupdf
import pytest

from scripts import render_textbook_contents as renderer


def test_only_twelve_authorized_contents_pages():
    assert {key: pages for key, (_, _, pages) in renderer._sources().items()} == {
        "required-1": [6, 7],
        "required-2": [6, 7],
        "required-3": [6, 7],
        "required-4": [6],
        "selective-1": [6, 7],
        "selective-2": [6, 7],
        "selective-3": [6],
    }


@pytest.mark.parametrize("change", ["page", "hash", "duplicate", "version"])
def test_reject_unverified_catalog_source_mapping(change, tmp_path, monkeypatch):
    data = json.loads(renderer._CATALOG.read_text(encoding="utf-8"))
    first = data["volumes"][0]
    if change == "page":
        first["contents_pdf_pages"] = [6, 7, 8]
    elif change == "hash":
        first["source_sha256"] = "b" * 64
    elif change == "duplicate":
        data["volumes"].append(first)
    else:
        data["catalog_version"] = "sh-hs-math-v2"
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(renderer, "_CATALOG", path)
    with pytest.raises(ValueError, match="授权清单"):
        renderer._sources()


def test_does_not_render_unverified_files(tmp_path):
    (tmp_path / "必修 第一册.pdf").write_bytes(b"not the approved source")
    with pytest.raises(ValueError, match="摘要"):
        renderer.prepare(tmp_path, tmp_path / "images")
    assert not (tmp_path / "images").exists()


def test_render_png_only_for_selected_pages(monkeypatch):
    with pymupdf.open() as pdf:
        for i in range(1, 9):
            page = pdf.new_page(width=120, height=120)
            page.insert_text((10, 30), f"page {i}")
        pdf.set_metadata({"title": "PRIVATE_PDF_TITLE"})
        source = pdf.tobytes()
        expected = {
            n: pdf[n - 1].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5)).tobytes("png")
            for n in (6, 7)
        }
    monkeypatch.setattr(
        renderer, "_sources", lambda: {"required-1": (sha256(source).hexdigest(), 8, [6, 7])}
    )
    result = renderer.render_contents("required-1", source)
    assert result == expected
    assert all(image.startswith(b"\x89PNG") and b"PRIVATE_PDF_TITLE" not in image
               for image in result.values())
    with pytest.raises(ValueError, match="摘要"):
        renderer.render_contents("required-1", source + b"changed")
