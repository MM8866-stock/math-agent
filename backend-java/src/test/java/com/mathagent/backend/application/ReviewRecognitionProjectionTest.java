package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.persistence.QuestionCandidateEntity;
import com.mathagent.backend.persistence.QuestionQueries;
import com.mathagent.backend.persistence.ReviewQueries;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.security.core.context.SecurityContextHolder;

class ReviewRecognitionProjectionTest {
  private final ObjectMapper mapper = new ObjectMapper();
  private final UUID id = UUID.fromString("4c000000-0000-0000-0000-000000000101");

  @Test
  void absentRecognitionReviewIsAnExplicitNullInBothProjections() throws Exception {
    assertProjection(mapper.readTree("{\"rule\":\"numbered_heading\"}"), null);
  }

  @Test
  void recognitionReviewIsCopiedWithoutDroppingItsFields() throws Exception {
    JsonNode evidence =
        mapper.readTree(
            "{\"recognition_review\":{\"schema\":\"recognition-review-v1\",\"result_version\":2}}");
    assertProjection(evidence, evidence.get("recognition_review"));
  }

  private void assertProjection(JsonNode evidence, JsonNode expected) {
    SecurityContextHolder.clearContext();
    var reviews = mock(ReviewQueries.class);
    var row = mock(QuestionCandidateEntity.class);
    when(row.getId()).thenReturn(id);
    when(row.getSplitEvidence()).thenReturn(evidence);
    when(reviews.freshCandidate(id)).thenReturn(row);
    when(reviews.candidate(id)).thenReturn(row);
    when(reviews.listParams("required", null, null, null, false))
        .thenReturn(Map.of("where", "", "params", Map.of()));
    when(reviews.count("", Map.of())).thenReturn(1L);
    when(reviews.candidateIds("", Map.of(), 0, 20)).thenReturn(List.of(id));
    var service = new ReviewQueryService(reviews, mock(QuestionQueries.class));
    for (Object projection :
        List.of(
            service.candidateDetail(id),
            service.list("required", null, null, 1, 20).items().get(0))) {
      JsonNode body = mapper.valueToTree(projection);
      assertTrue(body.has("recognition_review"), body.toString());
      if (expected == null) assertTrue(body.get("recognition_review").isNull());
      else assertEquals(expected, body.get("recognition_review"));
    }
  }
}
