/** 模块职责：不连接数据库的模型草稿解耦回归测试。 */
package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.persistence.ModelBindingWriteQueries;
import com.mathagent.backend.persistence.ModelProviderModelEntity;
import com.mathagent.backend.persistence.ModelProviderWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

class ModelBindingDraftTest {
  final ModelBindingWriteQueries writes = mock(ModelBindingWriteQueries.class);
  final ModelBindingService bindings = mock(ModelBindingService.class);
  final ModelProviderWriteQueries providers = mock(ModelProviderWriteQueries.class);
  final ModelBindingWriteService service =
      new ModelBindingWriteService(writes, bindings, providers);
  final UUID providerId = UUID.randomUUID();
  final UUID actorId = UUID.randomUUID();
  final UUID revisionId = UUID.randomUUID();

  @BeforeEach
  void login() {
    SecurityContextHolder.getContext()
        .setAuthentication(
            new UsernamePasswordAuthenticationToken(
                new JwtIdentity.Identity(actorId, "admin"), null, List.of()));
  }

  @AfterEach
  void logout() {
    SecurityContextHolder.clearContext();
  }

  void configuredModel() {
    when(providers.lockProvider(providerId))
        .thenReturn(
            new ModelProviderWriteQueries.ProviderRow(
                providerId,
                3,
                true,
                "test",
                "openai_compatible",
                "https://example.invalid",
                "chat_completions",
                "connected",
                "***",
                null,
                null));
    var model = mock(ModelProviderModelEntity.class);
    when(model.isSupportsChat()).thenReturn(true);
    when(model.getMaxOutputTokens()).thenReturn(32768);
    when(writes.configuredModel(providerId, "test-model")).thenReturn(model);
    when(writes.currentRevisionId(providerId, 3)).thenReturn(revisionId);
  }

  @Test
  void identityOnlyDraftDoesNotPersistWorkflowDefaultsOrModelCapabilityBudget() throws Exception {
    configuredModel();
    service.createChatDraft(
        "question_layout", Map.of("provider_id", providerId, "model_name", "test-model"));
    var json = ArgumentCaptor.forClass(String.class);
    verify(writes)
        .insertDraft(
            any(),
            eq("question_layout"),
            eq(providerId),
            eq(revisionId),
            eq("test-model"),
            json.capture(),
            eq(1),
            eq(actorId));
    assertEquals(
        new ObjectMapper().readTree("{\"api_path\":\"/chat/completions\"}"),
        new ObjectMapper().readTree(json.getValue()));
  }

  @Test
  void explicitWorkflowParameterIsRejectedBeforeAnyPersistence() {
    for (String field :
        List.of(
            "max_input_chars",
            "timeout_seconds",
            "max_output_tokens",
            "temperature",
            "top_p",
            "max_attempts",
            "response_format",
            "prompt_version")) {
      var error =
          assertThrows(
              ModelBindingWriteService.DraftValidation.class,
              () ->
                  service.createChatDraft(
                      "question_layout",
                      Map.of(
                          "provider_id",
                          providerId,
                          "model_name",
                          "test-model",
                          "parameters",
                          Map.of(field, 4096))));
      assertTrue(error.detail().toString().contains("/settings/process-policies"));
    }
    verifyNoInteractions(writes, providers, bindings);
  }

  @Test
  void connectionOnlyOverrideIsPreserved() throws Exception {
    configuredModel();
    service.createChatDraft(
        "question_split",
        Map.of(
            "provider_id",
            providerId,
            "model_name",
            "test-model",
            "parameters",
            Map.of("api_path", "/v2/chat/")));
    var json = ArgumentCaptor.forClass(String.class);
    verify(writes)
        .insertDraft(
            any(),
            eq("question_split"),
            eq(providerId),
            eq(revisionId),
            eq("test-model"),
            json.capture(),
            eq(1),
            eq(actorId));
    assertEquals(
        new ObjectMapper().readTree("{\"api_path\":\"/v2/chat\"}"),
        new ObjectMapper().readTree(json.getValue()));
  }

  @Test
  void invalidConnectionPathIsRejectedWithoutWriting() {
    for (Object path :
        List.of("https://example.invalid", "//example.invalid", "/chat?key=1", "/chat#hash", 23)) {
      assertThrows(
          ModelBindingWriteService.DraftValidation.class,
          () ->
              service.createChatDraft(
                  "question_split",
                  Map.of(
                      "provider_id",
                      providerId,
                      "model_name",
                      "test-model",
                      "parameters",
                      Map.of("api_path", path))));
    }
    verifyNoInteractions(writes, providers, bindings);
  }
}
