/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/ModelProviderWriteService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ModelProviderDto;
import com.mathagent.backend.api.ModelProviderTestDto;
import com.mathagent.backend.domain.AuditChanges;
import com.mathagent.backend.domain.BindingParameters;
import com.mathagent.backend.domain.ModelProviderWriteSupport;
import com.mathagent.backend.domain.ProviderCreateInput;
import com.mathagent.backend.domain.ProviderUpdateInput;
import com.mathagent.backend.integration.outbound.HttpResponseReader;
import com.mathagent.backend.integration.outbound.PinnedHttpsClient;
import com.mathagent.backend.integration.outbound.ProviderTarget;
import com.mathagent.backend.integration.outbound.ProviderTargetResolver;
import com.mathagent.backend.persistence.ModelProviderEntity;
import com.mathagent.backend.persistence.ModelProviderModelEntity;
import com.mathagent.backend.persistence.ModelProviderQueries;
import com.mathagent.backend.persistence.ModelProviderWriteQueries;
import com.mathagent.backend.security.JwtIdentity;
import com.mathagent.backend.security.ModelSecretCipher;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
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

  /** 连接测试的探测预算：前端等不到响应就会断开，因此比业务超时短得多。 */
  private static final Duration PROBE_TIMEOUT = Duration.ofSeconds(25);

  /** 对话探测的输入与输出上限，与 Python 一致。 */
  private static final String CHAT_PROBE_INPUT = "请只返回 JSON，不要解释。格式：{\"ok\":true}。";

  private static final int CHAT_PROBE_MAX_OUTPUT_TOKENS = 512;

  /** 向量探测的输入与期望维度。 */
  private static final String EMBEDDING_PROBE_INPUT = "1 + 1 = ?";

  private static final int EXPECTED_DIMENSION = 1024;

  /** 绑定状态优先级：active 最优先；failed 必须参与（换钥恢复正是靠它）。 */
  private static final List<String> STATUS_PRIORITY =
      List.of(
          "active", "ready", "switching", "rebuilding", "testing", "draft", "failed", "retired");

  /** 同状态下的用途优先级：题目向量对结构与维度要求更严，先验它更有信息量。 */
  private static final List<String> PURPOSE_PRIORITY =
      List.of(
          "question_embedding",
          "question_split",
          "question_layout",
          "question_extract_vision",
          "question_extract_text",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck");

  private final ModelProviderWriteQueries writes;
  private final ModelProviderQueries reads;
  private final ModelProviderService providers;
  private final ModelSecretCipher secrets;
  private final ProviderTargetResolver targets;
  private final PinnedHttpsClient client;

  /** 注入写路径、读投影、密钥加解密、出站准入与传输。 */
  public ModelProviderWriteService(
      ModelProviderWriteQueries writes,
      ModelProviderQueries reads,
      ModelProviderService providers,
      ModelSecretCipher secrets,
      ProviderTargetResolver targets,
      PinnedHttpsClient client) {
    this.writes = writes;
    this.reads = reads;
    this.providers = providers;
    this.secrets = secrets;
    this.targets = targets;
    this.client = client;
  }

  /** 探测目标：这次到底测哪种能力、用哪个模型与参数。 */
  public record ProbeTarget(
      String kind, String purpose, String modelName, String apiPath, int dimension) {}

  /**
   * 测试提供方连通性并记录结果，对照 Python {@code test_model_provider}。
   *
   * <p>顺序照搬 Python：先读快照（不加锁）→ 出站探测 → 再锁行校验版本 → 回写。 版本冲突因此是在探测**之后**才发现的，与 Python 一致。
   */
  @Transactional
  public ModelProviderTestDto testProvider(UUID providerId, int expectedVersion) {
    return testProvider(providerId, expectedVersion, null);
  }

  /**
   * 测试提供方连通性（可指定已配置的单个模型）并记录结果，对照 Python {@code test_model_provider}。
   *
   * <p>顺序照搬 Python：先读快照（不加锁）→ 出站探测 → 再锁行校验版本 → 回写。 版本冲突因此是在探测**之后**才发现的，与 Python 一致。
   */
  @Transactional
  public ModelProviderTestDto testProvider(
      UUID providerId, int expectedVersion, String targetModelName) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ModelProviderEntity snapshot = reads.provider(providerId);
    if (snapshot == null) throw new ProviderNotFound();
    String apiUrl = snapshot.getApiBaseUrl();
    String apiStyle = snapshot.getApiStyle();
    Map<String, String> headers = secrets.decryptProviderHeaders(snapshot.getHeadersCiphertext());
    ModelSecretCipher.DecryptedSecret decrypted =
        secrets.decryptWithRotation(snapshot.getApiKeyCiphertext());
    ProbeTarget target = resolveProbeTarget(providerId, targetModelName);

    OffsetDateTime testedAt = OffsetDateTime.now(ZoneOffset.UTC);
    long startedAt = System.nanoTime();
    Probe probe = runProbe(target, apiUrl, apiStyle, headers, decrypted);

    // 探测之后才锁行校验版本：与 Python 的 _get_provider_for_update 位置一致。
    ModelProviderWriteQueries.ProviderRow row = writes.lockProvider(providerId);
    if (row == null) throw new ProviderNotFound();
    if (row.version() != expectedVersion) throw new ProviderVersionConflict(row.version());
    writes.recordConnectionTest(providerId, probe.status(), testedAt, identity.userId());
    if (decrypted.needsRotation()) {
      writes.rewrapSecret(
          providerId, secrets.encrypt(new String(decrypted.bytes(), StandardCharsets.UTF_8)));
      rewrapRevisions(providerId);
    }
    writes.insertRevision(
        providerId,
        row.version() + 1,
        row.providerType(),
        row.apiBaseUrl(),
        row.apiStyle(),
        row.headersCiphertext(),
        modelConfigsJson(providers.project(providerId)),
        row.apiKeyCiphertext(),
        row.apiKeyMask(),
        identity.userId());
    writes.appendAudit(
        "model_provider.connection_tested",
        providerId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(Map.of("connection_status", Map.of("new", probe.status()))),
        writeJson(connectionTestEvidence(target, probe, row.apiKeyMask())));
    return new ModelProviderTestDto(
        probe.status(),
        probe.latencyMs(),
        testedAt,
        row.version() + 1,
        target.kind(),
        target.purpose(),
        target.modelName(),
        probe.failureReason());
  }

  /**
   * 连接测试的审计证据，对照 Python {@code _append_connection_test_audit}。
   *
   * <p>记录本次**实际验证**的能力与模型，便于排查「探测成功但导入失败」这类偏差； {@code purpose} 与 {@code model_name}
   * 仅在确实选中时写入（通用发现两者都没有）。
   */
  private static Map<String, Object> connectionTestEvidence(
      ProbeTarget target, Probe probe, String keyMask) {
    Map<String, Object> evidence = new LinkedHashMap<>();
    evidence.put("status", probe.status());
    evidence.put("latency_ms", probe.latencyMs());
    evidence.put("failure_reason", probe.failureReason());
    evidence.put("key_mask", keyMask);
    evidence.put("probe_kind", target.kind());
    if (target.purpose() != null) evidence.put("purpose", target.purpose());
    if (target.modelName() != null) evidence.put("model_name", target.modelName());
    return evidence;
  }

  /**
   * 更新提供方配置，对照 Python {@code update_model_provider}。
   *
   * <p>**探测失败不覆盖有效配置**：换钥时会先用新密钥探测，失败则只把连接状态写成失败值、 轮换密钥、写 revision 与审计，**不应用任何拟改字段**，并以 422
   * 告知调用方。按常规 「先改再测」写会把无效配置静默写进库。
   */
  @Transactional(noRollbackFor = ConnectionTestFailed.class)
  public ModelProviderDto update(UUID providerId, Map<String, Object> body) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ProviderUpdateInput.Valid input = ProviderUpdateInput.parse(body);
    ModelProviderEntity snapshot = reads.provider(providerId);
    if (snapshot == null) throw new ProviderNotFound();
    ModelSecretCipher.DecryptedSecret decrypted =
        secrets.decryptWithRotation(snapshot.getApiKeyCiphertext());
    ProbeTarget target = resolveProbeTarget(providerId);

    Probe probe = null;
    if (input.replaceApiKey()) {
      // 换钥按该 provider 实际关联的模型探测：用错模型会让新密钥被误判为无效，从而保留旧密钥。
      probe =
          runProbe(
              target,
              snapshot.getApiBaseUrl(),
              snapshot.getApiStyle(),
              secrets.decryptProviderHeaders(snapshot.getHeadersCiphertext()),
              new ModelSecretCipher.DecryptedSecret(
                  input.apiKey().getBytes(StandardCharsets.UTF_8), false));
    } else if (input.apiUrl() != null) {
      targets.resolvePublic(input.apiUrl());
    }

    ModelProviderWriteQueries.ProviderRow row = writes.lockProvider(providerId);
    if (row == null) throw new ProviderNotFound();
    if (row.version() != input.version()) throw new ProviderVersionConflict(row.version());
    if (input.name() != null && !input.name().equals(row.displayName())) {
      if (writes.nameExists(input.name(), providerId)) throw new ProviderNameConflict();
    }
    if (probe != null && "failed".equals(probe.status())) {
      // 早返回：只记录失败事实，不应用任何拟改字段。
      writes.recordConnectionTest(
          providerId, probe.status(), OffsetDateTime.now(ZoneOffset.UTC), identity.userId());
      writes.insertRevision(
          providerId,
          row.version() + 1,
          row.providerType(),
          row.apiBaseUrl(),
          row.apiStyle(),
          row.headersCiphertext(),
          modelConfigsJson(providers.project(providerId)),
          row.apiKeyCiphertext(),
          row.apiKeyMask(),
          identity.userId());
      writes.appendAudit(
          "model_provider.connection_tested",
          providerId,
          identity.userId(),
          identity.role(),
          AuditChanges.encode(Map.of("connection_status", Map.of("new", probe.status()))),
          writeJson(connectionTestEvidence(target, probe, row.apiKeyMask())));
      throw new ConnectionTestFailed(
          new ModelProviderTestDto(
              probe.status(),
              probe.latencyMs(),
              OffsetDateTime.now(ZoneOffset.UTC),
              row.version() + 1,
              target.kind(),
              target.purpose(),
              target.modelName(),
              probe.failureReason()));
    }

    byte[] headers = null;
    if (input.clearHeaders()) {
      headers = secrets.encrypt("{}");
    } else if (input.headers() != null) {
      Map<String, String> previous = secrets.decryptProviderHeaders(row.headersCiphertext());
      Map<String, String> merged = new LinkedHashMap<>();
      for (Map.Entry<String, String> entry : input.headers().entrySet()) {
        merged.put(
            entry.getKey(),
            "****".equals(entry.getValue())
                ? previous.getOrDefault(entry.getKey(), entry.getValue())
                : entry.getValue());
      }
      headers = secrets.encrypt(writeJson(new java.util.TreeMap<>(merged)));
    }
    byte[] apiKey = input.replaceApiKey() ? secrets.encrypt(input.apiKey()) : null;
    if (input.models() != null) {
      String effectiveStyle = input.apiStyle() != null ? input.apiStyle() : row.apiStyle();
      if (("responses".equals(effectiveStyle) || "anthropic_messages".equals(effectiveStyle))
          && anyEmbedding(input.models())) {
        throw new UpdateRejected(effectiveStyle + " does not support embedding models");
      }
      writes.deleteModels(providerId);
      for (ProviderCreateInput.Model model : ProviderCreateInput.parseModels(input.models())) {
        insertModel(providerId, model);
      }
    }
    if (!input.replaceApiKey() && decrypted.needsRotation()) {
      apiKey = secrets.encrypt(new String(decrypted.bytes(), StandardCharsets.UTF_8));
      rewrapRevisions(providerId);
    }
    writes.applyUpdate(
        providerId,
        input.name(),
        input.apiUrl(),
        input.apiStyle(),
        headers,
        apiKey,
        apiKey == null ? null : ModelSecretCipher.maskSecret(input.apiKey()),
        identity.userId());
    // 原生 UPDATE 之后必须清一级缓存，否则下面读回的仍是改之前的实体（与 J2-2 的 freshCandidate 同类）。
    reads.clear();
    ModelProviderWriteQueries.ProviderRow updated = writes.lockProvider(providerId);
    writes.insertRevision(
        providerId,
        updated.version(),
        updated.providerType(),
        updated.apiBaseUrl(),
        updated.apiStyle(),
        updated.headersCiphertext(),
        modelConfigsJson(providers.project(providerId)),
        updated.apiKeyCiphertext(),
        updated.apiKeyMask(),
        identity.userId());
    Map<String, Object> changes = new LinkedHashMap<>();
    if (input.replaceApiKey()) changes.put("key_replaced", true);
    else if (decrypted.needsRotation()) changes.put("key_reencrypted", true);
    if (!changes.isEmpty()) changes.put("key_mask", updated.apiKeyMask());
    writes.appendAudit(
        "model_provider.updated",
        providerId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(changes),
        null);
    return providers.project(providerId);
  }

  /** 模型列表里是否含向量模型。 */
  private static boolean anyEmbedding(JsonNode models) {
    if (models == null || !models.isArray()) return false;
    for (JsonNode model : models) {
      if (model.path("supports_embeddings").asBoolean(false)) return true;
    }
    return false;
  }

  /** 更新请求语义不合法：与 Python 的 VALIDATION_ERROR 同码，消息由异常带出。 */
  public static final class UpdateRejected extends RuntimeException {
    /** 记录与 Python 一致的消息。 */
    public UpdateRejected(String message) {
      super(message);
    }
  }

  /** 换钥探测失败：与 Python 的 422 BINDING_FAILED 同码，details 说明这次验了哪种能力。 */
  public static final class ConnectionTestFailed extends RuntimeException {
    private final transient ModelProviderTestDto test;

    /** 记录本次测试结果，供 422 响应体使用。 */
    public ConnectionTestFailed(ModelProviderTestDto test) {
      this.test = test;
    }

    /** 本次连接测试结果。 */
    public ModelProviderTestDto test() {
      return test;
    }
  }

  /** 探测结果。 */
  private record Probe(String status, long latencyMs, String failureReason) {}

  /**
   * 按两级优先级选出探测目标。
   *
   * <p>**failed 必须参与**：草稿测试因旧密钥失效而失败后，管理员正是靠换钥恢复；忽略它会退回 无关的常量模型，让只支持自定义模型的服务商永远换不上正确密钥。
   *
   * <p>完全没有绑定时**不假定向量模型**，退到 {@code /models} 只验地址与密钥 —— 纯切题服务商没有 embedding 能力，硬套向量口径会永远失败。
   */
  ProbeTarget resolveProbeTarget(UUID providerId) {
    return resolveProbeTarget(providerId, null);
  }

  /** 支持按指定已配置模型构造探测目标；未指定时沿用绑定两级优先级逻辑。 */
  ProbeTarget resolveProbeTarget(UUID providerId, String targetModelName) {
    if (targetModelName != null && !targetModelName.isBlank()) {
      String trimmed = targetModelName.strip();
      ModelProviderModelEntity matched = null;
      for (ModelProviderModelEntity model : reads.modelsOfProvider(providerId)) {
        if (trimmed.equals(model.getModelId())) {
          matched = model;
          break;
        }
      }
      if (matched == null) {
        throw new UpdateRejected("Selected model is not configured on this provider");
      }
      if (matched.isSupportsChat()) {
        return new ProbeTarget(
            "chat", null, matched.getModelId(), "/chat/completions", EXPECTED_DIMENSION);
      }
      return new ProbeTarget(
          "embedding", null, matched.getModelId(), "/embeddings", EXPECTED_DIMENSION);
    }
    List<Object[]> bindings = writes.bindingsOfProvider(providerId);
    Object[] best = null;
    int bestStatus = Integer.MAX_VALUE;
    int bestPurpose = Integer.MAX_VALUE;
    int bestVersion = Integer.MIN_VALUE;
    for (Object[] binding : bindings) {
      String status = (String) binding[1];
      String purpose = (String) binding[0];
      int statusRank = STATUS_PRIORITY.indexOf(status);
      int purposeRank = PURPOSE_PRIORITY.indexOf(purpose);
      if (statusRank < 0 || purposeRank < 0) continue;
      int version = (Integer) binding[4];
      boolean better =
          statusRank < bestStatus
              || (statusRank == bestStatus && purposeRank < bestPurpose)
              || (statusRank == bestStatus && purposeRank == bestPurpose && version > bestVersion);
      if (best == null || better) {
        best = binding;
        bestStatus = statusRank;
        bestPurpose = purposeRank;
        bestVersion = version;
      }
    }
    if (best == null) return new ProbeTarget("models", null, null, "/models", EXPECTED_DIMENSION);
    String purpose = (String) best[0];
    String modelName = best[2] == null ? "" : ((String) best[2]).strip();
    // 原生查询取回的 jsonb 是 PGobject，不能直接强转成 JsonNode —— 那会抛 ClassCastException。
    JsonNode parameters = parseParameters(best[3]);
    if (modelName.isEmpty()) {
      return new ProbeTarget("models", null, null, "/models", EXPECTED_DIMENSION);
    }
    if (BindingParameters.CHAT_PURPOSES.contains(purpose)) {
      return new ProbeTarget(
          "chat", purpose, modelName, apiPath(parameters, "/chat/completions"), EXPECTED_DIMENSION);
    }
    if (!"question_embedding".equals(purpose)) {
      // 未知用途没有确定的探测口径，退到通用发现而不是猜一种协议。
      return new ProbeTarget("models", null, null, "/models", EXPECTED_DIMENSION);
    }
    int dimension = intParameter(parameters, "dimension", EXPECTED_DIMENSION);
    return new ProbeTarget(
        "embedding", purpose, modelName, apiPath(parameters, "/embeddings"), dimension);
  }

  /** 把原生查询取回的 jsonb 值转成 JsonNode；解析不了按空对象处理。 */
  private static JsonNode parseParameters(Object raw) {
    if (raw == null) return JSON.createObjectNode();
    try {
      return JSON.readTree(String.valueOf(raw));
    } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
      return JSON.createObjectNode();
    }
  }

  /** 绑定参数里的 api_path；缺失或非法时取默认值。 */
  private static String apiPath(JsonNode parameters, String fallback) {
    JsonNode value = parameters == null ? null : parameters.path("api_path");
    return value != null && value.isTextual() && !value.asText().isBlank()
        ? value.asText()
        : fallback;
  }

  /** 绑定参数里的正整数；缺失或非法时取默认值。 */
  private static int intParameter(JsonNode parameters, String field, int fallback) {
    JsonNode value = parameters == null ? null : parameters.path(field);
    return value != null && value.isInt() && value.asInt() > 0 ? value.asInt() : fallback;
  }

  /** 按探测目标与协议风格发起一次出站请求；任何失败都收敛成 failed，不抛给调用方。 */
  private Probe runProbe(
      ProbeTarget target,
      String apiUrl,
      String apiStyle,
      Map<String, String> headers,
      ModelSecretCipher.DecryptedSecret decrypted) {
    long startedAt = System.nanoTime();
    String normalizedStyle = ProviderProbeProtocol.normalizeApiStyle(apiStyle);
    try {
      ProviderTarget resolved = targets.resolvePublic(apiUrl);
      String apiKey = new String(decrypted.bytes(), StandardCharsets.UTF_8);
      PinnedHttpsClient.Request request;
      if ("models".equals(target.kind())) {
        request =
            ProviderProbeProtocol.buildModelsRequest(resolved, normalizedStyle, apiKey, headers);
      } else if ("embedding".equals(target.kind())) {
        request =
            ProviderProbeProtocol.buildEmbeddingRequest(
                resolved,
                normalizedStyle,
                apiKey,
                target.modelName(),
                target.apiPath(),
                target.dimension(),
                headers);
      } else {
        String responseFormat = target.purpose() == null ? "text" : "json_object";
        request =
            ProviderProbeProtocol.buildChatRequest(
                resolved,
                normalizedStyle,
                apiKey,
                target.modelName(),
                target.apiPath(),
                responseFormat,
                headers);
      }
      HttpResponseReader.Response response = client.send(resolved, request, PROBE_TIMEOUT);
      return judge(target, normalizedStyle, response, startedAt);
    } catch (Exception error) {
      return new Probe("failed", elapsedMs(startedAt), "request_failed");
    }
  }

  /** 按探测类型与协议判定响应是否算成功。 */
  private static Probe judge(
      ProbeTarget target, String apiStyle, HttpResponseReader.Response response, long startedAt) {
    if (response.status() != 200) {
      String reason = "chat".equals(target.kind()) ? "http_" + response.status() : "request_failed";
      return new Probe("failed", elapsedMs(startedAt), reason);
    }
    try {
      if ("models".equals(target.kind())) {
        // 通用发现只验证地址与密钥可达。
        return new Probe("success", elapsedMs(startedAt), null);
      }
      JsonNode payload = JSON.readTree(response.body());
      if ("embedding".equals(target.kind())) {
        ProviderProbeProtocol.EmbeddingParseResult parsed =
            ProviderProbeProtocol.parseEmbedding(payload, apiStyle, target.modelName());
        boolean valid = parsed.dimension() != null && parsed.dimension() == target.dimension();
        return valid
            ? new Probe("success", elapsedMs(startedAt), null)
            : new Probe("failed", elapsedMs(startedAt), "invalid_embedding_response");
      }
      ProviderProbeProtocol.ChatParseResult parsed =
          ProviderProbeProtocol.parseChat(payload, apiStyle, target.modelName());
      return parsed.valid()
          ? new Probe("success", elapsedMs(startedAt), null)
          : new Probe("failed", elapsedMs(startedAt), "invalid_chat_response");
    } catch (Exception error) {
      return new Probe("failed", elapsedMs(startedAt), "request_failed");
    }
  }

  /** 已耗时毫秒；与 Python 一样向下取整且不为负。 */
  private static long elapsedMs(long startedAt) {
    return Math.max(0, (System.nanoTime() - startedAt) / 1_000_000L);
  }

  /**
   * 新建提供方：地址准入 → 名称唯一 → 落库 → revision 快照 → 审计。
   *
   * <p>顺序不能换：**出站地址准入在写库之前**。地址不合法就一行都不落，不能先写后校验。
   */
  @Transactional
  public ModelProviderDto create(Map<String, Object> body) {
    JwtIdentity.Identity identity = actor();
    requireAdmin(identity);
    ProviderCreateInput.Valid input = ProviderCreateInput.parse(body);
    targets.resolvePublic(input.apiUrl());
    if (writes.nameExists(input.name(), null)) throw new ProviderNameConflict();

    // 请求头与密钥一律用当前密钥加密；请求头按 key 排序后再序列化，与 Python 的 _encrypt_headers 同形。
    byte[] headers = secrets.encrypt(serializeHeaders(input.headers()));
    byte[] apiKey = secrets.encrypt(input.apiKey());
    String keyMask = ModelSecretCipher.maskSecret(input.apiKey());
    UUID providerId =
        writes.insertProvider(
            input.name(),
            input.providerType(),
            input.apiUrl(),
            input.apiStyle(),
            headers,
            apiKey,
            keyMask,
            input.enabled(),
            identity.userId());
    List<ProviderCreateInput.Model> models = input.models();
    // 旧版便捷入口：只给 model_name 时落成一条 legacy 向量模型（服务商本身不存模型）。
    if (models.isEmpty() && input.modelName() != null) {
      models =
          List.of(
              new ProviderCreateInput.Model(
                  input.modelName(),
                  input.modelName(),
                  null,
                  8192,
                  4096,
                  List.of("off"),
                  "off",
                  false,
                  false,
                  true,
                  null,
                  null,
                  false,
                  false,
                  true,
                  false,
                  null,
                  ModelProviderWriteSupport.LEGACY_SOURCE));
    }
    for (ProviderCreateInput.Model model : models) insertModel(providerId, model);

    ModelProviderDto projected = providers.project(providerId);
    writes.insertRevision(
        providerId,
        projected.version(),
        input.providerType(),
        input.apiUrl(),
        input.apiStyle(),
        headers,
        modelConfigsJson(projected),
        apiKey,
        keyMask,
        identity.userId());
    Map<String, Object> changes =
        new LinkedHashMap<>(AuditChanges.diff(Map.of(), auditableValues(projected)));
    changes.put("key_replaced", true);
    changes.put("key_mask", keyMask);
    changes.put("model_count", models.size());
    writes.appendAudit(
        "model_provider.created",
        providerId,
        identity.userId(),
        identity.role(),
        AuditChanges.encode(changes));
    return projected;
  }

  /** 单个模型配置落库；thinking_levels 与 capabilities 以 JSON 文本写进 jsonb 列。 */
  private void insertModel(UUID providerId, ProviderCreateInput.Model model) {
    writes.insertModel(
        providerId,
        model.id(),
        model.displayName(),
        model.alias(),
        model.contextWindow(),
        model.maxOutputTokens(),
        writeJson(model.thinkingLevels()),
        model.defaultThinkingLevel(),
        model.supportsReasoning(),
        model.supportsChat(),
        model.supportsEmbeddings(),
        model.supportsImages(),
        model.supportsDocuments(),
        model.supportsTools(),
        model.supportsStructuredOutput(),
        model.supportsTemperature(),
        model.availableForSubagents(),
        model.capabilities() == null ? "{}" : model.capabilities().toString(),
        model.source());
  }

  /** 审计用的可读字段，取自投影后的响应（版本、开关与状态都在里面）。 */
  private static Map<String, Object> auditableValues(ModelProviderDto projected) {
    Map<String, Object> values = new LinkedHashMap<>();
    values.put("name", projected.name());
    values.put("provider_type", projected.providerType());
    values.put("api_url", projected.apiUrl());
    values.put("api_style", projected.apiStyle());
    values.put("enabled", projected.enabled());
    values.put("connection_status", projected.connectionStatus());
    return values;
  }

  /** 请求头按 key 排序后序列化；空表也要写成 {@code {}}，不能留空密文。 */
  private static String serializeHeaders(Map<String, String> headers) {
    try {
      return JSON.writeValueAsString(new java.util.TreeMap<>(headers));
    } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
      throw new IllegalStateException("provider headers are not serializable", error);
    }
  }

  /** 任意可序列化值转 JSON 文本；用于 jsonb 列。 */
  private static String writeJson(Object value) {
    try {
      return JSON.writeValueAsString(value);
    } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
      throw new IllegalStateException("value is not serializable", error);
    }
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

  /** 显示名或模型 id 已被占用：与 Python 的 {@code VERSION_CONFLICT} 同码同消息。 */
  public static final class ProviderNameConflict extends RuntimeException {}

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
