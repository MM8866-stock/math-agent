/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelPriceService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.domain.MicrosPrice;
import com.mathagent.backend.security.JwtIdentity;
import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 模型单价的读写，对照 Python {@code update_model_price} 与 {@code usage_accounting}。
 *
 * <p>改价**不改写已计价的历史**：返填只补「此前未定价、且输入输出 token 都已知」的调用， 已有费用与 token 一律不动。这样改价不会让历史账目变形。
 */
@Service
public class ModelPriceService {
  /** 返填分批大小，与 Python 的 {@code BACKFILL_BATCH_SIZE} 一致。 */
  private static final int BACKFILL_BATCH_SIZE = 1000;

  private final EntityManager em;

  /** 注入 JPA EntityManager；语句都在调用方事务内执行。 */
  public ModelPriceService(EntityManager em) {
    this.em = em;
  }

  /** 改价结果。 */
  public record Result(
      UUID providerModelId,
      UUID providerId,
      String model,
      String inputPrice,
      String outputPrice,
      OffsetDateTime priceUpdatedAt,
      int backfilled) {}

  /**
   * 更新模型单价，并按需为未定价的历史调用补算费用。
   *
   * <p>两个价格必须同空同非空 —— 只给一个是矛盾的定价状态，按 400 拒绝。
   */
  @Transactional
  public Result updatePrice(UUID providerModelId, Map<String, Object> body) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelRow row = modelRow(providerModelId);
    if (row == null) throw new PriceTargetNotFound();
    Integer inputMicros = price(body.get("input_price"));
    Integer outputMicros = price(body.get("output_price"));
    if ((inputMicros == null) != (outputMicros == null)) throw new PricesMustBePaired();
    String oldInput = MicrosPrice.format(row.inputMicros());
    String oldOutput = MicrosPrice.format(row.outputMicros());
    OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
    applyPrice(providerModelId, inputMicros, outputMicros, now);
    Map<String, Object> changes = new LinkedHashMap<>();
    changes.put("input_price", change(oldInput, MicrosPrice.format(inputMicros)));
    changes.put("output_price", change(oldOutput, MicrosPrice.format(outputMicros)));
    appendAudit(row.providerId(), identity, AuditChanges.encode(changes));
    int backfilled = 0;
    if (truthy(body.get("backfill_unpriced")) && inputMicros != null) {
      backfilled = backfill(row, inputMicros, outputMicros);
    }
    return new Result(
        providerModelId,
        row.providerId(),
        row.modelId(),
        MicrosPrice.format(inputMicros),
        MicrosPrice.format(outputMicros),
        now,
        backfilled);
  }

  /** 审计里的 old/new 对。 */
  private static Map<String, Object> change(String oldValue, String newValue) {
    Map<String, Object> change = new LinkedHashMap<>();
    change.put("old", oldValue);
    change.put("new", newValue);
    return change;
  }

  /**
   * 分批给未定价的历史调用补算费用，返回补算条数。
   *
   * <p>只处理 {@code cost_micros IS NULL} 且输入输出 token 都已知的行；费用向上取整到微元， 与 Python 的 {@code
   * _cost_expression} 同式。
   */
  private int backfill(ModelRow row, int inputMicros, int outputMicros) {
    int backfilled = 0;
    while (true) {
      Query select =
          em.createNativeQuery(
              "SELECT attempt_id FROM model_call_attempts WHERE provider_id = :providerId"
                  + " AND model = :model AND cost_micros IS NULL AND input_tokens IS NOT NULL"
                  + " AND output_tokens IS NOT NULL ORDER BY created_at, attempt_id LIMIT "
                  + BACKFILL_BATCH_SIZE);
      select.setParameter("providerId", row.providerId());
      select.setParameter("model", row.modelId());
      List<?> ids = select.getResultList();
      if (ids.isEmpty()) return backfilled;
      StringBuilder markers = new StringBuilder();
      for (int index = 0; index < ids.size(); index++) {
        if (index > 0) markers.append(',');
        markers.append(":attempt").append(index);
      }
      Query update =
          em.createNativeQuery(
              "UPDATE model_call_attempts SET cost_micros = (input_tokens * :inputMicros"
                  + " + output_tokens * :outputMicros + 999999) / 1000000 WHERE attempt_id IN ("
                  + markers
                  + ")");
      update.setParameter("inputMicros", inputMicros);
      update.setParameter("outputMicros", outputMicros);
      for (int index = 0; index < ids.size(); index++) {
        update.setParameter("attempt" + index, ids.get(index));
      }
      backfilled += update.executeUpdate();
    }
  }

  /** 模型条目投影。 */
  private record ModelRow(
      UUID id, UUID providerId, String modelId, Integer inputMicros, Integer outputMicros) {}

  /** 读模型条目；不存在返回 null。 */
  private ModelRow modelRow(UUID providerModelId) {
    Query query =
        em.createNativeQuery(
            "SELECT id, provider_id, model_id, input_price_per_mtok_micros,"
                + " output_price_per_mtok_micros FROM model_provider_models WHERE id = :id");
    query.setParameter("id", providerModelId);
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    return new ModelRow(
        (UUID) row[0],
        (UUID) row[1],
        (String) row[2],
        row[3] == null ? null : ((Number) row[3]).intValue(),
        row[4] == null ? null : ((Number) row[4]).intValue());
  }

  /** 写回单价与改价时间。 */
  private void applyPrice(
      UUID providerModelId, Integer inputMicros, Integer outputMicros, OffsetDateTime now) {
    Query query =
        em.createNativeQuery(
            "UPDATE model_provider_models SET input_price_per_mtok_micros = :inputMicros,"
                + " output_price_per_mtok_micros = :outputMicros, price_updated_at = :now"
                + " WHERE id = :id");
    query.setParameter("id", providerModelId);
    query.setParameter("inputMicros", inputMicros);
    query.setParameter("outputMicros", outputMicros);
    query.setParameter("now", java.sql.Timestamp.from(now.toInstant()));
    query.executeUpdate();
  }

  /** 追加改价审计；实体是提供方而不是模型条目，与 Python 一致。 */
  private void appendAudit(UUID providerId, JwtIdentity.Identity identity, String changesJson) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, changes) VALUES (gen_random_uuid(), 'model_provider', :entityId,"
                + " 'model_provider.price_updated', :actorId, :actorRole, CAST(:changes AS jsonb))");
    query.setParameter("entityId", providerId);
    query.setParameter("actorId", identity.userId());
    query.setParameter("actorRole", identity.role());
    query.setParameter("changes", changesJson);
    query.executeUpdate();
  }

  /** 单价字符串转微元；null 表示未定价，非法按 422 拒绝。 */
  private static Integer price(Object raw) {
    if (raw == null) return null;
    if (!(raw instanceof String text)) {
      throw new ModelProviderWriteService.UpdateRejected("price must be a decimal string");
    }
    try {
      return MicrosPrice.parse(text);
    } catch (MicrosPrice.InvalidPrice error) {
      throw new ModelProviderWriteService.UpdateRejected("price is invalid");
    }
  }

  /** Python 的真值判定：缺失或 null 取默认 true，显式 false 才关。 */
  private static boolean truthy(Object raw) {
    if (raw == null) return true;
    if (raw instanceof Boolean value) return value;
    if (raw instanceof Number number) return number.doubleValue() != 0.0;
    return true;
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息。 */
  private static void requireAdmin(JwtIdentity.Identity identity) {
    if (!"admin".equals(identity.role())) throw new ModelProviderWriteService.AdminRequired();
  }

  /** 改价目标不存在。 */
  public static final class PriceTargetNotFound extends RuntimeException {}

  /** 两个价格必须同空同非空。 */
  public static final class PricesMustBePaired extends RuntimeException {}

  /** 取当前请求身份；路由由 SecurityConfig 限定为已认证。 */
  private static JwtIdentity.Identity actor() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "admin");
  }
}
