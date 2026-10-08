"""J3-2 用量相对窗口夹具（stage3-usage-windows-v1）。

相对窗口（today/7d/30d）按「北京自然日」切分，夹具若写死绝对时间戳，断言就会随
执行日期时红时绿。这里在 **seed 时刻** 冻结一个上海日期锚点 `anchor_day`，所有调用
按「锚点 - N 天 + M 小时」落点，覆盖今天/1/6/7/29/30/65/90 天等边界；读回时把锚点
一并返回，使前态可确定复现，而不是每个探针各自重算午夜。

跨 90 天的跨度让 `all` 窗口超过 60 天阈值，从而走到「按月分桶」分支。
"""

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage3-usage-windows-v1"
FIXTURE = "stage3-usage-windows.json"

SHANGHAI = ZoneInfo("Asia/Shanghai")

# 本夹具独占的表；重建前必须是空的。用量路由按任务聚合，因此任务/试卷/批次也在列。
EMPTY_TABLES = ("model_call_attempts", "import_jobs", "papers", "import_batches",
                "model_providers", "model_provider_models", "model_provider_revisions",
                "model_bindings", "embedding_rebuild_jobs")

KEYS = {"fixture_set", "owner_id", "batch", "papers", "attempts", "expected"}
PAPER_KEYS = {"id", "paper_title", "source_title", "job_id", "source_url"}
ATTEMPT_KEYS = {"id", "logical_call_id", "task_id", "operation", "status", "input_tokens",
                "output_tokens", "token_usage", "cost_micros", "offset_days", "offset_hours"}

BATCH_INSERT = (
    "INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at)"
    " VALUES (%s,%s,'local_upload','{}',%s,%s)")
PAPER_INSERT = (
    "INSERT INTO papers(id,paper_title,source_title,source_provider,subject,version,"
    "created_at,updated_at) VALUES (%s,%s,%s,'local_upload','math',7,%s,%s)")
JOB_INSERT = (
    "INSERT INTO import_jobs(id,batch_id,paper_id,job_type,source_url,status,created_at,"
    "updated_at) VALUES (%s,%s,%s,'initial_import',%s,'succeeded',%s,%s)")
ATTEMPT_INSERT = (
    "INSERT INTO model_call_attempts(attempt_id,logical_call_id,purpose,model,operation,status,"
    "duration_ms,input_tokens,output_tokens,token_usage,cost_micros,usage_estimated,provider_id,"
    "task_id,created_at) VALUES (%s,%s,'question_split','gpt-fixture-window',%s,%s,1,%s,%s,%s,"
    "%s,%s,NULL,%s,%s)")


def fixture(profile: str = PROFILE) -> dict:
    """读取固定夹具；profile 必须与本模块声明的集合一致。"""
    if profile != PROFILE:
        raise ToolError("INVALID_FIXTURE")
    return json.loads((Path(__file__).parent / "fixtures" / FIXTURE).read_text(encoding="utf-8"))


def checked(value) -> dict:
    """结构校验；任何多余/缺失键或越界偏移都拒绝，避免夹具漂移被当成实现差异。"""
    if type(value) is not dict or set(value) != KEYS or value.get("fixture_set") != PROFILE:
        raise ToolError("INVALID_FIXTURE")
    if type(value["papers"]) is not list or len(value["papers"]) != 2:
        raise ToolError("INVALID_FIXTURE")
    for paper in value["papers"]:
        if type(paper) is not dict or set(paper) != PAPER_KEYS:
            raise ToolError("INVALID_FIXTURE")
    if type(value["attempts"]) is not list or not value["attempts"]:
        raise ToolError("INVALID_FIXTURE")
    for attempt in value["attempts"]:
        if type(attempt) is not dict or set(attempt) != ATTEMPT_KEYS:
            raise ToolError("INVALID_FIXTURE")
        if type(attempt["offset_days"]) is not int or type(attempt["offset_hours"]) is not int:
            raise ToolError("INVALID_FIXTURE")
        if not 0 <= attempt["offset_days"] <= 400 or not 0 <= attempt["offset_hours"] <= 23:
            raise ToolError("INVALID_FIXTURE")
        if attempt["status"] not in ("succeeded", "failed", "cancelled", "rejected"):
            raise ToolError("INVALID_FIXTURE")
    if type(value["expected"]) is not dict:
        raise ToolError("INVALID_FIXTURE")
    return value


def anchor_day(now: datetime | None = None) -> date:
    """seed 时刻的北京自然日；所有落点都相对它计算。"""
    moment = now or datetime.now(timezone.utc)
    return moment.astimezone(SHANGHAI).date()


def _stamp(anchor: date, attempt) -> datetime:
    local = datetime.combine(anchor, time(0, 0), tzinfo=SHANGHAI) + timedelta(
        days=-attempt["offset_days"], hours=attempt["offset_hours"])
    return local.astimezone(timezone.utc)


def seed(connection, storage, value, now: datetime | None = None) -> dict:
    """空库写入用量前态；调用时间戳按锚点现算，其余字段逐字取自夹具。"""
    checked(value)
    anchor = anchor_day(now)
    owner = value["owner_id"]
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] not in ("questionbank_parity", "questionbank_java_test"):
                raise ToolError("WRONG_DATABASE")
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT count(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            cursor.execute(BATCH_INSERT, (value["batch"], owner, _stamp(anchor, {"offset_days": 0, "offset_hours": 0}),
                                          _stamp(anchor, {"offset_days": 0, "offset_hours": 0})))
            for paper in value["papers"]:
                cursor.execute(PAPER_INSERT, (paper["id"], paper["paper_title"], paper["source_title"],
                                              _stamp(anchor, {"offset_days": 0, "offset_hours": 0}),
                                              _stamp(anchor, {"offset_days": 0, "offset_hours": 0})))
                cursor.execute(JOB_INSERT, (paper["job_id"], value["batch"], paper["id"],
                                            paper["source_url"],
                                            _stamp(anchor, {"offset_days": 0, "offset_hours": 0}),
                                            _stamp(anchor, {"offset_days": 0, "offset_hours": 0})))
                cursor.execute("UPDATE papers SET current_result_job_id=%s,created_by_job_id=%s"
                               " WHERE id=%s", (paper["job_id"], paper["job_id"], paper["id"]))
            for attempt in value["attempts"]:
                cursor.execute(ATTEMPT_INSERT, (
                    attempt["id"], attempt["logical_call_id"], attempt["operation"], attempt["status"],
                    attempt["input_tokens"], attempt["output_tokens"], attempt["token_usage"],
                    attempt["cost_micros"], attempt["token_usage"] is None, attempt["task_id"],
                    _stamp(anchor, attempt)))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {"status": "ok", "anchor_day": anchor.isoformat()}


def readback(connection, storage, value) -> dict:
    """独立连接读回：锚点从库里冻结的批次行取回，再逐列比对，不重算午夜。

    readback 不调用 ``now()``：探针若各自重算「今天」，跨零点或并发探针会让同一份
    前态时红时绿。锚点只由 seed 冻结一次并落库，这里只读回它。
    """
    checked(value)
    with connection.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if not heads or any(type(head) is not str or not head for head in heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        cursor.execute("SELECT created_at FROM import_batches WHERE id=%s", (value["batch"],))
        batch_row = cursor.fetchone()
        if batch_row is None:
            raise ToolError("INVALID_DATABASE_ROW")
        anchor = batch_row[0].astimezone(SHANGHAI).date()
        cursor.execute("SELECT attempt_id::text, logical_call_id::text, task_id::text, operation,"
                       " status, input_tokens, output_tokens, token_usage, cost_micros, created_at"
                       " FROM model_call_attempts ORDER BY attempt_id::text")
        attempts = cursor.fetchall()
        cursor.execute("SELECT id::text, paper_title, source_title FROM papers ORDER BY id::text")
        papers = cursor.fetchall()
        cursor.execute("SELECT id::text, paper_id::text, source_url FROM import_jobs ORDER BY id::text")
        jobs = cursor.fetchall()
    if len(attempts) != len(value["attempts"]):
        raise ToolError("INVALID_DATABASE_ROW")
    facts_attempts = []
    for row, attempt in zip(attempts, value["attempts"]):
        expected_stamp = _stamp(anchor, attempt)
        if list(row) != [attempt["id"], attempt["logical_call_id"], attempt["task_id"],
                         attempt["operation"], attempt["status"], attempt["input_tokens"],
                         attempt["output_tokens"], attempt["token_usage"], attempt["cost_micros"],
                         expected_stamp]:
            raise ToolError("INVALID_DATABASE_ROW")
        facts_attempts.append([row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                               row[8], row[9].isoformat()])
    if len(papers) != len(value["papers"]) or len(jobs) != len(value["papers"]):
        raise ToolError("INVALID_DATABASE_ROW")
    for row, paper in zip(papers, value["papers"]):
        if list(row) != [paper["id"], paper["paper_title"], paper["source_title"]]:
            raise ToolError("INVALID_DATABASE_ROW")
    for row, paper in zip(jobs, value["papers"]):
        if list(row) != [paper["job_id"], paper["id"], paper["source_url"]]:
            raise ToolError("INVALID_DATABASE_ROW")
    # `expected` 一并入哈希：断言期望若被改动，读回指纹随之变化，避免「改了期望但没重录」
    # 被当成实现差异。
    facts = {"anchor_day": anchor.isoformat(), "attempts": facts_attempts,
             "papers": [[row[0], row[1], row[2]] for row in papers],
             "jobs": [[row[0], row[1], row[2]] for row in jobs],
             "expected": value["expected"]}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
