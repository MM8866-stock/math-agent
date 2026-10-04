/** 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/PaperDtoTest.java）。 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.*;

import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.databind.json.JsonMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import com.mathagent.backend.persistence.PaperEntity;
import java.time.OffsetDateTime;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

/** 校验试卷 DTO 的 Python 兼容序列化：列表省略 source_info、详情保留显式 null、时间戳精确到微秒。 */
class PaperDtoTest {
  @Test
  void listOmitsSourceInfoWhileDetailRetainsNullsAndCitation() throws Exception {
    PaperEntity paper = new PaperEntity();
    ReflectionTestUtils.setField(paper, "id", UUID.randomUUID());
    ReflectionTestUtils.setField(paper, "paperTitle", "试卷");
    ReflectionTestUtils.setField(paper, "originalFilename", "高二数学期末卷.pdf");
    ReflectionTestUtils.setField(paper, "sourceUrl", "https://example.invalid/paper");
    ReflectionTestUtils.setField(paper, "examYear", (short) 2026);
    ReflectionTestUtils.setField(paper, "region", "徐汇");
    ReflectionTestUtils.setField(paper, "examType", "期末");
    ReflectionTestUtils.setField(paper, "createdAt", OffsetDateTime.parse("2026-01-02T03:04:05Z"));
    var mapper =
        JsonMapper.builder()
            .addModule(new JavaTimeModule())
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
            .build();
    var list = mapper.readTree(mapper.writeValueAsString(PaperDto.from(paper, 3, false)));
    assertFalse(list.has("source_info"));
    assertTrue(list.has("stage"));
    assertTrue(list.get("stage").isNull());
    assertEquals(3, list.get("question_count").asInt());
    assertEquals("2026年徐汇期末", list.get("source_citation").asText());
    assertEquals("2026-01-02T03:04:05+00:00", list.get("created_at").asText());
    var detail = mapper.readTree(mapper.writeValueAsString(PaperDto.from(paper, 0, true)));
    assertTrue(detail.get("source_info").has("standard_file_id"));
    assertTrue(detail.get("source_info").get("standard_file_id").isNull());
    assertEquals("高二数学期末卷.pdf", detail.get("source_info").get("original_filename").asText());
    assertEquals(
        "https://example.invalid/paper", detail.get("source_info").get("source_url").asText());
    ReflectionTestUtils.setField(paper, "examYear", null);
    ReflectionTestUtils.setField(paper, "region", "");
    ReflectionTestUtils.setField(paper, "examType", null);
    assertTrue(
        mapper
            .readTree(mapper.writeValueAsString(PaperDto.from(paper, 0, true)))
            .get("source_citation")
            .isNull());
  }

  @Test
  void timestampMatchesPythonMicrosecondPrecision() throws Exception {
    var paper = new PaperEntity();
    var mapper = JsonMapper.builder().addModule(new JavaTimeModule()).build();
    for (String expected :
        new String[] {
          "2026-01-02T03:04:05+00:00",
          "2026-01-02T03:04:05.100000+00:00",
          "2026-01-02T03:04:05.123456+00:00"
        }) {
      ReflectionTestUtils.setField(paper, "createdAt", OffsetDateTime.parse(expected));
      assertEquals(
          expected,
          mapper
              .readTree(mapper.writeValueAsString(PaperDto.from(paper, 0, false)))
              .path("created_at")
              .asText());
    }
  }
}
