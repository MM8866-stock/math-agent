/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/python/RpcProjection.java）。
 */
package com.mathagent.backend.integration.python;

import com.fasterxml.jackson.core.JsonFactory;
import com.fasterxml.jackson.core.StreamReadFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.BooleanNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.NullNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.google.protobuf.Value;
import com.mathagent.contracts.pythoncapabilities.v1.DeletionSummary;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobView;
import com.mathagent.contracts.pythoncapabilities.v1.JsonValue;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportBatchesResponse;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsResponse;
import com.mathagent.contracts.pythoncapabilities.v1.MineruRegionOption;
import com.mathagent.contracts.pythoncapabilities.v1.NullableString;
import com.mathagent.contracts.pythoncapabilities.v1.NullableTimestamp;
import com.mathagent.contracts.pythoncapabilities.v1.PdfUploadLimits;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionEvaluationOption;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionModeOption;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionOptions;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwBatchItemView;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwBatchSummaryView;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwBatchView;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwQuestionOption;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * wire → HTTP JSON 的只读投影，与 Python `app.rpc.codec` 的 `job_from_wire` / `json_from_wire` 对齐。
 *
 * <p>只输出 wire 上真实存在的字段；nullable wrapper 缺失状态、非微秒时间、超限或非有限 JSON 一律 502，不猜默认值。
 */
public final class RpcProjection {
  static final int MAX_JSON_BYTES = 256 * 1024;
  static final int MAX_JSON_WIRE_BYTES = 512 * 1024;
  static final int MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
  private static final int MAX_DEPTH = 32;
  private static final int MAX_NODES = 10000;
  private static final JsonNodeFactory NODES = JsonNodeFactory.instance;
  private static final ObjectMapper STRICT =
      new ObjectMapper(
          JsonFactory.builder().enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION).build());
  private static final DateTimeFormatter SECONDS =
      DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ss").withZone(ZoneOffset.UTC);
  private static final DateTimeFormatter MICROS =
      DateTimeFormatter.ofPattern("uuuu-MM-dd'T'HH:mm:ss.SSSSSS").withZone(ZoneOffset.UTC);

  private RpcProjection() {}

  /** 删除统计：七个计数逐项透出，前端按类展示「删了什么、留了什么」。 */
  public static Map<String, Object> deletionSummary(DeletionSummary summary) {
    if (summary.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("deleted_papers", summary.getDeletedPapers());
    out.put("deleted_jobs", summary.getDeletedJobs());
    out.put("deleted_artifacts", summary.getDeletedArtifacts());
    out.put("deleted_candidates", summary.getDeletedCandidates());
    out.put("deleted_questions", summary.getDeletedQuestions());
    out.put("retained_questions", summary.getRetainedQuestions());
    out.put("deleted_files", summary.getDeletedFiles());
    return out;
  }

  /**
   * 投影逐题识别选项，字段与 HTTP 的 `/imports/recognition-options` 一一对应。
   *
   * <p>可用性判定全部来自 Python 侧；这里只做形状转换，不重新判断 —— 两端口径分叉会让界面显示的可用路径与实际能否提交不一致。
   */
  public static Map<String, Object> recognitionOptions(RecognitionOptions options) {
    if (options.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    Map<String, Object> out = new LinkedHashMap<>();
    PdfUploadLimits limits = options.getPdfUploadLimits();
    Map<String, Object> upload = new LinkedHashMap<>();
    upload.put("max_file_bytes", limits.getMaxFileBytes());
    upload.put("max_pages", limits.getMaxPages());
    upload.put("max_render_pixels", limits.getMaxRenderPixels());
    upload.put("crop_dpi", limits.getCropDpi());
    upload.put("page_preview_dpi", limits.getPagePreviewDpi());
    upload.put("max_asset_bytes", limits.getMaxAssetBytes());
    upload.put("max_question_image_bytes", limits.getMaxQuestionImageBytes());
    upload.put("max_questions", limits.getMaxQuestions());
    upload.put("max_layout_blocks", limits.getMaxLayoutBlocks());
    upload.put("max_layout_input_chars", limits.getMaxLayoutInputChars());
    out.put("pdf_upload_limits", upload);

    Map<String, Object> layout = new LinkedHashMap<>();
    layout.put("available", options.getLayout().getAvailable());
    layout.put("reason", nullable(options.getLayout().getReason()));
    layout.put("model_name", nullable(options.getLayout().getModelName()));
    layout.put("shared", options.getLayout().getShared());
    out.put("layout", layout);

    List<Map<String, Object>> modes = new ArrayList<>();
    for (RecognitionModeOption mode : options.getModesList()) {
      Map<String, Object> item = new LinkedHashMap<>();
      item.put("value", mode.getValue());
      item.put("label", mode.getLabel());
      item.put("available", mode.getAvailable());
      item.put("reason", nullable(mode.getReason()));
      item.put("model_name", nullable(mode.getModelName()));
      item.put("shared", mode.getShared());
      modes.add(item);
    }
    out.put("modes", modes);
    out.put("default_mode", nullable(options.getDefaultMode()));

    ZjwQuestionOption zjw = options.getZjwQuestion();
    Map<String, Object> question = new LinkedHashMap<>();
    question.put("pipeline_version", zjw.getPipelineVersion());
    question.put("recognition_mode", zjw.getRecognitionMode());
    question.put("available", zjw.getAvailable());
    question.put("reason", nullable(zjw.getReason()));
    question.put("model_name", nullable(zjw.getModelName()));
    question.put("cookie_available", zjw.getCookieAvailable());
    question.put("recognition_strategy", zjw.getRecognitionStrategy());
    question.put("review_policy", zjw.getReviewPolicy());
    question.put("review_mode", zjw.getReviewMode());
    question.put("review_model_name", nullable(zjw.getReviewModelName()));
    out.put("zjw_question", question);

    MineruRegionOption region = options.getMineruRegion();
    Map<String, Object> mineru = new LinkedHashMap<>();
    mineru.put("pipeline_version", region.getPipelineVersion());
    mineru.put("recognition_mode", region.getRecognitionMode());
    mineru.put("review_policy", region.getReviewPolicy());
    mineru.put("enabled", region.getEnabled());
    mineru.put("configured", region.getConfigured());
    mineru.put("available", region.getAvailable());
    mineru.put("reason", nullable(region.getReason()));
    mineru.put("recognition_strategy", region.getRecognitionStrategy());
    mineru.put("review_mode", region.getReviewMode());
    mineru.put("model_name", nullable(region.getModelName()));
    mineru.put("review_model_name", nullable(region.getReviewModelName()));
    out.put("mineru_region", mineru);

    RecognitionEvaluationOption evaluation = options.getRecognitionEvaluation();
    Map<String, Object> eval = new LinkedHashMap<>();
    eval.put("enabled", evaluation.getEnabled());
    eval.put("available", evaluation.getAvailable());
    eval.put("reason", nullable(evaluation.getReason()));
    eval.put("a_model_name", nullable(evaluation.getAModelName()));
    eval.put("b_model_name", nullable(evaluation.getBModelName()));
    out.put("recognition_evaluation", eval);
    return out;
  }

  /**
   * 投影组卷网批次清单。
   *
   * <p>除 {@code reason} 外每个字段在 wire 上都必有：计数为 0 与「未知」不是一回事， 因此标量直接用 proto3 默认值，只有可空文案走
   * wrapper。wrapper 缺状态是协议错误，不猜成 null。清单字段（items/counts/items_truncated/current_item）与 Python
   * `batch_manifest` 同序同键，缺一个前端轮询就少内容。
   */
  public static Map<String, Object> batch(ZjwBatchView view) {
    if (view.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    if (!view.hasReason()) throw new IllegalArgumentException("RPC_BATCH_FIELDS");
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("batch_id", view.getBatchId());
    // 两阶段串行导入的执行态：与 Python batch_view 同序同键，缺一个前端轮询就少字段。
    out.put("execution_status", view.getExecutionStatus());
    out.put("started_at", timestamp(view.getStartedAt()));
    out.put("paused_at", timestamp(view.getPausedAt()));
    out.put("completed_at", timestamp(view.getCompletedAt()));
    out.put("execution_error", view.hasExecutionError() ? json(view.getExecutionError()) : null);
    out.put("status", view.getStatus());
    out.put("scanned_pages", view.getScannedPages());
    out.put("discovered", view.getDiscovered());
    out.put("new", view.getNew());
    out.put("skipped", view.getSkipped());
    out.put("restricted", view.getRestricted());
    out.put("reason", nullable(view.getReason()));
    out.put("cancel_requested", view.getCancelRequested());
    out.put("polling_url", view.getPollingUrl());
    out.put("dispatch_pending", view.getDispatchPending());
    // 批次清单投影：前端 BatchManifest 依赖 items/counts/items_truncated/current_item。
    List<Map<String, Object>> items = new ArrayList<>();
    for (ZjwBatchItemView item : view.getItemsList()) {
      items.add(item(item));
    }
    out.put("items", items);
    out.put("counts", view.hasCounts() ? json(view.getCounts()) : new LinkedHashMap<>());
    out.put("items_truncated", view.getItemsTruncated());
    out.put("current_item", view.hasCurrentItem() ? item(view.getCurrentItem()) : null);
    if (view.hasTraceId()) out.put("trace_id", nullable(view.getTraceId()));
    return out;
  }

  /** 投影单条批次项；未关联字段与可空文案一律走 nullable，不猜默认值。 */
  public static Map<String, Object> item(ZjwBatchItemView view) {
    if (view.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("id", view.getId());
    out.put("source_order", view.getSourceOrder());
    out.put("source_url", view.getSourceUrl());
    out.put("paper_title", nullable(view.getPaperTitle()));
    out.put("paper_id", nullable(view.getPaperId()));
    out.put("job_id", nullable(view.getJobId()));
    out.put("status", view.getStatus());
    out.put("error_code", nullable(view.getErrorCode()));
    out.put("error_detail", view.hasErrorDetail() ? json(view.getErrorDetail()) : null);
    out.put("updated_at", timestamp(view.getUpdatedAt()));
    return out;
  }

  /**
   * 投影批次列表：回显入口解析的分页参数，items 只放摘要。
   *
   * <p>缺字段或超限一律协议错误；counts 是摘要自带的计数字典。
   */
  public static Map<String, Object> batchList(
      ListImportBatchesResponse response, int page, int pageSize) {
    if (response.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    if (!response.hasTotal() || !response.hasPage() || !response.hasPageSize()) {
      throw new IllegalArgumentException("RPC_RESPONSE_FIELDS");
    }
    var items = new ArrayList<Map<String, Object>>();
    for (ZjwBatchSummaryView view : response.getItemsList()) {
      if (view.getSerializedSize() > MAX_RESPONSE_BYTES) {
        throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
      }
      items.add(summary(view));
    }
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("items", items);
    body.put("total", response.getTotal());
    body.put("page", page);
    body.put("page_size", pageSize);
    return body;
  }

  /** 列表摘要：与 Python `list_batches` 的 item 键一致，缺一前端列表卡片就少字段。 */
  public static Map<String, Object> summary(ZjwBatchSummaryView view) {
    if (view.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("batch_id", view.getBatchId());
    out.put("status", view.getStatus());
    out.put("execution_status", view.getExecutionStatus());
    out.put("created_at", timestamp(view.getCreatedAt()));
    out.put("discovered", view.getDiscovered());
    out.put("new", view.getNew());
    out.put("skipped", view.getSkipped());
    out.put("restricted", view.getRestricted());
    out.put("counts", view.hasCounts() ? json(view.getCounts()) : new LinkedHashMap<>());
    out.put("reason", nullable(view.getReason()));
    if (view.hasTraceId()) out.put("trace_id", nullable(view.getTraceId()));
    return out;
  }

  /** 投影导入任务列表：回显入口解析的分页参数，缺字段或超限一律协议错误。 */
  public static Map<String, Object> list(ListImportJobsResponse response, int page, int pageSize) {
    if (response.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    if (!response.hasItems()
        || !response.hasTotal()
        || !response.hasPage()
        || !response.hasPageSize()) {
      throw new IllegalArgumentException("RPC_RESPONSE_FIELDS");
    }
    var items = new java.util.ArrayList<Map<String, Object>>();
    for (ImportJobView view : response.getItems().getValuesList()) {
      if (view.getSerializedSize() > MAX_RESPONSE_BYTES) {
        throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
      }
      items.add(job(view));
    }
    Map<String, Object> body = new LinkedHashMap<>();
    body.put("items", items);
    body.put("total", response.getTotal());
    // 与 Python HTTP 入口一致：回显入口解析出的分页参数。
    body.put("page", page);
    body.put("page_size", pageSize);
    return body;
  }

  /** 导入任务完整投影；缺失字段不补默认值。 */
  public static Map<String, Object> job(ImportJobView view) {
    if (view.getSerializedSize() > MAX_RESPONSE_BYTES) {
      throw new IllegalArgumentException("RPC_RESPONSE_LIMIT");
    }
    Map<String, Object> out = new LinkedHashMap<>();
    if (view.hasId()) out.put("id", view.getId());
    if (view.hasBatchId()) out.put("batch_id", nullable(view.getBatchId()));
    if (view.hasPaperId()) out.put("paper_id", view.getPaperId());
    if (view.hasPaperTitle()) out.put("paper_title", view.getPaperTitle());
    if (view.hasSource()) out.put("source", nullable(view.getSource()));
    if (view.hasStatus()) out.put("status", view.getStatus());
    if (view.hasStage()) out.put("stage", nullable(view.getStage()));
    if (view.hasProgress()) out.put("progress", view.getProgress());
    if (view.hasErrorCode()) out.put("error_code", nullable(view.getErrorCode()));
    if (view.hasCreatedAt()) out.put("created_at", timestamp(view.getCreatedAt()));
    if (view.hasStartedAt()) out.put("started_at", timestamp(view.getStartedAt()));
    if (view.hasFinishedAt()) out.put("finished_at", timestamp(view.getFinishedAt()));
    if (view.hasRetryCount()) out.put("retry_count", view.getRetryCount());
    if (view.hasCancelRequested()) out.put("cancel_requested", view.getCancelRequested());
    if (view.hasStageStates()) out.put("stage_states", json(view.getStageStates()));
    if (view.hasRecognitionMode()) out.put("recognition_mode", nullable(view.getRecognitionMode()));
    if (view.hasPipelineVersion()) out.put("pipeline_version", view.getPipelineVersion());
    if (view.hasReviewMode()) out.put("review_mode", view.getReviewMode());
    if (view.hasSourceEdition()) out.put("source_edition", nullable(view.getSourceEdition()));
    if (view.hasRecognitionEvaluation()) {
      out.put("recognition_evaluation", view.getRecognitionEvaluation());
    }
    if (view.hasRecognitionStrategy()) {
      out.put("recognition_strategy", nullable(view.getRecognitionStrategy()));
    }
    if (view.hasReviewPolicy()) out.put("review_policy", nullable(view.getReviewPolicy()));
    if (view.hasTraceId()) out.put("trace_id", nullable(view.getTraceId()));
    if (view.hasAiReviewRetryableCount()) {
      out.put("ai_review_retryable_count", view.getAiReviewRetryableCount());
    }
    if (view.hasCropRecovery()) out.put("crop_recovery", json(view.getCropRecovery()));
    if (view.hasWorkflow()) out.put("workflow", json(view.getWorkflow()));
    return out;
  }

  /** 解包 NullableString：状态缺失或非零 null 值都判为协议错误。 */
  private static Object nullable(NullableString value) {
    return switch (value.getStateCase()) {
      case VALUE -> value.getValue();
      case NULL_VALUE -> {
        if (value.getNullValue().getNumber() != 0) {
          throw new IllegalArgumentException("RPC_NULLABLE_STATE");
        }
        yield null;
      }
      default -> throw new IllegalArgumentException("RPC_NULLABLE_STATE");
    };
  }

  /** 解包 NullableTimestamp 并按 Python isoformat 输出 UTC 文本；非微秒精度直接拒绝。 */
  private static Object timestamp(NullableTimestamp value) {
    return switch (value.getStateCase()) {
      case VALUE -> {
        var stamp = value.getValue();
        if (stamp.getNanos() % 1000 != 0) {
          throw new IllegalArgumentException("RPC_TIMESTAMP_PRECISION");
        }
        Instant instant = Instant.ofEpochSecond(stamp.getSeconds(), stamp.getNanos());
        String text =
            stamp.getNanos() % 1_000_000 == 0 ? SECONDS.format(instant) : MICROS.format(instant);
        yield text + "+00:00";
      }
      case NULL_VALUE -> {
        if (value.getNullValue().getNumber() != 0) {
          throw new IllegalArgumentException("RPC_NULLABLE_STATE");
        }
        yield null;
      }
      default -> throw new IllegalArgumentException("RPC_NULLABLE_STATE");
    };
  }

  /** 有界 JSON 过渡：canonical_json 精确解析，Value 常规转换，超限/非有限一律拒绝。 */
  public static Object json(JsonValue value) {
    if (value.getSerializedSize() > MAX_JSON_WIRE_BYTES) {
      throw new IllegalArgumentException("RPC_JSON_WIRE_LIMIT");
    }
    JsonNode node =
        switch (value.getEncodingCase()) {
          case CANONICAL_JSON -> {
            byte[] raw = value.getCanonicalJson().toByteArray();
            if (raw.length > MAX_JSON_BYTES) {
              throw new IllegalArgumentException("RPC_JSON_LIMIT");
            }
            try {
              yield STRICT.readTree(new String(raw, StandardCharsets.UTF_8));
            } catch (java.io.IOException error) {
              throw new IllegalArgumentException("RPC_JSON_INVALID", error);
            }
          }
          case VALUE -> fromValue(value.getValue());
          default -> throw new IllegalArgumentException("RPC_JSON_MISSING_STATE");
        };
    if (node == null) {
      throw new IllegalArgumentException("RPC_JSON_INVALID");
    }
    check(node);
    return node;
  }

  private static JsonNode fromValue(Value value) {
    return switch (value.getKindCase()) {
      case NULL_VALUE -> NullNode.getInstance();
      case NUMBER_VALUE -> {
        double number = value.getNumberValue();
        if (!Double.isFinite(number)) {
          throw new IllegalArgumentException("RPC_JSON_NUMBER");
        }
        yield NODES.numberNode(number);
      }
      case STRING_VALUE -> NODES.textNode(value.getStringValue());
      case BOOL_VALUE -> BooleanNode.valueOf(value.getBoolValue());
      case STRUCT_VALUE -> {
        ObjectNode object = NODES.objectNode();
        for (Map.Entry<String, Value> entry : value.getStructValue().getFieldsMap().entrySet()) {
          object.set(entry.getKey(), fromValue(entry.getValue()));
        }
        yield object;
      }
      case LIST_VALUE -> {
        ArrayNode array = NODES.arrayNode();
        for (Value item : value.getListValue().getValuesList()) {
          array.add(fromValue(item));
        }
        yield array;
      }
      // 与 protobuf json_format 一致：未设置 kind 的 Value 投影为 null。
      case KIND_NOT_SET -> NullNode.getInstance();
    };
  }

  /** 深度、节点数、有限数与文本预算，全部在进入 HTTP 之前完成。 */
  private static void check(JsonNode node) {
    int[] budget = {MAX_NODES};
    check(node, 0, budget);
    try {
      if (STRICT.writeValueAsBytes(node).length > MAX_JSON_BYTES) {
        throw new IllegalArgumentException("RPC_JSON_LIMIT");
      }
    } catch (java.io.IOException error) {
      throw new IllegalArgumentException("RPC_JSON_LIMIT", error);
    }
  }

  private static void check(JsonNode node, int depth, int[] budget) {
    if (depth > MAX_DEPTH || budget[0] <= 0) {
      throw new IllegalArgumentException("RPC_JSON_LIMIT");
    }
    budget[0]--;
    if (node.isNumber() && !Double.isFinite(node.doubleValue())) {
      throw new IllegalArgumentException("RPC_JSON_NUMBER");
    }
    if (node.isObject()) {
      for (Map.Entry<String, JsonNode> entry : node.properties()) {
        check(entry.getValue(), depth + 1, budget);
      }
    } else if (node.isArray()) {
      var items = node.elements();
      while (items.hasNext()) {
        check(items.next(), depth + 1, budget);
      }
    }
  }
}
