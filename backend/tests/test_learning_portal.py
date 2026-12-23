"""学生端：登录码、会话失效、本人作业隔离与多图上传，以及与教师端的边界。"""

import base64
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pymupdf
import pytest
import pytest_asyncio

from app.auth.identity import decode_identity
from app.database import get_async_session
from app.services import learning_grading, learning_vision
from app.student_portal.main import app as portal
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal, _make_session_override
from tests.test_learning_api import ROOT, STUDENT, create
from tests.test_learning_grading import ITEM
from tests.test_learning_grading_api import upload as teacher_upload

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables")]
API = "/api/v1/student"
WRITE = {"X-Student-Portal": "1"}


@pytest.fixture
def recognized(monkeypatch):
    calls = []

    async def recognize(pages, questions):
        calls.append((len(pages), questions))
        return [ITEM]

    monkeypatch.setattr(learning_grading, "AsyncSessionLocal", TestSessionLocal)
    monkeypatch.setattr(learning_vision, "analyze_sheet", recognize)
    return calls


@pytest_asyncio.fixture
async def portal_session(db_session):
    portal.dependency_overrides[get_async_session] = _make_session_override(db_session)
    yield
    portal.dependency_overrides.clear()


def student_client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=portal), base_url="https://portal.test")


def photo(width: int = 60) -> str:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, 40), False)
    pixmap.clear_with(230)
    return base64.b64encode(pixmap.tobytes("jpeg")).decode()


def work(**changes) -> dict:
    return {"request_id": str(uuid4()), "kind": "homework", "work_date": "2026-12-22",
            "title": "函数作业", "images": [photo(), photo(80)], **changes}


async def sign_in(client: AsyncClient, code: str):
    return await client.post(f"{API}/session", json={"code": code}, headers=WRITE)


async def test_student_uploads_homework_and_teacher_sees_it(client, portal_session, recognized):
    student = await create(client, ROOT, STUDENT)
    assert student["access_enabled"] is False
    path = f"{ROOT}/{student['id']}"
    code = (await client.post(f"{path}/access-code")).json()["code"]
    assert (await client.get(path)).json()["student"]["access_enabled"] is True

    async with student_client() as phone:
        assert (await phone.get(f"{API}/me")).status_code == 401
        # 输入时可小写、省略分隔符，O/I/L 按 Crockford 规则归一。
        login = await sign_in(phone, code.replace("-", "").lower())
        assert login.status_code == 200 and login.json() == {"name": "小林"}
        cookie = login.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict", "path=/api/v1/student"))
        assert "no-store" in login.headers["cache-control"]

        body = work()
        assert (await phone.post(f"{API}/works", json=body)).status_code == 403
        created = await phone.post(f"{API}/works", json=body, headers=WRITE)
        assert created.status_code == 202 and created.json()["status"] == "processing"
        assert recognized == [(2, [])]
        # 同一提交编号重放不重复识别；换图则冲突。
        assert (await phone.post(f"{API}/works", json=body, headers=WRITE)).json()["id"] == created.json()["id"]
        swapped = {**body, "images": [photo(90)]}
        assert (await phone.post(f"{API}/works", json=swapped, headers=WRITE)).status_code == 409

        listed, = (await phone.get(f"{API}/works")).json()
        assert listed["status"] == "ready" and listed["kind"] == "homework" and listed["title"] == "函数作业"
        detail = (await phone.get(f"{API}/works/{listed['id']}")).json()
        item, = detail["items"]
        assert item["status"] == "correct" and item["reference"] == "1/2"
        assert not {"key", "page", "source", "reference_source"} & item.keys()

    run, = (await client.get(f"{path}/gradings")).json()
    assert (run["work_kind"], run["work_date"], run["work_title"]) == ("homework", "2026-12-22", "函数作业")
    assert recognized == [(2, [])]


async def test_regenerate_or_revoke_code_ends_sessions(client, portal_session, recognized):
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    first = (await client.post(f"{path}/access-code")).json()["code"]
    async with student_client() as phone:
        login = await sign_in(phone, first)
        token = login.cookies["student_session"]
        # 学生令牌由独立密钥签名，教师端不能把它当作身份。
        with pytest.raises(BusinessError):
            decode_identity(token)
        assert (await phone.get(f"{API}/me")).status_code == 200

        second = (await client.post(f"{path}/access-code")).json()["code"]
        assert (await phone.get(f"{API}/me")).status_code == 401
        assert (await sign_in(phone, first)).status_code == 401
        assert (await sign_in(phone, second)).status_code == 200

        assert (await client.delete(f"{path}/access-code")).status_code == 204
        assert (await phone.get(f"{API}/works")).status_code == 401
        assert (await sign_in(phone, second)).status_code == 401
        assert (await client.get(path)).json()["student"]["access_enabled"] is False


async def test_students_only_see_their_own_uploads(client, portal_session, recognized):
    first = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    second = f"{ROOT}/{(await create(client, ROOT, {**STUDENT, 'name': '小周'}))['id']}"
    # 教师上传的答卷不出现在学生端。
    assert (await client.post(f"{first}/gradings", **teacher_upload())).status_code == 202
    codes = [(await client.post(f"{path}/access-code")).json()["code"] for path in (first, second)]

    async with student_client() as one, student_client() as other:
        await sign_in(one, codes[0])
        await sign_in(other, codes[1])
        assert (await one.get(f"{API}/works")).json() == []
        created = await other.post(f"{API}/works", json=work(kind="test", title=None), headers=WRITE)
        assert created.json()["kind"] == "test" and created.json()["title"] is None
        assert (await one.get(f"{API}/works/{created.json()['id']}")).status_code == 404
        assert len((await other.get(f"{API}/works")).json()) == 1


async def test_portal_rejects_bad_input_and_exposes_no_teacher_routes(client, portal_session, recognized):
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    code = (await client.post(f"{path}/access-code")).json()["code"]
    async with student_client() as phone:
        assert (await sign_in(phone, "0000-0000-00")).status_code == 401
        assert (await sign_in(phone, "short")).status_code == 401
        await sign_in(phone, code)
        for bad in (work(images=[]), work(kind="exam"), work(work_date="2026/12/22"),
                    work(images=["bm90IGFuIGltYWdl"]), work(images=["***"])):
            response = await phone.post(f"{API}/works", json=bad, headers=WRITE)
            assert response.status_code in (400, 415), response.text
            assert "bm90" not in response.text
        for teacher_route in ("/api/v1/learning/students", "/api/v1/auth/session", "/api/v1/health"):
            assert (await phone.get(teacher_route)).status_code == 404
        page = await phone.get("/")
        assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert (await phone.delete(f"{API}/session", headers=WRITE)).status_code == 204
    assert recognized == []
