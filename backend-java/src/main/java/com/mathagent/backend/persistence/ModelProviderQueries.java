/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/ModelProviderQueries.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.EntityManager;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Repository;

/** 模型提供方与其模型的只读查询，对照 Python {@code list_model_providers} 与 {@code _provider_model_rows}。 */
@Repository
public class ModelProviderQueries {
  private final EntityManager em;

  /** 注入 JPA EntityManager；语句都在调用方事务内执行。 */
  public ModelProviderQueries(EntityManager em) {
    this.em = em;
  }

  /** 全部提供方，按 {@code (created_at, id)} 升序 —— 与 Python 的排序键一致。 */
  public List<ModelProviderEntity> providers() {
    return em.createQuery(
            "SELECT p FROM ModelProviderEntity p ORDER BY p.createdAt, p.id",
            ModelProviderEntity.class)
        .getResultList();
  }

  /**
   * 清空持久化上下文。
   *
   * <p>写路径用原生 UPDATE 改行，之后再用 {@code em.find} 读回会命中**一级缓存里的旧实体** ——
   * 表现是响应体里还是改之前的值（`ReviewQueries.freshCandidate` 修的是同一类问题）。
   */
  public void clear() {
    em.clear();
  }

  /** 单个提供方；不存在返回 null。 */
  public ModelProviderEntity provider(UUID providerId) {
    return em.find(ModelProviderEntity.class, providerId);
  }

  /** 单个提供方的模型，按 {@code (created_at, id)} 升序 —— 与 Python 的排序键一致。 */
  public List<ModelProviderModelEntity> modelsOfProvider(UUID providerId) {
    return em.createQuery(
            "SELECT m FROM ModelProviderModelEntity m WHERE m.providerId = :providerId"
                + " ORDER BY m.createdAt, m.id",
            ModelProviderModelEntity.class)
        .setParameter("providerId", providerId)
        .getResultList();
  }

  /**
   * 全部提供方模型，按提供方分组。
   *
   * <p>Python 逐个提供方查一次（{@code _provider_model_rows}），这里改成一次查全量再分组：排序键 取 {@code (provider_id,
   * created_at, id)}，组内顺序与 Python 的 {@code (created_at, id)} 相同，因此结果等价而 不产生 N+1。
   */
  public Map<UUID, List<ModelProviderModelEntity>> modelsByProvider() {
    List<ModelProviderModelEntity> rows =
        em.createQuery(
                "SELECT m FROM ModelProviderModelEntity m ORDER BY m.providerId, m.createdAt, m.id",
                ModelProviderModelEntity.class)
            .getResultList();
    Map<UUID, List<ModelProviderModelEntity>> grouped = new LinkedHashMap<>();
    for (ModelProviderModelEntity row : rows) {
      grouped.computeIfAbsent(row.getProviderId(), key -> new ArrayList<>()).add(row);
    }
    return grouped;
  }
}
