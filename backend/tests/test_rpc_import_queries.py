"""两条只读 R 的适配层单测：无数据库、无 socket、无 grpc server、无后台任务。

只覆盖本块新增的投影/参数/会话边界；真实 SQL、可见性与身份由隔离容器里的 IT 验证。
"""

import asyncio
from datetime import datetime, timezone
from uuid import UUID

import pytest
from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc import imports, server
from app.rpc.codec import job_from_wire
from app.utils.errors import BusinessError, ErrorCode

BATCH = UUID("60000000-0000-0000-0000-000000000001")
PAPER = UUID("70000000-0000-0000-0000-000000000001")
JOB = UUID("50000000-0000-0000-0000-000000000001")
IDENTITY = object()
PROJECTION = {
    "id": JOB,
    "batch_id": BATCH,
    "paper_id": PAPER,
    "paper_title": "RPC 只读甲",
    "source": "local_upload",
    "status": "succeeded",
    "stage": "embedding",
    "progress": 1.0,
    "error_code": None,
    "created_at": datetime(2026, 2, 1, tzinfo=timezone.utc),
    "started_at": datetime(2026, 2, 1, 0, 1, tzinfo=timezone.utc),
    "finished_at": datetime(2026, 2, 1, 0, 2, tzinfo=timezone.utc),
    "retry_count": 0,
    "cancel_requested": False,
    "stage_states": {},
    "recognition_mode": None,
    "pipeline_version": "legacy_markdown",
    "review_mode": "manual",
    "source_edition": None,
    "recognition_evaluation": False,
}
WIRE_ROUND_TRIP = dict(
    PROJECTION,
    id=str(JOB),
    batch_id=str(BATCH),
    paper_id=str(PAPER),
    created_at="2026-02-01T00:00:00+00:00",
    started_at="2026-02-01T00:01:00+00:00",
    finished_at="2026-02-01T00:02:00+00:00",
)


def test_list_parameters_defaults_and_filters():
    """校验列表参数的默认值与过滤条件解析。"""
    assert imports.list_parameters(pb.ListImportJobsRequest()) == {
        "page": 1, "page_size": 20, "status": None, "source": None, "title": None}
    assert imports.list_parameters(
        pb.ListImportJobsRequest(page=2, page_size=100, status="failed",
                                 source="local_upload", title="只读")
    ) == {"page": 2, "page_size": 100, "status": "failed", "source": "local_upload", "title": "只读"}
    # 显式空串与显式 0 必须按 presence 区分：0 是非法值，空串只是空过滤。
    assert imports.list_parameters(pb.ListImportJobsRequest(title=""))["title"] == ""


@pytest.mark.parametrize("payload", [
    pb.ListImportJobsRequest(page=0), pb.ListImportJobsRequest(page=-1),
    pb.ListImportJobsRequest(page_size=0), pb.ListImportJobsRequest(page_size=101),
])
def test_list_parameters_reject_out_of_range(payload):
    """校验越界的列表参数被拒绝为 VALIDATION_ERROR。"""
    with pytest.raises(BusinessError) as error:
        imports.list_parameters(payload)
    assert error.value.code is ErrorCode.VALIDATION_ERROR
    assert error.value.message == "Invalid import query"


def test_list_jobs_projects_the_real_query_result(monkeypatch):
    """校验列表查询按真实查询结果投影为 RPC 响应。"""
    async def fake(db, *, identity, status, source, title, page, page_size):
        assert (identity, status, source, title, page, page_size) == (
            IDENTITY, "failed", None, None, 1, 20)
        return {"items": [PROJECTION, dict(PROJECTION, id=UUID(int=2))], "total": 2}

    monkeypatch.setattr(imports.queries, "list_import_jobs", fake)
    response = asyncio.run(imports.list_jobs(
        None, identity=IDENTITY, request=pb.ListImportJobsRequest(status="failed")))
    assert response.total == 2 and response.page == 1 and response.page_size == 20
    assert response.items.values[0].HasField("error_code")
    assert response.items.values[0].error_code.null_value == 0
    assert job_from_wire(response.items.values[0]) == WIRE_ROUND_TRIP
    assert job_from_wire(response.items.values[1])["id"] == str(UUID(int=2))


def test_list_jobs_fails_closed_when_the_response_exceeds_two_mib(monkeypatch):
    # 每个 item 约 250 KiB：单条合法，累计超过 2 MiB 时必须整条拒绝。
    """校验响应超过 2 MiB 时按失败关闭处理。"""
    heavy = dict(PROJECTION, stage_states={"pad": "x" * 250000})

    async def fake(db, **kwargs):
        return {"items": [heavy] * 9, "total": 9}

    monkeypatch.setattr(imports.queries, "list_import_jobs", fake)
    with pytest.raises(ValueError) as error:
        asyncio.run(imports.list_jobs(None, identity=IDENTITY, request=pb.ListImportJobsRequest()))
    assert "RPC_RESPONSE_LIMIT" in str(error.value)


def test_get_job_rejects_an_invalid_job_id():
    """校验非法 job_id 被拒绝为 VALIDATION_ERROR。"""
    with pytest.raises(BusinessError) as error:
        asyncio.run(imports.get_job(None, identity=IDENTITY, request=pb.JobKey(job_id="not-a-uuid")))
    assert error.value.code is ErrorCode.VALIDATION_ERROR
    assert error.value.message == "Invalid job_id"


def test_get_job_delegates_with_the_parsed_uuid_and_identity(monkeypatch):
    """校验 get_job 用解析后的 UUID 与身份委派查询。"""
    seen = {}

    async def fake(db, job_id, *, identity):
        seen.update(db=db, job_id=job_id, identity=identity)
        return PROJECTION

    monkeypatch.setattr(imports.queries, "get_import_job", fake)
    view = asyncio.run(imports.get_job(None, identity=IDENTITY, request=pb.JobKey(job_id=str(JOB))))
    assert seen == {"db": None, "job_id": JOB, "identity": IDENTITY}
    assert view.id == str(JOB)
    assert view.finished_at.value.ToDatetime(tzinfo=timezone.utc) == PROJECTION["finished_at"]


def test_read_session_is_read_only_and_never_commits(monkeypatch):
    """校验只读会话设置为 READ ONLY 且从不提交。"""
    events = []

    class Session:
        async def execute(self, statement):
            events.append(str(statement))

        async def commit(self):  # pragma: no cover - 出现即失败
            events.append("commit")

    class Factory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return Session()

        async def __aexit__(self, *info):
            return False

    import app.database as database

    monkeypatch.setattr(database, "AsyncSessionLocal", Factory())

    async def run():
        async with server.read_session() as session:
            assert session is not None

    asyncio.run(run())
    assert events == ["SET TRANSACTION READ ONLY"]
    assert "commit" not in events
