"""S5-B 发布版校验，不需要外部研究目录。"""

from hashlib import sha256
import json

import pytest

from app.services.knowledge_research.catalog import DICTIONARY, load_s5b

pytestmark = pytest.mark.unit


def test_published_dictionary():
    assert (
        sha256(DICTIONARY.read_bytes()).hexdigest()
        == "80f888c2105958a9c9131ab1d854756825cf024c1a9d9b14cd3b291c518c9b0e"
    )
    by_id, families, reusable = load_s5b()
    assert len(families) == len(by_id) == 288
    assert len({f["domain_id"] for f in families}) == 14
    assert len(reusable) == 276
    assert all(by_id[f["family_id"]] is f for f in families)
    new = {f["family_id"] for f in families if f["empirical_s5b"]["is_s5b_new"]}
    assert len(new) == 26
    assert new - reusable == {"S5B-F12"}
    assert by_id["S5B-F12"]["s5b_frozen_status"] == "observation"
    assert by_id["STAT-F02"]["s3_frozen_status"] == "observation"
    assert "STAT-F02" in reusable


@pytest.mark.parametrize("error", ["重复", "缺字段", "正则", "统计错位", "截断"])
def test_invalid_dictionary(tmp_path, error):
    with DICTIONARY.open(encoding="utf-8") as file:
        row = json.loads(next(file))
    if error == "缺字段":
        del row["seven_dimensions"]["method"]
    elif error == "正则":
        row["executable_rule"]["step_evidence_regex"] = "["
    elif error == "统计错位":
        row["empirical_s5b"]["family_id"] = "other"
    path = tmp_path / "bad.jsonl"
    path.write_text(
        (json.dumps(row) + "\n") * (2 if error == "重复" else 1), encoding="utf-8"
    )
    reason = {"重复": "题族重复", "截断": "数量异常"}.get(error, "第 1 行无效")
    with pytest.raises(ValueError, match=reason):
        load_s5b(path)
