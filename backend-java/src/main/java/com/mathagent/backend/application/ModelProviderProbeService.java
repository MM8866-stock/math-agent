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
import com.mathagent.backend.security.JwtIdentity;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;

/**
 * 保存前试探测，对照 Python {@code probe_provider_draft}。
 *
 * <p>**不写任何数据**：地址、密钥、模型名都来自表单，探测结果只用于回显。
 *
 * <p>失败一律以 {@code status=failed} 返回 200，而不是抛错 —— 探测失败是预期结果之一， 不是服务异常。只有请求体本身不合法（422）与地址被 SSRF
 * 守卫拒绝（400）才是错误响应。
 */
@Service
public class ModelProviderProbeService {
  /** 探测用的固定输入，与 Python {@code _PROVIDER_TEST_INPUT} 一致。 */
  private static final String PROBE_INPUT = "1 + 1 = ?";

  /** 期望的向量维度，与向量列声明一致。 */
  private static final int EXPECTED_DIMENSION = 1024;

  private static final ObjectMapper JSON = new ObjectMapper();

  private final ProviderTargetResolver targets;
  private final PinnedHttpsClient client;
  private final Duration timeout;

  /** 注入出站准入与传输层；超时与 Python 的总超时同量级。 */
  public ModelProviderProbeService(
      ProviderTargetResolver targets,
      PinnedHttpsClient client,
      @Value("${mathagent.outbound.request-timeout-seconds:30}") long timeoutSeconds) {
    this.targets = targets;
    this.client = client;
    this.timeout = Duration.ofSeconds(timeoutSeconds);
  }

  /** 用一次向量请求探测连通性；返回状态与失败原因，不抛业务错误。 */
  public ModelProviderProbeDto.Response probe(ModelProviderProbeDto.Request request) {
    requireAdmin();
    validate(request);
    OffsetDateTime testedAt = OffsetDateTime.now(ZoneOffset.UTC);
    long startedAt = System.nanoTime();
    try {
      ProviderTarget target = targets.resolvePublic(request.apiUrl());
      byte[] body =
          JSON.writeValueAsBytes(
              Map.of(
                  "model",
                  request.modelName(),
                  "input",
                  PROBE_INPUT,
                  "dimensions",
                  EXPECTED_DIMENSION,
                  "encoding_format",
                  "float"));
      HttpResponseReader.Response response =
          client.send(
              target,
              new PinnedHttpsClient.Request(
                  "POST",
                  PinnedHttpsClient.operationPath(target, "/embeddings"),
                  Map.of(
                      "Content-Type",
                      "application/json",
                      "Authorization",
                      "Bearer " + request.apiKey()),
                  body),
              timeout);
      return interpret(response, request.modelName(), testedAt, startedAt);
    } catch (ProviderTargets.Rejected error) {
      // 地址被守卫拒绝也算**探测失败**：Python 的 probe_provider_draft 把 BusinessError 一并
      // 收敛成 status=failed，所以连内网地址也是 200 而不是 400。这条不能按"请求错误"处理，
      // 否则前端在保存前探测里拿到的形状与保存时不一致。
      return failed(testedAt, startedAt, "provider_validation_failed", null, null);
    } catch (Exception error) {
      // 连不上、握手失败、响应畸形或超限：都是探测失败，不泄露上游细节。
      return failed(testedAt, startedAt, "request_failed", null, null);
    }
  }

  /** 判定响应是否为一次成功的向量探测；维度不符时仍回报真实维度。 */
  private static ModelProviderProbeDto.Response interpret(
      HttpResponseReader.Response response,
      String modelName,
      OffsetDateTime testedAt,
      long startedAt) {
    Integer actualDimension = null;
    String responseModel = null;
    if (response.status() != 200) {
      return failed(testedAt, startedAt, "request_failed", null, null);
    }
    try {
      JsonNode payload = JSON.readTree(response.body());
      JsonNode data = payload.path("data");
      if (data.isArray() && data.size() == 1 && data.get(0).has("embedding")) {
        JsonNode embedding = data.get(0).path("embedding");
        if (embedding.isArray()) actualDimension = embedding.size();
        if (data.get(0).path("model").isTextual())
          responseModel = data.get(0).path("model").asText();
      }
    } catch (Exception error) {
      return failed(testedAt, startedAt, "invalid_embedding_response", null, null);
    }
    if (actualDimension == null || actualDimension != EXPECTED_DIMENSION) {
      return failed(
          testedAt, startedAt, "invalid_embedding_response", actualDimension, responseModel);
    }
    return new ModelProviderProbeDto.Response(
        "success",
        elapsedMs(startedAt),
        testedAt,
        EXPECTED_DIMENSION,
        actualDimension,
        responseModel == null ? modelName : responseModel,
        null);
  }

  /** 失败响应：状态固定为 failed，可带真实维度与上游回报的模型名。 */
  private static ModelProviderProbeDto.Response failed(
      OffsetDateTime testedAt, long startedAt, String reason, Integer dimension, String model) {
    return new ModelProviderProbeDto.Response(
        "failed", elapsedMs(startedAt), testedAt, EXPECTED_DIMENSION, dimension, model, reason);
  }

  /** 已耗时毫秒；与 Python 一样向下取整且不为负。 */
  private static long elapsedMs(long startedAt) {
    return Math.max(0, (System.nanoTime() - startedAt) / 1_000_000L);
  }

  /** 请求体校验，复用创建入口的字段规则；失败按 422 返回。 */
  private static void validate(ModelProviderProbeDto.Request request) {
    List<Map<String, Object>> errors = new java.util.ArrayList<>();
    if (request.apiUrl() == null || request.apiUrl().isBlank()) {
      errors.add(detail("missing", "api_url", "Field required"));
    }
    if (request.modelName() == null || request.modelName().isBlank()) {
      errors.add(detail("missing", "model_name", "Field required"));
    }
    if (request.apiKey() == null || request.apiKey().strip().length() < 8) {
      errors.add(
          detail("string_too_short", "api_key", "api_key must contain at least 8 characters"));
    }
    if (!errors.isEmpty()) throw new ProviderCreateInput.Invalid(errors);
  }

  /** 单条 422 detail 项。 */
  private static Map<String, Object> detail(String type, String field, String message) {
    Map<String, Object> item = new java.util.LinkedHashMap<>();
    item.put("type", type);
    item.put("loc", List.of("body", field));
    item.put("msg", message);
    item.put("input", null);
    return item;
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
