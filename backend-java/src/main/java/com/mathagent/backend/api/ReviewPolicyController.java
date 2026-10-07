/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ReviewPolicyController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ReviewPolicyService;
import java.util.Map;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 全局审核策略入口，对照 Python {@code app/api/settings.py} 的三个管理员路由。
 *
 * <p>三个路由都要求管理员：权限判定放在服务层，以便返回与 Python 相同的 403 {@code PERMISSION_DENIED} （Spring 的角色匹配器会给出 {@code
 * ACCESS_DENIED}，那是另一套码）。
 */
@RestController
@RequestMapping("/api/v1")
public class ReviewPolicyController {
  private final ReviewPolicyService policies;

  /** 注入审核策略服务。 */
  public ReviewPolicyController(ReviewPolicyService policies) {
    this.policies = policies;
  }

  /** 读取当前策略；不存在时惰性创建默认版本，因此不是只读事务。 */
  @GetMapping("/settings/review-policy")
  public ReviewPolicyDto get() {
    return policies.getOrCreate();
  }

  /** 按请求内容创建新版本。 */
  @PutMapping("/settings/review-policy")
  public ReviewPolicyDto put(@RequestBody Map<String, Object> body) {
    return policies.update(body);
  }

  /** 按 version 校验后把策略恢复为默认值。 */
  @PostMapping("/settings/review-policy/restore-defaults")
  public ReviewPolicyDto restoreDefaults(@RequestBody Map<String, Object> body) {
    return policies.restoreDefaults(body);
  }
}
