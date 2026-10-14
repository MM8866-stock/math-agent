package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

import com.google.protobuf.NullValue;
import com.mathagent.backend.integration.python.PythonCapabilitiesClient;
import com.mathagent.backend.integration.python.RpcProjection;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobView;
import com.mathagent.contracts.pythoncapabilities.v1.MineruRegionOption;
import com.mathagent.contracts.pythoncapabilities.v1.NullableString;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionBinding;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionEvaluationOption;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionOptions;
import com.mathagent.contracts.pythoncapabilities.v1.ReprocessImportJobRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwQuestionOption;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.mock.web.MockHttpServletRequest;

/** 新审核策略的 Java 边界合同：仅校验 presence 与只读投影，不连接数据库。 */
class ImportAiReviewContractTest {
  private static final String STRATEGY = "primary-with-ai-review-v1";
  private static final String POLICY = "ai-exception-review-v1";
  private static final String REVIEW_MODEL = "cline-pass/deepseek-v4.1-flash";
  private static final String JOB_ID = "50000000-0000-0000-0000-000000000002";

  @Test
  void missingOrNullReviewModeDoesNotOverridePythonPipelineDefault() {
    Map<String, Object> body = new HashMap<>(Map.of("urls", List.of("https://example.test/paper")));
    var missing = ImportZjwBatchRequest.parse(body);
    assertFalse(missing.hasReviewMode());
    assertEquals("math", missing.getSubject());
    assertTrue(missing.getAutoPaginate());
    assertEquals(10, missing.getRequestIntervalMinSeconds());
    assertEquals(20, missing.getRequestIntervalMaxSeconds());
    body.put("review_mode", null);
    assertFalse(ImportZjwBatchRequest.parse(body).hasReviewMode());
  }

  @Test
  void explicitReviewModesRetainPresenceAndInvalidValuesAreRejected() {
    for (String mode : List.of("manual", "automatic")) {
      var request =
          ImportZjwBatchRequest.parse(
              Map.of("urls", List.of("https://example.test/paper"), "review_mode", mode));
      assertTrue(request.hasReviewMode());
      assertEquals(mode, request.getReviewMode());
    }
    for (Object mode : List.of("", "unknown", true)) {
      var error =
          assertThrows(
              RequestValidation.class,
              () ->
                  ImportZjwBatchRequest.parse(
                      Map.of("urls", List.of("https://example.test/paper"), "review_mode", mode)));
      assertEquals(List.of("body", "review_mode"), error.detail().getFirst().get("loc"));
    }
  }

  @Test
  void reprocessPreservesMissingOrExplicitConfigurationMode() {
    for (String mode : List.of("", "inherit", "current")) {
      var client = mock(PythonCapabilitiesClient.class);
      when(client.reprocessImportJob(any(), any())).thenReturn(ImportJobView.getDefaultInstance());
      var controller = new ImportWriteController(client);
      Map<String, Object> body = new HashMap<>(Map.of("mode", "reparse"));
      if (!mode.isEmpty()) body.put("configuration_mode", mode);
      var response =
          controller.reprocessImportJob(
              JOB_ID, body, new MockHttpServletRequest(), "Bearer test.token");
      assertEquals(202, response.getStatusCode().value());
      var captured = ArgumentCaptor.forClass(ReprocessImportJobRequest.class);
      verify(client).reprocessImportJob(any(), captured.capture());
      assertEquals(JOB_ID, captured.getValue().getJobId());
      assertEquals("reparse", captured.getValue().getMode());
      assertEquals(!mode.isEmpty(), captured.getValue().hasConfigurationMode());
      assertEquals(mode, captured.getValue().getConfigurationMode());
    }
  }

  @Test
  void invalidConfigurationModeIsRejectedBeforeRpc() {
    for (Object mode : List.of("", "automatic", 1)) {
      var client = mock(PythonCapabilitiesClient.class);
      var controller = new ImportWriteController(client);
      var error =
          assertThrows(
              RequestValidation.class,
              () ->
                  controller.reprocessImportJob(
                      JOB_ID,
                      Map.of("mode", "reparse", "configuration_mode", mode),
                      new MockHttpServletRequest(),
                      null));
      assertEquals(List.of("body", "configuration_mode"), error.detail().getFirst().get("loc"));
      verifyNoInteractions(client);
    }
  }

  @Test
  void jobMarkersKeepAbsentNullAndValueDistinct() {
    var absent = RpcProjection.job(ImportJobView.getDefaultInstance());
    assertFalse(absent.containsKey("recognition_strategy"));
    assertFalse(absent.containsKey("review_policy"));
    var explicitNull =
        RpcProjection.job(
            ImportJobView.newBuilder()
                .setRecognitionStrategy(nullText())
                .setReviewPolicy(nullText())
                .build());
    assertTrue(explicitNull.containsKey("recognition_strategy"));
    assertNull(explicitNull.get("recognition_strategy"));
    assertTrue(explicitNull.containsKey("review_policy"));
    assertNull(explicitNull.get("review_policy"));
    var active =
        RpcProjection.job(
            ImportJobView.newBuilder()
                .setRecognitionStrategy(text(STRATEGY))
                .setReviewPolicy(text(POLICY))
                .build());
    assertEquals(STRATEGY, active.get("recognition_strategy"));
    assertEquals(POLICY, active.get("review_policy"));
    assertThrows(
        IllegalArgumentException.class,
        () ->
            RpcProjection.job(
                ImportJobView.newBuilder()
                    .setRecognitionStrategy(NullableString.getDefaultInstance())
                    .build()));
  }

  @Test
  void recognitionOptionsRetainBothModelsAndNewReviewContract() {
    var options =
        RecognitionOptions.newBuilder()
            .setLayout(
                RecognitionBinding.newBuilder().setReason(nullText()).setModelName(text("layout")))
            .setDefaultMode(text("vision_llm"))
            .setZjwQuestion(
                ZjwQuestionOption.newBuilder()
                    .setPipelineVersion("zjw-question-llm-v1")
                    .setRecognitionMode("vision_llm")
                    .setAvailable(true)
                    .setReason(nullText())
                    .setModelName(text("primary-vision"))
                    .setRecognitionStrategy(STRATEGY)
                    .setReviewPolicy(POLICY)
                    .setReviewMode("automatic")
                    .setReviewModelName(text(REVIEW_MODEL)))
            .setMineruRegion(
                MineruRegionOption.newBuilder()
                    .setPipelineVersion("mineru-region-v1")
                    .setRecognitionMode("vision_llm")
                    .setAvailable(true)
                    .setReason(nullText())
                    .setModelName(text("primary-vision"))
                    .setRecognitionStrategy(STRATEGY)
                    .setReviewPolicy(POLICY)
                    .setReviewMode("automatic")
                    .setReviewModelName(text(REVIEW_MODEL)))
            .setRecognitionEvaluation(
                RecognitionEvaluationOption.newBuilder()
                    .setReason(nullText())
                    .setAModelName(nullText())
                    .setBModelName(nullText()))
            .build();
    var projected = RpcProjection.recognitionOptions(options);
    for (String key : List.of("zjw_question", "mineru_region")) {
      assertTrue(projected.get(key) instanceof Map<?, ?>);
      Map<?, ?> entry = (Map<?, ?>) projected.get(key);
      assertEquals(STRATEGY, entry.get("recognition_strategy"));
      assertEquals(POLICY, entry.get("review_policy"));
      assertEquals("automatic", entry.get("review_mode"));
      assertEquals("primary-vision", entry.get("model_name"));
      assertEquals(REVIEW_MODEL, entry.get("review_model_name"));
      assertNull(entry.get("reason"));
    }
  }

  private static NullableString text(String value) {
    return NullableString.newBuilder().setValue(value).build();
  }

  private static NullableString nullText() {
    return NullableString.newBuilder().setNullValue(NullValue.NULL_VALUE).build();
  }
}
