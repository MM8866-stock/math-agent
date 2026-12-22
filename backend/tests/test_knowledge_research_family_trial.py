"""试跑安全边界均用合成资料和本地替身，不联网、不连接数据库。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.knowledge_research import family_trial as trial
from app.services.knowledge_research.trial_report import distribution, scores, summarize

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def prompt():
    return trial.Prompt()


def sample():
    return [
        dict(
            id=f"{i}/whole",
            grade=f"G{i % 8}",
            layer="L",
            stem="题面",
            options=[],
            images=[],
        )
        for i in range(500)
    ]


def test_pilot_disjoint_and_stratified():
    items = sample()
    subset = trial.pilot(items)
    assert subset == trial.pilot(items)
    assert len({r["id"] for r in subset}) == 20
    assert len([r for r in subset if r in items[:180]]) == 10
    assert len({r["grade"] for r in subset[10:]}) == 8


def test_model_receives_only_public_fields(prompt):
    row = sample()[0] | dict(
        id="PRIVATE/2",
        solution="PRIVATE",
        answer="PRIVATE",
        source="PRIVATE",
        families=["PRIVATE"],
    )
    messages = prompt.messages(row, "direct", prompt.topics)
    assert "PRIVATE" not in json.dumps(messages)
    assert "仅第（2）问" in messages[1]["content"][0]["text"]
    assert all(k in messages[0]["content"] for k in prompt.families)
    assert "FUNC-F08" not in prompt.messages(row, "narrow", {"数列"})[0]["content"]


def test_membership_and_validation(prompt):
    match = dict(family_id="FUNC-F08", reason="求单调区间")
    data = dict(families=[match], chapters=["required-1:1.1"], in_course=True, note="")
    assert prompt.parse(json.dumps(data), "direct", prompt.topics) == data
    for bad in [
        dict(families=[match, match]),
        dict(families=[]),
        dict(chapters=["no"]),
        dict(in_course="true"),
        dict(families=[match | dict(reason=" ")]),
        dict(other=1),
    ]:
        with pytest.raises(ValueError):
            prompt.parse(json.dumps(data | bad), "direct", prompt.topics)
    with pytest.raises(ValueError):
        prompt.parse(json.dumps(data), "narrow", {"数列"})
    with pytest.raises(ValueError):
        prompt.parse('{"topics":["不存在"]}', "route", prompt.topics)


def test_guard_counts_control_retries_and_unknown():
    rows = [
        dict(stage=s, micros=n)
        for s, n in [
            ("direct", 10000000),
            ("direct", 1000000),
            ("route", 500000),
            ("narrow", 1000000),
        ]
    ]
    assert trial.forecast(rows)["直接"]["500题含对照"] == 276.5
    rows.append(dict(stage="direct", micros=None))
    with pytest.raises(ValueError):
        trial.forecast(rows)
    assert trial.forecast(rows, 1000000)["直接"]["500题含对照"] == 301.5


def test_retry_limit_and_replay(tmp_path, monkeypatch, prompt):
    monkeypatch.setattr(trial, "DIR", tmp_path)
    call = SimpleNamespace(
        model_name=trial.MODEL, thinking_level="medium", api_style="chat_completions"
    )
    job = trial.Trial(None, call, None, prompt)
    job.use_medium = True

    async def fast(*args):
        return None

    async def failure(*args):
        raise TimeoutError

    monkeypatch.setattr(trial.asyncio, "sleep", fast)
    monkeypatch.setattr(job, "request", failure)
    monkeypatch.setattr(job, "reserve", lambda at: 1000000)
    row = sample()[0]
    assert asyncio.run(job.classify(row, "direct", prompt.topics)) is None
    again = trial.Trial(None, call, None, prompt)
    assert asyncio.run(again.classify(row, "direct", prompt.topics)) is None
    assert len(again.rows) == 3 and all(r["micros"] is None for r in again.rows)
    assert summarize(again.rows)["无用量回执"] == 3
    again.verify_history([row], set())
    with pytest.raises(ValueError):
        again.verify_history([row | dict(stem="不同")], set())
    job.log(dict(id="1", stage="direct"))
    with pytest.raises(ValueError, match="无回执"):
        trial.Trial(None, call, None, prompt)


def test_unresolved_is_not_empty():
    gold = {
        "a": {"families": ["X", "Y"]},
        "b": {"families": ["Z"]},
        "c": {"families": ["Y"]},
    }
    pred = {"a": {"families": ["X"]}, "b": {"families": []}}
    got = scores(list(gold), gold, pred, gold, ["X", "Y", "Z"])
    assert got["未决数"] == 1
    assert got["AI全量未决按漏标"]["微平均"]["f1"] == 0.4
    assert got["AI"]["微平均"]["f1"] == 0.5
    assert got["AI"]["宏平均（按题）"]["jaccard"] == 0.25
    assert distribution([dict(id=k) for k in gold], pred)["零归属比例"] == 0.5


def test_full_must_pass_pilot_cost_gate(tmp_path, monkeypatch, prompt):
    monkeypatch.setattr(trial, "DIR", tmp_path)
    items = sample()
    job = trial.Trial(None, SimpleNamespace(model_name=trial.MODEL), None, prompt)
    with pytest.raises(ValueError, match="首批未完成"):
        asyncio.run(job.execute(items, "full"))
    monkeypatch.setattr(job, "reserve", lambda at: 1000000)
    job.history.clear()
    for q in trial.pilot(items):
        for stage in ("direct", "route", "narrow"):
            row = dict(
                id=q["id"],
                stage=stage,
                status="ok",
                result={"topics": sorted(prompt.topics)},
                model=trial.MODEL,
                attempt=1,
                micros=601000,
                sha256=trial.digest(prompt.messages(q, stage, prompt.topics)),
            )
            job.rows.append(row)
            job.history[q["id"], stage].append(row)
    with pytest.raises(ValueError, match="超过300元"):
        asyncio.run(job.execute(items, "full"))
    assert len(job.rows) == 60


def test_inflight_reservation_is_counted(tmp_path, monkeypatch, prompt):
    monkeypatch.setattr(trial, "DIR", tmp_path)
    job = trial.Trial(None, None, None, prompt)
    job.inflight = trial.LIMIT - 100
    monkeypatch.setattr(job, "reserve", lambda at: 101)
    with pytest.raises(ValueError, match="预算不足"):
        asyncio.run(job.classify(sample()[0], "direct", prompt.topics))
    assert not job.journal.exists()
