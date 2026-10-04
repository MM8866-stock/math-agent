/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/PaperEditService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.PaperDto;
import com.mathagent.backend.persistence.PaperEditQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 试卷元数据编辑事务，对照 Python {@code app/api/papers.py} 的 {@code patch_paper} 与 {@code
 * app/services/papers/editing.py}。
 *
 * <p>顺序固定为「锁行 → 校验版本 → 差量更新并审计 → flush」；提交由事务边界完成，controller 不在提交前返回成功。
 */
@Service
public class PaperEditService {
  /** 可编辑字段，与 Python {@code PaperPatch} 的字段集合一致。 */
  private static final List<String> EDITABLE =
      List.of(
          "paper_title",
          "subject",
          "stage",
          "grade",
          "semester",
          "exam_year",
          "region",
          "exam_type");

  private static final ObjectMapper JSON = new ObjectMapper();

  private final PaperEditQueries edits;
  private final PaperService papers;

  /** 注入编辑写路径与试卷读服务（后者复用详情序列化）。 */
  public PaperEditService(PaperEditQueries edits, PaperService papers) {
    this.edits = edits;
    this.papers = papers;
  }

  /** 按乐观锁更新试卷元数据并返回更新后的详情。 */
  @Transactional
  public PaperDto update(UUID paperId, Map<String, Object> body) {
    PaperEditQueries.Locked locked = edits.lockRow(paperId);
    if (locked == null) throw new PaperService.PaperNotFound();
    int version = requiredVersion(body);
    if (locked.version() != version) throw new PaperVersionConflict();
    rejectUnknownFields(body);

    Map<String, Object> values = new LinkedHashMap<>();
    Map<String, Object> changes = new LinkedHashMap<>();
    for (String field : EDITABLE) {
      if (!body.containsKey(field)) continue;
      Object value = normalize(field, body.get(field));
      Object current = current(locked, field);
      if (!Objects.equals(current, value)) {
        Map<String, Object> change = new LinkedHashMap<>();
        change.put("old", current);
        change.put("new", value);
        changes.put(field, change);
        values.put(field, value);
      }
    }
    edits.applyUpdate(paperId, values);
    edits.appendAudit(
        paperId,
        identity().userId(),
        identity().role(),
        changes.isEmpty() ? null : encode(changes));
    return papers.detail(paperId);
  }

  /** 取当前请求身份；受保护入口由 SecurityConfig 保证存在身份。 */
  private static JwtIdentity.Identity identity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  /** version 必填且为正整数；缺失或非法按 Pydantic 的 422 语义拒绝。 */
  private static int requiredVersion(Map<String, Object> body) {
    Object raw = body.get("version");
    if (!(raw instanceof Number number) || number.intValue() < 1) {
      throw new PaperValidation("missing", "version", "Field required", raw);
    }
    return number.intValue();
  }

  /** 与 Pydantic {@code extra="forbid"} 一致：出现未知字段即拒绝。 */
  private static void rejectUnknownFields(Map<String, Object> body) {
    for (String key : body.keySet()) {
      if (!"version".equals(key) && !EDITABLE.contains(key)) {
        throw new PaperValidation(
            "extra_forbidden", key, "Extra inputs are not permitted", body.get(key));
      }
    }
  }

  /** 按字段类型规范化提交值；显式 null 表示清空，缺失表示不更新。 */
  private static Object normalize(String field, Object value) {
    if (value == null) {
      if ("paper_title".equals(field) || "subject".equals(field)) {
        throw new PaperValidation("none_required", field, "Input should be a valid string", null);
      }
      return null;
    }
    if ("exam_year".equals(field)) {
      if (!(value instanceof Number number)) {
        throw new PaperValidation("int_type", field, "Input should be a valid integer", value);
      }
      int year = number.intValue();
      if (year < 0 || year > 9999) {
        throw new PaperValidation(
            "less_than_equal", field, "Input should be less than or equal to 9999", value);
      }
      return year;
    }
    if (!(value instanceof String text)) {
      throw new PaperValidation("string_type", field, "Input should be a valid string", value);
    }
    String trimmed = text.trim();
    if (("paper_title".equals(field) || "subject".equals(field)) && trimmed.isEmpty()) {
      throw new PaperValidation(
          "value_error", field, "Value error, value must not be blank", value);
    }
    int limit = limit(field);
    if (text.length() > limit) {
      throw new PaperValidation(
          "too_long", field, "String should have at most " + limit + " characters", value);
    }
    // Python 的校验器对标题与学科返回去空白后的值，其余字段原样。
    return ("paper_title".equals(field) || "subject".equals(field)) ? trimmed : text;
  }

  private static int limit(String field) {
    return switch (field) {
      case "paper_title" -> 512;
      case "subject", "stage", "grade", "semester" -> 64;
      default -> 128;
    };
  }

  /** 行锁快照里该字段的当前值。 */
  private static Object current(PaperEditQueries.Locked locked, String field) {
    return switch (field) {
      case "paper_title" -> locked.paperTitle();
      case "subject" -> locked.subject();
      case "stage" -> locked.stage();
      case "grade" -> locked.grade();
      case "semester" -> locked.semester();
      case "exam_year" -> locked.examYear();
      case "region" -> locked.region();
      default -> locked.examType();
    };
  }

  private static String encode(Map<String, Object> changes) {
    try {
      return JSON.writeValueAsString(changes);
    } catch (JsonProcessingException error) {
      throw new IllegalStateException("AUDIT_ENCODE_FAILED");
    }
  }

  /** 版本不一致：与 Python {@code assert_version} 的码与消息一致。 */
  public static final class PaperVersionConflict extends RuntimeException {}

  /** 请求体校验失败；错误形状由 ApiErrors 按 Pydantic 风格写出。 */
  public static final class PaperValidation extends RuntimeException {
    private final String type;
    private final String field;
    private final String message;
    private final Object input;

    /** 记录单条校验错误的类型、字段、消息与原始输入。 */
    public PaperValidation(String type, String field, String message, Object input) {
      super(message);
      this.type = type;
      this.field = field;
      this.message = message;
      this.input = input;
    }

    /** Pydantic 错误类型。 */
    public String type() {
      return type;
    }

    /** 出错字段名。 */
    public String field() {
      return field;
    }

    /** 面向调用方的消息。 */
    public String message() {
      return message;
    }

    /** 触发错误的原始输入。 */
    public Object input() {
      return input;
    }
  }
}
