/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/python/RpcErrorMapper.java）。
 */
package com.mathagent.backend.integration.python;

import com.fasterxml.jackson.databind.JsonNode;
import com.google.protobuf.InvalidProtocolBufferException;
import com.mathagent.contracts.pythoncapabilities.v1.BusinessErrorDetail;
import com.mathagent.contracts.pythoncapabilities.v1.NullableString;
import io.grpc.Metadata;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * 与 Python `app.rpc.errors` 同一错误矩阵的客户端映射。
 *
 * <p>只有可严格解码、code/transport 一致、消息在审定白名单内的业务详情才会还原原 HTTP 状态；其余一律 502 RPC_PROTOCOL_ERROR，绝不透传上游
 * message/details/地址。四类无详情 transport 分别映射 503/504/503/502。
 */
public final class RpcErrorMapper {
  static final String TRAILER = "mathagent-error-bin";
  static final int MAX_DETAIL_BYTES = 8192;
  private static final Pattern REQUEST_ID = Pattern.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}");
  private static final Set<String> CONFLICT_INTEGER_FIELDS =
      Set.of("revision", "expected_revision", "current_version", "expected_version");
  static final Map<String, String> RPC_MESSAGES =
      Map.of(
          "RPC_UNAVAILABLE", "处理服务暂时不可用，尚未确认操作结果。",
          "RPC_TIMEOUT", "等待处理服务响应超时，尚未确认操作结果。",
          "RPC_CANCELLED", "与处理服务的请求连接已取消，尚未确认操作结果。",
          "RPC_PROTOCOL_ERROR", "处理服务响应异常，尚未确认操作结果。");

  /** 57 个业务码到 HTTP 状态的唯一事实源，必须与 Python `_ERROR_HTTP_STATUS` 完全一致。 */
  private static final Map<String, Integer> HTTP =
      Map.ofEntries(
          Map.entry("VALIDATION_ERROR", 400),
          Map.entry("MISSING_FIELD", 400),
          Map.entry("INVALID_TOKEN", 401),
          Map.entry("ACCESS_DENIED", 403),
          Map.entry("PERMISSION_DENIED", 403),
          Map.entry("RESOURCE_NOT_FOUND", 404),
          Map.entry("VERSION_CONFLICT", 409),
          Map.entry("DUPLICATE_PUBLISH", 409),
          Map.entry("IDEMPOTENCY_CONFLICT", 409),
          Map.entry("RESULT_IS_CURRENT", 409),
          Map.entry("RESOURCE_IN_USE", 409),
          Map.entry("CONFIG_DISABLED", 409),
          Map.entry("SNAPSHOT_EXPIRED", 409),
          Map.entry("PUBLICATION_SNAPSHOT_STALE", 409),
          Map.entry("LLM_SPLIT_UNAVAILABLE", 409),
          Map.entry("SPLIT_BUDGET_EXHAUSTED", 409),
          Map.entry("SPLIT_RUNTIME_EXHAUSTED", 409),
          Map.entry("SPLIT_ATTEMPTS_EXHAUSTED", 409),
          Map.entry("SPLIT_DEPENDENCY_UNAVAILABLE", 503),
          Map.entry("FILE_TOO_LARGE", 413),
          Map.entry("UNSUPPORTED_FORMAT", 415),
          Map.entry("MIME_MISMATCH", 415),
          Map.entry("INVALID_FILE", 415),
          Map.entry("PAGE_LIMIT_EXCEEDED", 422),
          Map.entry("PDF_ADMISSION_REJECTED", 422),
          Map.entry("BINDING_FAILED", 422),
          Map.entry("PURPOSE_READ_ONLY", 422),
          Map.entry("MODEL_NOT_CONFIGURED", 422),
          Map.entry("RECOGNITION_MODEL_UNAVAILABLE", 422),
          Map.entry("SPLIT_MODEL_UNAVAILABLE", 422),
          Map.entry("EMBEDDING_NAMESPACE_QUARANTINED", 503),
          Map.entry("TASK_NOT_RETRYABLE", 422),
          Map.entry("DRAFT_NOT_PUBLISHABLE", 422),
          Map.entry("SPLIT_NOT_ALLOWED", 422),
          Map.entry("UNSUPPORTED_SPLIT_STRATEGY", 422),
          Map.entry("ZJW_CONTEXT_AMBIGUOUS", 422),
          Map.entry("ZJW_SPLIT_LOW_CONFIDENCE", 422),
          Map.entry("RATE_LIMITED", 429),
          Map.entry("UPSTREAM_ERROR", 502),
          Map.entry("OUTPUT_TRUNCATED", 502),
          Map.entry("DIAGNOSTIC_DEPENDENCY_UNAVAILABLE", 503),
          Map.entry("CALL_TELEMETRY_UNAVAILABLE", 503),
          Map.entry("INTERNAL_ERROR", 500),
          Map.entry("STORAGE_CLEANUP_FAILED", 500),
          Map.entry("LLM_SCHEMA_INVALID", 500),
          Map.entry("ZJW_COLLECT_FAILED", 500),
          Map.entry("ZJW_PARSE_FAILED", 500),
          Map.entry("ZJW_ASSET_FAILED", 500),
          Map.entry("ZJW_RENDER_FAILED", 500),
          Map.entry("ZJW_SPLIT_FAILED", 500),
          Map.entry("ZJW_DRAFT_FAILED", 500),
          Map.entry("LLM_SERVICE_UNAVAILABLE", 503),
          Map.entry("OCR_SERVICE_UNAVAILABLE", 503),
          Map.entry("CONFIG_UNAVAILABLE", 503),
          Map.entry("ZJW_MINERU_FAILED", 503),
          Map.entry("PARSE_TIMEOUT", 504),
          Map.entry("UPSTREAM_TIMEOUT", 504),
          Map.entry("RPC_UNAVAILABLE", 503),
          Map.entry("RPC_TIMEOUT", 504),
          Map.entry("RPC_CANCELLED", 503),
          Map.entry("RPC_PROTOCOL_ERROR", 502));

  private static final Map<Integer, Status.Code> HTTP_TRANSPORT =
      Map.ofEntries(
          Map.entry(400, Status.Code.INVALID_ARGUMENT),
          Map.entry(401, Status.Code.UNAUTHENTICATED),
          Map.entry(403, Status.Code.PERMISSION_DENIED),
          Map.entry(404, Status.Code.NOT_FOUND),
          Map.entry(409, Status.Code.FAILED_PRECONDITION),
          Map.entry(413, Status.Code.RESOURCE_EXHAUSTED),
          Map.entry(415, Status.Code.INVALID_ARGUMENT),
          Map.entry(422, Status.Code.FAILED_PRECONDITION),
          Map.entry(429, Status.Code.RESOURCE_EXHAUSTED),
          Map.entry(500, Status.Code.INTERNAL),
          Map.entry(502, Status.Code.UNAVAILABLE),
          Map.entry(503, Status.Code.UNAVAILABLE),
          Map.entry(504, Status.Code.DEADLINE_EXCEEDED));
  private static final Map<String, Status.Code> TRANSPORT_OVERRIDES =
      Map.ofEntries(
          Map.entry("VERSION_CONFLICT", Status.Code.ABORTED),
          Map.entry("PUBLICATION_SNAPSHOT_STALE", Status.Code.ABORTED),
          Map.entry("DUPLICATE_PUBLISH", Status.Code.ALREADY_EXISTS),
          Map.entry("SPLIT_BUDGET_EXHAUSTED", Status.Code.RESOURCE_EXHAUSTED),
          Map.entry("SPLIT_RUNTIME_EXHAUSTED", Status.Code.RESOURCE_EXHAUSTED),
          Map.entry("SPLIT_ATTEMPTS_EXHAUSTED", Status.Code.RESOURCE_EXHAUSTED),
          Map.entry("PAGE_LIMIT_EXCEEDED", Status.Code.OUT_OF_RANGE),
          Map.entry("UNSUPPORTED_SPLIT_STRATEGY", Status.Code.INVALID_ARGUMENT),
          Map.entry("OUTPUT_TRUNCATED", Status.Code.DATA_LOSS),
          Map.entry("RPC_CANCELLED", Status.Code.CANCELLED),
          Map.entry("RPC_PROTOCOL_ERROR", Status.Code.DATA_LOSS));

  /**
   * 终态判定把当前状态拼进文案（`Discovery is already terminal: <status>`），无法整串白名单。
   *
   * <p>只放行这一个前缀且后缀必须是已知状态值，其余仍 fail closed。
   */
  private static boolean terminalConflict(String message) {
    if (!message.startsWith(TERMINAL_PREFIX)) return false;
    return TERMINAL_STATUSES.contains(message.substring(TERMINAL_PREFIX.length()));
  }

  private static final String TERMINAL_PREFIX = "Discovery is already terminal: ";
  private static final Set<String> TERMINAL_STATUSES = Set.of("completed", "failed", "cancelled");

  /** 已启用的方法可达的审定消息；其余 fail closed。与 Python 的 SAFE_READ_MESSAGES 同步。 */
  private static final Set<String> SAFE_MESSAGES =
      Set.of(
          "Import job not found",
          "Administrator permission required",
          "Permission denied",
          "Invalid token",
          "Token expired",
          "Invalid authentication metadata",
          "Exactly one authorization is required",
          "Missing or malformed bearer token",
          "Token missing user_id",
          "Invalid user_id in token",
          "Invalid role in token",
          "无权访问该导入任务的未发布材料",
          "Token has expired",
          "Invalid import query",
          "Invalid batch_id",
          "Import batch not found",
          "Invalid zjw batch request",
          "URL query contains forbidden credential fields",
          "Only the batch creator or an administrator may cancel discovery",
          "Only failed import jobs may be retried",
          "Only administrators may control reprocessing jobs",
          "Only the creator may control this import",
          "Import job is not terminal",
          "Only administrators may reprocess imports",
          "Paper not found",
          "Selected artifacts must belong to this paper",
          "Unsupported reprocess mode",
          "Validated MinerU artifacts are required",
          "Validated standard PDF is required",
          "Invalid reprocess request",
          "Running import cannot be deleted",
          "原页与当前标准 PDF 不一致",
          "Invalid job_id",
          "Request could not be completed",
          // 批次清单列表与执行控制（J3 保留批次）新增的同步文案。
          "Invalid import batch query",
          "Invalid item_id",
          "ZJW batch not found",
          "Batch item not found",
          "Only the owner or administrator may control this batch",
          "Manifest is not ready; discovery must complete first",
          "Use resume for paused batches; completed/cancelled batches cannot start",
          "Only paused batches can resume",
          "Completed batches cannot be cancelled",
          "Cancelled batches cannot retry",
          "Only failed items may be retried");

  private RpcErrorMapper() {}

  /** 返回业务码对应的 HTTP 状态；未知码抛异常，由调用方 fail closed。 */
  public static int httpStatus(String code) {
    Integer status = HTTP.get(code);
    if (status == null) {
      throw new IllegalArgumentException("RPC_ERROR_CODE");
    }
    return status;
  }

  /** 返回该错误码在 wire 上应使用的 gRPC transport code。 */
  static Status.Code transport(String code) {
    Status.Code override = TRANSPORT_OVERRIDES.get(code);
    return override != null ? override : HTTP_TRANSPORT.get(httpStatus(code));
  }

  /** 把 gRPC 失败映射为 HTTP；raw 为 trailer 原文，缺失或不可信时落到四码。 */
  public static RpcFailure toFailure(StatusRuntimeException error, String requestId) {
    Metadata trailers = error.getTrailers();
    byte[] raw =
        trailers == null
            ? null
            : trailers.get(Metadata.Key.of(TRAILER, Metadata.BINARY_BYTE_MARSHALLER));
    return map(error.getStatus().getCode(), raw, requestId);
  }

  /** 有 trailer 时先试业务详情；失败或缺失则按 transport 落到四码网关。 */
  static RpcFailure map(Status.Code transport, byte[] raw, String requestId) {
    if (raw != null) {
      try {
        return business(transport, raw, requestId);
      } catch (RuntimeException ignored) {
        // 损坏/超限/未知详情一律 fail closed 到 502，不保留任何上游字节。
      }
    }
    String code =
        switch (transport) {
          case UNAVAILABLE -> "RPC_UNAVAILABLE";
          case DEADLINE_EXCEEDED -> "RPC_TIMEOUT";
          case CANCELLED -> "RPC_CANCELLED";
          default -> "RPC_PROTOCOL_ERROR";
        };
    return gateway(code, requestId);
  }

  /** 四码网关信封；入口层在协议错误时也复用同一形状。 */
  public static RpcFailure gateway(String code, String requestId) {
    Map<String, Object> error = new LinkedHashMap<>();
    error.put("code", code);
    error.put("message", RPC_MESSAGES.get(code));
    error.put("request_id", safeRequestId(requestId));
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("error", error);
    return new RpcFailure(httpStatus(code), body);
  }

  /** 严格解码业务详情：版本、code/transport 一致性与白名单消息全部通过才还原原 HTTP 状态。 */
  private static RpcFailure business(Status.Code transport, byte[] raw, String requestId) {
    if (raw.length == 0 || raw.length > MAX_DETAIL_BYTES) {
      throw new IllegalArgumentException("RPC_ERROR_LIMIT");
    }
    BusinessErrorDetail detail;
    try {
      // 默认递归上限 100；trailer 已限制在 8 KiB 内。
      detail = BusinessErrorDetail.parseFrom(raw);
    } catch (InvalidProtocolBufferException error) {
      throw new IllegalArgumentException("RPC_ERROR_INVALID", error);
    }
    if (!detail.getUnknownFields().asMap().isEmpty() || detail.getVersion() != 1) {
      throw new IllegalArgumentException("RPC_ERROR_VERSION");
    }
    String code = detail.getCode();
    if (!HTTP.containsKey(code) || transport(code) != transport) {
      throw new IllegalArgumentException("RPC_ERROR_MISMATCH");
    }
    String message = detail.getMessage();
    if (!SAFE_MESSAGES.contains(message)
        && !message.equals(RPC_MESSAGES.get(code))
        && !terminalConflict(message)) {
      throw new IllegalArgumentException("RPC_ERROR_MESSAGE");
    }
    if (detail.getRequestId().getStateCase() == NullableString.StateCase.STATE_NOT_SET) {
      throw new IllegalArgumentException("RPC_REQUEST_ID");
    }
    if (detail.getRequestId().getStateCase() == NullableString.StateCase.NULL_VALUE
        && detail.getRequestId().getNullValue().getNumber() != 0) {
      throw new IllegalArgumentException("RPC_REQUEST_ID");
    }
    if (detail.getRequestId().getStateCase() == NullableString.StateCase.VALUE) {
      // 详情里的关联 ID 也必须是有界安全标识符，否则整条详情不可信。
      safeRequestId(detail.getRequestId().getValue());
    }
    Map<String, Object> error = new LinkedHashMap<>();
    error.put("code", code);
    error.put("message", message);
    // 入口拥有关联 ID：详情里的 request_id 只做校验，响应始终写入口值。
    error.put("request_id", safeRequestId(requestId));
    if (detail.hasDetails()) {
      error.put("details", conflictDetails(code, RpcProjection.json(detail.getDetails())));
    }
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("error", error);
    return new RpcFailure(httpStatus(code), body);
  }

  /** 关联 ID 必须是有界安全标识符，否则整条详情不可信。 */
  private static String safeRequestId(String value) {
    if (value != null && !REQUEST_ID.matcher(value).matches()) {
      throw new IllegalArgumentException("RPC_REQUEST_ID");
    }
    return value;
  }

  /** 当前两条读方法没有非空详情；只有 VERSION_CONFLICT 允许非负整数修订字段。 */
  private static Map<String, Object> conflictDetails(String code, Object decoded) {
    if (!(decoded instanceof JsonNode node) || !node.isObject()) {
      throw new IllegalArgumentException("RPC_ERROR_DETAILS");
    }
    if (node.isEmpty()) {
      return new LinkedHashMap<>();
    }
    Set<String> names = new LinkedHashSet<>();
    node.fieldNames().forEachRemaining(names::add);
    if (!code.equals("VERSION_CONFLICT") || !CONFLICT_INTEGER_FIELDS.containsAll(names)) {
      throw new IllegalArgumentException("RPC_ERROR_DETAILS");
    }
    Map<String, Object> normalized = new LinkedHashMap<>();
    for (String name :
        List.of("revision", "expected_revision", "current_version", "expected_version")) {
      JsonNode item = node.get(name);
      if (item == null) {
        continue;
      }
      if (item.isIntegralNumber() && item.bigIntegerValue().signum() >= 0) {
        normalized.put(name, item.bigIntegerValue());
      } else if (item.isFloatingPointNumber()
          && item.doubleValue() >= 0
          && item.doubleValue() <= 9007199254740991d
          && item.doubleValue() == Math.rint(item.doubleValue())) {
        normalized.put(name, (long) item.doubleValue());
      } else {
        throw new IllegalArgumentException("RPC_ERROR_DETAILS");
      }
    }
    return normalized;
  }
}
