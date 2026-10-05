/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelBindingWriteService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mathagent.backend.api.ModelBindingPurposeDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.persistence.ModelBindingWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 模型绑定的写路径，对照 Python {@code set_model_binding_enabled}。
 *
 * <p>停用只改 {@code is_enabled}，**不改 status 也不递增版本**：配置仍是该用途的生效版本， 向量与历史全部保留，可随时恢复。不改成 retired
 * 是因为「有题目但没有生效向量配置」时无法 安全激活任何新配置 —— 向量重建需要一个可切换的旧版本。
 */
@Service
public class ModelBindingWriteService {
  private static final ObjectMapper JSON = new ObjectMapper();

  private final ModelBindingWriteQueries writes;
  private final ModelBindingService bindings;

  /** 注入写路径与读投影。 */
  public ModelBindingWriteService(ModelBindingWriteQueries writes, ModelBindingService bindings) {
    this.writes = writes;
    this.bindings = bindings;
  }

  /** 停用或恢复当前生效的配置。 */
  @Transactional
  public ModelBindingPurposeDto.ModelBindingDto setEnabled(
      UUID bindingId, int expectedVersion, boolean enabled) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelBindingWriteQueries.BindingRow row = writes.lockBinding(bindingId);
    if (row == null) throw new BindingNotFound();
    if (row.configVersion() != expectedVersion)
      throw new BindingVersionConflict(row.configVersion());
    if (!"active".equals(row.status())) {
      throw new BindingNotActive(row.status());
    }
    writes.setEnabled(bindingId, enabled, identity.userId());
    Map<String, Object> change = new LinkedHashMap<>();
    change.put("old", row.enabled());
    change.put("new", enabled);
    writes.appendAudit(
        enabled ? "model_binding.enabled" : "model_binding.disabled",
        bindingId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(Map.of("is_enabled", change)),
        evidence(row));
    return bindings.project(bindingId);
  }

  /** 审计证据，对照 Python {@code _audit_evidence}：切题参数不含向量维度等字段。 */
  private static String evidence(ModelBindingWriteQueries.BindingRow row) {
    ObjectNode evidence = JSON.createObjectNode();
    evidence.put("purpose", row.purpose());
    evidence.put("provider_id", row.providerId().toString());
    evidence.put("model_name", row.modelName());
    evidence.put("duration_ms", 0);
    evidence.putNull("request_id");
    evidence.put("status", row.status());
    return evidence.toString();
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息。 */
  private static void requireAdmin(JwtIdentity.Identity identity) {
    if (!"admin".equals(identity.role())) throw new AdminRequired();
  }

  /** 非管理员访问管理员入口。 */
  public static final class AdminRequired extends RuntimeException {}

  /** 绑定不存在。 */
  public static final class BindingNotFound extends RuntimeException {}

  /** 版本不符：带出当前版本。 */
  public static final class BindingVersionConflict extends RuntimeException {
    private final int currentVersion;

    /** 记录加锁读到的当前版本。 */
    public BindingVersionConflict(int currentVersion) {
      this.currentVersion = currentVersion;
    }

    /** 当前版本，用于 details.current_version。 */
    public int currentVersion() {
      return currentVersion;
    }
  }

  /** 只有生效中的配置能停用或恢复；带出当前状态。 */
  public static final class BindingNotActive extends RuntimeException {
    private final String currentStatus;

    /** 记录加锁读到的当前状态。 */
    public BindingNotActive(String currentStatus) {
      this.currentStatus = currentStatus;
    }

    /** 当前状态，用于 details.current_status。 */
    public String currentStatus() {
      return currentStatus;
    }
  }

  /** 取当前请求身份；路由由 SecurityConfig 限定为已认证。 */
  private static JwtIdentity.Identity actor() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "admin");
  }
}
