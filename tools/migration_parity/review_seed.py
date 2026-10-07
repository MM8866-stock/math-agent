"""S2-02 审核读取与相似查询样本：独立版本，不覆盖阶段 1 与 S2-01 的样本。

三份夹具集共用同一实现，只改变模型绑定的前态（`binding.state`）：

- `stage2-review-read-v1`：trusted 生效绑定，含 legacy / MinerU 初始 / 重处理 / 取消 /
  历史 / 已取代候选、他人创建的初始候选、重复关联候选与暂定正式题；
- `stage2-review-quarantine-v1`：同一批题目与向量，生效绑定处于 quarantined；
- `stage2-review-unbound-v1`：同一批题目与向量，没有任何生效绑定。

三份都固定 1024 维向量：Q1/Q2/Q3 使用生效绑定版本且两两等距，Q4 使用另一版本，
Q5 无向量行。readback 在新连接上核对行、向量维度与距离，并断言绑定前态。
"""

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import env_seed
from .format import canonical_bytes
from .model import ToolError

PROFILE = "stage2-review-read-v1"
PROFILES = ("stage2-review-read-v1", "stage2-review-quarantine-v1", "stage2-review-unbound-v1",
            "stage2-review-write-v1")
FIXTURE_FILES = {
    "stage2-review-read-v1": "stage2-review-read.json",
    "stage2-review-quarantine-v1": "stage2-review-quarantine.json",
    "stage2-review-unbound-v1": "stage2-review-unbound.json",
    # S2-04 写路径：同一批审核前态，供候选编辑/批准/关联/驳回使用。
    "stage2-review-write-v1": "stage2-review-write.json",
}
EMBEDDING_DIMENSION = 1024
IDENTITIES = (
    ("questionbank_parity", "postgres"),
    ("questionbank_parity", "parity_java_read"),
    ("questionbank_java_test", "test_java"),
    ("questionbank_java_test", "test_java_read"),
)
KEYS = {"fixture_set", "created_at", "review_created_at", "user_id", "other_user_id", "binding",
        "questions", "papers", "batches", "jobs", "candidates", "relations", "embeddings"}
BINDING_KEYS = {"state", "provider", "revision", "binding"}
PROVIDER_KEYS = {"id", "display_name", "provider_type", "api_base_url", "api_style", "api_key_mask",
                 "is_enabled", "version", "created_by", "updated_by", "created_at", "updated_at"}
REVISION_KEYS = {"id", "provider_id", "provider_version", "provider_type", "api_base_url",
                 "api_style", "model_configs", "api_key_mask", "created_by", "created_at"}
BINDING_ROW_KEYS = {"id", "purpose", "provider_id", "provider_revision_id", "model_name",
                    "parameters", "embedding_version", "embedding_namespace_state",
                    "config_version", "is_enabled", "status", "vector_storage_state",
                    "created_by", "updated_by", "created_at", "updated_at"}
QUESTION_KEYS = {"id", "question_type", "stem_text", "options_json", "answer_text", "solution_text",
                 "formulas", "figures", "content_fingerprint", "subject", "stage", "grade",
                 "knowledge_points", "difficulty_score", "difficulty_label", "quality_status",
                 "version", "created_at", "updated_at", "created_by_job_id"}
PAPER_KEYS = {"id", "paper_title", "exam_year", "region", "exam_type", "created_at", "updated_at",
              "current_result_job_id"}
BATCH_KEYS = {"id", "created_by", "source", "created_at", "updated_at"}
JOB_KEYS = {"id", "batch_id", "paper_id", "job_type", "status", "stage", "stage_inputs",
            "stage_states", "stage_outputs", "started_at", "finished_at", "created_at", "updated_at"}
CANDIDATE_KEYS = {"id", "import_job_id", "source_order", "question_no", "page_range",
                  "markdown_span", "block_ids", "split_evidence", "question_type", "stem_text",
                  "options_json", "answer_text", "solution_text", "formulas", "figures",
                  "content_fingerprint", "mineru_metrics", "splitting_metrics",
                  "completeness_metrics", "confidence", "hard_gate_failed", "embedding_status",
                  "status", "duplicate_of_question_id", "duplicate_similarity",
                  "duplicate_evidence", "version", "created_at", "updated_at"}
RELATION_KEYS = {"id", "paper_id", "question_id", "candidate_id", "source_order", "question_no",
                 "created_at"}
EMBEDDING_KEYS = {"id", "question_id", "candidate_id", "embedding_model", "embedding_dimension",
                  "output_dtype", "embedding_version", "content_hash", "coordinates", "created_at"}
STATES = ("trusted", "quarantined")
MINERU_PIPELINE = "mineru-region-v1"
# 真实数据库枚举取值（Alembic 0018/0035 定义），校验与夹具都不得超出：
# 写错枚举值会让 seed 在真实 PostgreSQL 上被拒，而离线测试看不出来。
JOB_TYPES = ("initial_import", "reparse", "resplit")
JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled",
                "skipped_duplicate", "result_deleted", "awaiting_region_review")
CANDIDATE_STATUSES = ("processing", "review_required", "duplicate", "approved", "rejected",
                      "superseded")
QUESTION_TYPES = ("choice", "fill_blank", "subjective", "proof", "unknown")
QUALITY_STATUSES = ("active", "provisional")
EMPTY_TABLES = ("files", "import_batches", "import_jobs", "papers", "questions", "paper_questions",
                "question_candidates", "question_embeddings", "model_providers",
                "model_provider_revisions", "model_bindings")
# EMPTY_TABLES 中没有行投影的表：readback 只断言计数为零（本夹具不写文件行）。
UNPROJECTED_TABLES = ("files",)
SIDE_EFFECT_TABLES = ("question_figure_references", "processing_artifacts", "audit_events")
RESET_CONTROLS_SQL = (
    "INSERT INTO model_purpose_controls (purpose, mode, generation, corpus_revision, active_binding_id) "
    "VALUES ('question_embedding','legacy',0,0,NULL),('llm_analyzer','legacy',0,0,NULL),"
    "('llm_auditor','legacy',0,0,NULL),('mineru_ocr','legacy',0,0,NULL) "
    "ON CONFLICT (purpose) DO NOTHING")

PROVIDER_INSERT = (
    "INSERT INTO model_providers(id,display_name,provider_type,api_base_url,api_style,"
    "headers_ciphertext,api_key_ciphertext,api_key_mask,is_enabled,version,created_by,updated_by,"
    "created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
REVISION_INSERT = (
    "INSERT INTO model_provider_revisions(id,provider_id,provider_version,provider_type,"
    "api_base_url,api_style,headers_ciphertext,model_configs,api_key_ciphertext,api_key_mask,"
    "created_by,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
BINDING_INSERT = (
    "INSERT INTO model_bindings(id,purpose,provider_id,provider_revision_id,model_name,parameters,"
    "embedding_version,embedding_namespace_state,config_version,is_enabled,status,"
    "vector_storage_state,created_by,updated_by,created_at,updated_at) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
BATCH_INSERT = ("INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at) "
                "VALUES (%s,%s,%s,'{}',%s,%s)")
PAPER_INSERT = ("INSERT INTO papers(id,paper_title,source_provider,subject,standard_file_id,"
                "content_hash,version,created_at,updated_at,exam_year,region,exam_type) "
                "VALUES (%s,%s,'local_upload','math',NULL,NULL,1,%s,%s,%s,%s,%s)")
POINTER_UPDATE = "UPDATE papers SET current_result_job_id=%s WHERE id=%s"
JOB_INSERT = ("INSERT INTO import_jobs(id,batch_id,paper_id,job_type,status,current_stage,progress,"
              "stage_states,stage_inputs,stage_outputs,created_at,updated_at,started_at,finished_at) "
              "VALUES (%s,%s,%s,%s,%s,%s,1.0,%s,%s,%s,%s,%s,%s,%s)")
QUESTION_INSERT = ("INSERT INTO questions(id,question_type,stem_text,options_json,answer_text,"
                   "solution_text,formulas,figures,content_fingerprint,subject,stage,grade,"
                   "knowledge_points,difficulty_score,difficulty_label,quality_status,version,"
                   "created_at,updated_at,created_by_job_id) "
                   "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
CANDIDATE_INSERT = (
    "INSERT INTO question_candidates(id,import_job_id,source_order,question_no,page_range,"
    "markdown_span,block_ids,split_evidence,question_type,stem_text,options_json,answer_text,"
    "solution_text,formulas,figures,content_fingerprint,mineru_metrics,splitting_metrics,"
    "completeness_metrics,confidence,hard_gate_failed,embedding_status,status,"
    "duplicate_of_question_id,duplicate_similarity,duplicate_evidence,version,created_at,updated_at) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
RELATION_INSERT = ("INSERT INTO paper_questions(id,paper_id,question_id,candidate_id,source_order,"
                   "question_no,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)")
EMBEDDING_INSERT = ("INSERT INTO question_embeddings(id,question_id,candidate_id,embedding_model,"
                    "embedding_dimension,output_dtype,embedding_version,content_hash,embedding,"
                    "created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s)")


def fixture(profile: str = PROFILE) -> dict:
    """读取指定夹具集的固定 JSON。"""
    if profile not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    path = Path(__file__).parent / "fixtures" / FIXTURE_FILES[profile]
    return json.loads(path.read_text(encoding="utf-8"))


def checked(value) -> dict:
    """只接受与版本化文件一致的样本；结构错误同样拒绝。"""
    if type(value) is not dict or value.get("fixture_set") not in PROFILES:
        raise ToolError("INVALID_FIXTURE")
    expected = fixture(value["fixture_set"])
    # 调用方可能用 loads_strict 解析同一文件（env_seed/java_seed 的精确 Decimal 路径），而本模块
    # 按 json.loads 读取，两者数值类型不同；因此按规范字节比较内容，并统一返回文件自身的解析
    # 结果，避免 Decimal 进入 JSONB 序列化与向量字面量。
    try:
        same = canonical_bytes(value) == canonical_bytes(expected)
    except ToolError:
        raise ToolError("INVALID_FIXTURE") from None
    if not same:
        raise ToolError("INVALID_FIXTURE")
    try:
        _validate(expected)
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


def _ident(value, label):
    """要求值是规范 UUID 文本；label 仅用于调用处可读性。"""
    del label
    if type(value) is not str:
        raise ToolError("INVALID_FIXTURE")
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise ToolError("INVALID_FIXTURE") from None
    return value


def _vector(coordinates):
    """把 [[index, value], ...] 展开成 1024 维向量文本，其余坐标为 0。"""
    values = [0.0] * EMBEDDING_DIMENSION
    seen = set()
    for pair in coordinates:
        if type(pair) is not list or len(pair) != 2:
            raise ToolError("INVALID_FIXTURE")
        index, value = pair
        if type(index) is not int or not 0 <= index < EMBEDDING_DIMENSION or index in seen:
            raise ToolError("INVALID_FIXTURE")
        if type(value) not in (int, float) or isinstance(value, bool):
            raise ToolError("INVALID_FIXTURE")
        seen.add(index)
        values[index] = float(value)
    return values


def vector_literal(coordinates) -> str:
    """pgvector 文本字面量；调用方负责 ::vector 转换。"""
    return "[" + ",".join(repr(item) for item in _vector(coordinates)) + "]"


def _validate(value) -> None:
    if set(value) != KEYS or value["fixture_set"] not in PROFILES:
        raise ToolError("INVALID_FIXTURE")
    created, review = _stamp(value["created_at"]), _stamp(value["review_created_at"])
    if review <= created:
        raise ToolError("INVALID_FIXTURE")
    user, other = _ident(value["user_id"], "user"), _ident(value["other_user_id"], "other")
    if user == other:
        raise ToolError("INVALID_FIXTURE")
    questions = value["questions"]
    if type(questions) is not list or not questions:
        raise ToolError("INVALID_FIXTURE")
    for question in questions:
        if (type(question) is not dict or set(question) != QUESTION_KEYS
                or question["subject"] != "math" or not question["stem_text"]
                or question["quality_status"] not in QUALITY_STATUSES
                or question["question_type"] not in QUESTION_TYPES):
            raise ToolError("INVALID_FIXTURE")
        _ident(question["id"], "question")
        _stamp(question["created_at"]), _stamp(question["updated_at"])
    question_ids = [question["id"] for question in questions]
    if len(set(question_ids)) != len(question_ids):
        raise ToolError("INVALID_FIXTURE")
    _validate_binding(value, question_ids)
    _validate_graph(value, user, other, question_ids)
    _validate_embeddings(value, question_ids)


def _validate_binding(value, question_ids) -> None:
    binding = value["binding"]
    if binding is None:
        return
    if type(binding) is not dict or set(binding) != BINDING_KEYS or binding["state"] not in STATES:
        raise ToolError("INVALID_FIXTURE")
    provider, revision, row = binding["provider"], binding["revision"], binding["binding"]
    if type(provider) is not dict or set(provider) != PROVIDER_KEYS:
        raise ToolError("INVALID_FIXTURE")
    if type(revision) is not dict or set(revision) != REVISION_KEYS:
        raise ToolError("INVALID_FIXTURE")
    if type(row) is not dict or set(row) != BINDING_ROW_KEYS:
        raise ToolError("INVALID_FIXTURE")
    for item in (provider["id"], revision["id"], row["id"]):
        _ident(item, "binding")
    if revision["provider_id"] != provider["id"] or row["provider_id"] != provider["id"]:
        raise ToolError("INVALID_FIXTURE")
    if row["provider_revision_id"] != revision["id"] or revision["provider_version"] != provider["version"]:
        raise ToolError("INVALID_FIXTURE")
    if row["purpose"] != "question_embedding" or row["status"] != "active" or not row["is_enabled"]:
        raise ToolError("INVALID_FIXTURE")
    if row["embedding_namespace_state"] != binding["state"]:
        raise ToolError("INVALID_FIXTURE")
    if row["parameters"].get("dimension") != EMBEDDING_DIMENSION:
        raise ToolError("INVALID_FIXTURE")


def _validate_graph(value, user, other, question_ids) -> None:
    papers, batches, jobs = value["papers"], value["batches"], value["jobs"]
    candidates, relations = value["candidates"], value["relations"]
    for name, rows, keys in (("papers", papers, PAPER_KEYS), ("batches", batches, BATCH_KEYS),
                             ("jobs", jobs, JOB_KEYS), ("candidates", candidates, CANDIDATE_KEYS),
                             ("relations", relations, RELATION_KEYS)):
        if type(rows) is not list or any(type(row) is not dict or set(row) != keys for row in rows):
            raise ToolError("INVALID_FIXTURE")
    paper_ids = [paper["id"] for paper in papers]
    batch_ids = [batch["id"] for batch in batches]
    job_ids = [job["id"] for job in jobs]
    candidate_ids = [candidate["id"] for candidate in candidates]
    for group in (paper_ids, batch_ids, job_ids, candidate_ids):
        if len(set(group)) != len(group):
            raise ToolError("INVALID_FIXTURE")
    if len(question_ids) != len(set(question_ids)):
        raise ToolError("INVALID_FIXTURE")
    for paper in papers:
        _ident(paper["id"], "paper")
        if paper["current_result_job_id"] is not None:
            if paper["current_result_job_id"] not in job_ids:
                raise ToolError("INVALID_FIXTURE")
        _stamp(paper["created_at"]), _stamp(paper["updated_at"])
    for batch in batches:
        _ident(batch["id"], "batch")
        if batch["created_by"] not in (user, other):
            raise ToolError("INVALID_FIXTURE")
        _stamp(batch["created_at"]), _stamp(batch["updated_at"])
    for job in jobs:
        _ident(job["id"], "job")
        if job["batch_id"] not in batch_ids or job["paper_id"] not in paper_ids:
            raise ToolError("INVALID_FIXTURE")
        if job["job_type"] not in JOB_TYPES:
            raise ToolError("INVALID_FIXTURE")
        if job["status"] not in JOB_STATUSES:
            raise ToolError("INVALID_FIXTURE")
        _stamp(job["created_at"]), _stamp(job["updated_at"])
    for candidate in candidates:
        _ident(candidate["id"], "candidate")
        if candidate["import_job_id"] not in job_ids:
            raise ToolError("INVALID_FIXTURE")
        if candidate["status"] not in CANDIDATE_STATUSES:
            raise ToolError("INVALID_FIXTURE")
        if candidate["duplicate_of_question_id"] is not None:
            if candidate["duplicate_of_question_id"] not in question_ids:
                raise ToolError("INVALID_FIXTURE")
        _stamp(candidate["created_at"]), _stamp(candidate["updated_at"])
    for relation in relations:
        _ident(relation["id"], "relation")
        if relation["paper_id"] not in paper_ids or relation["question_id"] not in question_ids:
            raise ToolError("INVALID_FIXTURE")
        if relation["candidate_id"] is not None and relation["candidate_id"] not in candidate_ids:
            raise ToolError("INVALID_FIXTURE")
        _stamp(relation["created_at"])
    if value["fixture_set"] == PROFILE and not (papers and batches and jobs and candidates):
        raise ToolError("INVALID_FIXTURE")


def _validate_embeddings(value, question_ids) -> None:
    embeddings = value["embeddings"]
    if type(embeddings) is not list or not embeddings:
        raise ToolError("INVALID_FIXTURE")
    seen = set()
    versions = set()
    for embedding in embeddings:
        if type(embedding) is not dict or set(embedding) != EMBEDDING_KEYS:
            raise ToolError("INVALID_FIXTURE")
        _ident(embedding["id"], "embedding")
        if embedding["question_id"] not in question_ids or embedding["candidate_id"] is not None:
            raise ToolError("INVALID_FIXTURE")
        if embedding["embedding_dimension"] != EMBEDDING_DIMENSION or embedding["output_dtype"] != "float":
            raise ToolError("INVALID_FIXTURE")
        if not embedding["embedding_version"] or not embedding["content_hash"]:
            raise ToolError("INVALID_FIXTURE")
        _vector(embedding["coordinates"])
        _stamp(embedding["created_at"])
        key = (embedding["question_id"], embedding["embedding_version"])
        if key in seen:
            raise ToolError("INVALID_FIXTURE")
        seen.add(key)
        versions.add(embedding["embedding_version"])
    binding = value["binding"]
    if binding is not None:
        active = binding["binding"]["embedding_version"]
        if active not in versions:
            raise ToolError("INVALID_FIXTURE")
        if len(versions) < 2:
            raise ToolError("INVALID_FIXTURE")


def identity(cursor) -> None:
    """校验当前库与用户属于允许身份，否则抛 WRONG_DATABASE。"""
    cursor.execute("SELECT current_database(), current_user")
    if cursor.fetchone() not in IDENTITIES:
        raise ToolError("WRONG_DATABASE")


def _json(value):
    """JSONB 非空值按规范 JSON 文本绑定；None 保持 SQL NULL。"""
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _payload(value):
    """模型密钥密文只按固定字节写入；不含真实秘密，也不从夹具取文本。"""
    return b"parity-review-ciphertext"


def seed(connection, storage, value) -> dict:
    """校验夹具后在空库按外键顺序写入绑定、批次、试卷、任务、题目、候选与向量。"""
    value = checked(value)
    binding = value["binding"]
    try:
        with connection.cursor() as cursor:
            identity(cursor)
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT count(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            # 空表重放也要固定 Identity 编号，使 readback 不依赖历史尝试。
            cursor.execute("ALTER SEQUENCE questions_question_number_seq RESTART WITH 1")
            if binding is not None:
                provider, revision, row = binding["provider"], binding["revision"], binding["binding"]
                cursor.execute(PROVIDER_INSERT, (
                    provider["id"], provider["display_name"], provider["provider_type"],
                    provider["api_base_url"], provider["api_style"], _payload(value),
                    _payload(value), provider["api_key_mask"], provider["is_enabled"],
                    provider["version"], provider["created_by"], provider["updated_by"],
                    provider["created_at"], provider["updated_at"]))
                cursor.execute(REVISION_INSERT, (
                    revision["id"], revision["provider_id"], revision["provider_version"],
                    revision["provider_type"], revision["api_base_url"], revision["api_style"],
                    _payload(value), _json(revision["model_configs"]), _payload(value),
                    revision["api_key_mask"], revision["created_by"], revision["created_at"]))
                cursor.execute(BINDING_INSERT, (
                    row["id"], row["purpose"], row["provider_id"], row["provider_revision_id"],
                    row["model_name"], _json(row["parameters"]), row["embedding_version"],
                    row["embedding_namespace_state"], row["config_version"], row["is_enabled"],
                    row["status"], row["vector_storage_state"], row["created_by"],
                    row["updated_by"], row["created_at"], row["updated_at"]))
            for batch in value["batches"]:
                cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"], batch["source"],
                                              batch["created_at"], batch["updated_at"]))
            for paper in value["papers"]:
                cursor.execute(PAPER_INSERT, (
                    paper["id"], paper["paper_title"], paper["created_at"], paper["updated_at"],
                    paper["exam_year"], paper["region"], paper["exam_type"]))
            for job in value["jobs"]:
                cursor.execute(JOB_INSERT, (
                    job["id"], job["batch_id"], job["paper_id"], job["job_type"], job["status"],
                    job["stage"], _json(job["stage_states"]), _json(job["stage_inputs"]),
                    _json(job["stage_outputs"]), job["created_at"], job["updated_at"],
                    job["started_at"], job["finished_at"]))
            for paper in value["papers"]:
                if paper["current_result_job_id"] is not None:
                    cursor.execute(POINTER_UPDATE, (paper["current_result_job_id"], paper["id"]))
            for question in value["questions"]:
                cursor.execute(QUESTION_INSERT, (
                    question["id"], question["question_type"], question["stem_text"],
                    _json(question["options_json"]), question["answer_text"],
                    question["solution_text"], _json(question["formulas"]),
                    _json(question["figures"]), question["content_fingerprint"],
                    question["subject"], question["stage"], question["grade"],
                    _json(question["knowledge_points"]), question["difficulty_score"],
                    question["difficulty_label"], question["quality_status"], question["version"],
                    question["created_at"], question["updated_at"], question["created_by_job_id"]))
            for candidate in value["candidates"]:
                cursor.execute(CANDIDATE_INSERT, (
                    candidate["id"], candidate["import_job_id"], candidate["source_order"],
                    candidate["question_no"], _json(candidate["page_range"]),
                    _json(candidate["markdown_span"]), _json(candidate["block_ids"]),
                    _json(candidate["split_evidence"]), candidate["question_type"],
                    candidate["stem_text"], _json(candidate["options_json"]),
                    candidate["answer_text"], candidate["solution_text"],
                    _json(candidate["formulas"]), _json(candidate["figures"]),
                    candidate["content_fingerprint"], _json(candidate["mineru_metrics"]),
                    _json(candidate["splitting_metrics"]), _json(candidate["completeness_metrics"]),
                    candidate["confidence"], candidate["hard_gate_failed"],
                    candidate["embedding_status"], candidate["status"],
                    candidate["duplicate_of_question_id"], candidate["duplicate_similarity"],
                    _json(candidate["duplicate_evidence"]), candidate["version"],
                    candidate["created_at"], candidate["updated_at"]))
            for relation in value["relations"]:
                cursor.execute(RELATION_INSERT, (
                    relation["id"], relation["paper_id"], relation["question_id"],
                    relation["candidate_id"], relation["source_order"], relation["question_no"],
                    relation["created_at"]))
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
        raise
    return {"status": "ok"}


def _iso(value):
    return None if value is None else env_seed._iso(value)


_SELECTS = {
    "model_providers": (
        "SELECT id::text, display_name, provider_type, api_base_url, api_style, "
        "encode(api_key_ciphertext,'hex'), api_key_mask, is_enabled, version, created_by::text, "
        "updated_by::text, created_at, updated_at FROM model_providers ORDER BY id::text",
        ("id", "display_name", "provider_type", "api_base_url", "api_style", "ciphertext_hex",
         "key_mask", "is_enabled", "version", "created_by", "updated_by", "created_at",
         "updated_at"),
        ("created_at", "updated_at")),
    "model_provider_revisions": (
        "SELECT id::text, provider_id::text, provider_version, provider_type, api_base_url, "
        "api_style, model_configs, api_key_mask, created_by::text, created_at "
        "FROM model_provider_revisions ORDER BY id::text",
        ("id", "provider_id", "provider_version", "provider_type", "api_base_url", "api_style",
         "model_configs", "key_mask", "created_by", "created_at"), ("created_at",)),
    "model_bindings": (
        "SELECT id::text, purpose, provider_id::text, provider_revision_id::text, model_name, "
        "parameters, embedding_version, embedding_namespace_state, config_version, is_enabled, "
        "status::text, vector_storage_state, created_by::text, updated_by::text, created_at, "
        "updated_at FROM model_bindings ORDER BY id::text",
        ("id", "purpose", "provider_id", "provider_revision_id", "model_name", "parameters",
         "embedding_version", "embedding_namespace_state", "config_version", "is_enabled", "status",
         "vector_storage_state", "created_by", "updated_by", "created_at", "updated_at"),
        ("created_at", "updated_at")),
    "import_batches": (
        "SELECT id::text, created_by::text, source, input_payload, created_at, updated_at "
        "FROM import_batches ORDER BY id::text",
        ("id", "created_by", "source", "input_payload", "created_at", "updated_at"),
        ("created_at", "updated_at")),
    "papers": (
        "SELECT id::text, paper_title, exam_year, region, exam_type, created_at, updated_at, "
        "current_result_job_id::text FROM papers ORDER BY id::text",
        ("id", "paper_title", "exam_year", "region", "exam_type", "created_at", "updated_at",
         "current_result_job_id"), ("created_at", "updated_at")),
    "import_jobs": (
        "SELECT id::text, batch_id::text, paper_id::text, job_type::text, status::text, "
        "current_stage::text, stage_states, stage_inputs, stage_outputs, started_at, finished_at, "
        "created_at, updated_at FROM import_jobs ORDER BY id::text",
        ("id", "batch_id", "paper_id", "job_type", "status", "stage", "stage_states",
         "stage_inputs", "stage_outputs", "started_at", "finished_at", "created_at", "updated_at"),
        ("started_at", "finished_at", "created_at", "updated_at")),
    "questions": (
        "SELECT id::text, question_number, question_type::text, stem_text, options_json, "
        "answer_text, solution_text, formulas, figures, content_fingerprint, subject, stage, grade, "
        "knowledge_points, difficulty_score, difficulty_label, quality_status::text, version, "
        "created_at, updated_at, created_by_job_id::text FROM questions ORDER BY question_number",
        ("id", "question_number", "question_type", "stem_text", "options_json", "answer_text",
         "solution_text", "formulas", "figures", "content_fingerprint", "subject", "stage", "grade",
         "knowledge_points", "difficulty_score", "difficulty_label", "quality_status", "version",
         "created_at", "updated_at", "created_by_job_id"), ("created_at", "updated_at")),
    "question_candidates": (
        "SELECT id::text, import_job_id::text, source_order, question_no, page_range, markdown_span, "
        "block_ids, split_evidence, question_type::text, stem_text, options_json, answer_text, "
        "solution_text, formulas, figures, content_fingerprint, mineru_metrics, splitting_metrics, "
        "completeness_metrics, confidence::text, hard_gate_failed, embedding_status, status::text, "
        "duplicate_of_question_id::text, duplicate_similarity::text, duplicate_evidence, version, "
        "created_at, updated_at FROM question_candidates ORDER BY id::text",
        ("id", "import_job_id", "source_order", "question_no", "page_range", "markdown_span",
         "block_ids", "split_evidence", "question_type", "stem_text", "options_json", "answer_text",
         "solution_text", "formulas", "figures", "content_fingerprint", "mineru_metrics",
         "splitting_metrics", "completeness_metrics", "confidence", "hard_gate_failed",
         "embedding_status", "status", "duplicate_of_question_id", "duplicate_similarity",
         "duplicate_evidence", "version", "created_at", "updated_at"), ("created_at", "updated_at")),
    "paper_questions": (
        "SELECT id::text, paper_id::text, question_id::text, candidate_id::text, source_order, "
        "question_no, created_at FROM paper_questions ORDER BY id::text",
        ("id", "paper_id", "question_id", "candidate_id", "source_order", "question_no",
         "created_at"), ("created_at",)),
    "question_embeddings": (
        "SELECT id::text, question_id::text, candidate_id::text, embedding_model, "
        "embedding_dimension, output_dtype, embedding_version, content_hash, created_at "
        "FROM question_embeddings ORDER BY id::text",
        ("id", "question_id", "candidate_id", "embedding_model", "embedding_dimension",
         "output_dtype", "embedding_version", "content_hash", "created_at"), ("created_at",)),
}


def _expected(value):
    """样本声明的期望行；readback 只与这些声明比较，不从数据库反推期望。"""
    binding = value["binding"]
    expected = {name: [] for name in _SELECTS}
    if binding is not None:
        provider, revision, row = binding["provider"], binding["revision"], binding["binding"]
        expected["model_providers"].append({
            "id": provider["id"], "display_name": provider["display_name"],
            "provider_type": provider["provider_type"], "api_base_url": provider["api_base_url"],
            "api_style": provider["api_style"],
            "ciphertext_hex": _payload(value).hex(), "key_mask": provider["api_key_mask"],
            "is_enabled": provider["is_enabled"], "version": provider["version"],
            "created_by": provider["created_by"], "updated_by": provider["updated_by"],
            "created_at": provider["created_at"], "updated_at": provider["updated_at"]})
        expected["model_provider_revisions"].append({
            "id": revision["id"], "provider_id": revision["provider_id"],
            "provider_version": revision["provider_version"],
            "provider_type": revision["provider_type"], "api_base_url": revision["api_base_url"],
            "api_style": revision["api_style"], "model_configs": revision["model_configs"],
            "key_mask": revision["api_key_mask"], "created_by": revision["created_by"],
            "created_at": revision["created_at"]})
        expected["model_bindings"].append({
            "id": row["id"], "purpose": row["purpose"], "provider_id": row["provider_id"],
            "provider_revision_id": row["provider_revision_id"], "model_name": row["model_name"],
            "parameters": row["parameters"], "embedding_version": row["embedding_version"],
            "embedding_namespace_state": row["embedding_namespace_state"],
            "config_version": row["config_version"], "is_enabled": row["is_enabled"],
            "status": row["status"], "vector_storage_state": row["vector_storage_state"],
            "created_by": row["created_by"], "updated_by": row["updated_by"],
            "created_at": row["created_at"], "updated_at": row["updated_at"]})
    for batch in value["batches"]:
        expected["import_batches"].append({
            "id": batch["id"], "created_by": batch["created_by"], "source": batch["source"],
            "input_payload": {}, "created_at": batch["created_at"],
            "updated_at": batch["updated_at"]})
    for paper in value["papers"]:
        expected["papers"].append({
            "id": paper["id"], "paper_title": paper["paper_title"], "exam_year": paper["exam_year"],
            "region": paper["region"], "exam_type": paper["exam_type"],
            "created_at": paper["created_at"], "updated_at": paper["updated_at"],
            "current_result_job_id": paper["current_result_job_id"]})
    for job in value["jobs"]:
        expected["import_jobs"].append({
            "id": job["id"], "batch_id": job["batch_id"], "paper_id": job["paper_id"],
            "job_type": job["job_type"], "status": job["status"], "stage": job["stage"],
            "stage_states": job["stage_states"], "stage_inputs": job["stage_inputs"],
            "stage_outputs": job["stage_outputs"], "started_at": job["started_at"],
            "finished_at": job["finished_at"], "created_at": job["created_at"],
            "updated_at": job["updated_at"]})
    for index, question in enumerate(value["questions"]):
        expected["questions"].append({**question, "question_number": index + 1})
    for candidate in value["candidates"]:
        expected["question_candidates"].append({**candidate})
    for relation in value["relations"]:
        expected["paper_questions"].append({**relation})
    for embedding in value["embeddings"]:
        expected["question_embeddings"].append({
            "id": embedding["id"], "question_id": embedding["question_id"],
            "candidate_id": embedding["candidate_id"],
            "embedding_model": embedding["embedding_model"],
            "embedding_dimension": embedding["embedding_dimension"],
            "output_dtype": embedding["output_dtype"],
            "embedding_version": embedding["embedding_version"],
            "content_hash": embedding["content_hash"], "created_at": embedding["created_at"]})
    return expected


def readback(connection, storage, value) -> dict:
    """新连接上的独立 SELECT 与向量核验；只有实际值进入指纹。"""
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
        # 行投影覆盖的表逐表核行数；未投影的表只允许为空；漏登记的表 fail-closed。
        if any(name not in expected and name not in UNPROJECTED_TABLES for name in EMPTY_TABLES):
            raise ToolError("SAMPLE_MISMATCH")
        if any(counts[name] != len(expected[name]) for name in EMPTY_TABLES if name in expected):
            raise ToolError("SAMPLE_MISMATCH")
        if any(counts[name] != 0 for name in UNPROJECTED_TABLES):
            raise ToolError("SAMPLE_MISMATCH")
        if any(counts[name] != 0 for name in SIDE_EFFECT_TABLES):
            raise ToolError("SAMPLE_MISMATCH")
        cursor.execute("SELECT count(*) FROM questions WHERE stem_tsv IS NULL")
        generated = cursor.fetchone()[0]
        if generated != 0:
            raise ToolError("SAMPLE_MISMATCH")
        vectors = _verify_vectors(cursor, value)
        binding = _verify_binding(cursor, value)
    facts = {"tables": tables, "counts": counts, "generated_stem_tsv": generated,
             "vectors": vectors, "binding": binding}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}


def _verify_vectors(cursor, value) -> list:
    """核每个向量行的维度与坐标，并把声明坐标记入指纹。"""
    facts = []
    for embedding in value["embeddings"]:
        # 用 L2 距离：它为零等价于逐元素相等。余弦距离对同向不同模长的向量仍为零，
        # 只能证明方向一致，无法证明夹具坐标未被改动。
        cursor.execute(
            "SELECT vector_dims(embedding), (embedding <-> %s::vector)::float8 "
            "FROM question_embeddings WHERE id=%s",
            (vector_literal(embedding["coordinates"]), embedding["id"]))
        row = cursor.fetchone()
        if row is None or row[0] != EMBEDDING_DIMENSION or row[1] != 0.0:
            raise ToolError("SAMPLE_MISMATCH")
        facts.append({"id": embedding["id"], "question_id": embedding["question_id"],
                      "embedding_version": embedding["embedding_version"],
                      "coordinates": embedding["coordinates"],
                      "dimension": row[0], "l2_distance": row[1]})
    return facts


def _verify_binding(cursor, value) -> dict:
    """核生效绑定前态：active 行数、命名空间状态与 active 版本。"""
    binding = value["binding"]
    cursor.execute("SELECT count(*) FROM model_bindings WHERE purpose='question_embedding' "
                   "AND status='active'")
    active = cursor.fetchone()[0]
    if binding is None:
        if active != 0:
            raise ToolError("SAMPLE_MISMATCH")
        return {"active_count": 0, "state": None, "embedding_version": None}
    cursor.execute("SELECT embedding_namespace_state, embedding_version FROM model_bindings "
                   "WHERE purpose='question_embedding' AND status='active'")
    rows = cursor.fetchall()
    if rows != [(binding["state"], binding["binding"]["embedding_version"])] or active != 1:
        raise ToolError("SAMPLE_MISMATCH")
    return {"active_count": 1, "state": binding["state"],
            "embedding_version": binding["binding"]["embedding_version"]}
