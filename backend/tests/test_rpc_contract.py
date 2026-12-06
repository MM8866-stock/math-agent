"""No DB fixtures or server: generated wire presence; run via isolated bootstrap."""

import logging

import pytest
from python_capabilities.v1 import python_capabilities_pb2 as pb


@pytest.mark.parametrize(
    "name,wire",
    [
        ("progress", "410000000000000000"),
        ("retry_count", "6800"),
        ("cancel_requested", "7000"),
        ("recognition_evaluation", "a00100"),
    ],
)
def test_explicit_zero_false_presence(name, wire):
    """验证显式零值与 false 在协议中保留存在性，并能原样往返。"""
    message = pb.ImportJobView.FromString(bytes.fromhex(wire))
    assert message.DESCRIPTOR.fields_by_name[name].has_presence, name
    assert message.HasField(name)
    assert message.SerializeToString(deterministic=True).hex() == wire
    assert not pb.ImportJobView().HasField(name)


def _fixture():
    import json
    from pathlib import Path

    return json.loads(
        (Path(__file__).parent / "rpc_fixtures/stage1_presence.json").read_text()
    )["cases"]


@pytest.mark.parametrize("case", _fixture(), ids=lambda case: case["name"])
def test_golden_projection_and_wire(case):
    """验证投影与线上字节的黄金样例双向一致。"""
    from app.rpc.codec import job_to_wire, job_from_wire

    message = job_to_wire(case["projection"])
    assert message.SerializeToString(deterministic=True).hex() == case["wire_hex"]
    assert (
        job_from_wire(pb.ImportJobView.FromString(bytes.fromhex(case["wire_hex"])))
        == case["projection"]
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        False,
        0,
        [],
        {},
        ["中文", None, False, 0],
        {"large": 9007199254740993},
        {"huge": 10**100},
    ],
)
def test_json_values_and_exact_integer(value):
    """验证 JSON 值往返无损，字典走规范 JSON 编码且大整数不被截断。"""
    from app.rpc.codec import json_to_wire, json_from_wire

    message = json_to_wire(value)
    assert (
        json_from_wire(
            pb.JsonValue.FromString(message.SerializeToString(deterministic=True))
        )
        == value
    )
    if isinstance(value, dict) and value:
        assert message.WhichOneof("encoding") == "canonical_json"


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), "x" * (256 * 1024), [0] * 10001, {1: "bad"}]
)
def test_json_limits(value):
    """验证 NaN、超长文本、超多元素与非字符串键都被拒绝。"""
    from app.rpc.codec import json_to_wire

    with pytest.raises(ValueError):
        json_to_wire(value)


@pytest.mark.parametrize(
    "raw", [b'{"x":1,"x":2}', b"NaN", b"[[[[", b'"\xff"', b"[" * 40 + b"0" + b"]" * 40]
)
def test_json_invalid_incoming(raw):
    """验证入站非法 JSON 文本一律解码失败。"""
    from app.rpc.codec import json_from_wire

    with pytest.raises(ValueError):
        json_from_wire(pb.JsonValue(canonical_json=raw))


def test_complete_original_query_projection_and_defaults():
    """验证查询投影字段与协议定义完全一致，往返后补齐标识、时间与默认值。"""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from uuid import UUID
    from app.rpc.codec import job_to_wire, job_from_wire
    from app.services.imports.crop_recovery import POLICY, SCHEMA
    from app.services.imports.queries import _serialize

    job = SimpleNamespace(
        id=UUID(int=1),
        trace_id="trace-rpc-001",
        batch_id=None,
        status=SimpleNamespace(value="succeeded"),
        current_stage=None,
        progress=0,
        error_code=None,
        created_at=datetime(2026, 9, 29, 1, 2, 3, 123456, tzinfo=timezone.utc),
        started_at=None,
        finished_at=None,
        retry_count=0,
        cancel_requested=False,
        stage_states={"step": [False, 0, "中文", 9007199254740993]},
        stage_inputs={},
        stage_outputs={
            "regions": {
                "recovery": {"schema_version": SCHEMA, "policy": POLICY},
            }
        },
    )
    paper = SimpleNamespace(
        id=UUID(int=2), paper_title="中文 %_\\", source_provider="zjw"
    )
    original = _serialize(
        job,
        paper,
        ai_review_retryable_count=2,
        recovery={"available": False, "reason_code": None},
    )
    declared = set(pb.ImportJobView.DESCRIPTOR.fields_by_name)
    # 与 tools/migration_parity/tests/test_rpc_job_field_parity.py 同源的运行时对照：
    # job_to_wire 的严格投影在下一行就会抛 RPC_JOB_FIELDS，这里先给出可读差异。
    assert set(original) == declared, (
        "RPC_JOB_FIELDS drift: _serialize 多出 "
        f"{sorted(set(original) - declared)}，proto 多出 "
        f"{sorted(declared - set(original))}；同步 contracts/python_capabilities/v1/"
        "python_capabilities.proto 并运行 ./scripts/generate-rpc.sh --write"
    )
    actual = job_from_wire(job_to_wire(original))
    assert (
        set(actual) == set(original) == set(pb.ImportJobView.DESCRIPTOR.fields_by_name)
    )
    assert actual == {
        **original,
        "id": str(job.id),
        "paper_id": str(paper.id),
        "created_at": job.created_at.isoformat(),
    }
    assert (
        actual["pipeline_version"] == "legacy_markdown"
        and actual["review_mode"] == "manual"
    )


@pytest.mark.parametrize(
    "field,value", [("page", 0), ("page", -1), ("page_size", 0), ("page_size", 101)]
)
def test_explicit_invalid_pagination_is_not_defaulted(field, value):
    """验证显式非法分页参数不被默认值兜底，而是报参数错误。"""
    from app.rpc.imports import list_parameters
    from app.utils.errors import BusinessError

    with pytest.raises(BusinessError):
        list_parameters(pb.ListImportJobsRequest(**{field: value}))


def test_list_request_missing_empty_and_defaults():
    """验证列表请求缺省时补默认分页，显式空标题保持为空。"""
    from app.rpc.imports import list_parameters

    assert list_parameters(pb.ListImportJobsRequest()) == dict(
        status=None, source=None, title=None, page=1, page_size=20
    )
    assert (
        list_parameters(pb.ListImportJobsRequest(title="", page=2, page_size=100))[
            "title"
        ]
        == ""
    )


@pytest.mark.parametrize(
    "name,http",
    [
        ("UNAVAILABLE", 503),
        ("DEADLINE_EXCEEDED", 504),
        ("CANCELLED", 503),
        ("UNKNOWN", 502),
    ],
)
def test_transport_mapping_is_safe(name, http):
    """验证传输层错误映射为安全状态码，且不泄露细节与请求标识。"""
    import grpc
    from app.rpc.errors import map_transport_error

    status, body = map_transport_error(getattr(grpc.StatusCode, name))
    assert status == http
    assert body["error"]["request_id"] is None and "details" not in body["error"]
    assert "尚未确认操作结果" in body["error"]["message"]


@pytest.mark.parametrize("request_id", [None, "request-1"])
def test_business_error_version_presence_and_matrix(request_id):
    """验证全部业务错误码的编码与 HTTP、传输状态映射一致。"""
    from app.rpc.errors import encode_error, decode_error, transport_for
    from app.utils.errors import BusinessError, ErrorCode, http_status_for

    for code in ErrorCode:
        status, raw = encode_error(
            BusinessError(code, "Request could not be completed"), request_id
        )
        http, body = decode_error(raw, status)
        assert status == transport_for(code) and http == http_status_for(code)
        assert (
            body["error"]["request_id"] == request_id and "details" not in body["error"]
        )


def test_rejected_business_error_message_is_hidden_from_rpc_and_logs(caplog, capsys):
    from app.rpc.errors import decode_error, encode_error
    from app.utils.errors import BusinessError, ErrorCode

    raw_message = "upstream response with fake-rpc-secret"
    status, raw = encode_error(BusinessError(ErrorCode.INVALID_TOKEN, raw_message))
    _, body = decode_error(raw, status)

    assert body["error"]["message"] == "Request could not be completed"
    assert (
        "app.rpc.errors", logging.WARNING, "RPC_MESSAGE_REJECTED code=INVALID_TOKEN"
    ) in caplog.record_tuples
    assert "fake-rpc-secret" not in caplog.text
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "variant",
    [
        "bad",
        "large",
        "version",
        "code",
        "transport",
        "message",
        "details",
        "http_status",
    ],
)
def test_invalid_error_details_fail_closed(variant):
    """验证版本、码值、状态、消息与细节非法时一律按协议错误关闭。"""
    import grpc
    from app.rpc.codec import json_to_wire
    from app.rpc.errors import map_transport_error

    message = pb.BusinessErrorDetail(
        version=1, code="RESOURCE_NOT_FOUND", message="Import job not found"
    )
    message.request_id.null_value = 0
    transport = grpc.StatusCode.NOT_FOUND
    if variant == "version":
        message.version = 2
    if variant == "code":
        message.code = "FUTURE"
    if variant == "transport":
        transport = grpc.StatusCode.UNAVAILABLE
    if variant == "message":
        message.message = "http://127.0.0.1:18002 upstream-raw-body fake-secret"
    if variant == "details":
        message.details.CopyFrom(json_to_wire({"upstream": "fake-secret"}))
    if variant == "http_status":
        message.details.CopyFrom(json_to_wire({"http_status": 200}))
    raw = message.SerializeToString(deterministic=True)
    if variant == "bad":
        raw = b"\xff"
    if variant == "large":
        raw = b"x" * 8193
    status, body = map_transport_error(transport, raw, "ingress-1")
    assert status == 502 and body["error"]["code"] == "RPC_PROTOCOL_ERROR"
    assert body["error"]["request_id"] == "ingress-1"
    assert "fake-secret" not in str(body) and "details" not in body["error"]


def test_error_details_missing_null_and_empty_are_distinct():
    """验证缺失、null 与空对象三种细节状态可区分。"""
    import grpc
    from app.rpc.codec import json_to_wire
    from app.rpc.errors import decode_error

    message = pb.BusinessErrorDetail(
        version=1, code="RESOURCE_NOT_FOUND", message="Import job not found"
    )
    message.request_id.null_value = 0
    assert (
        "details"
        not in decode_error(message.SerializeToString(), grpc.StatusCode.NOT_FOUND)[1][
            "error"
        ]
    )
    for value in (None, {}):
        message.details.CopyFrom(json_to_wire(value))
        assert (
            decode_error(message.SerializeToString(), grpc.StatusCode.NOT_FOUND)[1][
                "error"
            ]["details"]
            == value
        )


@pytest.mark.asyncio
async def test_list_adapter_preserves_order_empty_collection_and_page(monkeypatch):
    """验证列表适配器保留顺序与空集合，并传递分页默认值。"""
    from unittest.mock import AsyncMock
    from app.rpc import imports

    query = AsyncMock(return_value={"items": [], "total": 0})
    monkeypatch.setattr(imports.queries, "list_import_jobs", query)
    db, identity = object(), object()
    result = await imports.list_jobs(
        db, identity=identity, request=pb.ListImportJobsRequest(page=2)
    )
    assert result.HasField("items") and list(result.items.values) == []
    assert result.total == 0 and result.page == 2 and result.page_size == 20
    query.assert_awaited_once_with(
        db,
        identity=identity,
        status=None,
        source=None,
        title=None,
        page=2,
        page_size=20,
    )
    query.return_value = {
        "items": [{"paper_title": "乙"}, {"paper_title": "甲"}],
        "total": 2,
    }
    result = await imports.list_jobs(
        db, identity=identity, request=pb.ListImportJobsRequest()
    )
    assert [item.paper_title for item in result.items.values] == ["乙", "甲"]


@pytest.mark.parametrize(
    "bind",
    [
        "0.0.0.0:18002",
        "localhost:18002",
        "[::]:18002",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "remote:18002",
    ],
)
def test_public_bind_is_rejected_without_starting_server(bind):
    """验证公网或非法监听地址被拒绝，且不启动服务。"""
    from app.rpc.server import validate_bind

    with pytest.raises(ValueError):
        validate_bind(bind)


# Independent stage-0 matrix rows, not derived from the mapper under test.
@pytest.mark.parametrize(
    "http,transport,codes",
    [
        (400, "INVALID_ARGUMENT", "VALIDATION_ERROR MISSING_FIELD"),
        (401, "UNAUTHENTICATED", "INVALID_TOKEN"),
        (403, "PERMISSION_DENIED", "ACCESS_DENIED PERMISSION_DENIED"),
        (404, "NOT_FOUND", "RESOURCE_NOT_FOUND"),
        (409, "ABORTED", "VERSION_CONFLICT PUBLICATION_SNAPSHOT_STALE"),
        (409, "ALREADY_EXISTS", "DUPLICATE_PUBLISH"),
        (
            409,
            "FAILED_PRECONDITION",
            "IDEMPOTENCY_CONFLICT RESULT_IS_CURRENT RESOURCE_IN_USE CONFIG_DISABLED SNAPSHOT_EXPIRED LLM_SPLIT_UNAVAILABLE",
        ),
        (
            409,
            "RESOURCE_EXHAUSTED",
            "SPLIT_BUDGET_EXHAUSTED SPLIT_RUNTIME_EXHAUSTED SPLIT_ATTEMPTS_EXHAUSTED",
        ),
        (413, "RESOURCE_EXHAUSTED", "FILE_TOO_LARGE"),
        (415, "INVALID_ARGUMENT", "UNSUPPORTED_FORMAT MIME_MISMATCH INVALID_FILE"),
        (422, "OUT_OF_RANGE", "PAGE_LIMIT_EXCEEDED"),
        (422, "INVALID_ARGUMENT", "UNSUPPORTED_SPLIT_STRATEGY"),
        (
            422,
            "FAILED_PRECONDITION",
            "PDF_ADMISSION_REJECTED BINDING_FAILED PURPOSE_READ_ONLY MODEL_NOT_CONFIGURED RECOGNITION_MODEL_UNAVAILABLE SPLIT_MODEL_UNAVAILABLE TASK_NOT_RETRYABLE DRAFT_NOT_PUBLISHABLE SPLIT_NOT_ALLOWED ZJW_CONTEXT_AMBIGUOUS ZJW_SPLIT_LOW_CONFIDENCE",
        ),
        (429, "RESOURCE_EXHAUSTED", "RATE_LIMITED"),
        (502, "UNAVAILABLE", "UPSTREAM_ERROR"),
        (502, "DATA_LOSS", "OUTPUT_TRUNCATED RPC_PROTOCOL_ERROR"),
        (
            500,
            "INTERNAL",
            "INTERNAL_ERROR STORAGE_CLEANUP_FAILED LLM_SCHEMA_INVALID ZJW_COLLECT_FAILED ZJW_PARSE_FAILED ZJW_ASSET_FAILED ZJW_RENDER_FAILED ZJW_SPLIT_FAILED ZJW_DRAFT_FAILED",
        ),
        (
            503,
            "UNAVAILABLE",
            "EMBEDDING_NAMESPACE_QUARANTINED LLM_SERVICE_UNAVAILABLE OCR_SERVICE_UNAVAILABLE ZJW_MINERU_FAILED CONFIG_UNAVAILABLE DIAGNOSTIC_DEPENDENCY_UNAVAILABLE CALL_TELEMETRY_UNAVAILABLE SPLIT_DEPENDENCY_UNAVAILABLE RPC_UNAVAILABLE",
        ),
        (503, "CANCELLED", "RPC_CANCELLED"),
        (504, "DEADLINE_EXCEEDED", "PARSE_TIMEOUT UPSTREAM_TIMEOUT RPC_TIMEOUT"),
    ],
)
def test_independent_error_matrix(http, transport, codes):
    """验证独立错误矩阵中每个错误码的 HTTP 与传输状态映射。"""
    import grpc
    from app.rpc.errors import transport_for
    from app.utils.errors import ErrorCode, http_status_for

    for name in codes.split():
        code = ErrorCode(name)
        assert http_status_for(code) == http
        assert transport_for(code) == getattr(grpc.StatusCode, transport)


@pytest.mark.parametrize("wire", ["3a00", "6200", "3a021001", "7a00"])
def test_wrapper_without_valid_state_is_rejected(wire):
    """验证包装缺少合法状态时解码失败。"""
    from app.rpc.codec import job_from_wire

    with pytest.raises(ValueError):
        job_from_wire(pb.ImportJobView.FromString(bytes.fromhex(wire)))


def test_timestamp_requires_timezone_and_no_precision_loss():
    """验证时间戳必须带时区，纳秒精度缺失时解码失败。"""
    from app.rpc.codec import job_to_wire, job_from_wire

    with pytest.raises(ValueError):
        job_to_wire({"created_at": "2026-09-29T01:02:03"})
    message = pb.ImportJobView()
    message.created_at.value.nanos = 1
    with pytest.raises(ValueError):
        job_from_wire(message)


@pytest.mark.parametrize("revision", [0, 1, 2**53 - 1, 2**53 + 1, 10**100])
def test_p2_integer_error_details_round_trip(revision):
    """验证整数细节按大小选择编码并原样往返，且不改动原对象。"""
    from app.rpc.errors import encode_error, map_transport_error
    from app.utils.errors import BusinessError, ErrorCode

    original = {"revision": revision}
    transport, raw = encode_error(
        BusinessError(
            ErrorCode.VERSION_CONFLICT, "Request could not be completed", original
        ),
        "request-1",
    )
    message = pb.BusinessErrorDetail.FromString(raw)
    assert message.details.WhichOneof("encoding") == (
        "canonical_json" if revision > 2**53 - 1 else "value"
    )
    status, body = map_transport_error(transport, raw, "request-1")
    assert status == 409
    assert body["error"]["details"] == original
    assert type(body["error"]["details"]["revision"]) is int
    assert original == {"revision": revision}  # no mutation at the boundary


@pytest.mark.parametrize(
    "code",
    ["RESOURCE_NOT_FOUND", "INVALID_TOKEN", "PERMISSION_DENIED", "VERSION_CONFLICT"],
)
@pytest.mark.parametrize(
    "details",
    [
        {"reason": "127.0.0.1"},
        {"field": "fake-secret"},
        {"reason": "127.0.0.1", "field": "fake-secret"},
    ],
)
def test_p2_error_details_reject_internal_addresses_and_secrets(code, details):
    """验证细节中的内网地址与密钥在发送端与接收端都被拒绝。"""
    from app.rpc.codec import json_to_wire
    from app.rpc.errors import encode_error, map_transport_error, transport_for
    from app.utils.errors import BusinessError, ErrorCode

    error_code = ErrorCode(code)
    # Sender and receiver both enforce the schema; do not rely on the peer.
    with pytest.raises(ValueError, match="RPC_ERROR_DETAILS"):
        encode_error(
            BusinessError(error_code, "Request could not be completed", details)
        )
    message = pb.BusinessErrorDetail(
        version=1, code=code, message="Request could not be completed"
    )
    message.request_id.null_value = 0
    message.details.CopyFrom(json_to_wire(details))
    status, body = map_transport_error(
        transport_for(error_code), message.SerializeToString()
    )
    assert status == 502 and body["error"]["code"] == "RPC_PROTOCOL_ERROR"
    assert "details" not in body["error"]
    assert "127.0.0.1" not in str(body) and "fake-secret" not in str(body)


@pytest.mark.parametrize(
    "code,details",
    [
        ("RESOURCE_NOT_FOUND", {"revision": 1}),
        ("INVALID_TOKEN", {"revision": 1}),
        ("PERMISSION_DENIED", {"revision": 1}),
        ("VERSION_CONFLICT", {"revision": True}),
        ("VERSION_CONFLICT", {"revision": None}),
        ("VERSION_CONFLICT", {"revision": "1"}),
        ("VERSION_CONFLICT", {"revision": -1}),
        ("VERSION_CONFLICT", {"revision": 0.5}),
        ("VERSION_CONFLICT", {"revision": float("inf")}),
        ("VERSION_CONFLICT", {"revision": float("nan")}),
        ("VERSION_CONFLICT", {"revision": float(2**53)}),
        ("VERSION_CONFLICT", {"unregistered": 1}),
    ],
)
def test_p2_error_details_enforce_code_and_numeric_field_schema(code, details):
    """验证细节字段必须匹配错误码允许的数值字段与类型。"""
    from app.rpc.errors import encode_error
    from app.utils.errors import BusinessError, ErrorCode

    with pytest.raises(ValueError, match="RPC_ERROR_DETAILS"):
        encode_error(
            BusinessError(ErrorCode(code), "Request could not be completed", details)
        )


@pytest.mark.parametrize("extra", [0, 2169])
def test_p2_json_text_and_value_wire_have_separate_budgets(extra):
    """验证文本预算与值编码的线上预算各自独立计算。"""
    import json
    from app.rpc.codec import MAX_JSON_BYTES, json_to_wire, json_from_wire

    value = ["x" * 23] * 9999
    value[-1] += "x" * extra
    raw = json.dumps(value, separators=(",", ":")).encode()
    assert len(raw) == 259975 + extra <= MAX_JSON_BYTES
    message = json_to_wire(value)
    assert message.WhichOneof("encoding") == "value"
    assert message.ByteSize() == 269981 + extra + (2 if extra else 0)
    assert message.ByteSize() > MAX_JSON_BYTES + 16
    assert json_from_wire(pb.JsonValue.FromString(message.SerializeToString())) == value


def test_p2_json_text_limit_applies_to_both_encoding_directions():
    """验证 JSON 文本上限在编码与解码两个方向都生效。"""
    from app.rpc.codec import MAX_JSON_BYTES, json_to_wire, json_from_wire

    for size in (MAX_JSON_BYTES - 2, MAX_JSON_BYTES - 1):
        value = "x" * size
        incoming = pb.JsonValue()
        incoming.value.string_value = value
        if size + 2 <= MAX_JSON_BYTES:
            assert json_from_wire(json_to_wire(value)) == value
            assert json_from_wire(incoming) == value
        else:
            with pytest.raises(ValueError, match="RPC_JSON_LIMIT"):
                json_to_wire(value)
            with pytest.raises(ValueError, match="RPC_JSON_LIMIT"):
                json_from_wire(incoming)


def test_p2_integer_json_near_text_limit_round_trips():
    """验证接近文本上限的整数数组仍能完整往返。"""
    import json
    from app.rpc.codec import MAX_JSON_BYTES, json_to_wire, json_from_wire

    # Value restores small ints as floats (0 -> 0.0); that must not turn an
    # encoder-accepted value into a decoder text-budget failure.
    value = [0] * 9998 + ["x" * (MAX_JSON_BYTES - 20000)]
    assert len(json.dumps(value, separators=(",", ":")).encode()) == MAX_JSON_BYTES
    assert json_from_wire(json_to_wire(value)) == value


@pytest.mark.parametrize("value", [["x"] * 3, {"revision": 2**53 + 1}])
def test_p2_wire_budget_is_checked_in_both_directions(monkeypatch, value):
    """验证线上字节预算在编码与解码两个方向都校验。"""
    from app.rpc import codec

    message = codec.json_to_wire(value)
    assert codec.MAX_JSON_WIRE_BYTES == 512 * 1024
    monkeypatch.setattr(codec, "MAX_JSON_WIRE_BYTES", message.ByteSize())
    assert codec.json_from_wire(codec.json_to_wire(value)) == value
    monkeypatch.setattr(codec, "MAX_JSON_WIRE_BYTES", message.ByteSize() - 1)
    with pytest.raises(ValueError, match="RPC_JSON_WIRE_LIMIT"):
        codec.json_to_wire(value)
    with pytest.raises(ValueError, match="RPC_JSON_WIRE_LIMIT"):
        codec.json_from_wire(message)


def test_p2_canonical_json_input_text_budget_precedes_parsing():
    """验证规范 JSON 原文的字节预算在解析之前先检查。"""
    from app.rpc.codec import MAX_JSON_BYTES, json_from_wire

    # Raw JSON bytes have their own budget even if parsing would shrink them.
    message = pb.JsonValue(canonical_json=b" " * (MAX_JSON_BYTES - 3) + b"null")
    with pytest.raises(ValueError, match="RPC_JSON_LIMIT"):
        json_from_wire(message)


# --- J3 保留批次：清单字段、项投影与列表摘要 ---------------------------------------------


def _item(**overrides):
    from datetime import datetime, timezone
    from uuid import UUID

    projection = {
        "id": UUID("61000000-0000-0000-0000-000000000001"),
        "source_order": 0,
        "source_url": "https://www.zujuan.com/papers/1",
        "paper_title": None,
        "paper_id": None,
        "job_id": None,
        "status": "discovered",
        "error_code": None,
        "error_detail": None,
        "updated_at": datetime(2026, 2, 1, tzinfo=timezone.utc),
    }
    projection.update(overrides)
    return projection


def test_item_view_preserves_null_presence_and_zero_order():
    """项的未关联字段走 null_value、source_order=0 与时间原样保留。"""
    from app.rpc.codec import item_to_wire

    message = item_to_wire(_item())
    assert message.id == "61000000-0000-0000-0000-000000000001"
    assert message.source_order == 0
    assert message.paper_title.WhichOneof("state") == "null_value"
    assert message.paper_id.WhichOneof("state") == "null_value"
    assert message.job_id.WhichOneof("state") == "null_value"
    assert message.error_code.WhichOneof("state") == "null_value"
    assert not message.HasField("error_detail")
    assert message.updated_at.WhichOneof("state") == "value"


def test_item_view_coerces_uuid_objects_for_paper_and_job():
    """paper_id/job_id 是 UUID 对象时也要规范成字符串，不能被当成非法类型。"""
    from uuid import UUID

    from app.rpc.codec import item_to_wire

    message = item_to_wire(
        _item(
            paper_id=UUID("70000000-0000-0000-0000-000000000001"),
            job_id=UUID("50000000-0000-0000-0000-000000000001"),
            error_detail={"message": "boom"},
        )
    )
    assert message.paper_id.value == "70000000-0000-0000-0000-000000000001"
    assert message.job_id.value == "50000000-0000-0000-0000-000000000001"
    from app.rpc.codec import json_from_wire

    assert json_from_wire(message.error_detail) == {"message": "boom"}


def test_item_to_wire_rejects_unknown_or_ill_typed_fields():
    """项投影的未知键与类型错误都 fail closed。"""
    from app.rpc.codec import item_to_wire

    with pytest.raises(ValueError):
        item_to_wire({**_item(), "unexpected": 1})
    with pytest.raises(ValueError):
        item_to_wire({**_item(), "source_order": -1})
    with pytest.raises(ValueError):
        item_to_wire({**_item(), "status": 3})


def test_batch_manifest_fields_encode_items_counts_and_truncation():
    """批次清单字段：items/counts/items_truncated/current_item 全部编码到同一响应。"""
    from app.rpc.codec import batch_to_wire

    view = batch_to_wire(
        {
            "batch_id": "60000000-0000-0000-0000-000000000001",
            "status": "completed",
            "scanned_pages": 3,
            "discovered": 2,
            "new": 1,
            "skipped": 0,
            "restricted": 0,
            "reason": None,
            "cancel_requested": False,
            "polling_url": "/api/v1/imports/batches/60000000-0000-0000-0000-000000000001",
            "dispatch_pending": False,
            "execution_status": "running",
            "started_at": None,
            "paused_at": None,
            "completed_at": None,
            "execution_error": None,
            "items": [_item()],
            "counts": {"discovered": 1},
            "items_truncated": True,
            "current_item": _item(status="running"),
        }
    )
    assert len(view.items) == 1
    assert view.items[0].id == "61000000-0000-0000-0000-000000000001"
    assert view.items_truncated is True
    assert view.current_item.status == "running"
    from app.rpc.codec import json_from_wire

    assert json_from_wire(view.counts) == {"discovered": 1}


def test_batch_summary_to_wire_rejects_unknown_fields():
    """列表摘要的未知键 fail closed，缺省 created_at 走 null_value。"""
    from app.rpc.codec import batch_summary_to_wire

    base = {
        "batch_id": "60000000-0000-0000-0000-000000000001",
        "status": "completed",
        "execution_status": "idle",
        "created_at": None,
        "discovered": 0,
        "new": 0,
        "skipped": 0,
        "restricted": 0,
        "counts": {},
        "reason": None,
    }
    message = batch_summary_to_wire(base)
    assert message.created_at.WhichOneof("state") == "null_value"
    assert message.reason.WhichOneof("state") == "null_value"
    with pytest.raises(ValueError):
        batch_summary_to_wire({**base, "extra": 1})


def test_service_declares_the_retained_batch_methods():
    """服务描述符必须声明五条保留批次方法与既有方法，防止漏注册。"""
    names = set(pb.DESCRIPTOR.services_by_name["PythonCapabilitiesV1"].methods_by_name)
    assert {
        "ListImportBatches",
        "GetImportBatch",
        "StartImportBatch",
        "ResumeImportBatch",
        "CancelImportBatchExecution",
        "RetryImportBatchItem",
    } <= names
    assert {"ListImportJobs", "GetImportJob", "SubmitZjwBatch", "CancelImportDiscovery"} <= names
