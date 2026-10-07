"""S2-01 题目/试卷关联样本：独立版本，不覆盖阶段 1 的 papers 与 stage1 样本。

样本固定：共享题 Q1（`stem_text` 带原卷题号、version=1）、无来源题 Q2、两份 exam_year=2025
的试卷 P1/P2 同时关联 Q1、exam_year 为 NULL 的 P3 也关联 Q1、题图归属覆盖 stem/solution/NULL、
两条同一时间不同 id 的审计记录。readback 在新连接上核对 UUID、原文、行数与版本。
"""

import base64
import contextlib
import hashlib
import json
import os
import re
import struct
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import env_seed
from .format import canonical_bytes
from .model import ToolError

PROFILE = "questions-v1"
# 一个实现承载两个 profile：questions-v1 是只读查询前态；stage2-edit-v1 在同一前态上
# 追加正式题的旧向量行，供版本化编辑切片复用。默认集仍是 questions-v1。
FIXTURE_FILES = {"questions-v1": "questions.json", "stage2-edit-v1": "stage2-edit.json"}
PROFILES = tuple(FIXTURE_FILES)
FIXTURE = FIXTURE_FILES[PROFILE]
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
EMBEDDING_KEYS = {"id", "question_id", "candidate_id", "embedding_model", "embedding_dimension",
                  "output_dtype", "embedding_version", "content_hash", "coordinates", "created_at"}
EMBEDDING_DIMENSION = 1024
ROLES = ["stem", "solution", None]
EMPTY_TABLES = ("files", "import_batches", "import_jobs", "papers", "questions", "paper_questions",
                "question_figure_references", "processing_artifacts", "audit_events")
SIDE_EFFECT_TABLES = ("question_embeddings", "question_candidates")
# questions-v1 不写向量行，question_embeddings 是必须为空的副作用表；stage2-edit-v1 的
# question_embeddings 是样本行（2 行），只有 question_candidates 仍需断言为空。
EMPTY_SIDE_EFFECT_TABLES = {"questions-v1": SIDE_EFFECT_TABLES,
                            "stage2-edit-v1": ("question_candidates",)}
# reset/truncate 的并集：两个 profile 拥有的全部表，避免新增 profile 时漏表。
RESET_TABLES = tuple(dict.fromkeys(EMPTY_TABLES + SIDE_EFFECT_TABLES))

FILE_INSERT = env_seed.FILE_INSERT
IMAGE_FILE_INSERT = ("INSERT INTO files (id, storage_key, original_filename, mime_type,"
                     " size_bytes, sha256, file_type, created_at)"
                     " VALUES (%s,%s,%s,'image/png',%s,%s,'question_figure',%s)")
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
EMBEDDING_INSERT = ("INSERT INTO question_embeddings(id,question_id,candidate_id,embedding_model,"
                    "embedding_dimension,output_dtype,embedding_version,content_hash,embedding,"
                    "created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s)")

# 1×1 PNG：题图产物的文件行必须是 image/*，且字节要可复现。
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def build_png() -> bytes:
    """返回固定的 1×1 PNG 字节，供题图产物的文件行使用。"""
    return _PNG


def write_aux_file(storage, key: str, data: bytes):
    """在专属 storage 内写附加文件。

    {@code env_seed._location} 只接受那一个标准 PDF key，因此这里按同样的规则（禁止越界、符号链接与覆写）单独实现。
    """
    storage = Path(storage).absolute()
    parts = PurePosixPath(key).parts
    if not parts or ".." in parts or not storage.is_dir() or storage.resolve() != storage:
        raise ToolError("UNSAFE_STORAGE_PATH")
    root = storage.resolve()
    parent = root / parts[0]
    parent.mkdir(mode=0o700, exist_ok=True)
    if parent.is_symlink() or parent.resolve() != root / parts[0] or not parent.is_dir():
        raise ToolError("UNSAFE_STORAGE_PATH")
    target = root.joinpath(*parts)
    if len(parts) > 1:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        raise ToolError("UNSAFE_STORAGE_PATH")
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
                   "wb") as output:
        output.write(data)
    return target


def _profile(value):
    """从样本自身的 fixture_set 取 profile；未知或非样本一律 fail-closed。"""
    if type(value) is not dict or value.get("fixture_set") not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    return value["fixture_set"]


def fixture(profile: str = PROFILE) -> dict:
    """读取指定 profile 的固定夹具 JSON。"""
    if profile not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    path = Path(__file__).parent / "fixtures" / FIXTURE_FILES[profile]
    return json.loads(path.read_text(encoding="utf-8"))


def checked(value, profile: str = PROFILE):
    """只接受与指定 profile 版本化文件一致的样本；结构错误同样拒绝。

    <p>调用方可能用 `loads_strict` 解析同一文件（数字是 `Decimal`），而本模块按 `json.loads` 读取（`float`／`int`），
    两者的数值类型不同。因此按规范字节比较内容，并统一返回**文件自身**的解析结果，避免 `Decimal` 进入向量字面量与
    坐标类型判定。
    """
    if (type(value) is not dict or profile not in FIXTURE_FILES
            or value.get("fixture_set") != profile):
        raise ToolError("INVALID_FIXTURE")
    expected = fixture(profile)
    try:
        same = canonical_bytes(value) == canonical_bytes(expected)
    except ToolError:
        raise ToolError("INVALID_FIXTURE") from None
    if not same:
        raise ToolError("INVALID_FIXTURE")
    try:
        _validate(expected, profile)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise ToolError("INVALID_FIXTURE") from None
    return expected


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ToolError("INVALID_FIXTURE") from None
    if parsed.tzinfo is None:
        raise ToolError("INVALID_FIXTURE")
    return parsed.astimezone(timezone.utc)


def _validate(value, profile: str = PROFILE) -> None:
    if type(value) is not dict or value["fixture_set"] != profile:
        raise ToolError("INVALID_FIXTURE")
    # 公共键集合；stage2-edit-v1 追加向量行与题图产物的图片文件行。
    extra = {"embeddings", "image_file"} if profile == "stage2-edit-v1" else set()
    keys = KEYS | extra
    if set(value) != keys:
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
    if profile == "stage2-edit-v1":
        # 题图产物必须指向 image/* 的文件行；questions-v1 的单文件是标准 PDF，不能用于配图写入。
        image_file = value["image_file"]
        if (type(image_file) is not dict or set(image_file) != FILE_KEYS
                or image_file["storage_key"] == file["storage_key"]
                or image_file["filename"] == file["filename"]):
            raise ToolError("INVALID_FIXTURE")
    if (type(job) is not dict or set(job) != JOB_KEYS or job["job_type"] != "initial_import"
            or job["status"] != "succeeded" or job["stage"] != "embedding"):
        raise ToolError("INVALID_FIXTURE")
    _stamp(job["started_at"]), _stamp(job["finished_at"])
    papers, questions = value["papers"], value["questions"]
    expected_questions = 5 if profile == "stage2-edit-v1" else 2
    if (type(papers) is not list or len(papers) != 3
            or type(questions) is not list or len(questions) != expected_questions):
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
    if profile == "stage2-edit-v1":
        # 6 条引用分两组覆盖 Q1 与 Q5，各按 stem/solution/NULL 的 position 0/1/2 排列。
        if (type(references) is not list or len(references) != 6
                or [item["role"] for item in references] != ROLES * 2
                or [item["position"] for item in references] != [0, 1, 2, 0, 1, 2]
                or any(type(item) is not dict or set(item) != REFERENCE_KEYS for item in references)
                or [item["question_id"] for item in references[:3]] != [questions[0]["id"]] * 3
                or [item["question_id"] for item in references[3:]] != [questions[4]["id"]] * 3):
            raise ToolError("INVALID_FIXTURE")
    elif (type(references) is not list or len(references) != 3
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
    if profile == "stage2-edit-v1":
        ids.append(value["image_file"]["id"])
    ids += [paper["id"] for paper in papers] + [paper["relation"]["id"] for paper in papers]
    ids += [question["id"] for question in questions]
    ids += [item["id"] for item in artifacts] + [item["id"] for item in events]
    if profile == "stage2-edit-v1":
        ids += [embedding["id"] for embedding in value["embeddings"]]
    parsed = [str(uuid.UUID(item)) for item in ids]
    if len(set(parsed)) != len(parsed):
        raise ToolError("INVALID_FIXTURE")
    if profile == "stage2-edit-v1":
        _validate_embeddings(value, {question["id"] for question in questions})


def _validate_embeddings(value, question_ids) -> None:
    """校验 stage2-edit-v1 的旧向量行：维度、稀疏坐标、指向存在的题目且无候选。"""
    embeddings = value["embeddings"]
    if type(embeddings) is not list or len(embeddings) != 2:
        raise ToolError("INVALID_FIXTURE")
    for embedding in embeddings:
        if type(embedding) is not dict or set(embedding) != EMBEDDING_KEYS:
            raise ToolError("INVALID_FIXTURE")
        if (embedding["question_id"] not in question_ids or embedding["candidate_id"] is not None
                or embedding["embedding_dimension"] != EMBEDDING_DIMENSION
                or embedding["output_dtype"] != "float"
                or not embedding["embedding_model"] or not embedding["embedding_version"]
                or re.fullmatch(r"[0-9a-f]{64}", embedding["content_hash"]) is None):
            raise ToolError("INVALID_FIXTURE")
        _vector(embedding["coordinates"])
        _stamp(embedding["created_at"])


def _vector(coordinates) -> list:
    """把 [[index, value], ...] 展开成 1024 维向量；索引必须唯一且在维度内。"""
    values = [0.0] * EMBEDDING_DIMENSION
    seen = set()
    if type(coordinates) is not list:
        raise ToolError("INVALID_FIXTURE")
    for pair in coordinates:
        if type(pair) is not list or len(pair) != 2:
            raise ToolError("INVALID_FIXTURE")
        index, value = pair
        if (type(index) is not int or not 0 <= index < EMBEDDING_DIMENSION or index in seen
                or type(value) not in (int, float) or isinstance(value, bool)):
            raise ToolError("INVALID_FIXTURE")
        seen.add(index)
        values[index] = float(value)
    return values


def _number(value) -> str:
    """按 pgvector 的最短十进制（float4）输出单个分量，如 0.0→0、1.0→1、0.5→0.5。"""
    rounded = struct.unpack("<f", struct.pack("<f", float(value)))[0]
    for precision in range(1, 10):
        text = f"{rounded:.{precision}g}"
        if struct.unpack("<f", struct.pack("<f", float(text)))[0] == rounded:
            return text
    return repr(rounded)


def vector_literal(coordinates) -> str:
    """pgvector 文本字面量；调用方负责 ::vector 转换，与 embedding::text 逐字符一致。"""
    return "[" + ",".join(_number(item) for item in _vector(coordinates)) + "]"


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
    profile = _profile(value)
    value = checked(value, profile)
    file, batch, job = value["file"], value["import_batch"], value["job"]
    papers, questions = value["papers"], value["questions"]
    # 题图产物挂在图片文件行上；questions-v1 没有该行，沿用标准 PDF。
    artifact_file_id = (value["image_file"]["id"] if "image_file" in value else file["id"])
    pdf = env_seed.build_pdf()
    digest = hashlib.sha256(pdf).hexdigest()
    created_files = []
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
                created_files.append(path)
                output.write(pdf)
            cursor.execute(FILE_INSERT, (file["id"], file["storage_key"], file["filename"],
                                         len(pdf), digest, value["created_at"]))
            image_file = value.get("image_file")
            if image_file is not None:
                # 题图产物的文件行：mime 必须是 image/*，否则配图校验会拒绝所有引用。
                png = build_png()
                image_path = write_aux_file(storage, image_file["storage_key"], png)
                created_files.append(image_path)
                cursor.execute(IMAGE_FILE_INSERT, (
                    image_file["id"], image_file["storage_key"], image_file["filename"], len(png),
                    hashlib.sha256(png).hexdigest(), value["created_at"]))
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
                    artifact["id"], job["id"], artifact_file_id, artifact["stage"],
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
            if profile == "stage2-edit-v1":
                # 正式题的旧向量行：题目已写入，按 ::vector 文本字面量入库。
                for embedding in value["embeddings"]:
                    cursor.execute(EMBEDDING_INSERT, (
                        embedding["id"], embedding["question_id"], embedding["candidate_id"],
                        embedding["embedding_model"], embedding["embedding_dimension"],
                        embedding["output_dtype"], embedding["embedding_version"],
                        embedding["content_hash"], vector_literal(embedding["coordinates"]),
                        embedding["created_at"]))
        connection.commit()
    except Exception:
        connection.rollback()
        for created in created_files:
            with contextlib.suppress(OSError):
                created.unlink()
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
    png = build_png()
    files = [{"id": file["id"], "storage_key": file["storage_key"],
              "original_filename": file["filename"], "mime_type": "application/pdf",
              "size_bytes": len(pdf), "sha256": digest, "file_type": "standard_pdf",
              "created_at": value["created_at"]}]
    artifact_file_id = file["id"]
    if "image_file" in value:
        image_file = value["image_file"]
        files.append({"id": image_file["id"], "storage_key": image_file["storage_key"],
                      "original_filename": image_file["filename"], "mime_type": "image/png",
                      "size_bytes": len(png), "sha256": hashlib.sha256(png).hexdigest(),
                      "file_type": "question_figure", "created_at": value["created_at"]})
        artifact_file_id = image_file["id"]
    return {
        "files": files,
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
        "processing_artifacts": [{**artifact, "import_job_id": job["id"],
                                  "file_id": artifact_file_id,
                                  "created_at": value["created_at"]}
                                 for artifact in value["artifacts"]],
        "question_figure_references": list(value["figure_references"]),
        "audit_events": [{**event, "created_at": value["audit_created_at"]}
                         for event in value["audit_events"]],
        "question_embeddings": [
            {**{key: embedding[key] for key in embedding if key != "coordinates"},
             "embedding": vector_literal(embedding["coordinates"])}
            for embedding in value.get("embeddings", [])],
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

# stage2-edit-v1 的旧向量行投影。刻意不并入 _SELECTS：questions-v1 不写向量，把它并进去会改变
# 该 profile 的 readback 事实集，进而改动已批准的 stage2-query-v1 夹具指纹。
EMBEDDING_SELECT = (
    "SELECT id::text, question_id::text, candidate_id::text, embedding_model, "
    "embedding_dimension, output_dtype, embedding_version, content_hash, embedding::text, "
    "created_at FROM question_embeddings ORDER BY id::text",
    ("id", "question_id", "candidate_id", "embedding_model", "embedding_dimension",
     "output_dtype", "embedding_version", "content_hash", "embedding", "created_at"),
    ("created_at",))


def readback(connection, storage, value) -> dict:
    """新连接上的独立 SELECT 与读盘；只有实际值进入指纹。"""
    profile = _profile(value)
    value = checked(value, profile)
    expected = _expected(value)
    empty_side_effects = EMPTY_SIDE_EFFECT_TABLES[profile]
    selects = dict(_SELECTS)
    if "embeddings" in value:
        selects["question_embeddings"] = EMBEDDING_SELECT
    with connection.cursor() as cursor:
        identity(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if (not heads or any(type(head) is not str or not head for head in heads)
                or len(set(heads)) != len(heads)):
            raise ToolError("INVALID_SCHEMA_HEADS")
        tables = {}
        for name, (sql, keys, times) in selects.items():
            cursor.execute(sql)
            rows = [dict(zip(keys, row)) for row in cursor.fetchall()]
            for row in rows:
                for column in times:
                    row[column] = _iso(row[column])
            if rows != expected[name]:
                raise ToolError("SAMPLE_MISMATCH")
            tables[name] = rows
        counts = {}
        for name in RESET_TABLES:
            cursor.execute(f"SELECT count(*) FROM {name}")
            counts[name] = cursor.fetchone()[0]
        if any(counts[name] != len(expected[name]) for name in EMPTY_TABLES):
            raise ToolError("SAMPLE_MISMATCH")
        # 该 profile 必须为空的副作用表；stage2-edit-v1 的向量行是样本行，改按行数核对。
        if any(counts[name] != 0 for name in empty_side_effects):
            raise ToolError("SAMPLE_MISMATCH")
        if any(counts[name] != len(expected[name]) for name in SIDE_EFFECT_TABLES
               if name not in empty_side_effects):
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
