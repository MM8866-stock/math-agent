# ruff: noqa: F401, F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""Task 5：私有参考批次 HTTP 契约（真实路由、真实 JWT、父对象图片授权）。

只通过公开 HTTP 入口断言可观察行为；不导入路由模块，也不 mock service。
数据库是 ``questionbank_test``；每个请求使用独立 RR 会话（见 support 夹具）。
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from app.config import settings
from app.models import (
    ComposerResource,
    DifficultyReferenceLabel,
    File,
    ProcessingArtifact,
)
from tests.committed_support import (
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal, USER_ID
from tests.difficulty_reference_api_support import (
    ADMIN_USER_ID,
    OTHER_USER_ID,
    REFERENCE_PREFIX,
    TEST_JWT_SECRET,
    auth_headers,
    create_body,
    error_code,
    label_body,
    real_reference_jwt,
    token_for,
)
from tests.paper_composer_support import (
    composer_state,
    question_spec,
    question_state,
    real_png,
    seed_question_with_figures,
    seed_questions,
    sha256_hex,
)

CREATE = f"{REFERENCE_PREFIX}/sets"


class _UnexpectedDbSession:
    """纯 HTTP 校验/鉴权夹具的数据库哨兵：一旦发生任何数据库调用立即断言失败。"""

    def __getattr__(self, name: str):
        raise AssertionError(f"纯 HTTP 校验用例不应访问数据库: {name}")


@pytest_asyncio.fixture
async def reference_client(
    committed_case: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """本模块 DB 夹具改用 committed_case（N+1 独占清理），复用原支架实现。"""
    from tests import difficulty_reference_api_support

    generator = difficulty_reference_api_support.reference_client.__wrapped__(
        committed_case, tmp_path, monkeypatch
    )
    client_instance = await anext(generator)
    try:
        yield client_instance
    finally:
        await generator.aclose()


@pytest_asyncio.fixture
async def no_db_reference_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """仅测真实 JWT 验签与 Pydantic 422 校验的 HTTP 客户端，不触发数据库连接与清表。"""
    from app.api.dependencies import get_current_identity
    from app.database import get_async_session
    from app.main import app
    from app.services.difficulty_calibration.session import get_reference_session

    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    saved_overrides = dict(app.dependency_overrides)

    async def reject_session():
        yield _UnexpectedDbSession()

    app.dependency_overrides.pop(get_current_identity, None)
    app.dependency_overrides[get_reference_session] = reject_session
    app.dependency_overrides[get_async_session] = reject_session

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved_overrides)

RESULT_KEYS = {
    "result_status",
    "requested_count",
    "available_count",
    "actual_count",
    "shortfall_count",
    "reference_set",
}
SUMMARY_KEYS = {
    "id",
    "course_scope",
    "purpose",
    "sampling_version",
    "content_hash",
    "requested_count",
    "available_count",
    "actual_count",
    "shortfall_count",
    "created_at",
    "coverage",
}
COVERAGE_KEYS = {
    "axis",
    "candidate_strata_count",
    "covered_strata_count",
    "uncovered_strata_count",
    "unknown_candidate_count",
    "unknown_sample_count",
}
AXES = ["question_type", "knowledge", "figures", "multipart", "source", "raw_score"]
LIST_KEYS = {"items", "total", "page", "page_size"}
DETAIL_KEYS = {"reference_set", "progress", "entries"}
PROGRESS_KEYS = {
    "total",
    "reviewed",
    "unreviewed",
    "usable_development",
    "review_required",
}
ENTRY_KEYS = {"id", "position", "question", "latest_label", "label_version"}
QUESTION_KEYS = {
    "question_type",
    "course_scope",
    "stem_text",
    "options",
    "answer_text",
    "analysis_text",
    "solution_text",
    "key_point_text",
    "notes_text",
    "formulas",
    "figures",
}
OPTION_KEYS = {"label", "text"}
FIGURE_KEYS = {"artifact_id", "path", "role", "option_label"}
LABEL_KEYS = {
    "id",
    "version",
    "phase",
    "grade",
    "reason",
    "contaminated",
    "content_error",
    "solution_conflict",
    "exclusion_reasons",
    "disposition",
    "created_at",
}
LABEL_RESULT_KEYS = {"set_id", "entry_id", "content_hash", "label", "progress"}

FORBIDDEN_KEYS = {
    "source_question_id",
    "source_available",
    "difficulty_score",
    "difficulty_label",
    "source_title",
    "source_url",
    "provider",
    "snapshot_id",
    "storage_key",
    "metadata",
    "sources",
    "content_provenance",
    "matching_basis",
}


def _headers(user_id: uuid.UUID = USER_ID, role: str = "user") -> dict[str, str]:
    return auth_headers(token_for(user_id, role))


def _assert_summary(summary: dict[str, Any], *, scope: str = "hs_required") -> None:
    assert set(summary) == SUMMARY_KEYS
    assert summary["course_scope"] == scope
    assert summary["purpose"] == "development"
    assert summary["sampling_version"] == "reference-v1"
    assert len(summary["content_hash"]) == 64
    assert summary["content_hash"] == summary["content_hash"].lower()
    assert 1 <= summary["actual_count"] <= 20
    assert [row["axis"] for row in summary["coverage"]] == AXES
    for row in summary["coverage"]:
        assert set(row) == COVERAGE_KEYS
        assert (
            row["covered_strata_count"] + row["uncovered_strata_count"]
            == row["candidate_strata_count"]
        )
        assert row["unknown_sample_count"] <= row["unknown_candidate_count"]


def _assert_progress(progress: dict[str, Any]) -> None:
    assert set(progress) == PROGRESS_KEYS
    assert progress["reviewed"] + progress["unreviewed"] == progress["total"]
    assert (
        progress["usable_development"] + progress["review_required"]
        == progress["reviewed"]
    )


def _assert_label(label: dict[str, Any]) -> None:
    assert set(label) == LABEL_KEYS
    assert label["phase"] == "blind"
    expected = [
        name
        for name, present in (
            ("uncertain", label["grade"] == "uncertain"),
            ("contaminated", label["contaminated"]),
            ("content_error", label["content_error"]),
            ("solution_conflict", label["solution_conflict"]),
        )
        if present
    ]
    assert label["exclusion_reasons"] == expected
    assert label["disposition"] == (
        "review_required" if expected else "usable_development"
    )


def _assert_question(question: dict[str, Any], *, scope: str = "hs_required") -> None:
    assert set(question) == QUESTION_KEYS
    assert question["course_scope"] == scope
    for option in question["options"]:
        assert set(option) == OPTION_KEYS
    for figure in question["figures"]:
        assert set(figure) == FIGURE_KEYS
        assert figure["path"].startswith("题图 ")


def _walk(value: Any) -> list[tuple[str, Any]]:
    """Flatten every mapping key and scalar so a whitelist can be checked recursively."""

    found: list[tuple[str, Any]] = []
    if isinstance(value, dict):
        for key, child in value.items():
            found.append((key, child))
            found.extend(_walk(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_walk(child))
    return found


def _assert_private_json(response, *, forbidden: set[str] = FORBIDDEN_KEYS) -> None:
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    keys = {key for key, _ in _walk(body)}
    assert not (keys & forbidden), sorted(keys & forbidden)
    assert "LEAK_" not in response.text
    return body


def _assert_detail(detail: dict[str, Any], *, scope: str = "hs_required") -> None:
    assert set(detail) == DETAIL_KEYS
    _assert_summary(detail["reference_set"], scope=scope)
    _assert_progress(detail["progress"])
    entries = detail["entries"]
    assert [row["position"] for row in entries] == list(range(1, len(entries) + 1))
    assert len({row["id"] for row in entries}) == len(entries)
    assert detail["progress"]["total"] == len(entries)
    for row in entries:
        assert set(row) == ENTRY_KEYS
        _assert_question(row["question"], scope=scope)
        assert row["label_version"] == (
            0 if row["latest_label"] is None else row["latest_label"]["version"]
        )
        if row["latest_label"] is not None:
            _assert_label(row["latest_label"])


async def _create(client: AsyncClient, key: uuid.UUID, *, scope: str = "hs_required"):
    return await client.post(CREATE, headers=_headers(), json=create_body(key, scope))


async def _detail(client: AsyncClient, set_id: str, *, headers=None):
    return await client.get(
        f"{CREATE}/{set_id}", headers=headers or _headers()
    )


@pytest.mark.asyncio
async def test_empty_create_keeps_stable_receipt_and_private_headers(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    key = uuid.uuid4()
    first = await _create(reference_client, key)
    body = _assert_private_json(first)
    assert set(body) == RESULT_KEYS
    assert body["result_status"] == "empty"
    assert body["reference_set"] is None
    assert (
        body["requested_count"],
        body["available_count"],
        body["actual_count"],
        body["shortfall_count"],
    ) == (20, 0, 0, 20)

    replay = await _create(reference_client, key)
    assert replay.status_code == 200
    assert replay.json() == body

    other = await _create(reference_client, uuid.uuid4())
    assert other.json() == body

    listed = await reference_client.get(CREATE, headers=_headers())
    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "private, no-store"
    assert listed.json() == {"items": [], "total": 0, "page": 1, "page_size": 20}

    missing = await _detail(reference_client, str(uuid.uuid4()))
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_partial_create_and_detail_expose_only_blind_whitelist(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions(
        [
            question_spec(
                "choice",
                stem=f"已知 a={index}，求 a+1。",
                difficulty_score=99,
                content_provenance={"provider": "LEAK_PROVIDER"},
            )
            for index in range(7)
        ]
    )

    created = await _create(reference_client, uuid.uuid4())
    body = _assert_private_json(created)
    assert body["result_status"] == "partial"
    assert (body["available_count"], body["actual_count"], body["shortfall_count"]) == (
        7,
        7,
        13,
    )
    summary = body["reference_set"]
    _assert_summary(summary)
    assert summary["actual_count"] == 7
    assert summary["coverage"][0]["candidate_strata_count"] == 1
    assert summary["coverage"][0]["covered_strata_count"] == 1

    detail_response = await _detail(reference_client, summary["id"])
    detail = _assert_private_json(detail_response)
    _assert_detail(detail)
    assert detail["progress"] == {
        "total": 7,
        "reviewed": 0,
        "unreviewed": 7,
        "usable_development": 0,
        "review_required": 0,
    }
    assert detail["reference_set"]["id"] == summary["id"]
    assert all(row["question"]["stem_text"] for row in detail["entries"])

    listed = await reference_client.get(CREATE, headers=_headers())
    page = listed.json()
    assert set(page) == LIST_KEYS
    assert page["total"] == 1
    assert page["items"][0]["id"] == summary["id"]


@pytest.mark.asyncio
async def test_list_paginates_and_rejects_out_of_range_page(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions(
        [question_spec("fill_blank", stem=f"填空 {index}：1+{index}=") for index in range(3)]
    )
    ids = []
    for _ in range(3):
        response = await _create(reference_client, uuid.uuid4())
        assert response.status_code == 200
        ids.append(response.json()["reference_set"]["id"])

    first = await reference_client.get(
        CREATE, headers=_headers(), params={"page": 1, "page_size": 2}
    )
    assert first.status_code == 200
    page = first.json()
    assert page["total"] == 3
    assert page["page"] == 1 and page["page_size"] == 2
    assert len(page["items"]) == 2
    assert {row["id"] for row in page["items"]} <= set(ids)

    second = await reference_client.get(
        CREATE, headers=_headers(), params={"page": 2, "page_size": 2}
    )
    assert len(second.json()["items"]) == 1
    third = await reference_client.get(
        CREATE, headers=_headers(), params={"page": 3, "page_size": 2}
    )
    assert third.json()["items"] == []

    for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}):
        rejected = await reference_client.get(CREATE, headers=_headers(), params=params)
        assert rejected.status_code == 422


@pytest.mark.asyncio
async def test_owner_scope_includes_admin_self_but_never_other_owner(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions([question_spec("subjective", stem="证明：1+1=2。")])
    created = await _create(reference_client, uuid.uuid4())
    assert created.status_code == 200
    set_id = created.json()["reference_set"]["id"]

    for user_id, role in ((OTHER_USER_ID, "user"), (ADMIN_USER_ID, "admin")):
        denied = await _detail(
            reference_client, set_id, headers=_headers(user_id, role)
        )
        assert denied.status_code == 404
        assert error_code(denied) == "RESOURCE_NOT_FOUND"

    foreign_list = await reference_client.get(
        CREATE, headers=_headers(OTHER_USER_ID)
    )
    assert foreign_list.json()["total"] == 0

    admin_headers = _headers(ADMIN_USER_ID, "admin")
    admin_created = await reference_client.post(
        CREATE, headers=admin_headers, json=create_body(uuid.uuid4())
    )
    assert admin_created.status_code == 200
    admin_set = admin_created.json()["reference_set"]["id"]
    assert (await _detail(reference_client, admin_set, headers=admin_headers)).status_code == 200
    assert (await _detail(reference_client, admin_set)).status_code == 404


@pytest.mark.asyncio
async def test_missing_bad_or_expired_jwt_is_401(
    no_db_reference_client: AsyncClient,
) -> None:
    key = uuid.uuid4()
    for headers in (
        {},
        {"Authorization": "Bearer not-a-jwt"},
        auth_headers(token_for(USER_ID, secret="wrong-test-secret-0123456789")),
        auth_headers(token_for(USER_ID, expires_in=timedelta(hours=-1))),
    ):
        response = await no_db_reference_client.post(
            CREATE, headers=headers, json=create_body(key)
        )
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_create_rejects_unknown_fields_and_bad_scope_422(
    no_db_reference_client: AsyncClient,
) -> None:
    key = uuid.uuid4()
    for payload in (
        {**create_body(key), "seed": "0" * 64},
        {**create_body(key), "owner_id": str(USER_ID)},
        {**create_body(key), "requested_count": 20},
        {**create_body(key), "purpose": "development"},
        {"request_key": str(key), "course_scope": "tool_prerequisite"},
        {"request_key": "not-a-uuid", "course_scope": "hs_required"},
        {"course_scope": "hs_required"},
        {},
    ):
        response = await no_db_reference_client.post(CREATE, headers=_headers(), json=payload)
        assert response.status_code == 422, payload


@pytest.mark.asyncio
async def test_same_key_same_payload_replays_and_different_payload_conflicts(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions([question_spec("proof", stem="证明：2+2=4。")])
    key = uuid.uuid4()
    first = await _create(reference_client, key)
    assert first.status_code == 200
    replay = await _create(reference_client, key)
    assert replay.status_code == 200
    assert replay.json() == first.json()

    conflict = await _create(reference_client, key, scope="hs_required_plus_selective")
    assert conflict.status_code == 409
    assert error_code(conflict) == "IDEMPOTENCY_CONFLICT"


@pytest.mark.asyncio
async def test_unknown_or_malformed_set_is_404_or_422(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    unknown = await _detail(reference_client, str(uuid.uuid4()))
    assert unknown.status_code == 404
    assert error_code(unknown) == "RESOURCE_NOT_FOUND"

    malformed = await reference_client.get(
        f"{CREATE}/not-a-uuid", headers=_headers()
    )
    assert malformed.status_code == 422


@pytest.mark.asyncio
async def test_label_receipt_replay_and_version_conflict(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions([question_spec("choice", stem="已知 x=2，求 2x。")])
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    detail = (await _detail(reference_client, set_id)).json()
    entry = detail["entries"][0]

    key = uuid.uuid4()
    first = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            key,
            entry["id"],
            created["reference_set"]["content_hash"],
            grade="hard",
            reason="  步骤完整  ",
        ),
    )
    body = _assert_private_json(first)
    assert set(body) == LABEL_RESULT_KEYS
    assert body["set_id"] == set_id
    assert body["entry_id"] == entry["id"]
    assert body["content_hash"] == created["reference_set"]["content_hash"]
    assert body["label"]["version"] == 1
    assert body["label"]["reason"] == "步骤完整"
    assert body["label"]["grade"] == "hard"
    assert body["label"]["disposition"] == "usable_development"
    _assert_label(body["label"])
    _assert_progress(body["progress"])
    assert body["progress"] == {
        "total": 1,
        "reviewed": 1,
        "unreviewed": 0,
        "usable_development": 1,
        "review_required": 0,
    }

    replay = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            key,
            entry["id"],
            created["reference_set"]["content_hash"],
            grade="hard",
            reason="  步骤完整  ",
        ),
    )
    assert replay.status_code == 200
    assert replay.json() == body

    stale = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            uuid.uuid4(), entry["id"], created["reference_set"]["content_hash"],
            expected_version=0,
        ),
    )
    assert stale.status_code == 409
    assert error_code(stale) == "VERSION_CONFLICT"

    revised = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            uuid.uuid4(), entry["id"], created["reference_set"]["content_hash"],
            expected_version=1, grade="medium", reason="复核后修正",
        ),
    )
    assert revised.status_code == 200
    assert revised.json()["label"]["version"] == 2
    assert revised.json()["progress"]["reviewed"] == 1

    after = (await _detail(reference_client, set_id)).json()
    assert after["entries"][0]["label_version"] == 2
    assert after["entries"][0]["latest_label"]["version"] == 2
    assert after["entries"][0]["position"] == 1
    assert after["progress"]["reviewed"] == 1
    assert [row["position"] for row in after["entries"]] == [1]

    async with TestSessionLocal() as db:
        count = await db.scalar(
            select(func.count()).select_from(DifficultyReferenceLabel)
        )
    assert count == 2


@pytest.mark.asyncio
async def test_label_input_is_strictly_validated_422(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions([question_spec("choice", stem="已知 y=3，求 y+1。")])
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    content_hash = created["reference_set"]["content_hash"]
    entry_id = (await _detail(reference_client, set_id)).json()["entries"][0]["id"]

    base = label_body(uuid.uuid4(), entry_id, content_hash)
    variants = [
        {key: value for key, value in base.items() if key != "contaminated"},
        {**base, "contaminated": "false"},
        {**base, "content_error": 1},
        {**base, "expected_version": -1},
        {**base, "content_hash": content_hash.upper()},
        {**base, "content_hash": "0" * 63},
        {**base, "reason": "x" * 601},
        {**base, "reason": 42},
        {**base, "grade": "easy "},
        {**base, "phase": "blind"},
        {**base, "owner_id": str(USER_ID)},
    ]
    for payload in variants:
        response = await reference_client.post(
            f"{CREATE}/{set_id}/labels", headers=_headers(), json=payload
        )
        assert response.status_code == 422, payload


@pytest.mark.asyncio
async def test_uncertain_and_flags_map_to_review_required(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions([question_spec("proof", stem="证明：3+3=6。")])
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    content_hash = created["reference_set"]["content_hash"]
    entry_id = (await _detail(reference_client, set_id)).json()["entries"][0]["id"]

    uncertain = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            uuid.uuid4(), entry_id, content_hash, grade="uncertain", reason="无法判断"
        ),
    )
    assert uncertain.status_code == 200
    body = uncertain.json()
    assert body["label"]["exclusion_reasons"] == ["uncertain"]
    assert body["label"]["disposition"] == "review_required"
    assert body["progress"]["review_required"] == 1
    assert body["progress"]["usable_development"] == 0

    flagged = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            uuid.uuid4(), entry_id, content_hash,
            expected_version=1, grade="medium", contaminated=True, content_error=True,
        ),
    )
    assert flagged.status_code == 200
    label = flagged.json()["label"]
    assert label["exclusion_reasons"] == ["contaminated", "content_error"]
    assert label["disposition"] == "review_required"
    # Progress counts only the latest revision of each entry.
    assert flagged.json()["progress"] == {
        "total": 1,
        "reviewed": 1,
        "unreviewed": 0,
        "usable_development": 0,
        "review_required": 1,
    }


@pytest.mark.asyncio
async def test_label_on_unknown_entry_or_wrong_hash_is_rejected(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_questions([question_spec("choice", stem="已知 z=4，求 z-1。")])
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    content_hash = created["reference_set"]["content_hash"]
    entry_id = (await _detail(reference_client, set_id)).json()["entries"][0]["id"]

    unknown_entry = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(uuid.uuid4(), uuid.uuid4(), content_hash),
    )
    assert unknown_entry.status_code == 404

    wrong_hash = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(uuid.uuid4(), entry_id, "f" * 64),
    )
    assert wrong_hash.status_code == 409
    assert error_code(wrong_hash) == "VERSION_CONFLICT"

    foreign_set = await reference_client.post(
        f"{CREATE}/{uuid.uuid4()}/labels",
        headers=_headers(),
        json=label_body(uuid.uuid4(), entry_id, content_hash),
    )
    assert foreign_set.status_code == 404


@pytest.mark.asyncio
async def test_figure_stream_returns_exact_png_bytes_with_headers(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_question_with_figures(1, root=settings.STORAGE_ROOT)
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    detail = (await _detail(reference_client, set_id)).json()
    figure = detail["entries"][0]["question"]["figures"][0]

    async with TestSessionLocal() as db:
        resource = await db.get(ComposerResource, uuid.UUID(figure["artifact_id"]))
        assert resource is not None
        stored = (settings.STORAGE_ROOT / resource.storage_key).read_bytes()

    response = await reference_client.get(
        f"{CREATE}/{set_id}/entries/{detail['entries'][0]['id']}"
        f"/figures/{figure['artifact_id']}",
        headers=_headers(),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-length"] == str(resource.size_bytes)
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.content == stored
    assert sha256_hex(response.content) == resource.sha256
    assert len(response.content) == resource.size_bytes


@pytest.mark.asyncio
async def test_figure_requires_matching_parent_entry_and_snapshot_resource(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_question_with_figures(1, root=settings.STORAGE_ROOT)
    first = (await _create(reference_client, uuid.uuid4())).json()
    await seed_question_with_figures(1, root=settings.STORAGE_ROOT)
    second = (await _create(reference_client, uuid.uuid4())).json()
    first_id = first["reference_set"]["id"]
    second_id = second["reference_set"]["id"]
    first_entry = (await _detail(reference_client, first_id)).json()["entries"][0]
    second_entry = (await _detail(reference_client, second_id)).json()["entries"][0]
    first_figure = first_entry["question"]["figures"][0]["artifact_id"]
    second_figure = second_entry["question"]["figures"][0]["artifact_id"]

    async def fetch(set_id: str, entry_id: str, figure_id: str):
        return await reference_client.get(
            f"{CREATE}/{set_id}/entries/{entry_id}/figures/{figure_id}",
            headers=_headers(),
        )

    # 拼接父对象：另一批次的 entry、另一批次的 figure 都必须 404。
    assert (await fetch(first_id, second_entry["id"], first_figure)).status_code == 404
    assert (await fetch(second_id, first_entry["id"], second_figure)).status_code == 404
    assert (await fetch(first_id, first_entry["id"], second_figure)).status_code == 404
    assert (await fetch(second_id, second_entry["id"], first_figure)).status_code == 404
    assert (await fetch(first_id, first_entry["id"], str(uuid.uuid4()))).status_code == 404

    # 存在但未绑定到该快照的 ComposerResource 也不能读：用真实创建的 resource.id 请求。
    unreferenced_id = uuid.uuid4()
    async with TestSessionLocal() as db:
        db.add(
            ComposerResource(
                id=unreferenced_id,
                storage_key="composer/unreferenced.png",
                sha256="0" * 64,
                mime_type="image/png",
                size_bytes=1,
            )
        )
        await db.commit()
    unreferenced = await fetch(first_id, first_entry["id"], str(unreferenced_id))
    assert unreferenced.status_code == 404


@pytest.mark.asyncio
async def test_figure_read_rejects_non_private_storage_key_without_leaking(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_question_with_figures(1, root=settings.STORAGE_ROOT)
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    entry = (await _detail(reference_client, set_id)).json()["entries"][0]
    figure_id = uuid.UUID(entry["question"]["figures"][0]["artifact_id"])
    url = f"{CREATE}/{set_id}/entries/{entry['id']}/figures/{figure_id}"

    # 复制同一份合法 PNG 到私有命名空间之外；若产品只按 storage_key 直读，
    # 校验会全部通过并返回 200，从而暴露非 composer/<id>.<suffix> 路径。
    async with TestSessionLocal() as db:
        resource = await db.get(ComposerResource, figure_id)
        assert resource is not None
        private_key = resource.storage_key
        outside_key = "public/leak.png"
        source = settings.STORAGE_ROOT / private_key
        target = settings.STORAGE_ROOT / outside_key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        await db.execute(
            update(ComposerResource)
            .where(ComposerResource.id == figure_id)
            .values(storage_key=outside_key)
        )
        await db.commit()

    leaked = await reference_client.get(url, headers=_headers())
    assert leaked.status_code == 409
    assert error_code(leaked) == "VERSION_CONFLICT"
    assert leaked.content != target.read_bytes()

    # 路径穿越同样不能读：保持合法私有副本，仅把 key 换成 ../ 形式。
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposerResource)
            .where(ComposerResource.id == figure_id)
            .values(storage_key="composer/../public/leak.png")
        )
        await db.commit()
    traversal = await reference_client.get(url, headers=_headers())
    assert traversal.status_code == 409
    assert error_code(traversal) == "VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_figure_storage_tamper_is_415_and_byte_tamper_is_409(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    await seed_question_with_figures(1, root=settings.STORAGE_ROOT)
    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    entry = (await _detail(reference_client, set_id)).json()["entries"][0]
    figure_id = uuid.UUID(entry["question"]["figures"][0]["artifact_id"])
    url = f"{CREATE}/{set_id}/entries/{entry['id']}/figures/{figure_id}"

    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposerResource)
            .where(ComposerResource.id == figure_id)
            .values(mime_type="image/jpeg")
        )
        await db.commit()
    mismatched = await reference_client.get(url, headers=_headers())
    assert mismatched.status_code == 415
    assert error_code(mismatched) == "MIME_MISMATCH"

    async with TestSessionLocal() as db:
        resource = await db.get(ComposerResource, figure_id)
        await db.execute(
            update(ComposerResource)
            .where(ComposerResource.id == figure_id)
            .values(mime_type="image/png")
        )
        await db.commit()
    target = settings.STORAGE_ROOT / resource.storage_key
    target.write_bytes(real_png(width=2, height=2, color=(1, 2, 3)))
    tampered = await reference_client.get(url, headers=_headers())
    assert tampered.status_code == 409
    assert error_code(tampered) == "VERSION_CONFLICT"


@pytest.mark.usefixtures("no_outbound_model_calls")
@pytest.mark.asyncio
async def test_creation_and_labels_do_not_touch_sources_models_or_tasks(
    reference_client: AsyncClient, real_reference_jwt: None,
) -> None:
    question_id = await seed_question_with_figures(1, root=settings.STORAGE_ROOT)
    before_questions = await question_state([question_id])
    async with TestSessionLocal() as db:
        before_files = await db.scalar(select(func.count()).select_from(File))
        before_artifacts = await db.scalar(
            select(func.count()).select_from(ProcessingArtifact)
        )

    created = (await _create(reference_client, uuid.uuid4())).json()
    set_id = created["reference_set"]["id"]
    entry = (await _detail(reference_client, set_id)).json()["entries"][0]
    labeled = await reference_client.post(
        f"{CREATE}/{set_id}/labels",
        headers=_headers(),
        json=label_body(
            uuid.uuid4(), entry["id"], created["reference_set"]["content_hash"],
            grade="easy", reason="ok",
        ),
    )
    assert labeled.status_code == 200

    assert await question_state([question_id]) == before_questions
    async with TestSessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(File)) == before_files
        assert (
            await db.scalar(select(func.count()).select_from(ProcessingArtifact))
            == before_artifacts
        )
    state = await composer_state()
    assert state.papers == 0 and state.items == 0 and state.receipts == 0

    from tests.paper_composer_support import fetch_audits

    allowed = {
        "request_key",
        "input_hash",
        "set_id",
        "result_status",
        "requested_count",
        "available_count",
        "actual_count",
        "shortfall_count",
        "sampling_version",
        "counts",
        "entry_id",
        "version",
        "grade",
        "disposition",
        "contaminated",
        "content_error",
        "solution_conflict",
    }
    audits = await fetch_audits()
    assert audits
    for row in audits:
        assert row["entity_type"] in {
            "difficulty_reference_set",
            "difficulty_reference_label",
        }
        assert set(row["summary"]) <= allowed
        assert row["context"] == {}
        serialized = json.dumps(row["summary"], ensure_ascii=False)
        assert "LEAK_" not in serialized
        assert "步骤" not in serialized


def test_openapi_exposes_only_the_five_reference_routes() -> None:
    from app.main import app

    paths = {
        path
        for path in app.openapi()["paths"]
        if path.startswith(REFERENCE_PREFIX)
    }
    assert paths == {
        f"{REFERENCE_PREFIX}/sets",
        f"{REFERENCE_PREFIX}/sets/{{set_id}}",
        f"{REFERENCE_PREFIX}/sets/{{set_id}}/labels",
        f"{REFERENCE_PREFIX}/sets/{{set_id}}/entries/{{entry_id}}/figures/{{figure_id}}",
    }
    lowered = " ".join(paths)
    for absent in ("groups", "analyses", "publish", "freeze", "exclude"):
        assert absent not in lowered
