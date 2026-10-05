/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelProviderWriteService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.persistence.ModelProviderWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 模型提供方的写路径，对照 Python {@code delete_model_provider} 与 {@code _get_provider_for_update}。
 *
 * <p>三道门都必须在行锁内判定，且顺序固定：不存在 → 版本不符 → 启用中 → 仍被绑定引用。 「启用中」与「有绑定」都回 {@code VERSION_CONFLICT}，但消息不同 ——
 * 前端据此区分该先停用还是先解绑。
 */
@Service
public class ModelProviderWriteService {
  private final ModelProviderWriteQueries writes;

  /** 注入写路径。 */
  public ModelProviderWriteService(ModelProviderWriteQueries writes) {
    this.writes = writes;
  }

  /** 删除提供方；启用中或仍被绑定引用时拒绝。 */
  @Transactional
  public void delete(UUID providerId, int expectedVersion) {
    requireAdmin();
    ModelProviderWriteQueries.ProviderRow row = writes.lockProvider(providerId);
    if (row == null) throw new ProviderNotFound();
    if (row.version() != expectedVersion) throw new ProviderVersionConflict(row.version());
    if (row.enabled()) {
      throw new ProviderDeleteBlocked("Model provider must be disabled before deletion", null);
    }
    List<String> purposes = writes.bindingPurposes(providerId);
    if (!purposes.isEmpty()) {
      throw new ProviderDeleteBlocked(
          "Model provider still has model bindings", Map.of("affected_purposes", purposes));
    }
    // 审计在删除之后写：changes 是「删除前的值 → 空」，与 Python 的 build_changes(old, {}) 同形。
    Map<String, Object> changes =
        new LinkedHashMap<>(AuditChanges.diff(auditableValues(row), Map.of()));
    changes.put("key_mask", row.apiKeyMask());
    writes.deleteProvider(providerId);
    writes.appendAudit(
        "model_provider.deleted",
        providerId,
        actor().userId(),
        actor().role(),
        AuditChanges.encode(changes));
  }

  /** 审计里记录的可读字段，对照 Python {@code _auditable_values}；密钥只记掩码。 */
  private static Map<String, Object> auditableValues(ModelProviderWriteQueries.ProviderRow row) {
    Map<String, Object> values = new LinkedHashMap<>();
    values.put("name", row.displayName());
    values.put("provider_type", row.providerType());
    values.put("api_url", row.apiBaseUrl());
    values.put("api_style", row.apiStyle());
    values.put("enabled", row.enabled());
    values.put("connection_status", row.connectionStatus());
    return values;
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息，由 {@code ApiErrors} 翻译成 403。 */
  private static void requireAdmin() {
    if (!"admin".equals(actor().role())) throw new AdminRequired();
  }

  /** 非管理员访问管理员入口。 */
  public static final class AdminRequired extends RuntimeException {}

  /** 提供方不存在：与 Python 的 {@code RESOURCE_NOT_FOUND} 同码同消息。 */
  public static final class ProviderNotFound extends RuntimeException {}

  /** 版本不符：带出当前版本供前端刷新，与 Python 的 details 同形。 */
  public static final class ProviderVersionConflict extends RuntimeException {
    private final int currentVersion;

    /** 记录加锁读到的当前版本。 */
    public ProviderVersionConflict(int currentVersion) {
      this.currentVersion = currentVersion;
    }

    /** 当前版本，用于 details.current_version。 */
    public int currentVersion() {
      return currentVersion;
    }
  }

  /** 删除被业务状态挡住：启用中或仍被绑定引用。 */
  public static final class ProviderDeleteBlocked extends RuntimeException {
    private final Map<String, Object> details;

    /** 记录与 Python 一致的消息与可选 details。 */
    public ProviderDeleteBlocked(String message, Map<String, Object> details) {
      super(message);
      this.details = details;
    }

    /** 可空；仅「仍被绑定引用」时带 affected_purposes。 */
    public Map<String, Object> details() {
      return details;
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
