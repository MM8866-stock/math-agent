package com.mathagent.backend.integration.python;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.google.protobuf.ByteString;
import com.google.protobuf.Message;
import com.google.protobuf.NullValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import com.mathagent.contracts.pythoncapabilities.v1.BusinessErrorDetail;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobView;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobs;
import com.mathagent.contracts.pythoncapabilities.v1.JobKey;
import com.mathagent.contracts.pythoncapabilities.v1.JsonValue;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsResponse;
import com.mathagent.contracts.pythoncapabilities.v1.NullableString;
import com.mathagent.contracts.pythoncapabilities.v1.NullableTimestamp;
import com.mathagent.contracts.pythoncapabilities.v1.PythonCapabilitiesV1Grpc;
import io.grpc.Metadata;
import io.grpc.Server;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * 纯 codec / 错误端口测试：真实回环 gRPC server + 真实 TCP 客户端，不连数据库、不启动 Spring。
 *
 * <p>覆盖四码映射、业务详情严格解码、presence/时间/JSON 投影与超限 fail closed。
 */
class PythonCapabilitiesTest {
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final String REQUEST_ID = "req-0001";
  private static final RpcCallContext CONTEXT =
      new RpcCallContext("Bearer test.token.value", REQUEST_ID);
  private static Server server;
  private static PythonCapabilitiesClient client;
  private static volatile Script script;

  /** 每条用例脚本：要么返回响应，要么以指定 status/trailer 失败。 */
  static final class Script {
    Message response;
    StatusRuntimeException error;
  }

  @BeforeAll
  static void startServer() throws Exception {
    server =
        NettyServerBuilder.forAddress(new InetSocketAddress("127.0.0.1", 0))
            .maxInboundMessageSize(4 * 1024 * 1024)
            .addService(new Fake())
            .build()
            .start();
    client = new PythonCapabilitiesClient("127.0.0.1:" + server.getPort());
  }

  @AfterAll
  static void stopServer() throws Exception {
    client.close();
    server.shutdownNow();
  }

  /** 回环 gRPC 桩服务：按当前脚本返回响应，或以指定 status/trailer 失败。 */
  static final class Fake extends PythonCapabilitiesV1Grpc.PythonCapabilitiesV1ImplBase {
    @Override
    /** 覆写 list_import_jobs，按当前脚本返回。 */
    public void listImportJobs(
        ListImportJobsRequest request, StreamObserver<ListImportJobsResponse> observer) {
      complete(observer);
    }

    @Override
    /** 覆写 get_import_job，按当前脚本返回。 */
    public void getImportJob(JobKey request, StreamObserver<ImportJobView> observer) {
      complete(observer);
    }

    @SuppressWarnings("unchecked")
    /** 按当前脚本把响应或错误交给观察者。 */
    private static <T extends Message> void complete(StreamObserver<T> observer) {
      Script current = script;
      if (current.error != null) {
        observer.onError(current.error);
        return;
      }
      observer.onNext((T) current.response);
      observer.onCompleted();
    }
  }

  /** 设置下一条响应的返回脚本。 */
  private static void respond(Message response) {
    Script next = new Script();
    next.response = response;
    script = next;
  }

  /** 设置下一条响应的失败脚本（指定 transport code 与 trailer）。 */
  private static void failWith(Status.Code code, byte[] trailer) {
    Script next = new Script();
    Metadata trailers = new Metadata();
    if (trailer != null) {
      trailers.put(
          Metadata.Key.of(RpcErrorMapper.TRAILER, Metadata.BINARY_BYTE_MARSHALLER), trailer);
    }
    next.error = Status.fromCode(code).asRuntimeException(trailers);
    script = next;
  }

  private static byte[] detail(String code, String message) {
    return BusinessErrorDetail.newBuilder()
        .setVersion(1)
        .setCode(code)
        .setMessage(message)
        .setRequestId(NullableString.newBuilder().setNullValue(NullValue.NULL_VALUE))
        .build()
        .toByteArray();
  }

  private static JsonNode body(RpcFailure failure) throws Exception {
    return JSON.readTree(JSON.writeValueAsBytes(failure.body()));
  }

  private static RpcFailure get() {
    return assertThrows(
        RpcFailure.class,
        () -> client.getImportJob(CONTEXT, JobKey.newBuilder().setJobId("x").build()));
  }

  private static RpcFailure list() {
    return assertThrows(
        RpcFailure.class,
        () -> client.listImportJobs(CONTEXT, ListImportJobsRequest.getDefaultInstance()));
  }

  // ---- 错误端口 ----

  @Test
  void businessDetailRestoresOriginalHttpStatusAndIngressRequestId() throws Exception {
    failWith(Status.Code.NOT_FOUND, detail("RESOURCE_NOT_FOUND", "Import job not found"));
    RpcFailure failure = get();
    assertEquals(404, failure.httpStatus());
    JsonNode body = body(failure);
    assertEquals("RESOURCE_NOT_FOUND", body.at("/error/code").asText());
    assertEquals("Import job not found", body.at("/error/message").asText());
    assertEquals(REQUEST_ID, body.at("/error/request_id").asText());
    assertFalse(body.at("/error").has("details"));
  }

  @Test
  void versionConflictIntegersSurviveExactRoundTrip() throws Exception {
    JsonValue details =
        JsonValue.newBuilder()
            .setCanonicalJson(
                ByteString.copyFrom(
                    "{\"expected_revision\":9007199254740993,\"revision\":0}",
                    StandardCharsets.UTF_8))
            .build();
    BusinessErrorDetail detail =
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("VERSION_CONFLICT")
            .setMessage("Request could not be completed")
            .setDetails(details)
            .setRequestId(NullableString.newBuilder().setNullValue(NullValue.NULL_VALUE))
            .build();
    failWith(Status.Code.ABORTED, detail.toByteArray());
    RpcFailure failure = get();
    assertEquals(409, failure.httpStatus());
    JsonNode body = body(failure);
    assertEquals(9007199254740993L, body.at("/error/details/expected_revision").asLong());
    assertEquals(0, body.at("/error/details/revision").asInt());
  }

  @Test
  void missingDetailTransportCodesMapToFourRpcCodes() throws Exception {
    failWith(Status.Code.UNAVAILABLE, null);
    assertEquals(503, get().httpStatus());
    failWith(Status.Code.DEADLINE_EXCEEDED, null);
    assertEquals(504, get().httpStatus());
    failWith(Status.Code.CANCELLED, null);
    assertEquals(503, get().httpStatus());
    for (Status.Code code :
        List.of(Status.Code.INTERNAL, Status.Code.UNKNOWN, Status.Code.RESOURCE_EXHAUSTED)) {
      failWith(code, null);
      assertEquals(502, get().httpStatus());
    }
  }

  @Test
  void gatewayEnvelopesCarryFixedChineseMessagesAndNoDetails() throws Exception {
    for (Map.Entry<Status.Code, String> expected :
        Map.of(
                Status.Code.UNAVAILABLE, "RPC_UNAVAILABLE",
                Status.Code.DEADLINE_EXCEEDED, "RPC_TIMEOUT",
                Status.Code.CANCELLED, "RPC_CANCELLED",
                Status.Code.INTERNAL, "RPC_PROTOCOL_ERROR")
            .entrySet()) {
      failWith(expected.getKey(), null);
      JsonNode body = body(get());
      assertEquals(expected.getValue(), body.at("/error/code").asText());
      assertEquals(
          RpcErrorMapper.RPC_MESSAGES.get(expected.getValue()), body.at("/error/message").asText());
      assertEquals(REQUEST_ID, body.at("/error/request_id").asText());
      assertFalse(body.at("/error").has("details"));
      assertFalse(body.toString().contains("操作失败，请稍后重试"));
    }
  }

  @Test
  void corruptedOversizedUnknownAndMismatchedDetailsFailClosedTo502() throws Exception {
    failWith(Status.Code.NOT_FOUND, new byte[] {(byte) 0xff, (byte) 0xff, (byte) 0xff});
    assertEquals(502, get().httpStatus());

    JsonValue padding =
        JsonValue.newBuilder()
            .setCanonicalJson(
                ByteString.copyFrom(
                    "{\"padding\":\"" + "x".repeat(9000) + "\"}", StandardCharsets.UTF_8))
            .build();
    failWith(
        Status.Code.NOT_FOUND,
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("RESOURCE_NOT_FOUND")
            .setMessage("Import job not found")
            .setDetails(padding)
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());

    failWith(Status.Code.NOT_FOUND, detail("NO_SUCH_BUSINESS_CODE", "Import job not found"));
    assertEquals(502, get().httpStatus());

    failWith(Status.Code.INVALID_ARGUMENT, detail("RESOURCE_NOT_FOUND", "Import job not found"));
    assertEquals(502, get().httpStatus());
  }

  @Test
  void versionUnknownFieldsUnsafeMessageAndBadRequestIdFailClosedTo502() throws Exception {
    failWith(
        Status.Code.NOT_FOUND,
        BusinessErrorDetail.newBuilder()
            .setVersion(2)
            .setCode("RESOURCE_NOT_FOUND")
            .setMessage("Import job not found")
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());

    byte[] valid = detail("RESOURCE_NOT_FOUND", "Import job not found");
    byte[] withUnknown = new byte[valid.length + 3];
    System.arraycopy(valid, 0, withUnknown, 0, valid.length);
    withUnknown[valid.length] = 0x78; // field 15, varint
    withUnknown[valid.length + 1] = 0x01;
    withUnknown[valid.length + 2] = 0x00;
    failWith(Status.Code.NOT_FOUND, withUnknown);
    assertEquals(502, get().httpStatus());

    failWith(Status.Code.NOT_FOUND, detail("RESOURCE_NOT_FOUND", "sql failed at postgres://pg"));
    assertEquals(502, get().httpStatus());

    failWith(
        Status.Code.NOT_FOUND,
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("RESOURCE_NOT_FOUND")
            .setMessage("Import job not found")
            .setRequestId(NullableString.newBuilder().setValue("bad request id!"))
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());

    failWith(
        Status.Code.NOT_FOUND,
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("RESOURCE_NOT_FOUND")
            .setMessage("Import job not found")
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());

    failWith(
        Status.Code.NOT_FOUND,
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("RESOURCE_NOT_FOUND")
            .setMessage("Import job not found")
            .setRequestId(NullableString.newBuilder().setNullValueValue(7))
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());
  }

  @Test
  void detailsOutsideConflictIntegerSchemaFailClosedTo502() throws Exception {
    failWith(
        Status.Code.NOT_FOUND,
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("RESOURCE_NOT_FOUND")
            .setMessage("Import job not found")
            .setDetails(
                JsonValue.newBuilder()
                    .setCanonicalJson(
                        ByteString.copyFrom("{\"revision\":1}", StandardCharsets.UTF_8)))
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());

    failWith(
        Status.Code.ABORTED,
        BusinessErrorDetail.newBuilder()
            .setVersion(1)
            .setCode("VERSION_CONFLICT")
            .setMessage("Request could not be completed")
            .setDetails(
                JsonValue.newBuilder()
                    .setCanonicalJson(
                        ByteString.copyFrom("{\"reason\":\"nope\"}", StandardCharsets.UTF_8)))
            .build()
            .toByteArray());
    assertEquals(502, get().httpStatus());
  }

  // ---- codec / 投影 ----

  private static NullableString text(String value) {
    return NullableString.newBuilder().setValue(value).build();
  }

  private static NullableString nullString() {
    return NullableString.newBuilder().setNullValue(NullValue.NULL_VALUE).build();
  }

  private static NullableTimestamp time(String iso, long nanos) {
    return NullableTimestamp.newBuilder()
        .setValue(
            Timestamp.newBuilder()
                .setSeconds(Instant.parse(iso).getEpochSecond())
                .setNanos((int) nanos)
                .build())
        .build();
  }

  private static ImportJobView fullJob() {
    return ImportJobView.newBuilder()
        .setId("50000000-0000-0000-0000-000000000002")
        .setBatchId(text("60000000-0000-0000-0000-000000000001"))
        .setPaperId("70000000-0000-0000-0000-000000000002")
        .setPaperTitle("S1-05 RPC 只读乙")
        .setSource(text("local_upload"))
        .setStatus("failed")
        .setStage(nullString())
        .setProgress(0.5d)
        .setErrorCode(text("ZJW_PARSE_FAILED"))
        .setCreatedAt(time("2026-02-01T00:00:00Z", 0))
        .setStartedAt(time("2026-02-01T00:00:30Z", 123456000))
        .setFinishedAt(NullableTimestamp.newBuilder().setNullValue(NullValue.NULL_VALUE).build())
        .setRetryCount(0)
        .setCancelRequested(false)
        .setStageStates(
            JsonValue.newBuilder()
                .setValue(
                    Value.newBuilder()
                        .setStructValue(
                            Struct.newBuilder()
                                .putFields(
                                    "ocr",
                                    Value.newBuilder()
                                        .setStructValue(
                                            Struct.newBuilder()
                                                .putFields(
                                                    "status",
                                                    Value.newBuilder()
                                                        .setStringValue("failed")
                                                        .build())
                                                .build())
                                        .build())
                                .build())
                        .build())
                .build())
        .setRecognitionMode(text("mineru_ocr"))
        .setPipelineVersion("legacy_markdown")
        .setReviewMode("manual")
        .setSourceEdition(nullString())
        .setRecognitionEvaluation(false)
        .build();
  }

  @Test
  void jobProjectionKeepsPresenceNullsAndUtcMicroseconds() throws Exception {
    respond(fullJob());
    JsonNode json =
        JSON.readTree(
            JSON.writeValueAsBytes(
                RpcProjection.job(
                    client.getImportJob(CONTEXT, JobKey.newBuilder().setJobId("x").build()))));
    assertEquals(20, json.size());
    assertEquals("50000000-0000-0000-0000-000000000002", json.at("/id").asText());
    assertEquals("60000000-0000-0000-0000-000000000001", json.at("/batch_id").asText());
    assertTrue(json.at("/stage").isNull());
    assertTrue(json.at("/finished_at").isNull());
    assertTrue(json.at("/source_edition").isNull());
    assertFalse(json.at("/recognition_evaluation").asBoolean());
    assertEquals("2026-02-01T00:00:00+00:00", json.at("/created_at").asText());
    assertEquals("2026-02-01T00:00:30.123456+00:00", json.at("/started_at").asText());
    assertEquals(0, json.at("/retry_count").asInt());
    assertFalse(json.at("/cancel_requested").asBoolean());
    assertEquals(0.5d, json.at("/progress").asDouble());
    assertEquals("failed", json.at("/stage_states/ocr/status").asText());
    assertEquals("mineru_ocr", json.at("/recognition_mode").asText());
    assertEquals("legacy_markdown", json.at("/pipeline_version").asText());
    assertEquals("manual", json.at("/review_mode").asText());
  }

  @Test
  void canonicalJsonKeepsLargeIntegerExactAndValueNumberProjectsAsDouble() throws Exception {
    JsonValue canonical =
        JsonValue.newBuilder()
            .setCanonicalJson(
                ByteString.copyFrom("{\"big\":9007199254740993}", StandardCharsets.UTF_8))
            .build();
    assertEquals(
        "9007199254740993",
        JSON.readTree(JSON.writeValueAsBytes(RpcProjection.json(canonical))).at("/big").asText());

    JsonValue number =
        JsonValue.newBuilder()
            .setValue(
                Value.newBuilder()
                    .setStructValue(
                        Struct.newBuilder()
                            .putFields("count", Value.newBuilder().setNumberValue(1d).build())
                            .build())
                    .build())
            .build();
    assertEquals(
        "1.0",
        JSON.readTree(JSON.writeValueAsBytes(RpcProjection.json(number))).at("/count").asText());
  }

  @Test
  void invalidJsonAndWrapperStatesFailClosed() {
    JsonValue duplicate =
        JsonValue.newBuilder()
            .setCanonicalJson(ByteString.copyFrom("{\"a\":1,\"a\":2}", StandardCharsets.UTF_8))
            .build();
    assertThrows(IllegalArgumentException.class, () -> RpcProjection.json(duplicate));
    assertThrows(
        IllegalArgumentException.class, () -> RpcProjection.json(JsonValue.getDefaultInstance()));

    ImportJobView missingWrapper =
        ImportJobView.newBuilder().setId("50000000-0000-0000-0000-000000000002").build();
    // 缺失字段不补默认值，也不视为错误。
    assertFalse(RpcProjection.job(missingWrapper).containsKey("batch_id"));
    ImportJobView emptyWrapper =
        ImportJobView.newBuilder()
            .setId("50000000-0000-0000-0000-000000000002")
            .setBatchId(NullableString.getDefaultInstance())
            .build();
    assertThrows(IllegalArgumentException.class, () -> RpcProjection.job(emptyWrapper));
    ImportJobView badBatch =
        ImportJobView.newBuilder()
            .setId("50000000-0000-0000-0000-000000000002")
            .setBatchId(NullableString.newBuilder().setNullValueValue(7).build())
            .build();
    assertThrows(IllegalArgumentException.class, () -> RpcProjection.job(badBatch));

    ImportJobView coarse =
        ImportJobView.newBuilder()
            .setId("50000000-0000-0000-0000-000000000002")
            .setCreatedAt(time("2026-02-01T00:00:00Z", 1))
            .build();
    assertThrows(IllegalArgumentException.class, () -> RpcProjection.job(coarse));
  }

  @Test
  void listProjectionEchoesPageAndRejectsMissingCounters() throws Exception {
    respond(
        ListImportJobsResponse.newBuilder()
            .setItems(ImportJobs.newBuilder().addValues(fullJob()))
            .setTotal(2)
            .setPage(2)
            .setPageSize(1)
            .build());
    JsonNode json =
        JSON.readTree(
            JSON.writeValueAsBytes(
                RpcProjection.list(
                    client.listImportJobs(CONTEXT, ListImportJobsRequest.getDefaultInstance()),
                    2,
                    1)));
    assertEquals(2, json.at("/total").asInt());
    assertEquals(2, json.at("/page").asInt());
    assertEquals(1, json.at("/page_size").asInt());
    assertEquals(1, json.at("/items").size());

    respond(ListImportJobsResponse.newBuilder().setItems(ImportJobs.getDefaultInstance()).build());
    // 缺 total/page/page_size 属协议错误：投影拒绝，入口层再映射为 502。
    assertThrows(
        IllegalArgumentException.class,
        () ->
            RpcProjection.list(
                client.listImportJobs(CONTEXT, ListImportJobsRequest.getDefaultInstance()), 1, 20));
    assertEquals(502, RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", REQUEST_ID).httpStatus());
  }

  @Test
  void oversizedResponseFailsClosedTo502() {
    respond(
        ListImportJobsResponse.newBuilder()
            .setItems(
                ImportJobs.newBuilder()
                    .addValues(
                        ImportJobView.newBuilder()
                            .setId("50000000-0000-0000-0000-000000000002")
                            .setPaperTitle("x".repeat(2 * 1024 * 1024 + 16))
                            .build()))
            .setTotal(1)
            .setPage(1)
            .setPageSize(20)
            .build());
    assertEquals(502, list().httpStatus());
  }
}
