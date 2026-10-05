/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelProviderWriteService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ModelProviderDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.persistence.ModelProviderWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import com.mathagent.backend.security.ModelSecretCipher;
import java.nio.charset.StandardCharsets;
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
  /** 受保护的绑定状态：这些状态在用该提供方时不允许停用。 */
  private static final List<String> PROTECTED_STATUSES =
      List.of("active", "ready", "testing", "rebuilding", "switching");

  private static final ObjectMapper JSON = new ObjectMapper();

  private final ModelProviderWriteQueries writes;
  private final ModelProviderService providers;
  private final ModelSecretCipher secrets;

  /** 注入写路径、读投影与密钥解密（后者用于停用时顺带轮换）。 */
  public ModelProviderWriteService(
      ModelProviderWriteQueries writes, ModelProviderService providers, ModelSecretCipher secrets) {
    this.writes = writes;
    this.providers = providers;
    this.secrets = secrets;
  }

  /** 删除提供方；启用中或仍被绑定引用时拒绝。 */
  @Transactional
  public void delete(UUID providerId, int expectedVersion) {
    requireAdmin(actor());
    ModelProviderWriteQueries.ProviderRow row = writes.lockProvider(providerId);
    if (row == null) throw new ProviderNotFound();
    if (row.version() != expectedVersion) throw new ProviderVersionConflict(row.version());
    if (row.enabled()) {
      throw new ProviderDeleteBlocked("Model provider must be disabled before deletion", null);
    }
    List<String> purposes = writes.bindingPurposes(providerId, null);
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

  /**
   * 停用提供方：受保护绑定在用则拒绝；可用时顺便轮换密钥并写 revision 与审计。
   *
   * <p>停用**不要求能解密**：历史密钥可能已轮换或主密钥暂时不可用，此时仍应允许管理员停用， 原密文原样保留，等加密配置修复后再轮换。这与「解不开就拒绝」的读路径不同，是刻意的。
   */
  @Transactional
  public ModelProviderDto disable(UUID providerId, int expectedVersion) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelProviderWriteQueries.ProviderRow row = writes.lockProvider(providerId);
    if (row == null) throw new ProviderNotFound();
    if (row.version() != expectedVersion) throw new ProviderVersionConflict(row.version());
    List<String> affected = writes.bindingPurposes(providerId, PROTECTED_STATUSES);
    if (!affected.isEmpty()) {
      throw new ProviderDeleteBlocked(
          "Model provider is used by protected bindings", Map.of("affected_purposes", affected));
    }
    ModelSecretCipher.DecryptedSecret decrypted = decryptOrNull(row.apiKeyCiphertext());
    boolean needsRotation = decrypted != null && decrypted.needsRotation();
    if (row.enabled() || needsRotation) {
      Map<String, Object> oldValues = auditableValues(row);
      writes.disable(providerId, identity.userId());
      byte[] apiKeyCiphertext = row.apiKeyCiphertext();
      if (needsRotation) {
        // 能解开才轮换：用当前密钥重写本行与全部历史 revision 的密文。
        apiKeyCiphertext = secrets.encrypt(new String(decrypted.bytes(), StandardCharsets.UTF_8));
        writes.rewrapSecret(providerId, apiKeyCiphertext);
        rewrapRevisions(providerId);
      }
      Map<String, Object> newValues = auditableValues(row);
      newValues.put("enabled", false);
      Map<String, Object> changes = new LinkedHashMap<>(AuditChanges.diff(oldValues, newValues));
      if (needsRotation) {
        changes.put("key_reencrypted", true);
        changes.put("key_mask", row.apiKeyMask());
      }
      ModelProviderDto projected = providers.project(providerId);
      writes.insertRevision(
          providerId,
          row.version() + 1,
          row.providerType(),
          row.apiBaseUrl(),
          row.apiStyle(),
          row.headersCiphertext(),
          modelConfigsJson(projected),
          apiKeyCiphertext,
          row.apiKeyMask(),
          identity.userId());
      writes.appendAudit(
          "model_provider.disabled",
          providerId,
          identity.userId(),
          identity.role(),
          AuditChanges.encode(changes));
      return projected;
    }
    return providers.project(providerId);
  }

  /** 解密失败按「拿不到明文」处理，不阻断停用。 */
  private ModelSecretCipher.DecryptedSecret decryptOrNull(byte[] ciphertext) {
    try {
      return secrets.decryptWithRotation(ciphertext);
    } catch (ModelSecretCipher.ConfigurationError | ModelSecretCipher.DecryptionError error) {
      return null;
    }
  }

  /** 历史 revision 的轮换：任何一条失效都不能阻断停用，保留原密文待后续修复。 */
  private void rewrapRevisions(UUID providerId) {
    for (Object[] entry : writes.revisionSecrets(providerId)) {
      ModelSecretCipher.DecryptedSecret secret = decryptOrNull((byte[]) entry[1]);
      if (secret == null || !secret.needsRotation()) continue;
      writes.rewrapRevisionSecret(
          (UUID) entry[0], secrets.encrypt(new String(secret.bytes(), StandardCharsets.UTF_8)));
    }
  }

  /** revision 快照里的模型配置：与 Python 一致，存的是**响应形态**的模型（含格式化后的价格）。 */
  private static String modelConfigsJson(ModelProviderDto projected) {
    try {
      return JSON.writeValueAsString(projected.models());
    } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
      throw new IllegalStateException("model configs are not serializable", error);
    }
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
  private static void requireAdmin(JwtIdentity.Identity identity) {
    if (!"admin".equals(identity.role())) throw new AdminRequired();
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
