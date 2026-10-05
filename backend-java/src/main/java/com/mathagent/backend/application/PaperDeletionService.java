/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/PaperDeletionService.java）。
 */
package com.mathagent.backend.application;

import com.mathagent.backend.persistence.PaperDeletionQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * 试卷与导入结果删除，对照 Python {@code app/services/imports/deletion.py}。
 *
 * <p>批删是**逐张独立事务**：单张失败只回滚它自己，其余照常提交，结果里每张一条 —— 不能因为一张失败把整批 变成 HTTP
 * 409，也不能复用批量审核的「全批回滚」。因此这里用编程式事务而不是方法级 {@code @Transactional}。
 */
@Service
public class PaperDeletionService {
  /** 试卷库直接删除试卷时的审计动作。 */
  private static final String PAPER_DELETED = "paper.deleted";

  /** 导入结果删除的审计动作。 */
  private static final String RESULT_DELETED_ACTION = "import.result_deleted";

  /** 导入删除的审计动作。 */
  private static final String IMPORT_DELETED = "import.deleted";

  private static final Set<String> RUNNING = Set.of("queued", "running");

  private final PaperDeletionQueries deletions;
  private final TransactionTemplate transactions;

  /** 注入写路径与编程式事务模板。 */
  public PaperDeletionService(PaperDeletionQueries deletions, TransactionTemplate transactions) {
    this.deletions = deletions;
    this.transactions = transactions;
  }

  /**
   * 批量删除试卷：逐张独立提交，返回每张的结果。
   *
   * <p>按请求顺序去重，避免同一张试卷在批内被处理两次。单张失败不回滚其他已删除的试卷。
   */
  public List<Map<String, Object>> deletePapers(List<UUID> paperIds) {
    JwtIdentity.Identity actor = requireAdmin();
    List<Map<String, Object>> results = new ArrayList<>();
    for (UUID paperId : unique(paperIds)) {
      try {
        Map<String, Object> summary =
            transactions.execute(status -> deletePaperLocked(paperId, actor, PAPER_DELETED));
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("paper_id", paperId.toString());
        item.put("status", "deleted");
        item.put("summary", summary);
        results.add(item);
      } catch (DeletionFailure failure) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("paper_id", paperId.toString());
        item.put("status", "failed");
        item.put("code", failure.code);
        item.put("message", failure.getMessage());
        results.add(item);
      }
    }
    return results;
  }

  /** 清理某试卷中除当前结果外的历史导入结果，返回各项删除数量合计。 */
  public Map<String, Object> deleteHistoricalResults(UUID paperId) {
    JwtIdentity.Identity actor = requireAdmin();
    return transactions.execute(
        status -> {
          List<UUID> allJobs = deletions.lockJobs(paperId);
          PaperDeletionQueries.PaperRow paper = deletions.lockPaper(paperId);
          if (paper == null) throw new PaperNotFound();
          // 锁住 paper 之后重扫：reprocess 的创建者可能刚提交了子任务。
          allJobs = deletions.lockJobs(paperId);
          List<PaperDeletionQueries.JobRow> rows = deletions.jobsOfPaper(paperId);
          List<UUID> selected = new ArrayList<>();
          for (PaperDeletionQueries.JobRow row : rows) {
            if (row.id().equals(paper.currentResultJobId())) continue;
            if (RUNNING.contains(row.status()) || "result_deleted".equals(row.status())) continue;
            selected.add(row.id());
          }
          return deleteJobResultsLocked(selected, paper, actor);
        });
  }

  /** 单张试卷的删除执行体；调用方负责事务边界。 */
  private Map<String, Object> deletePaperLocked(
      UUID paperId, JwtIdentity.Identity actor, String action) {
    List<UUID> jobs = deletions.lockJobs(paperId);
    PaperDeletionQueries.PaperRow paper = deletions.lockPaper(paperId);
    // 试卷不存在在批删里是**一条 failed**，不是整批 500 —— 与 Python 的 BusinessError 一致。
    if (paper == null) throw new DeletionFailure("RESOURCE_NOT_FOUND", "Paper not found");
    jobs = deletions.lockJobs(paperId);

    List<PaperDeletionQueries.JobRow> rows = deletions.jobsOfPaper(paperId);
    if (!PAPER_DELETED.equals(action)) {
      for (PaperDeletionQueries.JobRow row : rows) {
        if (RUNNING.contains(row.status())) {
          throw new DeletionFailure("RESOURCE_IN_USE", "Paper has a running import");
        }
      }
    }
    Set<UUID> questionIds = new LinkedHashSet<>(deletions.questionIdsOfPaper(paperId));
    questionIds.addAll(deletions.questionIdsCreatedByJobs(jobs));
    guardRetainedReferences(jobs, questionIds, jobs, paperId);

    deletions.unlinkPaperQuestions(paperId);
    int candidates = deletions.deleteCandidates(jobs);
    int[] questions = deleteUnreferencedQuestions(questionIds);
    // 先解除试卷对标准 PDF 的引用：该文件下一步就可能被删除。
    deletions.clearPaperReferences(paperId);
    int[] artifacts = deleteArtifacts(jobs);

    Map<String, Object> summary = new LinkedHashMap<>();
    summary.put("deleted_papers", 1);
    summary.put("deleted_jobs", jobs.size());
    summary.put("deleted_candidates", candidates);
    summary.put("deleted_questions", questions[0]);
    summary.put("retained_questions", questions[1]);
    summary.put("deleted_artifacts", artifacts[0]);
    summary.put("deleted_files", artifacts[1]);
    deletions.appendDeletionAudit(
        "paper",
        paperId,
        PAPER_DELETED,
        actor.userId(),
        actor.role(),
        paperId,
        null,
        evidence(summary));
    for (UUID jobId : jobs) deletions.deleteJob(jobId);
    deletions.deletePaper(paperId);
    if (paper.standardFileId() != null) {
      summary.put(
          "deleted_files",
          (int) summary.get("deleted_files") + deleteFileIfUnreferenced(paper.standardFileId()));
    }
    Set<UUID> batches = new LinkedHashSet<>();
    for (PaperDeletionQueries.JobRow row : rows) batches.add(row.batchId());
    for (UUID batchId : batches) deletions.deleteEmptyBatch(batchId);
    return summary;
  }

  /** 历史结果删除的执行体；返回各项计数合计。 */
  private Map<String, Object> deleteJobResultsLocked(
      List<UUID> jobIds, PaperDeletionQueries.PaperRow paper, JwtIdentity.Identity actor) {
    Map<String, Object> totals = emptySummary();
    if (jobIds.isEmpty()) return totals;
    List<UUID> active = new ArrayList<>();
    for (UUID jobId : jobIds) {
      String status = deletions.jobStatus(jobId);
      if (status != null && !"result_deleted".equals(status)) active.add(jobId);
    }
    if (active.isEmpty()) return totals;

    Set<UUID> removable = new LinkedHashSet<>();
    Map<UUID, Set<UUID>> byJob = new LinkedHashMap<>();
    for (UUID jobId : active) {
      Set<UUID> ids = deletions.questionIdsOfJob(jobId);
      byJob.put(jobId, ids);
      removable.addAll(ids);
    }
    guardRetainedReferences(active, removable, active, null);
    Map<UUID, Integer> candidates = deletions.candidateCounts(active);
    deletions.unlinkQuestionsLinkedByJobs(active);
    deletions.deleteCandidates(active);
    for (UUID jobId : active) {
      int[] questions = deleteUnreferencedQuestions(byJob.get(jobId));
      add(totals, "deleted_questions", questions[0]);
      add(totals, "retained_questions", questions[1]);
      add(totals, "deleted_candidates", candidates.getOrDefault(jobId, 0));
      int[] artifacts = deleteArtifacts(List.of(jobId));
      add(totals, "deleted_artifacts", artifacts[0]);
      add(totals, "deleted_files", artifacts[1]);
      deletions.markResultDeleted(jobId);
      deletions.appendDeletionAudit(
          "import_job",
          jobId,
          RESULT_DELETED_ACTION,
          actor.userId(),
          actor.role(),
          paper.id(),
          jobId,
          evidence(totals));
    }
    return totals;
  }

  /** 产物引用保护：被保留题引用的产物必须挡住。 */
  private void guardRetainedReferences(
      List<UUID> jobIds, Set<UUID> removable, List<UUID> deletedLinkJobIds, UUID deletedPaperId) {
    for (UUID questionId : deletions.referencedQuestionIds(jobIds)) {
      if (!removable.contains(questionId)) {
        throw new DeletionFailure(
            "RESOURCE_IN_USE", "Import artifacts are referenced by retained questions");
      }
      if (deletions.hasRetainedPaperReference(questionId, deletedLinkJobIds, deletedPaperId)) {
        throw new DeletionFailure(
            "RESOURCE_IN_USE", "Import artifacts are referenced by retained questions");
      }
    }
  }

  /** 删除已无试卷引用的题目；按稳定顺序逐个加锁再重查引用。返回 {deleted, retained}。 */
  private int[] deleteUnreferencedQuestions(Set<UUID> questionIds) {
    int deleted = 0;
    int retained = 0;
    List<UUID> ordered = new ArrayList<>(questionIds);
    ordered.sort((left, right) -> left.toString().compareTo(right.toString()));
    for (UUID questionId : ordered) {
      if (deletions.isQuestionReferenced(questionId)) {
        retained++;
        continue;
      }
      deletions.clearDuplicateReferences(questionId);
      deletions.deleteQuestion(questionId);
      deleted++;
    }
    return new int[] {deleted, retained};
  }

  /** 删除这批任务的产物与随之无引用的文件。返回 {artifacts, files}。 */
  private int[] deleteArtifacts(List<UUID> jobIds) {
    int artifacts = deletions.artifactCount(jobIds);
    Set<UUID> fileIds = new LinkedHashSet<>(deletions.artifactFileIds(jobIds));
    // 切题检查点先清：它的 result_artifact_id 外键会挡住产物删除。
    deletions.deleteSplitWindows(jobIds);
    try {
      deletions.deleteArtifacts(jobIds);
    } catch (DataIntegrityViolationException error) {
      // 配图引用还挂着（引用保护在并发下可能漏判）：与 Python 同码同消息，
      // 由调用方记成一条 failed 并回滚本张试卷的事务。
      if (String.valueOf(error.getMostSpecificCause().getMessage())
          .contains("fk_question_figure_references_artifact")) {
        throw new DeletionFailure(
            "RESOURCE_IN_USE", "Import artifacts are referenced by retained questions");
      }
      throw error;
    }
    int files = 0;
    List<UUID> ordered = new ArrayList<>(fileIds);
    ordered.sort((left, right) -> left.toString().compareTo(right.toString()));
    for (UUID fileId : ordered) files += deleteFileIfUnreferenced(fileId);
    return new int[] {artifacts, files};
  }

  /** 先锁 File 行再在锁内重查引用，都无引用才删。 */
  private int deleteFileIfUnreferenced(UUID fileId) {
    if (!deletions.lockFile(fileId)) return 0;
    if (deletions.isFileReferenced(fileId)) return 0;
    deletions.deleteFile(fileId);
    return 1;
  }

  /** 按请求顺序去重。 */
  private static List<UUID> unique(List<UUID> paperIds) {
    return new ArrayList<>(new LinkedHashSet<>(paperIds));
  }

  private static Map<String, Object> emptySummary() {
    Map<String, Object> summary = new LinkedHashMap<>();
    summary.put("deleted_papers", 0);
    summary.put("deleted_jobs", 0);
    summary.put("deleted_candidates", 0);
    summary.put("deleted_questions", 0);
    summary.put("retained_questions", 0);
    summary.put("deleted_artifacts", 0);
    summary.put("deleted_files", 0);
    return summary;
  }

  private static void add(Map<String, Object> summary, String key, int value) {
    summary.put(key, (int) summary.get(key) + value);
  }

  private static String evidence(Map<String, Object> summary) {
    StringBuilder output = new StringBuilder("{");
    boolean first = true;
    for (Map.Entry<String, Object> entry : summary.entrySet()) {
      if (!first) output.append(", ");
      first = false;
      output.append('"').append(entry.getKey()).append("\": ").append(entry.getValue());
    }
    return output.append('}').toString();
  }

  /** 管理员判定；与 Python {@code _require_admin} 同码同消息。 */
  private static JwtIdentity.Identity requireAdmin() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    JwtIdentity.Identity actor =
        authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id
            ? id
            : new JwtIdentity.Identity(null, "user");
    if (!"admin".equals(actor.role())) throw new AdminRequired();
    return actor;
  }

  /** 单张试卷删除失败：批删里记为一条 failed，不中断整批。 */
  public static final class DeletionFailure extends RuntimeException {
    private final String code;

    /** 固定错误码与消息。 */
    public DeletionFailure(String code, String message) {
      super(message);
      this.code = code;
    }

    /** 对外写出的业务码。 */
    public String code() {
      return code;
    }
  }

  /** 试卷不存在。 */
  public static final class PaperNotFound extends RuntimeException {}

  /** 非管理员。 */
  public static final class AdminRequired extends RuntimeException {}
}
