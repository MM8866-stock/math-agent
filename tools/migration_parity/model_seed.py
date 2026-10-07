"""J3-1 模型提供方样本：三个提供方覆盖请求头解密、密钥不回传与「解不开」的兜底。

夹具刻意让甲、乙共享同一个 `created_at`，好把列表排序的 `(created_at, id)` 次序压到第二键上；
丙的请求头密文是**非 Fernet 的裸字节**，用于验证 `decrypt_provider_headers` 的容错分支：
解不开时 `header_names` 与 `header_masks` 一起为空，而不是给出半个响应。

请求头密文用运行时注入的 `MODEL_SECRET_ENCRYPTION_KEY` 现算，因此夹具里没有固定密文 ——
这正好证明 Java 侧是从配置取密钥，而不是把密钥写死在代码里。读回时按同一把密钥解密比对明文。
"""

import hashlib
import json
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from cryptography.fernet import Fernet

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage2-models-v1"
FIXTURE = "stage2-models.json"

# 本夹具独占的表；重建前必须是空的。
# papers / import_jobs / import_batches 也在列：用量路由按任务聚合，必须确定地只看到本夹具的行。
EMPTY_TABLES = ("embedding_rebuild_jobs", "model_bindings", "model_provider_models",
                "model_provider_revisions", "model_providers", "model_call_attempts",
                "import_jobs", "papers", "import_batches")

KEYS = {"fixture_set", "created_at", "owner_id", "unreadable_headers_hex", "providers",
        "bindings", "rebuild", "revisions", "call_attempts", "usage"}
USAGE_KEYS = {"batch", "papers", "attempts"}
USAGE_PAPER_KEYS = {"id", "paper_title", "source_title", "job_id", "source_url"}
USAGE_ATTEMPT_KEYS = {"id", "logical_call_id", "task_id", "provider_id", "model", "operation",
                      "status", "input_tokens", "output_tokens", "token_usage", "cost_micros",
                      "created_at"}
PROVIDER_KEYS = {"id", "display_name", "provider_type", "api_base_url", "api_style", "headers",
                 "api_key", "api_key_mask", "is_enabled", "connection_status",
                 "last_connection_tested_at", "version", "created_at", "updated_at", "models"}
CALL_ATTEMPT_KEYS = {"id", "provider_id", "model", "input_tokens", "output_tokens",
                    "cost_micros", "created_at"}
BINDING_KEYS = {"id", "purpose", "provider_id", "provider_revision_id", "model_name",
                "parameters", "config_version", "status", "model_name", "is_enabled",
                "namespace_state", "created_at", "updated_at"}
REVISION_KEYS = {"id", "provider_id", "provider_version", "provider_type",
                 "api_base_url", "api_style", "model_configs", "api_key_mask", "created_at"}
REBUILD_KEYS = {"id", "old_binding_id", "new_binding_id", "status", "total_count",
                "processed_count", "failed_count", "progress", "current_error",
                "cancel_requested", "retry_count", "started_at", "completed_at",
                "created_at"}
MODEL_KEYS = {"id", "model_id", "display_name", "alias", "context_window", "max_output_tokens",
              "thinking_levels", "default_thinking_level", "supports_reasoning", "supports_chat",
              "supports_embeddings", "supports_images", "supports_documents", "supports_tools",
              "supports_structured_output", "supports_temperature", "available_for_subagents",
              "capabilities", "source", "input_price_micros", "output_price_micros",
              "price_updated_at", "created_at"}

PROVIDER_INSERT = (
    "INSERT INTO model_providers(id,display_name,provider_type,api_base_url,api_style,"
    "headers_ciphertext,api_key_ciphertext,api_key_mask,is_enabled,connection_status,"
    "last_connection_tested_at,version,created_by,updated_by,created_at,updated_at) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
MODEL_INSERT = (
    "INSERT INTO model_provider_models(id,provider_id,model_id,display_name,alias,context_window,"
    "max_output_tokens,thinking_levels,default_thinking_level,supports_reasoning,supports_chat,"
    "supports_embeddings,supports_images,supports_documents,supports_tools,"
    "supports_structured_output,supports_temperature,available_for_subagents,capabilities,source,"
    "is_configured,input_price_per_mtok_micros,output_price_per_mtok_micros,price_updated_at,"
    "created_at,updated_at) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,CAST(%s AS jsonb),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
    "CAST(%s AS jsonb),%s,true,%s,%s,%s,%s,%s)")

REVISION_INSERT = (
    "INSERT INTO model_provider_revisions(id,provider_id,provider_version,provider_type,"
    "api_base_url,api_style,headers_ciphertext,model_configs,api_key_ciphertext,api_key_mask,"
    "created_by,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,CAST(%s AS jsonb),%s,%s,%s,%s)")
CALL_ATTEMPT_INSERT = (
    "INSERT INTO model_call_attempts(attempt_id,logical_call_id,purpose,model,operation,status,"
    "duration_ms,input_tokens,output_tokens,cost_micros,usage_estimated,provider_id,created_at)"
    " VALUES (%s,%s,'question_split',%s,'chat','succeeded',1,%s,%s,%s,true,%s,%s)")
# 用量夹具：任务与来源标题的落点。source_title 与 source_url 故意一有一无，
# 让「来源标题 → 试卷标题 → 来源链接」的三级回退在两种路径上都被走到。
USAGE_BATCH_INSERT = (
    "INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at)"
    " VALUES (%s,%s,'local_upload','{}',%s,%s)")
USAGE_PAPER_INSERT = (
    "INSERT INTO papers(id,paper_title,source_title,source_provider,subject,version,"
    "created_at,updated_at) VALUES (%s,%s,%s,'local_upload','math',7,%s,%s)")
USAGE_JOB_INSERT = (
    "INSERT INTO import_jobs(id,batch_id,paper_id,job_type,source_url,status,created_at,"
    "updated_at) VALUES (%s,%s,%s,'initial_import',%s,'succeeded',%s,%s)")
USAGE_ATTEMPT_INSERT = (
    "INSERT INTO model_call_attempts(attempt_id,logical_call_id,purpose,model,operation,status,"
    "duration_ms,input_tokens,output_tokens,token_usage,cost_micros,usage_estimated,provider_id,"
    "task_id,created_at) VALUES (%s,%s,'question_split',%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s)")

BINDING_INSERT = (
    "INSERT INTO model_bindings(id,purpose,provider_id,provider_revision_id,model_name,parameters,"
    "embedding_version,embedding_namespace_state,config_version,is_enabled,status,vector_storage_state,"
    "created_by,updated_by,created_at,updated_at) "
    "VALUES (%s,%s,%s,%s,%s,CAST(%s AS jsonb),%s,%s,%s,%s,CAST(%s AS model_binding_status_enum),"
    "'available',%s,%s,%s,%s)")
REBUILD_INSERT = (
    "INSERT INTO embedding_rebuild_jobs(id,old_binding_id,new_binding_id,status,total_count,"
    "processed_count,failed_count,progress,current_error,cancel_requested,retry_count,created_by,"
    "started_at,completed_at,created_at) "
    "VALUES (%s,%s,%s,CAST(%s AS embedding_rebuild_status_enum),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")

# 读回投影：只取夹具声明过的列，外加密文本身（用于解密比对，不参与哈希）。
PROVIDER_SELECT = (
    "SELECT id::text, display_name, provider_type, api_base_url, api_style, encode(headers_ciphertext,"
    "'hex'), encode(api_key_ciphertext,'hex'), api_key_mask, is_enabled, connection_status,"
    " last_connection_tested_at, version, created_at, updated_at FROM model_providers"
    " ORDER BY created_at, id")
BINDING_SELECT = (
    "SELECT id::text, purpose, provider_id::text, is_enabled, model_name, parameters,"
    " config_version, status::text, embedding_namespace_state, created_at, updated_at"
    " FROM model_bindings ORDER BY purpose, config_version DESC")
REBUILD_SELECT = (
    "SELECT id::text, old_binding_id::text, new_binding_id::text, status::text, total_count,"
    " processed_count, failed_count, progress, current_error, cancel_requested, retry_count"
    " FROM embedding_rebuild_jobs ORDER BY id::text")
MODEL_SELECT = (
    "SELECT id::text, provider_id::text, model_id, display_name, alias, context_window,"
    " max_output_tokens, thinking_levels, default_thinking_level, supports_reasoning,"
    " supports_chat, supports_embeddings, supports_images, supports_documents, supports_tools,"
    " supports_structured_output, supports_temperature, available_for_subagents, capabilities,"
    " source, input_price_per_mtok_micros, output_price_per_mtok_micros, price_updated_at, created_at"
    " FROM model_provider_models ORDER BY provider_id, created_at, id")


def fixture() -> dict:
    """读取 stage2-models-v1 固定夹具的 JSON。"""
    return json.loads((Path(__file__).parent / "fixtures" / FIXTURE).read_text(encoding="utf-8"))


def checked(value) -> dict:
    """只接受与版本化文件内容一致的样本；结构错误同样拒绝。"""
    if type(value) is not dict or value.get("fixture_set") != PROFILE:
        raise ToolError("INVALID_FIXTURE")
    if value != fixture():
        raise ToolError("INVALID_FIXTURE")
    if set(value) != KEYS:
        raise ToolError("INVALID_FIXTURE")
    try:
        parsed = datetime.fromisoformat(value["created_at"])
    except (TypeError, ValueError):
        raise ToolError("INVALID_FIXTURE") from None
    if parsed.tzinfo is None or type(value["providers"]) is not list or len(value["providers"]) != 4:
        raise ToolError("INVALID_FIXTURE")
    for binding in value["bindings"]:
        if type(binding) is not dict or set(binding) != BINDING_KEYS:
            raise ToolError("INVALID_FIXTURE")
    for attempt in value["call_attempts"]:
        if type(attempt) is not dict or set(attempt) != CALL_ATTEMPT_KEYS:
            raise ToolError("INVALID_FIXTURE")
    usage = value["usage"]
    if type(usage) is not dict or set(usage) != USAGE_KEYS:
        raise ToolError("INVALID_FIXTURE")
    if type(usage["papers"]) is not list or len(usage["papers"]) != 2:
        raise ToolError("INVALID_FIXTURE")
    for paper in usage["papers"]:
        if type(paper) is not dict or set(paper) != USAGE_PAPER_KEYS:
            raise ToolError("INVALID_FIXTURE")
    if type(usage["attempts"]) is not list or not usage["attempts"]:
        raise ToolError("INVALID_FIXTURE")
    for attempt in usage["attempts"]:
        if type(attempt) is not dict or set(attempt) != USAGE_ATTEMPT_KEYS:
            raise ToolError("INVALID_FIXTURE")
    if type(value["rebuild"]) is not dict or set(value["rebuild"]) != REBUILD_KEYS:
        raise ToolError("INVALID_FIXTURE")
    if type(value["revisions"]) is not list or len(value["revisions"]) != 2:
        raise ToolError("INVALID_FIXTURE")
    for revision in value["revisions"]:
        if type(revision) is not dict or set(revision) != REVISION_KEYS:
            raise ToolError("INVALID_FIXTURE")
    for provider in value["providers"]:
        if type(provider) is not dict or set(provider) != PROVIDER_KEYS:
            raise ToolError("INVALID_FIXTURE")
        if type(provider["models"]) is not list:
            raise ToolError("INVALID_FIXTURE")
        for model in provider["models"]:
            if type(model) is not dict or set(model) != MODEL_KEYS:
                raise ToolError("INVALID_FIXTURE")
    return value


IDENTITIES = ("questionbank_parity", "questionbank_java_test")


def identity(cursor) -> None:
    """校验当前库属于允许身份，否则抛 WRONG_DATABASE。"""
    cursor.execute("SELECT current_database()")
    if cursor.fetchone()[0] not in IDENTITIES:
        raise ToolError("WRONG_DATABASE")


def secret_key() -> bytes:
    """运行时注入的当前 Fernet 密钥；缺失即视为配置错误，不退回固定值。"""
    configured = os.environ.get("MODEL_SECRET_ENCRYPTION_KEY", "")
    if not configured.strip():
        raise ToolError("MODEL_SECRET_MISSING")
    return configured.encode()


def encrypt_headers(headers, key: bytes) -> bytes:
    """与 Python `_encrypt_headers` 同形：按 key 排序的 JSON 再 Fernet 加密。"""
    payload = json.dumps(headers, ensure_ascii=False, sort_keys=True)
    return Fernet(key).encrypt(payload.encode())


def _stamp(value: str | None):
    return None if value is None else datetime.fromisoformat(value)


def seed(connection, storage, value) -> dict:
    """空库写入三个提供方与它们的模型；请求头密文按运行时密钥现算。"""
    checked(value)
    key = secret_key()
    owner = value["owner_id"]
    raw_headers = bytes.fromhex(value["unreadable_headers_hex"])
    try:
        with connection.cursor() as cursor:
            identity(cursor)
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT count(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            for provider in value["providers"]:
                if provider["headers"] is None:
                    ciphertext = raw_headers
                else:
                    ciphertext = encrypt_headers(provider["headers"], key)
                api_key = provider["api_key"]
                cursor.execute(PROVIDER_INSERT, (
                    provider["id"], provider["display_name"], provider["provider_type"],
                    provider["api_base_url"], provider["api_style"], ciphertext,
                    b"" if api_key is None else Fernet(key).encrypt(api_key.encode()),
                    provider["api_key_mask"], provider["is_enabled"],
                    provider["connection_status"],
                    _stamp(provider["last_connection_tested_at"]), provider["version"], owner,
                    owner, _stamp(provider["created_at"]), _stamp(provider["updated_at"])))
                for model in provider["models"]:
                    cursor.execute(MODEL_INSERT, (
                        model["id"], provider["id"], model["model_id"], model["display_name"],
                        model["alias"], model["context_window"], model["max_output_tokens"],
                        json.dumps(model["thinking_levels"]), model["default_thinking_level"],
                        model["supports_reasoning"], model["supports_chat"],
                        model["supports_embeddings"], model["supports_images"],
                        model["supports_documents"], model["supports_tools"],
                        model["supports_structured_output"], model["supports_temperature"],
                        model["available_for_subagents"], json.dumps(model["capabilities"]),
                        model["source"], model["input_price_micros"],
                        model["output_price_micros"], _stamp(model["price_updated_at"]),
                        _stamp(model["created_at"]), _stamp(model["created_at"])))
            # 每条 revision 复用它所挂提供方的密文：复合外键要求 (id, provider_id) 一致。
            by_provider = {p["id"]: p for p in value["providers"]}
            for revision in value["revisions"]:
                source = by_provider[revision["provider_id"]]
                cursor.execute(REVISION_INSERT, (
                    revision["id"], revision["provider_id"], revision["provider_version"],
                    revision["provider_type"], revision["api_base_url"], revision["api_style"],
                    encrypt_headers(source["headers"] or {}, key),
                    json.dumps(revision["model_configs"]),
                    b"" if source["api_key"] is None else Fernet(key).encrypt(source["api_key"].encode()),
                    revision["api_key_mask"], owner, _stamp(revision["created_at"])))
            for attempt in value["call_attempts"]:
                cursor.execute(CALL_ATTEMPT_INSERT, (
                    attempt["id"], attempt["id"], attempt["model"], attempt["input_tokens"],
                    attempt["output_tokens"], attempt["cost_micros"], attempt["provider_id"],
                    _stamp(attempt["created_at"])))
            usage = value["usage"]
            usage_owner = value["owner_id"]
            cursor.execute(USAGE_BATCH_INSERT, (usage["batch"], usage_owner, value["created_at"],
                                                value["created_at"]))
            for paper in usage["papers"]:
                cursor.execute(USAGE_PAPER_INSERT, (
                    paper["id"], paper["paper_title"], paper["source_title"],
                    value["created_at"], value["created_at"]))
                cursor.execute(USAGE_JOB_INSERT, (
                    paper["job_id"], usage["batch"], paper["id"], paper["source_url"],
                    value["created_at"], value["created_at"]))
                cursor.execute("UPDATE papers SET current_result_job_id=%s,created_by_job_id=%s"
                               " WHERE id=%s", (paper["job_id"], paper["job_id"], paper["id"]))
            for attempt in usage["attempts"]:
                cursor.execute(USAGE_ATTEMPT_INSERT, (
                    attempt["id"], attempt["logical_call_id"], attempt["model"],
                    attempt["operation"], attempt["status"], attempt["input_tokens"],
                    attempt["output_tokens"], attempt["token_usage"], attempt["cost_micros"],
                    attempt["token_usage"] is None, attempt["provider_id"], attempt["task_id"],
                    _stamp(attempt["created_at"])))
            for binding in value["bindings"]:
                cursor.execute(BINDING_INSERT, (
                    binding["id"], binding["purpose"], binding["provider_id"],
                    binding["provider_revision_id"], binding["model_name"],
                    json.dumps(binding["parameters"]),
                    "question-v1:binding:" + binding["id"], binding["namespace_state"],
                    binding["config_version"], binding["is_enabled"], binding["status"],
                    owner, owner, _stamp(binding["created_at"]), _stamp(binding["updated_at"])))
            rebuild = value["rebuild"]
            cursor.execute(REBUILD_INSERT, (
                rebuild["id"], rebuild["old_binding_id"], rebuild["new_binding_id"],
                rebuild["status"], rebuild["total_count"], rebuild["processed_count"],
                rebuild["failed_count"], Decimal(rebuild["progress"]), rebuild["current_error"],
                rebuild["cancel_requested"], rebuild["retry_count"], owner,
                _stamp(rebuild["started_at"]), _stamp(rebuild["completed_at"]),
                _stamp(rebuild["created_at"])))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {"status": "ok"}


def readback(connection, storage, value) -> dict:
    """新连接上的独立读回：逐列比对夹具，并把请求头密文解回明文核对。"""
    checked(value)
    key = secret_key()
    with connection.cursor() as cursor:
        identity(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if not heads or any(type(head) is not str or not head for head in heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        if len(set(heads)) != len(heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        cursor.execute(PROVIDER_SELECT)
        providers = cursor.fetchall()
        cursor.execute(MODEL_SELECT)
        models = cursor.fetchall()
        cursor.execute("SELECT id::text, provider_id::text, provider_version, provider_type,"
                       " api_base_url, api_style, model_configs, api_key_mask, created_at"
                       " FROM model_provider_revisions ORDER BY id::text")
        revisions = cursor.fetchall()
        cursor.execute("SELECT attempt_id::text, model, input_tokens, output_tokens,"
                       " cost_micros FROM model_call_attempts WHERE task_id IS NULL"
                       " ORDER BY attempt_id::text")
        attempts = cursor.fetchall()
        cursor.execute("SELECT attempt_id::text, logical_call_id::text, task_id::text, operation,"
                       " status, input_tokens, output_tokens, token_usage, cost_micros, created_at"
                       " FROM model_call_attempts WHERE task_id IS NOT NULL"
                       " ORDER BY attempt_id::text")
        usage_attempts = cursor.fetchall()
        cursor.execute("SELECT id::text, paper_title, source_title FROM papers ORDER BY id::text")
        usage_papers = cursor.fetchall()
        cursor.execute("SELECT id::text, paper_id::text, source_url FROM import_jobs"
                       " ORDER BY id::text")
        usage_jobs = cursor.fetchall()
        cursor.execute(BINDING_SELECT)
        bindings = cursor.fetchall()
        cursor.execute(REBUILD_SELECT)
        rebuilds = cursor.fetchall()

    declared = value["providers"]
    if len(revisions) != len(value["revisions"]):
        raise ToolError("INVALID_DATABASE_ROW")
    revision_by_id = {row[0]: row for row in revisions}
    for revision in value["revisions"]:
        row = revision_by_id.get(revision["id"])
        if row is None or row[1:8] != (
                revision["provider_id"], revision["provider_version"],
                revision["provider_type"], revision["api_base_url"], revision["api_style"],
                revision["model_configs"], revision["api_key_mask"]):
            raise ToolError("INVALID_DATABASE_ROW")
    if len(attempts) != len(value["call_attempts"]):
        raise ToolError("INVALID_DATABASE_ROW")
    for row, attempt in zip(attempts, value["call_attempts"]):
        if list(row) != [attempt["id"], attempt["model"], attempt["input_tokens"],
                         attempt["output_tokens"], attempt["cost_micros"]]:
            raise ToolError("INVALID_DATABASE_ROW")
    usage = value["usage"]
    if len(usage_attempts) != len(usage["attempts"]):
        raise ToolError("INVALID_DATABASE_ROW")
    for row, attempt in zip(usage_attempts, usage["attempts"]):
        if list(row) != [attempt["id"], attempt["logical_call_id"], attempt["task_id"],
                         attempt["operation"], attempt["status"], attempt["input_tokens"],
                         attempt["output_tokens"], attempt["token_usage"], attempt["cost_micros"],
                         _stamp(attempt["created_at"])]:
            raise ToolError("INVALID_DATABASE_ROW")
    if len(usage_papers) != len(usage["papers"]) or len(usage_jobs) != len(usage["papers"]):
        raise ToolError("INVALID_DATABASE_ROW")
    for row, paper in zip(usage_papers, usage["papers"]):
        if list(row) != [paper["id"], paper["paper_title"], paper["source_title"]]:
            raise ToolError("INVALID_DATABASE_ROW")
    for row, paper in zip(usage_jobs, usage["papers"]):
        if list(row) != [paper["job_id"], paper["id"], paper["source_url"]]:
            raise ToolError("INVALID_DATABASE_ROW")
    if len(bindings) != len(value["bindings"]) or len(rebuilds) != 1:
        raise ToolError("INVALID_DATABASE_ROW")
    by_id = {row[0]: row for row in bindings}
    if set(by_id) != {binding["id"] for binding in value["bindings"]}:
        raise ToolError("INVALID_DATABASE_ROW")
    for binding in value["bindings"]:
        row = by_id[binding["id"]]
        if (row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8]) != (
                binding["purpose"], binding["provider_id"], binding["is_enabled"],
                binding["model_name"], binding["parameters"], binding["config_version"],
                binding["status"], binding["namespace_state"]):
            raise ToolError("INVALID_DATABASE_ROW")
    rebuild = value["rebuild"]
    row = rebuilds[0]
    if (row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8],
            row[9], row[10]) != (
            rebuild["id"], rebuild["old_binding_id"], rebuild["new_binding_id"],
            rebuild["status"], rebuild["total_count"], rebuild["processed_count"],
            rebuild["failed_count"], Decimal(rebuild["progress"]),
            rebuild["current_error"], rebuild["cancel_requested"], rebuild["retry_count"]):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(providers) != len(declared):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(models) != sum(len(provider["models"]) for provider in declared):
        raise ToolError("INVALID_DATABASE_ROW")
    for row, provider in zip(providers, declared):
        headers = _decode_headers(bytes.fromhex(row[5]), key)
        if headers != (provider["headers"] or {}):
            raise ToolError("INVALID_DATABASE_ROW")
        # 密文用随机 IV 写出，逐字节比不了；解回明文比，才既证明写入正确又证明可读。
        if _decode_key(row[6], key) != provider["api_key"]:
            raise ToolError("INVALID_DATABASE_ROW")
        if row[1:5] != (provider["display_name"], provider["provider_type"],
                        provider["api_base_url"], provider["api_style"]):
            raise ToolError("INVALID_DATABASE_ROW")
        if row[7:11] != (provider["api_key_mask"], provider["is_enabled"],
                         provider["connection_status"], _stamp(provider["last_connection_tested_at"])):
            raise ToolError("INVALID_DATABASE_ROW")
        if row[11] != provider["version"]:
            raise ToolError("INVALID_DATABASE_ROW")
        if row[12] != _stamp(provider["created_at"]) or row[13] != _stamp(provider["updated_at"]):
            raise ToolError("INVALID_DATABASE_ROW")
    # 顺序断言：夹具声明的是 `(created_at, id)` 升序，读回必须一致。
    facts = {
        "providers": [[row[0], row[1], row[3], row[4], row[7], row[8], row[9],
                       row[11], row[12].isoformat(), row[13].isoformat(),
                       _decode_headers(bytes.fromhex(row[5]), key),
                       _decode_key(row[6], key)] for row in providers],
        "models": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], list(row[7]),
                    row[8], row[9], row[10], row[11], row[12], row[13], row[14], row[15],
                    row[16], row[17], row[18], row[19], row[20], row[21],
                    None if row[22] is None else row[22].isoformat(),
                    row[23].isoformat()] for row in models],
        "call_attempts": [[row[0], row[1], row[2], row[3], row[4]] for row in attempts],
        "usage_attempts": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                            row[8], row[9].isoformat()] for row in usage_attempts],
        "usage_papers": [[row[0], row[1], row[2]] for row in usage_papers],
        "usage_jobs": [[row[0], row[1], row[2]] for row in usage_jobs],
        "revisions": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                       row[8].isoformat()] for row in revisions],
        "bindings": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8],
                      row[9].isoformat(), row[10].isoformat()] for row in bindings],
        "rebuilds": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], str(row[7]),
                      row[8], row[9], row[10]] for row in rebuilds],
    }
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}


def _decode_headers(ciphertext: bytes, key: bytes) -> dict:
    """解回请求头；解不开（夹具里的裸字节）按空表处理，与 Java 侧的兜底一致。"""
    try:
        return json.loads(Fernet(key).decrypt(ciphertext).decode())
    except Exception:
        return {}


def _decode_key(ciphertext_hex: str, key: bytes):
    """解回密钥明文；空密文回 None。"""
    if not ciphertext_hex:
        return None
    return Fernet(key).decrypt(bytes.fromhex(ciphertext_hex)).decode()
