"""有界 presence 编解码；整数精度、UTC 时间和集合空值均不借标量默认值表达。"""
import json
import math
from datetime import datetime, timezone
from uuid import UUID

from google.protobuf.json_format import MessageToDict, ParseDict
from python_capabilities.v1 import python_capabilities_pb2 as pb

MAX_JSON_BYTES = 256 * 1024
# Value/ListValue adds tags and lengths per node. Text and wire are independently
# bounded; a valid 256 KiB JSON value need not fit in 256 KiB of protobuf bytes.
MAX_JSON_WIRE_BYTES = 512 * 1024
# JSON 投影的响应上限。
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# 二进制响应（页面预览图）单独放宽：预览 PNG 本来就可能大于 2 MiB。
MAX_BINARY_BYTES = 16 * 1024 * 1024
NULLABLE = frozenset({"batch_id", "source", "stage", "error_code", "recognition_mode", "source_edition"})
TIMES = frozenset({"created_at", "started_at", "finished_at"})
UUIDS = frozenset({"id", "batch_id", "paper_id"})
STRINGS = frozenset({"id", "paper_id", "paper_title", "status", "pipeline_version", "review_mode"})
# 显式 presence 的标量 bool：false 也必须写上线，不能被默认值吞掉。
BOOLEANS = frozenset({"cancel_requested", "recognition_evaluation"})


def _json_shape(value):
    count = 0
    exact = False

    def visit(item, depth):
        nonlocal count, exact
        count += 1
        if depth > 32 or count > 10000:
            raise ValueError("RPC_JSON_LIMIT")
        if item is None or type(item) in (str, bool):
            return
        if type(item) is int:
            if abs(item) > 2**53 - 1:
                exact = True
        elif type(item) is float:
            if not math.isfinite(item):
                raise ValueError("RPC_JSON_NUMBER")
        elif type(item) is list:
            for child in item:
                visit(child, depth + 1)
        elif type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise ValueError("RPC_JSON_KEY")
                visit(child, depth + 1)
        else:
            raise ValueError("RPC_JSON_TYPE")
    visit(value, 0)
    return exact


def json_to_wire(value):
    """把 JSON 兼容值编码成有界 JsonValue；超限或非有限数报错，大整数改用 canonical_json 精确保存。"""
    exact = _json_shape(value)
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("RPC_JSON_LIMIT")
    result = pb.JsonValue()
    if exact:
        result.canonical_json = raw
    else:
        ParseDict(value, result.value)
        # Small integers return from Value as floats (0 -> 0.0). If that textual
        # expansion exceeds the JSON budget, retain the original bounded JSON.
        decoded_raw = json.dumps(MessageToDict(result.value), ensure_ascii=False,
                                 allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
        if len(decoded_raw) > MAX_JSON_BYTES:
            result.canonical_json = raw
    if result.ByteSize() > MAX_JSON_WIRE_BYTES:
        raise ValueError("RPC_JSON_WIRE_LIMIT")
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("RPC_JSON_DUPLICATE_KEY")
        result[key] = value
    return result


def json_from_wire(message):
    """解析 JsonValue：校验字节上限、拒绝重复键，并回写一次编码以复用同一套约束。"""
    if message.ByteSize() > MAX_JSON_WIRE_BYTES:
        raise ValueError("RPC_JSON_WIRE_LIMIT")
    encoding = message.WhichOneof("encoding")
    if encoding == "canonical_json":
        if len(message.canonical_json) > MAX_JSON_BYTES:
            raise ValueError("RPC_JSON_LIMIT")
        try:
            result = json.loads(message.canonical_json, object_pairs_hook=_unique_object)
        except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
            raise ValueError("RPC_JSON_INVALID") from exc
    elif encoding == "value":
        result = MessageToDict(message.value)
    else:
        raise ValueError("RPC_JSON_MISSING_STATE")
    _json_shape(result)
    # Re-encoding enforces the UTF-8 size limit and finite values too.
    json_to_wire(result)
    return result


def _timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("RPC_TIMESTAMP_TIMEZONE")
    return value.astimezone(timezone.utc)


def job_to_wire(projection):
    """把导入任务投影转成 ImportJobView；字段名、类型与响应字节上限都在这里校验。"""
    message = pb.ImportJobView()
    if not isinstance(projection, dict) or set(projection) - set(message.DESCRIPTOR.fields_by_name):
        raise ValueError("RPC_JOB_FIELDS")
    for name, value in projection.items():
        if name in UUIDS and value is not None:
            value = str(UUID(str(value)))
        if name in NULLABLE:
            if value is None:
                getattr(message, name).null_value = 0
            elif isinstance(value, str):
                getattr(message, name).value = value
            else:
                raise ValueError("RPC_STRING_TYPE")
        elif name in TIMES:
            if value is None:
                getattr(message, name).null_value = 0
            else:
                getattr(message, name).value.FromDatetime(_timestamp(value))
        elif name == "stage_states":
            message.stage_states.CopyFrom(json_to_wire(value))
        else:
            if name in STRINGS and not isinstance(value, str):
                raise ValueError("RPC_STRING_TYPE")
            if name in BOOLEANS and type(value) is not bool:
                raise ValueError("RPC_BOOL_TYPE")
            if name == "retry_count" and (type(value) is not int or value < 0):
                raise ValueError("RPC_INTEGER_TYPE")
            if name == "progress" and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError("RPC_NUMBER_TYPE")
            setattr(message, name, value)
    if message.ByteSize() > MAX_RESPONSE_BYTES:
        raise ValueError("RPC_RESPONSE_LIMIT")
    return message


# 组卷网批次投影里唯一可空的字段；其余计数为 0 就是 0，不借 presence 表达「未知」。
BATCH_NULLABLE = frozenset({"reason"})
BATCH_INTEGERS = frozenset({"scanned_pages", "discovered", "new", "skipped", "restricted"})
BATCH_STRINGS = frozenset({"status", "polling_url", "execution_status"})
# 两阶段串行导入的执行时刻；None 借 presence 表达「尚未发生」，不能用零值冒充。
BATCH_TIMES = frozenset({"started_at", "paused_at", "completed_at"})
# UUID 必须先规范成字符串，与 job_to_wire 同一处理，避免把 UUID 对象当字符串校验。
BATCH_UUIDS = frozenset({"batch_id"})


def batch_to_wire(projection):
    """把组卷网批次投影转成 ZjwBatchView；字段集合与类型都按消息描述符校验。"""

    message = pb.ZjwBatchView()
    if not isinstance(projection, dict) or set(projection) - set(message.DESCRIPTOR.fields_by_name):
        raise ValueError("RPC_BATCH_FIELDS")
    for name, value in projection.items():
        if name in BATCH_UUIDS:
            value = str(UUID(str(value)))
        if name in BATCH_NULLABLE:
            if value is None:
                getattr(message, name).null_value = 0
            elif isinstance(value, str):
                getattr(message, name).value = value
            else:
                raise ValueError("RPC_STRING_TYPE")
        elif name in BATCH_TIMES:
            if value is None:
                getattr(message, name).null_value = 0
            else:
                getattr(message, name).value.FromDatetime(_timestamp(value))
        elif name == "execution_error":
            if value is not None:
                message.execution_error.CopyFrom(json_to_wire(value))
        else:
            if name in BATCH_STRINGS and not isinstance(value, str):
                raise ValueError("RPC_STRING_TYPE")
            if name in BATCH_INTEGERS and (type(value) is not int or value < 0):
                raise ValueError("RPC_INTEGER_TYPE")
            if name in ("cancel_requested", "dispatch_pending") and type(value) is not bool:
                raise ValueError("RPC_BOOL_TYPE")
            setattr(message, name, value)
    if message.ByteSize() > MAX_RESPONSE_BYTES:
        raise ValueError("RPC_RESPONSE_LIMIT")
    return message


def job_from_wire(message):
    """把 ImportJobView 解回 dict：只处理显式 presence 字段，并复用 job_to_wire 校验类型不变量。"""
    if message.ByteSize() > MAX_RESPONSE_BYTES:
        raise ValueError("RPC_RESPONSE_LIMIT")
    result = {}
    for field, value in message.ListFields():
        name = field.name
        if name in NULLABLE or name in TIMES:
            state = value.WhichOneof("state")
            if state is None or (state == "null_value" and value.null_value != 0):
                raise ValueError("RPC_NULLABLE_STATE")
            if state == "null_value":
                result[name] = None
            elif name in TIMES:
                if value.value.nanos % 1000:
                    raise ValueError("RPC_TIMESTAMP_PRECISION")
                result[name] = value.value.ToDatetime(tzinfo=timezone.utc).isoformat()
            else:
                result[name] = value.value
        elif name == "stage_states":
            result[name] = json_from_wire(value)
        else:
            result[name] = value
    # Check UUID/type invariants in incoming projections without filling missing fields.
    job_to_wire(result)
    return result
