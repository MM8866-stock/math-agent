"""定位固定预算与已退出的容量克隆入口。"""
import json
import pytest
from app.services.imports.stages import layout
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS


def test_complete_payload_preserves_every_id_and_text_and_enforces_200000():
    from app.services.imports.stages.prepare_pdf import ImportStageError

    blocks = [{"id": f"page-{i}", "page_no": 1, "rect": [1, 2, 3, 4],
               "text": "完整公式 x²≤1" * 1000} for i in range(10)]
    with pytest.raises(ImportStageError, match="24000"):
        layout._label_blocks_payload(blocks, max_chars=24000)
    payload = json.loads(layout._label_blocks_payload(blocks, max_chars=MAX_LAYOUT_INPUT_CHARS))
    rows = payload["blocks"] if "columns" not in payload else [dict(zip(payload["columns"], row)) for row in payload["blocks"]]
    assert [(row["id"], row["text"]) for row in rows] == [(b["id"], b["text"]) for b in blocks]
    blocks[0]["text"] = "数学全文" * MAX_LAYOUT_INPUT_CHARS
    with pytest.raises(ImportStageError, match="200000"):
        layout._label_blocks_payload(blocks, max_chars=MAX_LAYOUT_INPUT_CHARS)


def test_retired_capacity_routes_are_absent():
    from app.main import app

    assert all("layout-capacity" not in path for path in app.openapi()["paths"])
