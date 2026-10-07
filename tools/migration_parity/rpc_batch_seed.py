"""J3 批次模块专用前态：在 stage1-rpc-v1 前态之上追加四个 zjw 批次与清单项。

`stage1-rpc-v1` 的三条批次 source 全是 `local_upload`（只读任务列表用），而批次清单列表与
执行控制只认 `source='zjw'`，因此新用例必须有自己的 zjw 批次。这里**复用** `rpc_seed` 写完
旧前态（论文/任务/审计与模型绑定一字不改），再追加：

- 四个 zjw 批次（`...011` 待启动 / `...012` 暂停 / `...013` 执行已完成 / `...014` 发现未完成，均属 `user`）；
- 四个清单项：`...011` 的 running/failed/awaiting_review 各一，`...012` 的 running 一项。

清单项**故意不挂 paper_id / job_id**，且每个批次都带一个 `running` 项：start/resume 后的
`advance_batch` 见到已有 running 项就短路返回，既不派发任何任务、也不会调用模型或组卷网
（夹具不配可用的模型绑定）。读回逐字段核对批次状态、拥有者、来源与项状态，不以只数行数代替。
"""
import hashlib
import json
import re
from pathlib import Path

from .format import canonical_bytes, loads_strict
from . import rpc_seed
from .model import ToolError

PROFILE = "stage3-rpc-batches-v1"
# 读回覆盖批次与清单项；论文/任务/审计/文件沿用 rpc_seed，不重复读。
TABLES = ("import_batches", "import_batch_items")
BATCH_INSERT = ("INSERT INTO import_batches (id, created_by, source, input_payload, "
                "discovery_status, execution_status, created_at, updated_at) "
                "VALUES (%s, %s, %s, '{}', %s, %s, %s, %s)")
ITEM_INSERT = ("INSERT INTO import_batch_items (id, batch_id, source_order, source_url, "
               "paper_title, paper_id, job_id, status, error_code, created_at, updated_at) "
               "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BATCH_STATUSES = ("pending", "running", "paused", "completed", "failed", "cancelled")
EXECUTION_STATUSES = ("idle", "running", "paused", "completed", "cancelled")
ITEM_STATUSES = ("discovered", "duplicate", "restricted", "queued", "running", "awaiting_review",
                 "failed", "skipped", "cancelled")
BATCH_KEYS = {"id", "created_by", "source", "discovery_status", "execution_status"}
ITEM_KEYS = {"id", "batch_id", "source_order", "source_url", "paper_title", "paper_id", "job_id",
             "status", "error_code"}
EXPECTED_BATCHES = (
    ("60000000-0000-0000-0000-000000000011", "completed", "idle", "running"),
    ("60000000-0000-0000-0000-000000000012", "completed", "paused", "running"),
    ("60000000-0000-0000-0000-000000000013", "completed", "completed", None),
    ("60000000-0000-0000-0000-000000000014", "pending", "idle", None),
)
EXPECTED_ITEMS = (
    ("61000000-0000-0000-0000-000000000011", "60000000-0000-0000-0000-000000000011", 1, "running"),
    ("61000000-0000-0000-0000-000000000012", "60000000-0000-0000-0000-000000000011", 2, "failed"),
    ("61000000-0000-0000-0000-000000000013", "60000000-0000-0000-0000-000000000011", 3,
     "awaiting_review"),
    ("61000000-0000-0000-0000-000000000021", "60000000-0000-0000-0000-000000000012", 1, "running"),
)


def fixture():
    """读取 stage3-rpc-batches-v1 固定前态夹具。"""
    return loads_strict(
        (Path(__file__).parent / "fixtures" / "stage3-rpc-batches-v1.json").read_bytes())


def _uuid(value):
    if type(value) is not str or _UUID.fullmatch(value) is None:
        raise ToolError("INVALID_FIXTURE")
    return value


def checked(value):
    """严格校验前态：旧前态交给 `rpc_seed.checked`，新批次/清单项在这里校验。"""

    if (type(value) is not dict or value.get("fixture_set") != PROFILE
            or set(value) != {"fixture_set", "created_at", "identities", "batches", "batch_items",
                              "jobs", "audit", "standard_pdf", "zjw_source", "model_binding"}):
        raise ToolError("INVALID_FIXTURE")
    batches, items = value["batches"], value["batch_items"]
    if type(batches) is not list or len(batches) != 7 or type(items) is not list or len(items) != 4:
        raise ToolError("INVALID_FIXTURE")
    old = {key: value[key] for key in ("fixture_set", "created_at", "identities", "batches", "jobs",
                                       "audit", "standard_pdf", "zjw_source", "model_binding")}
    # 旧前态必须仍是 rpc_seed 认得的那一份：改旧前态会静默影响原 30 个用例。
    old["fixture_set"] = rpc_seed.PROFILE
    old["batches"] = batches[:3]
    rpc_seed.checked(old)
    user = value["identities"]["user"]
    seen = set()
    for batch in batches[3:]:
        if (type(batch) is not dict or set(batch) != BATCH_KEYS or batch["source"] != "zjw"
                or batch["created_by"] != user
                or batch["discovery_status"] not in BATCH_STATUSES
                or batch["execution_status"] not in EXECUTION_STATUSES
                or _uuid(batch["id"]) in seen):
            raise ToolError("INVALID_FIXTURE")
        seen.add(_uuid(batch["id"]))
    if tuple((batch["id"], batch["discovery_status"], batch["execution_status"],
              next((item["status"] for item in items
                    if item["batch_id"] == batch["id"] and item["status"] == "running"), None))
             for batch in batches[3:]) != EXPECTED_BATCHES:
        raise ToolError("INVALID_FIXTURE")
    item_ids = set()
    for item in items:
        if (type(item) is not dict or set(item) != ITEM_KEYS or item["status"] not in ITEM_STATUSES
                or item["batch_id"] not in {batch["id"] for batch in batches[3:]}
                or type(item["source_order"]) is not int or item["source_order"] < 1
                or type(item["source_url"]) is not str or not item["source_url"].startswith("https://")
                or _uuid(item["id"]) in item_ids):
            raise ToolError("INVALID_FIXTURE")
        item_ids.add(_uuid(item["id"]))
        for name in ("paper_id", "job_id"):
            if item[name] is not None:
                _uuid(item[name])
        if item["paper_title"] is not None and type(item["paper_title"]) is not str:
            raise ToolError("INVALID_FIXTURE")
        if item["error_code"] is not None and type(item["error_code"]) is not str:
            raise ToolError("INVALID_FIXTURE")
    if tuple((item["id"], item["batch_id"], item["source_order"], item["status"])
             for item in items) != EXPECTED_ITEMS:
        raise ToolError("INVALID_FIXTURE")
    return value


def seed(connection, storage, value):
    """先按 rpc_seed 写旧前态，再追加 zjw 批次与清单项。"""

    value = checked(value)
    rpc_seed.seed(connection, storage,
                  {**{key: value[key] for key in value if key != "batch_items"},
                   "fixture_set": rpc_seed.PROFILE, "batches": value["batches"][:3]})
    created = value["created_at"]
    try:
        with connection.cursor() as cursor:
            rpc_seed.identity(cursor)
            for batch in value["batches"][3:]:
                cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"], batch["source"],
                                              batch["discovery_status"], batch["execution_status"],
                                              created, created))
            for item in value["batch_items"]:
                cursor.execute(ITEM_INSERT, (item["id"], item["batch_id"], item["source_order"],
                                             item["source_url"], item["paper_title"],
                                             item["paper_id"], item["job_id"], item["status"],
                                             item["error_code"], created, created))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {"status": "ok"}


def _mismatch():
    raise ToolError("SAMPLE_MISMATCH")


def _expect(condition):
    if not condition:
        import sys as _sys
        frame = _sys._getframe(1)
        raise ToolError("SAMPLE_MISMATCH at %s:%d in %s"
                        % (Path(frame.f_code.co_filename).name, frame.f_lineno,
                           frame.f_code.co_name))


def _rows(cursor, table):
    cursor.execute(f"SELECT row_to_json(t)::text FROM {table} t ORDER BY row_to_json(t)::text")
    return [json.loads(row[0]) for row in cursor.fetchall()]


def readback(connection, value):
    """独立 SELECT 后逐字段对照：批次状态/拥有者/来源 + 清单项状态/顺序 + 旧前态仍在。"""

    value = checked(value)
    created = value["created_at"]
    with connection.cursor() as cursor:
        rpc_seed.identity(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if not heads or any(type(head) is not str or not head for head in heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        tables = {table: _rows(cursor, table) for table in TABLES}
    batches = {row["id"]: row for row in tables["import_batches"]}
    items = {row["id"]: row for row in tables["import_batch_items"]}
    _expect(len(batches) == len(value['batches']) and len(items) == len(value['batch_items']))
    user = value["identities"]["user"]
    # 新批次：来源/拥有者/状态/时间逐字段核对，且计数列全为默认 0。
    for batch in value["batches"][3:]:
        row = batches.get(batch["id"])
        _expect(row is not None and row["source"] == "zjw" and row["created_by"] == user
                and row["discovery_status"] == batch["discovery_status"]
                and row["execution_status"] == batch["execution_status"]
                and row["input_payload"] == {} and row["cancel_requested"] is False
                and row["error_summary"] is None and row["started_at"] is None
                and row["paused_at"] is None and row["completed_at"] is None
                and row["execution_error"] is None and row["version"] == 1
                and row["pages_scanned"] == 0 and row["discovered_count"] == 0
                and row["created_count"] == 0 and row["duplicate_skipped_count"] == 0
                and row["restricted_count"] == 0)
        _expect(row["created_at"] == created and row["updated_at"] == created)
    # 旧批次必须原样还在（source=local_upload），证明追加没有覆盖旧前态。
    for batch in value["batches"][:3]:
        row = batches.get(batch["id"])
        _expect(row is not None and row["source"] == "local_upload"
                and row["created_by"] == batch["created_by"]
                and row["discovery_status"] == batch["discovery_status"]
                and row["execution_status"] == "idle")
    for item in value["batch_items"]:
        row = items.get(item["id"])
        _expect(row is not None and row["batch_id"] == item["batch_id"]
                and row["source_order"] == item["source_order"]
                and row["source_url"] == item["source_url"]
                and row["paper_title"] == item["paper_title"]
                and row["paper_id"] is None and row["job_id"] is None
                and row["status"] == item["status"] and row["error_code"] == item["error_code"]
                and row["error_detail"] is None and row["version"] == 1)
        _expect(row["created_at"] == created and row["updated_at"] == created)
    legacy = rpc_seed.readback(
        connection,
        {**{key: value[key] for key in value if key != 'batch_items'},
         'fixture_set': rpc_seed.PROFILE, 'batches': value['batches'][:3]},
        additional_batch_ids=tuple(batch['id'] for batch in value['batches'][3:]))
    facts = dict(batches=tables["import_batches"], items=tables["import_batch_items"],
                 legacy=legacy['readback'], identities=value["identities"], created_at=created)
    return dict(schema_heads=heads,
                fixture_sha256=hashlib.sha256(canonical_bytes(facts)).hexdigest(),
                readback=facts)
