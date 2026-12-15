"""模型用量查询接口：时间窗、排序分页、未知用量与未定价、明细截断与权限。"""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.models.import_batch import ImportBatch
from app.models.import_job import (
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
)
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.paper import Paper
from app.models.question_processing import QuestionProcessingRun
from app.services.settings import model_usage
from tests.committed_support import committed_case as _committed_case, committed_module_baseline  # noqa: F401
from tests.conftest import USER_ID
from tests.test_question_metadata_concurrency import make_question

MODEL = "global:usage-api-model"
SHANGHAI = timezone(timedelta(hours=8))
NOW = datetime(2026, 10, 4, 6, tzinfo=timezone.utc)
TODAY_START = NOW.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
SUMMARY_KEYS = {
    "calls", "priced_calls",
    "failed_calls",
    "unknown_usage_calls",
    "unpriced_calls",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cost_micros",
}
SERIES_KEYS = {"bucket", "calls", "input_tokens", "output_tokens", "cost_micros"}
PURPOSE_KEYS = {"purpose", "label", "calls", "priced_calls", "input_tokens", "output_tokens", "total_tokens", "cost_micros"}
MODEL_KEYS = {
    "rate",
    "provider_id",
    "provider_model_id",
    "provider_name",
    "model",
    "calls", "priced_calls",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cost_micros",
    "unknown_usage_calls",
    "unpriced_calls",
}
TASK_KEYS = {
    "task_id",
    "trace_id",
    "title",
    "task_exists",
    "task_kind",
    "status",
    "calls", "priced_calls",
    "failed_calls",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cost_micros",
    "unknown_usage_calls",
    "first_call_at",
    "last_call_at",
}
CALL_KEYS = {
    "cost_catalog_date",
    "cost_status",
    "label",
    "created_at",
    "purpose",
    "model",
    "status",
    "attempt_id",
    "logical_call_id",
    "trace_id",
    "attempt",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cost_micros",
    "fallback_reason",
}


@pytest.fixture(autouse=True)
def _clean_tables(committed_case, monkeypatch):
    """模块入口建立基线；自动夹具先于 client 和 db_session，确保两者退出后再清表。"""

    monkeypatch.setattr(model_usage, '_window_end', lambda now: now or NOW)
    yield


async def _seed_provider_model(db_session):
    """建一个服务商与模型条目，返回 (provider_id, model_row_id)。"""

    provider = ModelProvider(
        display_name=f"usage-api-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="http://127.0.0.1:3123/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    row = ModelProviderModel(
        provider_id=provider.id,
        model_id=MODEL,
        display_name=MODEL,
    )
    db_session.add(row)
    await db_session.commit()
    return provider.id, row.id


async def _seed_job(
    db_session, *, title: str, source_title: str | None = None, trace_id=None
):
    """建一个导入任务，返回任务 id。"""

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title=title,
        source_title=source_title,
        source_provider="local_upload",
        source_external_id=uuid.uuid4().hex,
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
        trace_id=trace_id,
    )
    db_session.add(job)
    await db_session.commit()
    return job.id


def _attempt(
    *,
    provider_id,
    task_id=None,
    created_at: datetime,
    input_tokens: int | None = 1000,
    output_tokens: int | None = 500,
    cost_micros: int | None = 3000,
    status: str = "succeeded",
    operation: str = "production_chat",
    purpose: str = "question_split",
    logical_call_id=None,
    model: str = MODEL,
    trace_id=None,
):
    return ModelCallAttempt(
        attempt_id=uuid.uuid4(),
        logical_call_id=logical_call_id or uuid.uuid4(),
        purpose=purpose,
        model=model,
        operation=operation,
        status=status,
        duration_ms=7,
        usage_estimated=input_tokens is None,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        token_usage=None if input_tokens is None else input_tokens + output_tokens,
        cost_micros=cost_micros,
        provider_id=provider_id,
        task_id=task_id,
        trace_id=trace_id,
        created_at=created_at,
    )


async def _add(db_session, attempts):
    db_session.add_all(attempts)
    await db_session.commit()
    return attempts


async def _summary(client, **params):
    response = await client.get("/api/v1/settings/model-usage/summary", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def _tasks(client, **params):
    response = await client.get("/api/v1/settings/model-usage/tasks", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def test_summary_uses_shanghai_days_and_fills_empty_buckets(client, db_session):
    """时间窗按北京自然日切分：北京凌晨属于今天，昨天深夜不属于今天。"""

    provider_id, _ = await _seed_provider_model(db_session)
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                created_at=(TODAY_START + timedelta(hours=1)).astimezone(timezone.utc),
                input_tokens=1000,
                output_tokens=500,
                cost_micros=3000,
            ),
            _attempt(
                provider_id=provider_id,
                created_at=(TODAY_START - timedelta(minutes=30)).astimezone(timezone.utc),
            ),
            _attempt(
                provider_id=provider_id,
                created_at=(TODAY_START - timedelta(days=2)).astimezone(timezone.utc),
            ),
            _attempt(
                provider_id=provider_id,
                created_at=(TODAY_START - timedelta(days=40)).astimezone(timezone.utc),
            ),
            _attempt(
                provider_id=provider_id,
                created_at=(TODAY_START - timedelta(days=70)).astimezone(timezone.utc),
            ),
        ],
    )

    today = await _summary(client, window="today")
    assert today["summary"]["calls"] == 1
    assert today["summary"]["input_tokens"] == 1000
    assert today["summary"]["total_tokens"] == 1500
    assert today["summary"]["cost_micros"] == 3000
    assert [item["bucket"] for item in today["series"]] == [
        TODAY_START.strftime("%Y-%m-%d")
    ]
    assert today["window_start"] == TODAY_START.isoformat()
    assert today["series_granularity"] == "day"

    week = await _summary(client, window="7d")
    assert week["summary"]["calls"] == 3
    assert len(week["series"]) == 7
    assert week["series"][0]["bucket"] == (TODAY_START - timedelta(days=6)).strftime(
        "%Y-%m-%d"
    )
    assert week["window_start"] == (TODAY_START - timedelta(days=6)).isoformat()

    everything = await _summary(client, window="all")
    assert everything["summary"]["calls"] == 5
    assert everything["series_granularity"] == "month"
    assert len(everything["series"]) >= 3
    assert everything["window_start"] == (TODAY_START - timedelta(days=70)).isoformat()
    assert set(everything["summary"]) == SUMMARY_KEYS | {"task_count"}
    assert set(everything["series"][0]) == SERIES_KEYS


async def test_summary_groups_by_purpose_and_model_with_counts(client, db_session):
    """按用途与按模型分组；未知用量与未定价调用分别计数。"""

    provider_id, model_row_id = await _seed_provider_model(db_session)
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                created_at=NOW - timedelta(hours=1),
                purpose="question_split",
            ),
            _attempt(
                provider_id=provider_id,
                created_at=NOW - timedelta(hours=2),
                input_tokens=None,
                output_tokens=None,
                cost_micros=None,
                purpose="question_layout",
            ),
            _attempt(
                provider_id=provider_id,
                created_at=NOW - timedelta(hours=3),
                cost_micros=None,
                status="upstream_http_5xx",
                purpose="question_extract_vision",
            ),
        ],
    )
    body = await _summary(client, window="today")
    assert body["summary"]["calls"] == 3
    assert body["summary"]["failed_calls"] == 1
    assert body["summary"]["unknown_usage_calls"] == 1
    assert body["summary"]["unpriced_calls"] == 1
    assert body["summary"]["priced_calls"] == 1
    assert body["summary"]["cost_micros"] == 3000

    purposes = {item["purpose"]: item for item in body["by_purpose"]}
    assert set(purposes) == {
        "question_split",
        "question_layout",
        "question_extract_vision",
    }
    assert set(purposes["question_split"]) == PURPOSE_KEYS
    assert {item["label"] for item in body["by_purpose"]} == {
        "切题模型",
        "题目定位模型",
        "主识别模型（视觉）",
    }

    assert len(body["by_model"]) == 1
    model_item = body["by_model"][0]
    assert set(model_item) == MODEL_KEYS
    assert model_item["provider_model_id"] == str(model_row_id)
    assert model_item["model"] == MODEL
    assert model_item["calls"] == 3
    assert model_item["unpriced_calls"] == 1
    assert model_item["unknown_usage_calls"] == 1


async def test_unpriced_model_reports_no_prices(client, db_session):
    """模型未定价时单价为空、未定价调用计数正确。"""

    provider_id, _ = await _seed_provider_model(db_session)
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                created_at=NOW - timedelta(hours=1),
                cost_micros=None,
            )
        ],
    )
    body = await _summary(client, window="today")
    assert body["summary"]["unpriced_calls"] == 1
    # 未定价时费用留空，界面才能显示「未定价」而不是 0 元。
    assert body["summary"]["cost_micros"] is None
    assert body["by_model"][0]["cost_micros"] is None


async def test_tasks_sorting_and_pagination_cover_every_task_once(client, db_session):
    """三种排序都能稳定排序；分页不重不漏，page_size 上限 100。"""

    provider_id, _ = await _seed_provider_model(db_session)
    cheap = await _seed_job(db_session, title="低用量任务")
    rich = await _seed_job(db_session, title="高用量任务")
    middle = await _seed_job(db_session, title="中等任务")
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                task_id=cheap,
                created_at=NOW - timedelta(hours=1),
                input_tokens=10,
                output_tokens=0,
                cost_micros=10,
            ),
            _attempt(
                provider_id=provider_id,
                task_id=rich,
                created_at=NOW - timedelta(hours=2),
                input_tokens=1000,
                output_tokens=0,
                cost_micros=1000,
            ),
            _attempt(
                provider_id=provider_id,
                task_id=middle,
                created_at=NOW - timedelta(hours=3),
                input_tokens=100,
                output_tokens=0,
                cost_micros=100,
            ),
        ],
    )

    recent = await _tasks(client, window="7d", sort="recent")
    assert recent["total"] == 3
    assert [item["task_id"] for item in recent["items"]] == [str(cheap), str(rich), str(middle)]
    assert set(recent["items"][0]) == TASK_KEYS
    assert recent["items"][0]["title"] == "低用量任务"
    assert recent["items"][0]["task_exists"] is True
    assert recent["items"][0]["status"] == "succeeded"

    tokens = await _tasks(client, window="7d", sort="tokens")
    assert [item["total_tokens"] for item in tokens["items"]] == [1000, 100, 10]

    cost = await _tasks(client, window="7d", sort="cost")
    assert [item["cost_micros"] for item in cost["items"]] == [1000, 100, 10]

    first = await _tasks(client, window="7d", sort="recent", page=1, page_size=2)
    second = await _tasks(client, window="7d", sort="recent", page=2, page_size=2)
    assert first["total"] == second["total"] == 3
    assert len(first["items"]) == 2 and len(second["items"]) == 1
    assert {item["task_id"] for item in first["items"]} & {
        item["task_id"] for item in second["items"]
    } == set()

    oversized = await client.get(
        "/api/v1/settings/model-usage/tasks",
        params={"window": "7d", "page_size": 101},
    )
    assert oversized.status_code == 422
    invalid_window = await client.get(
        "/api/v1/settings/model-usage/summary", params={"window": "1y"}
    )
    assert invalid_window.status_code == 422


async def test_all_window_sees_old_tasks_and_deleted_tasks_keep_usage(client, db_session):
    """「全部」能看到 40 天前的任务；任务被删后用量仍在、task_exists 为假。"""

    provider_id, _ = await _seed_provider_model(db_session)
    old_job = await _seed_job(db_session, title="四十天前的任务")
    deleted_task_id = uuid.uuid4()
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                task_id=old_job,
                created_at=(TODAY_START - timedelta(days=40)).astimezone(timezone.utc),
            ),
            _attempt(
                provider_id=provider_id,
                task_id=deleted_task_id,
                created_at=NOW - timedelta(hours=1),
            ),
        ],
    )
    recent = await _tasks(client, window="7d")
    assert [item["task_id"] for item in recent["items"]] == [str(deleted_task_id)]
    everything = await _tasks(client, window="all", sort="recent")
    assert {item["task_id"] for item in everything["items"]} == {
        str(old_job),
        str(deleted_task_id),
    }
    deleted = next(
        item for item in everything["items"] if item["task_id"] == str(deleted_task_id)
    )
    assert deleted["task_exists"] is False
    assert deleted["title"] == "已删除的任务"
    assert deleted["calls"] == 1
    assert deleted["total_tokens"] == 1500

    detail = await client.get(f"/api/v1/settings/model-usage/tasks/{deleted_task_id}")
    assert detail.status_code == 200
    assert detail.json()["task"]["task_exists"] is False
    assert detail.json()["task"]["calls"] == 1


async def test_empty_database_returns_empty_structure(client, db_session):
    """空库返回零值与空列表，不报错。"""

    summary = await _summary(client, window="7d")
    assert summary["summary"] == {
        **{key: 0 for key in SUMMARY_KEYS - {"cost_micros"}},
        "cost_micros": None,
        "task_count": 0,
    }
    assert len(summary["series"]) == 7
    assert all(item["calls"] == 0 for item in summary["series"])
    assert summary["by_purpose"] == []
    assert summary["by_model"] == []
    tasks = await _tasks(client, window="all")
    assert tasks == {
        "window": "all",
        "include_tests": False,
        "sort": "recent",
        "page": 1,
        "page_size": 20,
        "total": 0,
        "items": [],
    }
    detail = await client.get(f"/api/v1/settings/model-usage/tasks/{uuid.uuid4()}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["task"]["task_exists"] is False
    assert body["task"]["title"] == "已删除的任务"
    assert body["calls"] == []
    assert body["by_purpose"] == []
    assert body["truncated"] is False


async def test_include_tests_adds_a_connection_test_group(client, db_session):
    """默认不含连接测试；勾选后单独成组，状态仍用稳定枚举。"""

    provider_id, _ = await _seed_provider_model(db_session)
    await _add(
        db_session,
        [
            _attempt(provider_id=provider_id, created_at=NOW - timedelta(hours=1)),
            _attempt(
                provider_id=provider_id,
                created_at=NOW - timedelta(hours=2),
                operation="provider_test",
                purpose="llm_analyzer",
                status="upstream_http_5xx",
                cost_micros=None,
            ),
        ],
    )
    default = await _summary(client, window="today")
    assert default["summary"]["calls"] == 1
    with_tests = await _summary(client, window="today", include_tests=True)
    assert with_tests["summary"]["calls"] == 2
    purposes = {item["purpose"] for item in with_tests["by_purpose"]}
    assert purposes == {"question_split", "tests"}


async def test_task_detail_orders_calls_and_numbers_retries(client, db_session):
    """明细按时间正序，同一逻辑调用的重试给出第几次尝试，状态是稳定枚举。"""

    provider_id, _ = await _seed_provider_model(db_session)
    job_id = await _seed_job(db_session, title="重试任务")
    logical_call_id = uuid.uuid4()
    base = NOW - timedelta(hours=2)
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                task_id=job_id,
                created_at=base,
                logical_call_id=logical_call_id,
                status="upstream_http_5xx",
                input_tokens=None,
                output_tokens=None,
                cost_micros=None,
            ),
            _attempt(
                provider_id=provider_id,
                task_id=job_id,
                created_at=base + timedelta(seconds=5),
                logical_call_id=logical_call_id,
                status="succeeded",
            ),
            _attempt(
                provider_id=provider_id,
                task_id=job_id,
                created_at=base + timedelta(seconds=10),
                purpose="question_layout",
                status="upstream_timeout",
                input_tokens=None,
                output_tokens=None,
                cost_micros=None,
            ),
        ],
    )
    body = (
        await client.get(f"/api/v1/settings/model-usage/tasks/{job_id}")
    ).json()
    assert body["task"]["task_exists"] is True
    assert body["task"]["title"] == "重试任务"
    assert body["truncated"] is False
    assert body["task"]["calls"] == 3
    assert body["task"]["failed_calls"] == 2
    assert set(body["task"]) == TASK_KEYS
    assert [call["attempt"] for call in body["calls"]] == [1, 2, 1]
    assert [call["status"] for call in body["calls"]] == [
        "upstream_error",
        "succeeded",
        "timeout",
    ]
    assert set(body["calls"][0]) == CALL_KEYS
    assert body["calls"][0]["input_tokens"] is None
    purposes = {item["purpose"]: item["calls"] for item in body["by_purpose"]}
    assert purposes == {"question_split": 2, "question_layout": 1}
    assert {item["label"] for item in body["by_purpose"]} == {"切题模型", "题目定位模型"}
    assert {call["label"] for call in body["calls"]} == {"切题模型", "题目定位模型"}
    serialized = json.dumps(body)
    assert "prompt" not in serialized
    assert "operation" not in serialized
    assert "binding_id" not in serialized


async def test_task_detail_truncates_beyond_the_row_limit(
    client, db_session, monkeypatch
):
    """明细超过上限时截断并显式标记，不静默丢数据。"""

    monkeypatch.setattr(model_usage, "DETAIL_ROW_LIMIT", 2)
    provider_id, _ = await _seed_provider_model(db_session)
    job_id = await _seed_job(db_session, title="超长任务")
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                task_id=job_id,
                created_at=NOW - timedelta(minutes=offset),
            )
            for offset in (1, 2, 3)
        ],
    )
    body = (
        await client.get(f"/api/v1/settings/model-usage/tasks/{job_id}")
    ).json()
    assert body["truncated"] is True
    assert len(body["calls"]) == 2
    assert body["task"]["calls"] == 3


async def test_usage_endpoints_require_admin(client, db_session):
    """所有用量接口都只对管理员开放。"""

    from app.main import app

    job_id = await _seed_job(db_session, title="权限任务")
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.uuid4(), role=UserRole.user
    )
    for path in (
        "/api/v1/settings/model-usage/summary",
        "/api/v1/settings/model-usage/calls",
        "/api/v1/settings/model-usage/tasks",
        f"/api/v1/settings/model-usage/tasks/{job_id}",
    ):
        response = await client.get(path)
        assert response.status_code == 403


async def test_task_and_call_rows_expose_trace_identifiers(client, db_session):
    """需求：任务与明细都输出 trace；任务行优先用持久化的 job trace。

    任务被删除或 job trace 为空时，回退到已存 attempt 的 trace，绝不新生成。
    """

    job_trace = "a" * 32
    attempt_trace = "b" * 32
    provider_id, _ = await _seed_provider_model(db_session)
    job_id = await _seed_job(db_session, title="带 trace 的任务", trace_id=job_trace)
    deleted_task_id = uuid.uuid4()
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                task_id=job_id,
                created_at=NOW - timedelta(minutes=5),
                trace_id=attempt_trace,
            ),
            _attempt(
                provider_id=provider_id,
                task_id=deleted_task_id,
                created_at=NOW - timedelta(minutes=4),
                trace_id=attempt_trace,
            ),
        ],
    )

    listing = await _tasks(client, window="today", sort="recent")
    by_task = {item["task_id"]: item for item in listing["items"]}
    assert set(listing["items"][0]) == TASK_KEYS
    # 导入任务行：持久化 trace 权威，覆盖 attempt 上的观测值。
    assert by_task[str(job_id)]["trace_id"] == job_trace
    # 任务已删除：仍能凭 attempt 记录给出当时的 trace。
    assert by_task[str(deleted_task_id)]["trace_id"] == attempt_trace

    detail = (
        await client.get(f"/api/v1/settings/model-usage/tasks/{job_id}")
    ).json()
    assert detail["task"]["trace_id"] == job_trace
    assert detail["calls"][0]["trace_id"] == attempt_trace

    missing = (
        await client.get(f"/api/v1/settings/model-usage/tasks/{uuid.uuid4()}")
    ).json()
    assert missing["task"]["task_exists"] is False
    assert missing["task"]["trace_id"] is None


async def test_task_trace_falls_back_to_attempt_when_job_trace_is_null(
    client, db_session
):
    """历史 job 没有 trace 时，任务行用已存 attempt 的 trace 兜底（不新生成）。"""

    attempt_trace = "c" * 32
    provider_id, _ = await _seed_provider_model(db_session)
    job_id = await _seed_job(db_session, title="旧任务", trace_id=None)
    await _add(
        db_session,
        [
            _attempt(
                provider_id=provider_id,
                task_id=job_id,
                created_at=NOW - timedelta(minutes=3),
                trace_id=attempt_trace,
            ),
        ],
    )

    body = (
        await client.get(f"/api/v1/settings/model-usage/tasks/{job_id}")
    ).json()
    assert body["task"]["trace_id"] == attempt_trace
    assert body["calls"][0]["trace_id"] == attempt_trace

async def test_call_pages_include_taskless_rows_and_keep_attempt_number_across_windows(client, db_session):
    shared = uuid.uuid4()
    old = _attempt(created_at=NOW - timedelta(days=40), provider_id=None, logical_call_id=shared)
    recent = _attempt(created_at=NOW - timedelta(minutes=2), provider_id=None, logical_call_id=shared)
    test = _attempt(created_at=NOW - timedelta(minutes=1), provider_id=None, operation="binding_test")
    await _add(db_session, [old, recent, test])
    path = "/api/v1/settings/model-usage/calls"
    first = (await client.get(path, params={"window": "today", "page_size": 1})).json()
    assert first["total"] == 1
    call, = first["items"]
    assert (call["attempt_id"], call["attempt"], call["task_id"]) == (str(recent.attempt_id), 2, None)
    page2 = (await client.get(path, params={"window": "all", "page_size": 1, "page": 2})).json()
    assert page2["total"] == 2
    assert page2["items"][0]["attempt_id"] == str(old.attempt_id)
    included = (await client.get(path, params={"include_tests": True})).json()
    assert included["total"] == 3
    assert included["items"][0]["purpose"] == "tests"
    assert (await client.get(path, params={"page_size": 101})).status_code == 422


async def test_processing_detail_shows_the_question_instead_of_a_deleted_import(client, db_session):
    question = await make_question(db_session, question_number=17)
    run = QuestionProcessingRun(
        question_id=question.id, trace_id="d" * 32, input_hash="a" * 64,
        idempotency_key=uuid.uuid4().hex, input_snapshot={}, config_snapshot={}, status="running",
    )
    db_session.add(run)
    await db_session.flush()
    await _add(db_session, [_attempt(provider_id=None, task_id=run.id, created_at=NOW - timedelta(minutes=2),
                                     purpose="question_enrichment")])
    detail = (await client.get(f"/api/v1/settings/model-usage/tasks/{run.id}")).json()
    assert detail["task"]["task_kind"] == "processing"
    assert detail["task"]["task_exists"] is True
    assert detail["task"]["title"] == "题目 17 的初加工"
    assert detail["task"]["trace_id"] == run.trace_id
    summary = await _summary(client)
    assert summary["by_model"][0]["provider_name"] == "未关联服务商"


async def test_catalog_is_read_only_even_for_administrators(client, db_session):
    provider_id, model_id = await _seed_provider_model(db_session)
    await _add(db_session, [
        _attempt(provider_id=provider_id, model="codex-aeon/gpt-6.2-astra", cost_micros=None,
                 created_at=NOW-timedelta(minutes=1)),
        _attempt(provider_id=None, model="private/gpt-6.2-astra", cost_micros=None,
                 created_at=NOW-timedelta(minutes=2)),
    ])
    before = await _summary(client)
    request = {"provider_id": str(provider_id), "model": "codex-aeon/gpt-6.2-astra",
               "input_price": "0", "output_price": "0", "apply_from": None, "expected_effective_at": None}
    for path in ("/api/v1/settings/model-usage/rate", f"/api/v1/settings/model-prices/{model_id}"):
        assert (await client.put(path, json=request)).status_code in {404, 405}
    # 通用服务商表单同样不能接管费用。
    edit = await client.patch(f"/api/v1/settings/model-providers/{provider_id}", json={
        "version": 1, "models": [{"id": "gpt-6.2-astra", "input_price": "0", "output_price": "0"}],
    })
    assert edit.status_code == 422
    after = await _summary(client)
    assert after == before
    models = {item["model"]: item for item in after["by_model"]}
    assert models["private/gpt-6.2-astra"]["rate"] is None
    item = models["codex-aeon/gpt-6.2-astra"]
    rate = item["rate"]
    assert (rate["canonical_model"], rate["currency"], rate["input_price"], rate["output_price"]) == (
        "gpt-6.2-astra", "USD", "8", "40"
    )
    assert rate["catalog_date"] == "2026-12-10" and rate["fx_date"] == "2026-12-09"
    assert item["cost_micros"] == 186882 and item["priced_calls"] == 1
