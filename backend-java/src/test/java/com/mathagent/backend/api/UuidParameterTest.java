package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

/** UUID 路径参数语法与 422 诊断文本必须与 Pydantic 逐字一致。 */
class UuidParameterTest {
  @ParameterizedTest
  @ValueSource(
      strings = {
        "20000000-0000-0000-0000-000000000099",
        "20000000000000000000000000000099",
        "{20000000-0000-0000-0000-000000000099}",
        "urn:uuid:20000000-0000-0000-0000-000000000099"
      })
  void acceptedFormsHaveSameIdentity(String input) {
    assertEquals(
        UUID.fromString("20000000-0000-0000-0000-000000000099"), UuidParameter.parse(input));
  }

  @ParameterizedTest
  @CsvSource(
      delimiter = '|',
      value = {
        "not-a-uuid|invalid character: found `n` at 1",
        "{not-a-uuid}|invalid character: found `n` at 2",
        "abc|invalid length: expected length 32 for simple format, found 3",
        "0-0-0-0-0|invalid group length in group 0: expected 8, found 1",
        "aaaaaaaa-aaaa|invalid group count: expected 5, found 2"
      })
  void diagnosticsAreDerivedFromInput(String input, String reason) {
    var error = assertThrows(RequestValidation.class, () -> UuidParameter.parse(input));
    assertEquals(
        Map.of(
            "type",
            "uuid_parsing",
            "loc",
            java.util.List.of("path", "paper_id"),
            "msg",
            "Input should be a valid UUID, " + reason,
            "input",
            input,
            "ctx",
            Map.of("error", reason)),
        error.detail().getFirst());
  }
}
