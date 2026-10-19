"""模型用量查询与单价读写服务。

金额一律用整数微元（百万分之一元）存储与计算，接口层再转成十进制字符串；
时间窗按 `Asia/Shanghai` 自然日切分，查询只返回计数、金额与标识，不含正文。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, distinct, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.import_job import ImportJob
from app.models.question_metadata import QuestionMetadataRun
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.paper import Paper
from app.models.question import Question
from app.schemas.model_hub import ModelPriceResponse, ModelPriceUpdate
from app.services.audit import append_model_configuration_audit_event, build_changes
from app.services.settings.model_metrics import DIAGNOSTIC_OPERATIONS, _query_budget
from app.services.settings.usage_accounting import (
    MICROS_PER_YUAN,
    format_price,
    parse_price,
)
from app.utils.errors import BusinessError, ErrorCode

BACKFILL_BATCH_SIZE = 1000
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
USAGE_WINDOWS = ("today", "7d", "30d", "all")
USAGE_SORTS = ("recent", "tokens", "cost")
_WINDOW_DAYS = {"today": 1, "7d": 7, "30d": 30}
MAX_PAGE_SIZE = 100
DETAIL_ROW_LIMIT = 1000
_MONTH_SERIES_THRESHOLD = timedelta(days=60)
_TEST_OPERATIONS = ("provider_test", "binding_test")
CONNECTION_TEST_PURPOSE = "tests"
_DELETED_TASK_TITLE = "已删除的任务"
_DELETED_PROVIDER_NAME = "已删除的服务商"

# 用途的中文展示名：后端是唯一事实源，随用量接口直接返回，前端不再自行猜测。
_PURPOSE_LABELS = {
    "question_split": "切题模型",
    "question_layout": "题目定位模型",
    "question_extract_vision": "主识别模型（视觉）",
    "question_review": "审核模型",
    "question_extract_text": "逐题文本识别模型",
    "question_recognize_independent": "独立视觉识别模型",
    "question_recognition_compare": "冲突比较模型",
    "question_recognition_recheck": "一次视觉复核模型",
    "metadata_analyze": "元数据分析模型",
    "metadata_review": "元数据复核模型",
    "question_embedding": "题目向量",
    "llm_analyzer": "分析大模型",
    "llm_auditor": "审核大模型",
    "mineru_ocr": "MinerU OCR",
    CONNECTION_TEST_PURPOSE: "连接测试",
}


def purpose_label(purpose: str) -> str:
    """用途的中文展示名；未登记的用途原样返回代码，避免出现无法辨认的兜底文案。"""

    return _PURPOSE_LABELS.get(purpose, purpose)


def _call_purpose(attempt: ModelCallAttempt) -> str:
    """单次调用的用途：连接测试归入独立分组，其余用记录用途。"""

    return CONNECTION_TEST_PURPOSE if attempt.operation in _TEST_OPERATIONS else attempt.purpose
_STATUS_LABELS = {
    "succeeded": "succeeded",
    "upstream_http_4xx": "upstream_error",
    "upstream_http_5xx": "upstream_error",
    "gateway_rejected": "upstream_error",
    "upstream_timeout": "timeout",
    "upstream_network_error": "network_error",
    "upstream_tls_error": "network_error",
    "upstream_invalid_response": "invalid_response",
    "cancelled": "cancelled",
}


def _cost_expression(row: ModelProviderModel):
    """按该模型条目当前单价算费用的 SQL 表达式（向上取整到微元）。

    只在同一事务内、给尚未定价的行补算时使用；行内已有费用一律不改。
    """

    total_micros = (
        ModelCallAttempt.input_tokens * row.input_price_per_mtok_micros
        + ModelCallAttempt.output_tokens * row.output_price_per_mtok_micros
    )
    return func.div(total_micros + MICROS_PER_YUAN - 1, MICROS_PER_YUAN)


async def _backfill_unpriced_costs(
    db: AsyncSession, *, row: ModelProviderModel
) -> int:
    """只给该模型此前未定价、且输入输出已知的历史调用补算费用。

    分批执行（每批 1000 行），已有费用、token 与状态都不改动；返回补算条数。
    """

    backfilled = 0
    while True:
        attempt_ids = list(
            await db.scalars(
                select(ModelCallAttempt.attempt_id)
                .where(
                    ModelCallAttempt.provider_id == row.provider_id,
                    ModelCallAttempt.model == row.model_id,
                    ModelCallAttempt.cost_micros.is_(None),
                    ModelCallAttempt.input_tokens.is_not(None),
                    ModelCallAttempt.output_tokens.is_not(None),
                )
                .order_by(ModelCallAttempt.created_at, ModelCallAttempt.attempt_id)
                .limit(BACKFILL_BATCH_SIZE)
            )
        )
        if not attempt_ids:
            return backfilled
        await db.execute(
            update(ModelCallAttempt)
            .where(ModelCallAttempt.attempt_id.in_(attempt_ids))
            .values(cost_micros=_cost_expression(row))
        )
        backfilled += len(attempt_ids)


async def update_model_price(
    db: AsyncSession,
    *,
    provider_model_id: uuid.UUID,
    body: ModelPriceUpdate,
    actor,
) -> ModelPriceResponse:
    """更新模型单价，并按需为未定价的历史调用补算费用。"""

    row = await db.get(ModelProviderModel, provider_model_id)
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model price target not found")
    input_micros = parse_price(body.input_price)
    output_micros = parse_price(body.output_price)
    if (input_micros is None) != (output_micros is None):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Input and output prices must be set together",
        )
    old_prices = {
        "input_price": format_price(row.input_price_per_mtok_micros),
        "output_price": format_price(row.output_price_per_mtok_micros),
    }
    new_prices = {
        "input_price": format_price(input_micros),
        "output_price": format_price(output_micros),
    }
    row.input_price_per_mtok_micros = input_micros
    row.output_price_per_mtok_micros = output_micros
    row.price_updated_at = datetime.now(timezone.utc)
    await append_model_configuration_audit_event(
        db,
        entity_type="model_provider",
        entity_id=row.provider_id,
        action="model_provider.price_updated",
        actor=actor,
        changes=build_changes(old_prices, new_prices),
    )
    backfilled = 0
    if body.backfill_unpriced and input_micros is not None:
        backfilled = await _backfill_unpriced_costs(db, row=row)
    await db.flush()
    return ModelPriceResponse(
        provider_model_id=row.id,
        provider_id=row.provider_id,
        model=row.model_id,
        input_price=format_price(row.input_price_per_mtok_micros),
        output_price=format_price(row.output_price_per_mtok_micros),
        price_updated_at=row.price_updated_at,
        backfilled=backfilled,
    )


def _status_label(status: str) -> str:
    """把网关状态收敛成界面用的稳定枚举，未知状态归入 other。"""

    return _STATUS_LABELS.get(status, "other")


def _aggregates():
    """一次调用明细的通用聚合列：次数、失败、未知用量、未定价、token 与费用。"""

    a = ModelCallAttempt
    return (
        func.count().label("calls"),
        func.count().filter(a.status != "succeeded").label("failed_calls"),
        func.count().filter(a.token_usage.is_(None)).label("unknown_usage_calls"),
        func.count()
        .filter(
            and_(
                a.cost_micros.is_(None),
                a.input_tokens.is_not(None),
                a.output_tokens.is_not(None),
            )
        )
        .label("unpriced_calls"),
        func.coalesce(func.sum(a.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(a.output_tokens), 0).label("output_tokens"),
        func.coalesce(func.sum(a.token_usage), 0).label("total_tokens"),
        # 费用不补 0：全部未定价时留空，界面才能如实显示「未定价」而不是 0 元。
        func.sum(a.cost_micros).label("cost_micros"),
    )


def _purpose_expression():
    """按用途分组：连接测试单独成组，其余用调用记录的用途。"""

    a = ModelCallAttempt
    return case(
        (a.operation.in_(_TEST_OPERATIONS), CONNECTION_TEST_PURPOSE),
        else_=a.purpose,
    )


def _operation_conditions(include_tests: bool):
    """默认排除诊断调用；勾选后只额外纳入连接测试，其余诊断仍不计入。"""

    a = ModelCallAttempt
    if include_tests:
        excluded = tuple(
            operation
            for operation in DIAGNOSTIC_OPERATIONS
            if operation not in _TEST_OPERATIONS
        )
    else:
        excluded = DIAGNOSTIC_OPERATIONS
    return (a.operation.not_in(excluded),)


def _window_end(now: datetime | None) -> datetime:
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        raise ValueError("Model usage window requires a timezone-aware clock")
    return end.astimezone(timezone.utc)


def _shanghai_day_start(moment: datetime) -> datetime:
    """该时刻所在北京自然日的 00:00（以 UTC 返回）。"""

    local = moment.astimezone(SHANGHAI)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(
        timezone.utc
    )


async def _window_start(
    db: AsyncSession, *, window: str, end: datetime, conditions
) -> datetime:
    """时间窗起点：今天/近 7 天/近 30 天按北京自然日算，"全部"取最早一行的当天。"""

    if window != "all":
        return _shanghai_day_start(end) - timedelta(days=_WINDOW_DAYS[window] - 1)
    earliest = await db.scalar(
        select(func.min(ModelCallAttempt.created_at)).where(*conditions)
    )
    if earliest is None:
        return _shanghai_day_start(end)
    return _shanghai_day_start(earliest)


def _bucket_labels(start: datetime, end: datetime, granularity: str) -> list[str]:
    """按北京时间补齐空桶的标签，保证趋势图没有断点。"""

    local_start, local_end = start.astimezone(SHANGHAI), end.astimezone(SHANGHAI)
    labels: list[str] = []
    if granularity == "month":
        cursor = local_start.replace(day=1)
        while cursor <= local_end:
            labels.append(cursor.strftime("%Y-%m"))
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        return labels
    cursor = local_start.replace(hour=0, minute=0, second=0, microsecond=0)
    while cursor <= local_end:
        labels.append(cursor.strftime("%Y-%m-%d"))
        cursor += timedelta(days=1)
    return labels


def _task_statement(conditions):
    """按任务聚合的查询：导入任务与元数据分析任务分别关联，删除后仍保留用量。"""

    a, job, paper = ModelCallAttempt, ImportJob, Paper
    run, question = QuestionMetadataRun, Question
    return (
        select(
            a.task_id.label("task_id"),
            # 任务持久化 trace 优先；删除/旧任务用已存 attempt 的稳定代表值。
            # 不按 trace 分组，避免多 trace 任务被拆行并改变分页和统计口径。
            func.coalesce(
                func.min(job.trace_id),
                func.min(run.trace_id),
                func.min(a.trace_id),
            ).label("trace_id"),
            *_aggregates(),
            func.min(a.created_at).label("first_call_at"),
            func.max(a.created_at).label("last_call_at"),
            job.status.label("status"),
            paper.source_title.label("source_title"),
            paper.paper_title.label("paper_title"),
            job.source_url.label("source_url"),
            run.status.label("metadata_status"),
            question.question_number.label("question_number"),
        )
        .select_from(
            ModelCallAttempt.__table__.outerjoin(job, job.id == a.task_id)
            .outerjoin(paper, paper.id == job.paper_id)
            .outerjoin(run, run.id == a.task_id)
            .outerjoin(question, question.id == run.question_id)
        )
        .where(a.task_id.is_not(None), *conditions)
        .group_by(
            a.task_id,
            job.status,
            paper.source_title,
            paper.paper_title,
            job.source_url,
            run.status,
            question.question_number,
        )
    )


def _task_item(row) -> dict:
    """任务行：标题优先来源标题，其次导入文件名，最后组卷网来源地址。

    元数据分析任务没有导入任务，改为展示题目编号与 run 运行状态，避免被当成空导入
    任务；两类任务都删除后不再有标题可用，直接给出界面文案。
    """

    is_metadata = getattr(row, "metadata_status", None) is not None
    exists = row.status is not None or is_metadata
    if row.status is not None:
        title = row.source_title or row.paper_title or row.source_url
    elif is_metadata:
        number = getattr(row, "question_number", None)
        title = f"题目 {number} 的元数据分析" if number is not None else "题目元数据分析"
    else:
        title = _DELETED_TASK_TITLE
    return {
        "task_id": row.task_id,
        "trace_id": row.trace_id,
        "title": title,
        "task_exists": exists,
        "status": (
            row.status.value if row.status is not None else row.metadata_status
        ),
        "calls": row.calls,
        "failed_calls": row.failed_calls,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "total_tokens": row.total_tokens,
        "cost_micros": row.cost_micros,
        "unknown_usage_calls": row.unknown_usage_calls,
        "first_call_at": row.first_call_at,
        "last_call_at": row.last_call_at,
    }


def _summary_item(row) -> dict:
    return {
        "calls": row.calls,
        "failed_calls": row.failed_calls,
        "unknown_usage_calls": row.unknown_usage_calls,
        "unpriced_calls": row.unpriced_calls,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "total_tokens": row.total_tokens,
        "cost_micros": row.cost_micros,
    }


async def get_usage_summary(
    db: AsyncSession,
    *,
    window: str = "7d",
    include_tests: bool = False,
    now: datetime | None = None,
) -> dict:
    """用量总览：汇总、趋势、按用途与按模型。"""

    if window not in USAGE_WINDOWS:
        raise ValueError("Invalid model usage window")
    a = ModelCallAttempt
    conditions = _operation_conditions(include_tests)
    end = _window_end(now)
    try:
        await _query_budget(db)
        start = await _window_start(db, window=window, end=end, conditions=conditions)
        scoped = (a.created_at >= start, a.created_at < end, *conditions)
        granularity = (
            "month"
            if window == "all" and end - start > _MONTH_SERIES_THRESHOLD
            else "day"
        )
        summary_row = (
            await db.execute(
                select(
                    *_aggregates(),
                    func.count(distinct(a.task_id)).label("task_count"),
                ).where(*scoped)
            )
        ).one()
        bucket = func.date_trunc(
            granularity, func.timezone("Asia/Shanghai", a.created_at)
        ).label("bucket")
        series_rows = (
            await db.execute(
                select(
                    bucket,
                    func.count().label("calls"),
                    func.coalesce(func.sum(a.input_tokens), 0).label("input_tokens"),
                    func.coalesce(func.sum(a.output_tokens), 0).label("output_tokens"),
                    func.sum(a.cost_micros).label("cost_micros"),
                )
                .where(*scoped)
                .group_by(bucket)
                .order_by(bucket)
            )
        ).all()
        purpose_expression = _purpose_expression()
        purpose_rows = (
            await db.execute(
                select(purpose_expression.label("purpose"), *_aggregates())
                .where(*scoped)
                .group_by(purpose_expression)
                .order_by(func.count().desc(), purpose_expression)
            )
        ).all()
        model_rows = (
            await db.execute(
                select(
                    ModelProviderModel.id.label("provider_model_id"),
                    ModelProvider.display_name.label("provider_name"),
                    a.model.label("model"),
                    *_aggregates(),
                    ModelProviderModel.input_price_per_mtok_micros.label(
                        "input_price_micros"
                    ),
                    ModelProviderModel.output_price_per_mtok_micros.label(
                        "output_price_micros"
                    ),
                )
                .select_from(
                    ModelCallAttempt.__table__.outerjoin(
                        ModelProviderModel,
                        and_(
                            ModelProviderModel.provider_id == a.provider_id,
                            ModelProviderModel.model_id == a.model,
                        ),
                    ).outerjoin(ModelProvider, ModelProvider.id == a.provider_id)
                )
                .where(*scoped)
                .group_by(
                    ModelProviderModel.id,
                    ModelProvider.display_name,
                    a.model,
                    ModelProviderModel.input_price_per_mtok_micros,
                    ModelProviderModel.output_price_per_mtok_micros,
                )
                .order_by(func.coalesce(func.sum(a.token_usage), 0).desc(), a.model)
            )
        ).all()
    except SQLAlchemyError:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "Model usage is temporarily unavailable"
        ) from None
    series_format = "%Y-%m" if granularity == "month" else "%Y-%m-%d"
    found = {row.bucket.strftime(series_format): row for row in series_rows}
    return {
        "window": window,
        "include_tests": include_tests,
        "window_start": start.astimezone(SHANGHAI).isoformat(),
        "window_end": end.astimezone(SHANGHAI).isoformat(),
        "series_granularity": granularity,
        "summary": {**_summary_item(summary_row), "task_count": summary_row.task_count},
        "series": [
            {
                "bucket": label,
                "calls": found[label].calls if label in found else 0,
                "input_tokens": found[label].input_tokens if label in found else 0,
                "output_tokens": found[label].output_tokens if label in found else 0,
                "cost_micros": found[label].cost_micros if label in found else 0,
            }
            for label in _bucket_labels(start, end, granularity)
        ],
        "by_purpose": [
            _purpose_group_item(row) for row in purpose_rows
        ],
        "by_model": [
            {
                "provider_model_id": row.provider_model_id,
                "provider_name": row.provider_name or _DELETED_PROVIDER_NAME,
                "model": row.model,
                "calls": row.calls,
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
                "total_tokens": row.total_tokens,
                "cost_micros": row.cost_micros,
                "unknown_usage_calls": row.unknown_usage_calls,
                "unpriced_calls": row.unpriced_calls,
                "input_price": format_price(row.input_price_micros),
                "output_price": format_price(row.output_price_micros),
            }
            for row in model_rows
        ],
    }


def _purpose_item(row) -> dict:
    return {
        "calls": row.calls,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "total_tokens": row.total_tokens,
        "cost_micros": row.cost_micros,
    }


def _purpose_group_item(row) -> dict:
    """按用途分组的一行：用途代码、中文名与聚合字段，供总览与任务明细共用。"""

    return {"purpose": row.purpose, "label": purpose_label(row.purpose), **_purpose_item(row)}


async def list_usage_tasks(
    db: AsyncSession,
    *,
    window: str = "7d",
    include_tests: bool = False,
    sort: str = "recent",
    page: int = 1,
    page_size: int = 20,
    now: datetime | None = None,
) -> dict:
    """时间窗内有生产调用的全部导入任务，可排序与分页。"""

    if (
        window not in USAGE_WINDOWS
        or sort not in USAGE_SORTS
        or type(page) is not int
        or page < 1
        or type(page_size) is not int
        or not 1 <= page_size <= MAX_PAGE_SIZE
    ):
        raise ValueError("Invalid model usage task query")
    a = ModelCallAttempt
    conditions = _operation_conditions(include_tests)
    end = _window_end(now)
    try:
        await _query_budget(db)
        start = await _window_start(db, window=window, end=end, conditions=conditions)
        statement = _task_statement(
            (a.created_at >= start, a.created_at < end, *conditions)
        )
        total = await db.scalar(select(func.count()).select_from(statement.subquery()))
        if sort == "recent":
            order = (func.max(a.created_at).desc(), a.task_id)
        elif sort == "tokens":
            order = (func.coalesce(func.sum(a.token_usage), 0).desc(), a.task_id)
        else:
            order = (func.sum(a.cost_micros).desc().nullslast(), a.task_id)
        rows = (
            await db.execute(
                statement.order_by(*order)
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        ).all()
    except SQLAlchemyError:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "Model usage is temporarily unavailable"
        ) from None
    return {
        "window": window,
        "include_tests": include_tests,
        "sort": sort,
        "page": page,
        "page_size": page_size,
        "total": total or 0,
        "items": [_task_item(row) for row in rows],
    }


async def get_usage_task_detail(
    db: AsyncSession,
    *,
    task_id: uuid.UUID,
    include_tests: bool = False,
) -> dict:
    """单个导入任务的用量：汇总、按用途小计与全部调用明细（超过 1000 行截断）。"""

    a = ModelCallAttempt
    conditions = _operation_conditions(include_tests)
    scoped = (a.task_id == task_id, *conditions)
    try:
        await _query_budget(db)
        summary_row = (
            await db.execute(_task_statement(scoped))
        ).one_or_none()
        purpose_expression = _purpose_expression()
        purpose_rows = (
            await db.execute(
                select(purpose_expression.label("purpose"), *_aggregates())
                .where(*scoped)
                .group_by(purpose_expression)
                .order_by(func.count().desc(), purpose_expression)
            )
        ).all()
        attempt_no = (
            func.row_number()
            .over(
                partition_by=a.logical_call_id,
                order_by=(a.created_at, a.attempt_id),
            )
            .label("attempt")
        )
        call_rows = (
            await db.execute(
                select(a, attempt_no)
                .where(*scoped)
                .order_by(a.created_at, a.attempt_id)
                .limit(DETAIL_ROW_LIMIT + 1)
            )
        ).all()
    except SQLAlchemyError:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "Model usage is temporarily unavailable"
        ) from None
    truncated = len(call_rows) > DETAIL_ROW_LIMIT
    task = (
        _task_item(summary_row)
        if summary_row is not None
        else {
            "task_id": task_id,
            "trace_id": None,
            "title": _DELETED_TASK_TITLE,
            "task_exists": False,
            "status": None,
            "calls": 0,
            "failed_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cost_micros": None,
            "unknown_usage_calls": 0,
            "first_call_at": None,
            "last_call_at": None,
        }
    )
    return {
        "task": task,
        "truncated": truncated,
        "by_purpose": [
            _purpose_group_item(row) for row in purpose_rows
        ],
        "calls": [
            _call_item(attempt, number)
            for attempt, number in call_rows[:DETAIL_ROW_LIMIT]
        ],
    }


def _call_item(attempt: ModelCallAttempt, number: int) -> dict:
    """单次调用明细的一行：用途同时给出代码与中文名，界面直接展示 label。"""

    purpose = _call_purpose(attempt)
    return {
        "attempt_id": attempt.attempt_id,
        "logical_call_id": attempt.logical_call_id,
        "trace_id": attempt.trace_id,
        "created_at": attempt.created_at,
        "purpose": purpose,
        "label": purpose_label(purpose),
        "model": attempt.model,
        "status": _status_label(attempt.status),
        "attempt": number,
        "duration_ms": attempt.duration_ms,
        "input_tokens": attempt.input_tokens,
        "output_tokens": attempt.output_tokens,
        "total_tokens": attempt.token_usage,
        "cost_micros": attempt.cost_micros,
        "fallback_reason": attempt.fallback_reason,
    }
