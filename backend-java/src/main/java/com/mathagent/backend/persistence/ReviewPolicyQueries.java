/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ReviewPolicyQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import jakarta.persistence.Query;
import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/**
 * 审核策略的写路径 SQL，对照 Python {@code app/services/settings/review_policy.py}。
 *
 * <p>策略是版本化快照：每次更新都退休当前行、插入新行，绝不原地修改，也不删除历史。行锁用原生语句， 因为读投影不承担写入。
 */
@Repository
public class ReviewPolicyQueries {
  /** 与 Python {@code _POLICY_LOCK_KEY} 一致的 advisory 锁键（ASCII "review"）。 */
  private static final long POLICY_LOCK_KEY = 0x726576696577L;

  /** 六个策略字段的列名，顺序与 Python {@code ReviewPolicyValues} 一致。 */
  public static final List<String> FIELDS =
      List.of(
          "auto_approve_enabled",
          "auto_approve_min_confidence",
          "provisional_min_confidence",
          "random_sample_rate",
          "similar_candidate_threshold",
          "auto_duplicate_threshold");

  /** 当前策略行的快照；布尔与五个 numeric 阈值都是原始值。 */
  public record Current(
      UUID id, int version, boolean autoApproveEnabled, List<BigDecimal> ratios) {}

  private final EntityManager em;

  /** 注入 JPA EntityManager；所有语句都在调用方事务内执行。 */
  public ReviewPolicyQueries(EntityManager em) {
    this.em = em;
  }

  /** 取策略级 advisory 事务锁，与 Python 共用同一把锁，不按语言另建。 */
  public void lockScope() {
    em.createNativeQuery("SELECT pg_advisory_xact_lock(:key)")
        .setParameter("key", POLICY_LOCK_KEY)
        .getSingleResult();
  }

  /** 锁住当前策略行；没有 current 时返回 null。 */
  public Current lockCurrent() {
    return selectCurrent(true);
  }

  /** 读取当前策略行，不加锁。 */
  public Current current() {
    return selectCurrent(false);
  }

  private Current selectCurrent(boolean forUpdate) {
    Query query =
        em.createNativeQuery(
            "SELECT id, version, auto_approve_enabled, auto_approve_min_confidence,"
                + " provisional_min_confidence, random_sample_rate, similar_candidate_threshold,"
                + " auto_duplicate_threshold FROM review_policies WHERE is_current"
                + (forUpdate ? " FOR UPDATE" : ""));
    List<?> rows = query.getResultList();
    if (rows.isEmpty()) return null;
    Object[] row = (Object[]) rows.get(0);
    List<BigDecimal> ratios = new ArrayList<>();
    for (int index = 3; index <= 7; index++) ratios.add((BigDecimal) row[index]);
    return new Current((UUID) row[0], ((Number) row[1]).intValue(), (Boolean) row[2], ratios);
  }

  /** 退休当前行：is_current 置假并写 retired_at；历史行保留。 */
  public void retire(UUID id) {
    Query query =
        em.createNativeQuery(
            "UPDATE review_policies SET is_current = false, retired_at = now() WHERE id = :id");
    query.setParameter("id", id);
    query.executeUpdate();
  }

  /** 插入新版本策略行并返回其 id。 */
  public UUID insert(
      int version, boolean autoApproveEnabled, List<BigDecimal> ratios, UUID createdBy) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO review_policies (id, version, auto_approve_enabled,"
                + " auto_approve_min_confidence, provisional_min_confidence, random_sample_rate,"
                + " similar_candidate_threshold, auto_duplicate_threshold, is_current, created_by)"
                + " VALUES (gen_random_uuid(), :version, :enabled, :r0, :r1, :r2, :r3, :r4, true,"
                + " :createdBy) RETURNING id");
    query.setParameter("version", version);
    query.setParameter("enabled", autoApproveEnabled);
    for (int index = 0; index < 5; index++) query.setParameter("r" + index, ratios.get(index));
    query.setParameter("createdBy", createdBy);
    return (UUID) query.getSingleResult();
  }

  /** 追加一条策略审计事件；changes 由调用方按 Python 的 build_changes 形状给出。 */
  public void appendAudit(
      UUID policyId,
      String action,
      UUID actorUserId,
      String actorRole,
      String changesJson,
      int version) {
    Query query =
        em.createNativeQuery(
            "INSERT INTO audit_events (id, entity_type, entity_id, action, actor_user_id,"
                + " actor_role, changes, review_policy_version) VALUES (gen_random_uuid(),"
                + " 'review_policy', :policyId, :action, :actorUserId, :actorRole,"
                + " CAST(:changes AS jsonb), :version)");
    query.setParameter("policyId", policyId);
    query.setParameter("action", action);
    query.setParameter("actorUserId", actorUserId);
    query.setParameter("actorRole", actorRole);
    query.setParameter("changes", changesJson);
    query.setParameter("version", version);
    query.executeUpdate();
  }

  /** 策略行的可读投影，用于响应与测试读回。 */
  public List<Object[]> rows() {
    Query query =
        em.createNativeQuery(
            "SELECT id, version, is_current, auto_approve_enabled, auto_approve_min_confidence,"
                + " provisional_min_confidence, random_sample_rate, similar_candidate_threshold,"
                + " auto_duplicate_threshold FROM review_policies ORDER BY version");
    List<Object[]> rows = new ArrayList<>();
    for (Object raw : query.getResultList()) rows.add((Object[]) raw);
    return rows;
  }
}
