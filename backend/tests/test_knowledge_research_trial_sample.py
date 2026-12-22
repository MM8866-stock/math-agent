"""冻结的仅 ID 清单与分层抽样边界。"""

import json
from collections import Counter
from uuid import UUID
import pytest
from app.services.knowledge_research import trial_sample as subject

pytestmark = pytest.mark.unit


def test_frozen_ids_only():
    ids = json.loads(subject.MANIFEST.read_text())
    assert len(ids) == len(set(ids)) == 500
    assert all(str(UUID(uid)) == uid for uid in ids)
    assert ids[:180] == [r["题目ID"] for r in subject.rows(subject.V2)]


def test_exclusion_boundary(tmp_path):
    path = tmp_path / "ids.json"
    assert subject.exclusions(path) == set()
    uid = "0412ecd2-a76f-4497-ba16-86d7ea51e9c6"
    path.write_text(json.dumps([uid, uid.upper()]))
    assert subject.exclusions(path) == {uid}
    path.write_text('["not-an-id"]')
    with pytest.raises(ValueError):
        subject.exclusions(path)


def test_draw_is_deterministic_disjoint_and_keeps_empty(monkeypatch):
    pools = {
        ("高一", "阶段性考试"): {i: 1 for i in range(45)},
        ("高一", "练习类"): {i: 2 for i in range(30, 93)},
    }
    stems = {i: i for i in range(93)}
    monkeypatch.setattr(subject, "topics", lambda *args: set())
    a = subject.sample(pools, stems, {})
    b = subject.sample(dict(reversed(pools.items())), stems, {})
    assert a == b and len(a[0]) == 80
    assert Counter(a[0].values()) == dict.fromkeys(pools, 40)
    with pytest.raises(ValueError):
        subject.sample({"small": {i: 1 for i in range(35)}}, stems, {})
