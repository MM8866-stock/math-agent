"""离线题单、展示边界与可重建性。"""

from base64 import b64encode
from hashlib import sha256
import json
import re
from uuid import UUID

import pytest

from app.services.metadata import difficulty_gold as gold
from app.services.metadata.anchors import load_anchors


def test_frozen_ids_exclude_anchors(monkeypatch, tmp_path):
    ids = gold.load_manifest()
    assert len(ids) == len(set(ids)) == 60
    assert all(str(UUID(q)) == q for q in ids)
    for confirmed in (False, True):
        assert not set(ids).intersection(
            str(a.question_id) for a in load_anchors(confirmed=confirmed)
        )
    manifest = tmp_path / "frozen.json"
    monkeypatch.setattr(gold, "MANIFEST", manifest)
    for bad in (
        ids[1:],
        ids[1:] + [ids[1]],
        ids[1:] + [str(load_anchors()[0].question_id)],
    ):
        manifest.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            gold.load_manifest()


def entry(uid):
    return {
        "id": uid + "/whole",
        "layer": "高考",
        "paper": "private_paper",
        "images": [],
        "snapshot": {
            "question_id": uid,
            "stem_text": "</script><script>unsafe()</script>",
            "answer_text": r"[3,+\infty)",
            "solution_text": "解析",
            "options_json": {
                "options": [{"label": "A", "text": "甲", "extra": "private_extra"}]
            },
            "figures": [],
            "grade": "private_grade",
            "dims": {"knowledge": "private_level"},
        },
    }


def test_page_contains_only_blind_fields_and_confirmed_references(
    monkeypatch, tmp_path
):
    ids = gold.load_manifest()
    pool = [entry(uid) for uid in ids] + [entry(str(UUID(int=i))) for i in range(140)]
    for record in pool[30:60]:
        record["layer"] = "模考"
    sample = tmp_path / "sample.json"
    (tmp_path / "金标配图_v1.json").write_text(
        '{"option_labels": {}, "folded_questions": []}'
    )
    sample.write_text(json.dumps(pool))
    rows = gold.build_rows(sample)
    assert [r["id"] for r in rows] != ids
    assert {r["id"] for r in rows} == set(ids)
    assert rows == gold.build_rows(sample)
    assert set(rows[0]) == {"id", "stem", "answer", "solution", "images", "options"}
    assert rows[0]["answer"] == r"$[3,+\infty)$"
    monkeypatch.setattr(gold, "katex_assets", lambda main: ("", "", ""))
    html = gold.render_page(rows, tmp_path)
    assert "private_" not in html and "</script><script>unsafe" not in html
    assert r"\u003c/script>" in html
    anchors = json.loads(
        re.search(r'<script id="anchors-data"[^>]*>(.*?)</script>', html)[1]
    )
    assert len(anchors) == 45
    assert anchors == [
        a.model_dump(exclude={"question_id"}) for a in load_anchors(confirmed=True)
    ]
    pool[30]["layer"] = "高考"
    sample.write_text(json.dumps(pool))
    with pytest.raises(ValueError, match="各 30"):
        gold.build_rows(sample)


def test_missing_solution_and_untrusted_or_mismatched_image_rejected():
    record = entry("test")
    q = record["snapshot"]
    q["figures"] = [
        {
            "role": "stem",
            "mime_type": "image/png",
            "content_checksum": sha256(b"local").hexdigest(),
        }
    ]
    with pytest.raises(ValueError):
        gold.blind_row(record)
    for src in ("https://example.org/image.png", "data:image/png;base64,YQ=="):
        record["images"] = [src]
        with pytest.raises(ValueError, match="题图"):
            gold.blind_row(record)
    record["images"] = ["data:image/png;base64," + b64encode(b"local").decode()]
    assert gold.blind_row(record)["images"] == record["images"]
    q["solution_text"] = " "
    with pytest.raises(ValueError, match="答解"):
        gold.blind_row(record)


def test_image_options_require_verified_correspondence():
    row = {"id": "q", "options": [{"label": "B", "text": ""}]}
    layout = {"option_labels": {"verified": "B"}, "folded_questions": []}
    with pytest.raises(ValueError, match="图形选项"):
        gold._place_images(row, [{"content_checksum": "different"}], layout)
    gold._place_images(row, [{"content_checksum": "verified"}], layout)
    assert row["options"][0]["imageIndex"] == 0
