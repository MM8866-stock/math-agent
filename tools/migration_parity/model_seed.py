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
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage2-models-v1"
FIXTURE = "stage2-models.json"

# 本夹具独占的两张表；重建前必须是空的。
EMPTY_TABLES = ("model_provider_models", "model_providers")

KEYS = {"fixture_set", "created_at", "owner_id", "unreadable_headers_hex", "providers"}
PROVIDER_KEYS = {"id", "display_name", "provider_type", "api_base_url", "api_style", "headers",
                 "api_key", "api_key_mask", "is_enabled", "connection_status",
                 "last_connection_tested_at", "version", "created_at", "updated_at", "models"}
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

# 读回投影：只取夹具声明过的列，外加密文本身（用于解密比对，不参与哈希）。
PROVIDER_SELECT = (
    "SELECT id::text, display_name, provider_type, api_base_url, api_style, encode(headers_ciphertext,"
    "'hex'), encode(api_key_ciphertext,'hex'), api_key_mask, is_enabled, connection_status,"
    " last_connection_tested_at, version, created_at, updated_at FROM model_providers"
    " ORDER BY created_at, id")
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
    if parsed.tzinfo is None or type(value["providers"]) is not list or len(value["providers"]) != 3:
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

    declared = value["providers"]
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
