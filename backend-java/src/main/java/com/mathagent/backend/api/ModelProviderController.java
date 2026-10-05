/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ModelProviderService;
import com.mathagent.backend.application.ModelProviderWriteService;
import jakarta.servlet.http.HttpServletRequest;
import java.util.List;
import java.util.Map;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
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

  /** 注入模型提供方读服务与写路径。 */
  public ModelProviderController(ModelProviderService providers, ModelProviderWriteService writes) {
    this.providers = providers;
    this.writes = writes;
  }

  /** 列出全部提供方；响应不含明文密钥。 */
  @GetMapping("/settings/model-providers")
  public List<ModelProviderDto> list() {
    return providers.list();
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
