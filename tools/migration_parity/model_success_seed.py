"""模型出站成功链路与保留对话启用链路的隔离夹具（stage3-model-success-v1）。

这份前态只服务「成功路径」：两条本机 127.0.0.1 替身地址（端口 1 只是占位，IT 会在
请求里 PATCH/POST 到临时端口），加上一条 ready 的对话补全绑定与一条同用途 active 的
旧版本，用来验证启用时的原子退休。

与 `stage2-models-v1` 的分工：那份是**失败/只读**前态（不可达地址、解不开的请求头），
这份是**可改**前态，专门给 ModelProvider*SuccessIT / ModelBindingActivationIT 用。
两者不共表：每个 profile 的 seed 都要求自己的独占表为空，避免互相污染。

密钥与请求头密文用运行时注入的 `MODEL_SECRET_ENCRYPTION_KEY` 现算，因此夹具里没有
固定密文 —— 与 `model_seed` 同一口径，证明 Java 侧从配置取密钥而非写死。

SQL 语句复用 `model_seed` 的常量：表形状由迁移决定，两份夹具不该各写一遍列清单。
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet

from tools.migration_parity import model_seed
from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage3-model-success-v1"
FIXTURE = "stage3-model-success.json"

# 本夹具独占的表；重建前必须是空的。只碰模型相关的表，不涉及任务/试卷。
EMPTY_TABLES = (
    "embedding_rebuild_jobs",
    "model_bindings",
    "model_provider_models",
    "model_provider_revisions",
    "model_providers",
)

KEYS = {"fixture_set", "created_at", "owner_id", "providers", "revisions", "bindings"}
PROVIDER_KEYS = {"id", "display_name", "provider_type", "api_base_url", "api_style", "headers",
                 "api_key", "api_key_mask", "is_enabled", "connection_status",
                 "last_connection_tested_at", "version", "created_at", "updated_at", "models"}
MODEL_KEYS = model_seed.MODEL_KEYS
REVISION_KEYS = model_seed.REVISION_KEYS
BINDING_KEYS = model_seed.BINDING_KEYS

PROVIDER_INSERT = model_seed.PROVIDER_INSERT
MODEL_INSERT = model_seed.MODEL_INSERT
REVISION_INSERT = model_seed.REVISION_INSERT
BINDING_INSERT = model_seed.BINDING_INSERT

PROVIDER_SELECT = model_seed.PROVIDER_SELECT
BINDING_SELECT = model_seed.BINDING_SELECT
MODEL_SELECT = model_seed.MODEL_SELECT


def fixture(profile: str = PROFILE) -> dict:
    """读取 stage3-model-success-v1 固定夹具；profile 不符即拒绝。"""
    if profile != PROFILE:
        raise ToolError("INVALID_FIXTURE")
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
    if parsed.tzinfo is None or type(value["providers"]) is not list or len(value["providers"]) != 2:
        raise ToolError("INVALID_FIXTURE")
    if type(value["revisions"]) is not list or len(value["revisions"]) != 2:
        raise ToolError("INVALID_FIXTURE")
    if type(value["bindings"]) is not list or len(value["bindings"]) != 4:
        raise ToolError("INVALID_FIXTURE")
    for revision in value["revisions"]:
        if type(revision) is not dict or set(revision) != REVISION_KEYS:
            raise ToolError("INVALID_FIXTURE")
    for binding in value["bindings"]:
        if type(binding) is not dict or set(binding) != BINDING_KEYS:
            raise ToolError("INVALID_FIXTURE")
        if binding["status"] not in ("draft", "ready", "active", "failed", "retired"):
            raise ToolError("INVALID_FIXTURE")
    for provider in value["providers"]:
        if type(provider) is not dict or set(provider) != PROVIDER_KEYS:
            raise ToolError("INVALID_FIXTURE")
        if type(provider["models"]) is not list or not provider["models"]:
            raise ToolError("INVALID_FIXTURE")
        for model in provider["models"]:
            if type(model) is not dict or set(model) != MODEL_KEYS:
                raise ToolError("INVALID_FIXTURE")
    return value


def _stamp(value):
    return None if value is None else datetime.fromisoformat(value)


def seed(connection, storage, value) -> dict:
    """空库写入两个提供方、revision 与四条绑定；请求头与密钥密文按运行时密钥现算。"""
    checked(value)
    key = model_seed.secret_key()
    owner = value["owner_id"]
    try:
        with connection.cursor() as cursor:
            model_seed.identity(cursor)
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT count(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            for provider in value["providers"]:
                headers = provider["headers"]
                ciphertext = (
                    model_seed.encrypt_headers(headers, key)
                    if headers is not None
                    else model_seed.encrypt_headers({}, key)
                )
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
            by_provider = {p["id"]: p for p in value["providers"]}
            for revision in value["revisions"]:
                source = by_provider[revision["provider_id"]]
                cursor.execute(REVISION_INSERT, (
                    revision["id"], revision["provider_id"], revision["provider_version"],
                    revision["provider_type"], revision["api_base_url"], revision["api_style"],
                    model_seed.encrypt_headers(source["headers"] or {}, key),
                    json.dumps(revision["model_configs"]),
                    b"" if source["api_key"] is None else Fernet(key).encrypt(source["api_key"].encode()),
                    revision["api_key_mask"], owner, _stamp(revision["created_at"])))
            for binding in value["bindings"]:
                cursor.execute(BINDING_INSERT, (
                    binding["id"], binding["purpose"], binding["provider_id"],
                    binding["provider_revision_id"], binding["model_name"],
                    json.dumps(binding["parameters"]),
                    "question-v1:binding:" + binding["id"], binding["namespace_state"],
                    binding["config_version"], binding["is_enabled"], binding["status"],
                    owner, owner, _stamp(binding["created_at"]), _stamp(binding["updated_at"])))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {"status": "ok"}


def readback(connection, storage, value) -> dict:
    """独立连接读回：逐列比对夹具，并把请求头密文解回明文核对。"""
    checked(value)
    key = model_seed.secret_key()
    with connection.cursor() as cursor:
        model_seed.identity(cursor)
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
        cursor.execute(BINDING_SELECT)
        bindings = cursor.fetchall()

    declared = value["providers"]
    if len(providers) != len(declared) or len(revisions) != len(value["revisions"]):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(models) != sum(len(provider["models"]) for provider in declared):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(bindings) != len(value["bindings"]):
        raise ToolError("INVALID_DATABASE_ROW")
    revision_by_id = {row[0]: row for row in revisions}
    for revision in value["revisions"]:
        row = revision_by_id.get(revision["id"])
        if row is None or row[1:8] != (
                revision["provider_id"], revision["provider_version"],
                revision["provider_type"], revision["api_base_url"], revision["api_style"],
                revision["model_configs"], revision["api_key_mask"]):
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
    for row, provider in zip(providers, declared):
        headers = model_seed._decode_headers(bytes.fromhex(row[5]), key)
        if headers != (provider["headers"] or {}):
            raise ToolError("INVALID_DATABASE_ROW")
        if model_seed._decode_key(row[6], key) != provider["api_key"]:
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
    facts = {
        "providers": [[row[0], row[1], row[3], row[4], row[7], row[8], row[9], row[11],
                       row[12].isoformat(), row[13].isoformat(),
                       model_seed._decode_headers(bytes.fromhex(row[5]), key),
                       model_seed._decode_key(row[6], key)] for row in providers],
        "models": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], list(row[7]),
                    row[8], row[9], row[10], row[11], row[12], row[13], row[14], row[15],
                    row[16], row[17], row[18], row[19], row[20], row[21],
                    None if row[22] is None else row[22].isoformat(),
                    row[23].isoformat()] for row in models],
        "revisions": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                       row[8].isoformat()] for row in revisions],
        "bindings": [[row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8],
                      row[9].isoformat(), row[10].isoformat()] for row in bindings],
    }
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
