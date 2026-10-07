/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelProviderModelsService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ModelProviderModelsDto;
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
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 用已保存服务商的密钥拉取上游模型清单，对照 Python {@code list_provider_models}。
 *
 * <p>密钥不出后端：调用方只给 {@code provider_id}。**外部 HTTP 之前先结束数据库事务** —— 与连接测试同一口径，避免把网络等待留在事务里占着连接。
 */
@Service
public class ModelProviderModelsService {
  /** 上游数量可能很大，界面只需要能选的标识，因此截断。 */
  private static final int MAX_ITEMS = 500;

  private static final ObjectMapper JSON = new ObjectMapper();

  private final ModelProviderQueries providers;
  private final ModelSecretCipher secrets;
  private final ProviderTargetResolver targets;
  private final PinnedHttpsClient client;
  private final Duration timeout;

  /** 注入只读查询、密钥解密与出站准入/传输。 */
  public ModelProviderModelsService(
      ModelProviderQueries providers,
      ModelSecretCipher secrets,
      ProviderTargetResolver targets,
      PinnedHttpsClient client,
      @Value("${mathagent.outbound.models-timeout-seconds:60}") long timeoutSeconds) {
    this.providers = providers;
    this.secrets = secrets;
    this.targets = targets;
    this.client = client;
    this.timeout = Duration.ofSeconds(timeoutSeconds);
  }

  /** 拉取上游模型清单；失败只回报原因，不抛给调用方。 */
  @Transactional(readOnly = true)
  public ModelProviderModelsDto.Response listModels(UUID providerId) {
    requireAdmin();
    ModelProviderEntity provider = providers.provider(providerId);
    if (provider == null) throw new ModelProviderWriteService.ProviderNotFound();
    String apiUrl = provider.getApiBaseUrl();
    String apiStyle = provider.getApiStyle();
    byte[] ciphertext = provider.getApiKeyCiphertext();
    Map<String, String> headers = secrets.decryptProviderHeaders(provider.getHeadersCiphertext());
    OffsetDateTime fetchedAt = OffsetDateTime.now(ZoneOffset.UTC);
    long startedAt = System.nanoTime();
    String apiKey;
    try {
      apiKey = secrets.decryptToString(ciphertext);
    } catch (Exception error) {
      // 历史密钥无法解密时不能 500：界面据此提示先替换密钥。
      return failed(fetchedAt, startedAt, "api_key_unreadable");
    }
    try {
      ProviderTarget target = targets.resolvePublic(apiUrl);
      String path = PinnedHttpsClient.operationPath(target, modelsPath(apiStyle, apiKey));
      Map<String, String> requestHeaders = new java.util.LinkedHashMap<>(headers);
      requestHeaders.put("Authorization", "Bearer " + apiKey);
      HttpResponseReader.Response response =
          client.send(target, PinnedHttpsClient.Request.get(path, requestHeaders), timeout);
      if (response.status() == 401 || response.status() == 403) {
        return failed(fetchedAt, startedAt, "unauthorized");
      }
      if (response.status() == 404) {
        return failed(fetchedAt, startedAt, "models_endpoint_not_found");
      }
      if (response.status() != 200) return failed(fetchedAt, startedAt, "request_failed");
      Parsed parsed = parse(JSON.readTree(response.body()));
      return new ModelProviderModelsDto.Response(
          "success", elapsedMs(startedAt), fetchedAt, parsed.models(), parsed.truncated(), null);
    } catch (ProviderTargets.Rejected error) {
      return failed(fetchedAt, startedAt, "provider_validation_failed");
    } catch (HttpResponseReader.ResponseTooLarge error) {
      return failed(fetchedAt, startedAt, "response_too_large");
    } catch (Exception error) {
      return failed(fetchedAt, startedAt, "request_failed");
    }
  }

  /** 解析结果：模型列表与「是否因为超出上限而被截断」。 */
  public record Parsed(List<ModelProviderModelsDto.Item> models, boolean truncated) {}

  /** 保存前发现请求：地址、可选密钥与请求头，可复用已保存的提供方配置。 */
  public record DiscoverRequest(
      String apiUrl,
      String apiKey,
      String apiStyle,
      Map<String, String> headers,
      UUID providerId) {}

  /**
   * 保存前探测可用模型列表，对照 Python {@code discover_provider_models}。
   *
   * <p>可复用已保存的提供方配置，但**换了地址就不复用密钥** —— 密钥只发往它原本绑定的地址； 地址变了又没给新密钥时回 {@code
   * api_key_required_for_changed_endpoint}，而不是把旧密钥发到新地址。
   *
   * <p>请求头里的 {@code ****} 表示「沿用已保存的值」，让界面在不回传明文的前提下保留自定义头。
   */
  @Transactional(readOnly = true)
  public ModelProviderModelsDto.Response discover(DiscoverRequest request) {
    requireAdmin();
    String apiKey = request.apiKey() == null ? "" : request.apiKey();
    Map<String, String> headers = new java.util.LinkedHashMap<>(request.headers());
    if (request.providerId() != null) {
      ModelProviderEntity provider = providers.provider(request.providerId());
      if (provider == null) throw new ModelProviderWriteService.ProviderNotFound();
      boolean sameEndpoint = provider.getApiBaseUrl().equals(request.apiUrl());
      if (!sameEndpoint) {
        if (apiKey.isEmpty()) return failure("api_key_required_for_changed_endpoint");
      } else if (apiKey.isEmpty()) {
        try {
          apiKey = secrets.decryptToString(provider.getApiKeyCiphertext());
        } catch (Exception error) {
          return failure("provider_validation_failed");
        }
      }
      Map<String, String> stored = secrets.decryptProviderHeaders(provider.getHeadersCiphertext());
      Map<String, String> merged = new java.util.LinkedHashMap<>();
      for (Map.Entry<String, String> entry : headers.entrySet()) {
        merged.put(
            entry.getKey(),
            "****".equals(entry.getValue())
                ? stored.getOrDefault(entry.getKey(), entry.getValue())
                : entry.getValue());
      }
      headers = merged;
    }
    return listModels(
        request.apiUrl(),
        apiKey,
        request.apiStyle() == null ? "chat_completions" : request.apiStyle(),
        headers);
  }

  /**
   * 用给定地址、密钥与请求头拉取上游模型清单。
   *
   * <p>发现是**尽力而为**：失败只回报原因，不抛给调用方 —— 界面仍允许手工填写模型名。
   */
  public ModelProviderModelsDto.Response listModels(
      String apiUrl, String apiKey, String apiStyle, Map<String, String> headers) {
    OffsetDateTime fetchedAt = OffsetDateTime.now(ZoneOffset.UTC);
    long startedAt = System.nanoTime();
    try {
      ProviderTarget target = targets.resolvePublic(apiUrl);
      Map<String, String> requestHeaders = new java.util.LinkedHashMap<>(headers);
      requestHeaders.put("Authorization", "Bearer " + apiKey);
      HttpResponseReader.Response response =
          client.send(
              target,
              PinnedHttpsClient.Request.get(
                  PinnedHttpsClient.operationPath(target, modelsPath(apiStyle, apiKey)),
                  requestHeaders),
              timeout);
      if (response.status() == 401 || response.status() == 403) {
        return failed(fetchedAt, startedAt, "unauthorized");
      }
      if (response.status() == 404) {
        return failed(fetchedAt, startedAt, "models_endpoint_not_found");
      }
      if (response.status() != 200) return failed(fetchedAt, startedAt, "request_failed");
      Parsed parsed = parse(JSON.readTree(response.body()));
      return new ModelProviderModelsDto.Response(
          "success", elapsedMs(startedAt), fetchedAt, parsed.models(), parsed.truncated(), null);
    } catch (ProviderTargets.Rejected error) {
      return failed(fetchedAt, startedAt, "provider_validation_failed");
    } catch (HttpResponseReader.ResponseTooLarge error) {
      return failed(fetchedAt, startedAt, "response_too_large");
    } catch (Exception error) {
      return failed(fetchedAt, startedAt, "request_failed");
    }
  }

  /** 失败响应：状态固定为 failed，模型列表为空。 */
  public static ModelProviderModelsDto.Response failure(String reason) {
    return new ModelProviderModelsDto.Response(
        "failed", 0, OffsetDateTime.now(ZoneOffset.UTC), List.of(), false, reason);
  }

  /**
   * 解析模型清单：接受 {@code {data: [...]}}、{@code {models: [...]}} 或裸数组， 按上游顺序去重后截断 —— 部分网关按推荐度排序，顺序不能丢。
   */
  static Parsed parse(JsonNode payload) {
    JsonNode entries = null;
    if (payload != null && payload.isObject()) {
      for (String key : new String[] {"data", "models"}) {
        if (payload.path(key).isArray()) {
          entries = payload.path(key);
          break;
        }
      }
    } else if (payload != null && payload.isArray()) {
      entries = payload;
    }
    List<ModelProviderModelsDto.Item> models = new ArrayList<>();
    if (entries == null) return new Parsed(models, false);
    Set<String> seen = new LinkedHashSet<>();
    boolean truncated = false;
    for (JsonNode entry : entries) {
      String[] extracted = entryId(entry);
      String modelId = extracted[0];
      if (modelId == null || !seen.add(modelId)) continue;
      if (models.size() >= MAX_ITEMS) {
        truncated = true;
        break;
      }
      models.add(ModelProviderModelsDto.Item.minimal(modelId, extracted[1]));
    }
    return new Parsed(models, truncated);
  }

  /** 从一条清单记录里取出模型标识与归属方；兼容字符串数组与多种字段名。 */
  static String[] entryId(JsonNode entry) {
    if (entry.isTextual()) {
      String value = entry.asText().strip();
      return new String[] {value.isEmpty() ? null : value, null};
    }
    if (!entry.isObject()) return new String[] {null, null};
    for (String key : new String[] {"id", "name", "model"}) {
      JsonNode value = entry.path(key);
      if (value.isTextual() && !value.asText().strip().isEmpty()) {
        JsonNode owner = entry.path("owned_by");
        String ownedBy =
            owner.isTextual() && !owner.asText().strip().isEmpty() ? owner.asText().strip() : null;
        return new String[] {value.asText().strip(), ownedBy};
      }
    }
    return new String[] {null, null};
  }

  /** 模型清单路径：谷歌风格把密钥放在查询串里，其余走标准路径。 */
  static String modelsPath(String apiStyle, String apiKey) {
    return "google_generative_ai".equals(apiStyle) ? "/models?key=" + apiKey : "/models";
  }

  /** 失败响应：状态固定为 failed，模型列表为空。 */
  private static ModelProviderModelsDto.Response failed(
      OffsetDateTime fetchedAt, long startedAt, String reason) {
    return new ModelProviderModelsDto.Response(
        "failed", elapsedMs(startedAt), fetchedAt, List.of(), false, reason);
  }

  /** 已耗时毫秒；与 Python 一样向下取整且不为负。 */
  private static long elapsedMs(long startedAt) {
    return Math.max(0, (System.nanoTime() - startedAt) / 1_000_000L);
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息。 */
  private static void requireAdmin() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    String role =
        authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id
            ? id.role()
            : "admin";
    if (!"admin".equals(role)) throw new ModelProviderWriteService.AdminRequired();
  }
}
