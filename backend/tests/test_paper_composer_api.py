"""Task 6 组卷 HTTP 契约的真实接口测试。

这些用例只通过 ``httpx`` 打真实 app 路由，不直接调用 service：鉴权、状态码、响应头、
错误码和快照内容都以线上行为为准。路由缺失时请求应得到真实 404，而不是导入错误。
数据库是真实的 questionbank_test，夹具见 ``tests/paper_composer_api_support.py``。
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.auth.identity import Identity, UserRole
from app.config import settings
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID
from tests.paper_composer_api_support import (
    ADMIN_USER_ID,
    OTHER_USER_ID,
    TEST_JWT_SECRET,
    TITLE,
    acting_as,
    auth_headers,
    delete_source_question,
    error_code,
    figure_ids,
    generate,
    save,
    seed_catalog,
    seed_two_source_question,
    set_saved_at,
    token_for,
)
from tests.paper_composer_support import (
    build_body,
    composer_state,
    fetch_audits,
    fetch_paper,
    fetch_receipt,
    mark_paper_expired,
    now,
    seed_question,
)


class _UnexpectedDbSession:
    """纯 HTTP 校验/鉴权夹具的数据库哨兵：一旦发生任何数据库调用立即断言失败。"""

    def __getattr__(self, name: str):
        raise AssertionError(f"纯 HTTP 校验用例不应访问数据库: {name}")


@pytest_asyncio.fixture
async def composer_client(
    committed_case: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """本模块 DB 夹具改用 committed_case（N+1 独占清理），复用原支架实现。"""
    from tests import paper_composer_api_support

    generator = paper_composer_api_support.composer_client.__wrapped__(
        committed_case, tmp_path, monkeypatch
    )
    client_instance = await anext(generator)
    try:
        yield client_instance
    finally:
        await generator.aclose()


@pytest_asyncio.fixture
async def no_db_composer_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """仅测 FastAPI 参数校验/鉴权/身份投影的 HTTP 客户端，不触发数据库连接与清表。"""
    from app.api.dependencies import get_current_identity
    from app.database import get_async_session
    from app.main import app
    from app.services.paper_composer.session import get_composer_session

    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    saved_overrides = dict(app.dependency_overrides)

    async def reject_session():
        yield _UnexpectedDbSession()

    app.dependency_overrides[get_composer_session] = reject_session
    app.dependency_overrides[get_async_session] = reject_session
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=USER_ID, role=UserRole.user
    )

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved_overrides)


@pytest.fixture
def no_db_real_jwt(
    no_db_composer_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """取消身份覆盖以测试真实 JWT 验签，同时保持零数据库连接。"""
    from app.api.dependencies import get_current_identity
    from app.main import app

    del no_db_composer_client
    previous = app.dependency_overrides.pop(get_current_identity, None)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    try:
        yield
    finally:
        if previous is not None:
            app.dependency_overrides[get_current_identity] = previous


def assert_private_cache(response) -> None:
    assert response.headers.get("cache-control") == "private, no-store"


async def _saved_paper(client: AsyncClient) -> dict:
    """生成并保存一卷，返回 saved 视图。"""

    generated = (await generate(client, build_body(choice=1))).json()
    paper = generated["preview"]
    response = await save(client, paper["id"], paper["preview_hash"])
    assert response.status_code == 200, response.text
    return response.json()


# --- 生成 -----------------------------------------------------------------


@pytest.mark.parametrize("grade", ["高一", "高二", "高三"])
async def test_english_composer_uses_one_shanghai_source_and_preserves_passage(
    composer_client: AsyncClient, grade: str,
) -> None:
    from app.models import Paper, PaperQuestion
    from tests.conftest import TestSessionLocal

    options = await composer_client.get("/api/v1/paper-composer/options?subject=english")
    assert options.status_code == 200, options.text
    assert options.json()["subject"] == "english"
    assert set(options.json()["question_types"]) == {"choice", "fill_blank", "subjective"}
    assert options.json()["difficulty_options"] == ["any"]
    assert options.json()["taxonomies"] == []

    passage = "A. adapt   I. rely   J. search   K. rely on\n21. We ___ it.\n22. We ___ for it."
    selected = await seed_question(subject="english", grade=grade, question_type="subjective", stem=passage)
    excluded = await seed_question(subject="english", grade=grade, question_type="subjective")
    other_grade = "高三" if grade != "高三" else "高一"
    math = await seed_question(grade=grade, question_type="subjective")
    async with TestSessionLocal() as db:
        for subject, source_grade, region, question in (
            ("english", grade, "上海徐汇区", selected),
            ("english", other_grade, "上海浦东新区", excluded),
            ("english", grade, "北京", excluded),
            ("math", grade, "上海", math),
        ):
            paper = Paper(
                paper_title=f"{region}{source_grade}试卷", source_provider="local_upload",
                subject=subject, stage="high_school", grade=source_grade, region=region,
            )
            db.add(paper)
            await db.flush()
            db.add(PaperQuestion(paper_id=paper.id, question_id=question, source_order=1))
        await db.commit()

    body = build_body(subjective=2)
    body["conditions"].update(subject="english", grade=grade)
    response = await generate(composer_client, body)
    assert response.status_code == 200, response.text
    outcome = response.json()
    assert outcome["result_status"] == "partial"
    assert outcome["counts"]["subjective"]["shortfall"] == 1
    preview = outcome["preview"]
    assert [row["source_question_id"] for row in preview["items"]] == [str(selected)]
    assert preview["items"][0]["snapshot"]["stem_text"] == passage
    assert (await generate(composer_client, body)).json()["preview"]["id"] == preview["id"]
    body["conditions"]["grade"] = other_grade
    assert (await generate(composer_client, body)).status_code == 409
    saved = await save(composer_client, preview["id"], preview["preview_hash"])
    assert saved.status_code == 200, saved.text
    reopened = await composer_client.get(f"/api/v1/composed-papers/{preview['id']}")
    assert reopened.status_code == 200
    assert reopened.json()["conditions"]["grade"] == grade
    assert reopened.json()["conditions"]["subject"] == "english"
    assert reopened.json()["items"][0]["snapshot"] == preview["items"][0]["snapshot"]


async def test_english_handpicked_paper_preserves_order_and_never_substitutes(composer_client):
    from app.models import Paper, PaperQuestion
    from tests.conftest import TestSessionLocal

    choice = await seed_question(subject="english", grade="高二", stem="Which sentence is correct?")
    passage = await seed_question(
        subject="english", grade="高一", question_type="subjective", english_question_kind="reading_comprehension",
        stem="Passage C\nA visitor came to the museum.\n\n56. Who came?\nA. Ann\nB. A visitor\nC. Tom\nD. Mei"
             "\n57. Where did they go?\nA. Park  B. Museum  C. Pool  D. Store",
    )
    foreign = await seed_question(subject="math")
    async with TestSessionLocal() as db:
        paper = Paper(
            paper_title="高二英语", source_provider="local_upload", subject="english",
            stage="high_school", grade="高二", region="上海",
        )
        db.add(paper)
        await db.flush()
        for order, question_id in enumerate((choice, passage), 1):
            db.add(PaperQuestion(paper_id=paper.id, question_id=question_id, source_order=order))
        await db.commit()

    def request(*ids, grade="高二"):
        body = build_body(choice=1, subjective=1)
        body["conditions"].update(subject="english", grade=grade, question_ids=list(map(str, ids)))
        return body

    body = request(passage, choice)
    response = await generate(composer_client, body)
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    ordered = [str(passage), str(choice)]
    assert preview["items"][0]["snapshot"]["english_question_kind"] == "reading_comprehension"
    group = preview["items"][0]["snapshot"]["english_group"]
    assert group["passage"] == "Passage C\nA visitor came to the museum."
    assert preview["items"][0]["snapshot"]["english_reading_passage"] == "C"
    assert "english_reading_passage" not in preview["items"][1]["snapshot"]
    assert [item["number"] for item in group["items"]] == ["56", "57"]
    assert group["items"][1]["options"][1] == {"label": "B", "text": "Museum"}
    assert "english_question_kind" not in preview["items"][1]["snapshot"]
    assert preview["conditions"]["question_ids"] == ordered
    assert [item["source_question_id"] for item in preview["items"]] == ordered
    assert (await generate(composer_client, body)).json()["preview"]["id"] == preview["id"]
    body["conditions"]["question_ids"].reverse()
    assert (await generate(composer_client, body)).status_code == 409
    saved = await save(composer_client, preview["id"], preview["preview_hash"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["items"][0]["snapshot"]["english_question_kind"] == "reading_comprehension"
    assert saved.json()["items"][0]["snapshot"]["english_group"] == group
    assert saved.json()["items"][0]["snapshot"]["english_reading_passage"] == "C"
    reopened = await composer_client.get(f"/api/v1/composed-papers/{preview['id']}")
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["items"][0]["snapshot"]["english_reading_passage"] == "C"
    assert saved.json()["conditions"]["question_ids"] == ordered
    for invalid in (
        request(passage, foreign),
        request(passage, choice, grade="高一"),
        request(passage, uuid.uuid4()),
        request(passage, passage),
    ):
        response = await generate(composer_client, invalid)
        assert response.status_code in (400, 409, 422), response.text
        assert "preview" not in response.json()


@pytest.mark.parametrize("subject_code", ["english", "physics"])
@pytest.mark.parametrize("extra", [
    {"grade": None}, {"grade": "初三"}, {"difficulty": "estimated_easy"},
    {"question_ids": []}, {"question_ids": [str(uuid.uuid4()), str(uuid.uuid4())]},
    {"counts": {"choice": 0, "fill_blank": 0, "subjective": 0, "proof": 1}},
    {"knowledge_mode": "selected", "taxonomy_version_id": str(uuid.uuid4()), "knowledge_ids": ["math"]},
])
async def test_english_composer_rejects_unsupported_conditions(
    no_db_composer_client, subject_code: str, extra,
):
    body = build_body(choice=1)
    body["conditions"].update({"subject": subject_code, "grade": "高一"} | extra)
    assert (await generate(no_db_composer_client, body)).status_code == 422


async def test_physics_composer_auto_and_handpicked_preserve_units_and_isolate_subjects(
    composer_client: AsyncClient,
) -> None:
    from app.models import Paper, PaperQuestion
    from tests.conftest import TestSessionLocal

    options = await composer_client.get("/api/v1/paper-composer/options?subject=physics")
    assert options.status_code == 200, options.text
    assert options.json()["subject"] == "physics"
    assert set(options.json()["question_types"]) == {"choice", "fill_blank", "subjective"}
    assert options.json()["difficulty_options"] == ["any"]
    assert options.json()["taxonomies"] == []

    phy_exp = await seed_question(
        subject="physics",
        grade="高二",
        question_type="subjective",
        stem="五、测定电源电动势与内阻（共14分）\n(1) 测得 $U = 1.50\\,\\text{V}$，$R = 2.00\\,\\Omega$。",
    )
    phy_choice = await seed_question(
        subject="physics",
        grade="高二",
        question_type="choice",
        stem="关于磁场方向与洛伦兹力，下列说法正确的是（   ）",
    )
    eng_q = await seed_question(subject="english", grade="高二", question_type="subjective")
    other_grade_phy = await seed_question(subject="physics", grade="高一", question_type="subjective")

    async with TestSessionLocal() as db:
        for subj, grd, reg, qids in (
            ("physics", "高二", "上海浦东新区", (phy_exp, phy_choice)),
            ("english", "高二", "上海浦东新区", (eng_q,)),
            ("physics", "高一", "上海徐汇区", (other_grade_phy,)),
        ):
            paper = Paper(
                paper_title=f"{reg}{grd}{subj}卷",
                source_provider="local_upload",
                subject=subj,
                stage="high_school",
                grade=grd,
                region=reg,
            )
            db.add(paper)
            await db.flush()
            for idx, qid in enumerate(qids, 1):
                db.add(PaperQuestion(paper_id=paper.id, question_id=qid, source_order=idx))
        await db.commit()

    # 自动组卷：只选上海高二物理，不串入英语或高一物理
    auto_body = build_body(subjective=2)
    auto_body["conditions"].update(subject="physics", grade="高二")
    auto_res = await generate(composer_client, auto_body)
    assert auto_res.status_code == 200, auto_res.text
    assert auto_res.json()["result_status"] == "partial"
    assert [row["source_question_id"] for row in auto_res.json()["preview"]["items"]] == [str(phy_exp)]

    # 手选保序组卷并保存回读
    manual_body = build_body(choice=1, subjective=1)
    manual_body["conditions"].update(
        subject="physics",
        grade="高二",
        question_ids=[str(phy_exp), str(phy_choice)],
    )
    manual_res = await generate(composer_client, manual_body)
    assert manual_res.status_code == 200, manual_res.text
    preview = manual_res.json()["preview"]
    assert [row["source_question_id"] for row in preview["items"]] == [str(phy_exp), str(phy_choice)]
    saved = await save(composer_client, preview["id"], preview["preview_hash"])
    assert saved.status_code == 200, saved.text
    listed = await composer_client.get("/api/v1/composed-papers?subject=physics")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [preview["id"]]
    # 物理组卷拒绝混入英语题
    mixed_body = build_body(choice=1, subjective=1)
    mixed_body["conditions"].update(
        subject="physics",
        grade="高二",
        question_ids=[str(eng_q), str(phy_choice)],
    )
    assert (await generate(composer_client, mixed_body)).status_code in (400, 409, 422)


async def test_generate_complete_returns_private_preview(composer_client: AsyncClient) -> None:
    await seed_question()
    response = await generate(composer_client, build_body(choice=1))

    assert response.status_code == 200
    assert_private_cache(response)
    payload = response.json()
    assert payload["result_status"] == "complete"
    assert payload["preview"]["state"] == "preview"
    assert len(payload["preview"]["items"]) == 1
    assert payload["counts"]["choice"]["actual"] == 1
    assert payload["counts"]["choice"]["shortfall"] == 0


async def test_partial_generation_is_not_relaxed_and_can_be_saved(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    response = await generate(composer_client, build_body(choice=3))

    assert response.status_code == 200
    payload = response.json()
    assert payload["result_status"] == "partial"
    assert payload["counts"]["choice"]["requested"] == 3
    assert payload["counts"]["choice"]["actual"] == 1
    assert payload["counts"]["choice"]["shortfall"] == 2
    assert len(payload["preview"]["items"]) == 1

    saved = await save(
        composer_client, payload["preview"]["id"], payload["preview"]["preview_hash"]
    )
    assert saved.status_code == 200
    assert saved.json()["state"] == "saved"


async def test_empty_generation_has_no_paper_and_replays_same_receipt(
    composer_client: AsyncClient,
) -> None:
    body = build_body(choice=1)
    first = await generate(composer_client, body)

    assert first.status_code == 200
    payload = first.json()
    assert payload["result_status"] == "empty"
    assert payload["preview"] is None
    assert (await composer_state()).papers == 0

    second = await generate(composer_client, body)
    assert second.status_code == 200
    assert second.json() == payload
    state = await composer_state()
    assert state.papers == 0
    assert state.receipts == 1
    receipt = await fetch_receipt(USER_ID, uuid.UUID(body["request_key"]))
    assert receipt is not None and receipt["paper_id"] is None


async def test_same_request_key_with_different_payload_conflicts(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    await seed_question()
    body = build_body(choice=1)
    assert (await generate(composer_client, body)).status_code == 200

    conflicting = build_body(choice=2)
    conflicting["request_key"] = body["request_key"]
    response = await generate(composer_client, conflicting)

    assert response.status_code == 409
    assert error_code(response) == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda body: body["conditions"]["counts"].update(choice=True), id="bool"),
        pytest.param(lambda body: body["conditions"]["counts"].update(choice=1.5), id="float"),
        pytest.param(
            lambda body: body["conditions"]["counts"].update(
                choice=0, fill_blank=0, subjective=0, proof=0
            ),
            id="total-zero",
        ),
        pytest.param(
            lambda body: body["conditions"]["counts"].update(choice=200, fill_blank=1),
            id="total-too-large",
        ),
        pytest.param(
            lambda body: body["conditions"]["counts"].update(choice=-1), id="negative"
        ),
        pytest.param(
            lambda body: body["conditions"].update(difficulty="easy"), id="difficulty"
        ),
        pytest.param(
            lambda body: body["conditions"].update(owner_id=str(USER_ID)), id="extra-condition"
        ),
        pytest.param(lambda body: body.update(actor=str(USER_ID)), id="extra-top-level"),
    ],
)
async def test_strict_generate_input_is_rejected(
    no_db_composer_client: AsyncClient, mutate
) -> None:
    body = build_body(choice=1)
    mutate(body)

    response = await generate(no_db_composer_client, body)

    assert response.status_code == 422
    assert "detail" in response.json()


# --- 身份 -----------------------------------------------------------------


async def test_identity_projects_only_verified_identity(
    no_db_composer_client: AsyncClient,
) -> None:
    response = await no_db_composer_client.get("/api/v1/paper-composer/identity")

    assert response.status_code == 200
    assert_private_cache(response)
    payload = response.json()
    assert set(payload) == {"user_id", "role"}
    assert payload["user_id"] == str(USER_ID)
    assert payload["role"] == "user"

    with acting_as(ADMIN_USER_ID, UserRole.admin):
        admin = await no_db_composer_client.get("/api/v1/paper-composer/identity")
    assert admin.status_code == 200
    assert admin.json() == {"user_id": str(ADMIN_USER_ID), "role": "admin"}


async def test_anonymous_and_bad_signature_are_401(
    no_db_composer_client: AsyncClient, no_db_real_jwt: None
) -> None:
    anonymous = await no_db_composer_client.get("/api/v1/paper-composer/identity")
    assert anonymous.status_code == 401
    assert error_code(anonymous) == "INVALID_TOKEN"

    generated = await generate(no_db_composer_client, build_body(choice=1))
    assert generated.status_code == 401

    bad_token = token_for(USER_ID, secret="wrong-secret-0123456789abcdef0123456789")
    bad = await no_db_composer_client.get(
        "/api/v1/paper-composer/identity", headers=auth_headers(bad_token)
    )
    assert bad.status_code == 401
    assert error_code(bad) == "INVALID_TOKEN"

    good_token = token_for(USER_ID)
    good = await no_db_composer_client.get(
        "/api/v1/paper-composer/identity", headers=auth_headers(good_token)
    )
    assert good.status_code == 200
    assert good.json()["user_id"] == str(USER_ID)


async def test_admin_has_no_bypass_on_private_papers(
    composer_client: AsyncClient,
) -> None:
    await seed_two_source_question(root=settings.STORAGE_ROOT)
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]
    item_id = paper["items"][0]["id"]
    figure_id = next(iter(figure_ids(paper)["stem"]))

    with acting_as(ADMIN_USER_ID, UserRole.admin):
        detail = await composer_client.get(
            f"/api/v1/paper-composer/previews/{paper['id']}"
        )
        saved = await save(composer_client, paper["id"], paper["preview_hash"])
        figure = await composer_client.get(
            f"/api/v1/paper-composer/previews/{paper['id']}"
            f"/items/{item_id}/figures/{figure_id}"
        )

    for response in (detail, saved, figure):
        assert response.status_code == 404
        assert error_code(response) == "RESOURCE_NOT_FOUND"


# --- 保存 -----------------------------------------------------------------


async def test_save_replay_returns_same_paper_and_single_audit(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]

    first = await save(composer_client, paper["id"], paper["preview_hash"])
    second = await save(composer_client, paper["id"], paper["preview_hash"])

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["state"] == "saved"
    assert first.json()["title"] == TITLE

    audits = [row for row in await fetch_audits(paper["id"]) if row["action"] == "saved"]
    assert len(audits) == 1
    assert set(audits[0]["summary"]) == {"preview_hash", "counts"}


async def test_save_with_different_title_conflicts_without_rename(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]
    assert (
        await save(composer_client, paper["id"], paper["preview_hash"])
    ).status_code == 200

    response = await save(
        composer_client, paper["id"], paper["preview_hash"], title="另一个标题"
    )

    assert response.status_code == 409
    assert error_code(response) == "IDEMPOTENCY_CONFLICT"
    row = await fetch_paper(paper["id"])
    assert row is not None and row["title"] == TITLE


async def test_preview_detail_returns_frozen_snapshot(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]

    response = await composer_client.get(f"/api/v1/paper-composer/previews/{paper['id']}")

    assert response.status_code == 200
    assert_private_cache(response)
    payload = response.json()
    assert payload["state"] == "preview"
    assert payload["items"][0]["snapshot"] == paper["items"][0]["snapshot"]


# --- 列表与状态隔离 -------------------------------------------------------


async def test_list_defaults_to_twenty_and_only_own_saved(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    saved_ids = []
    for _ in range(3):
        saved_ids.append((await _saved_paper(composer_client))["id"])
    preview = (await generate(composer_client, build_body(choice=1))).json()["preview"]

    base = now()
    for offset, paper_id in enumerate(saved_ids):
        await set_saved_at(paper_id, base - timedelta(minutes=offset))

    response = await composer_client.get("/api/v1/composed-papers")

    assert response.status_code == 200
    assert_private_cache(response)
    payload = response.json()
    assert payload["total"] == 3
    assert payload["page"] == 1
    assert payload["page_size"] == 20
    assert [item["id"] for item in payload["items"]] == saved_ids
    assert all(item["state"] == "saved" for item in payload["items"])
    assert preview["id"] not in {item["id"] for item in payload["items"]}

    with acting_as(OTHER_USER_ID, UserRole.user):
        other = await composer_client.get("/api/v1/composed-papers")
    assert other.status_code == 200
    assert other.json()["total"] == 0
    assert other.json()["items"] == []


@pytest.mark.parametrize("query", ["page=0", "page_size=0", "page_size=101"])
async def test_list_rejects_out_of_range_pagination(
    no_db_composer_client: AsyncClient, query: str
) -> None:
    response = await no_db_composer_client.get(f"/api/v1/composed-papers?{query}")
    assert response.status_code == 422


async def test_list_accepts_max_page_size(composer_client: AsyncClient) -> None:
    response = await composer_client.get("/api/v1/composed-papers?page_size=100")
    assert response.status_code == 200


async def test_detail_and_figures_respect_declared_state(
    composer_client: AsyncClient,
) -> None:
    seeded = await seed_two_source_question(root=settings.STORAGE_ROOT)
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]
    item_id = paper["items"][0]["id"]
    stem_id = figure_ids(paper)["stem"][0]

    # 预览卷不能被当作 saved 详情读取。
    assert (
        await composer_client.get(f"/api/v1/composed-papers/{paper['id']}")
    ).status_code == 404
    preview_figure = await composer_client.get(
        f"/api/v1/paper-composer/previews/{paper['id']}"
        f"/items/{item_id}/figures/{stem_id}"
    )
    assert preview_figure.status_code == 200
    assert preview_figure.content == seeded.png_by_role["stem"]

    assert (
        await save(composer_client, paper["id"], paper["preview_hash"])
    ).status_code == 200

    # 保存后 preview 入口不再命中，saved 入口正常。
    assert (
        await composer_client.get(f"/api/v1/paper-composer/previews/{paper['id']}")
    ).status_code == 404
    saved_detail = await composer_client.get(f"/api/v1/composed-papers/{paper['id']}")
    assert saved_detail.status_code == 200
    assert saved_detail.json()["state"] == "saved"
    assert (
        await composer_client.get(
            f"/api/v1/paper-composer/previews/{paper['id']}"
            f"/items/{item_id}/figures/{stem_id}"
        )
    ).status_code == 404


async def test_other_user_and_unknown_ids_are_404_everywhere(
    composer_client: AsyncClient,
) -> None:
    await seed_two_source_question(root=settings.STORAGE_ROOT)
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]
    item_id = paper["items"][0]["id"]
    figure_id = figure_ids(paper)["stem"][0]

    with acting_as(OTHER_USER_ID, UserRole.user):
        detail = await composer_client.get(
            f"/api/v1/paper-composer/previews/{paper['id']}"
        )
        save_attempt = await save(composer_client, paper["id"], paper["preview_hash"])
        figure = await composer_client.get(
            f"/api/v1/paper-composer/previews/{paper['id']}"
            f"/items/{item_id}/figures/{figure_id}"
        )

    unknown = uuid.uuid4()
    missing = await composer_client.get(
        f"/api/v1/paper-composer/previews/{unknown}"
    )

    for response in (detail, save_attempt, figure, missing):
        assert response.status_code == 404
        assert error_code(response) == "RESOURCE_NOT_FOUND"


async def test_item_and_figure_cannot_be_stitched_from_another_paper(
    composer_client: AsyncClient,
) -> None:
    await seed_two_source_question(root=settings.STORAGE_ROOT)
    first = (await generate(composer_client, build_body(choice=1))).json()["preview"]
    second = (await generate(composer_client, build_body(choice=1))).json()["preview"]
    first_item = first["items"][0]["id"]
    second_item = second["items"][0]["id"]
    first_figure = figure_ids(first)["stem"][0]
    second_figure = figure_ids(second)["stem"][0]

    foreign_item = await composer_client.get(
        f"/api/v1/paper-composer/previews/{first['id']}"
        f"/items/{second_item}/figures/{first_figure}"
    )
    foreign_figure = await composer_client.get(
        f"/api/v1/paper-composer/previews/{first['id']}"
        f"/items/{first_item}/figures/{second_figure}"
    )

    assert foreign_item.status_code == 404
    assert foreign_figure.status_code == 404
    assert error_code(foreign_item) == error_code(foreign_figure) == "RESOURCE_NOT_FOUND"


# --- 图片与过期 -----------------------------------------------------------


async def test_saved_figures_keep_real_bytes_and_survive_source_deletion(
    composer_client: AsyncClient,
) -> None:
    seeded = await seed_two_source_question(root=settings.STORAGE_ROOT)
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]
    item_id = paper["items"][0]["id"]
    figures = figure_ids(paper)
    assert set(figures) == {"stem", "solution"}

    saved = (await save(composer_client, paper["id"], paper["preview_hash"])).json()

    for role, ids in figures.items():
        response = await composer_client.get(
            f"/api/v1/composed-papers/{paper['id']}"
            f"/items/{item_id}/figures/{ids[0]}"
        )
        assert response.status_code == 200
        assert response.headers.get("content-type", "").startswith("image/png")
        assert_private_cache(response)
        assert response.headers.get("x-content-type-options") == "nosniff"
        assert response.content == seeded.png_by_role[role]
        assert response.content.startswith(b"\x89PNG\r\n\x1a\n")

    await delete_source_question(seeded.question_id)

    after = (await composer_client.get(
        f"/api/v1/composed-papers/{paper['id']}"
    )).json()
    assert after["state"] == "saved"
    assert after["items"][0]["snapshot"] == saved["items"][0]["snapshot"]
    assert after["items"][0]["source_available"] is False
    for role, ids in figures.items():
        response = await composer_client.get(
            f"/api/v1/composed-papers/{paper['id']}"
            f"/items/{item_id}/figures/{ids[0]}"
        )
        assert response.status_code == 200
        assert response.content == seeded.png_by_role[role]


async def test_expired_preview_is_409_and_absent_from_list(
    composer_client: AsyncClient,
) -> None:
    await seed_question()
    generated = (await generate(composer_client, build_body(choice=1))).json()
    paper = generated["preview"]
    await mark_paper_expired(paper["id"])

    detail = await composer_client.get(
        f"/api/v1/paper-composer/previews/{paper['id']}"
    )
    save_attempt = await save(composer_client, paper["id"], paper["preview_hash"])
    listing = await composer_client.get("/api/v1/composed-papers")

    assert detail.status_code == 409
    assert error_code(detail) == "SNAPSHOT_EXPIRED"
    assert save_attempt.status_code == 409
    assert error_code(save_attempt) == "SNAPSHOT_EXPIRED"
    assert listing.json()["total"] == 0


# --- Options --------------------------------------------------------------


async def test_options_publishes_only_math_high_school_knowledge(
    composer_client: AsyncClient,
) -> None:
    older = await seed_catalog(
        published_at=now() - timedelta(days=2),
        entries=[
            {"stable_id": "kp-old", "course_scope": "hs_required", "sort_order": 0},
        ],
    )
    valid = await seed_catalog(
        published_at=now(),
        course_scopes=("hs_required", "hs_required_plus_selective"),
        entries=[
            {"stable_id": "kp-required", "course_scope": "hs_required", "sort_order": 0},
            {
                "stable_id": "kp-plus",
                "course_scope": "hs_required_plus_selective",
                "sort_order": 1,
            },
            {
                "stable_id": "kp-tool",
                "course_scope": "tool_prerequisite",
                "sort_order": 2,
            },
            {
                "stable_id": "method-1",
                "category": "method",
                "course_scope": "hs_required",
                "sort_order": 3,
            },
            {
                "stable_id": "pitfall-1",
                "category": "pitfall",
                "course_scope": "hs_required",
                "sort_order": 4,
            },
        ],
    )
    await seed_catalog(status="draft", entries=[{"stable_id": "kp-draft"}])
    await seed_catalog(subject="physics", entries=[{"stable_id": "kp-physics"}])
    await seed_catalog(course_scopes=("college",), entries=[{"stable_id": "kp-college"}])
    await seed_catalog(
        course_scopes=("hs_required", "college"), entries=[{"stable_id": "kp-mixed"}]
    )
    await seed_catalog(course_scopes=(), entries=[{"stable_id": "kp-empty-scope"}])
    await seed_catalog(
        content_hash="not-a-sha", entries=[{"stable_id": "kp-bad-hash"}]
    )
    await seed_catalog(
        content_hash="z" * 64, entries=[{"stable_id": "kp-nonhex-hash"}]
    )

    response = await composer_client.get("/api/v1/paper-composer/options")

    assert response.status_code == 200
    assert_private_cache(response)
    payload = response.json()
    assert payload["subject"] == "math"
    assert payload["stage"] == "high_school"
    assert payload["question_types"] == [
        "choice",
        "fill_blank",
        "subjective",
        "proof",
    ]
    assert payload["limits"] == {
        "per_type_min": 0,
        "per_type_max": 200,
        "total_min": 1,
        "total_max": 200,
    }
    assert payload["difficulty_options"] == [
        "any",
        "estimated_easy",
        "estimated_medium",
        "estimated_hard",
    ]
    assert payload["scales"] == []

    taxonomies = payload["taxonomies"]
    assert [tree["taxonomy"]["version_id"] for tree in taxonomies] == [
        str(valid),
        str(older),
    ]

    primary = taxonomies[0]
    assert set(primary["taxonomy"]) == {
        "version_id",
        "version_key",
        "title",
        "content_hash",
        "course_scopes",
        "entry_count",
        "status",
        "published_at",
    }
    assert primary["taxonomy"]["entry_count"] == 5
    assert primary["taxonomy"]["status"] == "published"
    assert primary["taxonomy"]["course_scopes"] == [
        "hs_required",
        "hs_required_plus_selective",
    ]

    entries = primary["entries"]
    assert [entry["stable_id"] for entry in entries] == [
        "kp-required",
        "kp-plus",
        "kp-tool",
    ]
    assert {entry["category"] for entry in entries} == {"knowledge"}
    assert {entry["course_scope"] for entry in entries} == {
        "hs_required",
        "hs_required_plus_selective",
        "tool_prerequisite",
    }
    assert set(entries[0]) == {
        "stable_id",
        "name",
        "category",
        "parent_stable_id",
        "course_scope",
        "aliases",
        "description",
    }


async def test_options_without_catalogs_is_still_available(
    composer_client: AsyncClient,
) -> None:
    response = await composer_client.get("/api/v1/paper-composer/options")

    assert response.status_code == 200
    payload = response.json()
    assert payload["taxonomies"] == []
    assert payload["subject"] == "math"
    assert payload["question_types"] == [
        "choice",
        "fill_blank",
        "subjective",
        "proof",
    ]


async def test_options_requires_identity(
    no_db_composer_client: AsyncClient, no_db_real_jwt: None
) -> None:
    response = await no_db_composer_client.get("/api/v1/paper-composer/options")

    assert response.status_code == 401
    assert error_code(response) == "INVALID_TOKEN"
