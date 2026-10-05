/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelBindingController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ModelBindingService;
import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 模型绑定入口，对照 Python {@code app/api/settings.py}。
 *
 * <p>与模型提供方同样挂在 {@code /api/v1/settings} 下（settings router 的 prefix 是 {@code /settings}）。
 * 本切片只交列表读；管理员限制放在服务层，以便返回 403 {@code PERMISSION_DENIED} 而不是 Spring 的 {@code ACCESS_DENIED}。
 */
@RestController
@RequestMapping("/api/v1")
public class ModelBindingController {
  private final ModelBindingService bindings;

  /** 注入绑定服务。 */
  public ModelBindingController(ModelBindingService bindings) {
    this.bindings = bindings;
  }

  /** 按固定用途顺序返回绑定概览。 */
  @GetMapping("/settings/model-bindings")
  public List<ModelBindingPurposeDto> list() {
    return bindings.list();
  }
}
