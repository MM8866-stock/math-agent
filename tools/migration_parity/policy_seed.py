"""S2-06 审核策略样本：空策略前态，外加迁移自带的用途控制行。

前态刻意不含 `review_policies` 行：GET 的惰性创建、PUT 的「先建默认再退休」以及恢复默认
都从同一个空前态出发，case 内部通过自身步骤把状态推进到需要的版本，因此每个 case 都独立
可恢复，不依赖上一个 case 的写入。
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from .model import ToolError

PROFILE = "stage2-policy-v1"
FIXTURE = "stage2-policy.json"

# 迁移建库时会写入这四个用途控制行；策略样本不动它们，只核对存在。
PURPOSES = ("question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr")

# 空前态必须为空的表：策略与策略审计都没有行，业务表也不该被顺带写入。
EMPTY_TABLES = ("review_policies", "audit_events", "questions", "question_candidates",
                "import_jobs", "papers")

KEYS = {"fixture_set", "created_at"}


def fixture() -> dict:
    """读取 stage2-policy-v1 固定夹具的 JSON。"""
    return json.loads((Path(__file__).parent / "fixtures" / FIXTURE).read_text(encoding="utf-8"))


def checked(value):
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
    if parsed.tzinfo is None:
        raise ToolError("INVALID_FIXTURE")
    return value


IDENTITIES = ("questionbank_parity", "questionbank_java_test")


def identity(cursor) -> None:
    """校验当前库属于允许身份，否则抛 WRONG_DATABASE。"""
    cursor.execute("SELECT current_database()")
    if cursor.fetchone()[0] not in IDENTITIES:
        raise ToolError("WRONG_DATABASE")


def seed(connection, storage, value) -> dict:
    """空前态：不写任何业务行，只确认库确实是空的且用途控制行齐备。"""
    checked(value)
    with connection.cursor() as cursor:
        identity(cursor)
        for table in EMPTY_TABLES:
            cursor.execute(f"SELECT count(*) FROM {table}")
            if cursor.fetchone() != (0,):
                raise ToolError("DATABASE_NOT_EMPTY")
        cursor.execute("SELECT purpose FROM model_purpose_controls ORDER BY purpose")
        present = {row[0] for row in cursor.fetchall()}
        if not set(PURPOSES) <= present:
            raise ToolError("INVALID_FIXTURE")
    connection.commit()
    return {"status": "ok"}


def readback(connection, storage, value) -> dict:
    """新连接上的独立读回：策略与审计为空、用途控制行齐备，且 schema head 唯一。"""
    checked(value)
    with connection.cursor() as cursor:
        identity(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if (not heads or any(type(head) is not str or not head for head in heads)
                or len(set(heads)) != len(heads)):
            raise ToolError("INVALID_SCHEMA_HEADS")
        counts = {}
        for table in EMPTY_TABLES:
            cursor.execute(f"SELECT count(*) FROM {table}")
            counts[table] = cursor.fetchone()[0]
            if counts[table] != 0:
                raise ToolError("SAMPLE_MISMATCH")
        cursor.execute("SELECT purpose, mode FROM model_purpose_controls ORDER BY purpose")
        controls = [{"purpose": row[0], "mode": row[1]} for row in cursor.fetchall()]
        if {row["purpose"] for row in controls} != set(PURPOSES):
            raise ToolError("SAMPLE_MISMATCH")
        if any(row["mode"] != "legacy" for row in controls):
            raise ToolError("SAMPLE_MISMATCH")
    from .format import canonical_bytes
    import hashlib
    facts = {"tables": counts, "controls": controls}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
