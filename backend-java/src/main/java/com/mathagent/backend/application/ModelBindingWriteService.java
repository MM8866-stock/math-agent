/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelBindingWriteService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mathagent.backend.api.ModelBindingPurposeDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.domain.BindingParameters;
import com.mathagent.backend.persistence.ModelBindingWriteQueries;
import com.mathagent.backend.persistence.ModelProviderModelEntity;
import com.mathagent.backend.persistence.ModelProviderWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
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
  private final ModelProviderWriteQueries providerWrites;

  /** 注入绑定写路径、读投影与提供方写查询（建草稿要锁提供方行）。 */
  public ModelBindingWriteService(
      ModelBindingWriteQueries writes,
      ModelBindingService bindings,
      ModelProviderWriteQueries providerWrites) {
    this.writes = writes;
    this.bindings = bindings;
    this.providerWrites = providerWrites;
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

  /** 启用对话补全绑定的结果：绑定 id 与本次退休掉的旧版本 id（没有则 null）。 */
  public record Activation(UUID bindingId, UUID retiredBindingId) {}

  /**
   * 启用入口的分派，对照 Python {@code activate_model_binding} 的 {@code CHAT_PURPOSES} 判断。
   *
   * <p>先做管理员判定（Python 的 {@code require_admin} 依赖在函数体之前运行，非管理员对任何绑定都先回 403，向量也一样），再按用途分流：对话补全走
   * {@link #activateChatBinding}；向量用途需要先建向量重建任务， 属于本轮范围外未完成工作，**显式拒绝**而不是假装成功。未命中的 id 由对话分支的加锁读统一回
   * 404。
   */
  @Transactional
  public Activation activate(UUID bindingId, int expectedVersion) {
    requireAdmin(actor());
    if (BindingParameters.QUESTION_EMBEDDING_PURPOSE.equals(writes.purposeOf(bindingId))) {
      throw new EmbeddingActivationNotImplemented();
    }
    return activateChatBinding(bindingId, expectedVersion);
  }

  /**
   * 启用对话补全用途的绑定，对照 Python {@code activate_chat_binding}。
   *
   * <p>只处理**对话补全用途**（切题与三个裁剪用途）：原子地退休同用途的旧 active、把新版本置为 active 并写生效时刻与审计。**不实现向量用途** ——
   * 向量启用要等向量重建完成，不是这条同步路径能 承担的，遇到非对话用途按用途不符拒绝，不假装成功。
   *
   * <p>判定顺序照搬 Python：先锁目标行 → 不存在 → 用途不符 → 版本不符 → 状态不是 ready → 再找旧 active。 每一步都带不同的
   * details，前端据此区分「改版本」「先测试」还是「用途不对」。
   */
  @Transactional
  public Activation activateChatBinding(UUID bindingId, int expectedVersion) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelBindingWriteQueries.BindingRow row = writes.lockBinding(bindingId);
    if (row == null) throw new BindingNotFound();
    if (!BindingParameters.CHAT_PURPOSES.contains(row.purpose())) {
      throw new BindingPurposeMismatch(row.purpose());
    }
    if (row.configVersion() != expectedVersion)
      throw new BindingVersionConflict(row.configVersion());
    if (!"ready".equals(row.status())) throw new BindingNotReady(row.status());

    ModelBindingWriteQueries.BindingRow previous =
        writes.lockActiveBinding(row.purpose(), bindingId);
    UUID retiredId = null;
    if (previous != null) {
      writes.retireBinding(previous.id(), identity.userId());
      retiredId = previous.id();
    }
    writes.activateBinding(bindingId, identity.userId());

    Map<String, Object> statusChange = new LinkedHashMap<>();
    statusChange.put("old", "ready");
    statusChange.put("new", "active");
    writes.appendAudit(
        "model_binding.activated",
        bindingId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(Map.of("status", statusChange)),
        activationEvidence(row, retiredId));
    return new Activation(bindingId, retiredId);
  }

  /** 裁剪用途的咨询锁键，与 Python {@code _CHAT_VERSION_LOCKS} 逐值一致。 */
  private static final Map<String, Long> CHAT_VERSION_LOCKS =
      Map.of(
          "question_split", 6_210_024_002L,
          "question_layout", 6_210_024_003L,
          "question_extract_vision", 6_210_024_004L,
          "question_extract_text", 6_210_024_005L,
          "question_recognize_independent", 6_210_024_006L,
          "question_recognition_compare", 6_210_024_007L,
          "question_recognition_recheck", 6_210_024_008L);

  /** 裁剪用途集合，对照 Python {@code _REGION_DRAFT_PURPOSES}。 */
  public static final List<String> REGION_PURPOSES =
      List.of(
          "question_layout",
          "question_extract_vision",
          "question_extract_text",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck");

  /**
   * 创建对话补全用途的草稿版本，对照 Python {@code create_chat_binding_draft}。
   *
   * <p>锁序固定：先取该用途的咨询锁，再锁提供方行 —— 反了就会与其它写路径死锁。
   */
  @Transactional
  public ModelBindingPurposeDto.ModelBindingDto createChatDraft(
      String purpose, Map<String, Object> body) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    Long lockKey = CHAT_VERSION_LOCKS.get(purpose);
    if (lockKey == null) throw new PurposeNotSupported();
    UUID providerId = requiredUuid(body, "provider_id");
    String modelName = requiredText(body, "model_name", 256);
    Map<String, Object> parameters = connectionParameters(body);

    writes.lockChatVersion(purpose, lockKey);
    ModelProviderWriteQueries.ProviderRow provider = providerWrites.lockProvider(providerId);
    if (provider == null) throw new ModelProviderWriteService.ProviderNotFound();
    if (!provider.enabled()) throw new ProviderNotEnabled();
    ModelProviderModelEntity model = writes.configuredModel(providerId, modelName);
    if (model == null)
      throw new ModelNotConfigured("Model must be configured on the selected provider");
    if (!model.isSupportsChat()) throw new ModelNotConfigured("Model does not support chat");
    UUID revisionId = writes.currentRevisionId(providerId, provider.version());
    if (revisionId == null) throw new ProviderRevisionMissing();

    int version = writes.maxConfigVersion(purpose) + 1;
    UUID bindingId = UUID.randomUUID();
    writes.insertDraft(
        bindingId,
        purpose,
        providerId,
        revisionId,
        modelName,
        writeJson(parameters),
        version,
        identity.userId());
    writes.appendAudit(
        "model_binding.draft_created",
        bindingId,
        identity.userId(),
        identity.role(),
        // Python 这条 changes 只有 new，没有 old；且 Map.of 不接受 null 值，不能照搬。
        AuditChanges.encode(Map.of("config_version", Map.of("new", version))),
        evidenceFor(purpose, providerId, modelName, "draft"));
    return bindings.project(bindingId);
  }

  /** 新绑定仅保存必要连接参数。业务预算有独立版本，不能由模型选择重新补默认值。 */
  private static Map<String, Object> connectionParameters(Map<String, Object> body) {
    if (!body.containsKey("parameters")) return Map.of("api_path", "/chat/completions");
    Object raw = body.get("parameters");
    if (!(raw instanceof Map<?, ?> map)) {
      throw new DraftValidation(
          List.of(
              detail("model_attributes_type", "parameters", "Input should be a valid dictionary")));
    }
    for (Object key : map.keySet()) {
      if (!"api_path".equals(key)) {
        throw new DraftValidation(
            List.of(
                detail(
                    "value_error",
                    "parameters." + key,
                    "Workflow parameters must be changed through /api/v1/settings/process-policies")));
      }
    }
    Object value = map.containsKey("api_path") ? map.get("api_path") : "/chat/completions";
    if (!(value instanceof String path)
        || path.length() > 128
        || !path.startsWith("/")
        || path.startsWith("//")
        || path.contains("?")
        || path.contains("#")) {
      throw new DraftValidation(
          List.of(
              detail(
                  "value_error",
                  "parameters.api_path",
                  "api_path must be a relative path without query or fragment")));
    }
    String normalized = path.replaceAll("/+$", "");
    return Map.of("api_path", normalized.isEmpty() ? "/" : normalized);
  }

  /** 必填 UUID 字段；缺失或格式非法都按 422 拒绝。 */
  private static UUID requiredUuid(Map<String, Object> body, String field) {
    Object raw = body.get(field);
    if (raw == null) {
      throw new DraftValidation(List.of(detail("missing", field, "Field required")));
    }
    try {
      return UUID.fromString(String.valueOf(raw));
    } catch (IllegalArgumentException error) {
      throw new DraftValidation(
          List.of(detail("uuid_parsing", field, "Input should be a valid UUID")));
    }
  }

  /** 必填字符串字段：去空白且不得为空。 */
  private static String requiredText(Map<String, Object> body, String field, int max) {
    Object raw = body.get(field);
    if (raw == null) {
      throw new DraftValidation(List.of(detail("missing", field, "Field required")));
    }
    String value = String.valueOf(raw).strip();
    if (value.isEmpty()) {
      throw new DraftValidation(
          List.of(detail("value_error", field, field + " must not be empty")));
    }
    if (value.length() > max) {
      throw new DraftValidation(
          List.of(
              detail(
                  "string_too_long", field, "String should have at most " + max + " characters")));
    }
    return value;
  }

  /** 任意可序列化值转 JSON 文本；用于 jsonb 列。 */
  private static String writeJson(Object value) {
    try {
      return JSON.writeValueAsString(value);
    } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
      throw new IllegalStateException("value is not serializable", error);
    }
  }

  /** 单条 422 detail 项。 */
  private static Map<String, Object> detail(String type, String field, String message) {
    Map<String, Object> item = new LinkedHashMap<>();
    item.put("type", type);
    item.put("loc", List.of("body", field));
    item.put("msg", message);
    item.put("input", null);
    return item;
  }

  /** 允许删除的绑定状态，对照 Python 的判据。 */
  private static final List<String> DELETABLE_STATUSES =
      List.of("draft", "ready", "failed", "retired", "active");

  /** 视为「切换未完成」的重建状态。 */
  private static final List<String> ACTIVE_REBUILD_STATUSES =
      List.of("queued", "running", "ready_to_switch");

  /**
   * 删除绑定及其存储数据，对照 Python {@code delete_unactivated_model_binding}。
   *
   * <p>生效中与已停用的版本都允许连同历史一起删除；**未生效版本若已有重建记录**，说明它属于某次 未完成的切换，必须先清理，不能直接删。
   */
  @Transactional
  public void deleteBinding(UUID bindingId, int expectedVersion) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelBindingWriteQueries.BindingRow row = writes.lockBinding(bindingId);
    if (row == null) throw new BindingNotFound();
    if (row.configVersion() != expectedVersion)
      throw new BindingVersionConflict(row.configVersion());
    if (!DELETABLE_STATUSES.contains(row.status())) throw new BindingNotDeletable(row.status());

    if ("active".equals(row.status()) && "question_embedding".equals(row.purpose())) {
      // 题库已有题目时删掉唯一的生效向量配置，重建流程会失去可切换的旧版本，
      // 之后任何新配置都无法激活，题库会永久停在无向量状态。
      int questions = writes.questionCount();
      if (questions > 0) {
        throw new ResourceInUse(
            "Active embedding binding with existing questions cannot be deleted",
            Map.of("question_count", questions));
      }
    }
    List<Object[]> rebuilds = writes.rebuilds(bindingId);
    for (Object[] rebuild : rebuilds) {
      if (ACTIVE_REBUILD_STATUSES.contains((String) rebuild[1])) {
        throw new ResourceInUse(
            "Model binding is referenced by an active embedding rebuild",
            Map.of("rebuild_id", rebuild[0].toString()));
      }
    }
    boolean cleanupHistory = row.status().equals("retired") || row.status().equals("active");
    if (!cleanupHistory && !rebuilds.isEmpty()) {
      throw new ResourceInUse("Model binding has an embedding rebuild history", null);
    }
    if (cleanupHistory) {
      UUID jobId = writes.referencingImportJob(bindingId);
      if (jobId != null) {
        throw new ResourceInUse(
            "Model binding is still referenced by an import job",
            Map.of("import_job_id", jobId.toString()));
      }
      UUID failureId = writes.unresolvedFailure(bindingId);
      if (failureId != null) {
        throw new ResourceInUse(
            "Model binding has unresolved embedding refresh failures",
            Map.of("failure_id", failureId.toString()));
      }
    }
    int deletedVectors = writes.deleteVectors(row.embeddingVersion());
    int deletedFailures = 0;
    int deletedRebuilds = 0;
    if (cleanupHistory) {
      deletedFailures = writes.deleteFailures(bindingId);
      List<UUID> rebuildIds = new java.util.ArrayList<>();
      for (Object[] rebuild : rebuilds) rebuildIds.add((UUID) rebuild[0]);
      writes.deleteRebuilds(rebuildIds);
      deletedRebuilds = rebuildIds.size();
    }
    writes.deleteBinding(bindingId);

    Map<String, Object> changes = new LinkedHashMap<>();
    changes.put("config_version", Map.of("old", row.configVersion()));
    changes.put("status", Map.of("old", row.status()));
    Map<String, Object> evidence = new LinkedHashMap<>();
    evidence.put("model_name", row.modelName());
    evidence.put("deleted_vectors", deletedVectors);
    evidence.put("deleted_refresh_failures", deletedFailures);
    evidence.put("deleted_rebuilds", deletedRebuilds);
    writes.appendAudit(
        "model_binding.deleted",
        bindingId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(changes),
        writeJson(evidence));
  }

  /** 审计证据，对照 Python {@code _audit_evidence}：切题参数不含向量维度等字段。 */
  private static String evidenceFor(
      String purpose, UUID providerId, String modelName, String status) {
    ObjectNode evidence = JSON.createObjectNode();
    evidence.put("purpose", purpose);
    evidence.put("provider_id", providerId.toString());
    evidence.put("model_name", modelName);
    evidence.put("duration_ms", 0);
    evidence.putNull("request_id");
    evidence.put("status", status);
    return evidence.toString();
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

  /**
   * 启用审计的证据，对照 Python {@code _audit_evidence(new_binding, status="active")} 外挂 {@code
   * retired_binding_id}。
   *
   * <p>对话补全参数里的 {@code prompt_version} 在库里存在时也要带出 —— Python 是按参数里有没有该键决定的， 不是按用途写死。
   */
  private static String activationEvidence(
      ModelBindingWriteQueries.BindingRow row, UUID retiredBindingId) {
    ObjectNode evidence = JSON.createObjectNode();
    evidence.put("purpose", row.purpose());
    evidence.put("provider_id", row.providerId().toString());
    evidence.put("model_name", row.modelName());
    evidence.put("duration_ms", 0);
    evidence.putNull("request_id");
    evidence.put("status", "active");
    String promptVersion = promptVersion(row.parametersJson());
    if (promptVersion != null) evidence.put("prompt_version", promptVersion);
    if (retiredBindingId == null) evidence.putNull("retired_binding_id");
    else evidence.put("retired_binding_id", retiredBindingId.toString());
    return evidence.toString();
  }

  /** 从库里的参数 JSON 取 {@code prompt_version}；缺失或类型不符返回 null。 */
  private static String promptVersion(String parametersJson) {
    if (parametersJson == null) return null;
    try {
      JsonNode value = JSON.readTree(parametersJson).path("prompt_version");
      return value.isTextual() ? value.asText() : null;
    } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
      return null;
    }
  }

  /** 管理员限制：与 Python {@code require_admin} 同码同消息。 */
  private static void requireAdmin(JwtIdentity.Identity identity) {
    if (!"admin".equals(identity.role())) throw new AdminRequired();
  }

  /** 非管理员访问管理员入口。 */
  public static final class AdminRequired extends RuntimeException {}

  /** 该状态不允许删除；带出当前状态。 */
  public static final class BindingNotDeletable extends RuntimeException {
    private final String currentStatus;

    /** 记录加锁读到的当前状态。 */
    public BindingNotDeletable(String currentStatus) {
      this.currentStatus = currentStatus;
    }

    /** 当前状态，用于 details.current_status。 */
    public String currentStatus() {
      return currentStatus;
    }
  }

  /** 仍被其它数据引用或状态不允许：消息与 details 由异常带出。 */
  public static final class ResourceInUse extends RuntimeException {
    private final Map<String, Object> details;

    /** 记录与 Python 一致的消息与可选 details。 */
    public ResourceInUse(String message, Map<String, Object> details) {
      super(message);
      this.details = details;
    }

    /** 可空；没有附加信息时为 null。 */
    public Map<String, Object> details() {
      return details;
    }
  }

  /** 该用途不支持对话补全草稿。 */
  public static final class PurposeNotSupported extends RuntimeException {}

  /** 提供方未启用，不能给它建草稿。 */
  public static final class ProviderNotEnabled extends RuntimeException {}

  /** 模型未配置或能力不符；消息由异常带出。 */
  public static final class ModelNotConfigured extends RuntimeException {
    /** 记录与 Python 一致的消息。 */
    public ModelNotConfigured(String message) {
      super(message);
    }
  }

  /** 提供方当前版本没有对应 revision。 */
  public static final class ProviderRevisionMissing extends RuntimeException {}

  /** 草稿请求体校验失败：沿用 FastAPI 的 422 detail 形状。 */
  public static final class DraftValidation extends RuntimeException {
    private final List<Map<String, Object>> detail;

    /** 记录全部字段错误。 */
    public DraftValidation(List<Map<String, Object>> detail) {
      this.detail = detail;
    }

    /** 422 响应体的 detail 数组。 */
    public List<Map<String, Object>> detail() {
      return detail;
    }
  }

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

  /** 启用入口拿到的绑定不是对话补全用途；带出真实用途。 */
  public static final class BindingPurposeMismatch extends RuntimeException {
    private final String purpose;

    /** 记录加锁读到的用途。 */
    public BindingPurposeMismatch(String purpose) {
      this.purpose = purpose;
    }

    /** 真实用途，用于 details.purpose。 */
    public String purpose() {
      return purpose;
    }
  }

  /** 只有 ready 的配置能启用；带出当前状态。 */
  public static final class BindingNotReady extends RuntimeException {
    private final String currentStatus;

    /** 记录加锁读到的当前状态。 */
    public BindingNotReady(String currentStatus) {
      this.currentStatus = currentStatus;
    }

    /** 当前状态，用于 details.current_status。 */
    public String currentStatus() {
      return currentStatus;
    }
  }

  /** 要求图片能力的视觉用途集合，对照 Python {@code _VISION_PROBE_PURPOSES}。 */
  private static final Set<String> VISION_PURPOSES =
      Set.of(
          "question_layout",
          "question_extract_vision",
          "question_review",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck");

  /** 为对话用途绑定设置或更新唯一的已审批备用降级模型，对照 Python {@code upsert_model_binding_fallback}。 */
  @Transactional
  public ModelBindingPurposeDto.ModelBindingFallbackDto upsertFallback(
      UUID bindingId, Map<String, Object> body) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    UUID providerId = requiredUuid(body, "provider_id");
    String modelName = requiredText(body, "model_name", 256);

    ModelBindingWriteQueries.BindingRow binding = writes.lockBinding(bindingId);
    if (binding == null) throw new BindingNotFound();
    if (!BindingParameters.CHAT_PURPOSES.contains(binding.purpose())) {
      throw new FallbackValidationError(
          "Only chat model bindings support approved fallback configuration");
    }
    if (binding.providerId().equals(providerId) && binding.modelName().equals(modelName)) {
      throw new FallbackValidationError("备用模型不能与主模型相同");
    }

    ModelProviderWriteQueries.ProviderRow provider = providerWrites.lockProvider(providerId);
    if (provider == null) throw new ModelProviderWriteService.ProviderNotFound();
    if (!provider.enabled()) throw new ProviderNotEnabled();

    ModelProviderModelEntity model = writes.configuredModel(providerId, modelName);
    if (model == null) {
      throw new ModelNotConfigured("Model must be configured on the selected provider");
    }
    if (!model.isSupportsChat()) throw new ModelNotConfigured("Model does not support chat");
    if (VISION_PURPOSES.contains(binding.purpose())
        && !Boolean.TRUE.equals(model.getSupportsImages())) {
      throw new FallbackValidationError("该用途需要能接收图片的备用模型");
    }

    UUID revisionId = writes.currentRevisionId(providerId, provider.version());
    if (revisionId == null) throw new ProviderRevisionMissing();

    OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
    ModelBindingWriteQueries.FallbackRow existing = writes.lockFallback(bindingId);
    String previousModel = existing == null ? null : existing.modelName();
    if (existing == null) {
      writes.insertFallback(
          UUID.randomUUID(), bindingId, revisionId, modelName, identity.userId(), now);
    } else {
      writes.updateFallback(existing.id(), revisionId, modelName, identity.userId(), now);
    }

    Map<String, Object> fallbackChange = new LinkedHashMap<>();
    fallbackChange.put("old", previousModel);
    fallbackChange.put("new", modelName);
    writes.appendAudit(
        "model_binding.fallback_updated",
        bindingId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(Map.of("fallback_model", fallbackChange)),
        writeJson(
            Map.of(
                "purpose", binding.purpose(),
                "provider_id", providerId.toString(),
                "model_name", modelName)));
    return new ModelBindingPurposeDto.ModelBindingFallbackDto(
        bindingId, providerId, provider.displayName(), modelName, now);
  }

  /** 清除对话绑定的备用降级模型配置，对照 Python {@code delete_model_binding_fallback}。 */
  @Transactional
  public void deleteFallback(UUID bindingId) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelBindingWriteQueries.BindingRow binding = writes.lockBinding(bindingId);
    if (binding == null) throw new BindingNotFound();
    ModelBindingWriteQueries.FallbackRow existing = writes.lockFallback(bindingId);
    if (existing == null) return;
    writes.deleteFallback(existing.id());
    Map<String, Object> fallbackChange = new LinkedHashMap<>();
    fallbackChange.put("old", existing.modelName());
    fallbackChange.put("new", null);
    writes.appendAudit(
        "model_binding.fallback_deleted",
        bindingId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(Map.of("fallback_model", fallbackChange)),
        writeJson(Map.of("purpose", binding.purpose(), "model_name", existing.modelName())));
  }

  /** 备用模型配置语义校验失败（非对话用途、与主模型相同或缺少视觉能力）。 */
  public static final class FallbackValidationError extends RuntimeException {
    /** 记录与 Python 一致的错误消息。 */
    public FallbackValidationError(String message) {
      super(message);
    }
  }

  /**
   * 向量用途的启用（需要先建向量重建任务）不在本轮范围。
   *
   * <p>显式拒绝而不是复用对话补全的成功形状：静默返回 {@code activated=true} 会让前端以为 向量已经切好，而实际一条向量都没重建。宁可 501。
   */
  public static final class EmbeddingActivationNotImplemented extends RuntimeException {}

  /** 取当前请求身份；路由由 SecurityConfig 限定为已认证。 */
  private static JwtIdentity.Identity actor() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "admin");
  }
}
