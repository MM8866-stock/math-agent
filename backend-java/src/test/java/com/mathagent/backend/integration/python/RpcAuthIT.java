package com.mathagent.backend.integration.python;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.contracts.pythoncapabilities.v1.BatchKey;
import com.mathagent.contracts.pythoncapabilities.v1.BusinessErrorDetail;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobView;
import com.mathagent.contracts.pythoncapabilities.v1.JobKey;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsResponse;
import com.mathagent.contracts.pythoncapabilities.v1.NullableString;
import com.mathagent.contracts.pythoncapabilities.v1.PythonCapabilitiesV1Grpc;
import io.grpc.CallOptions;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Metadata;
import io.grpc.MethodDescriptor;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.protobuf.ProtoUtils;
import io.grpc.stub.ClientCalls;
import io.grpc.stub.MetadataUtils;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * Python 侧独立鉴权：绕过 Java HTTP 入口，直接用真实 gRPC 调 127.0.0.1:18004。
 *
 * <p>证明 Java 只透传原始 Bearer，身份只能由 Python 验证后的 JWT 得出；伪造 metadata、缺/重复 authorization、错误签名、过期与畸形 Bearer
 * 都在 Python 侧被拒，且业务错误保留原 transport 与关联 ID。
 */
class RpcAuthIT {
  private static final String TRAILER = "mathagent-error-bin";
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final Metadata.Key<String> AUTHORIZATION =
      Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);
  private static final Metadata.Key<String> REQUEST_ID =
      Metadata.Key.of("x-request-id", Metadata.ASCII_STRING_MARSHALLER);
  private static final List<Map<String, Object>> OBSERVED = new ArrayList<>();
  private static final Set<String> METHODS = new TreeSet<>();
  private static RpcTestServer server;
  private static ManagedChannel channel;
  private static int calls;
  private static int opened;
  private static int closed;
  private static String snapshotBefore;
  private static String snapshotAfter;
  private static Map<String, Long> tableCounts = Map.of();
  private static String alembic;
  private static String redisBefore;
  private static String redisAfter;

  @BeforeAll
  /** 启动隔离的 Python RPC 参考进程，供直连鉴权测试使用。 */
  static void startServer() throws Exception {
    Exception last = null;
    for (int attempt = 0; attempt < 6; attempt++) {
      try {
        server = new RpcTestServer("");
        last = null;
        break;
      } catch (Exception error) {
        last = error;
        Thread.sleep(500);
      }
    }
    if (last != null) {
      throw new IllegalStateException("RPC_IT_SERVER_START_FAILED " + last, last);
    }
    channel =
        ManagedChannelBuilder.forTarget(RpcTestServer.BIND).usePlaintext().disableRetry().build();
  }

  @AfterAll
  /** 汇总鉴权用例证据并落盘。 */
  static void writeEvidence() throws Exception {
    try {
      calls = server.count("call");
      opened = server.count("session_open");
      closed = server.count("session_closed");
      METHODS.addAll(observedMethods());
    } finally {
      try {
        if (channel != null) {
          channel.shutdownNow();
          channel.awaitTermination(5, TimeUnit.SECONDS);
        }
      } finally {
        if (server != null) {
          server.close();
        }
      }
    }
    Map<String, Object> rpc = new LinkedHashMap<>();
    rpc.put("calls", calls);
    rpc.put("sessions_opened", opened);
    rpc.put("sessions_closed", closed);
    rpc.put("cancels", 0);
    rpc.put("methods", new ArrayList<>(METHODS));
    Map<String, Object> readback = new LinkedHashMap<>();
    readback.put("before_sha256", snapshotBefore);
    readback.put("after_sha256", snapshotAfter);
    readback.put("tables", tableCounts);
    readback.put("alembic", alembic);
    readback.put("redis_keys", redisBefore);
    readback.put("redis_keys_after", redisAfter);
    Map<String, Object> document = new LinkedHashMap<>();
    document.put("kind", "rpc-auth");
    document.put("http", OBSERVED);
    document.put("rpc", rpc);
    document.put("readback", readback);
    RpcTestSupport.writeEvidence("rpc-auth-evidence.json", document);
  }

  @Test
  void legalTokenIsIndependentlyVerifiedAndServed() throws Exception {
    ListImportJobsResponse response =
        list(RpcTestSupport.bearer(RpcTestSupport.userToken()), "auth-legal", List.of());
    // 夹具里 user 可见三条（成功、失败、可重试）。
    assertEquals(3, response.getTotal());
    assertEquals(3, response.getItems().getValuesCount());
    assertEquals(RpcTestSupport.JOB_SUCCEEDED, response.getItems().getValues(0).getId());
    assertEquals(RpcTestSupport.JOB_FAILED, response.getItems().getValues(1).getId());
    assertEquals(0, response.getItems().getValues(0).getRetryCount());
    assertEquals(2, response.getItems().getValues(1).getRetryCount());
  }

  @Test
  void missingAuthorizationIsRejected() {
    StatusRuntimeException error = listError(null, "auth-missing", List.of());
    assertBusinessError(
        error,
        Status.Code.UNAUTHENTICATED,
        "INVALID_TOKEN",
        "Exactly one authorization is required");
  }

  @Test
  void duplicateAuthorizationIsRejected() throws Exception {
    StatusRuntimeException error =
        listError(
            RpcTestSupport.bearer(RpcTestSupport.userToken()),
            "auth-duplicate",
            List.of(
                Map.entry("authorization", RpcTestSupport.bearer(RpcTestSupport.adminToken()))));
    assertBusinessError(
        error,
        Status.Code.UNAUTHENTICATED,
        "INVALID_TOKEN",
        "Exactly one authorization is required");
  }

  @Test
  void identitySpoofingMetadataIsRejected() throws Exception {
    for (String name : List.of("x-user-id", "role")) {
      StatusRuntimeException error =
          listError(
              RpcTestSupport.bearer(RpcTestSupport.userToken()),
              "auth-spoof",
              List.of(Map.entry(name, RpcTestSupport.ADMIN)));
      assertBusinessError(
          error, Status.Code.UNAUTHENTICATED, "INVALID_TOKEN", "Invalid authentication metadata");
    }
  }

  @Test
  void forgedSignatureIsRejected() throws Exception {
    // 未审定的 jwt 异常文本必须被 fail closed 成固定消息，绝不回显原始异常。
    assertBusinessError(
        listError(RpcTestSupport.bearer(RpcTestSupport.forgedToken()), "auth-forged", List.of()),
        Status.Code.UNAUTHENTICATED,
        "INVALID_TOKEN",
        "Request could not be completed");
  }

  @Test
  void expiredTokenIsRejected() throws Exception {
    String expired =
        RpcTestSupport.token(RpcTestSupport.USER, "user", Instant.now().minusSeconds(120));
    StatusRuntimeException error =
        listError(RpcTestSupport.bearer(expired), "auth-expired", List.of());
    assertBusinessError(error, Status.Code.UNAUTHENTICATED, "INVALID_TOKEN", "Token has expired");
  }

  @Test
  void malformedBearerIsRejected() throws Exception {
    for (String header : List.of("Basic abc", "bearer " + RpcTestSupport.userToken())) {
      StatusRuntimeException error = listError(header, "auth-malformed", List.of());
      assertBusinessError(
          error, Status.Code.UNAUTHENTICATED, "INVALID_TOKEN", "Missing or malformed bearer token");
    }
  }

  @Test
  void onlyTheRegisteredMethodsAreServed() {
    List<String> published =
        PythonCapabilitiesV1Grpc.getServiceDescriptor().getMethods().stream()
            .map(MethodDescriptor::getBareMethodName)
            .sorted()
            .toList();
    assertEquals(
        List.of(
            "CancelImportBatchExecution",
            "CancelImportDiscovery",
            "CancelImportJob",
            "DeleteImportJob",
            "GetImportBatch",
            "GetImportJob",
            "GetImportPagePreview",
            "GetRecognitionOptions",
            "ListImportBatches",
            "ListImportJobs",
            "ReprocessImportJob",
            "ResumeImportBatch",
            "RetryImportBatchItem",
            "RetryImportJob",
            "StartImportBatch",
            "SubmitZjwBatch"),
        published);
    // 真实调用一个**尚未注册**的写/控制方法名（重处理仍在 J3-3 待办里）：服务端必须回 UNIMPLEMENTED。
    // 这里不能再用已注册的方法名 —— 那会返回 UNAUTHENTICATED，断言就失去意义。
    MethodDescriptor<JobKey, ImportJobView> unknown =
        MethodDescriptor.<JobKey, ImportJobView>newBuilder()
            .setType(MethodDescriptor.MethodType.UNARY)
            .setFullMethodName(
                "mathagent.python_capabilities.v1.PythonCapabilitiesV1/UploadImportFile")
            .setRequestMarshaller(ProtoUtils.marshaller(JobKey.getDefaultInstance()))
            .setResponseMarshaller(ProtoUtils.marshaller(ImportJobView.getDefaultInstance()))
            .build();
    StatusRuntimeException error =
        assertThrows(
            StatusRuntimeException.class,
            () ->
                ClientCalls.blockingUnaryCall(
                    channel,
                    unknown,
                    CallOptions.DEFAULT.withDeadlineAfter(5, TimeUnit.SECONDS),
                    JobKey.newBuilder().setJobId(RpcTestSupport.MISSING_JOB).build()));
    assertEquals(Status.Code.UNIMPLEMENTED, error.getStatus().getCode());
  }

  @Test
  void businessErrorKeepsTransportAndRequestId() throws Exception {
    Metadata headers = new Metadata();
    headers.put(AUTHORIZATION, RpcTestSupport.bearer(RpcTestSupport.userToken()));
    headers.put(REQUEST_ID, "auth-detail-1");
    var stub =
        PythonCapabilitiesV1Grpc.newBlockingStub(channel)
            .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(headers))
            .withDeadlineAfter(5, TimeUnit.SECONDS);
    StatusRuntimeException error =
        assertThrows(
            StatusRuntimeException.class,
            () ->
                stub.getImportJob(
                    JobKey.newBuilder().setJobId(RpcTestSupport.MISSING_JOB).build()));
    assertEquals(Status.Code.NOT_FOUND, error.getStatus().getCode());
    BusinessErrorDetail detail = detail(error);
    assertEquals("RESOURCE_NOT_FOUND", detail.getCode());
    assertEquals("Import job not found", detail.getMessage());
    assertEquals("auth-detail-1", detail.getRequestId().getValue());
    record(detail, "RESOURCE_NOT_FOUND");

    // 批次状态与任务详情同口径：不存在时也是 NOT_FOUND 加白名单文案，不是网关错误。
    StatusRuntimeException batchError =
        assertThrows(
            StatusRuntimeException.class,
            () ->
                stub.getImportBatch(
                    BatchKey.newBuilder()
                        .setBatchId("60000000-0000-0000-0000-0000000000ff")
                        .build()));
    assertEquals(Status.Code.NOT_FOUND, batchError.getStatus().getCode());
    BusinessErrorDetail batchDetail = detail(batchError);
    assertEquals("RESOURCE_NOT_FOUND", batchDetail.getCode());
    assertEquals("Import batch not found", batchDetail.getMessage());
    assertEquals("auth-detail-1", batchDetail.getRequestId().getValue());
  }

  @Test
  void directReadsWriteNothing() throws Exception {
    Map<String, String> before = RpcTestSupport.snapshot();
    Map<String, Long> countsBefore = RpcTestSupport.tableCounts();
    list(RpcTestSupport.bearer(RpcTestSupport.userToken()), "auth-zero", List.of());
    assertEquals(countsBefore, RpcTestSupport.tableCounts());
    Map<String, String> after = RpcTestSupport.snapshot();
    assertEquals(before, after);
    // 可丢弃任务可能已被 PythonCapabilitiesIT 的成功删除用例删掉，因此只要求下界；
    // 真正的零写保证是上面的 before == after。
    assertTrue(countsBefore.get("import_jobs") >= 3L);
    assertEquals(3L, countsBefore.get("import_batches"));
    assertEquals(1L, countsBefore.get("audit_events"));
    snapshotBefore = digest(before);
    snapshotAfter = digest(after);
    tableCounts = countsBefore;
    alembic = before.get("alembic");
    redisBefore = before.get("redis");
    redisAfter = after.get("redis");
    assertTrue(redisBefore.contains("dbsize"));
  }

  // --- helpers ---------------------------------------------------------------------------

  private static ListImportJobsResponse list(
      String authorization, String requestId, List<Map.Entry<String, String>> extra) {
    return call(authorization, requestId, extra, true);
  }

  private static StatusRuntimeException listError(
      String authorization, String requestId, List<Map.Entry<String, String>> extra) {
    return call(authorization, requestId, extra, false);
  }

  @SuppressWarnings("unchecked")
  private static <T> T call(
      String authorization,
      String requestId,
      List<Map.Entry<String, String>> extra,
      boolean expectSuccess) {
    Metadata headers = new Metadata();
    if (authorization != null) {
      headers.put(AUTHORIZATION, authorization);
    }
    if (requestId != null) {
      headers.put(REQUEST_ID, requestId);
    }
    for (Map.Entry<String, String> entry : extra) {
      headers.put(
          Metadata.Key.of(entry.getKey(), Metadata.ASCII_STRING_MARSHALLER), entry.getValue());
    }
    var stub =
        PythonCapabilitiesV1Grpc.newBlockingStub(channel)
            .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(headers))
            .withDeadlineAfter(5, TimeUnit.SECONDS);
    try {
      ListImportJobsResponse response =
          stub.listImportJobs(
              ListImportJobsRequest.newBuilder().setPage(1).setPageSize(20).build());
      assertTrue(expectSuccess, "unexpected success");
      return (T) response;
    } catch (StatusRuntimeException error) {
      if (expectSuccess) {
        throw error;
      }
      return (T) error;
    }
  }

  /** 断言业务错误保留原 transport、code 与关联 ID。 */
  private static void assertBusinessError(
      StatusRuntimeException error, Status.Code transport, String code, String message) {
    assertEquals(transport, error.getStatus().getCode());
    BusinessErrorDetail detail = detail(error);
    assertEquals(code, detail.getCode());
    assertEquals(message, detail.getMessage());
    record(detail, code);
  }

  private static BusinessErrorDetail detail(StatusRuntimeException error) {
    Metadata trailers = error.getTrailers();
    assertNotNull(trailers, "trailing metadata missing");
    byte[] raw = trailers.get(Metadata.Key.of(TRAILER, Metadata.BINARY_BYTE_MARSHALLER));
    assertNotNull(raw, "business detail trailer missing");
    try {
      return BusinessErrorDetail.parseFrom(raw);
    } catch (Exception decodeError) {
      throw new IllegalStateException("RPC_IT_DETAIL_DECODE", decodeError);
    }
  }

  /** 记录一条业务错误详情，供证据汇总。 */
  private static void record(BusinessErrorDetail detail, String code) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("name", code);
    // 与 Java 入口同一矩阵：业务码决定最终 HTTP 状态。
    item.put("status", RpcErrorMapper.httpStatus(code));
    item.put("code", code);
    item.put("message", detail.getMessage());
    item.put(
        "request_id",
        detail.getRequestId().getStateCase() == NullableString.StateCase.VALUE
            ? detail.getRequestId().getValue()
            : null);
    OBSERVED.add(item);
  }

  private static Set<String> observedMethods() {
    Set<String> names = new TreeSet<>();
    for (String line : server.events()) {
      for (String name : List.of("ListImportJobs", "GetImportJob", "GetImportBatch")) {
        if (line.contains("\"event\":\"method:" + name + "\"")) {
          names.add(name);
        }
      }
    }
    return names;
  }

  private static String digest(Map<String, String> snapshot) throws Exception {
    return HexFormat.of()
        .formatHex(
            MessageDigest.getInstance("SHA-256")
                .digest(JSON.writeValueAsBytes(new TreeMap<>(snapshot))));
  }
}
