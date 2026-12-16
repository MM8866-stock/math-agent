"""解答预览多用户隔离与先保存淘汰旧候选的真实隔离库回归测试。"""

from contextlib import contextmanager
import uuid

import pytest

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.main import app
from app.models.question_processing import QuestionProcessingRun
from tests.test_question_processing_api import error_code, state_of
from tests.test_question_processing_pipeline import vector
from tests.test_question_solution_preview import (
    create_formal_ready_question,
    decide_preview,
    dispatched,  # noqa: F401
    patch_gateway,
    run_preview,
    solution_card,
)

pytestmark = pytest.mark.usefixtures("clean_business_tables")

USER_A = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
USER_B = uuid.UUID("00000000-0000-0000-0000-0000000000bb")


@contextmanager
def as_user(user_id: uuid.UUID):
    prev = app.dependency_overrides[get_current_identity]
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=user_id, role=UserRole.user
    )
    try:
        yield
    finally:
        app.dependency_overrides[get_current_identity] = prev


async def test_preview_isolation_and_first_save_supersedes_other_candidates(
    client, db_session, dispatched, monkeypatch  # noqa: F811
):
    """B 生成/放弃不影响 A；B 二次生成后 A 先保存（受原解析保护），B 旧预览被淘汰且正文已清。"""
    question, qid, _ = await create_formal_ready_question(client, db_session)
    initial_version = question.version

    with as_user(USER_A):
        a_run_id, _, _ = await run_preview(
            client,
            db_session,
            qid,
            chat=[solution_card(answer="A答案", action="A步骤")],
        )
        assert (await state_of(client, qid))["preview_run"]["id"] == str(a_run_id)

    with as_user(USER_B):
        assert (await state_of(client, qid))["preview_run"] is None
        b1_run_id, _, _ = await run_preview(
            client,
            db_session,
            qid,
            chat=[solution_card(answer="B1答案", action="B1步骤")],
        )
        discard_b1 = await decide_preview(client, qid, b1_run_id, action="discard")
        assert discard_b1.status_code == 200
        assert discard_b1.json()["preview_run"] is None

    with as_user(USER_A):
        a_state = await state_of(client, qid)
        assert a_state["preview_run"]["id"] == str(a_run_id)
        assert a_state["preview_run"]["result"]["final_answer"]["text"] == "A答案"

    with as_user(USER_B):
        b2_run_id, _, _ = await run_preview(
            client,
            db_session,
            qid,
            chat=[solution_card(answer="B2答案", action="B2步骤")],
        )
        assert (await state_of(client, qid))["preview_run"]["id"] == str(b2_run_id)

    with as_user(USER_A):
        patch_gateway(monkeypatch, embed=[vector(2.0)])
        save_a = await decide_preview(client, qid, a_run_id, action="save")
        assert save_a.status_code == 200, save_a.text

    await db_session.refresh(question)
    assert question.answer_text == "A"
    assert question.solution_text == "原正式解析"
    assert question.version == initial_version

    with as_user(USER_B):
        assert (await state_of(client, qid))["preview_run"] is None
        save_b2 = await decide_preview(client, qid, b2_run_id, action="save")
        assert save_b2.status_code == 409
        assert error_code(save_b2) == "VERSION_CONFLICT"

    b2_stored = await db_session.get(
        QuestionProcessingRun, b2_run_id, populate_existing=True
    )
    assert b2_stored is not None
    assert b2_stored.status == "superseded"
    assert b2_stored.result is None
