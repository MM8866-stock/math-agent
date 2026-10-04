package com.mathagent.backend.integration.python;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.google.protobuf.Message;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobView;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobs;
import com.mathagent.contracts.pythoncapabilities.v1.JsonValue;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsResponse;
import com.mathagent.contracts.pythoncapabilities.v1.NullableString;
import com.mathagent.contracts.pythoncapabilities.v1.NullableTimestamp;
import java.nio.file.Path;
import java.time.Instant;
import java.util.HexFormat;
import java.util.stream.Stream;
import java.util.stream.StreamSupport;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.MethodSource;

/** proto3 presence 语义校验：显式零/假值不算缺失，并与 Python 侧 golden 字节逐字节一致。 */
class RpcPresenceTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  @ParameterizedTest
  @CsvSource({
    "progress,410000000000000000",
    "retry_count,6800",
    "cancel_requested,7000",
    "recognition_evaluation,a00100"
  })
  void explicitZeroAndFalseRemainPresent(String name, String wire) throws Exception {
    var field = ImportJobView.getDescriptor().findFieldByName(name);
    var decoded = ImportJobView.parseFrom(HexFormat.of().parseHex(wire));
    assertThat(field.hasPresence()).as(name + " explicit default must not mean missing").isTrue();
    assertThat(decoded.hasField(field)).isTrue();
    assertThat(HexFormat.of().formatHex(decoded.toByteArray())).isEqualTo(wire);
    assertThat(ImportJobView.getDefaultInstance().hasField(field)).isFalse();
  }

  /** 读取 Python 侧 golden 用例文件，作为参数化数据源。 */
  static Stream<JsonNode> goldenCases() throws Exception {
    var file = Path.of("../backend/tests/rpc_fixtures/stage1_presence.json").toFile();
    return StreamSupport.stream(JSON.readTree(file).get("cases").spliterator(), false);
  }

  @ParameterizedTest(name = "golden {index}")
  @MethodSource("goldenCases")
  void pythonGoldenBytesAndProjection(JsonNode fixture) throws Exception {
    var raw = HexFormat.of().parseHex(fixture.get("wire_hex").asText());
    var decoded = ImportJobView.parseFrom(raw);
    assertThat(decoded.toByteArray()).isEqualTo(raw);
    var expected = fixture.get("projection");
    assertThat(decoded.getAllFields()).hasSize(expected.size());
    for (var entry : decoded.getAllFields().entrySet()) {
      var value = entry.getValue();
      var json = expected.get(entry.getKey().getName());
      assertThat(json).isNotNull();
      if (value instanceof NullableString nullable) {
        if (json.isNull()) {
          assertThat(nullable.getStateCase()).isEqualTo(NullableString.StateCase.NULL_VALUE);
        } else {
          assertThat(nullable.getStateCase()).isEqualTo(NullableString.StateCase.VALUE);
          assertThat(nullable.getValue()).isEqualTo(json.asText());
        }
      } else if (value instanceof NullableTimestamp nullable) {
        if (json.isNull()) {
          assertThat(nullable.getStateCase()).isEqualTo(NullableTimestamp.StateCase.NULL_VALUE);
        } else {
          assertThat(nullable.getStateCase()).isEqualTo(NullableTimestamp.StateCase.VALUE);
          var time = nullable.getValue();
          assertThat(Instant.ofEpochSecond(time.getSeconds(), time.getNanos()))
              .isEqualTo(Instant.parse(json.asText()));
        }
      } else if (value instanceof JsonValue nested) {
        if (nested.hasCanonicalJson()) {
          var exact = JSON.readTree(nested.getCanonicalJson().toByteArray());
          assertThat(exact).isEqualTo(json);
          assertThat(exact.get("large").longValue()).isEqualTo(9007199254740993L);
        } else {
          assertThat(nested.getValue().hasListValue()).isTrue();
          assertThat(nested.getValue().getListValue().getValuesCount()).isZero();
          assertThat(json.isArray() && json.isEmpty()).isTrue();
        }
      } else if (value instanceof Long number) {
        assertThat(number.longValue()).isEqualTo(json.longValue());
      } else if (value instanceof Double number) {
        assertThat(number.doubleValue()).isEqualTo(json.doubleValue());
      } else if (value instanceof Boolean bool) {
        assertThat(bool.booleanValue()).isEqualTo(json.booleanValue());
      } else {
        assertThat(value).isNotInstanceOf(Message.class).isEqualTo(json.asText());
      }
    }
  }

  @Test
  void listDefaultsAndEmptyCollectionsHavePresence() {
    var missing = ListImportJobsRequest.getDefaultInstance();
    assertThat(missing.hasPage()).isFalse();
    assertThat(missing.hasPageSize()).isFalse();
    var explicit = ListImportJobsRequest.newBuilder().setPage(0).setTitle("").build();
    assertThat(explicit.hasPage()).isTrue();
    assertThat(explicit.hasTitle()).isTrue();
    var empty =
        ListImportJobsResponse.newBuilder()
            .setItems(ImportJobs.getDefaultInstance())
            .setTotal(0)
            .setPage(1)
            .setPageSize(20)
            .build();
    assertThat(empty.hasItems()).isTrue();
    assertThat(empty.getItems().getValuesList()).isEmpty();
    assertThat(empty.hasTotal()).isTrue();
    assertThat(ListImportJobsResponse.getDefaultInstance().hasItems()).isFalse();
  }
}
