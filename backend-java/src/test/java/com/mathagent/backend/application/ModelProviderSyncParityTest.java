/** 模块职责：无数据库同步契约单测，覆盖 provider_model_id、指定模型测试、多协议草稿探测与备用降级模型读写。 */
package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ModelBindingPurposeDto;
import com.mathagent.backend.api.ModelProviderDto;
import com.mathagent.backend.api.ModelProviderProbeDto;
import com.mathagent.backend.api.ModelProviderTestDto;
import com.mathagent.backend.domain.ProviderCreateInput;
import com.mathagent.backend.integration.outbound.HttpResponseReader;
import com.mathagent.backend.integration.outbound.PinnedHttpsClient;
import com.mathagent.backend.integration.outbound.ProviderTarget;
import com.mathagent.backend.integration.outbound.ProviderTargetResolver;
import com.mathagent.backend.persistence.ModelBindingEntity;
import com.mathagent.backend.persistence.ModelBindingQueries;
import com.mathagent.backend.persistence.ModelBindingWriteQueries;
import com.mathagent.backend.persistence.ModelProviderEntity;
import com.mathagent.backend.persistence.ModelProviderModelEntity;
import com.mathagent.backend.persistence.ModelProviderQueries;
import com.mathagent.backend.persistence.ModelProviderWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import com.mathagent.backend.security.ModelSecretCipher;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

class ModelProviderSyncParityTest {
  private static final ObjectMapper JSON = new ObjectMapper();
  private final UUID actorId = UUID.randomUUID();
  private final UUID providerId = UUID.randomUUID();

  @BeforeEach
  void loginAdmin() {
    SecurityContextHolder.getContext()
        .setAuthentication(
            new UsernamePasswordAuthenticationToken(
                new JwtIdentity.Identity(actorId, "admin"), null, List.of()));
  }

  @AfterEach
  void logout() {
    SecurityContextHolder.clearContext();
  }

  @Test
  void providerListExposesProviderModelId() throws Exception {
    ModelProviderQueries queries = mock(ModelProviderQueries.class);
    ModelSecretCipher cipher = mock(ModelSecretCipher.class);
    ModelProviderEntity provider = mock(ModelProviderEntity.class);
    when(provider.getId()).thenReturn(providerId);
    when(provider.getDisplayName()).thenReturn("OpenAI");
    when(provider.getProviderType()).thenReturn("openai_compatible");
    when(provider.getApiBaseUrl()).thenReturn("https://api.example.invalid/v1");
    when(provider.isEnabled()).thenReturn(true);
    when(provider.getApiKeyCiphertext()).thenReturn(new byte[] {1, 2, 3});
    when(provider.getApiKeyMask()).thenReturn("****1234");
    when(provider.getConnectionStatus()).thenReturn("success");
    when(provider.getVersion()).thenReturn(1);
    when(provider.getApiStyle()).thenReturn("chat_completions");

    UUID providerModelId = UUID.randomUUID();
    ModelProviderModelEntity model = mock(ModelProviderModelEntity.class);
    when(model.getId()).thenReturn(providerModelId);
    when(model.getProviderId()).thenReturn(providerId);
    when(model.getModelId()).thenReturn("gpt-4o");
    when(model.getDisplayName()).thenReturn("GPT-4o");
    when(model.getContextWindow()).thenReturn(128000);
    when(model.getMaxOutputTokens()).thenReturn(4096);
    when(model.isSupportsChat()).thenReturn(true);
    when(model.getSource()).thenReturn("custom");

    when(queries.providers()).thenReturn(List.of(provider));
    when(queries.modelsByProvider()).thenReturn(Map.of(providerId, List.of(model)));
    when(cipher.decryptProviderHeaders(any())).thenReturn(Map.of());

    ModelProviderService service = new ModelProviderService(queries, cipher);
    List<ModelProviderDto> list = service.list();
    assertEquals(1, list.size());
    assertEquals(providerModelId, list.get(0).models().get(0).providerModelId());

    JsonNode serialized = JSON.readTree(JSON.writeValueAsString(list.get(0).models().get(0)));
    assertEquals(providerModelId.toString(), serialized.path("provider_model_id").asText());
  }

  @Test
  void draftProbeSupportsMultiProtocolChatAndSavedCredentialReuse() throws Exception {
    ModelProviderQueries queries = mock(ModelProviderQueries.class);
    ModelSecretCipher cipher = mock(ModelSecretCipher.class);
    ProviderTargetResolver resolver = mock(ProviderTargetResolver.class);
    PinnedHttpsClient client = mock(PinnedHttpsClient.class);

    ProviderTarget target =
        new ProviderTarget(
            "https://api.anthropic.example/v1",
            "api.anthropic.example",
            443,
            List.of("93.184.216.34"));
    when(resolver.resolvePublic("https://api.anthropic.example/v1")).thenReturn(target);

    ModelProviderEntity saved = mock(ModelProviderEntity.class);
    when(saved.getApiBaseUrl()).thenReturn("https://api.anthropic.example/v1");
    when(saved.getApiKeyCiphertext()).thenReturn(new byte[] {9, 9});
    when(saved.getHeadersCiphertext()).thenReturn(new byte[] {8, 8});
    when(queries.provider(providerId)).thenReturn(saved);
    when(cipher.decryptToString(any())).thenReturn("sk-saved-key-9999");
    when(cipher.decryptProviderHeaders(any())).thenReturn(Map.of("X-Tenant", "math-team"));

    when(client.send(eq(target), any(), any()))
        .thenReturn(
            new HttpResponseReader.Response(
                200,
                Map.of(),
                "{\"model\":\"claude-3-7\",\"content\":[{\"type\":\"text\",\"text\":\"{\\\"ok\\\":true}\"}]}"
                    .getBytes(StandardCharsets.UTF_8)));

    ModelProviderProbeService service =
        new ModelProviderProbeService(queries, cipher, resolver, client, 25);
    ModelProviderProbeDto.Response response =
        service.probe(
            new ModelProviderProbeDto.Request(
                "https://api.anthropic.example/v1",
                null,
                "claude-3-7",
                "chat",
                "anthropic_messages",
                Map.of("X-Tenant", "****"),
                providerId));

    assertEquals("chat", response.probeKind());
    assertEquals("success", response.status());
    assertEquals("claude-3-7", response.responseModel());
    assertNull(response.failureReason());

    ArgumentCaptor<PinnedHttpsClient.Request> captor =
        ArgumentCaptor.forClass(PinnedHttpsClient.Request.class);
    verify(client).send(eq(target), captor.capture(), any());
    assertEquals("https://api.anthropic.example/v1/messages", captor.getValue().path());
    assertEquals("sk-saved-key-9999", captor.getValue().headers().get("x-api-key"));
    assertEquals("math-team", captor.getValue().headers().get("X-Tenant"));

    // 换地址且未提供新密钥时绝不把旧密钥发往新地址。
    ModelProviderProbeDto.Response changedEndpoint =
        service.probe(
            new ModelProviderProbeDto.Request(
                "https://other.example/v1",
                null,
                "claude-3-7",
                "chat",
                "anthropic_messages",
                null,
                providerId));
    assertEquals("failed", changedEndpoint.status());
    assertEquals("api_key_required_for_changed_endpoint", changedEndpoint.failureReason());

    // anthropic_messages 不支持 embedding，校验阶段直接拒绝。
    assertThrows(
        ProviderCreateInput.Invalid.class,
        () ->
            service.probe(
                new ModelProviderProbeDto.Request(
                    "https://api.anthropic.example/v1",
                    "sk-draft-00000001",
                    "embed-model",
                    "embedding",
                    "anthropic_messages",
                    null,
                    null)));
  }

  @Test
  void providerTestSupportsExplicitModelNameAndRejectsUnconfiguredModel() throws Exception {
    ModelProviderWriteQueries writes = mock(ModelProviderWriteQueries.class);
    ModelProviderQueries reads = mock(ModelProviderQueries.class);
    ModelProviderService providers = mock(ModelProviderService.class);
    ModelSecretCipher cipher = mock(ModelSecretCipher.class);
    ProviderTargetResolver resolver = mock(ProviderTargetResolver.class);
    PinnedHttpsClient client = mock(PinnedHttpsClient.class);

    ModelProviderEntity entity = mock(ModelProviderEntity.class);
    when(entity.getApiBaseUrl()).thenReturn("https://api.openai.example/v1");
    when(entity.getApiStyle()).thenReturn("responses");
    when(entity.getApiKeyCiphertext()).thenReturn(new byte[] {1});
    when(entity.getHeadersCiphertext()).thenReturn(new byte[] {});
    when(reads.provider(providerId)).thenReturn(entity);
    when(cipher.decryptProviderHeaders(any())).thenReturn(Map.of());
    when(cipher.decryptWithRotation(any()))
        .thenReturn(
            new ModelSecretCipher.DecryptedSecret(
                "sk-provider-123456".getBytes(StandardCharsets.UTF_8), false));

    ModelProviderModelEntity chatModel = mock(ModelProviderModelEntity.class);
    when(chatModel.getModelId()).thenReturn("gpt-5-mini");
    when(chatModel.isSupportsChat()).thenReturn(true);
    when(reads.modelsOfProvider(providerId)).thenReturn(List.of(chatModel));

    ProviderTarget target =
        new ProviderTarget(
            "https://api.openai.example/v1", "api.openai.example", 443, List.of("93.184.216.34"));
    when(resolver.resolvePublic("https://api.openai.example/v1")).thenReturn(target);
    when(client.send(eq(target), any(), any()))
        .thenReturn(
            new HttpResponseReader.Response(
                200,
                Map.of(),
                "{\"output_text\":\"{\\\"ok\\\":true}\"}".getBytes(StandardCharsets.UTF_8)));

    when(writes.lockProvider(providerId))
        .thenReturn(
            new ModelProviderWriteQueries.ProviderRow(
                providerId,
                2,
                true,
                "OpenAI",
                "openai_compatible",
                "https://api.openai.example/v1",
                "responses",
                "unknown",
                "****3456",
                new byte[] {},
                new byte[] {1}));
    when(providers.project(providerId))
        .thenReturn(
            new ModelProviderDto(
                providerId,
                "OpenAI",
                "openai_compatible",
                "https://api.openai.example/v1",
                true,
                true,
                "****3456",
                "success",
                OffsetDateTime.now(ZoneOffset.UTC),
                3,
                OffsetDateTime.now(ZoneOffset.UTC),
                OffsetDateTime.now(ZoneOffset.UTC),
                "responses",
                List.of(),
                List.of(),
                Map.of()));

    ModelProviderWriteService service =
        new ModelProviderWriteService(writes, reads, providers, cipher, resolver, client);

    ModelProviderTestDto result = service.testProvider(providerId, 2, "gpt-5-mini");
    assertEquals("success", result.status());
    assertEquals("chat", result.probeKind());
    assertEquals("gpt-5-mini", result.modelName());
    assertNull(result.purpose());

    ModelProviderWriteService.UpdateRejected err =
        assertThrows(
            ModelProviderWriteService.UpdateRejected.class,
            () -> service.testProvider(providerId, 2, "missing-model"));
    assertEquals("Selected model is not configured on this provider", err.getMessage());
  }

  @Test
  void modelBindingFallbackUpsertListAndDeleteEnforceValidationAndAttachSummaries() {
    ModelBindingWriteQueries writes = mock(ModelBindingWriteQueries.class);
    ModelBindingService bindingService = mock(ModelBindingService.class);
    ModelProviderWriteQueries providerWrites = mock(ModelProviderWriteQueries.class);
    ModelBindingWriteService writeService =
        new ModelBindingWriteService(writes, bindingService, providerWrites);

    UUID bindingId = UUID.randomUUID();
    UUID fallbackProviderId = UUID.randomUUID();
    UUID revisionId = UUID.randomUUID();

    // 视觉用途绑定，主模型在 providerId。
    when(writes.lockBinding(bindingId))
        .thenReturn(
            new ModelBindingWriteQueries.BindingRow(
                bindingId,
                "question_layout",
                providerId,
                "vl-primary",
                1,
                "active",
                true,
                "v1",
                "{}"));
    when(providerWrites.lockProvider(fallbackProviderId))
        .thenReturn(
            new ModelProviderWriteQueries.ProviderRow(
                fallbackProviderId,
                4,
                true,
                "备用服务商",
                "openai_compatible",
                "https://backup.invalid/v1",
                "chat_completions",
                "success",
                "****9999",
                null,
                null));
    when(writes.currentRevisionId(fallbackProviderId, 4)).thenReturn(revisionId);

    // 1. 不能与主模型相同。
    assertThrows(
        ModelBindingWriteService.FallbackValidationError.class,
        () ->
            writeService.upsertFallback(
                bindingId,
                Map.of("provider_id", providerId.toString(), "model_name", "vl-primary")));

    // 2. 视觉用途备用模型必须声明图片能力。
    ModelProviderModelEntity textOnly = mock(ModelProviderModelEntity.class);
    when(textOnly.isSupportsChat()).thenReturn(true);
    when(textOnly.getSupportsImages()).thenReturn(false);
    when(writes.configuredModel(fallbackProviderId, "text-backup")).thenReturn(textOnly);
    assertThrows(
        ModelBindingWriteService.FallbackValidationError.class,
        () ->
            writeService.upsertFallback(
                bindingId,
                Map.of("provider_id", fallbackProviderId.toString(), "model_name", "text-backup")));

    // 3. 具备图片能力的备用模型可成功审批保存。
    ModelProviderModelEntity visionBackup = mock(ModelProviderModelEntity.class);
    when(visionBackup.isSupportsChat()).thenReturn(true);
    when(visionBackup.getSupportsImages()).thenReturn(true);
    when(writes.configuredModel(fallbackProviderId, "vl-backup")).thenReturn(visionBackup);
    when(writes.lockFallback(bindingId)).thenReturn(null);

    ModelBindingPurposeDto.ModelBindingFallbackDto saved =
        writeService.upsertFallback(
            bindingId,
            Map.of("provider_id", fallbackProviderId.toString(), "model_name", "vl-backup"));
    assertEquals(bindingId, saved.bindingId());
    assertEquals(fallbackProviderId, saved.providerId());
    assertEquals("备用服务商", saved.providerName());
    assertEquals("vl-backup", saved.modelName());
    assertNotNull(saved.approvedAt());
    verify(writes)
        .insertFallback(any(), eq(bindingId), eq(revisionId), eq("vl-backup"), eq(actorId), any());

    // 4. 删除已配置的备用模型。
    UUID fallbackRowId = UUID.randomUUID();
    when(writes.lockFallback(bindingId))
        .thenReturn(new ModelBindingWriteQueries.FallbackRow(fallbackRowId, "vl-backup"));
    writeService.deleteFallback(bindingId);
    verify(writes).deleteFallback(fallbackRowId);

    // 5. 列表接口批量附带备用模型摘要。
    ModelBindingQueries readQueries = mock(ModelBindingQueries.class);
    ModelBindingEntity entity = mock(ModelBindingEntity.class);
    when(entity.getId()).thenReturn(bindingId);
    when(entity.getPurpose()).thenReturn("question_layout");
    when(entity.getProviderId()).thenReturn(providerId);
    when(entity.getModelName()).thenReturn("vl-primary");
    when(entity.getConfigVersion()).thenReturn(1);
    when(entity.getStatus()).thenReturn("active");
    when(entity.getEmbeddingNamespaceState()).thenReturn("trusted");
    when(entity.isEnabled()).thenReturn(true);
    when(readQueries.bindings(any())).thenReturn(List.of(entity));
    when(readQueries.groupByPurpose(any(), any()))
        .thenAnswer(
            inv -> {
              List<String> purposes = inv.getArgument(0);
              Map<String, List<ModelBindingEntity>> grouped = new java.util.LinkedHashMap<>();
              for (String p : purposes) grouped.put(p, List.of());
              grouped.put("question_layout", List.of(entity));
              return grouped;
            });
    when(readQueries.fallbacksByBindingIds(List.of(bindingId)))
        .thenReturn(Map.of(bindingId, saved));

    ModelBindingService realReadService = new ModelBindingService(readQueries);
    List<ModelBindingPurposeDto> purposes = realReadService.list();
    ModelBindingPurposeDto layout =
        purposes.stream()
            .filter(p -> "question_layout".equals(p.purpose()))
            .findFirst()
            .orElseThrow();
    assertNotNull(layout.active());
    assertNotNull(layout.active().fallback());
    assertEquals("vl-backup", layout.active().fallback().modelName());
    assertTrue(layout.versions().get(0).fallback() != null);
  }
}
