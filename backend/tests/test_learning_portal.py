"""学生端：登录码、会话失效、本人作业隔离、分张上传与提交，以及与教师端的边界。"""

from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pymupdf
import pytest
import pytest_asyncio

from app.auth.identity import decode_identity
from app.config import settings
from app.database import get_async_session
from app.services import learning_grading, learning_sheet_store, learning_vision
from app.student_portal.main import app as portal
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal, _make_session_override
from tests.test_learning_api import ROOT, STUDENT, create
from tests.test_learning_grading import ITEM
from tests.test_learning_grading_api import seed_catalog, upload as teacher_upload

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables")]
API = "/api/v1/student"
WRITE = {"X-Student-Portal": "1"}


@pytest_asyncio.fixture
async def portal_env(monkeypatch, tmp_path):
    """照片写入临时目录，模型与任务投递替换为记录调用。"""
    calls = {"recognize": [], "dispatch": []}

    async def recognize(pages, questions, catalog):
        calls["recognize"].append(len(pages))
        return [ITEM]

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(learning_grading, "AsyncSessionLocal", TestSessionLocal)
    monkeypatch.setattr(learning_vision, "analyze_sheet", recognize)
    monkeypatch.setattr(learning_grading, "dispatch", calls["dispatch"].append)
    await seed_catalog()
    return calls


@pytest_asyncio.fixture
async def portal_session(db_session):
    portal.dependency_overrides[get_async_session] = _make_session_override(db_session)
    yield
    portal.dependency_overrides.clear()


def student_client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=portal), base_url="https://portal.test")


def photo(width: int = 60) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, 40), False)
    pixmap.clear_with(230)
    return pixmap.tobytes("jpeg")


def draft(**changes) -> dict:
    return {"request_id": str(uuid4()), "kind": "homework", "work_date": "2026-12-22",
            "title": "函数作业", "page_count": 2, **changes}


async def sign_in(client: AsyncClient, code: str):
    return await client.post(f"{API}/session", json={"code": code}, headers=WRITE)


async def put_page(phone: AsyncClient, work_id: str, page: int, data: bytes | None = None):
    return await phone.put(f"{API}/works/{work_id}/pages/{page}", content=photo() if data is None else data,
                           headers={**WRITE, "Content-Type": "image/jpeg"})


async def upload_work(phone: AsyncClient, **changes) -> dict:
    body = draft(**changes)
    work = (await phone.post(f"{API}/works", json=body, headers=WRITE)).json()
    for page in range(1, body["page_count"] + 1):
        assert (await put_page(phone, work["id"], page)).status_code == 204
    submitted = await phone.post(f"{API}/works/{work['id']}/submit", headers=WRITE)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


async def student_with_code(client) -> tuple[str, str]:
    path = f"{ROOT}/{(await create(client, ROOT, STUDENT))['id']}"
    return path, (await client.post(f"{path}/access-code")).json()["code"]


async def test_staged_upload_waits_for_teacher(client, portal_session, portal_env, tmp_path):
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

        body = draft()
        assert (await phone.post(f"{API}/works", json=body)).status_code == 403
        created = await phone.post(f"{API}/works", json=body, headers=WRITE)
        assert created.status_code == 201 and created.json()["status"] == "uploading"
        work_id = created.json()["id"]
        # 断网后重放同一提交编号继续原草稿；换内容则冲突。
        assert (await phone.post(f"{API}/works", json=body, headers=WRITE)).json()["id"] == work_id
        changed = {**body, "page_count": 3}
        assert (await phone.post(f"{API}/works", json=changed, headers=WRITE)).status_code == 409

        assert (await put_page(phone, work_id, 1)).status_code == 204
        assert (await put_page(phone, work_id, 1, photo(80))).status_code == 204
        missing = await phone.post(f"{API}/works/{work_id}/submit", headers=WRITE)
        assert missing.status_code == 400 and "第 2 张" in missing.json()["error"]["message"]
        assert (await put_page(phone, work_id, 2)).status_code == 204
        submitted = await phone.post(f"{API}/works/{work_id}/submit", headers=WRITE)
        assert submitted.json()["status"] == "waiting"
        assert (await phone.post(f"{API}/works/{work_id}/submit", headers=WRITE)).json()["status"] == "waiting"
        assert (await put_page(phone, work_id, 1)).status_code == 400

        stored = learning_sheet_store.read_page(student["id"], work_id, 1)
        assert stored == photo(80)
        assert (tmp_path / "learning_sheets" / student["id"] / work_id / "2.jpg").stat().st_mode & 0o777 == 0o600
        image = await phone.get(f"{API}/works/{work_id}/pages/1")
        assert image.content == stored and image.headers["content-type"] == "image/jpeg"
        assert "no-store" in image.headers["cache-control"]

        listed, = (await phone.get(f"{API}/works")).json()
        assert (listed["status"], listed["kind"], listed["title"]) == ("waiting", "homework", "函数作业")
        detail = (await phone.get(f"{API}/works/{work_id}")).json()
        assert detail["items"] == [] and detail["photos"] is True
        learning_sheet_store.page_path(student["id"], work_id, 2).unlink()
        assert (await phone.get(f"{API}/works/{work_id}")).json()["photos"] is False

    run, = (await client.get(f"{path}/gradings")).json()
    assert (run["status"], run["work_kind"], run["work_date"]) == ("submitted", "homework", "2026-12-22")
    assert (await client.get("/api/v1/learning/pending-works")).json() == [{"student_id": student["id"], "count": 1}]
    assert portal_env == {"recognize": [], "dispatch": []}


async def test_regenerate_or_revoke_code_ends_sessions(client, portal_session, portal_env):
    path, first = await student_with_code(client)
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


async def test_students_only_see_their_own_uploads(client, portal_session, portal_env):
    first, first_code = await student_with_code(client)
    second = f"{ROOT}/{(await create(client, ROOT, {**STUDENT, 'name': '小周'}))['id']}"
    second_code = (await client.post(f"{second}/access-code")).json()["code"]
    # 教师上传的答卷不出现在学生端。
    assert (await client.post(f"{first}/gradings", **teacher_upload())).status_code == 202

    async with student_client() as one, student_client() as other:
        await sign_in(one, first_code)
        await sign_in(other, second_code)
        assert (await one.get(f"{API}/works")).json() == []
        work = await upload_work(other, kind="test", title=None)
        assert work["kind"] == "test" and work["title"] is None
        for path in (f"/works/{work['id']}", f"/works/{work['id']}/pages/1"):
            assert (await one.get(API + path)).status_code == 404
        assert (await put_page(one, work["id"], 1)).status_code == 404
        assert (await one.delete(f"{API}/works/{work['id']}", headers=WRITE)).status_code == 404
        assert len((await other.get(f"{API}/works")).json()) == 1


async def test_student_deletes_only_untouched_work(client, portal_session, portal_env, tmp_path):
    path, code = await student_with_code(client)
    async with student_client() as phone:
        await sign_in(phone, code)
        work = await upload_work(phone)
        run_dir = tmp_path / "learning_sheets" / path.rsplit("/", 1)[1] / work["id"]
        assert run_dir.is_dir()
        assert (await phone.delete(f"{API}/works/{work['id']}", headers=WRITE)).status_code == 204
        assert not run_dir.exists()

        queued = await upload_work(phone)
        assert (await client.post(f"{path}/gradings/{queued['id']}/grade", json={"version": 2})).status_code == 202
        refused = await phone.delete(f"{API}/works/{queued['id']}", headers=WRITE)
        assert refused.status_code == 400 and "老师已经开始处理" in refused.json()["error"]["message"]

        drafts = [await phone.post(f"{API}/works", json=draft(), headers=WRITE) for _ in range(6)]
        assert [response.status_code for response in drafts] == [201] * 5 + [409]


async def test_portal_rejects_bad_input_and_exposes_no_teacher_routes(client, portal_session, portal_env):
    _, code = await student_with_code(client)
    async with student_client() as phone:
        assert (await sign_in(phone, "0000-0000-00")).status_code == 401
        assert (await sign_in(phone, "short")).status_code == 401
        await sign_in(phone, code)
        for bad in (draft(page_count=0), draft(page_count=13), draft(kind="exam"), draft(work_date="2026/12/22")):
            assert (await phone.post(f"{API}/works", json=bad, headers=WRITE)).status_code == 422
        work = (await phone.post(f"{API}/works", json=draft(), headers=WRITE)).json()
        assert (await put_page(phone, work["id"], 3)).status_code == 400
        assert (await put_page(phone, work["id"], 13)).status_code == 422
        assert (await put_page(phone, work["id"], 1, b"\x89PNG\r\n\x1a\n")).status_code == 415
        assert (await put_page(phone, work["id"], 1, photo()[:-200])).status_code in (400, 415)
        assert (await put_page(phone, work["id"], 1, b"\xff\xd8\xff" + b"0" * (4 * 1024 * 1024))).status_code == 413
        for teacher_route in ("/api/v1/learning/students", "/api/v1/auth/session", "/api/v1/health"):
            assert (await phone.get(teacher_route)).status_code == 404
        page = await phone.get("/")
        assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert (await phone.delete(f"{API}/session", headers=WRITE)).status_code == 204
    assert portal_env["recognize"] == []
