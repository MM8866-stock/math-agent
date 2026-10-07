"""S1-05 只读 RPC 固定前态：两份共享任务 + 另一用户私有任务 + 一条审计行。

种子与读回都只用独立 SQL；读回值（不是 fixture 输入）参与指纹。
两份共享任务的 created_at 相同、id 不同，用于验证 DESC(created_at), ASC(id) 排序；
私有任务属于另一用户且不是所在试卷的当前结果，用于验证真实可见性。
"""
import hashlib
import json
import re
from pathlib import Path

from .format import canonical_bytes, loads_strict
from . import env_seed
from . import model_seed
from .model import ToolError

PROFILE = "stage1-rpc-v1"
TABLES = ("papers", "import_batches", "import_jobs", "audit_events")
JOB_TYPES = ("initial_import", "reparse", "resplit")
DISCOVERY_STATUSES = ('pending', 'running', 'paused', 'completed', 'failed', 'cancelled')
STATUSES = ("queued", "running", "succeeded", "failed", "cancelled", "skipped_duplicate",
            "result_deleted", "awaiting_region_review")
STAGES = ("preparing_pdf", "mineru", "splitting", "embedding", "deduplicating", "routing",
          "locating_questions", "cropping_questions", "awaiting_region_review",
          "extracting_questions")
ALLOWED_IDENTITY = (
    ("questionbank_parity", "postgres"), ("questionbank_parity", "parity_java_read"),
    ("questionbank_java_test", "test_java"), ("questionbank_java_test", "test_java_read"),
)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00")
PROGRESS = re.compile(r"0\.[0-9]{4}|1\.0000")

PAPER_INSERT = ("INSERT INTO papers (id, paper_title, source_provider, subject, version, "
                "created_at, updated_at) VALUES (%s, %s, 'local_upload', 'math', 1, %s, %s)")
BATCH_INSERT = ("INSERT INTO import_batches (id, created_by, source, input_payload, "
                "discovery_status, created_at, updated_at) "
                "VALUES (%s, %s, 'local_upload', '{}', %s, %s, %s)")
JOB_INSERT = ("INSERT INTO import_jobs (id, batch_id, paper_id, job_type, status, current_stage, "
              "progress, error_code, cancel_requested, retry_count, stage_states, stage_inputs, "
              "stage_outputs, started_at, finished_at, created_at, updated_at) "
              "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)")
AUDIT_INSERT = ("INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id, "
                "actor_role, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)")


def fixture():
    """读取 stage1-rpc-v1 固定前态夹具。"""
    return loads_strict((Path(__file__).parent / "fixtures" / "stage1-rpc-v1.json").read_bytes())


def _checked_uuid(value, code="INVALID_FIXTURE"):
    if type(value) is not str or _UUID.fullmatch(value) is None:
        raise ToolError(code)
    return value


def _checked_time(value, code="INVALID_FIXTURE"):
    if value is not None and (type(value) is not str or _TIMESTAMP.fullmatch(value) is None):
        raise ToolError(code)
    return value


def checked(value):
    """严格校验固定前态；任何字段漂移都拒绝执行。"""
    if (type(value) is not dict
            or set(value) != {"fixture_set", "created_at", "identities", "batches", "jobs",
                              "audit", "standard_pdf", "zjw_source", "model_binding"}
            or value["fixture_set"] != PROFILE):
        raise ToolError("INVALID_FIXTURE")
    _checked_time(value["created_at"])
    identities = value["identities"]
    if (type(identities) is not dict or set(identities) != {"admin", "user", "other"}
            or len({_checked_uuid(item) for item in identities.values()}) != 3):
        raise ToolError("INVALID_FIXTURE")
    batches, jobs, audit = value["batches"], value["jobs"], value["audit"]
    if type(batches) is not list or len(batches) != 3 or type(jobs) is not list or len(jobs) != 5:
        raise ToolError("INVALID_FIXTURE")
    if type(audit) is not list or len(audit) != 1:
        raise ToolError("INVALID_FIXTURE")
    batch_ids = set()
    for batch in batches:
        if (type(batch) is not dict
                or set(batch) != {"id", "created_by", "discovery_status"}
                or batch["discovery_status"] not in DISCOVERY_STATUSES
                or _checked_uuid(batch["id"]) in batch_ids):
            raise ToolError("INVALID_FIXTURE")
        batch_ids.add(_checked_uuid(batch["id"]))
        _checked_uuid(batch["created_by"])
    if {batch["created_by"] for batch in batches} != {identities["user"], identities["other"]}:
        raise ToolError("INVALID_FIXTURE")
    job_ids, paper_ids, current = set(), set(), []
    keys = {"id", "paper_id", "paper_title", "batch_id", "job_type", "status", "stage", "progress",
            "error_code", "started_at", "finished_at", "retry_count", "cancel_requested",
            "stage_states", "stage_inputs", "stage_outputs", "current_result"}
    for job in jobs:
        if type(job) is not dict or set(job) != keys:
            raise ToolError("INVALID_FIXTURE")
        if _checked_uuid(job["id"]) in job_ids or _checked_uuid(job["paper_id"]) in paper_ids:
            raise ToolError("INVALID_FIXTURE")
        job_ids.add(_checked_uuid(job["id"]))
        paper_ids.add(_checked_uuid(job["paper_id"]))
        if job["batch_id"] not in batch_ids or job["job_type"] not in JOB_TYPES:
            raise ToolError("INVALID_FIXTURE")
        if job["status"] not in STATUSES or (job["stage"] is not None and job["stage"] not in STAGES):
            raise ToolError("INVALID_FIXTURE")
        if (type(job["paper_title"]) is not str or not job["paper_title"]
                or type(job["progress"]) is not str or PROGRESS.fullmatch(job["progress"]) is None
                or type(job["retry_count"]) is not int or job["retry_count"] < 0
                or type(job["cancel_requested"]) is not bool or type(job["current_result"]) is not bool):
            raise ToolError("INVALID_FIXTURE")
        if job["error_code"] is not None and (type(job["error_code"]) is not str or not job["error_code"]):
            raise ToolError("INVALID_FIXTURE")
        for name in ("started_at", "finished_at"):
            _checked_time(job[name])
        for name in ("stage_states", "stage_inputs"):
            if not _bounded_json(job[name]):
                raise ToolError("INVALID_FIXTURE")
        current.append(job["current_result"])
    if current != [True, True, False, False, False] or not all(
            jobs[i]["id"] < jobs[i + 1]["id"] for i in range(len(jobs) - 1)):
        raise ToolError("INVALID_FIXTURE")
    if any(job["error_code"] is None for job in jobs if job["status"] == "failed"):
        raise ToolError("INVALID_FIXTURE")
    if not any(job["stage_inputs"].get("source_edition") is None for job in jobs) or not any(
            job["stage_inputs"].get("source_edition") for job in jobs):
        raise ToolError("INVALID_FIXTURE")
    entry = audit[0]
    if (type(entry) is not dict
            or set(entry) != {"id", "entity_type", "entity_id", "action", "actor_user_id", "actor_role"}
            or entry["entity_id"] not in job_ids or entry["actor_role"] not in ("user", "admin")):
        raise ToolError("INVALID_FIXTURE")
    _checked_uuid(entry["id"])
    _checked_uuid(entry["actor_user_id"])
    return value


def _bounded_json(value, depth=0):
    """JSONB 只放字符串/布尔/null/对象/数组；整数经 Value 会变浮点，因此禁止。"""
    if depth > 4:
        return False
    if value is None or type(value) in (str, bool):
        return True
    if type(value) is dict:
        return len(value) <= 8 and all(
            type(key) is str and re.fullmatch(r"[a-z_]{1,32}", key) is not None
            and _bounded_json(item, depth + 1) for key, item in value.items())
    if type(value) is list:
        return len(value) <= 8 and all(_bounded_json(item, depth + 1) for item in value)
    return False


def identity(cursor):
    """校验当前库与用户属于允许身份，否则抛 WRONG_DATABASE。"""
    cursor.execute("SELECT current_database(), current_user")
    if cursor.fetchone() not in ALLOWED_IDENTITY:
        raise ToolError("WRONG_DATABASE")


def seed(connection, storage, value):
    """校验前态后在空库按顺序写入批次、论文、作业与审计行。"""
    value = checked(value)
    created = value["created_at"]
    pdf_spec = value["standard_pdf"]
    zjw = value["zjw_source"]
    binding = value["model_binding"]
    owner = value["identities"]["admin"]
    try:
        with connection.cursor() as cursor:
            identity(cursor)
            for table in TABLES:
                cursor.execute(f"SELECT count(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            for batch in value["batches"]:
                cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"],
                                              batch["discovery_status"], created, created))
            for job in value["jobs"]:
                cursor.execute(PAPER_INSERT, (job["paper_id"], job["paper_title"], created, created))
                cursor.execute(JOB_INSERT, (
                    job["id"], job["batch_id"], job["paper_id"], job["job_type"], job["status"],
                    job["stage"], job["progress"], job["error_code"], job["cancel_requested"],
                    job["retry_count"], json.dumps(job["stage_states"]),
                    json.dumps(job["stage_inputs"]), json.dumps(job["stage_outputs"]),
                    job["started_at"], job["finished_at"],
                    created, created))
                if job["current_result"]:
                    cursor.execute(
                        "UPDATE papers SET current_result_job_id=%s, created_by_job_id=%s WHERE id=%s",
                        (job["id"], job["id"], job["paper_id"]))
            pdf = env_seed.build_pdf()
            digest = hashlib.sha256(pdf).hexdigest()
            # 应用侧的 _open_file_record 要求 storage_key 形如 uploads/<name>，
            # 而 env_seed._location 只接受它自己的 STORAGE_KEY —— 这里直接落盘。
            parent = Path(storage) / "uploads"
            parent.mkdir(mode=0o700, exist_ok=True)
            path = parent / pdf_spec["storage_key"].split("/", 1)[1]
            with path.open('wb') as output:
                output.write(pdf)
            cursor.execute(env_seed.FILE_INSERT, (pdf_spec["id"], pdf_spec["storage_key"],
                                                  pdf_spec["filename"], len(pdf), digest, created))
            cursor.execute(
                "INSERT INTO processing_artifacts(id, import_job_id, file_id, stage, artifact_type,"
                " artifact_version, checksum, metadata, created_at)"
                " VALUES (%s, %s, %s, 'preparing_pdf', 'standard_pdf', '1', %s, NULL, %s)",
                (pdf_spec["artifact_id"], pdf_spec["job_id"], pdf_spec["id"], digest, created))
            cursor.execute("UPDATE papers SET source_url=%s, source_provider='zjw' WHERE id=%s",
                           (zjw["url"], zjw["paper_id"]))
            cursor.execute("UPDATE import_jobs SET source_url=%s WHERE id=%s",
                           (zjw["url"], zjw["job_id"]))
            cursor.execute(model_seed.PROVIDER_INSERT, (
                binding["provider_id"], "RPC 夹具提供方", "openai_compatible",
                "https://api.example.test/v1", "openai", b"", b"", "****", True, "untested",
                None, 1, owner, owner, created, created))
            cursor.execute(model_seed.REVISION_INSERT, (
                binding["revision_id"], binding["provider_id"], 1, "openai_compatible",
                "https://api.example.test/v1", "openai", b"", "[]", b"", "****", owner, created))
            cursor.execute(model_seed.MODEL_INSERT, (
                binding["model_row_id"], binding["provider_id"], "rpc-fixture-vision",
                "RPC 夹具视觉模型", None, 128000, 4096, json.dumps(["off"]), "off", False,
                True, False, True, False, False, False, True, False, json.dumps({}), "manual",
                None, None, None, created, created))
            embed_parameters = json.dumps({
                "dimension": 1024, "encoding_format": "float", "vector_text_version": "v1"})
            for purpose, bid, model_name, parameters in (
                    ("question_embedding", binding["id"], "rpc-fixture-embed", embed_parameters),
                    ("question_layout", binding["layout_id"], "rpc-fixture-vision",
                     json.dumps({})),
                    ("question_extract_vision", binding["vision_id"], "rpc-fixture-vision",
                     json.dumps({})),
                    ("question_split", binding["split_id"], "rpc-fixture-vision",
                     json.dumps({}))):
                cursor.execute(model_seed.BINDING_INSERT, (
                    bid, purpose, binding["provider_id"], binding["revision_id"], model_name,
                    parameters, "question-v1:binding:" + bid, "trusted", 1, True, "active",
                    owner, owner, created, created))
            for entry in value["audit"]:
                cursor.execute(AUDIT_INSERT, (entry["id"], entry["entity_type"], entry["entity_id"],
                                              entry["action"], entry["actor_user_id"],
                                              entry["actor_role"], created))
        connection.commit()  # 延迟的当前结果约束必须真正通过，不能被禁用。
    except Exception:
        connection.rollback()
        raise
    return {"status": "ok"}


def _mismatch():
    raise ToolError("SAMPLE_MISMATCH")


def _expect(condition):
    """断言前态一致；失败时把**调用点**报出来 —— 只报 SAMPLE_MISMATCH 等于让人猜。"""

    if not condition:
        import sys as _sys
        frame = _sys._getframe(1)
        raise ToolError("SAMPLE_MISMATCH at %s:%d in %s"
                        % (Path(frame.f_code.co_filename).name, frame.f_lineno,
                           frame.f_code.co_name))


def _rows(cursor, table):
    cursor.execute(f"SELECT row_to_json(t)::text FROM {table} t ORDER BY row_to_json(t)::text")
    return [json.loads(row[0]) for row in cursor.fetchall()]


def readback(connection, value, *, additional_batch_ids=()):
    """独立 SELECT 后对照固定前态；追加批次只能由独立夹具显式列出并另行核验。"""
    value = checked(value)
    if (type(additional_batch_ids) is not tuple or len(additional_batch_ids) > 128
            or any(type(identifier) is not str for identifier in additional_batch_ids)
            or len(set(additional_batch_ids)) != len(additional_batch_ids)):
        raise ToolError('INVALID_FIXTURE')
    for identifier in additional_batch_ids:
        _checked_uuid(identifier)
    if set(additional_batch_ids) & {batch['id'] for batch in value['batches']}:
        raise ToolError('INVALID_FIXTURE')
    created = value["created_at"]
    with connection.cursor() as cursor:
        identity(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if not heads or any(type(head) is not str or not head for head in heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        tables = {table: _rows(cursor, table) for table in TABLES}
    if additional_batch_ids:
        _expect(set(additional_batch_ids) <= {row['id'] for row in tables['import_batches']})
        tables['import_batches'] = [row for row in tables['import_batches']
                                    if row['id'] not in additional_batch_ids]
    papers = {row["id"]: row for row in tables["papers"]}
    batches = {row["id"]: row for row in tables["import_batches"]}
    jobs = {row["id"]: row for row in tables["import_jobs"]}
    _expect(len(papers) == len(jobs) == 5 and len(batches) == 3 and len(tables["audit_events"]) == 1)
    for batch in value["batches"]:
        row = batches.get(batch["id"])
        _expect(row is not None and row["created_by"] == batch["created_by"]
                and row["source"] == "local_upload" and row["input_payload"] == {}
                and row["discovery_status"] == batch["discovery_status"])
        _expect(row["created_at"] == created and row["updated_at"] == created)
    for job in value["jobs"]:
        row = jobs.get(job["id"])
        paper = papers.get(job["paper_id"])
        _expect(row is not None and paper is not None)
        _expect(row["batch_id"] == job["batch_id"] and row["paper_id"] == job["paper_id"]
                and row["job_type"] == job["job_type"] and row["status"] == job["status"]
                and row["current_stage"] == job["stage"]
                and float(row["progress"]) == float(job["progress"])
                and row["error_code"] == job["error_code"]
                and row["cancel_requested"] is job["cancel_requested"]
                and row["retry_count"] == job["retry_count"]
                and row["stage_states"] == job["stage_states"]
                and row["stage_inputs"] == job["stage_inputs"]
                and row["started_at"] == job["started_at"] and row["finished_at"] == job["finished_at"])
        _expect(row["created_at"] == created and row["updated_at"] == created)
        _expect(paper["paper_title"] == job["paper_title"] and paper["source_provider"] in ("local_upload", "zjw")
                and paper["subject"] == "math" and paper["version"] == 1
                and paper["standard_file_id"] is None and paper["content_hash"] is None)
        _expect(paper["created_at"] == created and paper["updated_at"] == created)
        expected_current = job["id"] if job["current_result"] else None
        _expect(paper["current_result_job_id"] == expected_current
                and paper["created_by_job_id"] == expected_current)
    entry = value["audit"][0]
    row = tables["audit_events"][0]
    _expect(row["id"] == entry["id"] and row["entity_type"] == entry["entity_type"]
            and row["entity_id"] == entry["entity_id"] and row["action"] == entry["action"]
            and row["actor_user_id"] == entry["actor_user_id"] and row["actor_role"] == entry["actor_role"]
            and row["request_id"] is None and row["created_at"] == created)
    facts = dict(tables=tables, identities=value["identities"], created_at=created)
    return dict(schema_heads=heads,
                fixture_sha256=hashlib.sha256(canonical_bytes(facts)).hexdigest(), readback=facts)
