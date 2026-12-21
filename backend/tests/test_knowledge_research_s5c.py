"""S5-C 只复算计数。14 模块评测只用合成题及其合成步骤。"""

import pytest

from app.services.knowledge_research import extraction
from app.services.knowledge_research.assessment_14m import assess_part_14m
from app.services.knowledge_research.catalog import load_s5b
from app.services.knowledge_research.s5c import COLUMNS, recompute, summarize

pytestmark = pytest.mark.unit


def test_s5c_counts():
    result = recompute()
    coverage, precision = result["coverage"], result["precision"]
    assert (coverage["success"], coverage["n"], coverage["groups"]) == (231, 276, 200)
    assert (precision["success"], precision["n"], precision["groups"]) == (
        210,
        243,
        177,
    )
    assert f"{coverage['rate']:.2%}" == "82.92%"
    assert f"{precision['rate']:.2%}" == "88.18%"
    assert [f"{n:.2%}" for n in coverage["ci"]] == ["77.96%", "87.54%"]
    assert [f"{n:.2%}" for n in precision["ci"]] == ["83.38%", "92.42%"]


def row(cluster, *counts):
    return {"同源簇": cluster, **dict(zip(COLUMNS, map(str, counts), strict=True))}


def test_one_vote_per_cluster_and_only_recommended_parts_for_precision():
    result = summarize(
        [row("a", 1, 1, 1, 1), row("a", 0, 2, 0, 1), row("b", 0, 1, 0, 0)]
    )
    assert result["coverage"]["rate"] == pytest.approx(1 / 6)
    assert result["precision"]["groups"] == 1
    assert result["precision"]["rate"] == 0.5


def test_impossible_counts_and_incomplete_export(tmp_path):
    with pytest.raises(ValueError, match="计数不合法"):
        summarize([row("a", 1, 2, 2, 2)])
    csv = tmp_path / "partial.csv"
    csv.write_text(
        "同源簇," + ",".join(COLUMNS) + "\na,1,1,1,1\n", encoding="utf-8-sig"
    )
    with pytest.raises(ValueError, match="200 题"):
        recompute(csv)


def test_assess_from_stem_and_card():
    catalog = load_s5b()
    q = dict(
        id="synthetic",
        hash="a" * 64,
        version=1,
        occurrences=("occ",),
        stem_text="从1至6中随机选取一个数，取到偶数的概率是多少？",
        trace=True,
        review=None,
        image=False,
    )
    card = dict(
        run_id="run",
        input_hash="b" * 64,
        result=dict(
            steps=[
                dict(
                    id="s1",
                    action="等可能样本空间有6个样本点，有利样本点有3个，概率为3/6。",
                    depends_on=[],
                )
            ],
            completeness=dict(status="analyzable"),
            final_answer=dict(text="1/2", step_ids=["s1"]),
        ),
    )

    def assess(source):
        fact = extraction.extract(q, source).model_dump()
        (part,) = fact["parts"]
        return assess_part_14m(q, part, fact["card"], fact["routes"], *catalog)

    hit = assess(card)
    assert hit["first"] == "S5B-F01"
    assert hit["regular"] and hit["covered"] and hit["precision"]
    assert hit["family"] == ["PROB-F02", "S5B-F01"]
    assert hit["supported"]["S5B-F01"]["step_id"] == "s1"
    missing = assess(None)
    assert missing["first"] == hit["first"]
    assert (
        not missing["has_valid_route"]
        and not missing["covered"]
        and not missing["precision"]
    )
