/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ModelPriceService;
import com.mathagent.backend.application.ModelProviderModelsService;
import com.mathagent.backend.application.ModelProviderProbeService;
import com.mathagent.backend.application.ModelProviderService;
import com.mathagent.backend.application.ModelProviderWriteService;
import jakarta.servlet.http.HttpServletRequest;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 模型提供方入口，对照 Python {@code app/api/settings.py}。
 *
 * <p>Python 的 settings router 声明了 {@code prefix="/settings"}，再由 {@code main.py} 挂到 {@code /api/v1}，
 * 因此真实路径是 {@code /api/v1/settings/model-providers} —— 不是 {@code /api/v1/model-providers}。
 *
 * <p>本切片只交列表读。管理员限制放在服务层，以便返回与 Python 相同的 403 {@code PERMISSION_DENIED}（Spring 的角色匹配器会给出 {@code
 * ACCESS_DENIED}，那是另一套码）。
 */
@RestController
@RequestMapping("/api/v1")
public class ModelProviderController {
  private final ModelProviderService providers;
  private final ModelProviderWriteService writes;
  private final ModelProviderModelsService models;
  private final ModelPriceService prices;
  private final ModelProviderProbeService probe;

  /** 注入模型提供方读服务、写路径与探测服务。 */
  public ModelProviderController(
      ModelProviderService providers,
      ModelProviderWriteService writes,
      ModelProviderProbeService probe,
      ModelProviderModelsService models,
      ModelPriceService prices) {
    this.providers = providers;
    this.writes = writes;
    this.probe = probe;
    this.models = models;
    this.prices = prices;
  }

  /** 列出全部提供方；响应不含明文密钥。 */
  @GetMapping("/settings/model-providers")
  public List<ModelProviderDto> list() {
    return providers.list();
  }

  /**
   * 保存前试探测：用表单里的地址、密钥与模型名发一次真实请求，**不落库**。
   *
   * <p>探测失败以 {@code status=failed} 返回 200；只有请求体不合法（422）与地址被 SSRF 守卫 拒绝（400）才是错误响应。
   */
  @PostMapping("/settings/model-providers/probe")
  public ModelProviderProbeDto.Response probe(@RequestBody ModelProviderProbeDto.Request body) {
    return probe.probe(body);
  }

  /**
   * 保存前探测可用模型列表；可复用已保存的提供方配置，**不落库**。
   *
   * <p>换了地址就不复用密钥 —— 密钥只发往它原本绑定的地址。
   */
  @PostMapping("/settings/model-providers/discover-models")
  public ModelProviderModelsDto.Response discoverModels(@RequestBody Map<String, Object> body) {
    Object apiUrl = body.get("api_url");
    if (!(apiUrl instanceof String text) || text.isBlank()) {
      throw new RequestValidation("missing", "body", "api_url", "Field required", null, null);
    }
    Map<String, String> headers = new java.util.LinkedHashMap<>();
    if (body.get("headers") instanceof Map<?, ?> raw) {
      for (Map.Entry<?, ?> entry : raw.entrySet()) {
        headers.put(String.valueOf(entry.getKey()), String.valueOf(entry.getValue()));
      }
    }
    java.util.UUID providerId = null;
    if (body.get("provider_id") instanceof String id && !id.isBlank()) {
      providerId = UuidParameter.parse(id, "provider_id");
    }
    return models.discover(
        new ModelProviderModelsService.DiscoverRequest(
            text,
            body.get("api_key") instanceof String key ? key : null,
            body.get("api_style") instanceof String style ? style : null,
            headers,
            providerId));
  }

  /**
   * 用已保存服务商的密钥拉取上游模型清单；**密钥不出后端**。
   *
   * <p>发现是尽力而为的辅助能力：失败只回报 {@code status=failed} 与原因，界面仍允许手工填写模型名。
   */
  @GetMapping("/settings/model-providers/{provider_id}/models")
  public ModelProviderModelsDto.Response listModels(
      @PathVariable("provider_id") String providerId) {
    return models.listModels(UuidParameter.parse(providerId, "provider_id"));
  }

  /**
   * 更新提供方配置，用 {@code version} 做乐观锁。
   *
   * <p>换钥时会先用新密钥探测；**探测失败不覆盖有效配置**，只记录失败事实并以 422 告知。
   */
  @PatchMapping("/settings/model-providers/{provider_id}")
  public ModelProviderDto update(
      @PathVariable("provider_id") String providerId, @RequestBody Map<String, Object> body) {
    return writes.update(UuidParameter.parse(providerId, "provider_id"), body);
  }

  /**
   * 更新模型单价，并按需为未定价的历史调用补算费用。
   *
   * <p>两个价格必须同空同非空；改价**不改写已计价的历史**。
   */
  @PutMapping("/settings/model-prices/{provider_model_id}")
  public ModelPriceDto updatePrice(
      @PathVariable("provider_model_id") String providerModelId,
      @RequestBody Map<String, Object> body) {
    ModelPriceService.Result result =
        prices.updatePrice(UuidParameter.parse(providerModelId, "provider_model_id"), body);
    return new ModelPriceDto(
        result.providerModelId(),
        result.providerId(),
        result.model(),
        result.inputPrice(),
        result.outputPrice(),
        result.priceUpdatedAt(),
        result.backfilled());
  }

  /**
   * 新建提供方。
   *
   * <p>校验失败按 FastAPI 的 422 字段级形状返回；出站地址被 SSRF 守卫拒绝则是 400 {@code VALIDATION_ERROR} —— 两条路径的码不同，不能合并。
   */
  @PostMapping("/settings/model-providers")
  public ResponseEntity<ModelProviderDto> create(@RequestBody Map<String, Object> body) {
    return ResponseEntity.status(HttpStatus.CREATED).body(writes.create(body));
  }

  /**
   * 测试提供方连通性并记录结果；请求体只带 {@code version}。
   *
   * <p>provider 级测试没有固定口径：按该提供方真实关联的绑定选择探测方式（有向量绑定测 {@code /embeddings}，只有切题绑定测 {@code
   * /chat/completions}，完全没有绑定时退到 {@code /models}），响应的 {@code probe_kind} 说明这次到底测了什么。
   */
  @PostMapping("/settings/model-providers/{provider_id}/test")
  public ModelProviderTestDto test(
      @PathVariable("provider_id") String providerId, @RequestBody Map<String, Object> body) {
    return writes.testProvider(
        UuidParameter.parse(providerId, "provider_id"),
        requiredVersion(body),
        optionalModelName(body));
  }

  /**
   * 停用提供方；请求体只带 {@code version}。受保护绑定在用则 409。
   *
   * <p>停用不要求能解密密钥：历史密钥可能已轮换或主密钥暂时不可用，此时仍允许停用并保留原密文。
   */
  @PostMapping("/settings/model-providers/{provider_id}/disable")
  public ModelProviderDto disable(
      @PathVariable("provider_id") String providerId, @RequestBody Map<String, Object> body) {
    return writes.disable(UuidParameter.parse(providerId, "provider_id"), requiredVersion(body));
  }

  /** 请求体里的 {@code version}：必填且 ≥1，与 Python 的 {@code ModelProviderVersionRequest} 一致。 */
  private static int requiredVersion(Map<String, Object> body) {
    Object raw = body.get("version");
    if (raw == null) {
      throw new RequestValidation("missing", "body", "version", "Field required", null, null);
    }
    if (!(raw instanceof Integer) && !(raw instanceof Long)) {
      throw new RequestValidation(
          "int_type", "body", "version", "Input should be a valid integer", raw, null);
    }
    int version = ((Number) raw).intValue();
    if (version < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "body",
          "version",
          "Input should be greater than or equal to 1",
          raw,
          Map.of("ge", 1));
    }
    return version;
  }

  /** 请求体里的可选 {@code model_name}：非空时去空白、不得只剩空白且长度不超过 256。 */
  private static String optionalModelName(Map<String, Object> body) {
    if (!body.containsKey("model_name") || body.get("model_name") == null) return null;
    Object raw = body.get("model_name");
    if (!(raw instanceof String text)) {
      throw new RequestValidation(
          "string_type", "body", "model_name", "Input should be a valid string", raw, null);
    }
    String trimmed = text.strip();
    if (trimmed.isEmpty()) {
      throw new RequestValidation(
          "value_error", "body", "model_name", "model_name must not be empty", raw, null);
    }
    if (trimmed.length() > 256) {
      throw new RequestValidation(
          "string_too_long",
          "body",
          "model_name",
          "String should have at most 256 characters",
          raw,
          Map.of("max_length", 256));
    }
    return trimmed;
  }

  /**
   * 删除提供方，需带 {@code version} 做并发校验。
   *
   * <p>{@code version} 是必填查询参数，与 Python 的 {@code Query(ge=1)} 一致：缺失与非整数都按 FastAPI 的 422 detail
   * 形状返回。
   */
  @DeleteMapping("/settings/model-providers/{provider_id}")
  public ResponseEntity<Void> delete(
      @PathVariable("provider_id") String providerId, HttpServletRequest request) {
    String raw = QueryParameters.last(request, "version");
    if (raw == null) {
      throw new RequestValidation("missing", "query", "version", "Field required", null, null);
    }
    int version = QueryParameters.integer("version", raw);
    if (version < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "query",
          "version",
          "Input should be greater than or equal to 1",
          raw,
          Map.of("ge", 1));
    }
    writes.delete(UuidParameter.parse(providerId, "provider_id"), version);
    return ResponseEntity.noContent().build();
  }
}
