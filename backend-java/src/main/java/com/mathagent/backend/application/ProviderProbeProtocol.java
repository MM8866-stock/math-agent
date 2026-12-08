/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ProviderProbeProtocol.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.integration.outbound.PinnedHttpsClient;
import com.mathagent.backend.integration.outbound.ProviderTarget;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 多协议模型探测请求组装与响应解析，对照 Python {@code provider_protocol.py}。
 *
 * <p>同时支持 {@code chat_completions}、{@code responses}、{@code anthropic_messages}、 {@code
 * google_generative_ai} 四种协议的对话探测与（支持的协议的）向量探测。
 */
final class ProviderProbeProtocol {
  static final String EMBEDDING_INPUT = "1 + 1 = ?";
  static final String CHAT_INPUT = "请只返回 JSON，不要解释。格式：{\"ok\":true}。";
  static final int CHAT_MAX_OUTPUT_TOKENS = 512;
  static final int EXPECTED_DIMENSION = 1024;

  static final Set<String> SUPPORTED_API_STYLES =
      Set.of("chat_completions", "responses", "anthropic_messages", "google_generative_ai");

  static final Set<String> SUPPORTED_PROBE_KINDS = Set.of("embedding", "chat");

  private static final ObjectMapper JSON = new ObjectMapper();

  private ProviderProbeProtocol() {}

  /** 规范化协议名；null/blank 缺省为 chat_completions。 */
  static String normalizeApiStyle(String apiStyle) {
    if (apiStyle == null || apiStyle.isBlank()) return "chat_completions";
    return apiStyle.strip();
  }

  /** 按协议拼装出站请求头；不覆盖用户显式设置的 anthropic-version。 */
  static Map<String, String> headers(
      String apiStyle, String apiKey, Map<String, String> customHeaders) {
    Map<String, String> headers = new LinkedHashMap<>();
    headers.put("Content-Type", "application/json");
    if (customHeaders != null) headers.putAll(customHeaders);
    if ("anthropic_messages".equals(apiStyle)) {
      if (apiKey != null && !apiKey.isEmpty()) headers.put("x-api-key", apiKey);
      headers.putIfAbsent("anthropic-version", "2023-06-01");
    } else if (!"google_generative_ai".equals(apiStyle) && apiKey != null && !apiKey.isEmpty()) {
      headers.put("Authorization", "Bearer " + apiKey);
    }
    return headers;
  }

  /** 模型发现路径，对照 Python {@code _models_path}。 */
  static String modelsPath(String apiStyle, String apiKey) {
    if ("google_generative_ai".equals(apiStyle)) return "/models?key=" + apiKey;
    return "/models";
  }

  /** 构造一次模型列表探活请求。 */
  static PinnedHttpsClient.Request buildModelsRequest(
      ProviderTarget target, String apiStyle, String apiKey, Map<String, String> customHeaders) {
    Map<String, String> requestHeaders = headers(apiStyle, apiKey, customHeaders);
    requestHeaders.remove("Content-Type");
    return PinnedHttpsClient.Request.get(
        PinnedHttpsClient.operationPath(target, modelsPath(apiStyle, apiKey)), requestHeaders);
  }

  /** 构造一次向量探测请求；responses 与 anthropic_messages 不支持向量。 */
  static PinnedHttpsClient.Request buildEmbeddingRequest(
      ProviderTarget target,
      String apiStyle,
      String apiKey,
      String modelName,
      String apiPath,
      int dimension,
      Map<String, String> customHeaders)
      throws Exception {
    if ("responses".equals(apiStyle) || "anthropic_messages".equals(apiStyle)) {
      throw new IllegalArgumentException("embedding_not_supported");
    }
    String requestPath;
    Map<String, Object> payload = new LinkedHashMap<>();
    if ("google_generative_ai".equals(apiStyle)) {
      String wireModel = modelName.startsWith("models/") ? modelName : "models/" + modelName;
      String cleanModel =
          wireModel.startsWith("models/") ? wireModel.substring("models/".length()) : wireModel;
      requestPath = "/models/" + cleanModel + ":batchEmbedContents?key=" + apiKey;
      payload.put(
          "requests",
          List.of(
              Map.of(
                  "model",
                  wireModel,
                  "content",
                  Map.of("parts", List.of(Map.of("text", EMBEDDING_INPUT))),
                  "outputDimensionality",
                  dimension)));
    } else {
      requestPath = apiPath == null || apiPath.isBlank() ? "/embeddings" : apiPath;
      payload.put("model", modelName);
      payload.put("input", EMBEDDING_INPUT);
      payload.put("dimensions", dimension);
      payload.put("encoding_format", "float");
    }
    return new PinnedHttpsClient.Request(
        "POST",
        PinnedHttpsClient.operationPath(target, requestPath),
        headers(apiStyle, apiKey, customHeaders),
        JSON.writeValueAsBytes(payload));
  }

  /** 构造一次对话探测请求，按 apiStyle 组装不同协议载荷与路径。 */
  static PinnedHttpsClient.Request buildChatRequest(
      ProviderTarget target,
      String apiStyle,
      String apiKey,
      String modelName,
      String apiPath,
      String responseFormat,
      Map<String, String> customHeaders)
      throws Exception {
    String requestPath;
    if (apiPath != null && !apiPath.isBlank() && !"/chat/completions".equals(apiPath)) {
      requestPath = apiPath;
    } else {
      requestPath =
          switch (apiStyle) {
            case "responses" -> "/responses";
            case "anthropic_messages" -> "/messages";
            case "google_generative_ai" ->
                "/models/" + modelName + ":generateContent?key=" + apiKey;
            default -> "/chat/completions";
          };
    }

    Map<String, Object> payload = new LinkedHashMap<>();
    if ("responses".equals(apiStyle)) {
      payload.put("model", modelName);
      payload.put("input", List.of(Map.of("role", "user", "content", CHAT_INPUT)));
      payload.put("temperature", 0.0);
      payload.put("top_p", 1.0);
      payload.put("max_output_tokens", CHAT_MAX_OUTPUT_TOKENS);
      if ("json_object".equals(responseFormat)) {
        payload.put("text", Map.of("format", Map.of("type", "json_object")));
      }
    } else if ("anthropic_messages".equals(apiStyle)) {
      payload.put("model", modelName);
      payload.put("messages", List.of(Map.of("role", "user", "content", CHAT_INPUT)));
      payload.put("temperature", 0.0);
      payload.put("top_p", 1.0);
      payload.put("max_tokens", CHAT_MAX_OUTPUT_TOKENS);
    } else if ("google_generative_ai".equals(apiStyle)) {
      Map<String, Object> config = new LinkedHashMap<>();
      config.put("temperature", 0.0);
      config.put("topP", 1.0);
      config.put("maxOutputTokens", CHAT_MAX_OUTPUT_TOKENS);
      if ("json_object".equals(responseFormat)) {
        config.put("responseMimeType", "application/json");
      }
      payload.put(
          "contents",
          List.of(Map.of("role", "user", "parts", List.of(Map.of("text", CHAT_INPUT)))));
      payload.put("generationConfig", config);
    } else {
      payload.put("model", modelName);
      payload.put("messages", List.of(Map.of("role", "user", "content", CHAT_INPUT)));
      payload.put("temperature", 0.0);
      payload.put("top_p", 1.0);
      payload.put("max_tokens", CHAT_MAX_OUTPUT_TOKENS);
      payload.put("stream", false);
      if ("json_object".equals(responseFormat)) {
        payload.put("response_format", Map.of("type", "json_object"));
      }
    }

    return new PinnedHttpsClient.Request(
        "POST",
        PinnedHttpsClient.operationPath(target, requestPath),
        headers(apiStyle, apiKey, customHeaders),
        JSON.writeValueAsBytes(payload));
  }

  /** 解析向量响应的真实维度与模型名（兼容 OpenAI 与 Google batchEmbedContents）。 */
  record EmbeddingParseResult(Integer dimension, String responseModel) {}

  static EmbeddingParseResult parseEmbedding(JsonNode payload, String apiStyle, String fallback) {
    if (payload == null || !payload.isObject()) return new EmbeddingParseResult(null, null);
    if ("google_generative_ai".equals(apiStyle)) {
      JsonNode embeddings = payload.path("embeddings");
      if (embeddings.isArray() && !embeddings.isEmpty()) {
        JsonNode values = embeddings.get(0).path("values");
        Integer dim = values.isArray() ? values.size() : null;
        return new EmbeddingParseResult(dim, fallback);
      }
      return new EmbeddingParseResult(null, null);
    }
    JsonNode data = payload.path("data");
    Integer dim = null;
    String model = payload.path("model").isTextual() ? payload.path("model").asText() : null;
    if (data.isArray() && !data.isEmpty() && data.get(0).has("embedding")) {
      JsonNode embedding = data.get(0).path("embedding");
      if (embedding.isArray()) dim = embedding.size();
      if (model == null && data.get(0).path("model").isTextual()) {
        model = data.get(0).path("model").asText();
      }
    }
    return new EmbeddingParseResult(dim, model);
  }

  /** 解析对话响应的非空文本与模型名，兼容四种协议。 */
  record ChatParseResult(boolean valid, String responseModel) {}

  static ChatParseResult parseChat(JsonNode payload, String apiStyle, String fallbackModel) {
    if (payload == null || !payload.isObject()) return new ChatParseResult(false, null);
    String responseModel = null;
    if (payload.path("model").isTextual()) {
      responseModel = payload.path("model").asText();
    } else if (payload.path("modelVersion").isTextual()) {
      responseModel = payload.path("modelVersion").asText();
    }
    if ("responses".equals(apiStyle)) {
      if (payload.path("output_text").isTextual()
          && !payload.path("output_text").asText().isBlank()) {
        return new ChatParseResult(true, responseModel != null ? responseModel : fallbackModel);
      }
      JsonNode output = payload.path("output");
      if (output.isArray()) {
        for (JsonNode item : output) {
          JsonNode content = item.path("content");
          if (content.isArray()) {
            for (JsonNode part : content) {
              if (part.path("text").isTextual() && !part.path("text").asText().isBlank()) {
                return new ChatParseResult(
                    true, responseModel != null ? responseModel : fallbackModel);
              }
            }
          }
        }
      }
      return new ChatParseResult(false, responseModel);
    }
    if ("anthropic_messages".equals(apiStyle)) {
      JsonNode content = payload.path("content");
      if (content.isArray()) {
        for (JsonNode part : content) {
          if (part.path("text").isTextual() && !part.path("text").asText().isBlank()) {
            return new ChatParseResult(true, responseModel != null ? responseModel : fallbackModel);
          }
        }
      }
      return new ChatParseResult(false, responseModel);
    }
    if ("google_generative_ai".equals(apiStyle)) {
      JsonNode candidates = payload.path("candidates");
      if (candidates.isArray() && !candidates.isEmpty()) {
        JsonNode parts = candidates.get(0).path("content").path("parts");
        if (parts.isArray()) {
          for (JsonNode part : parts) {
            if (part.path("text").isTextual() && !part.path("text").asText().isBlank()) {
              return new ChatParseResult(
                  true, responseModel != null ? responseModel : fallbackModel);
            }
          }
        }
      }
      return new ChatParseResult(false, responseModel);
    }
    JsonNode choices = payload.path("choices");
    if (choices.isArray() && !choices.isEmpty()) {
      JsonNode content = choices.get(0).path("message").path("content");
      if (content.isTextual() && !content.asText().isBlank()) {
        return new ChatParseResult(true, responseModel != null ? responseModel : fallbackModel);
      }
      if (content.isArray()) {
        for (JsonNode item : content) {
          if (item.path("text").isTextual() && !item.path("text").asText().isBlank()) {
            return new ChatParseResult(true, responseModel != null ? responseModel : fallbackModel);
          }
        }
      }
    }
    return new ChatParseResult(false, responseModel);
  }
}
