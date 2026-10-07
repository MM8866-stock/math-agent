/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/QuestionQueryService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mathagent.backend.api.QuestionDto;
import com.mathagent.backend.api.ReviewDto;
import com.mathagent.backend.persistence.FigureReferenceEntity;
import com.mathagent.backend.persistence.QuestionEntity;
import com.mathagent.backend.persistence.QuestionQueries;
import com.mathagent.backend.persistence.SimilarityQueries;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 题目读投影的应用层，对照 Python {@code app/services/questions/queries.py}。
 *
 * <p>列表与关联读是共享只读入口：不做本人过滤，任何已认证身份看到的都是同一份投影。详情必须在事务内先锁 questions 行，再读同事务的题数与题图引用，因此不能统一标 {@code
 * readOnly}。
 */
@Service
public class QuestionQueryService {
  private static final ObjectMapper JSON = new ObjectMapper();

  private final QuestionQueries queries;
  private final SimilarityQueries similarity;

  /** 注入题目查询仓库与相似题向量查询。 */
  public QuestionQueryService(QuestionQueries queries, SimilarityQueries similarity) {
    this.queries = queries;
    this.similarity = similarity;
  }

  @Transactional(readOnly = true)
  /** 题目列表：分页查询并按原卷题号规范化展示题干。 */
  public QuestionDto.Page list(QuestionQueries.Filters filters) {
    QuestionQueries.Page page = queries.list(filters);
    List<QuestionDto.Item> items = new ArrayList<>();
    for (QuestionQueries.Row row : page.rows()) items.add(summary(row, page.displayNumbers()));
    return new QuestionDto.Page(items, page.total(), filters.page(), filters.pageSize());
  }

  /** 详情：行锁 + 同事务关系投影，对齐 Python {@code question_detail}。 */
  @Transactional
  public QuestionDto.Detail detail(UUID questionId) {
    QuestionEntity question = queries.lockForDetail(questionId);
    if (question == null) throw new QuestionNotFound();
    long paperCount = queries.paperCount(questionId);
    List<Map<String, Object>> figures = figureValues(question);
    String questionNo = queries.displayNumbers(List.of(questionId)).get(questionId);
    return new QuestionDto.Detail(
        question.getId(),
        number(question.getQuestionNumber()),
        question.getQuestionType(),
        QuestionDto.displayStem(question.getStemText(), questionNo),
        question.getQualityStatus(),
        question.getSubject(),
        question.getStage(),
        question.getGrade(),
        question.getDifficultyScore(),
        question.getDifficultyLabel(),
        paperCount,
        question.getVersion(),
        question.getCreatedAt(),
        question.getUpdatedAt(),
        question.getOptionsJson(),
        question.getAnswerText(),
        question.getSolutionText(),
        question.getFormulas(),
        figures.isEmpty() ? null : figures,
        question.getContentFingerprint(),
        question.getKnowledgePoints());
  }

  @Transactional(readOnly = true)
  /** 题目所在试卷：不存在时抛 QuestionNotFound。 */
  public QuestionDto.Papers papers(UUID questionId) {
    if (!queries.exists(questionId)) throw new QuestionNotFound();
    List<QuestionDto.PaperItem> items = new ArrayList<>();
    for (QuestionQueries.PaperLink link : queries.papers(questionId)) {
      items.add(
          new QuestionDto.PaperItem(
              link.paperId(),
              link.paperTitle(),
              link.sourceOrder(),
              link.questionNo(),
              sourceCitation(link.examYear(), link.region(), link.examType()),
              link.examYear(),
              link.region(),
              link.examType()));
    }
    return new QuestionDto.Papers(items);
  }

  @Transactional(readOnly = true)
  /** 题目审计事件：不存在时抛 QuestionNotFound。 */
  public QuestionDto.AuditEvents auditEvents(UUID questionId) {
    if (!queries.exists(questionId)) throw new QuestionNotFound();
    return new QuestionDto.AuditEvents(
        queries.auditEvents(questionId).stream().map(QuestionDto::auditEvent).toList());
  }

  /** 把查询行投影为列表摘要，展示题干按该题的原卷题号清理。 */
  private static QuestionDto.Item summary(QuestionQueries.Row row, Map<UUID, String> numbers) {
    QuestionEntity question = row.question();
    return new QuestionDto.Item(
        question.getId(),
        number(question.getQuestionNumber()),
        question.getQuestionType(),
        QuestionDto.displayStem(question.getStemText(), numbers.get(question.getId())),
        question.getQualityStatus(),
        question.getSubject(),
        question.getStage(),
        question.getGrade(),
        question.getDifficultyScore(),
        question.getDifficultyLabel(),
        row.paperCount(),
        question.getVersion(),
        question.getCreatedAt(),
        question.getUpdatedAt());
  }

  /** 对照 Python {@code source_citation}：年份+地区+类型拼串，全空时是 null。 */
  private static String sourceCitation(Integer examYear, String region, String examType) {
    StringBuilder citation = new StringBuilder();
    if (examYear != null) citation.append(examYear).append('年');
    if (region != null && !region.isEmpty()) citation.append(region);
    if (examType != null && !examType.isEmpty()) citation.append(examType);
    return citation.isEmpty() ? null : citation.toString();
  }

  /** 数据库 Identity 编号可能为空，响应统一按 0 输出。 */
  private static long number(Long value) {
    return value == null ? 0L : value;
  }

  /**
   * 题图引用投影，对照 Python {@code question_figure_values}：按 position 保序，未分类引用不带 role 字段； 只有题内 figures
   * 镜像逐项对齐、或恰好一条确认候选给出唯一角色时才补 role，绝不猜测多来源题目。
   */
  private List<Map<String, Object>> figureValues(QuestionEntity question) {
    List<Map<String, Object>> values = new ArrayList<>();
    for (FigureReferenceEntity row : queries.figures(question.getId())) {
      Map<String, Object> value = new LinkedHashMap<>();
      value.put("artifact_id", row.getArtifactId().toString());
      value.put("path", row.getPath());
      if (row.getRole() != null) value.put("role", row.getRole());
      values.add(value);
    }
    if (values.isEmpty() || !hasUnclassified(values)) return values;
    JsonNode mirror = question.getFigures();
    boolean aligned =
        mirror != null
            && mirror.isArray()
            && mirror.size() == values.size()
            && alignedWith(mirror, values);
    if (aligned) {
      for (int index = 0; index < values.size(); index++) {
        JsonNode item = mirror.get(index);
        if (!values.get(index).containsKey("role") && item.isObject() && item.has("role")) {
          values.get(index).put("role", text(item.get("role")));
        }
      }
    }
    if (!aligned || !hasUnclassified(values)) return values;
    List<QuestionQueries.CandidateFigures> candidates = queries.candidateFigures(question.getId());
    if (candidates.size() == 1) {
      List<JsonNode> inferred =
          inferRoles(parse(candidates.get(0).figures()), parse(candidates.get(0).splitEvidence()));
      if (inferred != null && inferred.size() == values.size()) {
        for (int index = 0; index < values.size(); index++) {
          Map<String, Object> value = values.get(index);
          JsonNode source = inferred.get(index);
          if (value.containsKey("role") || !sameReference(source, value)) continue;
          String role = text(source.get("role"));
          if ("stem".equals(role) || "solution".equals(role)) value.put("role", role);
        }
      }
    }
    return values;
  }

  private static boolean hasUnclassified(List<Map<String, Object>> values) {
    return values.stream().anyMatch(value -> !value.containsKey("role"));
  }

  private static boolean alignedWith(JsonNode mirror, List<Map<String, Object>> values) {
    for (int index = 0; index < values.size(); index++) {
      if (!sameReference(mirror.get(index), values.get(index))) return false;
    }
    return true;
  }

  private static boolean sameReference(JsonNode source, Map<String, Object> value) {
    if (source == null || !source.isObject()) return false;
    return Objects.equals(text(source.get("artifact_id")), value.get("artifact_id"))
        && Objects.equals(text(source.get("path")), value.get("path"));
  }

  private static String text(JsonNode node) {
    return node == null || node.isNull() ? null : node.asText();
  }

  /** 宽松解析 JSONB 文本；非法 JSON 返回 null 而不是抛异常。 */
  private static JsonNode parse(String value) {
    if (value == null) return null;
    try {
      return JSON.readTree(value);
    } catch (JsonProcessingException error) {
      return null;
    }
  }

  /**
   * 对照 Python {@code figures_with_source_roles}：只对 pipeline_version=mineru-region-v1 的旧候选做读取期投影。
   */
  private static List<JsonNode> inferRoles(JsonNode figures, JsonNode evidence) {
    if (figures == null || !figures.isArray() || evidence == null || !evidence.isObject())
      return null;
    if (!"mineru-region-v1".equals(text(evidence.get("pipeline_version")))) return null;
    JsonNode refs = evidence.get("figure_refs");
    if (refs == null || !refs.isArray()) return null;
    List<JsonNode> projected = new ArrayList<>();
    for (JsonNode figure : figures) {
      if (!figure.isObject() || figure.has("role")) {
        projected.add(figure);
        continue;
      }
      Set<String> roles = new LinkedHashSet<>();
      for (JsonNode ref : refs) {
        if (!ref.isObject()) continue;
        if (!Objects.equals(text(ref.get("artifact_id")), text(figure.get("artifact_id"))))
          continue;
        roles.add(sourceFigureRole(ref, evidence.get("part_refs"), evidence.get("source_refs")));
      }
      String role = roles.size() == 1 ? roles.iterator().next() : null;
      if (role == null) {
        projected.add(figure);
        continue;
      }
      JsonNode copy = figure.deepCopy();
      ((ObjectNode) copy).put("role", role);
      projected.add(copy);
    }
    return projected;
  }

  /** 对照 Python {@code source_figure_role}：证据不明确时保持未分类。 */
  private static String sourceFigureRole(JsonNode ref, JsonNode partRefs, JsonNode sourceRefs) {
    String partId = text(ref.get("source_part_id"));
    if (partId == null || partRefs == null || !partRefs.isArray()) return null;
    List<JsonNode> parts = new ArrayList<>();
    for (JsonNode part : partRefs) {
      if (part.isObject() && partId.equals(text(part.get("part_id")))) parts.add(part);
    }
    if (parts.size() != 1) return null;
    String partRole = text(parts.get(0).get("role"));
    if ("question".equals(partRole) || "stem".equals(partRole)) return "stem";
    if ("answer".equals(partRole) || "solution".equals(partRole)) return "solution";
    if (sourceRefs == null || !sourceRefs.isObject()) return null;
    boolean stem = referencesPart(sourceRefs, partId, List.of("stem_markdown", "options"));
    boolean solution = referencesPart(sourceRefs, partId, List.of("answer", "solution"));
    if (stem != solution) return stem ? "stem" : "solution";
    return null;
  }

  private static boolean referencesPart(JsonNode sourceRefs, String partId, List<String> keys) {
    for (String key : keys) {
      JsonNode refs = sourceRefs.get(key);
      if (refs == null || !refs.isArray()) continue;
      for (JsonNode value : refs) {
        if (value.isTextual() && partId.equals(value.asText())) return true;
      }
    }
    return false;
  }

  /**
   * 相似题：先校验题目存在，再要求存在生效且可信的嵌入绑定；源题没有该版本向量时返回空项与空版本。
   *
   * <p>对照 Python {@code similar_questions}：不触发任何刷新，不把 A 查询挪到 C。
   */
  @Transactional(readOnly = true)
  public ReviewDto.Similar similar(UUID questionId, int limit) {
    QuestionEntity source = queries.find(questionId);
    if (source == null) throw new QuestionNotFound();
    SimilarityQueries.Binding binding = similarity.activeBinding();
    if (binding == null) throw new ModelNotConfigured();
    if (!"trusted".equals(binding.namespaceState())) throw new NamespaceQuarantined();
    if (!similarity.hasEmbedding(questionId, binding.embeddingVersion())) {
      return new ReviewDto.Similar(List.of(), null);
    }
    List<ReviewDto.SimilarItem> items = new ArrayList<>();
    for (SimilarityQueries.Row row :
        similarity.similar(questionId, binding.embeddingVersion(), limit)) {
      boolean sameType = Objects.equals(row.questionType(), source.getQuestionType());
      Map<String, Object> differences = new LinkedHashMap<>();
      differences.put(
          "question_type",
          sameType
              ? null
              : Map.of("source", source.getQuestionType(), "target", row.questionType()));
      differences.put(
          "has_options", truthy(row.optionsJson()) != truthy(jsonText(source.getOptionsJson())));
      double value = Math.max(0.0, Math.min(1.0, 1.0 - row.distance()));
      items.add(
          new ReviewDto.SimilarItem(
              row.id(),
              row.questionNumber() == null ? 0L : row.questionNumber(),
              row.questionType(),
              QuestionDto.displayStem(row.stemText(), null),
              row.qualityStatus(),
              row.subject(),
              row.stage(),
              row.grade(),
              row.difficultyScore(),
              row.difficultyLabel(),
              0L,
              row.version(),
              row.createdAt(),
              row.updatedAt(),
              value,
              sameType,
              differences));
    }
    return new ReviewDto.Similar(items, binding.embeddingVersion());
  }

  /** 重复候选：被判为重复于该题的候选题列表，不做审核队列可见性过滤。 */
  @Transactional(readOnly = true)
  public QuestionDto.Duplicates duplicateCandidates(UUID questionId) {
    if (!queries.exists(questionId)) throw new QuestionNotFound();
    List<QuestionDto.DuplicateItem> items = new ArrayList<>();
    for (QuestionQueries.DuplicateRow row : queries.duplicateCandidates(questionId)) {
      items.add(
          new QuestionDto.DuplicateItem(
              row.id(),
              row.paperId(),
              row.paperTitle(),
              row.questionNo(),
              row.questionType(),
              row.stemText(),
              row.status(),
              row.duplicateSimilarity(),
              parse(row.duplicateEvidence()),
              row.createdAt()));
    }
    return new QuestionDto.Duplicates(items);
  }

  /** JSONB 值序列化为文本，供 JSONB 真实性判定使用。 */
  private static String jsonText(JsonNode value) {
    return value == null || value.isNull() ? null : value.toString();
  }

  /** 对照 Python 对 JSONB 值的真假判定：null、空容器、空串、0 与 false 都是假。 */
  private static boolean truthy(String json) {
    if (json == null) return false;
    String value = json.trim();
    return !(value.isEmpty()
        || "null".equals(value)
        || "[]".equals(value)
        || "{}".equals(value)
        || "false".equals(value)
        || "0".equals(value)
        || "\"\"".equals(value));
  }

  /** 没有生效嵌入绑定：与 Python {@code MODEL_NOT_CONFIGURED} 同码同消息。 */
  public static final class ModelNotConfigured extends RuntimeException {}

  /** 生效绑定处于隔离命名空间：与 Python 的 503 及 details 一致。 */
  public static final class NamespaceQuarantined extends RuntimeException {}

  /** 题目不存在：与 Python question_or_404 的 RESOURCE_NOT_FOUND 对齐。 */
  public static final class QuestionNotFound extends RuntimeException {}
}
