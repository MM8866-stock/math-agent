/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/domain/ReviewVisibility.java）。
 */
package com.mathagent.backend.domain;

import com.fasterxml.jackson.databind.JsonNode;
import com.mathagent.backend.persistence.ImportBatchEntity;
import com.mathagent.backend.persistence.ImportJobEntity;
import com.mathagent.backend.persistence.QuestionCandidateEntity;
import java.util.UUID;

/**
 * 审核对象可见性规则，对照 Python {@code app/services/questions/source_review.py}。
 *
 * <p>只做纯判定，不访问数据库也不抛 HTTP 异常；调用方按判定结果映射为与 Python 同码同消息的错误。
 */
public final class ReviewVisibility {
  /** MinerU 区域流水线。 */
  public static final String MINERU_PIPELINE = "mineru-region-v1";

  /** 组卷网逐题流水线。 */
  public static final String ZJW_PIPELINE = "zjw-question-llm-v1";

  /** 需授权查看的审核策略标记。 */
  public static final String REVIEW_POLICY = "two-human-gates-v1";

  /** 被取代候选的来源序号下界，对照 Python {@code SUPERSEDED_SOURCE_ORDER_BASE}。 */
  public static final long SUPERSEDED_SOURCE_ORDER_BASE = 1_000_000_000L;

  private ReviewVisibility() {}

  /**
   * 任务是否走 MinerU 区域或组卷网逐题流水线（对照 {@code is_mineru_region_job}）。
   *
   * <p>{@code recognition_review} 这个键是双路识别接入后新增的判据：带它的任务即使 pipeline_version 还是旧值，
   * 也按「未发布材料」处理。Python 侧随 main 一起加了这条，Java 必须跟上，否则同一任务两端可见性不同。
   */
  public static boolean isMineruJob(JsonNode stageInputs) {
    if (stageInputs != null && stageInputs.isObject() && stageInputs.has("recognition_review")) {
      return true;
    }
    String pipeline = pipelineVersion(stageInputs);
    return MINERU_PIPELINE.equals(pipeline) || ZJW_PIPELINE.equals(pipeline);
  }

  /**
   * 候选是否来自 **MinerU 区域**流水线（不含组卷网逐题）。
   *
   * <p>写路径只有 MinerU 分支未实现；组卷网逐题的人工内容确认与人工重复关联属本期保留业务， 必须放行， 因此这里与 {@link #isMineruCandidate}
   * 分开：后者仍用于读侧可见性判定。
   */
  public static boolean isMineruRegionCandidate(JsonNode splitEvidence) {
    if (splitEvidence == null || !splitEvidence.isObject()) return false;
    if (MINERU_PIPELINE.equals(pipelineVersion(splitEvidence))) return true;
    JsonNode policy = splitEvidence.get("review_policy");
    return policy != null && policy.isTextual() && REVIEW_POLICY.equals(policy.asText());
  }

  /** 候选是否来自需授权查看的流水线（对照 {@code is_mineru_region_candidate}）。 */
  public static boolean isMineruCandidate(JsonNode splitEvidence) {
    if (splitEvidence == null || !splitEvidence.isObject()) return false;
    // 与 Python 一致：带 recognition_review 键的候选按未发布材料处理。
    if (splitEvidence.has("recognition_review")) return true;
    if (isMineruJob(splitEvidence)) return true;
    JsonNode policy = splitEvidence.get("review_policy");
    return policy != null && policy.isTextual() && REVIEW_POLICY.equals(policy.asText());
  }

  /** 候选是否属于需授权才能查看的未发布材料。 */
  public static boolean isPrivate(QuestionCandidateEntity candidate, ImportJobEntity job) {
    return isMineruJob(job == null ? null : job.getStageInputs())
        || isMineruCandidate(candidate == null ? null : candidate.getSplitEvidence());
  }

  /** 候选是否仍有效：未被取代且来源序号在有效区间内。 */
  public static boolean isActiveCandidate(QuestionCandidateEntity candidate) {
    if (candidate == null || "superseded".equals(candidate.getStatus())) return false;
    Integer order = candidate.getSourceOrder();
    return order != null && order > 0 && order < SUPERSEDED_SOURCE_ORDER_BASE;
  }

  /**
   * 未发布新版材料只给管理员，或初次导入批次的创建者；重处理只给管理员。
   *
   * <p>对照 Python {@code assert_mineru_actor}；两种拒绝原因在 Python 里是同一个错误码与消息。
   */
  public static boolean isMineruActor(
      ImportJobEntity job, ImportBatchEntity batch, UUID userId, boolean admin) {
    if (admin) return true;
    if (job == null || !"initial_import".equals(job.getJobType())) return false;
    return batch != null && userId != null && userId.equals(batch.getCreatedBy());
  }

  /** 任务是否已被请求取消或已取消（对照 {@code authorize_review_candidate} 的取消判定）。 */
  public static boolean isCancelled(ImportJobEntity job) {
    return job != null
        && (Boolean.TRUE.equals(job.getCancelRequested()) || "cancelled".equals(job.getStatus()));
  }

  /** 读取 {@code stage_inputs.pipeline_version} 的文本值；缺失或非文本返回 null。 */
  private static String pipelineVersion(JsonNode value) {
    if (value == null || !value.isObject()) return null;
    JsonNode pipeline = value.get("pipeline_version");
    return pipeline != null && pipeline.isTextual() ? pipeline.asText() : null;
  }
}
