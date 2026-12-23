"""离线回归。模型和计价回执均为合成数据。"""

import asyncio
import json

import pytest

from app.services.knowledge_research import trial_gpt63 as run
from app.services.knowledge_research.trial_compare import (
    benchmark,
    compare_sample,
    three_way,
)

pytestmark = pytest.mark.unit


def labels(*codes):
    return {"families": list(codes)}


def test_drop_codex_then_vote_per_family():
    sources = {
        name: {"q": labels(*codes)}
        for name, codes in (
            ("kiro", "AB"),
            ("antigravity", "AC"),
            ("claude", "DD"),
            ("codex", "B"),
        )
    }
    assert three_way({"q": labels("B", "A")}, sources) == {"q": labels("A")}
    with pytest.raises(ValueError, match="冻结共识"):
        three_way({"q": labels("A")}, sources)
    del sources["codex"]
    with pytest.raises(ValueError, match="四方来源"):
        three_way({"q": labels("A")}, sources)


def test_score_full_denominator_and_pairwise_only():
    truth = {"1": labels("A"), "2": labels("B"), "3": labels()}
    gpt = truth | {"1": labels("A", "B", "C")}
    deep = {"1": labels("A"), "3": labels()}
    catalog = {k: {"topic": topic} for k, topic in zip("ABC", "XXY", strict=True)}
    board = benchmark(truth, gpt, deep, truth, catalog)
    assert board["DeepSeek"]["未决数"] == 1
    assert board["DeepSeek"]["微平均"]["recall"] == 0.5
    assert board["GPT-6.3"]["微平均"]["precision"] == 0.5
    assert board["规则"]["微平均"]["f1"] == 1
    sample = compare_sample([{"id": k} for k in truth], gpt, deep, catalog)
    assert sample["逐题"] == {"1": 1 / 3, "2": None, "3": 1}
    assert sample["共同有效"] == 2
    assert sample["按题Jaccard"] == pytest.approx(2 / 3)
    assert sample["DeepSeek"]["零归属比例"] == 0.5
    assert sample["GPT-6.3"]["平均族数"] == 4 / 3
    assert sample["共同有效分布"]["GPT-6.3"]["平均族数"] == 1.5
    assert sample["专题"]["X"]["按题Jaccard"] == 0.5
    assert sample["专题"]["Y"]["仅GPT标签数"] == 1


def reply():
    answer = dict(families=[], chapters=[], in_course=True, note="无匹配")
    return dict(
        model=run.TARGET,
        usage=dict(
            input_tokens=1000,
            output_tokens=100,
            input_tokens_details={"cached_tokens": 800},
        ),
        choices=[dict(message={"content": json.dumps(answer)})],
    )


def test_model_validation_and_cost():
    prompt = run.Prompt()
    data = reply()
    good = run.receipt(data, "responses", prompt)
    assert good["status"] == "ok" and good["cached"] == 800
    assert run.estimate_usd([good, {"status": "TimeoutError"}]) == pytest.approx(
        0.00592
    )
    with pytest.raises(ValueError):
        run.estimate_usd([good | {"cached": 1001}])
    for change, reason in [
        (dict(model="unexpected"), "model_mismatch"),
        (dict(usage=None), "missing_usage"),
        (dict(choices=[{"message": {"content": "{}"}}]), "ValidationError"),
    ]:
        assert run.receipt(data | change, "responses", prompt)["status"] == reason


def test_same_prompt_and_no_duplicate_calls(tmp_path, monkeypatch):
    prompt = run.Prompt()
    assert "INEQ-F15" not in prompt.families
    item = dict(id="q/whole", stem="题面", options=[], images=[])
    call = run.ResearchCall(
        model_name=run.TARGET, revision_id="r", api_style="responses", api_key="SECRET"
    )
    assert "SECRET" not in repr(call)
    attempts = []

    async def request(messages, level):
        attempts.append((messages, level))
        return reply()

    for _ in range(2):
        job = run.Comparison(None, call, None, prompt, directory=tmp_path)
        monkeypatch.setattr(job, "request", request)
        job.verify_history([item], set())
        asyncio.run(job.direct(item, "medium"))
    assert attempts == [(prompt.messages(item, "direct", prompt.topics), "medium")]
    assert "SECRET" not in job.journal.read_text()
    assert run.summary(job.rows)["调用次数"] == 1
    with pytest.raises(ValueError):
        job.verify_history([item | dict(stem="换题")], set())
