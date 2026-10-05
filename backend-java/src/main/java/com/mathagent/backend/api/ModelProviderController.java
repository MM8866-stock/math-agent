/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ModelProviderController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ModelProviderService;
import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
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

  /** 注入模型提供方服务。 */
  public ModelProviderController(ModelProviderService providers) {
    this.providers = providers;
  }

  /** 列出全部提供方；响应不含明文密钥。 */
  @GetMapping("/settings/model-providers")
  public List<ModelProviderDto> list() {
    return providers.list();
  }
}
