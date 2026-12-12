"""组卷网解析原图批量 PDF 与 MinerU 定位协议的离线测试。"""

import hashlib
import json

import pymupdf
import pytest

from app.pipeline.mineru_client import MinerUResult


def _pages(count):
    from app.services.zjw.solution_mineru import SolutionPage

    return [SolutionPage(f"q{order:04d}", order, f"{order:064x}", "0" * 64) for order in range(1, count + 1)]


def _rgb_png(order):
    width, height = 17 + order, 37 - order
    pixels = bytes((x * 13 + y * 17 + order * 29 + channel * 73) % 256
                   for y in range(height) for x in range(width) for channel in range(3))
    return pymupdf.Pixmap(pymupdf.csRGB, width, height, pixels, False).tobytes("png")


def _block(kind, page, bbox=(10, 20, 70, 90)):
    return {"type": kind, "page_idx": page, "bbox": list(bbox)}


def _result(tmp_path, flat_blocks, page_count, *, model_pages=None):
    content_list = tmp_path / "fixture_content_list.json"
    content_list.write_text(json.dumps(flat_blocks), encoding="utf-8")
    return MinerUResult(
        batch_id="offline-mineru-fixture",
        content_list_path=content_list,
        content_list_v2=flat_blocks,
        total_pages=len(flat_blocks),
        model_json=model_pages if model_pages is not None else [
            [{"type": "text", "bbox": [0.01, 0.02, 0.07, 0.09], "angle": 0, "content": "synthetic", "merge_prev": False}]
            for _ in range(page_count)
        ],
    )


def test_round_trip_20_pages(tmp_path):
    from app.services.zjw.solution_mineru import SolutionPage, write_batch

    png_by_key = {f"q{order:04d}": _rgb_png(order) for order in range(1, 21)}
    pages = [
        SolutionPage(key, order, f"{order:064x}", hashlib.sha256(png).hexdigest())
        for order, (key, png) in enumerate(png_by_key.items(), start=1)
    ]
    pdf_path = tmp_path / "solution-batch.pdf"
    write_batch(pages, lambda page: png_by_key[page.question_key], pdf_path)

    with pymupdf.open(pdf_path) as document:
        assert document.page_count == 20
        for pdf_page, original in zip(document, png_by_key.values(), strict=True):
            png = pymupdf.Pixmap(original)
            assert tuple(pdf_page.rect) == (0, 0, png.width / 2, png.height / 2)
            rendered = pdf_page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csRGB, alpha=False)
            assert (rendered.width, rendered.height) == (png.width, png.height)
            assert rendered.samples == png.samples


def test_mixed_blocks(tmp_path):
    from app.services.zjw.solution_mineru import parse_batch

    pages = _pages(20)
    single_rect = [500, 100, 900, 200]
    second_rect = [100, 100, 300, 200]
    chart_rect = [400, 400, 600, 600]
    blocks = [_block("text", index % 20) for index in range(167)]
    blocks += [_block("equation", index) for index in range(19)]
    blocks += [_block("image", index, single_rect) for index in range(15)]
    blocks += [_block("image", index, second_rect) for index in range(9)]
    blocks += [_block("chart", 14, chart_rect)]
    assert len(blocks) == 211

    detections = parse_batch(pages, _result(tmp_path, blocks, len(pages)))

    assert detections.keys() == {page.question_key for page in pages}
    for page_index, page in enumerate(pages):
        detection = detections[page.question_key].model_dump(mode="json")
        rects = [single_rect] if page_index < 15 else []
        if page_index < 9:
            rects.append(second_rect)
        if page_index == 14:
            rects.append(chart_rect)
        assert detection["status"] == ("found" if rects else "none")
        assert detection["regions"] == [{"source_part_id": "answer", "rect": rect} for rect in rects]


def test_solution_text_and_page_header_do_not_drop_figures(tmp_path):
    """同一批回放单图、参考文本、两图和空页，图序只取扁平表。"""
    from app.services.zjw.solution_mineru import parse_batch

    first = [59, 310, 332, 571]
    pair = [[67, 414, 477, 526], [62, 788, 468, 944]]
    blocks = [
        _block("image", 10, first),
        {**_block("text", 26), "text": "答案"},
        *({**_block("ref_text", 26), "text": f"分析 {i}"} for i in range(7)),
        _block("image", 27, pair[0]),
        _block("equation", 27),
        _block("image", 27, pair[1]),
        {**_block("header", 27), "text": "答案详见解析"},
    ]
    result = parse_batch(_pages(28), _result(tmp_path, blocks, 28))
    assert result["q0011"].status == "found"
    assert [r.rect for r in result["q0011"].regions] == [first]
    assert result["q0027"].status == "none"
    assert result["q0028"].status == "found"
    assert [r.rect for r in result["q0028"].regions] == pair
    assert all(result[key].status == "uncertain" for key in ("q0001", "q0019", "q0020"))


@pytest.mark.parametrize("kind", ["text", "ref_text", "header", "footer", "page_number"])
def test_nonfigure_geometry_cannot_discard_a_valid_crop(tmp_path, kind):
    from app.services.zjw.solution_mineru import parse_batch

    blocks = [
        {"type": kind, "page_idx": 0},
        _block("chart", 0, [40, 50, 300, 400]),
        _block(kind, 0, [0, 0, 1, 1100]),
    ]
    detection = parse_batch(_pages(1), _result(tmp_path, blocks, 1))["q0001"]
    assert detection.status == "found"
    assert [r.rect for r in detection.regions] == [[40, 50, 300, 400]]


@pytest.mark.parametrize("kind", ["header", "footer", "page_number"])
def test_page_furniture_does_not_prove_a_page_is_figure_free(tmp_path, kind):
    from app.services.zjw.solution_mineru import parse_batch

    blocks = [{**_block(kind, 0), "text": "1"}]
    result = _result(tmp_path, blocks, 1, model_pages=[[{"type": kind, "content": "1"}]])
    detection = parse_batch(_pages(1), result)["q0001"]
    assert detection.status == "uncertain" and not detection.regions


@pytest.mark.parametrize("kind", ["unknown", "figure", "image_body", "equation_interline", ["text"]])
def test_unclassified_block_next_to_valid_image_still_requires_review(tmp_path, kind):
    from app.services.zjw.solution_mineru import parse_batch

    blocks = [_block("image", 0), {**_block(kind, 0, [200, 200, 300, 300]), "text": "说明"}]
    detection = parse_batch(_pages(1), _result(tmp_path, blocks, 1))["q0001"]
    assert detection.status == "uncertain" and not detection.regions


def test_ref_text_cannot_mask_missing_geometry_or_missing_figure(tmp_path):
    from app.services.zjw.solution_mineru import parse_batch

    text = {"type": "ref_text", "content": "分析"}
    blocks = [{**_block("ref_text", index), "text": "分析"} for index in range(3)]
    del blocks[1]["bbox"]
    result = _result(tmp_path, blocks, 3, model_pages=[[text], [text], [text, {"type": "image"}]])
    detections = parse_batch(_pages(3), result)
    assert [d.status for d in detections.values()] == ["none", "uncertain", "uncertain"]


def test_page_gap_does_not_shift(tmp_path):
    from app.services.zjw.solution_mineru import parse_batch

    pages = _pages(4)
    blocks = [_block("chart", 3), _block("text", 2), _block("image", 0)]
    detections = parse_batch(pages, _result(tmp_path, blocks, 4))
    assert [detections[p.question_key].status for p in pages] == ["found", "uncertain", "none", "found"]
    assert detections["q0002"].reason
    with pytest.raises(ValueError):
        parse_batch(pages, _result(tmp_path, blocks, 3))


@pytest.mark.parametrize("kind", ["image", "chart", "figure", "image_body"])
def test_flat_list_missing_model_figure_is_not_none(tmp_path, kind):
    from app.services.zjw.solution_mineru import parse_batch

    text = {"type": "text", "content": "说明"}
    result = _result(
        tmp_path, [{**_block("text", 0), "text": "说明"}, _block("text", 1)], 2,
        model_pages=[[text, {"type": kind, "bbox": [0.1, 0.2, 0.3, 0.4]}], [text]],
    )
    detections = parse_batch(_pages(2), result)
    assert detections["q0001"].status == "uncertain" and not detections["q0001"].regions
    # 归档中的有效无图页可能只有 model 保留了非空正文。
    assert detections["q0002"].status == "none"


@pytest.mark.parametrize("model_block", [
    {"bogus": 1}, {"type": ["text"]}, {"type": "text", "content": "   "},
])
def test_blank_text_with_no_model_evidence_is_not_none(tmp_path, model_block):
    from app.services.zjw.solution_mineru import parse_batch

    blocks = [{**_block("text", 0), "text": ""}]
    result = _result(tmp_path, blocks, 1, model_pages=[[model_block]])
    detection = parse_batch(_pages(1), result)["q0001"]
    assert detection.status == "uncertain" and not detection.regions


@pytest.mark.parametrize("page", [-1, 2, True, 0.5, "1", None])
def test_invalid_page_index_blocks_batch(tmp_path, page):
    from app.services.zjw.solution_mineru import parse_batch

    blocks = [_block("image", 0), _block("chart", page)]
    with pytest.raises(ValueError):
        parse_batch(_pages(2), _result(tmp_path, blocks, 2))


@pytest.mark.parametrize("blocks", [
    [_block("image", 0, rect)] for rect in (
        [0, 0, 1], [-1, 0, 1, 1], [0, 0, 10, 1001], [1, 1, 1, 2], [0, 2, 1, 1],
        [False, 0, 10, 10], [0, 0, "100", 100],
    )
] + [
    [_block("image", 0), _block("chart", 0, [50, 60, 100, 100])],
    [_block("image", 0, [x, 0, x + 1, 1]) for x in range(33)],
    [_block("unknown", 0)],
    [{"page_idx": 0, "type": "chart"}],
])
def test_invalid_box_never_becomes_none(tmp_path, blocks):
    from app.services.zjw.solution_mineru import parse_batch

    result = _result(tmp_path, [*blocks, _block("text", 1)], 2)
    detections = parse_batch(_pages(2), result)
    assert detections["q0002"].status == "none"
    invalid = detections["q0001"]
    assert invalid.status == "uncertain" and invalid.reason and not invalid.regions


def test_split_by_size_and_page_limit(tmp_path, monkeypatch):
    from app.services.zjw import solution_mineru as adapter

    images = {p.question_key: _rgb_png((p.source_order % 20) + 1) for p in _pages(41)}
    pages = [
        adapter.SolutionPage(p.question_key, p.source_order, p.bundle_hash, hashlib.sha256(images[p.question_key]).hexdigest())
        for p in _pages(41)
    ]

    def read_png(page):
        return images[page.question_key]

    paths, batches = [], []
    for batch, path in adapter.iter_batches(pages[::-1], read_png):
        assert isinstance(batch, tuple)
        with pymupdf.open(path) as document:
            assert document.page_count == len(batch)
        batches.append(batch)
        paths.append(path)
    assert [len(batch) for batch in batches] == [40, 1]
    assert [p for batch in batches for p in batch] == pages
    assert all(not path.exists() for path in paths)

    # 以实际一页 PDF 的最大体积为界，同样的两页必须按原题次拆开。
    single_sizes = []
    for page in pages[:2]:
        path = tmp_path / f"{page.question_key}.pdf"
        adapter.write_batch([page], read_png, path)
        single_sizes.append(path.stat().st_size)
    monkeypatch.setattr(adapter, "MAX_PDF_BYTES", max(single_sizes))
    assert [batch for batch, path in adapter.iter_batches(pages[:2], read_png)] == [(pages[0],), (pages[1],)]
    monkeypatch.setattr(adapter, "MAX_PDF_BYTES", min(single_sizes) - 1)
    with pytest.raises(ValueError):
        list(adapter.iter_batches(pages[:1], read_png))


def test_cleanup_on_interrupted_upload():
    from app.services.zjw.solution_mineru import SolutionPage, iter_batches

    png = _rgb_png(1)
    page = SolutionPage("q0001", 1, "a" * 64, hashlib.sha256(png).hexdigest())
    batches = iter_batches([page], lambda _: png)
    _, path = next(batches)
    assert path.is_file()
    batches.close()
    assert not path.exists()


def test_flat_blocks_selected_when_client_prefers_nested_v2(tmp_path):
    from app.services.zjw.solution_mineru import parse_batch

    result = _result(tmp_path, [_block("image", 1), _block("text", 0)], 2)
    result.content_list_path = tmp_path / "fixture_content_list_v2.json"
    result.content_list_v2 = [[{"type": "image"}], []]
    result.content_list_path.write_text(json.dumps(result.content_list_v2), encoding="utf-8")
    detections = parse_batch(_pages(2), result)
    assert detections["q0001"].status == "none"
    assert detections["q0002"].status == "found"


def test_long_solution_uses_zjw_image_limit(tmp_path):
    from app.services.zjw.solution_mineru import SolutionPage, write_batch

    # 950 万像素在已封存的组卷网原图上限内，大于通用 PDF 渲染上限。
    pixels = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 1000, 9500), False)
    pixels.clear_with(147)
    png = pixels.tobytes("png")
    page = SolutionPage("q0001", 1, "a" * 64, hashlib.sha256(png).hexdigest())
    path = tmp_path / "long.pdf"
    write_batch([page], lambda _: png, path)
    with pymupdf.open(path) as doc:
        assert tuple(doc[0].rect) == (0, 0, 500, 4750)
        assert doc[0].get_images()[0][2:4] == (1000, 9500)
