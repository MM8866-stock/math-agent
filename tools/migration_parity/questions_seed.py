"""S2-01 题目/试卷关联样本：独立版本，不覆盖阶段 1 的 papers 与 stage1 样本。

样本固定：共享题 Q1（`stem_text` 带原卷题号、version=1）、无来源题 Q2、两份 exam_year=2025
的试卷 P1/P2 同时关联 Q1、exam_year 为 NULL 的 P3 也关联 Q1、题图归属覆盖 stem/solution/NULL、
两条同一时间不同 id 的审计记录。readback 在新连接上核对 UUID、原文、行数与版本。
"""

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import env_seed
from .format import canonical_bytes
from .model import ToolError

PROFILE = "questions-v1"
FIXTURE = "questions.json"
IDENTITIES = (
    ("questionbank_parity", "postgres"),
    ("questionbank_parity", "parity_java_read"),
    ("questionbank_java_test", "test_java"),
    ("questionbank_java_test", "test_java_read"),
)
KEYS = {"fixture_set", "created_at", "audit_created_at", "file", "import_batch", "job",
        "papers", "questions", "artifacts", "figure_references", "audit_events"}
FILE_KEYS = {"id", "storage_key", "filename"}
BATCH_KEYS = {"id", "created_by", "source"}
JOB_KEYS = {"id", "job_type", "status", "stage", "started_at", "finished_at"}
PAPER_KEYS = {"id", "paper_title", "exam_year", "region", "exam_type", "with_pdf",
              "created_at", "updated_at", "job_id", "relation"}
RELATION_KEYS = {"id", "question_id", "source_order", "question_no", "linked_by_job_id"}
QUESTION_KEYS = {"id", "question_type", "stem_text", "options_json", "answer_text", "solution_text",
                 "formulas", "figures", "content_fingerprint", "subject", "stage", "grade",
                 "knowledge_points", "difficulty_score", "difficulty_label", "quality_status",
                 "version", "created_at", "updated_at", "created_by_job_id"}
ARTIFACT_KEYS = {"id", "artifact_type", "artifact_version", "stage", "checksum", "metadata"}
REFERENCE_KEYS = {"question_id", "position", "artifact_id", "path", "role"}
AUDIT_KEYS = {"id", "entity_type", "entity_id", "question_id", "paper_id", "action", "actor_user_id",
              "actor_role", "request_id", "trace_id", "changes", "identity_summary", "reason",
              "evidence", "import_job_id", "candidate_id", "rule_version", "embedding_model",
              "embedding_version", "review_policy_version"}
ROLES = ["stem", "solution", None]
EMPTY_TABLES = ("files", "import_batches", "import_jobs", "papers", "questions", "paper_questions",
                "question_figure_references", "processing_artifacts", "audit_events")
SIDE_EFFECT_TABLES = ("question_embeddings", "question_candidates")

FILE_INSERT = env_seed.FILE_INSERT
BATCH_INSERT = ("INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at) "
                "VALUES (%s,%s,%s,'{}',%s,%s)")
PAPER_INSERT = ("INSERT INTO papers(id,paper_title,source_provider,subject,standard_file_id,content_hash,"
                "version,created_at,updated_at,exam_year,region,exam_type) "
                "VALUES (%s,%s,'local_upload','math',%s,%s,1,%s,%s,%s,%s,%s)")
JOB_INSERT = ("INSERT INTO import_jobs(id,batch_id,paper_id,job_type,status,current_stage,progress,"
              "created_at,updated_at,started_at,finished_at) VALUES (%s,%s,%s,%s,%s,%s,1.0,%s,%s,%s,%s)")
POINTER_UPDATE = "UPDATE papers SET current_result_job_id=%s, created_by_job_id=%s WHERE id=%s"
QUESTION_INSERT = ("INSERT INTO questions(id,question_type,stem_text,options_json,answer_text,"
                   "solution_text,formulas,figures,content_fingerprint,subject,stage,grade,"
                   "knowledge_points,difficulty_score,difficulty_label,quality_status,version,"
                   "created_at,updated_at,created_by_job_id) "
                   "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
RELATION_INSERT = ("INSERT INTO paper_questions(id,paper_id,question_id,source_order,question_no,"
                   "linked_by_job_id,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)")
ARTIFACT_INSERT = ("INSERT INTO processing_artifacts(id,import_job_id,file_id,stage,artifact_type,"
                   "artifact_version,checksum,metadata,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)")
REFERENCE_INSERT = ("INSERT INTO question_figure_references(question_id,position,artifact_id,path,role) "
                    "VALUES (%s,%s,%s,%s,%s)")
AUDIT_INSERT = ("INSERT INTO audit_events(id,entity_type,entity_id,question_id,paper_id,action,"
                "actor_user_id,actor_role,request_id,trace_id,changes,identity_summary,reason,evidence,"
                "import_job_id,candidate_id,rule_version,embedding_model,embedding_version,"
                "review_policy_version,created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")


def fixture() -> dict:
    """读取 questions-v1 固定夹具的 JSON。"""
    return json.loads((Path(__file__).parent / "fixtures" / FIXTURE).read_text(encoding="utf-8"))


def checked(value):
    """只接受与版本化文件逐字节一致的样本；结构错误同样拒绝。"""
    if value != fixture():
        raise ToolError("INVALID_FIXTURE")
    try:
        _validate(value)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise ToolError("INVALID_FIXTURE") from None
    return value


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ToolError("INVALID_FIXTURE") from None
    if parsed.tzinfo is None:
        raise ToolError("INVALID_FIXTURE")
    return parsed.astimezone(timezone.utc)


def _validate(value) -> None:
    if type(value) is not dict or set(value) != KEYS or value["fixture_set"] != PROFILE:
        raise ToolError("INVALID_FIXTURE")
    created, audit_created = _stamp(value["created_at"]), _stamp(value["audit_created_at"])
    if audit_created <= created:
        raise ToolError("INVALID_FIXTURE")
    file, batch, job = value["file"], value["import_batch"], value["job"]
    if (type(file) is not dict or set(file) != FILE_KEYS
            or file["storage_key"] != env_seed.STORAGE_KEY or file["filename"] != "parity-fixed.pdf"):
        raise ToolError("INVALID_FIXTURE")
    if type(batch) is not dict or set(batch) != BATCH_KEYS or batch["source"] != "local_upload":
        raise ToolError("INVALID_FIXTURE")
    if (type(job) is not dict or set(job) != JOB_KEYS or job["job_type"] != "initial_import"
            or job["status"] != "succeeded" or job["stage"] != "embedding"):
        raise ToolError("INVALID_FIXTURE")
    _stamp(job["started_at"]), _stamp(job["finished_at"])
    papers, questions = value["papers"], value["questions"]
    if (type(papers) is not list or len(papers) != 3
            or type(questions) is not list or len(questions) != 2):
        raise ToolError("INVALID_FIXTURE")
    if [paper["exam_year"] for paper in papers] != [2025, 2025, None]:
        raise ToolError("INVALID_FIXTURE")
    if [paper["with_pdf"] for paper in papers] != [True, False, False]:
        raise ToolError("INVALID_FIXTURE")
    if [paper["job_id"] is not None for paper in papers] != [True, False, False]:
        raise ToolError("INVALID_FIXTURE")
    for paper in papers:
        if (type(paper) is not dict or set(paper) != PAPER_KEYS or not paper["paper_title"]
                or type(paper["relation"]) is not dict or set(paper["relation"]) != RELATION_KEYS
                or paper["relation"]["question_id"] != questions[0]["id"]
                or paper["relation"]["question_no"] != "3"
                or paper["relation"]["source_order"] != 1):
            raise ToolError("INVALID_FIXTURE")
        _stamp(paper["created_at"]), _stamp(paper["updated_at"])
    for index, question in enumerate(questions):
        if (type(question) is not dict or set(question) != QUESTION_KEYS or question["version"] != 1
                or question["quality_status"] != "active" or question["subject"] != "math"
                or re.fullmatch(r"[0-9a-f]{64}", question["content_fingerprint"]) is None):
            raise ToolError("INVALID_FIXTURE")
        _stamp(question["created_at"]), _stamp(question["updated_at"])
        if index == 0 and not question["stem_text"].startswith("3."):
            raise ToolError("INVALID_FIXTURE")
    if questions[0]["created_by_job_id"] != job["id"] or questions[1]["created_by_job_id"] is not None:
        raise ToolError("INVALID_FIXTURE")
    if questions[1]["id"] in {paper["relation"]["question_id"] for paper in papers}:
        raise ToolError("INVALID_FIXTURE")
    artifacts = value["artifacts"]
    if type(artifacts) is not list or len(artifacts) != 3 or any(
            type(item) is not dict or set(item) != ARTIFACT_KEYS for item in artifacts):
        raise ToolError("INVALID_FIXTURE")
    references = value["figure_references"]
    if (type(references) is not list or len(references) != 3
            or [item["role"] for item in references] != ROLES
            or [item["position"] for item in references] != [0, 1, 2]
            or any(type(item) is not dict or set(item) != REFERENCE_KEYS for item in references)
            or any(item["question_id"] != questions[0]["id"] for item in references)):
        raise ToolError("INVALID_FIXTURE")
    events = value["audit_events"]
    if (type(events) is not list or len(events) != 2
            or any(type(item) is not dict or set(item) != AUDIT_KEYS for item in events)
            or [item["action"] for item in events] != ["updated", "reviewed"]
            or any(item["entity_type"] != "question" or item["entity_id"] != questions[0]["id"]
                   or item["question_id"] != questions[0]["id"]
                   or item["paper_id"] != papers[0]["id"] for item in events)):
        raise ToolError("INVALID_FIXTURE")
    # 同一 import_job 下 (artifact_type, artifact_version) 唯一，样本必须满足该约束。
    if len({(item["artifact_type"], item["artifact_version"]) for item in artifacts}) != len(artifacts):
        raise ToolError("INVALID_FIXTURE")
    ids = [file["id"], batch["id"], job["id"]]
    ids += [paper["id"] for paper in papers] + [paper["relation"]["id"] for paper in papers]
    ids += [question["id"] for question in questions]
    ids += [item["id"] for item in artifacts] + [item["id"] for item in events]
    parsed = [str(uuid.UUID(item)) for item in ids]
    if len(set(parsed)) != len(parsed):
        raise ToolError("INVALID_FIXTURE")


def identity(cursor) -> None:
    """校验当前库与用户属于允许身份，否则抛 WRONG_DATABASE。"""
    cursor.execute("SELECT current_database(), current_user")
    if cursor.fetchone() not in IDENTITIES:
        raise ToolError("WRONG_DATABASE")


def _json(value):
    """JSONB 非空值按规范 JSON 文本绑定；None 保持 SQL NULL。"""
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def seed(connection, storage, value) -> dict:
    """校验夹具后在空库按外键顺序写入文件、批次、论文、题目与审计行。"""
    value = checked(value)
    file, batch, job = value["file"], value["import_batch"], value["job"]
    papers, questions = value["papers"], value["questions"]
    pdf = env_seed.build_pdf()
    digest = hashlib.sha256(pdf).hexdigest()
    created_file = False
    path = None
    try:
        with connection.cursor() as cursor:
            identity(cursor)
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT count(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            # 空表重放也要固定 Identity 编号，使 q=1 用例与 readback 不依赖历史尝试。
            cursor.execute("ALTER SEQUENCE questions_question_number_seq RESTART WITH 1")
            path = env_seed._location(storage, file["storage_key"], create_parent=True)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
                           "wb") as output:
                created_file = True
                output.write(pdf)
            cursor.execute(FILE_INSERT, (file["id"], file["storage_key"], file["filename"],
                                         len(pdf), digest, value["created_at"]))
            cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"], batch["source"],
                                          value["created_at"], value["created_at"]))
            for paper in papers:
                cursor.execute(PAPER_INSERT, (
                    paper["id"], paper["paper_title"],
                    file["id"] if paper["with_pdf"] else None,
                    digest if paper["with_pdf"] else None,
                    paper["created_at"], paper["updated_at"],
                    paper["exam_year"], paper["region"], paper["exam_type"]))
            cursor.execute(JOB_INSERT, (job["id"], batch["id"], papers[0]["id"], job["job_type"],
                                        job["status"], job["stage"], value["created_at"],
                                        value["created_at"], job["started_at"], job["finished_at"]))
            for paper in papers:
                if paper["job_id"] is not None:
                    cursor.execute(POINTER_UPDATE, (paper["job_id"], paper["job_id"], paper["id"]))
            for question in questions:
                cursor.execute(QUESTION_INSERT, (
                    question["id"], question["question_type"], question["stem_text"],
                    _json(question["options_json"]), question["answer_text"],
                    question["solution_text"], _json(question["formulas"]), _json(question["figures"]),
                    question["content_fingerprint"], question["subject"], question["stage"],
                    question["grade"], _json(question["knowledge_points"]),
                    question["difficulty_score"], question["difficulty_label"],
                    question["quality_status"], question["version"], question["created_at"],
                    question["updated_at"], question["created_by_job_id"]))
            for paper in papers:
                relation = paper["relation"]
                cursor.execute(RELATION_INSERT, (
                    relation["id"], paper["id"], relation["question_id"], relation["source_order"],
                    relation["question_no"], relation["linked_by_job_id"], paper["created_at"]))
            for artifact in value["artifacts"]:
                cursor.execute(ARTIFACT_INSERT, (
                    artifact["id"], job["id"], file["id"], artifact["stage"],
                    artifact["artifact_type"], artifact["artifact_version"], artifact["checksum"],
                    _json(artifact["metadata"]), value["created_at"]))
            for reference in value["figure_references"]:
                cursor.execute(REFERENCE_INSERT, (
                    reference["question_id"], reference["position"], reference["artifact_id"],
                    reference["path"], reference["role"]))
            for event in value["audit_events"]:
                cursor.execute(AUDIT_INSERT, (
                    event["id"], event["entity_type"], event["entity_id"], event["question_id"],
                    event["paper_id"], event["action"], event["actor_user_id"], event["actor_role"],
                    event["request_id"], event["trace_id"], _json(event["changes"]),
                    _json(event["identity_summary"]), event["reason"], _json(event["evidence"]),
                    event["import_job_id"], event["candidate_id"], event["rule_version"],
                    event["embedding_model"], event["embedding_version"],
                    event["review_policy_version"], value["audit_created_at"]))
        connection.commit()
    except Exception:
        connection.rollback()
        if created_file:
            path.unlink()
        raise
    return {"status": "ok"}


def _iso(value):
    return None if value is None else env_seed._iso(value)


def _expected(value):
    """样本声明的期望行；readback 只与这些声明比较，不从数据库反推期望。"""
    file, batch, job = value["file"], value["import_batch"], value["job"]
    papers, questions = value["papers"], value["questions"]
    pdf = env_seed.build_pdf()
    digest = hashlib.sha256(pdf).hexdigest()
    return {
        "files": [{"id": file["id"], "storage_key": file["storage_key"],
                   "original_filename": file["filename"], "mime_type": "application/pdf",
                   "size_bytes": len(pdf), "sha256": digest, "file_type": "standard_pdf",
                   "created_at": value["created_at"]}],
        "import_batches": [{"id": batch["id"], "created_by": batch["created_by"],
                            "source": batch["source"], "input_payload": {},
                            "created_at": value["created_at"],
                            "updated_at": value["created_at"]}],
        "import_jobs": [{"id": job["id"], "batch_id": batch["id"], "paper_id": papers[0]["id"],
                         "job_type": job["job_type"], "status": job["status"],
                         "current_stage": job["stage"], "progress": 1.0, "error_code": None,
                         "parent_job_id": None, "stage_states": {}, "stage_inputs": {},
                         "stage_outputs": {}, "started_at": job["started_at"],
                         "finished_at": job["finished_at"], "created_at": value["created_at"],
                         "updated_at": value["created_at"]}],
        "papers": [{"id": paper["id"], "paper_title": paper["paper_title"],
                    "source_provider": "local_upload", "subject": "math",
                    "standard_file_id": file["id"] if paper["with_pdf"] else None,
                    "content_hash": digest if paper["with_pdf"] else None, "version": 1,
                    "created_at": paper["created_at"], "updated_at": paper["updated_at"],
                    "source_external_id": None, "source_url": None, "canonical_url": None,
                    "source_title": None, "original_filename": None, "stage": None, "grade": None,
                    "semester": None, "exam_year": paper["exam_year"], "region": paper["region"],
                    "exam_type": paper["exam_type"], "current_result_job_id": paper["job_id"],
                    "created_by_job_id": paper["job_id"]} for paper in papers],
        "questions": [{**question, "question_number": index + 1}
                      for index, question in enumerate(questions)],
        "paper_questions": [{"id": paper["relation"]["id"], "paper_id": paper["id"],
                             "question_id": paper["relation"]["question_id"], "candidate_id": None,
                             "source_order": paper["relation"]["source_order"],
                             "question_no": paper["relation"]["question_no"], "page_range": None,
                             "markdown_span": None, "block_ids": None, "source_evidence": None,
                             "linked_by_job_id": paper["relation"]["linked_by_job_id"],
                             "created_at": paper["created_at"]} for paper in papers],
        "processing_artifacts": [{**artifact, "import_job_id": job["id"], "file_id": file["id"],
                                  "created_at": value["created_at"]}
                                 for artifact in value["artifacts"]],
        "question_figure_references": list(value["figure_references"]),
        "audit_events": [{**event, "created_at": value["audit_created_at"]}
                         for event in value["audit_events"]],
    }


_SELECTS = {
    "files": ("SELECT id::text, storage_key, original_filename, mime_type, size_bytes, sha256, "
              "file_type, created_at FROM files ORDER BY id::text",
              ("id", "storage_key", "original_filename", "mime_type", "size_bytes", "sha256",
               "file_type", "created_at"), ("created_at",)),
    "import_batches": ("SELECT id::text, created_by::text, source, input_payload, created_at, "
                       "updated_at FROM import_batches ORDER BY id::text",
                       ("id", "created_by", "source", "input_payload", "created_at", "updated_at"),
                       ("created_at", "updated_at")),
    "import_jobs": ("SELECT id::text, batch_id::text, paper_id::text, job_type::text, status::text, "
                    "current_stage::text, progress::float8, error_code, parent_job_id::text, "
                    "stage_states, stage_inputs, stage_outputs, started_at, finished_at, created_at, "
                    "updated_at FROM import_jobs ORDER BY id::text",
                    ("id", "batch_id", "paper_id", "job_type", "status", "current_stage", "progress",
                     "error_code", "parent_job_id", "stage_states", "stage_inputs", "stage_outputs",
                     "started_at", "finished_at", "created_at", "updated_at"),
                    ("started_at", "finished_at", "created_at", "updated_at")),
    "papers": ("SELECT id::text, paper_title, source_provider, subject, standard_file_id::text, "
               "content_hash, version, created_at, updated_at, source_external_id, source_url, "
               "canonical_url, source_title, original_filename, stage, grade, semester, exam_year, "
               "region, exam_type, current_result_job_id::text, created_by_job_id::text "
               "FROM papers ORDER BY id::text",
               ("id", "paper_title", "source_provider", "subject", "standard_file_id",
                "content_hash", "version", "created_at", "updated_at", "source_external_id",
                "source_url", "canonical_url", "source_title", "original_filename", "stage", "grade",
                "semester", "exam_year", "region", "exam_type", "current_result_job_id",
                "created_by_job_id"), ("created_at", "updated_at")),
    "questions": ("SELECT id::text, question_number, question_type::text, stem_text, options_json, "
                  "answer_text, solution_text, formulas, figures, content_fingerprint, subject, "
                  "stage, grade, knowledge_points, difficulty_score, difficulty_label, "
                  "quality_status::text, version, created_at, updated_at, created_by_job_id::text "
                  "FROM questions ORDER BY question_number",
                  ("id", "question_number", "question_type", "stem_text", "options_json",
                   "answer_text", "solution_text", "formulas", "figures", "content_fingerprint",
                   "subject", "stage", "grade", "knowledge_points", "difficulty_score",
                   "difficulty_label", "quality_status", "version", "created_at", "updated_at",
                   "created_by_job_id"), ("created_at", "updated_at")),
    "paper_questions": ("SELECT id::text, paper_id::text, question_id::text, candidate_id::text, "
                        "source_order, question_no, page_range, markdown_span, block_ids, "
                        "source_evidence, linked_by_job_id::text, created_at "
                        "FROM paper_questions ORDER BY id::text",
                        ("id", "paper_id", "question_id", "candidate_id", "source_order",
                         "question_no", "page_range", "markdown_span", "block_ids",
                         "source_evidence", "linked_by_job_id", "created_at"), ("created_at",)),
    "processing_artifacts": ("SELECT id::text, import_job_id::text, file_id::text, stage::text, "
                             "artifact_type, artifact_version, checksum, metadata, created_at "
                             "FROM processing_artifacts ORDER BY id::text",
                             ("id", "import_job_id", "file_id", "stage", "artifact_type",
                              "artifact_version", "checksum", "metadata", "created_at"),
                             ("created_at",)),
    "question_figure_references": ("SELECT question_id::text, position, artifact_id::text, path, role "
                                   "FROM question_figure_references "
                                   "ORDER BY question_id::text, position",
                                   ("question_id", "position", "artifact_id", "path", "role"), ()),
    "audit_events": ("SELECT id::text, entity_type, entity_id::text, question_id::text, "
                     "paper_id::text, action, actor_user_id::text, actor_role, request_id, trace_id, "
                     "changes, identity_summary, reason, evidence, import_job_id::text, "
                     "candidate_id::text, rule_version, embedding_model, embedding_version, "
                     "review_policy_version, created_at FROM audit_events ORDER BY id::text",
                     ("id", "entity_type", "entity_id", "question_id", "paper_id", "action",
                      "actor_user_id", "actor_role", "request_id", "trace_id", "changes",
                      "identity_summary", "reason", "evidence", "import_job_id", "candidate_id",
                      "rule_version", "embedding_model", "embedding_version",
                      "review_policy_version", "created_at"), ("created_at",)),
}


def readback(connection, storage, value) -> dict:
    """新连接上的独立 SELECT 与读盘；只有实际值进入指纹。"""
    value = checked(value)
    expected = _expected(value)
    with connection.cursor() as cursor:
        identity(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if (not heads or any(type(head) is not str or not head for head in heads)
                or len(set(heads)) != len(heads)):
            raise ToolError("INVALID_SCHEMA_HEADS")
        tables = {}
        for name, (sql, keys, times) in _SELECTS.items():
            cursor.execute(sql)
            rows = [dict(zip(keys, row)) for row in cursor.fetchall()]
            for row in rows:
                for column in times:
                    row[column] = _iso(row[column])
            if rows != expected[name]:
                raise ToolError("SAMPLE_MISMATCH")
            tables[name] = rows
        counts = {}
        for name in EMPTY_TABLES + SIDE_EFFECT_TABLES:
            cursor.execute(f"SELECT count(*) FROM {name}")
            counts[name] = cursor.fetchone()[0]
        if any(counts[name] != len(expected[name]) for name in EMPTY_TABLES):
            raise ToolError("SAMPLE_MISMATCH")
        if any(counts[name] != 0 for name in SIDE_EFFECT_TABLES):
            raise ToolError("SAMPLE_MISMATCH")
        cursor.execute("SELECT count(*) FROM questions WHERE stem_tsv IS NULL")
        generated = cursor.fetchone()[0]
        if generated != 0:
            raise ToolError("SAMPLE_MISMATCH")
    path = env_seed._location(storage, value["file"]["storage_key"])
    try:
        data = env_seed._file_bytes(path)
    except OSError:
        raise ToolError("INVALID_SAMPLE_FILE") from None
    digest = hashlib.sha256(data).hexdigest()
    if data != env_seed.build_pdf() or digest != tables["files"][0]["sha256"]:
        raise ToolError("SAMPLE_MISMATCH")
    if len({row["created_at"] for row in tables["audit_events"]}) != 1:
        raise ToolError("SAMPLE_MISMATCH")
    facts = {"tables": tables, "counts": counts, "generated_stem_tsv": generated,
             "file": {"sha256": digest, "size_bytes": len(data)}}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
