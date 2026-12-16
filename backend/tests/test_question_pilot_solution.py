"""单题详情的导入 AI 解析（pilot_solution）来源限定、唯一性与缺失回退回归。

覆盖共享任务 task-27 的后端验收点：结构沿用试卷 PaperPilotSolution、paper_id/source_order 精确限定来源、
未指定来源时只接受唯一可确认的有效解析、参数非法时不滞留或扩大匹配、门禁与缺失/版本回退。
使用测试库与临时目录里的试评文件，不调用模型。
"""

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.auth.identity import Identity, UserRole
from app.api.dependencies import get_current_identity
from app.main import app
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionQuality,
    QuestionType,
)
from app.services.papers import pilot
from app.services.question_processing.jobs import snapshot_sync
from tests.conftest import USER_ID

STEM = "7. 已知函数 f(x)=x^2，求 f(1) 的值"


@pytest.fixture
def pilot_root(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "_ROOT", tmp_path)
    monkeypatch.setattr(pilot.settings, "ENV", "development")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    tmp_path.chmod(0o700)
    return tmp_path


async def _make_paper(db_session):
    marker = uuid.uuid4().hex[:8]
    batch = ImportBatch(
        created_by=USER_ID, source="zjw", input_payload={"marker": marker}
    )
    paper = Paper(
        paper_title=f"来源试卷-{marker}",
        source_provider="zjw",
        source_external_id=marker,
        subject="math",
        grade="grade_11",
        exam_year=2026,
        region=f"区域-{marker}",
        exam_type="期末",
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db_session.add(job)
    await db_session.flush()
    return paper, job


async def _make_question(db_session, job, *, quality_status=QuestionQuality.active):
    marker = uuid.uuid4().hex[:8]
    question = Question(
        question_type=QuestionType.subjective,
        stem_text=STEM,
        options_json=None,
        answer_text="原答案",
        solution_text="原解析",
        formulas=None,
        figures=None,
        content_fingerprint=marker.ljust(64, "d"),
        subject="math",
        grade="grade_11",
        quality_status=quality_status,
        created_by_job_id=job.id,
    )
    db_session.add(question)
    await db_session.flush()
    return question


async def _link(db_session, paper, job, question, *, source_order=2, question_no="7"):
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=source_order,
            question_no=question_no,
            linked_by_job_id=job.id,
        )
    )
    await db_session.flush()


def _solution(answer):
    return {
        "n": 1,
        "batch": "验证",
        "answer": answer,
        "entry": "切入点",
        "steps": ["步骤一"],
        "verification": "代入检验",
        "pitfall": "注意范围",
        "recheck": "复算通过",
        "knowledge": [],
        "methods": [],
        "score": 50,
        "correction": None,
        "review_owner": None,
        "review_reasons": [],
        "difficulty": [
            {
                "key": key,
                "name": key,
                "level": "L2",
                "score": value / 2,
                "max_score": value,
                "evidence_ref": "step:1",
                "note": "依据",
            }
            for key, value in pilot.REQUIRED_DIMENSION_MAX_SCORES.items()
        ],
    }


async def _entry(
    db_session, question, *, answer="自解答案", version=None, source_order=2
):
    snap = await db_session.run_sync(snapshot_sync, question)
    return {
        "question_id": str(question.id),
        "source_order": source_order,
        "version": question.version if version is None else version,
        "input_hash": pilot.canonical_hash(snap),
        "solution": _solution(answer),
    }


def _write_bundle(root, paper_id, entries):
    owner = root / str(USER_ID)
    owner.mkdir(mode=0o700, exist_ok=True)
    owner.chmod(0o700)
    path = owner / f"{paper_id}.json"
    path.write_text(
        json.dumps({"format": 1, "paper_id": str(paper_id), "items": entries}),
        encoding="utf-8",
    )
    path.chmod(0o600)


async def test_detail_pilot_solution_keeps_paper_structure_and_original_text(
    client, db_session, pilot_root
):
    paper, job = await _make_paper(db_session)
    question = await _make_question(db_session, job)
    await _link(db_session, paper, job, question)
    _write_bundle(
        pilot_root, paper.id, [await _entry(db_session, question, answer="自解答案")]
    )

    response = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper.id), "source_order": 2},
    )

    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    body = response.json()
    preview = body["pilot_solution"]
    assert preview["answer"] == "自解答案"
    assert preview["steps"] == ["步骤一"]
    assert preview["version"] == question.version
    assert preview["answer_text"] == "原答案"
    assert preview["solution_text"] == "原解析"
    assert preview["options_json"] is None
    assert "input_hash" not in preview
    # 原文对照与正式结果不被试评覆盖。
    assert body["answer_text"] == "原答案"
    assert body["solution_text"] == "原解析"
    assert body["stem_text"] == "已知函数 f(x)=x^2，求 f(1) 的值"

    paper_response = await client.get(f"/api/v1/papers/{paper.id}/questions")
    assert paper_response.status_code == 200
    item = next(
        row
        for row in paper_response.json()["items"]
        if row["question_id"] == str(question.id)
    )
    assert preview == item["pilot_solution"]


async def test_detail_scopes_pilot_to_requested_source_and_requires_unique_valid(
    client, db_session, pilot_root
):
    paper_a, job_a = await _make_paper(db_session)
    paper_b, job_b = await _make_paper(db_session)
    question = await _make_question(db_session, job_a)
    await _link(db_session, paper_a, job_a, question)
    await _link(db_session, paper_b, job_b, question)
    _write_bundle(
        pilot_root, paper_a.id, [await _entry(db_session, question, answer="A 卷答案")]
    )
    _write_bundle(
        pilot_root, paper_b.id, [await _entry(db_session, question, answer="B 卷答案")]
    )

    unscoped = await client.get(f"/api/v1/questions/{question.id}")
    assert unscoped.status_code == 200
    assert unscoped.json().get("pilot_solution") is None

    scoped_a = await client.get(
        f"/api/v1/questions/{question.id}", params={"paper_id": str(paper_a.id)}
    )
    scoped_b = await client.get(
        f"/api/v1/questions/{question.id}", params={"paper_id": str(paper_b.id)}
    )
    assert scoped_a.json()["pilot_solution"]["answer"] == "A 卷答案"
    assert scoped_b.json()["pilot_solution"]["answer"] == "B 卷答案"

    exact = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper_a.id), "source_order": 2},
    )
    assert exact.json()["pilot_solution"]["answer"] == "A 卷答案"

    other_order = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper_a.id), "source_order": 9},
    )
    assert other_order.status_code == 200
    assert other_order.json().get("pilot_solution") is None

    # B 卷试评版本过期：指定 B 卷时不得回退到 A 卷；未指定来源时只剩唯一有效的 A 卷。
    _write_bundle(
        pilot_root,
        paper_b.id,
        [
            await _entry(
                db_session, question, answer="B 卷答案", version=question.version + 1
            )
        ],
    )
    stale_b = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper_b.id), "source_order": 2},
    )
    assert stale_b.status_code == 200
    assert stale_b.json().get("pilot_solution") is None
    unique = await client.get(f"/api/v1/questions/{question.id}")
    assert unique.json()["pilot_solution"]["answer"] == "A 卷答案"


async def test_detail_rejects_invalid_source_parameters(client, db_session, pilot_root):
    paper, job = await _make_paper(db_session)
    question = await _make_question(db_session, job)
    await _link(db_session, paper, job, question)
    _write_bundle(pilot_root, paper.id, [await _entry(db_session, question)])
    # 失败请求会让复用会话回滚，先提交夹具数据才能验证参数校验后的行为。
    await db_session.commit()
    question_id = question.id
    paper_id = paper.id

    order_only = await client.get(
        f"/api/v1/questions/{question_id}", params={"source_order": 2}
    )
    assert order_only.status_code == 400
    assert order_only.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "source_order" in order_only.json()["error"]["message"]

    zero_order = await client.get(
        f"/api/v1/questions/{question_id}",
        params={"paper_id": str(paper_id), "source_order": 0},
    )
    negative_order = await client.get(
        f"/api/v1/questions/{question_id}",
        params={"paper_id": str(paper_id), "source_order": -1},
    )
    bad_paper = await client.get(
        f"/api/v1/questions/{question_id}", params={"paper_id": "not-a-uuid"}
    )
    assert zero_order.status_code == 422
    assert negative_order.status_code == 422
    assert bad_paper.status_code == 422

    # 非法参数请求不得留下残留状态：随后的有效参数仍精确命中，未指定来源仍只给唯一解析。
    valid = await client.get(
        f"/api/v1/questions/{question_id}",
        params={"paper_id": str(paper_id), "source_order": 2},
    )
    assert valid.status_code == 200
    assert valid.json()["pilot_solution"]["answer"] == "自解答案"
    unscoped = await client.get(f"/api/v1/questions/{question_id}")
    assert unscoped.json()["pilot_solution"]["answer"] == "自解答案"


@pytest.mark.parametrize(
    "case", ["no_bundle", "unlinked", "provisional", "version", "hash"]
)
async def test_detail_falls_back_without_pilot_solution(
    client, db_session, pilot_root, case
):
    paper, job = await _make_paper(db_session)
    question = await _make_question(
        db_session,
        job,
        quality_status=(
            QuestionQuality.provisional
            if case == "provisional"
            else QuestionQuality.active
        ),
    )
    await _link(db_session, paper, job, question)
    if case not in ("no_bundle", "unlinked"):
        entry = await _entry(db_session, question)
        if case == "version":
            entry["version"] = question.version + 1
        if case == "hash":
            entry["input_hash"] = "0" * 64
        _write_bundle(pilot_root, paper.id, [entry])

    response = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper.id), "source_order": 2},
    )

    assert response.status_code == 200
    body = response.json()
    assert body.get("pilot_solution") is None
    assert body["answer_text"] == "原答案"
    assert body["solution_text"] == "原解析"


async def test_detail_pilot_solution_requires_local_admin_development(
    client, db_session, pilot_root, monkeypatch
):
    paper, job = await _make_paper(db_session)
    question = await _make_question(db_session, job)
    await _link(db_session, paper, job, question)
    _write_bundle(pilot_root, paper.id, [await _entry(db_session, question)])
    url = f"/api/v1/questions/{question.id}"
    params = {"paper_id": str(paper.id), "source_order": 2}

    admin_override = app.dependency_overrides[get_current_identity]
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        USER_ID, UserRole.user
    )
    try:
        by_role = await client.get(url, params=params)
    finally:
        app.dependency_overrides[get_current_identity] = admin_override
    assert by_role.status_code == 200
    assert by_role.json().get("pilot_solution") is None

    async with AsyncClient(
        transport=ASGITransport(app=app, client=("192.0.2.7", 1234)),
        base_url="http://test",
    ) as remote:
        by_host = await remote.get(url, params=params)
    assert by_host.status_code == 200
    assert by_host.json().get("pilot_solution") is None

    monkeypatch.setattr(pilot.settings, "ENV", "production")
    by_env = await client.get(url, params=params)
    monkeypatch.setattr(pilot.settings, "ENV", "development")
    assert by_env.json().get("pilot_solution") is None

    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    by_bypass = await client.get(url, params=params)
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    assert by_bypass.json().get("pilot_solution") is None

    allowed = await client.get(url, params=params)
    assert allowed.json()["pilot_solution"]["answer"] == "自解答案"


def _write_reading_hints(pilot_root, paper_id, items):
    hints_root = pilot_root.with_name("paper-pilot-reading")
    hints_root.mkdir(mode=0o700, exist_ok=True)
    hints_root.chmod(0o700)
    owner = hints_root / str(USER_ID)
    owner.mkdir(mode=0o700, exist_ok=True)
    owner.chmod(0o700)
    path = owner / f"{paper_id}.json"
    path.write_text(
        json.dumps({"format": 1, "paper_id": str(paper_id), "items": items}),
        encoding="utf-8",
    )
    path.chmod(0o600)


@pytest.mark.parametrize(
    ("required_too", "expected_scope"),
    [
        (True, "hs_required"),
        (False, "hs_required_plus_selective"),
    ],
)
async def test_reading_note_returns_assessment_scope_under_valid_binding(
    client, db_session, tmp_path, monkeypatch, required_too, expected_scope
):
    root = tmp_path / "pilot"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(pilot, "_ROOT", root)
    monkeypatch.setattr(pilot.settings, "ENV", "development")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")

    paper, job = await _make_paper(db_session)
    question = await _make_question(db_session, job)
    await _link(db_session, paper, job, question, source_order=2, question_no="7")
    entry = await _entry(db_session, question, answer="自解答案", source_order=2)
    _write_bundle(root, paper.id, [entry])

    note_body = {
        "source_order": 2,
        "basis": "historical",
        "required_too": required_too,
        "answer": None,
        "solution": None,
    }
    validated_entry = pilot._Entry.model_validate_json(json.dumps(entry)).model_dump(
        mode="json"
    )
    binding = pilot.canonical_hash(
        {"paper_id": str(paper.id), "entry": validated_entry, "note": note_body}
    )
    _write_reading_hints(root, paper.id, [{**note_body, "binding": binding}])

    q_res = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper.id), "source_order": 2},
    )
    assert q_res.status_code == 200
    q_body = q_res.json()
    assert q_body["stem_text"] == "已知函数 f(x)=x^2，求 f(1) 的值"
    preview = q_body["pilot_solution"]
    assert preview["assessment_scope"] == expected_scope
    assert not {"basis", "required_too", "binding"} & set(preview)

    p_res = await client.get(f"/api/v1/papers/{paper.id}/questions")
    assert p_res.status_code == 200
    item = next(
        row for row in p_res.json()["items"] if row["question_id"] == str(question.id)
    )
    assert item["pilot_solution"]["assessment_scope"] == expected_scope


async def test_reading_note_binding_mismatch_does_not_return_scope(
    client, db_session, tmp_path, monkeypatch
):
    root = tmp_path / "pilot"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(pilot, "_ROOT", root)
    monkeypatch.setattr(pilot.settings, "ENV", "development")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")

    paper, job = await _make_paper(db_session)
    question = await _make_question(db_session, job)
    await _link(db_session, paper, job, question, source_order=2, question_no="7")
    entry = await _entry(db_session, question, answer="自解答案", source_order=2)
    _write_bundle(root, paper.id, [entry])

    _write_reading_hints(
        root,
        paper.id,
        [
            {
                "source_order": 2,
                "basis": "historical",
                "required_too": True,
                "answer": None,
                "solution": None,
                "binding": "0" * 64,
            }
        ],
    )

    q_res = await client.get(
        f"/api/v1/questions/{question.id}",
        params={"paper_id": str(paper.id), "source_order": 2},
    )
    assert q_res.status_code == 200
    assert "assessment_scope" not in q_res.json()["pilot_solution"]

    p_res = await client.get(f"/api/v1/papers/{paper.id}/questions")
    assert p_res.status_code == 200
    item = next(
        row for row in p_res.json()["items"] if row["question_id"] == str(question.id)
    )
    assert "assessment_scope" not in item["pilot_solution"]
    assert "pilot_reading" not in item
