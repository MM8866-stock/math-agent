/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelProviderService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mathagent.backend.api.ModelProviderDto;
import com.mathagent.backend.domain.MicrosPrice;
import com.mathagent.backend.persistence.ModelProviderEntity;
import com.mathagent.backend.persistence.ModelProviderModelEntity;
import com.mathagent.backend.persistence.ModelProviderQueries;
import com.mathagent.backend.security.JwtIdentity;
import com.mathagent.backend.security.ModelSecretCipher;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 模型提供方的只读投影，对照 Python {@code app/services/settings/model_providers.py} 的 {@code
 * list_model_providers} 与 {@code to_provider_response}。
 *
 * <p>本切片只做列表读：不解密密钥、不落任何写。请求头的解密走 {@link ModelSecretCipher#decryptProviderHeaders}， 它是**容错**入口 ——
 * 解不开就回空表，因此 {@code header_names} 与 {@code header_masks} 会一起变空， 不会出现「有名字没掩码」的半个响应。
 */
@Service
public class ModelProviderService {
  private static final ObjectMapper JSON = new ObjectMapper();

  /** 请求头掩码的固定取值，对照 Python {@code _header_masks}。 */
  private static final String HEADER_MASK = "****";

  /** 思考级别缺失时的兜底值，对照 Python 的 {@code row.thinking_levels or ["off"]}。 */
  private static final List<String> DEFAULT_THINKING_LEVELS = List.of("off");

  private final ModelProviderQueries providers;
  private final ModelSecretCipher secrets;

  /** 注入只读查询与密钥解密（后者只用于请求头名称/掩码投影）。 */
  public ModelProviderService(ModelProviderQueries providers, ModelSecretCipher secrets) {
    this.providers = providers;
    this.secrets = secrets;
  }

  /** 全部提供方，按 {@code (created_at, id)} 升序。 */
  @Transactional(readOnly = true)
  public List<ModelProviderDto> list() {
    requireAdmin();
    Map<UUID, List<ModelProviderModelEntity>> grouped = providers.modelsByProvider();
    List<ModelProviderDto> result = new ArrayList<>();
    for (ModelProviderEntity row : providers.providers()) {
      result.add(toDto(row, grouped.getOrDefault(row.getId(), List.of())));
    }
    return result;
  }

  /** 单个提供方的响应投影。 */
  private ModelProviderDto toDto(ModelProviderEntity row, List<ModelProviderModelEntity> models) {
    Map<String, String> headers = secrets.decryptProviderHeaders(row.getHeadersCiphertext());
    Map<String, String> headerMasks = new LinkedHashMap<>();
    for (String name : headers.keySet()) headerMasks.put(name, HEADER_MASK);
    List<ModelProviderDto.Model> projected = new ArrayList<>();
    for (ModelProviderModelEntity model : models) projected.add(toModel(model));
    return new ModelProviderDto(
        row.getId(),
        row.getDisplayName(),
        row.getProviderType(),
        row.getApiBaseUrl(),
        row.isEnabled(),
        hasApiKey(row),
        row.getApiKeyMask(),
        row.getConnectionStatus(),
        row.getLastConnectionTestedAt(),
        row.getVersion(),
        row.getCreatedAt(),
        row.getUpdatedAt(),
        row.getApiStyle(),
        projected,
        List.copyOf(headers.keySet()),
        headerMasks);
  }

  /** 单个模型条目的响应投影。 */
  private ModelProviderDto.Model toModel(ModelProviderModelEntity model) {
    return new ModelProviderDto.Model(
        model.getModelId(),
        model.getDisplayName(),
        model.getAlias(),
        model.getContextWindow(),
        model.getMaxOutputTokens(),
        thinkingLevels(model),
        model.getDefaultThinkingLevel(),
        model.isSupportsReasoning(),
        model.isSupportsChat(),
        model.isSupportsEmbeddings(),
        model.getSupportsImages(),
        model.getSupportsDocuments(),
        model.isSupportsTools(),
        model.isSupportsStructuredOutput(),
        model.isSupportsTemperature(),
        model.isAvailableForSubagents(),
        objectOrEmpty(model.getCapabilities()),
        model.getSource(),
        MicrosPrice.format(model.getInputPriceMicros()),
        MicrosPrice.format(model.getOutputPriceMicros()),
        model.getPriceUpdatedAt());
  }

  /** 思考级别：空数组与 null 都回 {@code ["off"]}，与 Python 的 falsy 判定一致。 */
  private static List<String> thinkingLevels(ModelProviderModelEntity model) {
    JsonNode levels = model.getThinkingLevels();
    if (levels == null || !levels.isArray() || levels.isEmpty()) return DEFAULT_THINKING_LEVELS;
    List<String> values = new ArrayList<>();
    for (JsonNode level : levels) values.add(level.asText());
    return values.isEmpty() ? DEFAULT_THINKING_LEVELS : values;
  }

  /** JSONB 对象原样透传；null 或非对象回空对象，与 Python 的 {@code dict(x or {})} 同形。 */
  private static JsonNode objectOrEmpty(JsonNode value) {
    if (value != null && value.isObject()) return value;
    ObjectNode empty = JSON.createObjectNode();
    return empty;
  }

  /** 只说明「配没配」，不回传密文本身。 */
  private static boolean hasApiKey(ModelProviderEntity row) {
    byte[] ciphertext = row.getApiKeyCiphertext();
    return ciphertext != null && ciphertext.length > 0;
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息，由 {@code ApiErrors} 翻译成 403。 */
  private static void requireAdmin() {
    if (!"admin".equals(actor().role())) throw new AdminRequired();
  }

  /** 非管理员访问管理员入口。 */
  public static final class AdminRequired extends RuntimeException {}

  /** 取当前请求身份；路由由 SecurityConfig 限定为已认证。 */
  private static JwtIdentity.Identity actor() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "admin");
  }
}
