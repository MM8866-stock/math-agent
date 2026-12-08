/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelProviderProbeService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ModelProviderProbeDto;
import com.mathagent.backend.domain.ProviderCreateInput;
import com.mathagent.backend.integration.outbound.HttpResponseReader;
import com.mathagent.backend.integration.outbound.PinnedHttpsClient;
import com.mathagent.backend.integration.outbound.ProviderTarget;
import com.mathagent.backend.integration.outbound.ProviderTargetResolver;
import com.mathagent.backend.integration.outbound.ProviderTargets;
import com.mathagent.backend.persistence.ModelProviderEntity;
import com.mathagent.backend.persistence.ModelProviderQueries;
import com.mathagent.backend.security.JwtIdentity;
import com.mathagent.backend.security.ModelSecretCipher;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;

/**
 * 保存前试探测，对照 Python {@code probe_provider_draft}。
 *
 * <p>**不写任何数据**：支持对话（chat）与向量（embedding）两种探测类型以及多协议（{@code chat_completions}、{@code responses}、
 * {@code anthropic_messages}、{@code google_generative_ai}）；编辑已有服务商且地址未变时可复用已保存密钥。
 */
@Service
public class ModelProviderProbeService {
  private static final int EXPECTED_DIMENSION = ProviderProbeProtocol.EXPECTED_DIMENSION;
  private static final ObjectMapper JSON = new ObjectMapper();

  private final ModelProviderQueries providers;
  private final ModelSecretCipher secrets;
  private final ProviderTargetResolver targets;
  private final PinnedHttpsClient client;
  private final Duration timeout;

  /** 注入提供方查询、密钥解密、出站准入与传输层；超时与 Python 的总超时同量级。 */
  public ModelProviderProbeService(
      ModelProviderQueries providers,
      ModelSecretCipher secrets,
      ProviderTargetResolver targets,
      PinnedHttpsClient client,
      @Value("${mathagent.outbound.request-timeout-seconds:30}") long timeoutSeconds) {
    this.providers = providers;
    this.secrets = secrets;
    this.targets = targets;
    this.client = client;
    this.timeout = Duration.ofSeconds(timeoutSeconds);
  }

  /** 用一次真实对话或向量请求探测连通性；返回状态与失败原因，不抛业务错误。 */
  public ModelProviderProbeDto.Response probe(ModelProviderProbeDto.Request request) {
    requireAdmin();
    Validated validated = validate(request);
    OffsetDateTime testedAt = OffsetDateTime.now(ZoneOffset.UTC);
    long startedAt = System.nanoTime();

    String apiKey = validated.apiKey();
    Map<String, String> headers = new LinkedHashMap<>(validated.headers());
    if (request.providerId() != null) {
      ModelProviderEntity existing = providers.provider(request.providerId());
      if (existing == null) throw new ModelProviderWriteService.ProviderNotFound();
      if (!existing.getApiBaseUrl().equals(validated.apiUrl())) {
        if (apiKey.isEmpty()) {
          return failed(
              validated.probeKind(),
              testedAt,
              startedAt,
              "api_key_required_for_changed_endpoint",
              null,
              null);
        }
      } else if (apiKey.isEmpty()) {
        try {
          apiKey = secrets.decryptToString(existing.getApiKeyCiphertext());
        } catch (Exception error) {
          return failed(
              validated.probeKind(), testedAt, startedAt, "api_key_unreadable", null, null);
        }
      }
      Map<String, String> previousHeaders =
          secrets.decryptProviderHeaders(existing.getHeadersCiphertext());
      Map<String, String> merged = new LinkedHashMap<>();
      for (Map.Entry<String, String> entry : headers.entrySet()) {
        merged.put(
            entry.getKey(),
            "****".equals(entry.getValue())
                ? previousHeaders.getOrDefault(entry.getKey(), entry.getValue())
                : entry.getValue());
      }
      headers = merged;
    }

    try {
      ProviderTarget target = targets.resolvePublic(validated.apiUrl());
      PinnedHttpsClient.Request outbound =
          "chat".equals(validated.probeKind())
              ? ProviderProbeProtocol.buildChatRequest(
                  target,
                  validated.apiStyle(),
                  apiKey,
                  validated.modelName(),
                  "/chat/completions",
                  "text",
                  headers)
              : ProviderProbeProtocol.buildEmbeddingRequest(
                  target,
                  validated.apiStyle(),
                  apiKey,
                  validated.modelName(),
                  "/embeddings",
                  EXPECTED_DIMENSION,
                  headers);
      HttpResponseReader.Response response = client.send(target, outbound, timeout);
      return interpret(
          response,
          validated.probeKind(),
          validated.apiStyle(),
          validated.modelName(),
          testedAt,
          startedAt);
    } catch (ProviderTargets.Rejected error) {
      return failed(
          validated.probeKind(), testedAt, startedAt, "provider_validation_failed", null, null);
    } catch (Exception error) {
      return failed(validated.probeKind(), testedAt, startedAt, "request_failed", null, null);
    }
  }

  private static ModelProviderProbeDto.Response interpret(
      HttpResponseReader.Response response,
      String probeKind,
      String apiStyle,
      String modelName,
      OffsetDateTime testedAt,
      long startedAt) {
    if (response.status() != 200) {
      String reason = "chat".equals(probeKind) ? "http_" + response.status() : "request_failed";
      return failed(probeKind, testedAt, startedAt, reason, null, null);
    }
    JsonNode payload;
    try {
      payload = JSON.readTree(response.body());
    } catch (Exception error) {
      String reason =
          "chat".equals(probeKind) ? "invalid_chat_response" : "invalid_embedding_response";
      return failed(probeKind, testedAt, startedAt, reason, null, null);
    }

    if ("chat".equals(probeKind)) {
      ProviderProbeProtocol.ChatParseResult parsed =
          ProviderProbeProtocol.parseChat(payload, apiStyle, modelName);
      if (parsed.valid()) {
        return new ModelProviderProbeDto.Response(
            probeKind,
            "success",
            elapsedMs(startedAt),
            testedAt,
            EXPECTED_DIMENSION,
            null,
            parsed.responseModel(),
            null);
      }
      return failed(
          probeKind, testedAt, startedAt, "invalid_chat_response", null, parsed.responseModel());
    }

    ProviderProbeProtocol.EmbeddingParseResult parsed =
        ProviderProbeProtocol.parseEmbedding(payload, apiStyle, modelName);
    if (parsed.dimension() == null || parsed.dimension() != EXPECTED_DIMENSION) {
      return failed(
          probeKind,
          testedAt,
          startedAt,
          "invalid_embedding_response",
          parsed.dimension(),
          parsed.responseModel());
    }
    return new ModelProviderProbeDto.Response(
        probeKind,
        "success",
        elapsedMs(startedAt),
        testedAt,
        EXPECTED_DIMENSION,
        parsed.dimension(),
        parsed.responseModel() == null ? modelName : parsed.responseModel(),
        null);
  }

  private static ModelProviderProbeDto.Response failed(
      String probeKind,
      OffsetDateTime testedAt,
      long startedAt,
      String reason,
      Integer dimension,
      String model) {
    return new ModelProviderProbeDto.Response(
        probeKind,
        "failed",
        elapsedMs(startedAt),
        testedAt,
        EXPECTED_DIMENSION,
        dimension,
        model,
        reason);
  }

  private static long elapsedMs(long startedAt) {
    return Math.max(0, (System.nanoTime() - startedAt) / 1_000_000L);
  }

  private record Validated(
      String apiUrl,
      String apiKey,
      String modelName,
      String probeKind,
      String apiStyle,
      Map<String, String> headers) {}

  /** 请求体校验，对照 Python {@code ModelProviderProbeRequest}；失败按 422 返回。 */
  private static Validated validate(ModelProviderProbeDto.Request request) {
    List<Map<String, Object>> errors = new java.util.ArrayList<>();
    String apiUrl = request.apiUrl() == null ? "" : request.apiUrl().strip();
    if (apiUrl.isEmpty()) {
      errors.add(detail("missing", "api_url", "Field required"));
    }
    String modelName = request.modelName() == null ? "" : request.modelName().strip();
    if (modelName.isEmpty()) {
      errors.add(detail("missing", "model_name", "Field required"));
    }
    String probeKind =
        request.probeKind() == null || request.probeKind().isBlank()
            ? "embedding"
            : request.probeKind().strip();
    if (!ProviderProbeProtocol.SUPPORTED_PROBE_KINDS.contains(probeKind)) {
      errors.add(detail("literal_error", "probe_kind", "Input should be 'embedding' or 'chat'"));
    }
    String apiStyle = ProviderProbeProtocol.normalizeApiStyle(request.apiStyle());
    if (!ProviderProbeProtocol.SUPPORTED_API_STYLES.contains(apiStyle)) {
      errors.add(detail("literal_error", "api_style", "Unsupported api_style"));
    }
    String apiKey = request.apiKey() == null ? "" : request.apiKey().strip();
    if (request.providerId() == null) {
      if (apiKey.length() < 8) {
        errors.add(
            detail("string_too_short", "api_key", "api_key must contain at least 8 characters"));
      }
    } else if (!apiKey.isEmpty() && apiKey.length() < 8) {
      errors.add(
          detail("string_too_short", "api_key", "api_key must contain at least 8 characters"));
    }
    if ("embedding".equals(probeKind)
        && ("responses".equals(apiStyle) || "anthropic_messages".equals(apiStyle))) {
      errors.add(detail("value_error", "api_style", apiStyle + " does not support embeddings"));
    }
    if (!errors.isEmpty()) throw new ProviderCreateInput.Invalid(errors);
    Map<String, String> headers =
        request.headers() == null ? Map.of() : new LinkedHashMap<>(request.headers());
    return new Validated(apiUrl, apiKey, modelName, probeKind, apiStyle, headers);
  }

  private static Map<String, Object> detail(String type, String field, String message) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("type", type);
    item.put("loc", List.of("body", field));
    item.put("msg", message);
    item.put("input", null);
    return item;
  }

  private static void requireAdmin() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    String role =
        authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id
            ? id.role()
            : "admin";
    if (!"admin".equals(role)) throw new ModelProviderWriteService.AdminRequired();
  }
}
