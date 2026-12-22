"""迁移只改题族，保留标注者原有的不确定标记。"""

import pytest

from app.services.knowledge_research.catalog import load_s5b
from app.services.knowledge_research.gold import DICTIONARY_BY_SAMPLE
from app.services.knowledge_research.gold.migrate import migrate_record, migration_plan

pytestmark = pytest.mark.unit


def test_dictionary_per_sample():
    assert DICTIONARY_BY_SAMPLE == {"v1": "v1", "v2": "v3.2"}
    mapping, decisions = migration_plan(load_s5b(version="v3")[0])
    assert len(mapping) == 288
    assert decisions
    assert mapping["FUNC-F17"] == ("FUNC-F17", "FUNC-F19")
    assert mapping["DERIV-F06"] == ("FUNC-F08",)


def test_split_and_duplicate_projection():
    source = dict(
        families=["old", "other"],
        first="old",
        uncertain=False,
        types=["M03"],
        grade="中等",
    )
    mapping = {"old": ("A", "B"), "other": ("A",)}
    pending, status = migrate_record(source, mapping, {})
    assert status == "拆分待定"
    assert pending == source | dict(families=["A", "B"], first="A", uncertain=True)
    resolved, status = migrate_record(source, mapping, {"old": ("A",)})
    assert status == "按条件分配"
    assert resolved == source | dict(families=["A"], first="A")
    previous = source | dict(uncertain=True)
    assert migrate_record(previous, mapping, {"old": ("B",)})[0]["uncertain"]
    assert source["families"] == ["old", "other"]
    no_first = source.copy()
    del no_first["first"]
    assert migrate_record(no_first, mapping, {})[0]["first"] == ""
