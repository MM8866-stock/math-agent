"""本机试评展示的读取隔离、同源版本与只读响应回归。无数据库写入或真实数据。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import papers
from app.auth.identity import Identity, UserRole
from app.services.papers import pilot


@pytest.fixture
def example(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "_ROOT", tmp_path)
    monkeypatch.setattr(pilot.settings, "ENV", "development")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    tmp_path.chmod(0o700)
    admin = Identity(uuid4(), UserRole.admin)
    paper_id, qid = uuid4(), uuid4()
    snap = dict(question_id=str(qid), options_json=None, answer_text="原答案", solution_text=None, figures=[])
    question = SimpleNamespace(id=qid, version=2, stem_text="求值")
    item = dict(question_id=qid, question_no="7", source_order=2, stem_text="求值")
    solution = dict(
        n=1, batch="验证", answer="自解答案", entry="切入点", steps=["步骤一"], verification="代入检验",
        pitfall="注意范围", recheck="复算通过", knowledge=[], methods=[], score=50, correction=None,
        review_owner=None, review_reasons=[],
        difficulty=[
            dict(key=k, name=k, level="L2", score=v/2, max_score=v, evidence_ref="step:1", note="依据")
            for k, v in pilot.REQUIRED_DIMENSION_MAX_SCORES.items()
        ],
    )
    entry = dict(question_id=str(qid), source_order=2, version=2,
                 input_hash=pilot.canonical_hash(snap), solution=solution)
    bundle = dict(format=1, paper_id=str(paper_id), items=[entry])
    path = tmp_path / str(admin.user_id) / f"{paper_id}.json"
    path.parent.mkdir(mode=0o700)

    def write():
        path.write_text(json.dumps(bundle))
        path.chmod(0o600)

    write()
    db = AsyncMock()
    db.execute.return_value = SimpleNamespace(all=lambda: [(question, 2, "7")])
    db.run_sync.return_value = snap
    return SimpleNamespace(admin=admin, paper=paper_id, q=question, snap=snap, item=item,
                           db=db, bundle=bundle, entry=entry, path=path, write=write)


def test_authenticated_route_never_changes_the_original_answer(example, monkeypatch):
    ex = example
    app = FastAPI()
    app.include_router(papers.router)
    app.dependency_overrides[papers.get_current_identity] = lambda: ex.admin
    app.dependency_overrides[papers.get_async_session] = lambda: ex.db
    monkeypatch.setattr(papers, "paper_questions", AsyncMock(return_value={"items": [ex.item]}))
    with TestClient(app, client=("127.0.0.1", 1234)) as client:
        response = client.get(f"/papers/{ex.paper}/questions")
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    item = response.json()["items"][0]
    preview = item["pilot_solution"]
    assert preview["answer"] == "自解答案" and preview["answer_text"] == "原答案"
    assert preview["solution_text"] is None and "input_hash" not in preview
    assert item["stem_text"] == "求值" and "answer_text" not in item
    ex.db.run_sync.assert_awaited_once_with(pilot.snapshot_sync, ex.q)
    ex.db.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["role", "owner", "production", "remote", "bypass", "paper", "order", "id"])
async def test_ineligible_or_unrelated_request_gets_no_private_data(example, monkeypatch, case):
    e = example
    admin, paper, host = e.admin, e.paper, "127.0.0.1"
    if case == "role":
        admin = Identity(admin.user_id, UserRole.user)
    if case == "owner":
        admin = Identity(uuid4(), UserRole.admin)
    if case == "production":
        monkeypatch.setattr(pilot.settings, "ENV", "production")
    if case == "remote":
        host = "192.0.2.7"
    if case == "bypass":
        monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    if case == "paper":
        paper = uuid4()
    if case == "order":
        e.item["source_order"] += 1
    if case == "id":
        e.item["question_id"] = uuid4()
    await pilot.attach_pilot_solutions(e.db, paper, [e.item], admin, host)
    assert "pilot_solution" not in e.item
    e.db.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["version", "hash", "number", "stem", "unlinked", "figure"])
async def test_stale_source_is_not_substituted(example, monkeypatch, case):
    e = example
    if case == "version":
        e.q.version += 1
    if case == "hash":
        e.snap["answer_text"] = "当前原解已不同"
    if case == "number":
        e.item["question_no"] = "9"
    if case == "stem":
        e.item["stem_text"] = "不同题干"
    if case == "unlinked":
        e.db.execute.return_value = SimpleNamespace(all=lambda: [])
    if case == "figure":
        e.snap["figures"] = [{"artifact_id": str(uuid4()), "path": "fixture.png"}]
        e.entry["input_hash"] = pilot.canonical_hash(e.snap)
        e.write()
        monkeypatch.setattr(pilot, "question_figure_values", AsyncMock(return_value=[]))
    await pilot.attach_pilot_solutions(e.db, e.paper, [e.item], e.admin, "127.0.0.1")
    assert "pilot_solution" not in e.item


@pytest.mark.parametrize("case", ["bad", "link", "readable", "extra", "wrong_paper", "duplicate", "score", "ref"])
def test_untrusted_file_cannot_disclose_data(example, case, caplog):
    e = example
    if case == "bad":
        e.path.write_text("not a bundle")
    elif case == "link":
        target = e.path.rename(e.path.with_suffix(".private"))
        e.path.symlink_to(target)
    elif case == "readable":
        e.path.chmod(0o644)
    else:
        if case == "extra":
            e.entry["solution"]["secret"] = "hidden"
        if case == "wrong_paper":
            e.bundle["paper_id"] = str(uuid4())
        if case == "duplicate":
            e.bundle["items"].append(e.entry)
        if case == "score":
            e.entry["solution"]["score"] += 1
        if case == "ref":
            e.entry["solution"]["difficulty"][0]["evidence_ref"] = "step:2"
        e.write()
    assert pilot._read_bundle(e.admin.user_id, e.paper) == {}
    assert str(e.path) not in caplog.text and "自解答案" not in caplog.text


def test_unknown_dimensions_remain_null(example):
    e = example
    solution = e.entry["solution"]
    solution["difficulty"][0].update(level=None, score=None)
    solution.update(score=None, review_owner="原题待核", review_reasons=["条件不全"])
    e.write()
    bundle = pilot._read_bundle(e.admin.user_id, e.paper)
    assert bundle[(e.q.id, 2)].solution.score is None


@pytest.mark.asyncio
@pytest.mark.parametrize("role,label,visible", [
    ("stem", "B", True), ("solution", "B", False), ("stem", "C", False), ("stem", None, False),
])
async def test_source_figure_and_frozen_option_must_still_agree(example, monkeypatch, role, label, visible):
    e = example
    figure = {"artifact_id": str(uuid4()), "path": "option.png", "role": "stem"}
    e.snap["figures"] = [figure]
    e.entry.update(input_hash=pilot.canonical_hash(e.snap), option_labels=["B"])
    e.write()
    current = {**figure, "role": role, "option_label": label}
    monkeypatch.setattr(pilot, "question_figure_values", AsyncMock(return_value=[current]))
    await pilot.attach_pilot_solutions(e.db, e.paper, [e.item], e.admin, "127.0.0.1")
    assert ("pilot_solution" in e.item) == visible
